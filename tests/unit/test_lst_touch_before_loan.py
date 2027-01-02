"""Fork guard — LSP v2: a loan request is never the message that changes the pool's round.

Background (pKTON pool and controllers, mainnet state of 2027-01-01, replayed with this node's own election loop):
the pool changes its round inside the first message after a validator-set change and pays the round's fee and the
queued withdrawals there. When that message is a loan request for all the pool has left, the transaction fails after
the pool accepted the request; the controller then waits for an answer that never comes until the governance multisig
frees it (two orders, 48 hours). lst_pool_touch alone did not prevent it: the touch is the last step of the loop, so
in the first loop after an outage, or after a pool answer that could not be read, the loan request went out first.

Rules checked here:
- with lst_pool_touch off nothing is read and the request goes out as before;
- the request goes out when the pool cannot change its round (a borrower of the round to close is out, or halted),
  when a staked controller proves the pool already has this validator set's hash, when this node saw the hash move in
  this set, or when a touch of this set left the wallet in an earlier loop;
- otherwise the touch is sent first and no loan request in that loop; the touch is not sent a second time at the end
  of the same loop;
- a pool or a controller that cannot be read means no loan request in that loop, and it is said.
"""

import pytest

from modules.validator import ValidatorModule
from mytoncore.mytoncore import MyTonCore

C1, C2 = "Ef_1", "Ef_2"
SET = 1799048968
OLD, NEW = (7 << 128) + 11, (9 << 128) + 13          # the pool's hash of the set before, and of this one
IDLE = {"state": 0, "halted": 0, "approved": -1, "borrowed_amount": 0, "borrowing_time": SET - 90000, "stake_at": 0,
        "saved_validator_set_hash": 5, "validator_set_change_time": SET - 70000, "approver_set_profit_share": 16273900}
STAKED_THIS_SET = {**IDLE, "state": 3, "borrowed_amount": 2200000 * 10**9, "saved_validator_set_hash": NEW >> 128, "validator_set_change_time": SET + 300}
STAKED_NOT_UPDATED = {**STAKED_THIS_SET, "saved_validator_set_hash": OLD >> 128, "validator_set_change_time": SET - 65536 + 300}


def _pool(hash_, prev_active=0, halted=False):
    return {"halted": halted, "prev_active": prev_active, "prev_round": 688, "prev_borrowed": 0, "cur_round": 689, "cur_active": 1, "cur_borrowed": 2200000 * 10**9,
            "interest_rate": 10405, "requested_for_withdrawal": 104166 * 10**9, "saved_validator_set_hash": hash_, "total_balance": 4230204 * 10**9, "supply": 4406463 * 10**9,
            "max_loan_per_validator": 2506300 * 10**9, "disbalance_tolerance": 30}


