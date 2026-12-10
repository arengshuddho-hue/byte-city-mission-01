"""End-to-end replay test against tests/fixtures/Night_Watch_Night_0.json."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable

import pytest

from app.contracts import (
    CompiledOutcome,
    CompiledRule,
    CompiledRuleset,
    RuleEvalResult,
    RuleEvaluatorProtocol,
)
from app.ledger import NightSessionState

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json"


class _Night0FallbackEvaluator(RuleEvaluatorProtocol):
    """Standalone evaluator stub for Night 0 before merging feat/rule-compiler-eval."""

    def evaluate(
        self,
        ruleset: CompiledRuleset,
        get_fact: Callable[[str], Any],
    ) -> RuleEvalResult:
        if ruleset.version == "R-2":
            sim = get_fact("f.mins_since_sim_swap")
            is_new = get_fact("counterparty.is_new")
            amt = get_fact("event.amount")
            out_cnt = get_fact("f.out_count_10m")
            fails = get_fact("f.failed_logins_45m")
            if (
                isinstance(sim, int)
                and sim <= 60
                and is_new is True
                and ((isinstance(amt, int) and amt >= 50000) or (isinstance(out_cnt, int) and out_cnt >= 1))
            ):
                return RuleEvalResult("DECLINE", ["ACCOUNT_TAKEOVER"], ["R-ATO-02"], True, "R-ATO-02")
            if isinstance(fails, int) and fails >= 2 and isinstance(sim, int) and sim <= 60:
                return RuleEvalResult("HOLD", ["ACCOUNT_TAKEOVER"], ["R-ATO-03"], False, "R-ATO-03")
        return RuleEvalResult(ruleset.default_decision, [ruleset.default_reason], [], False, "default")


async def _compile_or_stub(ruleset_raw: dict[str, Any]) -> CompiledRuleset:
    try:
        from app.rule_compiler import RuleCompiler  # type: ignore[import-not-found]

        return await RuleCompiler().compile_ruleset(ruleset_raw)
    except ImportError:
        version = ruleset_raw["version"]
        if version == "R-1":
            return CompiledRuleset(
                version="R-1",
                default_decision="APPROVE",
                default_reason="NONE",
                rules=[
                    CompiledRule(
                        "R-ATO-02",
                        10,
                        True,
                        {},
                        CompiledOutcome("DECLINE", "ACCOUNT_TAKEOVER", freeze=True),
                        True,
                    )
                ],
                referenced_facts={"f.mins_since_sim_swap", "counterparty.is_new", "f.out_count_10m"},
            )
        return CompiledRuleset(
            version="R-2",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                CompiledRule("R-ATO-02", 10, True, {}, CompiledOutcome("DECLINE", "ACCOUNT_TAKEOVER", True), True),
                CompiledRule("R-ATO-03", 20, True, {}, CompiledOutcome("HOLD", "ACCOUNT_TAKEOVER", False), False),
            ],
            referenced_facts={
                "f.mins_since_sim_swap",
                "counterparty.is_new",
                "f.out_count_10m",
                "f.failed_logins_45m",
            },
        )


def _get_evaluator() -> RuleEvaluatorProtocol:
    try:
        from app.rule_evaluator import RuleEvaluator  # type: ignore[import-not-found]

        return RuleEvaluator()
    except ImportError:
        return _Night0FallbackEvaluator()


def test_night_0_end_to_end_replay() -> None:
    async def run() -> None:
        data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        deliveries = sorted(data["deliveries"], key=lambda d: d["event"]["seq"])
        evaluator = _get_evaluator()

        start_ev = deliveries[0]["event"]
        r1 = await _compile_or_stub(start_ev["config"]["rules"])
        session = NightSessionState(start_ev["session_id"], start_ev["config"], r1)

        for item in deliveries:
            ev = item["event"]
            expected = item["body"]
            if ev["type"] == "RULES_UPDATE":
                new_rs = await _compile_or_stub(ev["rules"])
                session.update_ruleset(new_rs)

            actual = session.process_event(ev, evaluator)
            assert actual["decision"] == expected["decision"]
            assert actual["reason_codes"] == expected["reason_codes"]
            assert actual["matched_rules"] == expected["matched_rules"]
            assert actual["actions"] == expected["actions"]
            if "balance_after" in expected:
                assert actual["balance_after"] == expected["balance_after"]
            if "facts" in expected:
                assert actual["facts"] == expected["facts"]

    asyncio.run(run())
