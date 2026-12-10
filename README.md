# Byte City AI Hackathon — Mission 01 (Night Watch)

> RUET CSE Fest 2K27 · Online Preliminary Round (10 December 2026, 6:00 PM – 10:00 PM BST)

- **Live Deployed Base URL:** https://byte-city-mission-01.onrender.com
- **Live Health Check:** https://byte-city-mission-01.onrender.com/health

## 1. Project Overview & Problem Solved
**Night Watch** is a stateful, real-time banking fraud rule-engine API (`GET /health`, `POST /decide`) that orders out-of-order event streams per isolated `session_id`, compiles natural-English fraud rules into executable AST rulesets on `SESSION_START` and live `RULES_UPDATE`, computes real-time ledger balances and 49 sliding-window historical features, enforces Dhaka-hour analyst hold capacities and account freezes, handles `ANALYST_VERDICT` hold resolution and confirmed-fraud flagging, and guarantees strict idempotency under concurrent bursts.

See [docs/PROBLEM_ANALYSIS.md](docs/PROBLEM_ANALYSIS.md) and [docs/TEAM_WORK_SPLIT.md](docs/TEAM_WORK_SPLIT.md) for the specification breakdown and 3-member parallel work plan.

## 2. Tech Stack
- **Language / Runtime:** Python 3
- **Web Framework & ASGI Server:** FastAPI + Starlette + Uvicorn (`--workers 1` for single-process stateful session coordination)
- **HTTP Client & Tests:** `httpx`, `pytest`, `anyio`, `pytest-asyncio`
- **Hosting:** Render Web Service (`https://byte-city-mission-01.onrender.com`)

## 3. Setup & Run Instructions

### Local Setup
```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

### Production Run Command (Render)
```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
```

### Optional Environment Variables (LLM Fallback in `app/rule_compiler.py`)
- `LLM_BASE_URL` (or `OMNIROUTE_BASE_URL` / `OPENAI_BASE_URL`): Optional OpenAI-compatible `/v1` endpoint (not required; deterministic §1.7 parser handles rules without external calls)
- `LLM_API_KEY` (or `OPENAI_API_KEY`): API key for optional LLM fallback
- `LLM_MODEL`: Model identifier for optional LLM fallback

### Health Check & Tests
- **Local Health Check:** `GET http://127.0.0.1:8000/health` → HTTP `200` `{"status":"ok"}`
- **Live Health Check:** `GET https://byte-city-mission-01.onrender.com/health` → HTTP `200` `{"status":"ok"}`
- **Run Full Test Suite:**
```bash
pytest -v
```

## 4. API / Architecture Overview
- **Endpoints:** `GET /health`, `POST /decide`
- `app/contracts.py` — Shared immutable interfaces, event/enum constants, `ApiError`, and strict JSON equality
- `app/main.py`, `app/validator.py`, `app/session_manager.py` — FastAPI routes, strict `400` JSON/schema validation (overriding FastAPI's default `422`), per-session isolated `asyncio` OOO reorder buffer, `gap_timeout_ms` (`409 STALE_SEQ`), idempotency + concurrent duplicate coalescing (`409 PAYLOAD_MISMATCH`), and `422 COMPILATION_FAILED` handling
- `app/keyword_table.py`, `app/rule_compiler.py`, `app/rule_evaluator.py` — Exact Keyword Table (36 `event.*` fields, 8 built-in facts, 49 `f.*` features), cached deterministic + optional LLM rule compiler, and type-strict AST evaluator
- `app/facts_features.py`, `app/ledger.py` — All 8 built-in facts, 49 historical window features (6 inclusive + 43 exclusive), and 7-step bank ledger decision pipeline

## 5. AI Models & Coding Assistants Disclosure
- **AI Coding Assistants:** Antigravity IDE / coding assistant (including Gemini 4 Hydrogen) used across all 3 team members (`Shuddha`, `Ridoy`, `Tanvir`) for architecture planning, implementation, review, and test generation.
- **AI APIs / Models Used Inside Runtime App:** Primary rule compilation runs deterministically in Python (`app/rule_compiler.py`); an optional OpenAI-compatible LLM fallback path is supported via `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` environment variables (currently unconfigured in production so all rules compile deterministically with zero external latency).

## 6. Third-Party Credits
- [FastAPI](https://fastapi.tiangolo.com/)
- [Starlette](https://www.starlette.io/)
- [Pydantic](https://docs.pydantic.dev/)
- [Uvicorn](https://www.uvicorn.org/)
- [HTTPX](https://www.python-httpx.org/)
- [AnyIO](https://anyio.readthedocs.io/)
- [pytest](https://docs.pytest.org/) & [pytest-asyncio](https://pytest-asyncio.readthedocs.io/)