def _setup(ton: MyTonCore, monkeypatch, pool, c1=IDLE, c2=IDLE, touch=True, state=None):
    seen = {"sent": [], "logs": [], "pool_reads": 0}
    ton.local.db.update(min_loan=1, max_loan=2200000, max_interest_percent=0.17, accept_profit_share=True, using_controllers=[C1, C2])
    for name in ("lst_exact_loan", "lst_controller_fallback", "lst_two_controllers", "lst_loan_reserve", "lst_pool_touch_state"):
        ton.local.db.pop(name, None)
    ton.local.db["lst_pool_touch"] = touch
    if state is not None:
        ton.local.db["lst_pool_touch_state"] = state
    ton.__dict__.pop("lst_touch_done_in_this_loop", None)
    ton.__dict__.pop("unread", None)
    data = {C1: c1, C2: c2}

    def read_pool():
        seen["pool_reads"] += 1
        if isinstance(pool, Exception):
            raise pool
        return dict(pool)

    def read(addr):
        if isinstance(data[addr], Exception):
            raise data[addr]
        return data[addr]
    monkeypatch.setattr(ton, "get_liquid_pool_storage", read_pool)
    monkeypatch.setattr(ton, "GetControllerData", read)
    monkeypatch.setattr(ton, "GetControllers", lambda: [C1, C2])
    monkeypatch.setattr(ton, "get_config_34", lambda *a, **kw: type("S", (), {"start_work_time": SET, "end_work_time": SET + 65536})())
    monkeypatch.setattr(ton, "GetLiquidPoolAddr", lambda: "pool")
    monkeypatch.setattr(ton, "calculate_loan_amount", lambda *a: 2031711 * 10**9)
    monkeypatch.setattr(ton, "GetControllerRequiredBalanceForLoan", lambda addr, loan, interest: (0, 1))
    monkeypatch.setattr(ton, "GetValidatorWallet", lambda: type("W", (), {"name": "wallet_001"})())
    monkeypatch.setattr(ton.fift, "run", lambda args, **kw: None)
    def sign(wallet, path, dest, coins, **kw):
        wallet.seqno = 41                                  # as get_seqno leaves it when the message is signed
        return ("loan" if "loan_request" in path else "touch", dest, coins)

    def accepted(signed, wallet=None, **kw):
        wallet.seqno += seen.get("seqno_step", 1)          # as WaitTransaction leaves it
        seen["sent"].append(signed[0])
    monkeypatch.setattr(ton, "SignBocWithWallet", sign)
    monkeypatch.setattr(ton, "SendFile", accepted)
    monkeypatch.setattr(ton, "WaitLoan", lambda addr: None)
    monkeypatch.setattr(ton.local, "add_log", lambda text, level="info": seen["logs"].append((level, text)))
    monkeypatch.setattr(ton.local, "save", lambda *a, **kw: None)
    return seen


def test_touch_off_nothing_is_read_and_the_request_goes_out_as_before(ton: MyTonCore, monkeypatch):
    for off in (False, None, "true", 0):
        seen = _setup(ton, monkeypatch, RuntimeError("must not be read"), touch=off)
        ton.CreateLoanRequest(C2)
        assert seen["sent"] == ["loan"] and seen["pool_reads"] == 0


def test_the_case_replayed_on_pkton_the_touch_goes_first_and_the_loan_waits_one_loop(ton: MyTonCore, monkeypatch):
    """C1 has its stake and has not updated its hash yet (the node was down over the set change); a withdrawal is queued;
    C2 is free. Before: loan request, failed pool transaction, C2 locked. Now: touch, and the loan in the next loop."""
    seen = _setup(ton, monkeypatch, _pool(OLD), c1=STAKED_NOT_UPDATED)
    with pytest.raises(Exception, match="The touch comes first, the loan in the next loop"):
        ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["touch"]
    assert ton.local.db["lst_pool_touch_state"] == {"set": SET, "base": str(OLD), "attempts": 1, "delivered": True}
    ton.TouchLiquidPoolAfterSetChange()              # the end of the same loop: not a second touch
    assert seen["sent"] == ["touch"]
    # next loop: C1's hash update and the touch have landed
    seen = _setup(ton, monkeypatch, _pool(NEW, prev_active=1), c1=STAKED_THIS_SET, state=ton.local.db["lst_pool_touch_state"])
    ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["loan"]


def test_a_staked_controller_with_this_sets_hash_decides(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, _pool(NEW), c1=STAKED_THIS_SET)                 # same hash: the pool is in this set
    ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["loan"]
    seen = _setup(ton, monkeypatch, _pool(OLD), c1=STAKED_THIS_SET)                 # the pool is a set behind and can change: touch first
    with pytest.raises(Exception, match="the pool still has the validator set before this one"):
        ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["touch"]
    # even when the node's own notes say a touch left: the controller's hash is the chain's word
    seen = _setup(ton, monkeypatch, _pool(OLD), c1=STAKED_THIS_SET, state={"set": SET, "base": str(OLD), "attempts": 1, "delivered": True})
    with pytest.raises(Exception, match="the pool still has the validator set before this one"):
        ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["touch"]


def test_a_borrower_of_the_round_to_close_is_out_or_the_pool_is_halted_the_request_goes(ton: MyTonCore, monkeypatch):
    """Two controllers taking turns: at the loan the other one's repayment has just changed the round or is about to; nothing is paid in the request."""
    for pool in (_pool(OLD, prev_active=1), _pool(OLD, halted=True)):
        seen = _setup(ton, monkeypatch, pool, c1=STAKED_NOT_UPDATED)
        ton.CreateLoanRequest(C2)
        assert seen["sent"] == ["loan"]


