"""Fork guard — LSP v2: keeping the pool's rounds in step and leaving the next rotation its money.

Background (KTON pool, mainnet, 2026-11-30 .. 12-02; replayed in ledger-gram-wallet-native/rehearsal):
- with no pool transaction for a whole validator set after a loan, the round changes one set late,
  the repayment no longer changes it, and a queued withdrawal can make the next change impossible;
- at request_loan the pool keeps only the queued withdrawal at today's rate plus 10.

Rules checked here:
- both settings are off by default and only true / false can be stored;
- the touch is sent once per validator set, only when storage says the round can change, last in
  the election loop, and nothing about it can raise or lose an election;
- the exact loan is the pool's offer without interest, in whole GRAM, 1,000 less when something is
  queued, sent as both min and max; if the pool cannot be read the usual request is sent.
"""

import os

import pytest

from modules import SETTINGS
from modules.validator import ValidatorModule
from mytoncore.mytoncore import MyTonCore
from mytoncore.output import parse_pool_full_data_raw

HERE = os.path.dirname(__file__)
# Real lite-client output: the pool on 2026-12-02 (nothing queued, a borrower out) and at the mainnet block of
# 2026-12-01 13:47:58Z, between the repayment and the loan of the incident (10,191 KTON queued, no borrower out).
RAW = open(os.path.join(HERE, "fixtures", "kton_pool_full_data_raw_2026-12-02.txt")).read()
QUEUED = open(os.path.join(HERE, "fixtures", "kton_pool_full_data_raw_2026-12-01_queued.txt")).read()
HASH = "112196406379244593604169868852826879300881027233527203247015463148207080267948"
POOL = "EQA9HwEZD_tONfVz6lJS0PVKR5viEiEGyj9AuQewGQVnXPg0"
CONTROLLER = "Ef_0000000000000000000000000000000000000000000000"
STORAGE = {"halted": False, "prev_active": 0, "prev_round": 753, "cur_round": 754, "interest_rate": 10405, "requested_for_withdrawal": 0,
           "saved_validator_set_hash": int(HASH)}


class _Wallet:
    name = "wallet_001"


class _Set:
    def __init__(self, start):
        self.start_work_time = start


# ---- reading the pool ---------------------------------------------------------------------------

def test_the_real_lite_client_output_is_read():
    assert parse_pool_full_data_raw(RAW) == {
        "state": 0, "halted": False, "total_balance": 2039028570003729, "interest_rate": 10405, "saved_validator_set_hash": int(HASH),
        "prev_round": 754, "prev_active": 1, "prev_borrowed": 2040352388491404, "cur_round": 755, "cur_active": 0, "cur_borrowed": 0,
        "max_loan_per_validator": 2840000 * 10**9, "disbalance_tolerance": 255, "supply": 1859334540200436, "requested_for_withdrawal": 0}


def test_the_real_output_with_a_withdrawal_queued_is_read():
    """Entry 20 is then a slice (``CS{Cell{..} bits: ..; refs: ..}``, with spaces in it), not ``()``."""
    assert "() 0 CS{Cell{00a3800d" in QUEUED
    d = parse_pool_full_data_raw(QUEUED)
    assert d["requested_for_withdrawal"] == 10191060519620 and d["supply"] == 1869525600720056
    assert (d["prev_round"], d["prev_active"], d["prev_borrowed"]) == (753, 0, 2024982863804734)
    assert d["saved_validator_set_hash"] == 4926928835279569608762384655075364005721093721120407043316669420545342702626


def _result(text):
    return next(line for line in text.splitlines() if line.startswith("result:"))


