# Night Watch — Byte City AI Hackathon (Mission 01)

> **RUET CSE Fest 2K27 · Online Preliminary Round** (10 December 2026, 6:00 PM – 10:00 PM BST)  
> Stateful, real-time banking fraud rule-engine API (`GET /health`, `POST /decide`) with isolated per-session out-of-order sequencing, dynamic English-to-AST rule compilation, 49 sliding-window features, and Dhaka-hour (`+06:00`) ledger enforcement.

| Item | Details |
| :--- | :--- |
| **Live Base URL** | https://byte-city-mission-01.onrender.com |
| **Live Health Check** | https://byte-city-mission-01.onrender.com/health (`200 {"status":"ok"}`) |
| **Stack** | Python 3 · FastAPI · Starlette · Pydantic · Uvicorn |
| **Test Suite** | `pytest -v` (`26 passed` across unit, Night 0, HTTP integration & adversarial suites) |
| **Hosting** | Render Web Service (`--workers 1`) |

---

## 1. Project Overview & Problem Solved

**Night Watch** processes concurrent, out-of-order banking event streams across isolated simulated sessions (`session_id`) and returns synchronous, deterministic fraud decisions (`APPROVE`, `HOLD`, `DECLINE`, or `ACK`):

- **Strict Schema Validation (`400`)**: Parses raw request bodies and overrides FastAPI's default `422` validation status with exact `400 {"error": "<CODE>"}` responses (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`) without consuming a `seq` turn.
- **Per-Session Isolation & Out-of-Order Sequencing (`409`)**: Each `session_id` runs with its own `asyncio` coordinator, reordering future `seq` arrivals up to `config.gap_timeout_ms` (default `1500 ms`), returning `409 STALE_SEQ` for skipped sequence numbers, and guaranteeing strict idempotency + concurrent duplicate coalescing (`409 PAYLOAD_MISMATCH` on divergent payloads).
- **Hybrid English Rule Engine (`422`)**: Compiles plain-English fraud rules on `SESSION_START` and live `RULES_UPDATE` into executable AST rulesets via a cached deterministic parser (with optional OpenAI-compatible LLM fallback), returning `422 COMPILATION_FAILED` while preserving fallback/previous rulesets.
- **Facts, Sliding Windows & 7-Step Ledger**: Computes `36` `event.*` fields, `8` built-in facts, and `49` historical window features (`6` inclusive + `43` exclusive), while enforcing account balances, hold reservations, Dhaka (`+06:00`) hour analyst hold capacities, account freezes, and `ANALYST_VERDICT` resolutions.

For full specification notes and parallel team ownership, see [docs/PROBLEM_ANALYSIS.md](docs/PROBLEM_ANALYSIS.md) and [docs/TEAM_WORK_SPLIT.md](docs/TEAM_WORK_SPLIT.md).

---

## 2. Repository File Tree

```text
byte-city-mission-01/
├── .gitignore                             # Python, venv, pytest cache, IDE, and env exclusions
├── pytest.ini                             # Pytest configuration (pythonpath & asyncio fixture scope)
├── requirements.txt                       # Runtime & test dependencies (FastAPI, Uvicorn, HTTPX, pytest)
├── README.md                              # Project documentation, file tree, setup & AI disclosures
├── app/
│   ├── __init__.py                        # Application package marker
│   ├── contracts.py                       # Shared immutable protocols, constants, enums, & ApiError codes
│   ├── main.py                            # FastAPI app entrypoint (GET /health, POST /decide, handlers)
│   ├── validator.py                       # Strict raw JSON & schema validator (maps errors to HTTP 400)
│   ├── session_manager.py                 # Per-session isolation, OOO reorder buffer, gap timer, idempotency
│   ├── keyword_table.py                   # Keyword catalog (36 event.* fields, 8 facts, 49 f.* features)
│   ├── rule_compiler.py                   # Cached deterministic English->AST compiler + optional LLM fallback
│   ├── rule_evaluator.py                  # Type-strict AST evaluator with priority & stop-on-match logic
│   ├── facts_features.py                  # 8 built-in facts & 49 sliding-window features (Asia/Dhaka +06:00)
│   └── ledger.py                          # 7-step banking ledger, holds, hour capacity, freeze, & verdicts
├── docs/
│   ├── PROBLEM_ANALYSIS.md                # Night Watch specification breakdown, scoring & edge-case traps
│   └── TEAM_WORK_SPLIT.md                 # 3-member track split, milestones, & Git integration workflow
└── tests/
    ├── fixtures/
    │   └── Night_Watch_Night_0.json       # Official Night 0 simulation event fixture
    ├── test_api_session.py                # HTTP 400 validation, OOO + gap timeout (409), idempotency, bursts
    ├── test_rules.py                      # Keyword table counts, rule compilation (§1.7), & AST evaluator
    ├── test_facts_ledger.py               # 49 features, inclusive/exclusive windows, capacity, holds, freeze
    ├── test_night0.py                     # End-to-end Night 0 replay & Taka/decision verification
    ├── test_integration_http.py           # Full HTTP /decide pipeline with OOO waves & session isolation
    └── test_adversarial_edge_cases.py     # Adversarial edge cases (422 seq turns, 1500ms gap, §1.7 rules)
```

---

## 3. Tech Stack