def test_no_staked_controller_the_nodes_own_notes_of_this_set_decide(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, _pool(NEW), state={"set": SET, "base": str(OLD), "attempts": 0})        # the hash moved since the first look (a repayment)
    ton.CreateLoanRequest(C1)
    assert seen["sent"] == ["loan"]
    seen = _setup(ton, monkeypatch, _pool(NEW), state={"set": SET, "base": str(NEW), "attempts": 1, "delivered": True})   # first look after the change; a touch left earlier
    ton.CreateLoanRequest(C1)
    assert seen["sent"] == ["loan"]
    for state in (None, {"set": SET - 65536, "base": str(OLD), "attempts": 1, "delivered": True}, {"set": SET, "base": str(OLD), "attempts": 0}):
        seen = _setup(ton, monkeypatch, _pool(OLD), state=state)                                           # nothing known about this set: touch first
        with pytest.raises(Exception, match="has not been seen to change its round"):
            ton.CreateLoanRequest(C1)
        assert seen["sent"] == ["touch"]


def test_a_touch_that_did_not_leave_the_wallet_does_not_open_the_way(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, _pool(OLD))

    def timeout(signed, wallet=None, **kw):
        seen["sent"].append(signed[0])
        raise Exception("WaitTransaction error: time out")
    monkeypatch.setattr(ton, "SendFile", timeout)
    for attempt in (1, 2):
        with pytest.raises(Exception, match="The touch comes first"):
            ton.CreateLoanRequest(C1)
        ton.__dict__.pop("lst_touch_done_in_this_loop", None)          # the next loop
        assert seen["sent"] == ["touch"] * attempt and "delivered" not in ton.local.db["lst_pool_touch_state"]


@pytest.mark.parametrize("pool, c1", [(ValueError("get_pool_full_data_raw: 33 entries, expected 34"), IDLE), (_pool(OLD), RuntimeError("lite-client")), (_pool(OLD), None)])
def test_what_cannot_be_read_means_no_loan_request_in_that_loop_and_it_is_said(ton: MyTonCore, monkeypatch, pool, c1):
    seen = _setup(ton, monkeypatch, pool, c1=c1)
    with pytest.raises(Exception, match="could not be checked .* no loan request in this loop"):
        ton.CreateLoanRequest(C2)
    assert "loan" not in seen["sent"]


def test_a_controller_that_already_has_a_loan_is_not_held_back(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, RuntimeError("must not be read"), c2={**IDLE, "borrowed_amount": 2031711 * 10**9})
    ton.CreateLoanRequest(C2)
    assert seen["sent"] == [] and seen["pool_reads"] == 0 and any("past loan found" in text for _, text in seen["logs"])


def test_in_the_election_loop_the_touch_is_sent_once_and_the_error_is_the_loops_error(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, _pool(OLD), c1=STAKED_NOT_UPDATED)
    monkeypatch.setattr(ton, "using_pool", lambda: False)
    monkeypatch.setattr(ton, "using_liquid_staking", lambda: True)
    monkeypatch.setattr(ton, "using_validator", lambda: True)
    monkeypatch.setattr(ton, "ControllersUpdateValidatorSet", lambda: None)
    monkeypatch.setattr(ton, "RecoverStake", lambda: None)
    monkeypatch.setattr(ton, "ElectionEntry", lambda: ton.CreateLoanRequest(C2))
    with pytest.raises(Exception, match="The touch comes first"):
        ValidatorModule(ton, ton.local).run_elections()
    assert seen["sent"] == ["touch"]


# ---- follow-ups of the review of 2027-01-01 ----

def test_a_controller_staked_at_the_very_start_of_this_set_is_proof(ton: MyTonCore, monkeypatch):
    """A stake writes the set's own start time into the controller: equal, not later."""
    at_start = {**STAKED_THIS_SET, "validator_set_change_time": SET}
    seen = _setup(ton, monkeypatch, _pool(NEW), c1=at_start)
    ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["loan"]
    seen = _setup(ton, monkeypatch, _pool(OLD), c1=at_start)
    with pytest.raises(Exception, match="the pool still has the validator set before this one"):
        ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["touch"]


