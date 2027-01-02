"""fork (LSP v2): lst_duty_wake — between two full runs of run_elections, wake when a controller's duty becomes
possible and do it then. The controller contract lets anyone do a duty 600 s after it is due and pays them 10 GRAM
of the validator's money; a loop on a fixed beat meets that moment only by luck, and a restart moves the beat."""
import types

import pytest

import mytoncore.background_runner as br
from mytoncore.background_runner import duty_wake, LST_DUTY_GAPS, LST_DUTY_RETRY, LST_DUTY_RETRIES, LST_DUTY_MIN_GAP, LST_DUTY_PASSES, LST_DUTY_UNREAD_REFILL, LST_DUTY_WALLET_QUIET
from mytoncore.mytoncore import MyTonCore

SET = 1_798_900_000
END = SET + 65536
HELD = 32768
C1, C2 = "Ef_c1", "Ef_c2"


# ---- the schedule (pure) ----

def test_nothing_due_means_the_full_run_at_the_deadline():
    assert duty_wake(1000, 1600, [], 8) == (1600, "full")


def test_a_moment_ahead_is_the_wake():
    assert duty_wake(1000, 1600, [1300], 8) == (1300, "duty")
    assert duty_wake(1000, 1600, [1500, 1300, 1400], 8) == (1300, "duty")


def test_a_moment_at_or_after_the_deadline_is_left_to_the_full_run():
    assert duty_wake(1000, 1600, [1600], 8) == (1600, "full")
    assert duty_wake(1000, 1600, [5000], 8) == (1600, "full")


def test_a_moment_already_past_is_looked_at_again_after_the_retry_gap_while_looks_remain():
    assert duty_wake(1000, 1600, [900], 8) == (1020, "duty") and duty_wake(1000, 1600, [900], 6) == (1020, "duty")
    assert duty_wake(1000, 1600, [900], 5) == (1040, "duty") and duty_wake(1000, 1600, [900], 1) == (1150, "duty")
    assert sum(LST_DUTY_GAPS) == 520 and LST_DUTY_RETRIES == 8   # the looks reach most of a 600 s wait
    assert duty_wake(1000, 1600, [900], 0) == (1600, "full")
    assert duty_wake(1000, 1600, [1000], 8) == (1000 + LST_DUTY_RETRY, "duty")   # due this very second counts as past


def test_past_and_ahead_the_sooner_wins():
    assert duty_wake(1000, 1600, [900, 1010], 8) == (1010, "duty")
    assert duty_wake(1000, 1600, [900, 1300], 8) == (1000 + LST_DUTY_RETRY, "duty")
    assert duty_wake(1000, 1600, [900, 1300], 0) == (1300, "duty")   # no looks left for the past one; the one ahead still wakes


def test_never_two_passes_closer_than_the_minimum_gap():
    assert duty_wake(1000, 1600, [1001], 8) == (1000 + LST_DUTY_MIN_GAP, "duty")


def test_a_retry_that_would_fall_on_the_deadline_is_the_full_run():
    assert duty_wake(1590, 1600, [900], 8) == (1600, "full")


@pytest.mark.parametrize("moments", [[None], ["x"], [float("nan")], [float("inf")], [True], [[1]], "abc", None, 5])
def test_what_is_not_a_time_gives_no_wake(moments):
    assert duty_wake(1000, 1600, moments, 8) == (1600, "full")


@pytest.mark.parametrize("now,deadline", [(float("nan"), 1600), (1000, float("inf")), (None, 1600), ("a", 1600)])
def test_a_clock_that_is_not_a_time_gives_the_deadline_back(now, deadline):
    assert duty_wake(now, deadline, [1300], 8) == (deadline, "full")


def test_the_wake_is_always_inside_the_wait():
    import random
    rnd = random.Random(7)
    for _ in range(3000):
        now = rnd.randint(0, 10 ** 6); deadline = now + rnd.randint(1, 700)
        ms = [now + rnd.randint(-2000, 2000) for _ in range(rnd.randint(0, 4))]
        at, why = duty_wake(now, deadline, ms, rnd.randint(0, 8))
        assert why in ("full", "duty")
        if why == "full":
            assert at == deadline
        else:
            assert now + LST_DUTY_MIN_GAP <= at < deadline


# ---- the moments, from what the pass saw ----

def _seen(**over):
    d = {"state": 3, "count": 1, "change_time": SET + 40, "held_for": HELD, "borrowed": 1, "borrowing_time": SET - 100, "set_start": SET, "set_end": END}
    d.update(over)
    return d


