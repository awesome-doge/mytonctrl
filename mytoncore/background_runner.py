from __future__ import annotations

import datetime
import math
import os
import time
import json
import subprocess

import requests

from mypylib import MyPyClass
from mytoncore.mytoncore import MyTonCore
from mypylib.mypylib import get_timestamp
from mytoncore.stats_collector import StatsCollector
from mytoncore.telemetry import build_telemetry_payload, build_overlay_telemetry_payload

from modules.custom_overlays import CustomOverlayModule
from modules.alert_bot import AlertBotModule
from modules.prometheus import PrometheusModule
from modules.validator import ValidatorModule


LST_DUTY_INTERVAL_MIN = 120   # loops never overlap (the sleep starts when a run ends); the floor only bounds the lite-client reads and how fast the per-loop counts are used up
LST_DUTY_INTERVAL_MAX = 600


def duty_interval(setting, default, log=None):
    """Seconds between two runs of run_elections. `lst_duty_interval` unset: `default`, as before the setting existed.
    A whole number of seconds from 120 to 600 is taken as it is; a positive number outside is brought to the nearest end
    and said; anything else (text, true/false, zero or less, not finite) is said and ignored, and never stops the loop.
    Read once when mytoncore starts: to change or undo it, `set` and restart mytoncore."""
    if setting is None:
        return default
    if isinstance(setting, bool) or not isinstance(setting, (int, float)) or not math.isfinite(setting) or setting <= 0:
        if log:
            log(f"lst_duty_interval is {setting!r}, not a number of seconds above 0; the loop stays at {default} s", "error")
        return default
    t = int(setting)
    took = min(max(t, LST_DUTY_INTERVAL_MIN), LST_DUTY_INTERVAL_MAX)
    if log:
        if took != setting:
            log(f"lst_duty_interval is {setting!r}; taken as {took} s (allowed: {LST_DUTY_INTERVAL_MIN} to {LST_DUTY_INTERVAL_MAX})", "warning")
        log(f"run_elections every {took} s (lst_duty_interval, read at this start; without it {default} s)", "info")
    return took


LST_DUTY_GAPS = (20, 20, 20, 40, 60, 90, 120, 150)   # seconds before each further look at a duty that is due and not done: close at first, and 520 s in all
LST_DUTY_RETRY = LST_DUTY_GAPS[0]
LST_DUTY_RETRIES = len(LST_DUTY_GAPS)   # looks per controller and due moment; after them only the full runs try
LST_DUTY_MIN_GAP = 5       # never two passes closer than this
LST_DUTY_PASSES = 12       # duty passes in one wait, whatever the moments say
LST_DUTY_UNREAD_REFILL = 21600   # seconds (6 h) after which a controller that cannot be read gets its looks again: a few reads a day, not hundreds
LST_DUTY_WALLET_QUIET = 75      # seconds without a duty wake after a message of the wallet was not seen to land


def duty_wake(now, deadline, moments, retries_left):
    """When to wake next while waiting for `deadline` (the next full run of run_elections), and why.
    Returns (time, "full") or (time, "duty"). A duty wake is at the first moment still ahead, or LST_DUTY_RETRY s from
    now (later for the later looks: LST_DUTY_GAPS) while a moment is already past and looks remain — whichever is sooner; never before now + LST_DUTY_MIN_GAP;
    at or after the deadline it is the full run instead. Pure: no clock, no reads. Anything not understood means the
    full run at the deadline."""
    try:
        if not (_is_time(now) and _is_time(deadline)):
            return (deadline, "full")
        ms = [m for m in moments if _is_time(m)]
        candidates = [m for m in ms if m > now]
        if retries_left > 0 and any(m <= now for m in ms):
            candidates.append(now + LST_DUTY_GAPS[max(0, LST_DUTY_RETRIES - int(retries_left))] if retries_left <= LST_DUTY_RETRIES else now + LST_DUTY_RETRY)
        if not candidates:
            return (deadline, "full")
        at = max(min(candidates), now + LST_DUTY_MIN_GAP)
        return (at, "duty") if at < deadline else (deadline, "full")
    except Exception:
        return (deadline, "full")


