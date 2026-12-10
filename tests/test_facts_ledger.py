"""Unit tests for all 8 built-in facts, 49 features, and NightSessionState 7-step pipeline."""

from __future__ import annotations

from typing import Any, Callable

from app.contracts import (
    CompiledOutcome,
    CompiledRule,
    CompiledRuleset,
    RuleEvalResult,
    RuleEvaluatorProtocol,
)
from app.facts_features import (
    _FEATURE_SPECS,
    FactsAndFeaturesComputer,
    HistoryEntry,
    parse_ts,
)
from app.ledger import NightSessionState


class _StubEvaluator(RuleEvaluatorProtocol):
    def __init__(self, result: RuleEvalResult) -> None:
        self._result = result

    def evaluate(
        self,
        ruleset: CompiledRuleset,
        get_fact: Callable[[str], Any],
    ) -> RuleEvalResult:
        return self._result


def _base_config(hold_cap: int = 2) -> dict[str, Any]:
    return {
        "night_start": "2026-12-10T22:00:00+06:00",
        "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": hold_cap,
        "gap_timeout_ms": 1500,
        "accounts": [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
        ],
    }


def _customer(cid: str = "C-1", avg: int = 4000, home_geo: str = "Dhaka") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "avg_monthly_out": avg,
        "home_geo": home_geo,
        "account_age_days": 300,
        "last_active_days": 2,
    }


def test_all_49_features_registered() -> None:
    assert len(_FEATURE_SPECS) == 49


def test_builtin_facts_and_missing_grouping_key() -> None:
    t0 = parse_ts("2026-12-10T22:00:00+06:00")
    t1 = parse_ts("2026-12-10T22:15:30+06:00")
    history = [
        HistoryEntry(
            seq=2,
            event_type="BENEFICIARY_ADD",
            ts=t0,
            event={
                "seq": 2,
                "type": "BENEFICIARY_ADD",
                "ts": "2026-12-10T22:00:00+06:00",
                "customer": _customer(),
                "beneficiary": {"account_id": "X-9", "bank": "B", "name": "N"},
            },
        )
    ]
    event = {
        "seq": 3,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:15:30+06:00",
        "customer": _customer(avg=3000, home_geo="Rajshahi"),
        "account_id": "A-1",
        "amount": 1500,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-9",
            "bank": "B",
            "name": "N",
            "first_seen": "2026-12-01",
        },
    }
    comp = FactsAndFeaturesComputer(
        event=event,
        curr_ts=t1,
        available_balances={"A-1": 10000},
        confirmed_fraud_payees={"X-9"},
        beneficiary_adds={("C-1", "X-9"): t0},
        history=history,
    )
    assert comp.get("account.balance") == 10000
    assert comp.get("txn.hour") == 22
    assert comp.get("txn.geo_is_home") is False
    assert comp.get("txn.amount_pct_of_monthly_avg") == 50
    assert comp.get("counterparty.is_new") is False
    assert comp.get("counterparty.first_seen_days") == 9
    assert comp.get("counterparty.confirmed_fraud") is True
    assert comp.get("counterparty.mins_since_beneficiary_add") == 15
    # Missing card_id on TRANSFER -> f.card_30m must be None, NOT 0
    assert comp.get("f.card_30m") is None


def test_inclusive_vs_exclusive_and_window_bounds() -> None:
    t_exact_bound = parse_ts("2026-12-10T22:00:00+06:00")
    t_too_old = parse_ts("2026-12-10T21:59:59+06:00")
    t_curr = parse_ts("2026-12-10T22:30:00+06:00")  # 30m after t_exact_bound

    history = [
        HistoryEntry(
            seq=2,
            event_type="CARD_TXN",
            ts=t_too_old,
            event={"seq": 2, "type": "CARD_TXN", "card_id": "CARD-1", "account_id": "A-1", "amount": 500},
        ),
        HistoryEntry(
            seq=3,
            event_type="CARD_TXN",
            ts=t_exact_bound,
            event={"seq": 3, "type": "CARD_TXN", "card_id": "CARD-1", "account_id": "A-1", "amount": 200},
        ),
    ]
    curr_event = {
        "seq": 4,
        "type": "CARD_TXN",
        "ts": "2026-12-10T22:30:00+06:00",
        "card_id": "CARD-1",
        "account_id": "A-1",
        "amount": 900,
    }
    comp = FactsAndFeaturesComputer(
        event=curr_event,
        curr_ts=t_curr,
        available_balances={"A-1": 10000},
        confirmed_fraud_payees=set(),
        beneficiary_adds={},
        history=history,
    )
    # 30m inclusive bound includes seq 3 (22:00:00) and excludes seq 2 (21:59:59)
    assert comp.get("f.card_30m") == 1
    assert comp.get("f.card_max_30m") == 200
    # f.card_max_120m IS inclusive of current event -> max(500, 200, 900) = 900
    assert comp.get("f.card_max_120m") == 900
    # f.out_sum_30m_inc IS inclusive of current event -> 200 + 900 = 1100
    assert comp.get("f.out_sum_30m_inc") == 1100
    # f.out_sum_30m is exclusive -> 200
    assert comp.get("f.out_sum_30m") == 200


