"""Standalone tests for Shuddha's API, validator, OOO, concurrency, and idempotency track."""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any, Callable

import httpx

from app.contracts import (
    CompilationError,
    CompiledOutcome,
    CompiledRule,
    CompiledRuleset,
    RuleEvalResult,
    make_ack_body,
)
from app.main import create_app


# ---------------------------------------------------------------------------
# Lightweight mocks (no dependency on Ridoy's or Tanvir's files)
# ---------------------------------------------------------------------------

class StubCompiler:
    def __init__(self, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self.calls: list[str] = []

    async def compile_ruleset(self, ruleset_raw: dict[str, Any]) -> CompiledRuleset:
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        self.calls.append(ruleset_raw["version"])
        for r in ruleset_raw["rules"]:
            if "FAIL_COMPILE" in r["text"]:
                raise CompilationError("Cannot compile rule")
        rules = [
            CompiledRule(
                id=r["id"],
                priority=r["priority"],
                enabled=r["enabled"],
                when={"all": []},
                then=CompiledOutcome(
                    decision="DECLINE" if "DECLINE" in r["text"] else "APPROVE",
                    reason="NONE",
                ),
                stop=True,
            )
            for r in ruleset_raw["rules"]
            if r["enabled"]
        ]
        return CompiledRuleset(
            version=ruleset_raw["version"],
            default_decision=ruleset_raw["default"]["decision"],
            default_reason=ruleset_raw["default"]["reason"],
            rules=rules,
            referenced_facts=set(),
        )


class StubEvaluator:
    def evaluate(
        self,
        ruleset: CompiledRuleset,
        get_fact: Callable[[str], Any],
    ) -> RuleEvalResult:
        if ruleset.rules:
            r = ruleset.rules[0]
            return RuleEvalResult(
                decision=r.then.decision,
                reason_codes=[r.then.reason],
                matched_rules=[r.id],
                freeze=r.then.freeze,
                explanation=f"Matched {r.id}",
            )
        return RuleEvalResult(
            decision=ruleset.default_decision,
            reason_codes=[ruleset.default_reason],
            matched_rules=[],
            freeze=False,
            explanation="Default rule",
        )


class StubNightSession:
    def __init__(
        self,
        session_id: str,
        config: dict[str, Any],
        ruleset: CompiledRuleset,
    ) -> None:
        self.session_id = session_id
        self.ruleset = ruleset
        self.balances = {a["account_id"]: a["balance"] for a in config["accounts"]}
        self.processed_seqs: list[int] = []

    def update_ruleset(self, ruleset: CompiledRuleset) -> None:
        self.ruleset = ruleset

    def process_event(
        self,
        event: dict[str, Any],
        evaluator: StubEvaluator,
    ) -> dict[str, Any]:
        self.processed_seqs.append(event["seq"])
        etype = event["type"]
        if etype == "TRANSFER":
            res = evaluator.evaluate(self.ruleset, lambda _: None)
            if res.decision == "APPROVE":
                self.balances[event["account_id"]] -= event["amount"]
            return {
                "decision": res.decision,
                "reason_codes": res.reason_codes,
                "matched_rules": res.matched_rules,
                "actions": [],
                "balance_after": self.balances[event["account_id"]],
                "facts": {},
                "explanation": res.explanation,
            }
        return make_ack_body()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _session_start(
    session_id: str = "S-1",
    *,
    gap_timeout_ms: int = 150,
    rules_text: str = "APPROVE everything",
    balance: int = 50000,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": balance},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {"id": "R-01", "priority": 10, "enabled": True, "text": rules_text}
                ],
            },
        },
    }


def _customer(cid: str = "C-1") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 100,
        "last_active_days": 1,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


def _transfer(
    session_id: str = "S-1",
    seq: int = 2,
    *,
    account_id: str = "A-1",
    amount: int = 1000,
    rail: str = "NPSB",
    cp_account: str = "X-99",
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "ts": f"2026-12-10T22:01:{seq:02d}+06:00",
        "received_at": f"2026-12-10T22:01:{seq:02d}+06:00",
        "type": "TRANSFER",
        "customer": _customer(),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp_account,
            "bank": "Test Bank",
            "name": "Receiver",
            "first_seen": None,
        },
    }