| Layer | Technology |
| :--- | :--- |
| **Language / Runtime** | Python 3 |
| **Web Framework & ASGI** | FastAPI (`>=0.115.0`), Starlette, Pydantic, Uvicorn (`>=0.30.0`, `--workers 1`) |
| **HTTP Client & Concurrency** | `httpx` (`>=0.27.0`), Python `asyncio`, `anyio` |
| **Testing** | `pytest` (`>=8.3.0`), `pytest-asyncio` (`>=0.24.0`) |
| **Deployment / Hosting** | Render Web Service (https://byte-city-mission-01.onrender.com) |

---

## 4. API & Request Pipeline Overview

### Endpoints
| Method & Path | Purpose | Possible HTTP Statuses |
| :--- | :--- | :--- |
| `GET /health` | Lightweight readiness check returning `{"status":"ok"}` | `200` |
| `POST /decide` | Validates, orders, evaluates, and settles one Night Watch event | `200`, `400`, `409`, `422` |

### Error Codes
- **`400`**: `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`
- **`409`**: `PAYLOAD_MISMATCH`, `STALE_SEQ`
- **`422`**: `COMPILATION_FAILED`

### Processing Flow
```text
POST /decide (raw JSON bytes)
  │
  ├─► app/validator.py         ──► 400 {"error": "..."} (does NOT consume seq)
  │
  └─► app/session_manager.py   (per-session asyncio lock + idempotency + OOO buffer + 1500ms gap timer)
        │
        ├─► seq skipped / mismatch  ──► 409 STALE_SEQ / PAYLOAD_MISMATCH
        ├─► SESSION_START / RULES_UPDATE ──► app/rule_compiler.py (422 COMPILATION_FAILED on invalid rule)
        └─► Money / Non-Money Event ──► app/ledger.py + app/facts_features.py + app/rule_evaluator.py
                                          └─► 200 Decision / ACK response (cached by seq)
```

### Supported Event Types (`15` Total)
- **Control (`3`)**: `SESSION_START`, `SESSION_END`, `RULES_UPDATE`
- **Money-In (`2`)**: `SALARY_CREDIT`, `REMITTANCE_IN`
- **Money-Out (`4`)**: `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`
- **Non-Money Actions (`6`)**: `ANALYST_VERDICT`, `BENEFICIARY_ADD`, `DEVICE_CHANGE`, `LOGIN`, `PASSWORD_RESET`, `SIM_SWAP`

---

## 5. Setup, Run & Verification Instructions

### Local Setup & Run
```bash
# 1. Create and activate a virtual environment
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Start the API server (single worker required for in-memory session state)
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

### Production Run Command (Render)
```bash
uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1
```

### Optional Environment Variables (`app/rule_compiler.py` LLM Fallback)
No environment variables are required for standard operation — the deterministic compiler handles rules locally with zero external API calls. When configured, an optional OpenAI-compatible fallback (`<= 4.5s` timeout) is enabled:

| Variable | Description |
| :--- | :--- |
| `LLM_BASE_URL` | Base `/v1` URL for OpenAI-compatible endpoint (also checks `OMNIROUTE_BASE_URL`, `OPENAI_BASE_URL`) |
| `LLM_API_KEY` | Bearer API key (also checks `OPENAI_API_KEY`) |
| `LLM_MODEL` | Model name for fallback compilation (defaults to `hackathon-architect`) |

### Health Checks & Test Suite
- **Local Health Check:** `GET http://127.0.0.1:8000/health` → `200 {"status":"ok"}`
- **Live Health Check:** `GET https://byte-city-mission-01.onrender.com/health` → `200 {"status":"ok"}`
- **Run Full Test Suite:**
```bash
pytest -v
```

---

## 6. Team & Track Ownership

| Member | GitHub | Track & Modules |
| :--- | :--- | :--- |
| **Shuddha** | `@arengshuddho-hue` | FastAPI endpoints, strict validation (`400`), session ordering/idempotency, deployment & docs (`app/main.py`, `app/validator.py`, `app/session_manager.py`, `README.md`) |
| **Ridoy** | `@xnocode` | Exact keyword table, rule compiler & type-strict AST evaluator (`app/keyword_table.py`, `app/rule_compiler.py`, `app/rule_evaluator.py`) |
| **Tanvir** | `@alshahriartanvir839-web` | Built-in facts, 49 sliding-window features & 7-step banking ledger (`app/facts_features.py`, `app/ledger.py`) |

---

## 7. AI Models & Coding Assistants Disclosure

- **AI Coding Assistants:** **Antigravity** IDE coding assistant (powered by **Gemini** models including **Gemini 4 Hydrogen**, with **OmniRoute** harness integration available in the local toolchain) was used across all 3 team members for architecture breakdown, module implementation, edge-case auditing, and test generation.
- **Runtime AI / Model Usage:** Primary fraud rule compilation in `app/rule_compiler.py` executes deterministically in Python via exact keyword and syntax parsing. An optional OpenAI-compatible LLM fallback (`LLM_BASE_URL` / `OMNIROUTE_BASE_URL` / `OPENAI_BASE_URL`, `LLM_API_KEY` / `OPENAI_API_KEY`, `LLM_MODEL`) is implemented for unrecognized phrasing, and is left unconfigured in production so all rule evaluations run deterministically with zero external latency.

---

## 8. Third-Party Credits

- [FastAPI](https://fastapi.tiangolo.com/) — Web API framework
- [Starlette](https://www.starlette.io/) — ASGI toolkit underlying FastAPI
- [Pydantic](https://docs.pydantic.dev/) — Data validation & models
- [Uvicorn](https://www.uvicorn.org/) — ASGI server
- [HTTPX](https://www.python-httpx.org/) — Async HTTP client (LLM fallback & HTTP integration tests)
- [AnyIO](https://anyio.readthedocs.io/) — Async compatibility layer
- [pytest](https://docs.pytest.org/) & [pytest-asyncio](https://pytest-asyncio.readthedocs.io/) — Automated test runner & async support