def test_the_attempts_of_this_set_are_used_up_no_loan_and_the_error_does_not_promise_a_touch(ton: MyTonCore, monkeypatch):
    used_up = {"set": SET, "base": str(OLD), "attempts": MyTonCore.LST_POOL_TOUCH_ATTEMPTS}
    seen = _setup(ton, monkeypatch, _pool(OLD), state=used_up)
    with pytest.raises(Exception, match="No touch was sent in this loop") as e:
        ton.CreateLoanRequest(C1)
    assert seen["sent"] == [] and "The touch comes first" not in str(e.value)
    ton.TouchLiquidPoolAfterSetChange()                       # the end of the same loop
    with pytest.raises(Exception, match="No touch was sent in this loop"):   # and every later loop of that set
        ton.CreateLoanRequest(C1)
    assert seen["sent"] == []
    # the round is seen to change (a repayment, somebody's deposit): the loan goes
    seen = _setup(ton, monkeypatch, _pool(NEW), state={**used_up, "attempts": MyTonCore.LST_POOL_TOUCH_ATTEMPTS + 1})
    ton.CreateLoanRequest(C1)
    assert seen["sent"] == ["loan"]


def test_a_touch_that_could_not_be_built_is_not_permission_to_borrow(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, _pool(OLD))

    def no_fift(args, **kw):
        if "pool-touch" in str(args[0]):
            raise Exception("fift: not found")
    monkeypatch.setattr(ton.fift, "run", no_fift)
    with pytest.raises(Exception, match="No touch was sent in this loop"):
        ton.CreateLoanRequest(C1)
    assert seen["sent"] == [] and ton.local.db["lst_pool_touch_state"]["attempts"] == 0, "nothing left the node: no attempt used"


def test_config_34_older_than_the_set_already_seen_means_no_loan_request(ton: MyTonCore, monkeypatch):
    """A server that is behind answers with the set before. A controller staked in that older set would then pass
    for one of this set and 'prove' a pool that has not changed its round."""
    newer = {"set": SET + 65536, "base": str(OLD), "attempts": 1, "delivered": True}
    seen = _setup(ton, monkeypatch, _pool(OLD), c1={**STAKED_THIS_SET, "saved_validator_set_hash": OLD >> 128}, state=newer)
    with pytest.raises(Exception, match="could not be checked .*already saw.* no loan request in this loop"):
        ton.CreateLoanRequest(C2)
    assert seen["sent"] == []


def test_a_seqno_that_did_not_move_by_exactly_one_is_not_a_touch_that_left(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, _pool(OLD))
    seen["seqno_step"] = 2
    with pytest.raises(Exception, match="The touch comes first"):
        ton.CreateLoanRequest(C1)
    assert seen["sent"] == ["touch"] and "delivered" not in ton.local.db["lst_pool_touch_state"]
    ton.__dict__.pop("lst_touch_done_in_this_loop", None)          # the next loop: still no proof, so a touch and no loan
    with pytest.raises(Exception, match="The touch comes first"):
        ton.CreateLoanRequest(C1)
    assert seen["sent"] == ["touch", "touch"]


def test_a_flag_left_over_from_a_loop_that_died_costs_one_loop_and_no_more(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, _pool(OLD))
    ton.__dict__["lst_touch_done_in_this_loop"] = True
    with pytest.raises(Exception, match="No touch was sent in this loop"):
        ton.CreateLoanRequest(C1)
    assert seen["sent"] == []
    ton.TouchLiquidPoolAfterSetChange()                            # the end of that loop takes the flag away
    assert "lst_touch_done_in_this_loop" not in ton.__dict__ and seen["sent"] == []
    with pytest.raises(Exception, match="The touch comes first"):
        ton.CreateLoanRequest(C1)
    assert seen["sent"] == ["touch"]