@pytest.mark.parametrize("text", [
    "result: error 7",                                               # what get_pool_full_data and calculate_loan_amount give in lite-client
    "",
    "result:  [ 0 0 1 2 ]",
    RAW.replace("754 1 2040352388491404", "754 1"),                   # a round with fewer fields
    RAW.replace("result:  [ 0 0 ", "result:  [ 0 "),                  # one entry short at the front
    _result(RAW)[:_result(RAW).index(" CS{", 600)],                   # cut off after the withdrawal entries
    _result(RAW).rstrip().rstrip("]") + " 7 ]",                       # one entry more
    _result(RAW).rstrip().rstrip("]") ,                               # no closing bracket
    "result: [ 1 2 3 ]\n" + RAW,                                      # two result lines
    RAW.replace(" 10405 ", " C{0A83} "),                              # a cell where the interest rate is
    RAW.replace("255 0 CS{", "() 0 CS{"),                             # nothing where the disbalance tolerance is
    RAW.replace("[() 755 0 0 0 0 0]", "[() 756 0 0 0 0 0]"),          # rounds that are not consecutive
    RAW.replace(" 10405 ", " -1 "),                                   # an interest rate that cannot be one
    RAW.replace(" 10405 ", " 16777216 "),
    RAW.replace("2684355 0 255 0 CS{", "2684355 0 256 0 CS{"),        # a disbalance tolerance over 255
    RAW.replace(" 2039028570003729 10405 ", " 10405 2039028570003729 "),   # total and interest rate swapped
    __import__("re").sub(r" 0 CS\{Cell\{0053[^}]*\} bits: 0\.\.267; refs: 0\.\.0\} ", " 0 12345 ", RAW, count=1),   # a number where the jetton minter is
])
def test_anything_else_raises_instead_of_being_read_as_numbers(text):
    with pytest.raises(Exception):
        parse_pool_full_data_raw(text)


@pytest.mark.parametrize("text", [RAW.rstrip("\n") + "\r\n", RAW.rstrip("\n") + "   \t\n", RAW.replace("\n", "\r\n"), "junk\n" + RAW + "more\n", QUEUED.replace("\n", "\r\n")])
def test_line_endings_and_other_lines_around_the_result_do_not_matter(text):
    assert parse_pool_full_data_raw(text)["disbalance_tolerance"] == 255


def test_the_node_reads_the_storage_getter_of_the_configured_pool(ton: MyTonCore, monkeypatch):
    asked = []
    monkeypatch.setattr(ton, "GetLiquidPoolAddr", lambda: POOL)
    monkeypatch.setattr(ton.liteClient, "run", lambda cmd, **kw: asked.append(cmd) or QUEUED)
    assert ton.get_liquid_pool_storage()["requested_for_withdrawal"] == 10191060519620
    assert asked == [f"runmethodfull {POOL} get_pool_full_data_raw"]
    monkeypatch.setattr(ton.liteClient, "run", lambda cmd, **kw: "result: error 7")
    with pytest.raises(Exception):
        ton.get_liquid_pool_storage()


def test_settings_are_registered_and_off_by_default():
    for name in ("lst_pool_touch", "lst_exact_loan"):
        assert SETTINGS[name].mode == "liquid-staking" and SETTINGS[name].default_value is False


@pytest.mark.parametrize("name", ["lst_pool_touch", "lst_exact_loan"])
def test_only_true_or_false_can_be_stored(cli, ton: MyTonCore, monkeypatch, name):
    stored = []
    monkeypatch.setattr(ton, "SetSettings", lambda key, value: stored.append((key, value)))
    for value in ("True", "on", "1", "yes"):
        out = cli.execute(f"set {name} {value} --force")
        if value != "True":
            assert "must be true or false" in out
    assert stored == [(name, "true")]
    cli.execute(f"set {name} FALSE --force")
    assert stored[-1] == (name, "false")


@pytest.mark.parametrize("value,on", [(True, True), (1, True), (False, False), (None, False), (0, False), ("true", False), ("on", False), (2, False)])
def test_only_an_explicit_true_turns_a_setting_on(ton: MyTonCore, value, on):
    ton.local.db["lst_pool_touch"] = value
    assert ton.lst_setting_on("lst_pool_touch") is on


# ---- the touch ----------------------------------------------------------------------------------

SET1, SET2, SET3 = 1796230920, 1796296456, 1796361992
H1, H2 = int(HASH), int(HASH) + 1   # the pool's saved validator-set hash before and after a change of round


