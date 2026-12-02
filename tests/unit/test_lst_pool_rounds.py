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
RAW = open(os.path.join(HERE, "fixtures", "kton_pool_full_data_raw_2026-12-02.txt")).read()  # real lite-client output
POOL = "EQA9HwEZD_tONfVz6lJS0PVKR5viEiEGyj9AuQewGQVnXPg0"
CONTROLLER = "Ef_0000000000000000000000000000000000000000000000"
STORAGE = {"halted": False, "prev_active": 0, "prev_round": 753, "cur_round": 754, "interest_rate": 10405, "requested_for_withdrawal": 0}


class _Wallet:
    name = "wallet_001"


class _Set:
    def __init__(self, start):
        self.start_work_time = start


# ---- reading the pool ---------------------------------------------------------------------------

def test_the_real_lite_client_output_is_read():
    d = parse_pool_full_data_raw(RAW)
    assert d == {"state": 0, "halted": False, "total_balance": 2039028570003729, "interest_rate": 10405,
                 "prev_round": 754, "prev_active": 1, "prev_borrowed": 2040352388491404,
                 "cur_round": 755, "cur_active": 0, "cur_borrowed": 0,
                 "supply": 1859334540200436, "requested_for_withdrawal": 0}


def test_a_queued_withdrawal_is_read():
    """With a withdrawal queued, entries 18 and 20 are cells (C{..}) instead of () and entry 21 is the amount."""
    text = RAW.replace("1859334540200436 () 0 () 0 CS{", "1859334540200436 C{0A83B075E7BEABB34C239791C7E0D350F8D03E1458813DD5A2729D2FF817336F} 0 C{0A83B075E7BEABB34C239791C7E0D350F8D03E1458813DD5A2729D2FF817336F} 10191060519620 CS{")
    assert text != RAW
    d = parse_pool_full_data_raw(text)
    assert d["requested_for_withdrawal"] == 10191060519620 and d["supply"] == 1859334540200436


@pytest.mark.parametrize("text", [
    "result: error 7",                                  # what get_pool_full_data and calculate_loan_amount give in lite-client
    "",
    "result:  [ 0 0 1 2 ]",
    RAW.replace("754 1 2040352388491404", "754 1"),      # a round with fewer fields
    RAW.replace("result:  [ 0 0 ", "result:  [ 0 "),     # one entry short at the front
])
def test_anything_else_raises_instead_of_being_read_as_numbers(text):
    with pytest.raises(Exception):
        parse_pool_full_data_raw(text)


def test_settings_are_registered_and_off_by_default():
    for name in ("lst_pool_touch", "lst_exact_loan"):
        assert SETTINGS[name].mode == "liquid-staking" and SETTINGS[name].default_value is False


@pytest.mark.parametrize("value,on", [(True, True), (1, True), (False, False), (None, False), (0, False), ("true", False), ("on", False), (2, False)])
def test_only_an_explicit_true_turns_a_setting_on(ton: MyTonCore, value, on):
    ton.local.db["lst_pool_touch"] = value
    assert ton.lst_setting_on("lst_pool_touch") is on


# ---- the touch ----------------------------------------------------------------------------------

def _touch(ton: MyTonCore, monkeypatch, storage, set_start=1796230920, send=None):
    calls, signed, sent, logs = [], [], [], []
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
    monkeypatch.setattr(ton, "SignBocWithWallet", lambda wallet, path, dest, coins, **kw: signed.append((path, dest, coins)) or path + ".signed")
    monkeypatch.setattr(ton, "SendFile", send or (lambda path, wallet=None, **kw: sent.append(path)))
    monkeypatch.setattr(ton.local, "add_log", lambda text, level="info": logs.append((level, text)))
    monkeypatch.setattr(ton.local, "save", lambda *a, **kw: None)
    ton.TouchLiquidPoolAfterSetChange()
    return calls, signed, sent, logs


def test_off_by_default_nothing_is_read_or_sent(ton: MyTonCore, monkeypatch):
    ton.local.db.pop("lst_pool_touch", None)
    ton.local.db.pop("lst_pool_touch_set", None)
    calls, signed, sent, logs = _touch(ton, monkeypatch, RuntimeError("must not be read"))
    assert (calls, signed, sent, logs) == ([], [], [], []) and "lst_pool_touch_set" not in ton.local.db


