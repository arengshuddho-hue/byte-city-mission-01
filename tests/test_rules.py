"""Comprehensive unit tests for keyword_table, rule_compiler, and rule_evaluator."""

from __future__ import annotations

import asyncio
import json
import unicodedata
from pathlib import Path

import pytest

from app.contracts import CompilationError, CompiledOutcome, CompiledRule, CompiledRuleset
from app.keyword_table import (
    BUILTIN_FACT_TYPES,
    EVENT_FIELD_TYPES,
    EVENT_TYPE_PLAIN_NAMES,
    FEATURE_TYPES,
    INCLUSIVE_FEATURES,
)
from app.rule_compiler import RuleCompiler
from app.rule_evaluator import RuleEvaluator, eval_condition

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json"


def test_keyword_table_counts() -> None:
    assert len(EVENT_TYPE_PLAIN_NAMES) == 12
    assert len(EVENT_FIELD_TYPES) == 36
    assert len(BUILTIN_FACT_TYPES) == 8
    assert len(FEATURE_TYPES) == 49
    assert len(INCLUSIVE_FEATURES) == 6
    assert "f.failed_logins_45m" in FEATURE_TYPES
    assert "f.out_count_10m" in FEATURE_TYPES
    assert "f.out_sum_90m" in FEATURE_TYPES


def test_compile_night0_r1_and_r2_from_fixture() -> None:
    async def run() -> None:
        data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        r1_raw = data["deliveries"][0]["event"]["config"]["rules"]
        r2_raw = data["deliveries"][4]["event"]["rules"]

        compiler = RuleCompiler()
        evaluator = RuleEvaluator()

        # R-1
        r1 = await compiler.compile_ruleset(r1_raw)
        assert r1.version == "R-1"
        assert len(r1.rules) == 1
        assert r1.rules[0].id == "R-ATO-02"
        assert r1.rules[0].then == CompiledOutcome("DECLINE", "ACCOUNT_TAKEOVER", freeze=True)
        assert r1.rules[0].stop is True
        assert r1.referenced_facts == {
            "f.mins_since_sim_swap",
            "counterparty.is_new",
            "f.out_count_10m",
        }

        # R-2 (verify R-ATO-02 AST includes f.mins_since_sim_swap too!)
        r2 = await compiler.compile_ruleset(r2_raw)
        assert r2.version == "R-2"
        assert [r.id for r in r2.rules] == ["R-ATO-02", "R-ATO-03"]
        assert r2.rules[0].when == {
            "all": [
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
                {
                    "any": [
                        {"fact": "event.amount", "op": "gte", "value": 50000},
                        {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                    ]
                },
            ]
        }
        assert r2.rules[0].then == CompiledOutcome("DECLINE", "ACCOUNT_TAKEOVER", freeze=True)
        assert r2.rules[0].stop is True
        assert r2.rules[1].then == CompiledOutcome("HOLD", "ACCOUNT_TAKEOVER", freeze=False)
        assert r2.rules[1].stop is False
        assert r2.referenced_facts == {
            "f.mins_since_sim_swap",
            "counterparty.is_new",
            "f.out_count_10m",
            "f.failed_logins_45m",
        }

        # Evaluate R-2 against Night 0 seq 6 facts
        seq6_facts = {
            "f.mins_since_sim_swap": 15,
            "counterparty.is_new": True,
            "f.out_count_10m": 0,
            "f.failed_logins_45m": 2,
            "event.amount": 15000,
        }
        res = evaluator.evaluate(r2, lambda k: seq6_facts.get(k))
        assert res.decision == "HOLD"
        assert res.reason_codes == ["ACCOUNT_TAKEOVER"]
        assert res.matched_rules == ["R-ATO-03"]
        assert res.freeze is False

        # Evaluate R-2 when amount >= 50000 -> R-ATO-02 matches & stops
        seq6_big = {**seq6_facts, "event.amount": 50000}
        res_big = evaluator.evaluate(r2, lambda k: seq6_big.get(k))
        assert res_big.decision == "DECLINE"
        assert res_big.reason_codes == ["ACCOUNT_TAKEOVER"]
        assert res_big.matched_rules == ["R-ATO-02"]
        assert res_big.freeze is True

    asyncio.run(run())


def test_disabled_rules_and_unknown_facts() -> None:
    async def run() -> None:
        compiler = RuleCompiler()
        ruleset_raw = {
            "version": "R-TEST",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-DISABLED",
                    "priority": 1,
                    "enabled": False,
                    "text": "If the customer's available balance is less than 100, then decline it as mule activity, and don't check any further rules.",
                },
                {
                    "id": "R-UNK",
                    "priority": 10,
                    "enabled": True,
                    "text": "If the customer's risk score is more than 80, then hold it for the analysts as card testing, and keep checking the rest.",
                },
            ],
        }
        compiled = await compiler.compile_ruleset(ruleset_raw)
        assert [r.id for r in compiled.rules] == ["R-UNK"]
        # Disabled rule's account.balance and unknown fact must NOT be in referenced_facts
        assert compiled.referenced_facts == set()

        evaluator = RuleEvaluator()
        res = evaluator.evaluate(compiled, lambda k: None)
        assert res.decision == "APPROVE"
        assert res.reason_codes == ["NONE"]
        assert res.matched_rules == []

    asyncio.run(run())


