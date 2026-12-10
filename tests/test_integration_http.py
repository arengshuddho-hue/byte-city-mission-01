"""Full end-to-end HTTP integration tests wiring all 3 tracks (no mocks)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from app.main import create_app

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json"


def _assert_expected_body(actual: dict[str, Any], expected: dict[str, Any], event_type: str) -> None:
    assert actual["decision"] == expected["decision"]
    assert actual["reason_codes"] == expected["reason_codes"]
    assert actual["matched_rules"] == expected["matched_rules"]
    assert actual["actions"] == expected["actions"]
    if "balance_after" in expected:
        assert actual["balance_after"] == expected["balance_after"]
    if "facts" in expected:
        assert actual["facts"] == expected["facts"]
    if event_type in {
        "TRANSFER",
        "MFS_CASHOUT",
        "CARD_TXN",
        "BILL_PAY",
        "SALARY_CREDIT",
        "REMITTANCE_IN",
    }:
        assert isinstance(actual.get("explanation"), str)
        assert len(actual["explanation"]) > 0


def test_http_night_0_with_real_ooo_wave() -> None:
    async def run() -> None:
        data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        deliveries = data["deliveries"]
        by_seq = {d["event"]["seq"]: d for d in deliveries}

        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            h = await client.get("/health")
            assert h.status_code == 200
            assert h.json() == {"status": "ok"}

            # seq 1 (SESSION_START) & seq 2 (LOGIN)
            for seq in (1, 2):
                d = by_seq[seq]
                resp = await client.post("/decide", json=d["event"])
                assert resp.status_code == d["status"]
                _assert_expected_body(resp.json(), d["body"], d["event"]["type"])

            # OOO wave: waves[0].order == [4, 3] -> send seq 4 FIRST, then seq 3 after 30ms!
            ooo_order = data["waves"][0]["order"]
            assert ooo_order == [4, 3]
            d4 = by_seq[4]
            d3 = by_seq[3]
            t4 = asyncio.create_task(client.post("/decide", json=d4["event"]))
            await asyncio.sleep(0.03)
            t3 = asyncio.create_task(client.post("/decide", json=d3["event"]))
            r4, r3 = await asyncio.gather(t4, t3)
            assert r3.status_code == d3["status"]
            assert r4.status_code == d4["status"]
            _assert_expected_body(r3.json(), d3["body"], d3["event"]["type"])
            _assert_expected_body(r4.json(), d4["body"], d4["event"]["type"])

            # seq 5 (RULES_UPDATE), seq 6 (TRANSFER -> HOLD), seq 7 (SESSION_END)
            for seq in (5, 6, 7):
                d = by_seq[seq]
                resp = await client.post("/decide", json=d["event"])
                assert resp.status_code == d["status"]
                _assert_expected_body(resp.json(), d["body"], d["event"]["type"])

            # Replay seq 6 idempotently after SESSION_END -> exact same HOLD response!
            d6 = by_seq[6]
            replay6 = await client.post("/decide", json=d6["event"])
            assert replay6.status_code == 200
            _assert_expected_body(replay6.json(), d6["body"], d6["event"]["type"])

    asyncio.run(run())


def test_http_full_pipeline_verdicts_capacity_freeze_and_isolation() -> None:
    async def run() -> None:
        app = create_app()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            cust = {
                "id": "C-10",
                "segment": "SALARIED",
                "age_band": "26-35",
                "account_age_days": 400,
                "last_active_days": 2,
                "avg_monthly_out": 20000,
                "home_geo": "Dhaka",
            }

            # Start session S-INT with 2 rules:
            # 1) confirmed_fraud -> DECLINE & freeze
            # 2) new payee & amount >= 1000 -> HOLD
            r1 = await client.post(
                "/decide",
                json={
                    "session_id": "S-INT",
                    "seq": 1,
                    "ts": "2026-12-10T22:00:00+06:00",
                    "received_at": "2026-12-10T22:00:00+06:00",
                    "type": "SESSION_START",
                    "config": {
                        "night_start": "2026-12-10T22:00:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 1,
                        "gap_timeout_ms": 120,
                        "accounts": [
                            {"account_id": "A-10", "customer_id": "C-10", "balance": 10000},
                            {"account_id": "A-20", "customer_id": "C-20", "balance": 1000},
                        ],
                        "rules": {
                            "version": "R-INT",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [
                                {
                                    "id": "R-CF",
                                    "priority": 10,
                                    "enabled": True,
                                    "text": "If this payee is a confirmed fraudster, then decline it as mule activity, freeze the account, and don't check any further rules.",
                                },
                                {
                                    "id": "R-NEW-HOLD",
                                    "priority": 20,
                                    "enabled": True,
                                    "text": "If the payee is new and the amount is 1000 Taka or more, then hold it for the analysts as an account takeover, and keep checking the rest.",
                                },
                            ],
                        },
                    },
                },
            )
            assert r1.status_code == 200

            def xfer(seq: int, amount: int, rail: str = "NPSB", cp_acc: str = "X-FRAUD") -> dict[str, Any]:
                return {
                    "session_id": "S-INT",
                    "seq": seq,
                    "ts": f"2026-12-10T22:{seq:02d}:00+06:00",
                    "received_at": f"2026-12-10T22:{seq:02d}:00+06:00",
                    "type": "TRANSFER",
                    "customer": cust,
                    "account_id": "A-10",
                    "amount": amount,
                    "rail": rail,
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {
                        "account_id": cp_acc,
                        "bank": "TestBank",
                        "name": "Payee",
                        "first_seen": None,
                    },
                }

            # seq 2: INTERNAL transfer to A-20 -> HOLD (1/1 capacity used; A-20 still 1000)
            r2 = await client.post("/decide", json=xfer(2, 2000, rail="INTERNAL", cp_acc="A-20"))
            assert r2.status_code == 200
            b2 = r2.json()
            assert b2["decision"] == "HOLD"
            assert b2["balance_after"] == 8000
            assert b2["facts"] == {"counterparty.confirmed_fraud": False, "counterparty.is_new": True}

            # seq 3: capacity exceeded -> APPROVE (HOLD_CAPACITY_EXCEEDED), matched_rules keeps R-NEW-HOLD
            r3 = await client.post("/decide", json=xfer(3, 1500, rail="NPSB", cp_acc="X-FRAUD"))
            assert r3.status_code == 200
            b3 = r3.json()
            assert b3["decision"] == "APPROVE"
            assert b3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert b3["matched_rules"] == ["R-NEW-HOLD"]
            assert b3["balance_after"] == 6500

            # seq 4: ANALYST_VERDICT FRAUD on seq 3 -> marks X-FRAUD as confirmed_fraud!
            r4 = await client.post(
                "/decide",
                json={
                    "session_id": "S-INT",
                    "seq": 4,
                    "ts": "2026-12-10T22:04:00+06:00",
                    "received_at": "2026-12-10T22:04:00+06:00",
                    "type": "ANALYST_VERDICT",
                    "ref_seq": 3,
                    "verdict": "FRAUD",
                },
            )
            assert r4.status_code == 200

            # seq 5: ANALYST_VERDICT LEGIT on seq 2 -> A-20 receives 2000 (1000 -> 3000)
            r5 = await client.post(
                "/decide",
                json={
                    "session_id": "S-INT",
                    "seq": 5,
                    "ts": "2026-12-10T22:05:00+06:00",
                    "received_at": "2026-12-10T22:05:00+06:00",
                    "type": "ANALYST_VERDICT",
                    "ref_seq": 2,
                    "verdict": "LEGIT",
                },
            )
            assert r5.status_code == 200

            # seq 6: transfer to X-FRAUD -> R-CF matches, DECLINE + FREEZE!
            r6 = await client.post("/decide", json=xfer(6, 500, rail="NPSB", cp_acc="X-FRAUD"))
            assert r6.status_code == 200
            b6 = r6.json()
            assert b6["decision"] == "DECLINE"
            assert b6["reason_codes"] == ["MULE_ACTIVITY"]
            assert b6["matched_rules"] == ["R-CF"]
            assert b6["actions"] == [{"type": "FREEZE", "account_id": "A-10"}]
            assert b6["balance_after"] == 6500
            assert b6["facts"] == {"counterparty.confirmed_fraud": True, "counterparty.is_new": True}

            # Drop seq 7, send seq 8 -> waits ~120ms, gets ACCOUNT_FROZEN (no facts); late seq 7 -> STALE_SEQ
            r8 = await client.post("/decide", json=xfer(8, 100, rail="NPSB", cp_acc="X-OTHER"))
            assert r8.status_code == 200
            assert r8.json()["decision"] == "DECLINE"
            assert r8.json()["reason_codes"] == ["ACCOUNT_FROZEN"]

            r7_late = await client.post("/decide", json=xfer(7, 100))
            assert r7_late.status_code == 409
            assert r7_late.json() == {"error": "STALE_SEQ"}

            # Verify A-20 really received 2000 from seq 5 LEGIT verdict via bill pay from A-20 (balance 3000)
            r9 = await client.post(
                "/decide",
                json={
                    "session_id": "S-INT",
                    "seq": 9,
                    "ts": "2026-12-10T22:09:00+06:00",
                    "received_at": "2026-12-10T22:09:00+06:00",
                    "type": "BILL_PAY",
                    "customer": {**cust, "id": "C-20"},
                    "account_id": "A-20",
                    "amount": 2500,
                    "biller_category": "ELECTRICITY",
                },
            )
            assert r9.status_code == 200
            assert r9.json()["decision"] == "APPROVE"
            assert r9.json()["balance_after"] == 500

    asyncio.run(run())
