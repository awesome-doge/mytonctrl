"""Fork guard — LSP v2: the size of a loan with two controllers and a reserve for instant withdrawals.

Rules checked here:
- both settings off: the exact loan is what it was, and nothing more is read;
- the reserve stays in the pool at every loan; a limit that already leaves more is not lowered further;
- half is borrowed only when one controller cannot hold everything and the other holds nothing and can borrow;
- anything unreadable gives the exact loan without the two settings, never a lost election.
"""

import pytest

from modules import SETTINGS
from mytoncore.mytoncore import MyTonCore

G = 10**9
C1, C2 = "Ef_1", "Ef_2"
plan = MyTonCore.loan_plan
REST = {"state": 0, "halted": 0, "approved": -1, "borrowed_amount": 0}


@pytest.mark.parametrize("args,want", [
    # loan offered, balance, total, queued, pool_max, reserve, cushion, split
    ((2101302, 2105414, 2105414, 0, 3060000, 4000, 1000, True), 2101302),    # the 1/512 the pool keeps back is already more than the reserve
    ((3060000, 4000000, 4000000, 0, 3060000, 4000, 1000, True), 1998000),    # over the limit: half of what is left after the reserve
    ((3060000, 4000000, 4000000, 0, 3060000, 4000, 1000, False), 3060000),   # the other one cannot, or lends already: everything
    ((2000000, 2002010, 4000000, 0, 3060000, 4000, 1000, False), 1998000),   # the second half leaves the reserve
    ((3058000, 3064000, 3064000, 0, 3060000, 4000, 1000, True), 3058000),    # exactly the limit is still one controller
    ((3058001, 3064011, 3064001, 0, 3060000, 4000, 1000, True), 1530001),
    ((2090000, 2105414, 2105414, 10000, 3060000, 4000, 1000, True), 2090000),
    ((2095404, 2105414, 2105414, 10000, 3060000, 4000, 1000, True), 2090404),
    ((2095404, 2105414, 2105414, 10000, 3060000, 500, 1000, True), 2093904),  # a queued withdrawal keeps its cushion besides the reserve
    ((2095404, 2105414, 2105414, 10000, 3060000, 0, 1000, False), 2094404),   # no reserve: as before
])
def test_the_plan(args, want):
    assert plan(*args) == want


def test_a_half_under_min_loan_is_not_split():
    assert plan(3060000, 3110000, 3110000, 0, 3060000, 4000, 1000, True, 1600000) == 3060000
    assert plan(3060000, 3110000, 3110000, 0, 3060000, 4000, 1000, True, 1553000) == 1553000