def _moments(ton, seen, using=None):
    ton.local.db["using_controllers"] = list(seen if using is None else using)
    ton.__dict__["lst_duty_seen"] = seen
    return sorted(ton.lst_duty_moments().values())


def test_before_any_pass_every_listed_controller_is_due_at_once(ton: MyTonCore):
    ton.__dict__.pop("lst_duty_seen", None)
    ton.local.db["using_controllers"] = [C1]; ton.local.db["old_controllers"] = [C2]
    assert ton.lst_duty_moments() == {C1: 0, C2: 0}
    ton.local.db["using_controllers"] = []; ton.local.db["old_controllers"] = []
    assert ton.lst_duty_moments() == {}


def test_a_staked_controller_told_of_this_set_is_due_just_after_the_set_ends(ton: MyTonCore):
    assert _moments(ton, {C1: _seen(count=0, change_time=SET + 5)}) == [END + ton.LST_DUTY_AFTER_SET]
    assert _moments(ton, {C1: _seen(count=1)}) == [END + ton.LST_DUTY_AFTER_SET]


def test_a_staked_controller_not_yet_told_of_the_set_that_began_is_due_now(ton: MyTonCore):
    assert _moments(ton, {C1: _seen(count=1, change_time=SET - 65000)}) == [SET]


def test_after_the_second_change_the_moment_is_150_s_after_the_unfreeze(ton: MyTonCore):
    assert 120 <= ton.LST_DUTY_AFTER_UNFREEZE <= 180   # well past the 60 s the contract refuses, well inside the 600 s
    assert _moments(ton, {C1: _seen(count=2, change_time=SET + 300)}) == [SET + 300 + HELD + 150]


def test_a_controller_that_is_not_staked_has_no_moment(ton: MyTonCore):
    for state in (1, 2, 4):
        assert _moments(ton, {C1: _seen(state=state)}) == []
    assert _moments(ton, {C1: _seen(state=0, borrowed=0)}) == []


def test_a_controller_no_longer_in_the_lists_has_no_moment(ton: MyTonCore):
    assert _moments(ton, {"Ef_gone": _seen()}, using=()) == []
    ton.local.db["old_controllers"] = ["Ef_gone"]
    assert _moments(ton, {"Ef_gone": _seen()}, using=()) == [END + ton.LST_DUTY_AFTER_SET]
    ton.local.db["old_controllers"] = []


def test_two_controllers_give_two_moments_in_order(ton: MyTonCore):
    assert _moments(ton, {C1: _seen(count=2, change_time=SET + 300), C2: _seen(count=1)}) == sorted([SET + 300 + HELD + 150, END + 10])


@pytest.mark.parametrize("bad", [{"count": None}, {"count": True}, {"change_time": "x"}, {"held_for": -1}, {"set_end": 1.5}, {"count": 2, "held_for": 0}, {"count": 2, "held_for": 2 ** 21}])
def test_a_note_that_cannot_be_understood_gives_no_moment(ton: MyTonCore, bad):
    assert _moments(ton, {C1: _seen(**bad)}) == []


def test_a_broken_note_does_not_hide_the_other_controller(ton: MyTonCore):
    assert _moments(ton, {C1: {"state": 3}, C2: _seen(count=1)}) == [END + 10]


# ---- the pass writes the note, and nothing else changes ----

def _pass(ton, monkeypatch, data, returned=0.0):
    sent = []
    cfg = types.SimpleNamespace(start_work_time=SET, end_work_time=END)
    monkeypatch.setattr(ton, "GetValidatorWallet", lambda: object())
    monkeypatch.setattr(ton, "GetControllers", lambda: [C1, C2])
    monkeypatch.setattr(ton, "GetControllerData", lambda a: data() if callable(data) else data)
    monkeypatch.setattr(ton, "get_config_34", lambda: cfg)
    monkeypatch.setattr(ton, "GetFullElectorAddr", lambda: "-1:33")
    monkeypatch.setattr(ton, "get_returned_stake", lambda e, a: returned)
    monkeypatch.setattr(ton, "GetControllerPendingWithdraws", lambda: {})
    monkeypatch.setattr(ton, "ControllerUpdateValidatorSetProcess", lambda a, w: sent.append("update"))
    monkeypatch.setattr(ton, "ControllerRecoverStake", lambda a: sent.append("recover"))
    monkeypatch.setattr(ton, "ReturnUnusedLoan", lambda a: sent.append("unused"))
    ton.local.db["using_controllers"] = [C1]
    ton.__dict__.pop("lst_duty_seen", None)
    return sent