def test_ledger_pipeline_hold_capacity_freeze_internal_and_verdict() -> None:
    ruleset = CompiledRuleset(
        version="R-1",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=[CompiledRule("R-1", 10, True, {"all": []}, CompiledOutcome("HOLD", "ACCOUNT_TAKEOVER"), False)],
        referenced_facts={"account.balance"},
    )
    session = NightSessionState("S-1", _base_config(hold_cap=1), ruleset)

    # 1. INTERNAL TRANSFER -> HOLD (uses 1/1 capacity for hour 22)
    hold_ev = {
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:10:00+06:00",
        "customer": _customer(),
        "account_id": "A-1",
        "amount": 2000,
        "rail": "INTERNAL",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": "A-2", "bank": "Byte", "name": "U2", "first_seen": None},
    }
    res1 = session.process_event(
        hold_ev,
        _StubEvaluator(RuleEvalResult("HOLD", ["ACCOUNT_TAKEOVER"], ["R-1"], False, "held")),
    )
    assert res1["decision"] == "HOLD"
    assert res1["balance_after"] == 8000
    assert session.available_balances["A-2"] == 5000  # Not credited yet!

    # 2. Second HOLD in same Dhaka hour -> overridden to APPROVE (HOLD_CAPACITY_EXCEEDED), keeps matched_rules
    hold_ev2 = {**hold_ev, "seq": 3, "ts": "2026-12-10T22:20:00+06:00", "amount": 1000}
    res2 = session.process_event(
        hold_ev2,
        _StubEvaluator(RuleEvalResult("HOLD", ["ACCOUNT_TAKEOVER"], ["R-1"], False, "held")),
    )
    assert res2["decision"] == "APPROVE"
    assert res2["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert res2["matched_rules"] == ["R-1"]
    assert res2["balance_after"] == 7000
    assert session.available_balances["A-2"] == 6000  # Credited immediately on APPROVE!

    # 3. ANALYST_VERDICT LEGIT on seq 2 -> credits A-2 now!
    verdict_ev = {
        "seq": 4,
        "type": "ANALYST_VERDICT",
        "ts": "2026-12-10T22:25:00+06:00",
        "ref_seq": 2,
        "verdict": "LEGIT",
    }
    ack = session.process_event(verdict_ev, _StubEvaluator(RuleEvalResult("APPROVE", ["NONE"], [], False, "")))
    assert ack["decision"] == "ACK"
    assert session.available_balances["A-2"] == 8000

    # 4. DECLINE with freeze=True -> freezes A-1; money-in still credits A-1; next money-out -> ACCOUNT_FROZEN
    decline_ev = {**hold_ev, "seq": 5, "ts": "2026-12-10T22:30:00+06:00", "amount": 500}
    res_dec = session.process_event(
        decline_ev,
        _StubEvaluator(RuleEvalResult("DECLINE", ["MULE_ACTIVITY"], ["R-F"], True, "frozen")),
    )
    assert res_dec["decision"] == "DECLINE"
    assert res_dec["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert res_dec["balance_after"] == 7000

    # Money-in to frozen account still works
    sal_ev = {
        "seq": 6,
        "type": "SALARY_CREDIT",
        "ts": "2026-12-10T22:35:00+06:00",
        "customer": _customer(),
        "account_id": "A-1",
        "amount": 3000,
        "source": "Employer",
    }
    res_sal = session.process_event(sal_ev, _StubEvaluator(RuleEvalResult("APPROVE", ["NONE"], [], False, "")))
    assert res_sal["decision"] == "APPROVE"
    assert res_sal["balance_after"] == 10000

    # Next money-out from frozen A-1 -> ACCOUNT_FROZEN
    out_after = {**hold_ev, "seq": 7, "ts": "2026-12-10T22:40:00+06:00", "amount": 100}
    res_frz = session.process_event(out_after, _StubEvaluator(RuleEvalResult("APPROVE", ["NONE"], [], False, "")))
    assert res_frz["decision"] == "DECLINE"
    assert res_frz["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert res_frz["matched_rules"] == []
    assert res_frz["balance_after"] == 10000