def _loop(ton: MyTonCore, monkeypatch, storage, set_start, send=None):
    """One pass of the election loop's last step; returns (fift calls, signed, sent, logs, saves)."""
    calls, signed, sent, logs, saves = [], [], [], [], []
    monkeypatch.setattr(ton, "get_config_34", lambda *a, **kw: _Set(set_start))
    if isinstance(storage, Exception):
        def boom():
            raise storage
        monkeypatch.setattr(ton, "get_liquid_pool_storage", boom)
    else:
        monkeypatch.setattr(ton, "get_liquid_pool_storage", lambda: dict(storage))
    monkeypatch.setattr(ton, "GetLiquidPoolAddr", lambda: POOL)
    monkeypatch.setattr(ton, "GetValidatorWallet", lambda: _Wallet())
    monkeypatch.setattr(ton.fift, "run", lambda args, **kw: calls.append([str(a) for a in args]))
    def sign(wallet, path, dest, coins, **kw):
        wallet.seqno = 41                      # as get_seqno leaves it when the message is signed
        signed.append((path, dest, coins))
        return path + ".signed"

    def accepted(path, wallet=None, **kw):
        wallet.seqno += 1                      # as WaitTransaction leaves it when the wallet took the message
        sent.append(path)
    monkeypatch.setattr(ton, "SignBocWithWallet", sign)
    monkeypatch.setattr(ton, "SendFile", send or accepted)
    monkeypatch.setattr(ton.local, "add_log", lambda text, level="info": logs.append((level, text)))
    monkeypatch.setattr(ton.local, "save", lambda *a, **kw: saves.append(dict(ton.local.db.get("lst_pool_touch_state") or {})))
    _loop.returned = ton.TouchLiquidPoolAfterSetChange()
    return calls, signed, sent, logs, saves


def _on(ton):
    ton.local.db["lst_pool_touch"] = True
    ton.local.db.pop("lst_pool_touch_state", None)


def _pool(hash_, prev_active=0, **kw):
    return {**STORAGE, "saved_validator_set_hash": hash_, "prev_active": prev_active, **kw}


def test_off_by_default_nothing_is_read_or_sent(ton: MyTonCore, monkeypatch):
    ton.local.db.pop("lst_pool_touch", None)
    ton.local.db.pop("lst_pool_touch_state", None)
    calls, signed, sent, logs, saves = _loop(ton, monkeypatch, RuntimeError("must not be read"), SET1)
    assert (calls, signed, sent, logs, saves) == ([], [], [], [], []) and "lst_pool_touch_state" not in ton.local.db


def test_a_set_change_with_no_change_of_round_gets_one_touch_counted_only_when_it_is_broadcast(ton: MyTonCore, monkeypatch):
    _on(ton)
    assert _loop(ton, monkeypatch, _pool(H1, prev_active=1), SET1)[2] == []          # the loan's set: a borrower is out
    calls, signed, sent, _, saves = _loop(ton, monkeypatch, _pool(H1), SET2)          # next set, the pool as it was: touch
    assert len(calls) == 1 and calls[0][0].endswith("contracts/liquid-staking/pool-touch.fif") and calls[0][1].endswith("wallet_001_pool_touch.boc")
    assert signed == [(calls[0][1], POOL, 0.3)] and sent == [calls[0][1] + ".signed"]
    assert [(x["attempts"], x.get("delivered")) for x in saves] == [(0, None), (1, None), (1, True)], "the first look, then the attempt, both before the message leaves; then that it left"
    assert _loop(ton, monkeypatch, _pool(H2, prev_active=1), SET2)[2] == []          # the round changed: nothing more
    assert _loop(ton, monkeypatch, _pool(H2, prev_active=0), SET2)[2] == []          # even with no borrower out
    assert ton.local.db["lst_pool_touch_state"] == {"set": SET2, "base": str(H1), "attempts": 1, "delivered": True}


def test_somebody_else_changed_the_round_before_the_node_looked_nothing_is_sent(ton: MyTonCore, monkeypatch):
    """A deposit rotated it: the loan's round is now the one to finalise, with its borrower out."""
    _on(ton)
    _loop(ton, monkeypatch, _pool(H1, prev_active=1), SET1)
    assert _loop(ton, monkeypatch, _pool(H2, prev_active=1), SET2)[2] == []
    assert _loop(ton, monkeypatch, _pool(H2, prev_active=1), SET2)[2] == []