def _login(session_id: str = "S-1", seq: int = 2) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "ts": f"2026-12-10T22:00:{seq:02d}+06:00",
        "received_at": f"2026-12-10T22:00:{seq:02d}+06:00",
        "type": "LOGIN",
        "customer": _customer(),
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": True,
    }


def _make_client(
    delay_s: float = 0.0,
) -> tuple[httpx.AsyncClient, list[StubNightSession], StubCompiler]:
    sessions: list[StubNightSession] = []
    compiler = StubCompiler(delay_s=delay_s)

    def factory(
        sid: str, cfg: dict[str, Any], rs: CompiledRuleset
    ) -> StubNightSession:
        st = StubNightSession(sid, cfg, rs)
        sessions.append(st)
        return st

    app = create_app(compiler=compiler, evaluator=StubEvaluator(), session_factory=factory)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )
    return client, sessions, compiler


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_health_and_validation_errors() -> None:
    async def run() -> None:
        client, _, _ = _make_client()
        async with client:
            r = await client.get("/health")
            assert r.status_code == 200
            assert r.json() == {"status": "ok"}

            # MALFORMED_JSON: syntax, non-object, NaN
            for raw in [b"{bad", b"[]", b'{"a": NaN}']:
                res = await client.post("/decide", content=raw)
                assert res.status_code == 400
                assert res.json() == {"error": "MALFORMED_JSON"}

            # UNKNOWN_SESSION before SESSION_START
            res = await client.post("/decide", json=_login(session_id="NOPE", seq=2))
            assert res.status_code == 400
            assert res.json() == {"error": "UNKNOWN_SESSION"}

            # Start valid session
            res = await client.post("/decide", json=_session_start())
            assert res.status_code == 200
            assert res.json()["decision"] == "ACK"

            # UNKNOWN_TYPE
            bad_type = _login(seq=2)
            bad_type["type"] = "WIRE_OUT"
            res = await client.post("/decide", json=bad_type)
            assert res.status_code == 400
            assert res.json() == {"error": "UNKNOWN_TYPE"}

            # MISSING_FIELD: null amount, absent first_seen key
            bad_missing = _transfer(seq=2)
            bad_missing["amount"] = None
            res = await client.post("/decide", json=bad_missing)
            assert res.status_code == 400
            assert res.json() == {"error": "MISSING_FIELD"}

            bad_cp = _transfer(seq=2)
            del bad_cp["counterparty"]["first_seen"]
            res = await client.post("/decide", json=bad_cp)
            assert res.status_code == 400
            assert res.json() == {"error": "MISSING_FIELD"}

            # INVALID_FIELD: bool as int, negative/zero amount, bad ts, bad rail
            bad_seq_bool = _login(seq=2)
            bad_seq_bool["seq"] = True
            res = await client.post("/decide", json=bad_seq_bool)
            assert res.status_code == 400
            assert res.json() == {"error": "INVALID_FIELD"}

            bad_amt = _transfer(seq=2, amount=0)
            res = await client.post("/decide", json=bad_amt)
            assert res.status_code == 400
            assert res.json() == {"error": "INVALID_FIELD"}

            bad_ts = _login(seq=2)
            bad_ts["ts"] = "2026-12-10T22:00:00Z"
            res = await client.post("/decide", json=bad_ts)
            assert res.status_code == 400
            assert res.json() == {"error": "INVALID_FIELD"}

            bad_rail = _transfer(seq=2, rail="SWIFT")
            res = await client.post("/decide", json=bad_rail)
            assert res.status_code == 400
            assert res.json() == {"error": "INVALID_FIELD"}

            # UNKNOWN_ACCOUNT: normal and INTERNAL counterparty, must NOT consume seq=2
            bad_acc = _transfer(seq=2, account_id="A-999")
            res = await client.post("/decide", json=bad_acc)
            assert res.status_code == 400
            assert res.json() == {"error": "UNKNOWN_ACCOUNT"}

            bad_internal = _transfer(seq=2, rail="INTERNAL", cp_account="X-99")
            res = await client.post("/decide", json=bad_internal)
            assert res.status_code == 400
            assert res.json() == {"error": "UNKNOWN_ACCOUNT"}

            # Valid seq=2 with unknown extra fields must still succeed on seq=2!
            valid_extra = _transfer(seq=2)
            valid_extra["extra_mystery_field"] = {"nested": 123}
            res = await client.post("/decide", json=valid_extra)
            assert res.status_code == 200
            assert res.json()["balance_after"] == 49000

    asyncio.run(run())


