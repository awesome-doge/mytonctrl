"""lst_duty_interval: the seconds between two runs of run_elections; unset = exactly as before."""
import math

import pytest

from mytoncore import background_runner as br
from mytoncore.background_runner import duty_interval


def test_unset_keeps_the_default_and_says_nothing():
    said = []
    assert duty_interval(None, 600, lambda *a: said.append(a)) == 600
    assert duty_interval(None, 300, lambda *a: said.append(a)) == 300   # testnet
    assert said == []


@pytest.mark.parametrize("setting,took", [(240, 240), (300, 300), (120, 120), (600, 600), (240.0, 240)])
def test_a_number_in_range_is_taken(setting, took):
    said = []
    assert duty_interval(setting, 600, lambda t, lvl: said.append(lvl)) == took
    assert said == ["info"]


@pytest.mark.parametrize("setting,took", [(0, 120), (1, 120), (119, 120), (-5, 120), (601, 600), (86400, 600), (240.7, 240)])
def test_out_of_range_goes_to_the_nearest_end_and_is_said(setting, took):
    said = []
    assert duty_interval(setting, 600, lambda t, lvl: said.append((lvl, t))) == took
    assert [lvl for lvl, _ in said] == ["warning", "info"]
    assert str(took) in said[0][1]


@pytest.mark.parametrize("setting", ["240", True, False, [240], {"s": 240}, math.nan])
def test_what_is_not_a_number_is_ignored_and_said(setting):
    said = []
    assert duty_interval(setting, 600, lambda t, lvl: said.append(lvl)) == 600
    assert said == ["error"]


def test_no_log_function_is_fine():
    assert duty_interval(240, 600) == 240 and duty_interval("x", 600) == 600 and duty_interval(5, 600) == 120


class _Local:
    def __init__(self, db): self.db = db; self.cycles = []; self.logs = []
    def add_log(self, t, lvl="info"): self.logs.append((lvl, t))
    def start_cycle(self, func, sec, args=None, name=None): self.cycles.append((getattr(func, "__name__", str(func)), sec))


class _Ton:
    def __init__(self, net): self.net = net
    def GetNetworkName(self): return self.net


def _run(db, net="mainnet"):
    r = br.BackgroundRunner.__new__(br.BackgroundRunner)
    local = _Local(db)
    r._local = local; r._ton = _Ton(net)
    class VM:
        def run_elections(self): pass
    r._validator_module = VM()
    for n in ("_stats_collector",):
        setattr(r, n, type("S", (), {"save_statistics": lambda self: None})())
    for n in ("_telemetry", "_overlay_telemetry", "_backup_mytoncore_logs", "_check_mytoncore_db", "_offers", "_save_past_events", "_complaints", "_slashing", "_scan_lite_servers", "_check_initial_sync", "_gc_import"):
        if not hasattr(r, n) or True:
            setattr(r, n, (lambda nm: (lambda: None))(n))
    try:
        r.run()
    except Exception:
        pass   # what run() starts after the loops of interest is not under test
    return dict(local.cycles), local


def test_run_starts_the_elections_loop_at_600_when_unset():
    cycles, _ = _run({})
    assert cycles["run_elections"] == 600


def test_run_takes_the_setting_for_the_elections_loop_only():
    cycles, local = _run({"lst_duty_interval": 240})
    assert cycles["run_elections"] == 240
    base, _ = _run({})
    assert {k: v for k, v in cycles.items() if k != "run_elections"} == {k: v for k, v in base.items() if k != "run_elections"}
    assert any("240" in t for _, t in local.logs)


def test_run_on_testnet_keeps_300_when_unset():
    cycles, _ = _run({}, net="testnet")
    assert cycles["run_elections"] == 300


def test_there_is_one_elections_loop():
    r = _run({"lst_duty_interval": 240})[1]
    assert [n for n, _ in r.cycles].count("run_elections") == 1