def test_a_borrower_out_at_the_start_of_the_set_is_looked_at_again_later(ton: MyTonCore, monkeypatch):
    """Nothing to send while the borrower is out. The repayment changes the round itself (the hash moves: nothing sent
    afterwards either); if the borrower is gone and the round did not change, the touch goes then."""
    _on(ton)
    assert _loop(ton, monkeypatch, _pool(H1, prev_active=1), SET2)[2] == []
    assert _loop(ton, monkeypatch, _pool(H2, prev_active=0), SET2)[2] == []          # repaid, rotated in the same transaction
    _on(ton)
    assert _loop(ton, monkeypatch, _pool(H1, prev_active=1), SET2)[2] == []
    assert len(_loop(ton, monkeypatch, _pool(H1, prev_active=0), SET2)[2]) == 1


def test_a_halted_pool_gets_nothing_and_is_looked_at_again(ton: MyTonCore, monkeypatch):
    _on(ton)
    _, _, sent, logs, _ = _loop(ton, monkeypatch, _pool(H1, halted=True), SET2)
    assert sent == [] and any(level == "warning" and "halted" in text for level, text in logs)
    assert len(_loop(ton, monkeypatch, _pool(H1), SET2)[2]) == 1, "unhalted later in the same set: the touch still goes"


def _many(ton, monkeypatch, storage, set_start, times=100, **kw):
    return sum(len(_loop(ton, monkeypatch, storage, set_start, **kw)[2]) for _ in range(times))


def test_never_more_than_the_limit_in_a_set_even_when_every_send_times_out(ton: MyTonCore, monkeypatch):
    _on(ton)
    tried = []

    def times_out(path, wallet=None, **kw):
        tried.append(path)
        raise Exception("WaitTransaction error: time out")
    errors = []
    for _ in range(12):
        logs = _loop(ton, monkeypatch, _pool(H1), SET2, send=times_out)[3]
        errors += [text for level, text in logs if level == "error" and "no more are sent" in text]
    assert len(tried) == MyTonCore.LST_POOL_TOUCH_ATTEMPTS == 6 and len(errors) == 1
    assert _many(ton, monkeypatch, _pool(H1), SET2) == 0
    assert _many(ton, monkeypatch, _pool(H1), SET3) == MyTonCore.LST_POOL_TOUCH_ATTEMPTS, "the next set starts a new count; an unchanged pool gets no more than that"


def test_failures_before_the_broadcast_do_not_use_up_the_attempts(ton: MyTonCore, monkeypatch):
    """Signing reads the wallet through lite-client three times; a slow node right after a set change must not cost the touch."""
    _on(ton)

    def boom(*a, **kw):
        raise Exception("liteclient error: timeout")
    for _ in range(5):
        monkeypatch.setattr(ton, "get_config_34", lambda *a, **kw: _Set(SET2))
        monkeypatch.setattr(ton, "get_liquid_pool_storage", lambda: _pool(H1))
        monkeypatch.setattr(ton, "GetLiquidPoolAddr", lambda: POOL)
        monkeypatch.setattr(ton, "GetValidatorWallet", lambda: _Wallet())
        monkeypatch.setattr(ton.fift, "run", lambda args, **kw: None)
        monkeypatch.setattr(ton, "SignBocWithWallet", boom)
        monkeypatch.setattr(ton.local, "add_log", lambda *a, **kw: None)
        monkeypatch.setattr(ton.local, "save", lambda *a, **kw: None)
        ton.TouchLiquidPoolAfterSetChange()
    assert ton.local.db["lst_pool_touch_state"]["attempts"] == 0
    assert _many(ton, monkeypatch, _pool(H1), SET2) == MyTonCore.LST_POOL_TOUCH_ATTEMPTS


def test_a_failed_read_never_raises_changes_nothing_and_is_tried_again(ton: MyTonCore, monkeypatch):
    _on(ton)
    _loop(ton, monkeypatch, _pool(H1, prev_active=1), SET1)
    before = dict(ton.local.db["lst_pool_touch_state"])
    _, _, sent, logs, _ = _loop(ton, monkeypatch, ValueError("get_pool_full_data_raw: 33 entries, expected 34"), SET2)
    assert sent == [] and ton.local.db["lst_pool_touch_state"] == before and any(level == "error" for level, _ in logs)
    assert len(_loop(ton, monkeypatch, _pool(H1), SET2)[2]) == 1


