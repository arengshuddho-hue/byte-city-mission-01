from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from app.contracts import BUILTIN_FACTS
from app.facts_features import _FEATURE_SPECS
from app.main import create_app
from app.rule_compiler import RuleCompiler
from tests.test_api_session import _login, _session_start, _transfer


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test"
    )


def test_catalog_has_exact_facts_and_features() -> None:
    assert len(BUILTIN_FACTS) == 8
    assert len(_FEATURE_SPECS) == 49


def test_section_17_phrasings_compile_to_expected_ast() -> None:
    async def run() -> None:
        compiler = RuleCompiler(llm_base_url="", llm_api_key="")
        phrases = [
            "If the amount is 50000 Taka or more, then decline it as account takeover, and freeze the account, and don't check any further rules.",
            "When the amount is at least 50000, decline it as an account takeover and freeze the account, and keep checking the rest.",
            "Hold it for the analysts as mule activity when the amount is less than 10, and keep checking the rest.",
        ]
        compiled = [
            await compiler.compile_ruleset({
                "version": f"V{i}",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{"id": "R", "priority": 1, "enabled": True, "text": text}],
            })
            for i, text in enumerate(phrases)
        ]
        assert compiled[0].rules[0].when == {"fact": "event.amount", "op": "gte", "value": 50000}
        assert compiled[0].rules[0].then.freeze is True
        assert compiled[1].rules[0].when == {"fact": "event.amount", "op": "gte", "value": 50000}
        assert compiled[2].rules[0].then.decision == "HOLD"

    asyncio.run(run())


def test_real_api_422_consumes_seq_but_400_does_not() -> None:
    async def run() -> None:
        async with _client() as client:
            bad_start = _session_start(session_id="S-EDGE", rules_text="not a rule")
            r = await client.post("/decide", json=bad_start)
            assert r.status_code == 422 and r.json() == {"error": "COMPILATION_FAILED"}
            assert (await client.post("/decide", json=bad_start)).status_code == 422

            bad = _transfer(session_id="S-EDGE", seq=2)
            bad["amount"] = 0
            assert (await client.post("/decide", json=bad)).json() == {"error": "INVALID_FIELD"}
            good = _transfer(session_id="S-EDGE", seq=2)
            assert (await client.post("/decide", json=good)).status_code == 200

    asyncio.run(run())


def test_default_1500ms_gap_stale_and_payload_mismatch() -> None:
    async def run() -> None:
        async with _client() as client:
            start = _session_start(
                session_id="S-GAP",
                gap_timeout_ms=1500,
                rules_text="If the amount is 1 Taka or more, then approve it with no fraud reason, and keep checking the rest.",
            )
            assert (await client.post("/decide", json=start)).status_code == 200
            first = _transfer(session_id="S-GAP", seq=3, amount=100)
            t0 = time.monotonic()
            r3 = await client.post("/decide", json=first)
            elapsed = time.monotonic() - t0
            assert r3.status_code == 200
            assert 1.35 <= elapsed < 2.2
            late = _login(session_id="S-GAP", seq=2)
            assert (await client.post("/decide", json=late)).json() == {"error": "STALE_SEQ"}
            mismatch = dict(first)
            mismatch["amount"] = 101
            r = await client.post("/decide", json=mismatch)
            assert r.status_code == 409 and r.json() == {"error": "PAYLOAD_MISMATCH"}

    asyncio.run(run())


def test_ledger_capacity_freeze_internal_and_verdict_end_to_end() -> None:
    async def run() -> None:
        async with _client() as client:
            start = _session_start(session_id="S-LED", balance=10000, gap_timeout_ms=1500)
            start["config"]["hold_capacity_per_hour"] = 1
            start["config"]["accounts"][1]["balance"] = 5000
            start["config"]["rules"]["rules"][0]["text"] = (
                "If the amount is 1 Taka or more, then hold it for the analysts as account takeover, and keep checking the rest."
            )
            assert (await client.post("/decide", json=start)).status_code == 200
            h = _transfer("S-LED", 2, rail="INTERNAL", cp_account="A-2", amount=2000)
            r = await client.post("/decide", json=h)
            assert r.json()["decision"] == "HOLD"
            assert r.json()["balance_after"] == 8000
            h2 = _transfer("S-LED", 3, rail="INTERNAL", cp_account="A-2", amount=1000)
            r2 = await client.post("/decide", json=h2)
            assert r2.json()["decision"] == "APPROVE"
            assert r2.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            verdict = {"session_id":"S-LED","seq":4,"ts":"2026-12-10T22:04:00+06:00","received_at":"2026-12-10T22:04:00+06:00","type":"ANALYST_VERDICT","ref_seq":2,"verdict":"LEGIT"}
            assert (await client.post("/decide", json=verdict)).status_code == 200

    asyncio.run(run())