def test_out_of_order_and_gap_timeout_stale_seq() -> None:
    async def run() -> None:
        client, sessions, _ = _make_client()
        async with client:
            await client.post("/decide", json=_session_start(gap_timeout_ms=120))
            await client.post("/decide", json=_login(seq=2))

            # Send seq=4 first, then seq=3 after 30ms -> seq=3 executes before seq=4
            task4 = asyncio.create_task(client.post("/decide", json=_transfer(seq=4, amount=500)))
            await asyncio.sleep(0.03)
            task3 = asyncio.create_task(client.post("/decide", json=_transfer(seq=3, amount=1000)))
            r3, r4 = await asyncio.gather(task3, task4)
            assert r3.status_code == 200 and r3.json()["balance_after"] == 49000
            assert r4.status_code == 200 and r4.json()["balance_after"] == 48500
            assert sessions[0].processed_seqs == [2, 3, 4]

            # Drop seq=5 and seq=6; send seq=7 -> executes after ~120ms, not 240ms
            t0 = time.monotonic()
            r7 = await client.post("/decide", json=_transfer(seq=7, amount=500))
            elapsed = time.monotonic() - t0
            assert r7.status_code == 200
            assert r7.json()["balance_after"] == 48000
            assert 0.10 <= elapsed < 0.50

            # Late arrival of dropped seq=5 and seq=6 -> 409 STALE_SEQ
            r5 = await client.post("/decide", json=_login(seq=5))
            r6 = await client.post("/decide", json=_login(seq=6))
            assert r5.status_code == 409 and r5.json() == {"error": "STALE_SEQ"}
            assert r6.status_code == 409 and r6.json() == {"error": "STALE_SEQ"}

    asyncio.run(run())


def test_idempotency_concurrent_duplicates_and_payload_mismatch() -> None:
    async def run() -> None:
        client, sessions, _ = _make_client()
        async with client:
            await client.post("/decide", json=_session_start(gap_timeout_ms=200))

            ev2 = _transfer(seq=2, amount=2000)
            ev3 = _login(seq=3)

            # Fire concurrent duplicate seq=3 while seq=2 is missing (both wait in buffer)
            dup_a = asyncio.create_task(client.post("/decide", json=ev3))
            dup_b = asyncio.create_task(client.post("/decide", json=copy.deepcopy(ev3)))
            await asyncio.sleep(0.02)

            # Concurrent mismatch on in-flight seq=3 -> 409 PAYLOAD_MISMATCH immediately
            ev3_bad = copy.deepcopy(ev3)
            ev3_bad["success"] = False
            r_bad_inflight = await client.post("/decide", json=ev3_bad)
            assert r_bad_inflight.status_code == 409
            assert r_bad_inflight.json() == {"error": "PAYLOAD_MISMATCH"}

            # Release with seq=2
            r2 = await client.post("/decide", json=ev2)
            ra, rb = await asyncio.gather(dup_a, dup_b)
            assert r2.status_code == 200
            assert ra.status_code == 200 and rb.status_code == 200
            assert ra.json() == rb.json()
            # seq=3 executed ONLY once!
            assert sessions[0].processed_seqs == [2, 3]

            # Update rules at seq=4 to DECLINE, then replay seq=2 -> must replay APPROVE!
            r_upd = await client.post(
                "/decide",
                json={
                    "session_id": "S-1",
                    "seq": 4,
                    "ts": "2026-12-10T22:02:00+06:00",
                    "received_at": "2026-12-10T22:02:00+06:00",
                    "type": "RULES_UPDATE",
                    "rules": {
                        "version": "R-2",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {"id": "R-02", "priority": 5, "enabled": True, "text": "DECLINE all"}
                        ],
                    },
                },
            )
            assert r_upd.status_code == 200

            replay_2 = await client.post("/decide", json=ev2)
            assert replay_2.status_code == 200
            assert replay_2.json() == r2.json()

            # Strict bool != int check in payload mismatch
            mismatch = _login(seq=3)
            mismatch["success"] = 1
            # Note: validator rejects success=1 as INVALID_FIELD (400), whereas differing valid payload -> 409
            mismatch_valid = _login(seq=3)
            mismatch_valid["geo"] = "Khulna"
            r_mis = await client.post("/decide", json=mismatch_valid)
            assert r_mis.status_code == 409
            assert r_mis.json() == {"error": "PAYLOAD_MISMATCH"}

    asyncio.run(run())