def test_type_hints_lists_and_negation_compile() -> None:
    async def run() -> None:
        compiler = RuleCompiler()
        ruleset_raw = {
            "version": "R-SYN",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-TYPE",
                    "priority": 5,
                    "enabled": True,
                    "text": 'If whether the payee is new equals the number 1, then decline it as mule activity, and keep checking the rest.',
                },
                {
                    "id": "R-MEMO",
                    "priority": 10,
                    "enabled": True,
                    "text": 'If the memo contains any of these, ignoring case: "Cash", "বিকাশ", then hold it for the analysts as a social engineering scam, and keep checking the rest.',
                },
                {
                    "id": "R-NOT-COUNTRY",
                    "priority": 15,
                    "enabled": True,
                    "text": 'If it is not the case that the merchant\'s country is one of: "BD", then hold it for the analysts as card testing, and don\'t check any further rules.',
                },
            ],
        }
        compiled = await compiler.compile_ruleset(ruleset_raw)
        evaluator = RuleEvaluator()

        # R-TYPE: bool vs int mismatch never matches even when counterparty.is_new is True
        # R-MEMO: matches NFC/case-insensitive Bangla/English
        # R-NOT-COUNTRY: merchant.country is missing -> "in" is False -> "not" makes it True!
        facts = {"counterparty.is_new": True, "event.memo": "send CASH now"}
        res = evaluator.evaluate(compiled, lambda k: facts.get(k))
        assert res.matched_rules == ["R-MEMO", "R-NOT-COUNTRY"]
        assert res.decision == "HOLD"
        assert res.reason_codes == ["SOCIAL_ENGINEERING_SCAM", "CARD_TESTING"]

    asyncio.run(run())


def test_evaluator_strict_types_and_missing_ops() -> None:
    get_missing = lambda _k: None
    for op in ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any"):
        assert eval_condition({"fact": "event.amount", "op": op, "value": 10}, get_missing) is False
    assert eval_condition({"fact": "event.amount", "op": "is_missing", "value": None}, get_missing) is True

    # Empty string is present, not missing
    get_empty = lambda _k: ""
    assert eval_condition({"fact": "event.memo", "op": "is_missing", "value": None}, get_empty) is False
    assert eval_condition({"fact": "event.memo", "op": "contains_any", "value": [""]}, get_empty) is True

    # Bool != int
    get_bool = lambda _k: True
    assert eval_condition({"fact": "counterparty.is_new", "op": "eq", "value": 1}, get_bool) is False
    assert eval_condition({"fact": "counterparty.is_new", "op": "neq", "value": 1}, get_bool) is False
    assert eval_condition({"fact": "counterparty.is_new", "op": "gt", "value": 0}, get_bool) is False
    assert eval_condition({"fact": "counterparty.is_new", "op": "in", "value": [1, "true"]}, get_bool) is False
    assert eval_condition({"fact": "counterparty.is_new", "op": "not_in", "value": [1, "true"]}, get_bool) is True

    # Empty all / any
    assert eval_condition({"all": []}, get_missing) is True
    assert eval_condition({"any": []}, get_missing) is False

    # Unicode NFC normalization in contains_any
    nfd_text = unicodedata.normalize("NFD", "Café")
    nfc_query = unicodedata.normalize("NFC", "CAFÉ")
    assert eval_condition(
        {"fact": "event.memo", "op": "contains_any", "value": [nfc_query]},
        lambda _k: nfd_text,
    ) is True