def test_what_the_node_cannot_know_is_decided_towards_sending(ton: MyTonCore, monkeypatch):
    """Each of these once went a whole validator set without a touch while the round could change."""
    _on(ton)                                                                  # the first run ever
    assert _many(ton, monkeypatch, _pool(H1), SET1) == MyTonCore.LST_POOL_TOUCH_ATTEMPTS
    _on(ton)                                                                  # down across a repayment's rotation and a set change
    _loop(ton, monkeypatch, _pool(H1, prev_active=1), SET1)
    assert _many(ton, monkeypatch, _pool(H2), SET2) >= 1
    _on(ton)                                                                  # the round changed between the last loop of a set and its end
    _loop(ton, monkeypatch, _pool(H1, prev_active=1), SET1)
    assert _many(ton, monkeypatch, _pool(H2, prev_active=0), SET2) >= 1
    _on(ton)                                                                  # the setting off for days, then on
    _loop(ton, monkeypatch, _pool(H1, prev_active=1), SET1)
    ton.local.db["lst_pool_touch"] = False
    assert _many(ton, monkeypatch, _pool(H2), SET2, times=3) == 0
    ton.local.db["lst_pool_touch"] = True
    assert _many(ton, monkeypatch, _pool(H2 + 5), SET3) >= 1
    _on(ton)                                                                  # the node missed a set entirely
    _loop(ton, monkeypatch, _pool(H1, prev_active=1), SET1)
    assert _many(ton, monkeypatch, _pool(H1), SET3) == MyTonCore.LST_POOL_TOUCH_ATTEMPTS
    ton.local.db["lst_pool_touch_state"] = {"set": "x", "base": 1}            # a damaged record is replaced, not trusted
    _loop(ton, monkeypatch, _pool(H2, prev_active=1), SET3)
    assert ton.local.db["lst_pool_touch_state"] == {"set": SET3, "base": str(H2), "attempts": 0}


def test_an_interest_rate_of_zero_is_a_legitimate_pool(ton: MyTonCore):
    assert parse_pool_full_data_raw(RAW.replace(" 10405 ", " 0 "))["interest_rate"] == 0


def test_a_validator_set_older_than_the_one_already_seen_changes_nothing(ton: MyTonCore, monkeypatch):
    """lite-client falls back to public servers when the node is out of sync; one that is behind answers with the old set.
    Alternating answers must not start a new count each time."""
    _on(ton)
    assert _many(ton, monkeypatch, _pool(H1), SET2) == MyTonCore.LST_POOL_TOUCH_ATTEMPTS
    sent = 0
    for i in range(20):
        sent += len(_loop(ton, monkeypatch, _pool(H1), SET1 if i % 2 == 0 else SET2)[2])
    assert sent == 0 and ton.local.db["lst_pool_touch_state"]["set"] == SET2
    assert _many(ton, monkeypatch, _pool(H1), SET3) == MyTonCore.LST_POOL_TOUCH_ATTEMPTS


def test_a_count_that_cannot_be_saved_does_not_cost_the_touch_and_still_bounds_it(ton: MyTonCore, monkeypatch):
    _on(ton)
    sent = []
    for _ in range(10):
        monkeypatch.setattr(ton, "get_config_34", lambda *a, **kw: _Set(SET2))
        monkeypatch.setattr(ton, "get_liquid_pool_storage", lambda: _pool(H1))
        monkeypatch.setattr(ton, "GetLiquidPoolAddr", lambda: POOL)
        monkeypatch.setattr(ton, "GetValidatorWallet", lambda: _Wallet())
        monkeypatch.setattr(ton.fift, "run", lambda args, **kw: None)
        monkeypatch.setattr(ton, "SignBocWithWallet", lambda *a, **kw: "signed")
        monkeypatch.setattr(ton, "SendFile", lambda path, wallet=None, **kw: sent.append(path))
        monkeypatch.setattr(ton.local, "add_log", lambda *a, **kw: None)

        def full(*a, **kw):
            raise OSError("No space left on device")
        monkeypatch.setattr(ton.local, "save", full)
        ton.TouchLiquidPoolAfterSetChange()
    assert len(sent) == MyTonCore.LST_POOL_TOUCH_ATTEMPTS