def _is_time(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class BackgroundRunner:
    def __init__(self, local: MyPyClass):
        self._local = local
        self._ton = MyTonCore(local)
        self._stats_collector = StatsCollector(local, self._ton)

        self._validator_module = ValidatorModule(self._ton, local)
        self._custom_overlay_module = CustomOverlayModule(self._ton, local)
        self._alert_bot_module = AlertBotModule(self._ton, local)
        self._prometheus_module = PrometheusModule(self._ton, local)

        self._slash_time: int | None = None
        self._duty_looks = {}   # controller -> looks left: for its duty moment, and for being unreadable (see _duty_due)

    def _duty_due(self, moments, now, mono):
        """The controllers whose moment is past and that still have looks, and the most looks any of them has left.
        Two budgets per controller, LST_DUTY_RETRIES each: one for its duty, given anew only when its real moment
        changes; one for being unreadable, given anew every LST_DUTY_UNREAD_REFILL s. A controller that turns
        unreadable spends the second first and then the first, so a send that fails at its moment is still retried,
        and flipping between unreadable and due does not renew anything."""
        due, most = [], 0
        for addr, m in moments.items():
            e = self._duty_looks.setdefault(addr, {"m": None, "left": 0, "un": LST_DUTY_RETRIES, "at": mono})
            if mono - e["at"] >= LST_DUTY_UNREAD_REFILL:
                e["un"] = LST_DUTY_RETRIES
                e["at"] = mono
            if m > 0 and e["m"] != m:
                e["m"] = m
                e["left"] = LST_DUTY_RETRIES
            if m > now:
                continue
            have = e["left"] if m > 0 else (e["un"] or e["left"])
            if have > 0:
                due.append(addr)
                most = max(most, have)
        return due, most

    def _duty_looked(self, due, moments):
        for addr in due:
            e = self._duty_looks[addr]
            if moments[addr] == 0 and e["un"] > 0:
                e["un"] -= 1
            elif e["left"] > 0:
                e["left"] -= 1

    def _elections_turn(self, t):
        """fork (LSP v2, lst_duty_wake): one full run of run_elections, then the wait of `t` seconds that start_cycle
        would sleep through, woken only at the moments a controller's duty becomes possible. A wake runs
        ControllersUpdateValidatorSet and nothing else — what a full run does first: update the validator set, recover
        the stake, return an unused loan, and the controllers' pending withdrawals — no election entry, no loan, no
        touch. Same thread as run_elections, so the validator wallet never has two senders; and no wake within
        LST_DUTY_WALLET_QUIET s of a message of the wallet that was not seen to land. With the setting off, or liquid
        staking off, or nothing due: run, then sleep t — what start_cycle does.
        A duty that stays undone is looked at LST_DUTY_RETRIES times per controller and due moment, not per turn (the
        pass at a wake looks at every controller, so one newly due takes the others with it); and a wait never holds
        more than LST_DUTY_PASSES passes. After that only the full runs try."""
        self._local.try_function(self._validator_module.run_elections, log_traceback=True)
        end = time.monotonic() + t   # the wait is measured as sleep measures it; the moments are wall-clock times
        passes = 0
        while self._local.working:
            mono = time.monotonic()
            left = end - mono
            if left <= 0:
                return
            now = time.time()
            deadline = now + left
            at, why, due, moments = deadline, "full", [], {}
            try:
                if passes < LST_DUTY_PASSES and self._ton.lst_setting_on("lst_duty_wake") and self._ton.using_liquid_staking():
                    moments = {a: m for a, m in self._ton.lst_duty_moments().items() if _is_time(m)}
                    due, most = self._duty_due(moments, now, mono)
                    at, why = duty_wake(now, deadline, list(moments.values()), most)
                    waited = getattr(self._ton, "lst_wallet_waited", None)
                    since = mono - waited if isinstance(waited, (int, float)) and _is_time(waited) else None
                    if why == "duty" and since is not None and 0 <= since < LST_DUTY_WALLET_QUIET:
                        at = max(at, now + LST_DUTY_WALLET_QUIET - since)
                        if at >= deadline:
                            at, why = deadline, "full"
            except Exception as e:
                at, why, due = deadline, "full", []
                self._local.add_log(f"lst_duty_wake: {e}; waiting for the next full run", "error")
            time.sleep(max(0, min(at, deadline) - now))
            if why == "full":
                return
            passes += 1
            self._duty_looked(due, moments)
            names = ", ".join(f"{a} ({'not read' if moments[a] == 0 else 'due since ' + str(int(moments[a]))})" for a in moments if moments[a] <= time.time())
            self._local.add_log(f"lst_duty_wake: start ControllersUpdateValidatorSet for {names or 'a duty just due'}", "info")
            self._local.try_function(self._ton.ControllersUpdateValidatorSet, log_traceback=True)

    def _elections_loop(self, t):
        while self._local.working:
            started = time.monotonic()
            failed = False
            try:
                self._elections_turn(t)
            except Exception as e:   # start_cycle runs everything inside try_function; nothing may end this thread either
                failed = True
                try:
                    self._local.add_log(f"run_elections loop: {e}", "error")
                except Exception:
                    pass
            if failed or time.monotonic() - started < 1:   # whatever went wrong, the next full run is never sooner than t
                time.sleep(t)

    def _offers(self):
        save_offers = self._ton.GetSaveOffers()
        if save_offers:
            self._ton.offers_gc(save_offers)
        else:
            return
        offers = self._ton.GetOffers()
        for offer in offers:
            offer_hash = offer.get("hash")
            if offer_hash in save_offers:
                offer_pseudohash = offer.get("pseudohash")
                save_offer = save_offers.get(offer_hash)
                if isinstance(
                    save_offer, list
                ):  # new version of save offers {"hash": ["pseudohash", param_id]}
                    save_offer_pseudohash = save_offer[0]
                else:  # old version of save offers {"hash": "pseudohash"}
                    save_offer_pseudohash = save_offer
                if (
                    offer_pseudohash == save_offer_pseudohash
                    and offer_pseudohash is not None
                ):
                    self._ton.VoteOffer(offer)

    def _complaints(self):
        return
        validator_index = self._ton.GetValidatorIndex()
        if validator_index < 0:
            return

        # Voting for complaints
        config32 = self._ton.get_config_32()
        election_id = config32.start_work_time
        complaints = self._ton.GetComplaints(election_id)  # get complaints from Elector
        if not complaints:
            return
        valid_complaints = self._ton.get_valid_complaints(complaints, election_id)
        for c in valid_complaints.values():
            complaint_hash = c.get("hash")
            self._ton.VoteComplaint(election_id, complaint_hash)

    def _slashing(self):
        is_slashing = self._local.db.get("isSlashing")
        is_validator = self._ton.using_validator()
        if is_slashing is not True or not is_validator:
            return

        # Creating complaints
        config32 = self._ton.get_config_32()
        start = config32.start_work_time
        end = config32.end_work_time
        config15 = self._ton.get_config_15()
        ts = get_timestamp()
        if not (
            end < ts < end + config15.stake_held_for
        ):  # check that currently is freeze time
            return
        self._local.add_log(
            "slash_time {}, start {}, end {}".format(self._slash_time, start, end),
            "debug",
        )
        if self._slash_time != start:
            end -= 60
            self._ton.CheckValidators(start, end)
            self._slash_time = start

    def _save_past_events(self):
        self._local.try_function(self._ton.GetElectionEntries)
        self._local.try_function(self._ton.GetComplaints)
        self._local.try_function(
            self._ton.GetValidatorsList, args=[True]
        )  # cache past vl

    def _scan_lite_servers(self):
        file_path = self._ton.liteClient.config_path
        if file_path is None:
            raise RuntimeError("liteClient.config_path is None")
        with open(file_path, "rt") as f:
            text = f.read()
        data = json.loads(text)

        result = []
        liteservers = data.get("liteservers")
        for index in range(len(liteservers)):
            try:
                self._ton.liteClient.run("last", index=index)
                result.append(index)
            except Exception:
                pass

        self._local.db["liteServers"] = result

    def _check_initial_sync(self):
        if not self._ton.in_initial_sync():
            return
        validator_status = self._ton.GetValidatorStatus()
        if validator_status.initial_sync:
            return
        if validator_status.out_of_sync < 20:
            self._ton.set_initial_sync_off()
            return

    def _gc_import(self):
        if not self._ton.local.db.get("importGc", False):
            return
        self._local.add_log("GC import is running", "debug")
        import_path = self._ton.get_paths().ton_db / "import"
        files = os.listdir(import_path)
        if not files:
            self._local.add_log("No files left to import", "debug")
            self._ton.local.db["importGc"] = False
            self._ton.local.save()
            return
        try:
            status = self._ton.GetValidatorStatus()
            node_seqno = int(status.shardclientmasterchainseqno)
        except Exception as e:
            self._local.add_log(
                f"Failed to get shardclientmasterchainseqno: {e}", "warning"
            )
            return
        to_delete = []
        to_delete_dirs = []
        for root, dirs, files in os.walk(import_path):
            if root != import_path and not dirs and not files:
                to_delete_dirs.append(root)
            for file in files:
                file_seqno = int(file.split(".")[1])
                if node_seqno > file_seqno + 101:
                    to_delete.append(os.path.join(root, file))
        for file_path in to_delete:
            try:
                os.remove(file_path)
            except Exception as e:
                self._local.add_log(f"Failed to remove file {file_path}: {e}", "error")
        for dir_path in to_delete_dirs:
            try:
                os.rmdir(dir_path)
            except Exception as e:
                self._local.add_log(f"Failed to remove dir {dir_path}: {e}", "error")
        self._local.add_log(
            f"Removed {len(to_delete)} import files and {len(to_delete_dirs)} import dirs up to {node_seqno} seqno",
            "debug",
        )

    def _backup_mytoncore_logs(self):
        logs_path = os.path.join(self._ton.tempDir, "old_logs")
        os.makedirs(logs_path, exist_ok=True)
        for file in os.listdir(logs_path):
            file_path = os.path.join(logs_path, file)
            if (
                time.time() - os.path.getmtime(file_path) < 3600
            ):  # check that last file was created not less than an hour ago
                return
        now = datetime.datetime.now().strftime("%Y_%m_%d_%H_%M_%S")
        log_backup_tmp_path = os.path.join(logs_path, "mytoncore_log_" + now + ".log")
        subprocess.run(["cp", self._local.log_file_name, log_backup_tmp_path])
        self._ton.clear_dir(logs_path)

    def _telemetry(self):
        if self._local.db.get("sendTelemetry") is not True:
            return

        data = build_telemetry_payload(self._local, self._ton)

        lite_url_default = "https://telemetry.toncenter.com/report_status"
        lite_url = self._local.db.get("telemetryLiteUrl", lite_url_default)
        output = json.dumps(data)
        requests.post(lite_url, data=output, timeout=3)

    def _overlay_telemetry(self):
        if self._local.db.get("sendTelemetry") is not True:
            return

        data = build_overlay_telemetry_payload(self._ton)

        overlay_url_default = "https://telemetry.toncenter.com/report_overlays"
        overlay_url = self._local.db.get("overlayTelemetryUrl", overlay_url_default)
        output = json.dumps(data)
        requests.post(overlay_url, data=output, timeout=3)

    def _check_mytoncore_db(self):
        mconfig = self._local.db_path
        backup_path = mconfig + ".backup"
        try:
            self._local.read_db(mconfig)
            if (
                not os.path.isfile(backup_path)
                or time.time() - os.path.getmtime(backup_path) > 3600 * 6
            ):
                self._ton.create_self_db_backup()
            return
        except Exception as e:
            print(f"Failed to read mytoncore db: {e}")
            self._local.add_log(f"Failed to read mytoncore db: {e}", "error")
        self._ton.restore_db_file(mconfig, backup_path)  # get mytoncore db from backup
        self._ton.apply_db_settings()

    def run(self):
        self._local.add_log("start background tasks running", "info")

        self._local.start_cycle(self._stats_collector.save_statistics, sec=10)
        self._local.start_cycle(self._telemetry, sec=60)
        self._local.start_cycle(self._overlay_telemetry, sec=7200)
        self._local.start_cycle(self._backup_mytoncore_logs, sec=3600 * 4)
        self._local.start_cycle(self._check_mytoncore_db, sec=600)

        if self._local.db.get("onlyNode"):  # mytoncore service works only for telemetry
            while True:
                time.sleep(10)
                continue

        network_name = self._ton.GetNetworkName()
        t = 600
        if network_name != "mainnet":
            t = 300
        # fork (LSP v2): the controller contract lets anyone do a duty 600 s after it is due and pays them
        # 10 GRAM from the validator's own money; a loop of 600 s leaves no margin. Off unless set.
        try:
            t = duty_interval(self._local.db.get("lst_duty_interval"), t, self._local.add_log)
        except Exception as e:   # an optional setting must never keep the elections loop from starting
            self._local.add_log(f"lst_duty_interval could not be read ({e}); the loop stays at {t} s", "error")

        wake = False
        try:
            wake = self._ton.lst_setting_on("lst_duty_wake") and self._ton.using_liquid_staking()
        except Exception as e:
            self._local.add_log(f"lst_duty_wake could not be read ({e}); the elections loop runs as without it", "error")
        if wake:   # read at this start; once on, turning it off takes effect at the next turn without a restart
            self._local.add_log(f"run_elections every {t} s, with wakes when a controller duty is due (lst_duty_wake)", "info")
            self._local.start_thread(self._elections_loop, name="run_elections", args=(t,))
        else:
            self._local.start_cycle(self._validator_module.run_elections, sec=t)
        self._local.start_cycle(self._offers, sec=600)
        self._local.start_cycle(self._save_past_events, sec=300)

        t = 1800
        if network_name != "mainnet":
            t = 300
        self._local.start_cycle(self._complaints, sec=t)
        self._local.start_cycle(self._slashing, sec=t)
        self._local.start_cycle(self._scan_lite_servers, sec=60)
        self._local.start_cycle(self._stats_collector.save_node_statistics, sec=60)
        self._local.start_cycle(self._custom_overlay_module.custom_overlays, sec=60)
        self._local.start_cycle(self._validator_module.apply_default_collators, sec=600)
        self._local.start_cycle(self._validator_module.apply_default_registry_voting, sec=1800)
        self._local.start_cycle(self._alert_bot_module.check_status, sec=60)
        self._local.start_cycle(self._prometheus_module.push_metrics, sec=30)

        if self._ton.in_initial_sync():
            self._local.start_cycle(self._check_initial_sync, sec=120)

        self._local.start_cycle(self._gc_import, sec=600)

        while True:
            time.sleep(10)
            continue