def _data(**over):
    d = {"state": 3, "validator_set_changes_count": 1, "validator_set_change_time": SET + 40, "stake_held_for": HELD, "borrowed_amount": 1, "borrowing_time": SET - 100}
    d.update(over)
    return d


def test_the_pass_notes_what_it_saw_after_its_own_actions(ton: MyTonCore, monkeypatch):
    seq = [_data(validator_set_changes_count=1, validator_set_change_time=SET - 65000), _data(validator_set_changes_count=2, validator_set_change_time=SET + 12)]
    sent = _pass(ton, monkeypatch, lambda: seq.pop(0) if len(seq) > 1 else seq[0])
    ton.ControllerUpdateValidatorSet(C1)
    assert sent == ["update"]
    assert ton.lst_duty_seen[C1] == {"state": 3, "count": 2, "change_time": SET + 12, "held_for": HELD, "borrowed": 1, "borrowing_time": SET - 100, "set_start": SET, "set_end": END}
    assert ton.lst_duty_moments() == {C1: SET + 12 + HELD + 150}


def test_the_pass_sends_exactly_what_it_sent_before_the_note_existed(ton: MyTonCore, monkeypatch):
    sent = _pass(ton, monkeypatch, _data(validator_set_changes_count=2, validator_set_change_time=SET - HELD - 61), returned=5.0)
    import time as _t
    monkeypatch.setattr(_t, "time", lambda: SET)
    ton.ControllerUpdateValidatorSet(C1)
    assert sent == ["recover"]
    sent.clear()
    monkeypatch.setattr(_t, "time", lambda: SET - 2)   # 59 s after the unfreeze: the host's own rule still says wait
    ton.ControllerUpdateValidatorSet(C1)
    assert sent == []


def test_a_controller_that_cannot_be_read_is_due_at_once(ton: MyTonCore, monkeypatch):
    _pass(ton, monkeypatch, _data())
    ton.ControllerUpdateValidatorSet(C1)
    assert ton.lst_duty_moments() == {C1: END + 10}
    def boom(a): raise Exception("getter failed")
    monkeypatch.setattr(ton, "GetControllerData", boom)
    ton.ControllerUpdateValidatorSet(C1)
    assert ton.lst_duty_seen[C1] == {"unread": True} and ton.lst_duty_moments() == {C1: 0}


def test_a_pass_that_raises_on_a_send_marks_the_controller_unread(ton: MyTonCore, monkeypatch):
    _pass(ton, monkeypatch, _data(validator_set_changes_count=1, validator_set_change_time=SET - 65000))
    def boom(a, w): raise Exception("WaitTransaction error: time out")
    monkeypatch.setattr(ton, "ControllerUpdateValidatorSetProcess", boom)
    ton.local.db["using_controllers"] = [C1]
    ton.ControllersUpdateValidatorSet()
    assert ton.lst_duty_moments() == {C1: 0}


def test_a_note_that_cannot_be_written_replaces_the_old_one_and_never_breaks_the_pass(ton: MyTonCore, monkeypatch):
    _pass(ton, monkeypatch, _data())
    ton.ControllerUpdateValidatorSet(C1)
    assert ton.lst_duty_seen[C1]["state"] == 3
    ton.lst_duty_note(C1, None, None)
    assert ton.lst_duty_seen[C1] == {"unread": True}
    ton.lst_duty_note(C1, {"state": 3}, types.SimpleNamespace())
    assert ton.lst_duty_moments() == {C1: 0}


def test_the_value_the_contract_writes_at_staking_is_not_due_before_the_set_ends(ton: MyTonCore):
    assert _moments(ton, {C1: _seen(count=0, change_time=SET)}) == [END + 10]       # change_time == utime_since: told of this set
    assert _moments(ton, {C1: _seen(count=0, change_time=SET - 1)}) == [SET]


def test_a_resting_controller_with_a_loan_of_an_earlier_set_is_due_at_once(ton: MyTonCore):
    assert _moments(ton, {C1: _seen(state=0, borrowed=5, borrowing_time=SET - 1)}) == [SET]
    assert _moments(ton, {C1: _seen(state=0, borrowed=5, borrowing_time=SET)}) == [END + 10]
    assert _moments(ton, {C1: _seen(state=0, borrowed=5, borrowing_time=SET + 900)}) == [END + 10]


def test_the_note_is_in_memory_only(ton: MyTonCore, monkeypatch):
    _pass(ton, monkeypatch, _data())
    keys = set(ton.local.db.keys())
    ton.ControllerUpdateValidatorSet(C1)
    assert set(ton.local.db.keys()) == keys