def test_two_controllers_taking_turns_never_get_a_touch(ton: MyTonCore, monkeypatch):
    """The other pool: the round to finalise always has a borrower out at a set change; the repayments change the rounds."""
    _on(ton)
    h = H1
    for set_start in (SET1, SET2, SET3):
        assert _many(ton, monkeypatch, _pool(h, prev_active=1), set_start, times=5) == 0
        h += 1
        assert _many(ton, monkeypatch, _pool(h, prev_active=1), set_start, times=5) == 0


def test_the_touch_body_script_is_packaged_and_is_the_pool_touch():
    from mytoncore.utils import get_package_resource_path
    with get_package_resource_path('mytoncore', 'contracts/liquid-staking/pool-touch.fif') as path:
        lines = [line.strip() for line in open(path).read().splitlines() if line.strip() and not line.strip().startswith("//")]
    assert "<b 0x4bc7c2df 32 u, now 64 u, b> 2 boc+>B" in lines and lines[-1] == "file-base B>file"
    assert '$1 "pool_touch.boc" replace-if-null =: file-base' in lines


class _Ton:
    def __init__(self, fail=None, liquid=True):
        self.order, self.fail, self.liquid = [], fail, liquid

    def using_pool(self): return False
    def using_liquid_staking(self): return self.liquid
    def using_validator(self): return True
    def ControllersUpdateValidatorSet(self): self.order.append("controllers")
    def RecoverStake(self): self.order.append("recover")

    def ElectionEntry(self):
        self.order.append("election")
        if self.fail:
            raise Exception(self.fail)

    def TouchLiquidPoolAfterSetChange(self): self.order.append("touch")


def _elections(**kw):
    module = ValidatorModule.__new__(ValidatorModule)
    module.ton = _Ton(**kw)
    return module


def test_the_touch_comes_last_in_the_election_loop_even_when_the_election_entry_raises():
    module = _elections()
    module.run_elections()
    assert module.ton.order == ["controllers", "recover", "election", "touch"]
    module = _elections(fail="CreateLoanRequest error: The liquid pool cannot issue the required amount of credit")
    with pytest.raises(Exception, match="cannot issue"):
        module.run_elections()
    assert module.ton.order == ["controllers", "recover", "election", "touch"]


def test_no_touch_while_a_message_of_the_wallet_may_still_be_on_its_way_and_none_without_liquid_staking():
    module = _elections(fail="WaitTransaction error: time out")
    with pytest.raises(Exception, match="WaitTransaction"):
        module.run_elections()
    assert module.ton.order == ["controllers", "recover", "election"]
    module = _elections(liquid=False)
    module.run_elections()
    assert module.ton.order == ["recover", "election"]


# ---- the exact loan -----------------------------------------------------------------------------

def _exact(ton: MyTonCore, monkeypatch, storage, offer, min_loan=940000):
    logs = []
    if isinstance(storage, Exception):
        def boom():
            raise storage
        monkeypatch.setattr(ton, "get_liquid_pool_storage", boom)
    else:
        monkeypatch.setattr(ton, "get_liquid_pool_storage", lambda: dict(storage))
    monkeypatch.setattr(ton.local, "add_log", lambda text, level="info": logs.append((level, text)))
    return ton.exact_loan(offer, min_loan), logs


def test_the_amounts_are_the_ones_replayed_against_the_pool(ton: MyTonCore, monkeypatch):
    """12-01 13:47:58Z: the pool offered 2,041,616.985992304 with interest at 10405/2^24 and 10,191 KTON queued.
    2,039,351 is what the replay requested; the pool lent it and the next rotation paid the fee and the withdrawal."""
    offer = 2041616985992304
    assert _exact(ton, monkeypatch, {**STORAGE, "requested_for_withdrawal": 10191060519620}, offer)[0] == 2039351
    assert _exact(ton, monkeypatch, STORAGE, offer)[0] == 2040351
    assert MyTonCore.LST_LOAN_CUSHION_GRAM == 1000


def test_the_pool_cannot_be_read_the_usual_request_is_sent_and_it_is_said(ton: MyTonCore, monkeypatch):
    value, logs = _exact(ton, monkeypatch, Exception("Failed to parse get_pool_full_data_raw"), 2041616985992304)
    assert value is None and any("sending the usual request" in text for level, text in logs if level == "error")