def _node(ton: MyTonCore, monkeypatch, total=4000000, balance=None, other=None, own=10000, others=None, two=True, reserve=4000, queued=0, stop=(), using=(C1, C2)):
    logs, reads = [], []
    ton.local.db.update(lst_two_controllers=two, lst_loan_reserve=reserve, max_interest_percent=0.17, max_loan=3060000, stop_controllers_list=list(stop), using_controllers=list(using))
    monkeypatch.setattr(ton, "get_liquid_pool_storage", lambda: {"prev_active": 1, "prev_borrowed": 0, "interest_rate": 0, "requested_for_withdrawal": queued * G, "total_balance": total * G, "supply": total * G, "max_loan_per_validator": 3060000 * G})
    monkeypatch.setattr(ton, "GetLiquidPoolAddr", lambda: "EQpool")

    def account(addr):
        reads.append(addr)
        if isinstance(balance, Exception):
            raise balance
        return type("A", (), {"balance": float(total if balance is None else balance)})()
    monkeypatch.setattr(ton, "GetAccount", account)
    monkeypatch.setattr(ton, "GetControllers", lambda: [C1, C2])
    monkeypatch.setattr(ton, "GetControllerData", lambda addr: reads.append(addr) or (None if other == "unreadable" else {**REST, **(other or {})}))
    monkeypatch.setattr(ton, "GetControllerRequiredBalanceForLoan", lambda addr, loan, interest: (144 * G + loan * G * interest // 16777216, (own if others is None or addr != C2 else others) * G))
    monkeypatch.setattr(ton.local, "add_log", lambda text, level="info": logs.append((level, text)))
    return logs, reads


def test_the_hosts_own_limit_counts_too(ton: MyTonCore, monkeypatch):
    """Host 2,040,000, pool 3,060,000, total 2.96M: one would leave 920,000, too little for the other one, for good."""
    _node(ton, monkeypatch, total=2960000)
    ton.local.db["max_loan"] = 2040000
    assert _loan(ton, offer=2040000) == 1478000


def test_short_own_funds_borrow_what_they_allow(ton: MyTonCore, monkeypatch):
    _node(ton, monkeypatch, total=6111000, own=4700, stop=(C2,))
    loan = _loan(ton)
    assert loan < 3060000 and 144 * G + loan * G * 28521 // 16777216 <= 4700 * G < 144 * G + (loan + 2) * G * 28521 // 16777216
    _node(ton, monkeypatch, total=6111000, own=1000, stop=(C2,))
    with pytest.raises(Exception, match="below min_loan"):
        _loan(ton)


def _loan(ton, offer=3060000, who=C1):
    return ton.exact_loan(offer * G, 960000, who)


def test_registered_and_off_by_default():
    assert SETTINGS["lst_two_controllers"].default_value is False and SETTINGS["lst_loan_reserve"].default_value == 0


def test_only_sensible_values_can_be_stored(cli, ton: MyTonCore, monkeypatch):
    stored = []
    monkeypatch.setattr(ton, "SetSettings", lambda key, value: stored.append((key, value)))
    for bad in ("-1", "4000.5", "many", "100001", "0100", "²"):
        assert "must be a whole number" in cli.execute(f"set lst_loan_reserve {bad} --force")
    assert "must be true or false" in cli.execute("set lst_two_controllers on --force")
    assert stored == []
    cli.execute("set lst_loan_reserve 4000 --force")
    assert stored == [("lst_loan_reserve", "4000")]


def test_both_off_is_the_loan_as_it_was_and_nothing_more_is_read(ton: MyTonCore, monkeypatch):
    _, reads = _node(ton, monkeypatch, two=False, reserve=0)
    assert _loan(ton) == 3060000 and reads == []


def test_over_the_limit_the_other_one_gets_half(ton: MyTonCore, monkeypatch):
    _node(ton, monkeypatch)
    assert _loan(ton) == 1998000 and _loan(ton, who=C2) == 1998000


@pytest.mark.parametrize("kw", [{"other": {"approved": 0}}, {"other": {"halted": -1}}, {"other": {"state": 3, "borrowed_amount": 1}}, {"other": {"state": 5}}, {"other": {"state": 0, "borrowed_amount": 1}},
                                {"others": 1000}, {"stop": (C2,)}, {"using": (C1,)}, {"two": False}])
def test_everything_is_borrowed_when_the_other_one_lends_or_cannot(ton: MyTonCore, monkeypatch, kw):
    _node(ton, monkeypatch, **kw)
    assert _loan(ton) == 3060000


@pytest.mark.parametrize("kw", [{"balance": Exception("lite-client")}, {"balance": 0}, {"other": "unreadable"}])
def test_an_unreadable_chain_gives_the_plain_exact_loan(ton: MyTonCore, monkeypatch, kw):
    logs, _ = _node(ton, monkeypatch, **kw)
    assert _loan(ton) == 3060000 and any(level == "error" and "could not plan the loan" in text for level, text in logs)
    _node(ton, monkeypatch, queued=5, **kw)
    assert _loan(ton) == 3059000


@pytest.mark.parametrize("value", [True, "4000", 4000.0, -1, 100001])
def test_a_reserve_that_is_not_a_whole_number_is_none(ton: MyTonCore, value):
    ton.local.db["lst_loan_reserve"] = value
    assert ton.loan_reserve() == 0


def test_own_funds_that_cannot_be_read_leave_the_plan_as_it_is(ton: MyTonCore, monkeypatch):
    """Not the pool's offer: that would take the other controller's half and leave it too little to borrow."""
    logs, _ = _node(ton, monkeypatch)
    ok = ton.GetControllerRequiredBalanceForLoan
    monkeypatch.setattr(ton, "GetControllerRequiredBalanceForLoan", lambda addr, *a: ok(addr, *a) if addr == C2 else (_ for _ in ()).throw(RuntimeError("lite-client")))
    assert _loan(ton) == 1998000 and any("asking for the plan" in text for _, text in logs)


# ---- no loan while a repaid round still counts (random stories 2504, 1506 and 2418 of 2026-12-23: the pool stopped) ------------

SET = 1798361517


def _round(ton, monkeypatch, *, active=0, borrowed=2000000, hash_="new", state={"set": SET, "base": "old", "attempts": 0}, touch=True, set_=SET, **kw):
    logs, _ = _node(ton, monkeypatch, two=False, **kw)
    pool = {**ton.get_liquid_pool_storage(), "prev_active": active, "prev_borrowed": borrowed * G, "saved_validator_set_hash": hash_}
    monkeypatch.setattr(ton, "get_liquid_pool_storage", lambda: pool)

    def config():
        if isinstance(set_, Exception):
            raise set_
        return type("C", (), {"start_work_time": set_})()
    monkeypatch.setattr(ton, "get_config_34", config)
    ton.local.db.update(lst_pool_touch=touch, lst_pool_touch_state=state)
    return logs


@pytest.mark.parametrize("kw", [
    {},                                                               # the round changed in this set, then the last loan came back
    {"hash_": "old", "state": {"set": SET, "base": "old", "attempts": 1}},   # it changed before the node's first look: the touch did nothing
    {"state": {"set": SET - 65536, "base": "old", "attempts": 0}},    # first loop of a set: the look comes at its end
    {"state": None}, {"state": "x"},
])
def test_no_loan_while_the_repaid_round_still_counts(ton: MyTonCore, monkeypatch, kw):
    _round(ton, monkeypatch, **kw)
    with pytest.raises(Exception, match="counts its money twice"):
        _loan(ton)


@pytest.mark.parametrize("kw", [
    {"active": 1},                                                    # the other one still has its loan: normal turns of two
    {"borrowed": 0},                                                  # nothing was lent in that round
    {"hash_": "old"},                                                 # the loan request itself changes the round
])
def test_the_loan_goes_out_in_every_normal_state(ton: MyTonCore, monkeypatch, kw):
    _round(ton, monkeypatch, **kw)
    assert _loan(ton) == 3060000


@pytest.mark.parametrize("kw", [{"touch": False}, {"reserve": 0}])
def test_the_guard_needs_the_touch_and_the_reserve(ton: MyTonCore, monkeypatch, kw):
    _round(ton, monkeypatch, **kw)
    assert _loan(ton) == 3060000


def test_an_unreadable_validator_set_does_not_cost_the_loan(ton: MyTonCore, monkeypatch):
    logs = _round(ton, monkeypatch, set_=Exception("lite-client"))
    assert _loan(ton) == 3060000 and any("lending as usual" in text for _, text in logs)


def test_the_leftover_limit_is_never_above_min_loan(ton: MyTonCore):
    ton.local.db["min_loan"] = 41000
    assert ton.leftover_limit() == 41000 * G
    ton.local.db["min_loan"] = 960000
    assert ton.leftover_limit() == 100000 * G