def test_evaluator_priority_tiebreak_and_stop() -> None:
    evaluator = RuleEvaluator()
    ruleset = CompiledRuleset(
        version="V1",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=[
            CompiledRule(
                id="R-B",
                priority=10,
                enabled=True,
                when={"all": []},
                then=CompiledOutcome("DECLINE", "MULE_ACTIVITY", freeze=True),
                stop=True,
            ),
            CompiledRule(
                id="R-A",
                priority=10,
                enabled=True,
                when={"all": []},
                then=CompiledOutcome("HOLD", "ACCOUNT_TAKEOVER", freeze=False),
                stop=False,
            ),
        ],
    )
    res = evaluator.evaluate(ruleset, lambda _k: None)
    # R-A sorts before R-B on priority tie (10, "R-A") < (10, "R-B")
    assert res.matched_rules == ["R-A", "R-B"]
    assert res.decision == "DECLINE"
    assert res.reason_codes == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]
    assert res.freeze is True


def test_compilation_error_when_unparseable_and_no_llm() -> None:
    async def run() -> None:
        compiler = RuleCompiler(llm_base_url="", llm_api_key="")
        with pytest.raises(CompilationError):
            await compiler.compile_ruleset(
                {
                    "version": "R-BAD",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-BAD-1",
                            "priority": 1,
                            "enabled": True,
                            "text": "This sentence has no valid outcome or condition.",
                        }
                    ],
                }
            )

    asyncio.run(run())


def test_precedence_mixed_lists_neq_bool_and_extra_keywords() -> None:
    async def run() -> None:
        compiler = RuleCompiler(llm_base_url="", llm_api_key="")
        ruleset = await compiler.compile_ruleset(
            {
                "version": "R-EDGE",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-PREC",
                        "priority": 10,
                        "enabled": True,
                        "text": "If either the payee is new or both the amount is at least 50000 Taka and the customer's segment is elderly, then hold it for the analysts as an account takeover, and keep checking the rest.",
                    },
                    {
                        "id": "R-EVT",
                        "priority": 20,
                        "enabled": True,
                        "text": "If either it is a transfer or the amount is more than 10000 Taka, then hold it for the analysts as mule activity, and don't check any further rules.",
                    },
                    {
                        "id": "R-RAIL",
                        "priority": 30,
                        "enabled": True,
                        "text": "If the rail is one of: NPSB, BEFTN or RTGS and the amount is more than 5000 Taka, then hold it for the analysts as mule activity, and keep checking the rest.",
                    },
                    {
                        "id": "R-FRAUD-NEQ",
                        "priority": 40,
                        "enabled": True,
                        "text": "If whether this payee is a confirmed fraudster is not equal to false, then decline it as mule activity, and don't check any further rules.",
                    },
                    {
                        "id": "R-CUST-AMT",
                        "priority": 50,
                        "enabled": True,
                        "text": "If the sum of event.amount over earlier transfers or logins of the same customer in the 60 minutes before this event is at least 20000 Taka, then hold it for the analysts as an account takeover, and keep checking the rest.",
                    },
                    {
                        "id": "R-HOME-GEO",
                        "priority": 60,
                        "enabled": True,
                        "text": 'If the customer\'s usual city or district is not equal to "Dhaka", then hold it for the analysts as account takeover, and keep checking the rest.',
                    },
                ],
            }
        )
        by_id = {r.id: r for r in ruleset.rules}
        assert by_id["R-PREC"].when == {
            "any": [
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
                {
                    "all": [
                        {"fact": "event.amount", "op": "gte", "value": 50000},
                        {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"},
                    ]
                },
            ]
        }
        assert by_id["R-EVT"].when == {
            "any": [
                {"fact": "event.type", "op": "eq", "value": "TRANSFER"},
                {"fact": "event.amount", "op": "gt", "value": 10000},
            ]
        }
        assert by_id["R-RAIL"].when == {
            "all": [
                {"fact": "event.rail", "op": "in", "value": ["NPSB", "BEFTN", "RTGS"]},
                {"fact": "event.amount", "op": "gt", "value": 5000},
            ]
        }
        assert by_id["R-FRAUD-NEQ"].when == {
            "fact": "counterparty.confirmed_fraud",
            "op": "neq",
            "value": False,
        }
        assert by_id["R-CUST-AMT"].when == {
            "fact": "f.cust_amt_60m",
            "op": "gte",
            "value": 20000,
        }
        assert by_id["R-HOME-GEO"].when == {
            "fact": "event.customer.home_geo",
            "op": "neq",
            "value": "Dhaka",
        }

    asyncio.run(run())