def test_a_loan_that_the_cushion_pushes_below_min_loan_is_not_requested(ton: MyTonCore, monkeypatch):
    with pytest.raises(Exception, match="with a withdrawal queued; leaving it 1000 would make the loan 938917, below min_loan 940000"):
        _exact(ton, monkeypatch, {**STORAGE, "requested_for_withdrawal": 1}, 940500 * 10**9)


@pytest.mark.parametrize("loan_nano", [940000 * 10**9, 940000 * 10**9 + 1, 2040352378491404, 2840000 * 10**9, 1234567891234567])
def test_without_a_queue_the_loan_the_pool_meant_is_recovered_to_the_nano(ton: MyTonCore, monkeypatch, loan_nano):
    """The pool's getter returns loan + floor(loan * rate / 2^24). A loan of exactly min_loan must come back as min_loan,
    not one GRAM less — that would lose the election at the boundary."""
    for rate in (10405, 10000, 28521, 1):
        offer = loan_nano + loan_nano * rate // 16777216
        assert _exact(ton, monkeypatch, {**STORAGE, "interest_rate": rate}, offer)[0] == loan_nano // 10**9


def _request(ton: MyTonCore, monkeypatch, exact_setting, storage, offer):
    calls, logs = [], []
    ton.local.db.update(min_loan=940000, max_loan=2840000, max_interest_percent=0.17, accept_profit_share=True)
    if exact_setting is None:
        ton.local.db.pop("lst_exact_loan", None)
    else:
        ton.local.db["lst_exact_loan"] = exact_setting
    monkeypatch.setattr(ton, "GetControllerData", lambda addr: {"borrowed_amount": 0, "state": 0, "approver_set_profit_share": 16273900, "acceptable_profit_share": 0})
    monkeypatch.setattr(ton, "calculate_loan_amount", lambda *a: offer)
    if isinstance(storage, Exception):
        def boom():
            raise storage
        monkeypatch.setattr(ton, "get_liquid_pool_storage", boom)
    else:
        monkeypatch.setattr(ton, "get_liquid_pool_storage", lambda: dict(storage))
    required = []
    monkeypatch.setattr(ton, "GetControllerRequiredBalanceForLoan", lambda addr, max_loan, interest: required.append(max_loan) or (0, 1))
    monkeypatch.setattr(ton, "GetValidatorWallet", lambda: _Wallet())
    monkeypatch.setattr(ton.fift, "run", lambda args, **kw: calls.append([str(a) for a in args]))
    monkeypatch.setattr(ton, "SignBocWithWallet", lambda wallet, path, dest, coins, **kw: path)
    monkeypatch.setattr(ton, "SendFile", lambda *a, **kw: None)
    monkeypatch.setattr(ton, "WaitLoan", lambda addr: None)
    monkeypatch.setattr(ton.local, "add_log", lambda text, level="info": logs.append((level, text)))
    ton.CreateLoanRequest(CONTROLLER)
    return calls, required, logs


def test_setting_off_the_request_carries_the_settings_as_before(ton: MyTonCore, monkeypatch):
    for setting in (None, False, "true"):
        calls, required, _ = _request(ton, monkeypatch, setting, RuntimeError("must not be read"), 2041616985992304)
        assert calls[0][1:5] == ["940000", "2840000", "28521", "16777215"] and required == [2840000]


def test_setting_on_the_request_is_exact_and_the_controller_check_uses_it(ton: MyTonCore, monkeypatch):
    calls, required, logs = _request(ton, monkeypatch, True, {**STORAGE, "requested_for_withdrawal": 10191060519620}, 2041616985992304)
    assert calls[0][1:5] == ["2039351", "2039351", "28521", "16777215"] and required == [2039351]
    assert any("requesting exactly 2039351" in text for _, text in logs)


def test_setting_on_but_the_pool_unreadable_the_usual_request_goes_out(ton: MyTonCore, monkeypatch):
    calls, required, logs = _request(ton, monkeypatch, True, Exception("lite-client"), 2041616985992304)
    assert calls[0][1:5] == ["940000", "2840000", "28521", "16777215"] and required == [2840000]
    assert any(level == "error" and "sending the usual request" in text for level, text in logs)