def test_a_controller_this_node_does_not_use_may_be_unreadable(ton: MyTonCore, monkeypatch):
    left = {"set": SET, "base": str(NEW), "attempts": 1, "delivered": True}
    seen = _setup(ton, monkeypatch, _pool(NEW), c1=RuntimeError("account state is empty"), state=left)
    ton.local.db["using_controllers"] = [C2]
    ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["loan"]
    seen = _setup(ton, monkeypatch, _pool(OLD), c1=None)            # and it proves nothing either way: the notes decide
    ton.local.db["using_controllers"] = [C2]
    with pytest.raises(Exception, match="has not been seen to change its round"):
        ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["touch"]


def test_a_controller_in_use_that_stays_unreadable_stops_the_request_for_a_few_loops_then_counts_as_no_proof_never_as_proof(ton: MyTonCore, monkeypatch):
    left = {"set": SET, "base": str(NEW), "attempts": 1, "delivered": True}
    seen = _setup(ton, monkeypatch, _pool(NEW), c1=RuntimeError("lite-client"), state=left)
    for _ in range(MyTonCore.LST_UNREAD_LOOPS):
        with pytest.raises(Exception, match="could not be checked .* no loan request in this loop"):
            ton.CreateLoanRequest(C2)
    assert seen["sent"] == []
    # after that: the note that a touch left is not enough while the controller that could contradict it is silent
    with pytest.raises(Exception, match="has not moved in this validator set and controller .* cannot be read"):
        ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["touch"] and any(level == "error" and "it proves nothing" in text for level, text in seen["logs"])
    # a hash seen to move in this set is enough without it
    seen = _setup(ton, monkeypatch, _pool(NEW), c1=RuntimeError("lite-client"), state={"set": SET, "base": str(OLD), "attempts": 1})
    for _ in range(MyTonCore.LST_UNREAD_LOOPS):
        with pytest.raises(Exception, match="could not be checked"):
            ton.CreateLoanRequest(C2)
    ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["loan"]
    # the same with no notes: still no loan, the touch goes first. An unreadable controller never opens the way by itself.
    seen = _setup(ton, monkeypatch, _pool(OLD), c1=RuntimeError("lite-client"))
    for _ in range(MyTonCore.LST_UNREAD_LOOPS):
        with pytest.raises(Exception, match="could not be checked"):
            ton.CreateLoanRequest(C2)
    with pytest.raises(Exception, match="has not been seen to change its round"):
        ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["touch"]
    # one good answer in between starts the count anew
    seen = _setup(ton, monkeypatch, _pool(NEW), c1=RuntimeError("lite-client"), state=left)
    with pytest.raises(Exception, match="could not be checked"):
        ton.CreateLoanRequest(C2)
    monkeypatch.setattr(ton, "GetControllerData", lambda addr: IDLE)
    ton.CreateLoanRequest(C2)
    assert ton.__dict__.get("unread", {}) == {}


def test_a_loan_that_goes_out_on_the_note_alone_is_logged(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, _pool(NEW), state={"set": SET, "base": str(NEW), "attempts": 1, "delivered": True})
    ton.CreateLoanRequest(C1)
    assert seen["sent"] == ["loan"] and any(level == "warning" and "the pool's hash is as at the first look" in text for level, text in seen["logs"])
    seen = _setup(ton, monkeypatch, _pool(NEW), state={"set": SET, "base": str(OLD), "attempts": 0})       # the hash moved: no such line
    ton.CreateLoanRequest(C1)
    assert seen["sent"] == ["loan"] and not any("first look" in text for _, text in seen["logs"])


def test_a_controller_in_use_whose_getter_gives_no_answer_is_treated_like_one_that_raises(ton: MyTonCore, monkeypatch):
    seen = _setup(ton, monkeypatch, _pool(OLD), c1=None)
    for _ in range(MyTonCore.LST_UNREAD_LOOPS):
        with pytest.raises(Exception, match="could not be checked .*gave no answer.* no loan request in this loop"):
            ton.CreateLoanRequest(C2)
    with pytest.raises(Exception, match="has not been seen to change its round"):
        ton.CreateLoanRequest(C2)
    assert seen["sent"] == ["touch"]