def test_compilation_failed_422_handling() -> None:
    async def run() -> None:
        client, _, _ = _make_client()
        async with client:
            # Failed SESSION_START -> 422, session still exists with default ruleset
            s_fail = _session_start(session_id="S-FAIL", rules_text="FAIL_COMPILE rule")
            r1 = await client.post("/decide", json=s_fail)
            assert r1.status_code == 422
            assert r1.json() == {"error": "COMPILATION_FAILED"}

            # Replay seq=1 -> exact same 422
            r1_dup = await client.post("/decide", json=s_fail)
            assert r1_dup.status_code == 422
            assert r1_dup.json() == {"error": "COMPILATION_FAILED"}

            # seq=2 reaches fallback default ruleset (APPROVE)
            r2 = await client.post("/decide", json=_transfer(session_id="S-FAIL", seq=2, amount=1000))
            assert r2.status_code == 200
            assert r2.json()["decision"] == "APPROVE"
            assert r2.json()["balance_after"] == 49000

            # Failed RULES_UPDATE keeps previous ruleset active (on a session with DECLINE rule)
            await client.post("/decide", json=_session_start(session_id="S-UPD", rules_text="DECLINE"))
            r_bad_upd = await client.post(
                "/decide",
                json={
                    "session_id": "S-UPD",
                    "seq": 2,
                    "ts": "2026-12-10T22:01:00+06:00",
                    "received_at": "2026-12-10T22:01:00+06:00",
                    "type": "RULES_UPDATE",
                    "rules": {
                        "version": "R-BAD",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [
                            {"id": "R-BAD", "priority": 1, "enabled": True, "text": "FAIL_COMPILE"}
                        ],
                    },
                },
            )
            assert r_bad_upd.status_code == 422
            assert r_bad_upd.json() == {"error": "COMPILATION_FAILED"}

            r3 = await client.post("/decide", json=_transfer(session_id="S-UPD", seq=3, amount=1000))
            assert r3.status_code == 200
            assert r3.json()["decision"] == "DECLINE"

    asyncio.run(run())


def test_concurrency_burst_and_session_isolation() -> None:
    async def run() -> None:
        client, sessions, _ = _make_client()
        async with client:
            await client.post("/decide", json=_session_start(session_id="S-SLOW", gap_timeout_ms=300))
            await client.post("/decide", json=_session_start(session_id="S-FAST", gap_timeout_ms=300, balance=30000))

            # S-SLOW stalls behind missing seq=2
            slow_task = asyncio.create_task(
                client.post("/decide", json=_transfer(session_id="S-SLOW", seq=3, amount=100))
            )

            # S-FAST executes 25 concurrent out-of-order transfers immediately without waiting for S-SLOW!
            t0 = time.monotonic()
            burst_seqs = list(range(2, 27))
            reversed_burst = list(reversed(burst_seqs))
            tasks = [
                asyncio.create_task(
                    client.post("/decide", json=_transfer(session_id="S-FAST", seq=s, amount=1000))
                )
                for s in reversed_burst
            ]
            results = await asyncio.gather(*tasks)
            fast_elapsed = time.monotonic() - t0
            assert fast_elapsed < 0.25  # Isolated from S-SLOW's 300ms gap wait!

            for r in results:
                assert r.status_code == 200
            assert sessions[1].processed_seqs == burst_seqs
            assert sessions[1].balances["A-1"] == 30000 - 25 * 1000

            r_slow = await slow_task
            assert r_slow.status_code == 200

    asyncio.run(run())