# ---- one turn of the loop, on a clock of its own ----

class _Clock:
    def __init__(self, now=10_000.0): self.now = now; self.sleeps = []
    def time(self): return self.now
    def monotonic(self): return self.now - 9_000.0
    def sleep(self, s): self.sleeps.append(s); self.now += s


class _Local:
    def __init__(self): self.working = True; self.logs = []; self.cycles = []; self.threads = []
    def add_log(self, t, lvl="info"): self.logs.append((lvl, t))
    def try_function(self, func, args=None, log_traceback=False):
        try: func()
        except Exception as e: self.logs.append(("error", f"{func.__name__}: {e}"))
    def start_cycle(self, func, sec, args=None, name=None): self.cycles.append((getattr(func, "__name__", str(func)), sec))
    def start_thread(self, func, name=None, args=None): self.threads.append((name, getattr(func, "__name__", str(func)), args))


class _Ton:
    def __init__(self, clock, on=True, ls=True): self.clock = clock; self.on = on; self.ls = ls; self.moments = []; self.calls = []; self.after = None
    def lst_setting_on(self, name): assert name == "lst_duty_wake"; return self.on
    def using_liquid_staking(self): return self.ls
    def lst_duty_moments(self):
        ms = self.moments(self.clock.now) if callable(self.moments) else self.moments
        return dict(ms) if isinstance(ms, dict) else {f"c{i}": m for i, m in enumerate(ms)}
    def ControllersUpdateValidatorSet(self):
        self.calls.append(("duty", self.clock.now))
        if self.after: self.after(self)
    def GetNetworkName(self): return "mainnet"


def _runner(monkeypatch, on=True, ls=True, run_takes=0.0):
    clock = _Clock()
    monkeypatch.setattr(br, "time", clock)
    r = br.BackgroundRunner.__new__(br.BackgroundRunner)
    r._local = _Local(); r._ton = _Ton(clock, on, ls); r._duty_looks = {}
    class VM:
        def run_elections(self_inner): r._ton.calls.append(("full", clock.now)); clock.now += run_takes
    r._validator_module = VM()
    return r, clock


def test_with_the_setting_off_a_turn_is_a_run_and_one_sleep_of_t(monkeypatch):
    r, clock = _runner(monkeypatch, on=False)
    r._ton.moments = [clock.now + 100]
    r._elections_turn(600)
    assert r._ton.calls == [("full", 10_000.0)] and clock.sleeps == [600]


def test_with_liquid_staking_off_a_turn_is_a_run_and_one_sleep_of_t(monkeypatch):
    r, clock = _runner(monkeypatch, ls=False)
    r._ton.moments = [clock.now + 100]
    r._elections_turn(600)
    assert r._ton.calls == [("full", 10_000.0)] and clock.sleeps == [600]