def test_the_pool_offers_nothing_is_the_error_it_always_was(ton: MyTonCore, monkeypatch):
    with pytest.raises(Exception, match="cannot issue the required amount of credit"):
        _request(ton, monkeypatch, True, STORAGE, -1)


def test_the_touch_says_whether_a_message_was_handed_to_the_network_and_notes_it_left_only_on_the_next_seqno(ton: MyTonCore, monkeypatch):
    _on(ton)
    _loop(ton, monkeypatch, _pool(H1), SET2)
    assert _loop.returned is True and ton.local.db["lst_pool_touch_state"].get("delivered") is True
    _loop(ton, monkeypatch, _pool(H2, prev_active=1), SET2)
    assert _loop.returned is False                                                    # the round changed: nothing sent

    def two_at_once(path, wallet=None, **kw):
        wallet.seqno += 2                      # another message of the wallet went through as well: which one took the signed seqno is not known
    _on(ton)
    _loop(ton, monkeypatch, _pool(H1), SET1)
    logs = _loop(ton, monkeypatch, _pool(H1), SET2, send=two_at_once)[3]
    assert _loop.returned is True and "delivered" not in ton.local.db["lst_pool_touch_state"]
    assert any(level == "warning" and "not counted as having left" in text for level, text in logs)

    def timeout(path, wallet=None, **kw):
        raise Exception("WaitTransaction error: time out")
    _on(ton)
    _loop(ton, monkeypatch, _pool(H1), SET1)
    _loop(ton, monkeypatch, _pool(H1), SET2, send=timeout)
    assert _loop.returned is True and "delivered" not in ton.local.db["lst_pool_touch_state"]   # handed over, not known to have left
    _on(ton)
    _loop(ton, monkeypatch, RuntimeError("lite-client"), SET2)
    assert _loop.returned is False


@pytest.mark.parametrize("answers, noted", [
    ([Exception("lite-client"), 42], True),      # one failed poll, then the next seqno: the wallet took one message
    ([43], False),                               # two messages went through: which one had the signed seqno is not known
    ([40], False),                               # a server that is behind
    ([41] * 20, False),                          # never moved: WaitTransaction times out
])
def test_the_note_that_a_touch_left_with_the_real_send_and_wait(ton: MyTonCore, monkeypatch, tmp_path, answers, noted):
    """SendFile, WaitTransaction and get_seqno as they are; only lite-client and the clock are stand-ins."""
    _on(ton)
    ton.local.db["lst_pool_touch_state"] = {"set": SET2, "base": str(H1), "attempts": 0}
    polls = list(answers)

    def seqno(addr, method, *a, **kw):
        assert method == "seqno"
        value = polls.pop(0) if polls else answers[-1]
        if isinstance(value, Exception):
            raise value
        return [value]

    def sign(wallet, path, dest, coins, **kw):
        wallet.seqno = 41
        out = tmp_path / "signed.boc"
        out.write_bytes(b"x")
        return str(out)
    wallet = _Wallet()
    wallet.addrB64 = "wallet"
    monkeypatch.setattr(ton, "get_config_34", lambda *a, **kw: _Set(SET2))
    monkeypatch.setattr(ton, "get_liquid_pool_storage", lambda: dict(_pool(H1)))
    monkeypatch.setattr(ton, "GetLiquidPoolAddr", lambda: POOL)
    monkeypatch.setattr(ton, "GetValidatorWallet", lambda: wallet)
    monkeypatch.setattr(ton.fift, "run", lambda args, **kw: None)
    monkeypatch.setattr(ton, "SignBocWithWallet", sign)
    monkeypatch.setattr(ton, "run_get_method", seqno)
    monkeypatch.setattr(ton.liteClient, "run", lambda cmd, **kw: "")
    monkeypatch.setattr(ton.local, "add_log", lambda *a, **kw: None)
    monkeypatch.setattr(ton.local, "save", lambda *a, **kw: None)
    monkeypatch.setattr("mytoncore.mytoncore.time.sleep", lambda s: None)
    assert ton.TouchLiquidPoolAfterSetChange() is True
    assert (ton.local.db["lst_pool_touch_state"].get("delivered") is True) is noted