def test_the_round_can_change_one_touch_is_sent_and_only_once_per_set(ton: MyTonCore, monkeypatch):
    ton.local.db["lst_pool_touch"] = True
    ton.local.db.pop("lst_pool_touch_set", None)
    calls, signed, sent, _ = _touch(ton, monkeypatch, STORAGE)
    assert len(calls) == 1 and calls[0][0].endswith("contracts/liquid-staking/pool-touch.fif") and calls[0][1].endswith("wallet_001_pool_touch.boc")
    assert signed == [(calls[0][1], POOL, 0.3)] and sent == [calls[0][1] + ".signed"]
    assert ton.local.db["lst_pool_touch_set"] == 1796230920
    assert _touch(ton, monkeypatch, RuntimeError("must not be read again in the same set"))[:3] == ([], [], [])
    calls, _, sent, _ = _touch(ton, monkeypatch, STORAGE, set_start=1796296456)   # the next set
    assert len(calls) == 1 and len(sent) == 1 and ton.local.db["lst_pool_touch_set"] == 1796296456


def test_a_borrower_still_out_or_a_halted_pool_nothing_is_sent_and_the_set_is_done(ton: MyTonCore, monkeypatch):
    for storage in ({**STORAGE, "prev_active": 1}, {**STORAGE, "halted": True}):
        ton.local.db["lst_pool_touch"] = True
        ton.local.db.pop("lst_pool_touch_set", None)
        calls, signed, sent, _ = _touch(ton, monkeypatch, storage)
        assert (calls, signed, sent) == ([], [], []) and ton.local.db["lst_pool_touch_set"] == 1796230920


def test_a_failed_read_or_send_never_raises_and_is_tried_again(ton: MyTonCore, monkeypatch):
    ton.local.db["lst_pool_touch"] = True
    ton.local.db.pop("lst_pool_touch_set", None)
    _, _, sent, logs = _touch(ton, monkeypatch, Exception("Failed to parse get_pool_full_data_raw"))
    assert sent == [] and "lst_pool_touch_set" not in ton.local.db and any(level == "error" for level, _ in logs)

    def refuse(path, wallet=None, **kw):
        raise Exception("SendFile error: liteserver")
    _, _, _, logs = _touch(ton, monkeypatch, STORAGE, send=refuse)
    assert "lst_pool_touch_set" not in ton.local.db and any("SendFile error" in text for level, text in logs if level == "error")
    _, _, sent, _ = _touch(ton, monkeypatch, STORAGE)
    assert len(sent) == 1 and ton.local.db["lst_pool_touch_set"] == 1796230920


def test_the_touch_body_script_is_packaged():
    from mytoncore.utils import get_package_resource_path
    with get_package_resource_path('mytoncore', 'contracts/liquid-staking/pool-touch.fif') as path:
        text = open(path).read()
    assert "0x4bc7c2df 32 u, now 64 u," in text


class _Ton:
    def __init__(self, fail):
        self.order, self.fail = [], fail

    def using_pool(self): return False
    def using_liquid_staking(self): return True
    def using_validator(self): return True
    def ControllersUpdateValidatorSet(self): self.order.append("controllers")
    def RecoverStake(self): self.order.append("recover")

    def ElectionEntry(self):
        self.order.append("election")
        if self.fail:
            raise Exception("CreateLoanRequest error: The liquid pool cannot issue the required amount of credit")

    def TouchLiquidPoolAfterSetChange(self): self.order.append("touch")


def test_the_touch_comes_last_in_the_election_loop_even_when_the_election_entry_raises():
    module = ValidatorModule.__new__(ValidatorModule)
    module.ton = _Ton(fail=False)
    module.run_elections()
    assert module.ton.order == ["controllers", "recover", "election", "touch"]
    module.ton = _Ton(fail=True)
    with pytest.raises(Exception, match="cannot issue"):
        module.run_elections()
    assert module.ton.order == ["controllers", "recover", "election", "touch"]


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