def test_with_nothing_due_a_turn_is_a_run_and_one_sleep_of_t(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._elections_turn(600)
    assert r._ton.calls == [("full", 10_000.0)] and clock.sleeps == [600]


def test_a_duty_ahead_wakes_once_at_its_moment_and_the_turn_still_ends_at_t(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [10_137.0]
    r._ton.after = lambda ton: setattr(ton, "moments", [])   # done by that pass
    r._elections_turn(600)
    assert r._ton.calls == [("full", 10_000.0), ("duty", 10_137.0)]
    assert clock.now == 10_600.0 and clock.sleeps == [137.0, 463.0]


def test_the_wait_counts_from_the_end_of_the_run_as_start_cycle_does(monkeypatch):
    r, clock = _runner(monkeypatch, run_takes=45.0)
    r._elections_turn(600)
    assert clock.now == 10_645.0 and clock.sleeps == [600]


def test_a_duty_that_stays_due_is_looked_at_every_20_s_and_no_more_than_eight_times_in_all(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [9_990.0]   # already due and never done
    r._elections_turn(600)
    duty = [t for k, t in r._ton.calls if k == "duty"]
    assert duty == [10_000.0 + sum(LST_DUTY_GAPS[:i]) for i in range(1, LST_DUTY_RETRIES + 1)] and duty[-1] == 10_520.0
    assert clock.now == 10_600.0
    r._elections_turn(600)   # the next turn: the same duty, no looks left — only the full run tries
    assert [t for k, t in r._ton.calls if k == "duty"] == duty
    assert [t for k, t in r._ton.calls if k == "full"] == [10_000.0, 10_600.0]


def test_a_new_duty_gets_its_own_looks(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [9_990.0]
    r._elections_turn(600)
    r._ton.moments = [10_590.0]   # the same controller, a different moment now past
    r._elections_turn(600)
    assert len([1 for k, _ in r._ton.calls if k == "duty"]) == 2 * LST_DUTY_RETRIES


def test_one_controller_stuck_does_not_take_the_looks_of_the_other(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = {"A": 9_000.0}
    r._elections_turn(600)   # A uses its eight looks
    r._ton.calls.clear()
    r._ton.moments = lambda now: {"A": 9_000.0, "B": 10_700.0}   # B falls due in this wait and is not done at first
    r._elections_turn(600)
    duty = [t for k, t in r._ton.calls if k == "duty"]
    assert duty == [10_700.0, 10_720.0, 10_740.0, 10_760.0, 10_800.0, 10_860.0, 10_950.0, 11_070.0]   # B's own looks, to the end of the wait


def test_no_wait_holds_more_than_twelve_passes_whatever_the_moments_say(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = lambda now: {"A": now - 1}   # a moment that shifts at every look, so its looks never run out
    r._elections_turn(600)
    assert len([1 for k, _ in r._ton.calls if k == "duty"]) == LST_DUTY_PASSES == 12
    r._ton.moments = lambda now: {"A": now + 6}   # always just ahead
    r._ton.calls.clear()
    r._elections_turn(600)
    assert len([1 for k, _ in r._ton.calls if k == "duty"]) == 12 and clock.now == 11_200.0


def test_a_controller_the_pass_could_not_read_is_looked_at_again_in_20_s(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = {"A": 0}
    def after(ton): ton.moments = {}
    r._ton.after = after
    r._elections_turn(600)
    assert [t for k, t in r._ton.calls if k == "duty"] == [10_020.0]


def test_a_clock_set_back_during_the_wait_does_not_delay_the_next_full_run(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [10_100.0]
    real_sleep = clock.sleep; mono = [1_000.0]
    clock.monotonic = lambda: mono[0]
    def sleep(s): mono[0] += s; real_sleep(s)
    clock.sleep = sleep
    def after(ton): ton.moments = []; clock.now -= 3600   # the wall clock is stepped back an hour
    r._ton.after = after
    r._elections_turn(600)
    assert mono[0] == 1_600.0   # 600 s of sleep in all, as start_cycle would


# ---- third round (second independent review, 2027-01-03) ----

def test_a_send_that_raises_after_a_good_note_marks_the_controller_unread(ton: MyTonCore, monkeypatch):
    seq = [_data()]
    _pass(ton, monkeypatch, lambda: seq[0])
    ton.ControllersUpdateValidatorSet()
    assert ton.lst_duty_seen[C1]["state"] == 3   # a good note first
    seq[0] = _data(validator_set_changes_count=1, validator_set_change_time=SET - 65000)
    def boom(a, w): raise Exception("WaitTransaction error: time out")
    monkeypatch.setattr(ton, "ControllerUpdateValidatorSetProcess", boom)
    ton.ControllersUpdateValidatorSet()
    assert ton.lst_duty_seen[C1] == {"unread": True}


def test_user_controllers_have_moments_too(ton: MyTonCore):
    ton.local.db["using_controllers"] = []; ton.local.db["user_controllers"] = [C1]
    ton.__dict__["lst_duty_seen"] = {C1: _seen(count=1)}
    assert ton.lst_duty_moments() == {C1: END + 10}
    ton.local.db["user_controllers"] = []


def test_a_wallet_wait_that_times_out_is_remembered(ton: MyTonCore, monkeypatch):
    import time as _t
    monkeypatch.setattr(_t, "sleep", lambda s: None)
    monkeypatch.setattr(ton, "get_seqno", lambda w: 7)
    ton.__dict__.pop("lst_wallet_waited", None)
    with pytest.raises(Exception, match="WaitTransaction error: time out"):
        ton.WaitTransaction(object(), 7, timeout=6)
    assert isinstance(ton.lst_wallet_waited, float)
    ton.__dict__.pop("lst_wallet_waited")
    monkeypatch.setattr(ton, "get_seqno", lambda w: 8)
    ton.WaitTransaction(object(), 7, timeout=6)
    assert "lst_wallet_waited" not in ton.__dict__


def test_a_full_run_that_raises_does_not_raise_out_of_the_turn(monkeypatch):
    r, clock = _runner(monkeypatch)
    class VM:
        def run_elections(self): clock.now += 5; raise Exception("no loan this round")
    r._validator_module = VM()
    r._elections_turn(600)   # ElectionEntry often raises; the wait still follows
    assert clock.now == 10_605.0 and any("no loan this round" in t for _, t in r._local.logs)


def test_a_turn_that_raises_after_a_while_is_still_followed_by_the_wait(monkeypatch):
    r, clock = _runner(monkeypatch)
    starts = []
    def turn(t):
        starts.append(clock.now); clock.now += 5
        if len(starts) == 3: r._local.working = False
        raise RuntimeError("x")
    r._elections_turn = turn
    r._elections_loop(600)
    assert starts == [10_000.0, 10_605.0, 11_210.0]   # never full runs five seconds apart


def test_the_loop_measures_a_turn_on_the_monotonic_clock(monkeypatch):
    r, clock = _runner(monkeypatch)
    mono = [0.0]; clock.monotonic = lambda: mono[0]
    n = []
    def turn(t):
        n.append(1); mono[0] += 600; clock.now -= 7200   # a full turn, while the wall clock is set back
        if len(n) == 2: r._local.working = False
    r._elections_turn = turn
    r._elections_loop(600)
    assert clock.sleeps == []   # a turn that lasted its time is not slept after again


def test_a_broken_log_does_not_end_the_thread(monkeypatch):
    r, clock = _runner(monkeypatch)
    n = []
    def turn(t):
        n.append(1)
        if len(n) == 2: r._local.working = False
        raise RuntimeError("x")
    def bad_log(*a, **k): raise OSError("disk full")
    r._elections_turn = turn; r._local.add_log = bad_log
    r._elections_loop(600)
    assert len(n) == 2


def test_the_service_passes_the_interval_setting_to_the_loop(monkeypatch):
    r = _start(monkeypatch, True, db={"lst_duty_interval": 240})
    assert [t for t in r._local.threads if t[0] == "run_elections"] == [("run_elections", "_elections_loop", (240,))]


def test_two_controllers_due_with_different_looks_left(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._duty_looks = {"A": {"m": 9_000.0, "left": 1, "un": 8, "at": clock.monotonic()}, "B": {"m": 9_500.0, "left": 6, "un": 8, "at": clock.monotonic()}}
    due, most = r._duty_due({"A": 9_000.0, "B": 9_500.0, "C": 20_000.0}, clock.now, clock.monotonic())
    assert due == ["A", "B"] and most == 6
    r._duty_looked(due, {"A": 9_000.0, "B": 9_500.0})
    assert (r._duty_looks["A"]["left"], r._duty_looks["B"]["left"]) == (0, 5)
    due, most = r._duty_due({"A": 9_000.0, "B": 9_500.0}, clock.now, clock.monotonic())
    assert due == ["B"] and most == 5   # the one with no looks left is not counted as due


def test_a_moment_still_ahead_already_has_its_looks(monkeypatch):
    r, clock = _runner(monkeypatch)
    due, most = r._duty_due({"A": clock.now + 300}, clock.now, clock.monotonic())
    assert due == [] and r._duty_looks["A"]["left"] == LST_DUTY_RETRIES


def test_a_send_that_fails_at_its_moment_is_retried_even_after_the_unread_looks_were_used(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = {"A": 0}
    r._elections_turn(600)   # unreadable for a whole wait: its eight looks for that are used
    assert r._duty_looks["A"]["un"] == 0
    r._ton.calls.clear()
    state = {"m": 10_900.0}
    r._ton.moments = lambda now: {"A": state["m"]}
    def after(ton): state["m"] = 0   # the pass at the moment raised on the send: unread again
    r._ton.after = after
    r._elections_turn(600)
    duty = [t for k, t in r._ton.calls if k == "duty"]
    assert duty[:4] == [10_900.0, 10_920.0, 10_940.0, 10_960.0]   # retried on the duty's own looks


def test_flipping_between_unread_and_due_does_not_renew_the_looks(monkeypatch):
    r, clock = _runner(monkeypatch)
    flip = [0]
    def moments(now): flip[0] += 1; return {"A": 0 if flip[0] % 2 else 9_000.0}
    r._ton.moments = moments
    for _ in range(6): r._elections_turn(600)   # an hour
    assert len([1 for k, _ in r._ton.calls if k == "duty"]) <= 3 * LST_DUTY_RETRIES   # the duty's eight, and the unread eight given twice in an hour; it was 72


def test_an_unreadable_controller_gets_its_looks_again_after_half_an_hour(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = {"A": 0}
    for _ in range(3): r._elections_turn(600)
    assert len([1 for k, _ in r._ton.calls if k == "duty"]) == LST_DUTY_RETRIES
    for _ in range(3): r._elections_turn(600)
    assert len([1 for k, _ in r._ton.calls if k == "duty"]) == 2 * LST_DUTY_RETRIES and LST_DUTY_UNREAD_REFILL == 1800


def test_no_wake_while_a_message_of_the_wallet_may_be_on_its_way(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [10_010.0]
    r._ton.after = lambda ton: setattr(ton, "moments", [])
    r._ton.lst_wallet_waited = clock.monotonic() - 5   # the full run ended on a wait that timed out 5 s ago
    r._elections_turn(600)
    assert [t for k, t in r._ton.calls if k == "duty"] == [10_000.0 + LST_DUTY_WALLET_QUIET - 5]
    r._ton.calls.clear(); r._ton.moments = [10_610.0]
    r._elections_turn(600)   # long ago by now: no hold
    assert [t for k, t in r._ton.calls if k == "duty"] == [10_610.0]


def test_a_wake_is_told_in_the_log_at_the_usual_level(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = {"Ef_c1": 10_100.0}
    r._ton.after = lambda ton: setattr(ton, "moments", {})
    r._elections_turn(600)
    assert [t for lvl, t in r._local.logs if lvl == "info" and "lst_duty_wake" in t] == ["lst_duty_wake: start ControllersUpdateValidatorSet for Ef_c1 (due since 10100)"]


def test_the_real_note_feeds_the_real_turn(ton: MyTonCore, monkeypatch):
    sent = _pass(ton, monkeypatch, _data(validator_set_changes_count=2, validator_set_change_time=SET))
    r, clock = _runner(monkeypatch)
    clock.now = SET + HELD + 100.0
    monkeypatch.setattr(ton, "using_liquid_staking", lambda: True); ton.local.db["lst_duty_wake"] = True; ton.local.db["using_controllers"] = [C1]
    passes = []
    real = ton.ControllersUpdateValidatorSet
    monkeypatch.setattr(ton, "ControllersUpdateValidatorSet", lambda: (passes.append(clock.now), real())[1])
    r._ton = ton
    class VM:
        def run_elections(self): ton.ControllersUpdateValidatorSet()
    r._validator_module = VM()
    r._elections_turn(600)
    assert passes[:2] == [SET + HELD + 100.0, SET + HELD + 150.0]   # the full run, then the wake 150 s after the unfreeze


def test_nothing_ends_the_elections_thread(monkeypatch):
    r, clock = _runner(monkeypatch)
    n = []
    def turn(t):
        n.append(1)
        if len(n) == 3: r._local.working = False
        raise RuntimeError("anything")
    r._elections_turn = turn
    r._elections_loop(600)
    assert len(n) == 3 and any("anything" in t for _, t in r._local.logs)


def test_a_duty_done_at_the_second_look_stops_the_looks(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [10_050.0]
    def after(ton):
        if len([1 for k, _ in ton.calls if k == "duty"]) == 2: ton.moments = []
    r._ton.after = after
    r._elections_turn(600)
    assert [t for k, t in r._ton.calls if k == "duty"] == [10_050.0, 10_070.0] and clock.now == 10_600.0


def test_the_next_duty_of_the_same_wait_is_met_too(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = lambda now: {"A": 10_100.0 if now < 10_100.0 else 10_400.0} if now < 10_400.0 else {}
    r._elections_turn(600)
    assert [t for k, t in r._ton.calls if k == "duty"] == [10_100.0, 10_400.0] and clock.now == 10_600.0


def test_a_pass_that_raises_does_not_end_the_turn_early(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [10_100.0]
    def boom(ton): ton.moments = []; raise Exception("lite-client down")
    r._ton.after = boom
    r._elections_turn(600)
    assert clock.now == 10_600.0 and any("lite-client down" in t for _, t in r._local.logs)


def test_moments_that_cannot_be_read_mean_the_plain_wait(monkeypatch):
    r, clock = _runner(monkeypatch)
    def boom(now): raise Exception("x")
    r._ton.moments = boom
    r._elections_turn(600)
    assert clock.sleeps == [600] and any(lvl == "error" and "lst_duty_wake" in t for lvl, t in r._local.logs)


def test_a_wake_does_the_controllers_duties_and_nothing_else(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [10_100.0]
    r._ton.after = lambda ton: setattr(ton, "moments", [])
    r._elections_turn(600)
    assert [k for k, _ in r._ton.calls] == ["full", "duty"]   # run_elections (entry, loan, touch) ran once


def test_turning_the_setting_off_takes_effect_in_the_same_wait(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = lambda now: [m for m in (10_100.0, 10_400.0) if m > now]
    r._ton.after = lambda ton: setattr(ton, "on", False)
    r._elections_turn(600)
    assert [t for k, t in r._ton.calls if k == "duty"] == [10_100.0] and clock.now == 10_600.0


def test_a_stopped_service_leaves_the_turn(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [10_100.0]
    r._ton.after = lambda ton: setattr(r._local, "working", False)
    r._elections_turn(600)
    assert clock.now == 10_100.0


def test_the_loop_never_spins(monkeypatch):
    r, clock = _runner(monkeypatch)
    turns = []
    def turn(t):
        turns.append(clock.now)
        if len(turns) == 3: r._local.working = False
    r._elections_turn = turn   # a turn that returns at once, whatever the reason
    r._elections_loop(600)
    assert turns == [10_000.0, 10_600.0, 11_200.0]


# ---- how the service starts the loop ----

def _start(monkeypatch, db_on, ls=True, db=None):
    r, clock = _runner(monkeypatch, on=db_on, ls=ls)
    r._local.db = dict(db or {})
    import inspect, re
    for n in set(re.findall(r"self\.(_[a-z_0-9]+)[,)]", inspect.getsource(br.BackgroundRunner.run))) - {"_elections_loop"}:
        fn = (lambda: None); fn.__name__ = n; setattr(r, n, fn)
    class Any_:
        def __getattr__(self, n):
            fn = (lambda *a, **k: None); fn.__name__ = n; return fn
    r._stats_collector = Any_(); r._custom_overlay_module = Any_(); r._alert_bot_module = Any_(); r._prometheus_module = Any_()
    vm = Any_(); vm.run_elections = r._validator_module.run_elections; r._validator_module = vm
    r._ton = type('T', (Any_,), {'lst_setting_on': r._ton.lst_setting_on, 'using_liquid_staking': r._ton.using_liquid_staking, 'GetNetworkName': r._ton.GetNetworkName})()
    r._ton.lst_setting_on = lambda name: db_on; r._ton.using_liquid_staking = lambda: ls; r._ton.GetNetworkName = lambda: 'mainnet'
    class End(Exception): pass
    def end(_): raise End()
    clock.sleep = end   # run() ends in a loop that only sleeps
    with pytest.raises(End):
        r.run()   # to its end: every loop the service starts is in the lists
    return r


def test_off_the_service_starts_the_loop_exactly_as_before(monkeypatch):
    r = _start(monkeypatch, False)
    assert ("run_elections", 600) in r._local.cycles and not [t for t in r._local.threads if t[0] == "run_elections"]


def test_without_liquid_staking_the_service_starts_the_loop_exactly_as_before(monkeypatch):
    r = _start(monkeypatch, True, ls=False)
    assert ("run_elections", 600) in r._local.cycles and not [t for t in r._local.threads if t[0] == "run_elections"]


def test_on_there_is_still_one_elections_loop_under_the_same_name(monkeypatch):
    r = _start(monkeypatch, True)
    assert [t for t in r._local.threads if t[0] == "run_elections"] == [("run_elections", "_elections_loop", (600,))]
    assert not [c for c in r._local.cycles if c[0] == "run_elections"]
    assert any("lst_duty_wake" in t for _, t in r._local.logs)


def test_on_the_other_loops_start_as_before(monkeypatch):
    on = _start(monkeypatch, True); off = _start(monkeypatch, False)
    assert len(off._local.cycles) >= 8 and [c for c in off._local.cycles if c[0] != "run_elections"] == on._local.cycles


def test_the_interval_setting_and_the_wake_work_together(monkeypatch):
    r, clock = _runner(monkeypatch)
    r._ton.moments = [10_100.0]
    r._ton.after = lambda ton: setattr(ton, "moments", [])
    r._elections_turn(240)
    assert [t for k, t in r._ton.calls if k == "duty"] == [10_100.0] and clock.now == 10_240.0


# ---- the setting ----

def test_the_setting_is_registered_off_by_default():
    from modules import SETTINGS
    assert SETTINGS["lst_duty_wake"].mode == "liquid-staking" and SETTINGS["lst_duty_wake"].default_value is False


def test_only_true_or_false_can_be_stored(cli, ton: MyTonCore, monkeypatch):
    stored = []
    monkeypatch.setattr(ton, "SetSettings", lambda key, value: stored.append((key, value)))
    for value in ("on", "1", "yes", "240"):
        assert "must be true or false" in cli.execute(f"set lst_duty_wake {value} --force")
    cli.execute("set lst_duty_wake True --force")
    assert stored == [("lst_duty_wake", "true")]
