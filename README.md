# Byte City AI Hackathon — Mission 01 (Night Watch)

> RUET CSE Fest 2K27 · Online Preliminary Round (10 December 2026, 6:00 PM – 10:00 PM BST)

## 1. Project Overview & Problem Solved
**Night Watch** is a stateful, real-time banking fraud rule-engine API (`GET /health`, `POST /decide`) that orders out-of-order event streams per isolated `session_id`, compiles natural-English fraud rules into executable rulesets on live updates, computes real-time ledger balances and historical window features, enforces Dhaka-hour analyst hold capacities and account freezes, and guarantees strict idempotency under concurrent bursts.

See [docs/PROBLEM_ANALYSIS.md](docs/PROBLEM_ANALYSIS.md) and [docs/TEAM_WORK_SPLIT.md](docs/TEAM_WORK_SPLIT.md) for the full specification breakdown and 3-member parallel work plan.

## 2. Tech Stack
- **Language / Runtime:** Python 3
- **Framework:** FastAPI + Uvicorn (async HTTP + per-session concurrency)
- **HTTP Client / Tests:** `httpx`, `pytest`, `pytest-asyncio`
- **Hosting:** _TBD (Always-on public HTTPS)_

## 3. Setup & Run Instructions
```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

- **Health Check:** `GET /health` -> HTTP `200` `{"status": "ok"}`

## 4. API / Architecture Overview
- `app/contracts.py` — Shared immutable interfaces & constants
- `app/main.py`, `app/validator.py`, `app/session_manager.py` — HTTP API, strict `400`/`409`/`422` validation, per-session OOO reordering (`gap_timeout_ms`), concurrency & idempotency
- `app/keyword_table.py`, `app/rule_compiler.py`, `app/rule_evaluator.py` — Natural-English rule compiler & AST evaluator
- `app/facts_features.py`, `app/ledger.py` — Built-in facts, 49 sliding-window historical features & 7-step bank ledger pipeline

## 5. AI Models & Coding Assistants Disclosure
- **AI Coding Assistants:** Antigravity (used by all 3 team members)
- **AI APIs / Models Used in App:** _TBD (if LLM fallback is enabled in `rule_compiler.py`)_

## 6. Third-Party Credits
- [FastAPI](https://fastapi.tiangolo.com/)
- [Uvicorn](https://www.uvicorn.org/)
- [HTTPX](https://www.python-httpx.org/)
- [pytest](https://docs.pytest.org/)
