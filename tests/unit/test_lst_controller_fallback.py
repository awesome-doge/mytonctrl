"""Fork guard — LSP v2: borrow with the other controller when the first one certainly cannot.

Rules checked here:
- off by default, and then GetController's choice is returned without a single extra read;
- only reasons known before anything is sent count: not approved, halted, insolvent, too little of its own;
- a controller with a loan, with a request under way, or a pool that offers nothing never causes a switch;
- the other controller must be in using_controllers, ready, and able to borrow itself;
- nothing about the check can raise.
"""

import inspect

import pytest

from modules import SETTINGS
from mytoncore.mytoncore import MyTonCore

C1, C2 = "Ef_1", "Ef_2"
GOOD = {"state": 0, "halted": 0, "approved": -1, "borrowed_amount": 0}
OFFER = 1654000 * 10**9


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
    monkeypatch.setattr(ton, "GetControllers", lambda: [C1, C2])
    monkeypatch.setattr(ton, "IsControllerReadyToStake", lambda addr: addr in ready)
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


@pytest.mark.parametrize("c1,own", [({"approved": 0}, {}), ({"halted": -1}, {}), ({"state": 5}, {}), ({}, {C1: 1000})])
def test_a_first_controller_that_cannot_borrow_gives_way(ton: MyTonCore, monkeypatch, c1, own):
    _, seen = _setup(ton, monkeypatch, c1=c1, own=own)
    assert ton.controller_able_to_borrow(C1) == C2
    assert [level for level, _ in seen["logs"]] == ["error"] and "using Ef_2" in seen["logs"][0][1]


@pytest.mark.parametrize("c1,offer", [({"borrowed_amount": 1, "approved": 0}, OFFER), ({"state": 1, "approved": 0}, OFFER), ({"state": 3}, OFFER), ({}, -1)])
def test_a_loan_or_a_request_under_way_or_no_offer_never_switches(ton: MyTonCore, monkeypatch, c1, offer):
    _setup(ton, monkeypatch, c1=c1, own={C1: 0}, offer=offer)
    assert ton.controller_able_to_borrow(C1) == C1


@pytest.mark.parametrize("kw", [{"c2": {"approved": 0}}, {"own": {C2: 100}}, {"ready": (C1,)}, {"using": (C1,)}])
def test_an_other_controller_that_cannot_help_is_not_taken(ton: MyTonCore, monkeypatch, kw):
    _setup(ton, monkeypatch, c1={"approved": 0}, **kw)
    assert ton.controller_able_to_borrow(C1) == C1


def test_a_failed_read_never_costs_the_election(ton: MyTonCore, monkeypatch):
    data, seen = _setup(ton, monkeypatch)
    data[C1] = RuntimeError("lite-client")
    assert ton.controller_able_to_borrow(C1) == C1 and seen["logs"][0][0] == "error"


def test_the_election_checks_and_borrows_with_the_same_controller():
    src = inspect.getsource(MyTonCore.ElectionEntry)
    a, b, c = (src.index(x) for x in ('self.controller_able_to_borrow(self.GetController(mode="stake"))', "self.CheckController(controllerAddr)", "self.CreateLoanRequest(controllerAddr)"))
    assert a < b < c
