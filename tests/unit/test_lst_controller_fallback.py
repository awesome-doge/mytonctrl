"""Fork guard — LSP v2: borrow with the other controller when the first one certainly cannot.

Rules checked here:
- off by default, and then GetController's choice is returned without a single extra read;
- only reasons known before anything is sent count: not approved, halted, insolvent, too little of its own;
- a controller with a loan, with a request under way, or a pool that offers nothing never causes a switch;
- the other controller must be in using_controllers, ready, and able to borrow itself;
- a loan taken in this validator set and not staked yet is always finished first, whoever holds it;
- nothing about the check can raise.
"""

import inspect

import pytest

from modules import SETTINGS
from mytoncore.mytoncore import MyTonCore

C1, C2 = "Ef_1", "Ef_2"
SET_START = 1797934856
GOOD = {"state": 0, "halted": 0, "approved": -1, "borrowed_amount": 0, "borrowing_time": SET_START - 90000}
OFFER = 1654000 * 10**9
LOAN = 1900000 * 10**9


def _setup(ton: MyTonCore, monkeypatch, c1=None, c2=None, own=None, ready=(C1, C2), using=(C1, C2), offer=OFFER, on=True):
    data = {C1: {**GOOD, **(c1 or {})}, C2: {**GOOD, **(c2 or {})}}
    own = {C1: 13000, C2: 10000, **(own or {})}
    seen = {"required": [], "logs": [], "reads": 0}
    ton.local.db.update(min_loan=960000, max_loan=3055000, max_interest_percent=0.17, using_controllers=list(using), lst_controller_fallback=on)

    def read(addr):
        seen["reads"] += 1
        if isinstance(data[addr], Exception):
            raise data[addr]
        return data[addr]
    monkeypatch.setattr(ton, "GetControllerData", read)
    monkeypatch.setattr(ton, "get_config_34", lambda *a, **kw: type("S", (), {"start_work_time": SET_START})())
    monkeypatch.setattr(ton, "GetControllers", lambda: [C1, C2])
    monkeypatch.setattr(ton, "IsControllerReadyToStake", lambda addr: addr in ready)
    monkeypatch.setattr(ton, "GetController", lambda mode: next(a for a in (C1, C2) if a in ready))
    monkeypatch.setattr(ton, "calculate_loan_amount", lambda *a: offer)
    # controller.func required_balance_for_loan: 43.03 + 101 + loan * interest
    monkeypatch.setattr(ton, "GetControllerRequiredBalanceForLoan", lambda addr, loan, interest: seen["required"].append(loan) or (
        144030000000 + loan * 10**9 * interest // 16777216, own[addr] * 10**9))
    monkeypatch.setattr(ton.local, "add_log", lambda text, level="info": seen["logs"].append((level, text)))
    return data, seen


def test_registered_and_off_by_default():
    assert SETTINGS["lst_controller_fallback"].mode == "liquid-staking" and SETTINGS["lst_controller_fallback"].default_value is False


@pytest.mark.parametrize("on", [False, None, "true", 0])
def test_off_nothing_is_read_and_the_choice_stands(ton: MyTonCore, monkeypatch, on):
    _, seen = _setup(ton, monkeypatch, c1={"approved": 0}, on=on)
    assert ton.controller_able_to_borrow(C1) == C1 and seen["reads"] == 0


def test_only_true_or_false_can_be_stored(cli, ton: MyTonCore, monkeypatch):
    stored = []
    monkeypatch.setattr(ton, "SetSettings", lambda key, value: stored.append((key, value)))
    assert "must be true or false" in cli.execute("set lst_controller_fallback on --force")
    cli.execute("set lst_controller_fallback True --force")
    assert stored == [("lst_controller_fallback", "true")]


def test_a_working_first_controller_is_kept(ton: MyTonCore, monkeypatch):
    _, seen = _setup(ton, monkeypatch)
    assert ton.controller_able_to_borrow(C1) == C1 and seen["logs"] == [] and seen["required"] == [1654000]


@pytest.mark.parametrize("c1,own", [({"approved": 0}, {}), ({"halted": -1}, {}), ({}, {C1: 1000}),
                                    ({"state": 5, "borrowed_amount": LOAN}, {}), ({"state": 3, "halted": -1, "borrowed_amount": LOAN}, {})])   # controller.func: insolvent always still owes
def test_a_first_controller_that_cannot_borrow_gives_way(ton: MyTonCore, monkeypatch, c1, own):
    _, seen = _setup(ton, monkeypatch, c1=c1, own=own)
    assert ton.controller_able_to_borrow(C1) == C2
    assert [level for level, _ in seen["logs"]] == ["error"] and "using Ef_2" in seen["logs"][0][1]


@pytest.mark.parametrize("c1,offer", [({"borrowed_amount": LOAN, "approved": 0}, OFFER), ({"state": 1, "approved": 0}, OFFER), ({"state": 3}, OFFER), ({}, -1)])
def test_a_loan_or_a_request_under_way_or_no_offer_never_switches(ton: MyTonCore, monkeypatch, c1, offer):
    _setup(ton, monkeypatch, c1=c1, own={C1: 0}, offer=offer)
    assert ton.controller_able_to_borrow(C1) == C1


@pytest.mark.parametrize("kw", [{"c2": {"approved": 0}}, {"own": {C2: 100}}, {"ready": (C1,)}, {"using": (C1,)}])
def test_an_other_controller_that_cannot_help_is_not_taken(ton: MyTonCore, monkeypatch, kw):
    _setup(ton, monkeypatch, c1={"approved": 0}, **kw)
    assert ton.controller_able_to_borrow(C1) == C1


@pytest.mark.parametrize("c1", [{"approved": 0}, {}])
@pytest.mark.parametrize("c2", [{"borrowed_amount": LOAN, "borrowing_time": SET_START + 40000}, {"borrowed_amount": LOAN, "borrowing_time": SET_START + 40000, "state": 2}, {"state": 1}])
def test_a_run_that_stopped_between_loan_and_stake_goes_on_with_the_same_controller(ton: MyTonCore, monkeypatch, c1, c2):
    """The pool then offers the first one nothing (-1), or a small rest it could borrow as a second loan."""
    for offer in (-1, 1000000 * 10**9):
        _setup(ton, monkeypatch, c1=c1, c2=c2, offer=offer)
        assert ton.controller_to_stake() == C2


@pytest.mark.parametrize("c2", [{"borrowed_amount": LOAN, "borrowing_time": SET_START - 1}, {"borrowed_amount": LOAN, "borrowing_time": SET_START + 40000, "state": 3}])
def test_an_old_loan_or_an_accepted_stake_does_not_hold_the_first_controller_back(ton: MyTonCore, monkeypatch, c2):
    _setup(ton, monkeypatch, c2=c2)
    assert ton.controller_to_stake() == C1


def test_a_failed_read_never_costs_the_election(ton: MyTonCore, monkeypatch):
    data, seen = _setup(ton, monkeypatch)
    data[C1] = RuntimeError("lite-client")
    assert ton.controller_able_to_borrow(C1) == C1 and seen["logs"][0][0] == "error"


def test_the_election_checks_and_borrows_with_the_same_controller():
    src = inspect.getsource(MyTonCore.ElectionEntry)
    a, b, c = (src.index(x) for x in ("self.controller_to_stake()", "self.CheckController(controllerAddr)", "self.CreateLoanRequest(controllerAddr)"))
    assert a < b < c


@pytest.mark.parametrize("own,planned,want", [
    ({C1: 1700, C2: 1900}, True, C2),    # only the second one can take min_loan (about 1,776 at 960,000)
    ({C1: 1900, C2: 1900}, True, C1),    # both can take a part: the usual order
    ({C1: 1700, C2: 1700}, True, C1),    # nobody can: the choice stands
    ({C1: 1900, C2: 10000}, True, C2),   # the whole is better than a part
    ({C1: 1700, C2: 1900}, False, C1),   # without the planned loan the whole would be asked for and refused
])
def test_when_nobody_can_take_the_whole_whoever_can_take_a_part_does(ton: MyTonCore, monkeypatch, own, planned, want):
    _setup(ton, monkeypatch, own=own)
    ton.local.db.update(lst_exact_loan=True, lst_two_controllers=planned, lst_loan_reserve=4000 if planned else 0)
    assert ton.controller_able_to_borrow(C1) == want


def test_own_funds_exactly_enough_are_enough(ton: MyTonCore, monkeypatch):
    _setup(ton, monkeypatch)
    monkeypatch.setattr(ton, "GetControllerRequiredBalanceForLoan", lambda addr, loan, interest: (5 * 10**9, 5 * 10**9))
    assert ton.why_controller_cannot_borrow(C1) is None


def test_what_is_left_of_a_written_off_loan_is_not_a_loan_of_this_set(ton: MyTonCore, monkeypatch):
    """C1 insolvent, written off, topped up: the pool refuses the rest, and the bounce makes its borrowing_time now."""
    _, seen = _setup(ton, monkeypatch, c1={"borrowed_amount": 16892 * 10**9, "borrowing_time": SET_START + 100})
    assert ton.controller_to_stake() == C2 and "still owes 16892" in seen["logs"][0][1]


def test_the_holder_of_a_loan_goes_on_though_stopped_or_sent_back_by_the_elector(ton: MyTonCore, monkeypatch):
    held = {"borrowed_amount": LOAN, "borrowing_time": SET_START + 100}
    _setup(ton, monkeypatch, c1={"state": 3, "borrowed_amount": LOAN}, c2=held, ready=())
    monkeypatch.setattr(ton, "GetController", lambda mode: (_ for _ in ()).throw(Exception("not found or not ready")))
    assert ton.controller_to_stake() == C2
    ton.local.db["lst_controller_fallback"] = False
    with pytest.raises(Exception, match="not ready"):
        ton.controller_to_stake()


@pytest.mark.parametrize("answer", [RuntimeError("lite-client"), None])
def test_an_unreadable_controller_costs_three_loops_and_never_the_election(ton: MyTonCore, monkeypatch, answer):
    data, _ = _setup(ton, monkeypatch, c1={"approved": 0})
    data[C2] = answer   # it may hold a loan: C1 must not borrow a second one because of one failed read
    for _ in range(3):
        with pytest.raises(Exception):
            ton.controller_to_stake()
    assert ton.controller_to_stake() == C1
    data[C2] = {**GOOD, "borrowed_amount": LOAN, "borrowing_time": SET_START + 100}
    assert ton.controller_to_stake() == C2
    data[C2] = answer
    with pytest.raises(Exception):   # an answer starts the count again
        ton.controller_to_stake()


NEXT = SET_START + 65536


@pytest.mark.parametrize("data,staked", [
    ({"state": 3, "stake_at": NEXT}, True), ({"state": 2, "stake_at": NEXT}, True),
    ({"state": 3, "stake_at": SET_START}, False),   # validating now: normal turns of two
    ({"state": 0, "stake_at": NEXT}, False),        # the elector sent it back
])
def test_a_stake_for_this_election_is_seen_on_the_controller(ton: MyTonCore, monkeypatch, data, staked):
    _setup(ton, monkeypatch, c1=data)
    assert ton.controller_already_staked(NEXT) is staked


@pytest.mark.parametrize("answer", [RuntimeError("lite-client"), None])
def test_an_unreadable_controller_may_have_the_stake(ton: MyTonCore, monkeypatch, answer):
    """Random story 1284: the elector's list was old and the one read of C1 failed right after its stake; C2 borrowed too."""
    chain, _ = _setup(ton, monkeypatch, c1={"state": 3, "stake_at": NEXT})
    chain[C2] = answer
    assert ton.controller_already_staked(NEXT) is True   # the other one answers and has it
    chain[C1], chain[C2] = answer, dict(GOOD)
    for _ in range(2):
        for _ in range(3):
            with pytest.raises(Exception, match="may already have a stake"):
                ton.controller_already_staked(NEXT)
        assert ton.controller_already_staked(NEXT) is False
        chain[C1] = dict(GOOD)
        assert ton.controller_already_staked(NEXT) is False   # an answer starts the count again
        chain[C1] = answer


def test_nobody_borrows_after_a_stake_whatever_the_electors_list_says():
    source = inspect.getsource(MyTonCore.ElectionEntry)
    assert source.index("controller_already_staked(startWorkTime)") < source.index("self.controller_to_stake()") < source.index("self.CreateLoanRequest(")


@pytest.mark.parametrize("left,on,sent", [(119, True, False), (121, True, True), (119, False, True)])
def test_no_new_loan_in_the_last_two_minutes(ton: MyTonCore, monkeypatch, left, on, sent):
    _setup(ton, monkeypatch, on=on)
    monkeypatch.setattr("mytoncore.mytoncore.time.time", lambda: 1000.0)
    monkeypatch.setattr(ton, "get_config_34", lambda *a, **kw: type("S", (), {"start_work_time": 0, "end_work_time": 1000 + 8192 + left})())
    monkeypatch.setattr(ton, "get_config_15", lambda *a, **kw: type("S", (), {"elections_end_before": 8192})())
    ton.local.db["lst_exact_loan"] = True
    monkeypatch.setattr(ton, "exact_loan", lambda *a: (_ for _ in ()).throw(RuntimeError("got there")))
    with pytest.raises(Exception, match="got there" if sent else "too late to borrow"):
        ton.CreateLoanRequest(C1)


def test_a_loan_already_there_is_staked_in_the_last_two_minutes(ton: MyTonCore, monkeypatch):
    _setup(ton, monkeypatch, c1={"borrowed_amount": LOAN})
    monkeypatch.setattr(ton, "get_config_34", lambda *a, **kw: type("S", (), {"start_work_time": 0, "end_work_time": 0})())
    assert ton.CreateLoanRequest(C1) is None


@pytest.mark.parametrize("c1", [{"halted": -1}, {"approved": 0}])
def test_of_two_holders_the_one_that_can_stake_goes_on(ton: MyTonCore, monkeypatch, c1):
    held = {"borrowed_amount": LOAN, "borrowing_time": SET_START + 100}
    _setup(ton, monkeypatch, c1={**held, **c1}, c2=held)
    assert ton.controller_to_stake() == C2
    _setup(ton, monkeypatch, c1=held, c2=held)
    assert ton.controller_to_stake() == C1