def test_all_15_event_types_and_optional_fields() -> None:
    async def run() -> None:
        client, _, _ = _make_client()
        async with client:
            r = await client.post("/decide", json=_session_start())
            assert r.status_code == 200

            events: list[dict[str, Any]] = [
                _login(seq=2),
                {
                    "session_id": "S-1", "seq": 3,
                    "ts": "2026-12-10T22:01:03+06:00", "received_at": "2026-12-10T22:01:03+06:00",
                    "type": "DEVICE_CHANGE", "customer": _customer(),
                    "old_device_id": "D-0", "new_device_id": "D-1",
                },
                {
                    "session_id": "S-1", "seq": 4,
                    "ts": "2026-12-10T22:01:04+06:00", "received_at": "2026-12-10T22:01:04+06:00",
                    "type": "SIM_SWAP", "customer": _customer(),
                },
                {
                    "session_id": "S-1", "seq": 5,
                    "ts": "2026-12-10T22:01:05+06:00", "received_at": "2026-12-10T22:01:05+06:00",
                    "type": "PASSWORD_RESET", "customer": _customer(),
                    "device_id": "D-1", "method": "SMS_OTP",
                },
                {
                    "session_id": "S-1", "seq": 6,
                    "ts": "2026-12-10T22:01:06+06:00", "received_at": "2026-12-10T22:01:06+06:00",
                    "type": "BENEFICIARY_ADD", "customer": _customer(),
                    "beneficiary": {"account_id": "X-5", "bank": "DBBL", "name": "Test"},
                },
                {
                    "session_id": "S-1", "seq": 7,
                    "ts": "2026-12-10T22:01:07+06:00", "received_at": "2026-12-10T22:01:07+06:00",
                    "type": "SALARY_CREDIT", "customer": _customer(),
                    "account_id": "A-1", "amount": 5000, "source": "Acme Corp",
                },
                {
                    "session_id": "S-1", "seq": 8,
                    "ts": "2026-12-10T22:01:08+06:00", "received_at": "2026-12-10T22:01:08+06:00",
                    "type": "REMITTANCE_IN", "customer": _customer(),
                    "account_id": "A-1", "amount": 7000, "source_country": "UAE",
                },
                {
                    "session_id": "S-1", "seq": 9,
                    "ts": "2026-12-10T22:01:09+06:00", "received_at": "2026-12-10T22:01:09+06:00",
                    "type": "BILL_PAY", "customer": _customer(),
                    "account_id": "A-1", "amount": 500, "biller_category": "ELECTRICITY",
                },
                {
                    "session_id": "S-1", "seq": 10,
                    "ts": "2026-12-10T22:01:10+06:00", "received_at": "2026-12-10T22:01:10+06:00",
                    "type": "CARD_TXN", "customer": _customer(),
                    "account_id": "A-1", "amount": 800, "card_id": "CARD-1",
                    "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
                    "entry_mode": "POS",
                },
                {
                    "session_id": "S-1", "seq": 11,
                    "ts": "2026-12-10T22:01:11+06:00", "received_at": "2026-12-10T22:01:11+06:00",
                    "type": "MFS_CASHOUT", "customer": _customer(),
                    "account_id": "A-1", "amount": 1200, "agent_id": "AG-1", "geo": "Dhaka",
                    "memo": None,
                },
                {
                    "session_id": "S-1", "seq": 12,
                    "ts": "2026-12-10T22:01:12+06:00", "received_at": "2026-12-10T22:01:12+06:00",
                    "type": "ANALYST_VERDICT", "ref_seq": 10, "verdict": "LEGIT",
                },
                {
                    "session_id": "S-1", "seq": 13,
                    "ts": "2026-12-10T22:01:13+06:00", "received_at": "2026-12-10T22:01:13+06:00",
                    "type": "SESSION_END",
                },
            ]
            for ev in events:
                resp = await client.post("/decide", json=ev)
                assert resp.status_code == 200

            # Invalid memo type (int) -> 400 INVALID_FIELD
            bad_memo = {
                "session_id": "S-1", "seq": 14,
                "ts": "2026-12-10T22:01:14+06:00", "received_at": "2026-12-10T22:01:14+06:00",
                "type": "MFS_CASHOUT", "customer": _customer(),
                "account_id": "A-1", "amount": 100, "agent_id": "AG-1", "geo": "Dhaka",
                "memo": 123,
            }
            resp = await client.post("/decide", json=bad_memo)
            assert resp.status_code == 400
            assert resp.json() == {"error": "INVALID_FIELD"}

    asyncio.run(run())
