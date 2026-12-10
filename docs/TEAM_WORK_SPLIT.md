# Team Work Division — Byte City Mission 01 (Night Watch)

> **Team:** Shuddha (`arengshuddho-hue`), Ridoy (`xnocode`), Tanvir (`alshahriartanvir839-web`)
> **Shared Rule:** Do **NOT** edit files outside your assigned track until integration! Everyone imports shared types from `app/contracts.py` (locked on `main`).
> **Deadline:** **10:00 PM BST** (Submissions lock; zero deploys/commits after 10:00 PM).

---

## Architecture & Zero-Conflict File Ownership

```text
app/
├── contracts.py         # SHARED LOCKED CONTRACT (on main) — do not modify unilaterally
├── main.py              # [Shuddha] FastAPI endpoints (/health, /decide) & error handlers
├── validator.py         # [Shuddha] Strict JSON + schema validation (400 codes)
├── session_manager.py   # [Shuddha] Per-session async lock, OOO buffer, gap_timeout_ms, idempotency
├── keyword_table.py     # [Ridoy]   Exact Keyword Table (event types, fields, facts, features, enums)
├── rule_compiler.py     # [Ridoy]   Hybrid English -> CompiledRuleset compiler (deterministic + LLM fallback + cache)
├── rule_evaluator.py    # [Ridoy]   AST evaluator + priority/stop/type-strict operators
├── ledger.py            # [Tanvir]  7-step decision pipeline, balances, holds, capacity, FREEZE, ANALYST_VERDICT
└── facts_features.py    # [Tanvir]  All 8 built-in facts + all 49 historical features
tests/
├── test_api_session.py  # [Shuddha] Validation (400), concurrency, OOO + gap_timeout (409), idempotency, isolation
├── test_rules.py        # [Ridoy]   Rule compilation + evaluator edge cases (Night 0 rules, types, NFC, stop)
└── test_night0.py       # [Tanvir]  Facts/features + Night_Watch_Night_0.json end-to-end replay + Taka checks
```

---

## Timeline (Target Checkpoints)

| Time (BST) | Milestone |
|---|---|
| **6:45 – 7:00 PM** | Ridoy & Tanvir accept GitHub invite, pull `main`, read `docs/PROBLEM_ANALYSIS.md` + `app/contracts.py`, create their branch |
| **7:00 – 8:30 PM** | All 3 build & unit-test their modules independently with Antigravity |
| **8:30 – 9:00 PM** | Merge branches into `main` (`feat/rule-compiler-eval` → `feat/bank-facts-ledger` → `feat/engine-session-api`) |
| **9:00 – 9:30 PM** | Full integration test: `Night_Watch_Night_0.json` + concurrency + OOO + error suite + latency check |
| **9:30 – 9:50 PM** | Deploy always-on HTTPS service, verify `GET /health` + live `/decide`, run `preflight_check`, make repo public (or share with organizers), record final commit hash & explanation video |
| **Before 10:00 PM** | Submit form & **FREEZE** server + repo completely |

---

## Member 1 — Shuddha (`arengshuddho-hue`)
- **Branch:** `feat/engine-session-api`
- **Files Owned:** `app/main.py`, `app/validator.py`, `app/session_manager.py`, `tests/test_api_session.py`, `Dockerfile` / deploy config, `README.md`
- **Responsibilities:**
  1. `GET /health` → `200 {"status": "ok"}`.
  2. `POST /decide`:
     - Parse raw body bytes (`MALFORMED_JSON` if invalid JSON or non-dict).
     - Strict validation returning **`400 {"error": "<CODE>"}`** (never FastAPI's default `422`!): `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`.
     - Ignore unknown extra fields. Check `not isinstance(v, bool)` on all integer fields.
  3. Per-`session_id` `SessionCoordinator`:
     - Complete isolation between sessions (zero global locks).
     - Idempotency cache `(status, body)` per `seq`, `409 PAYLOAD_MISMATCH` on differing payload (including concurrent duplicates sharing the same in-flight future!).
     - Out-of-order reorder buffer + `config.gap_timeout_ms` (1500 ms) timer skipping missing `seq`s (`409 STALE_SEQ` on late arrival).
     - Strictly serialized in-order execution within each session (`SESSION_START` at `seq=1`, `RULES_UPDATE` calling `RuleCompiler`, `422 COMPILATION_FAILED` taking its `seq` turn and keeping fallback/previous ruleset, all other events calling `NightSessionState.process_event`).
  4. Always-on HTTPS deployment, `README.md` (with AI & library credits), and final submission.

### Copy-Paste Antigravity Prompt for Shuddha
> Read `docs/PROBLEM_ANALYSIS.md`, `docs/TEAM_WORK_SPLIT.md`, and `app/contracts.py` first. My track is **Member 1 (Shuddha)** on branch `feat/engine-session-api`.
> Implement ONLY my assigned files: `app/validator.py`, `app/session_manager.py`, `app/main.py`, and `tests/test_api_session.py` (do NOT modify `app/contracts.py` or Ridoy/Tanvir's files).
> Follow every contract in `app/contracts.py` strictly:
> - Override FastAPI validation so invalid inputs return exact `400 {"error": ...}` (`MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`), ignoring extra fields and distinguishing `bool` from `int`.
> - Build `SessionCoordinator` with per-session `asyncio` locking, out-of-order buffering, `gap_timeout_ms` (1500 ms) skipping + `409 STALE_SEQ`, exact idempotency + `409 PAYLOAD_MISMATCH` (handling concurrent duplicate requests via shared futures), and `422 COMPILATION_FAILED` handling on `SESSION_START`/`RULES_UPDATE`.
> - For unit testing in `tests/test_api_session.py`, use lightweight mock `RuleCompilerProtocol` and `NightSessionProtocol` stubs so tests run standalone before merging. Run `pytest tests/test_api_session.py` and verify all tests pass.

---

## Member 2 — Ridoy (`xnocode`)
- **Branch:** `feat/rule-compiler-eval`
- **Files Owned:** `app/keyword_table.py`, `app/rule_compiler.py`, `app/rule_evaluator.py`, `tests/test_rules.py`
- **Responsibilities:**
  1. `app/keyword_table.py`: Encode the complete Keyword Table from `Night_Watch_Rule_Language.pdf` §2:
     - All 12 event types + plain names
     - All 33 `event.*` fields + types
     - All 8 built-in facts + types
     - All 49 `f.*` features (including all `{N}` windows: `f.failed_logins_{20,30,45,60}m`, `f.out_count_{10,15,20,25,30}m`, `f.out_sum_{15,30,60,90}m`)
     - Published enum plain-English mappings (rails, segments, age bands, entry modes, verdicts) & outcome words.
  2. `app/rule_compiler.py` (`RuleCompiler` implementing `RuleCompilerProtocol`):
     - Hybrid compiler:
       1. In-memory cache keyed by normalized rule `text`.
       2. Fast deterministic parser following `Rule Language §1.7` conventions (boundaries, lists, grouping, not/missing, outcome words, type hints like `"the number 1"`, `"the string \"7000\""`).
       3. Configurable OpenAI-compatible LLM fallback (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` env vars via `httpx.AsyncClient` with strict timeout `<= 4.5s`) for complex/novel English glue, validated strictly against `keyword_table.py` AST rules!
     - Extract `referenced_facts` = set of built-in facts + `f.*` features referenced by **enabled** rules ONLY (exclude `event.*` and disabled rules; keep unknown fact names out or ungraded).
     - Sort compiled enabled rules by `(priority ASC, id ASC)`.
     - Raise `CompilationError` only when text genuinely cannot be compiled into a valid rule.
  3. `app/rule_evaluator.py` (`RuleEvaluator` implementing `RuleEvaluatorProtocol`):
     - Evaluate `all` (empty = `True`), `any` (empty = `False`), `not`, and leaf operators (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any` with `unicodedata.normalize("NFC", ...).lower()`, `is_missing`).
     - Strict type checks (`bool` is NEVER `int`; missing/`null`/type-mismatch → `False` for every op except `is_missing`).
     - Handle `stop: true/false`, `default`, `matched_rules`, `reason_codes` (ordered, deduplicated, `["NONE"]` when empty/only `NONE`), `freeze` (true if final decision is `DECLINE` and any matched DECLINE rule has `freeze=True`), and accurate `explanation`.
  4. Thorough unit tests in `tests/test_rules.py` (including Night 0 `R-1` and `R-2` rules).

### Copy-Paste Antigravity Prompt for Ridoy
> Read `docs/PROBLEM_ANALYSIS.md`, `docs/TEAM_WORK_SPLIT.md`, `app/contracts.py`, and `Night_Watch_Rule_Language.pdf` first. My track is **Member 2 (Ridoy)** on branch `feat/rule-compiler-eval`.
> First run `git checkout -b feat/rule-compiler-eval`. Implement ONLY my assigned files: `app/keyword_table.py`, `app/rule_compiler.py`, `app/rule_evaluator.py`, and `tests/test_rules.py` (do NOT edit `app/contracts.py` or other teammates' files).
> Follow `RuleCompilerProtocol` and `RuleEvaluatorProtocol` from `app/contracts.py`:
> - Encode every single keyword, enum mapping, and operator rule from `Night_Watch_Rule_Language.pdf` §1.3–§2 into `app/keyword_table.py`.
> - Build a hybrid `RuleCompiler`: fast in-memory cache by rule `text` + deterministic parser for §1.7 English phrasing + optional OpenAI-compatible LLM fallback (`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` env vars via `httpx` with <4.5s timeout) validated against the AST schema. Notice unknown facts (not in Keyword Table) must compile as leaf conditions that evaluate to missing, NOT `CompilationError`.
> - Build `RuleEvaluator`: strict `bool` vs `int` typing, missing/`null` -> `False` on all ops except `is_missing`, Unicode NFC lowercase for `contains_any`, priority + `id` tie-break sorting, `stop` handling, `referenced_facts` collection (only built-in + `f.*` on enabled rules).
> - Write comprehensive tests in `tests/test_rules.py` (including loading and compiling the Night 0 `R-1` & `R-2` rule texts directly from `tests/fixtures/Night_Watch_Night_0.json`) and verify `pytest tests/test_rules.py` passes 100%.

---

## Member 3 — Tanvir (`alshahriartanvir839-web`)
- **Branch:** `feat/bank-facts-ledger`
- **Files Owned:** `app/facts_features.py`, `app/ledger.py`, `tests/test_facts_ledger.py`, `tests/test_night0.py`
- **Responsibilities:**
  1. `app/facts_features.py` (`FactsAndFeaturesComputer`):
     - Compute all **8 built-in facts**:
       - `account.balance` (available spendable balance before current event; money-out only)
       - `txn.hour` (Dhaka hour 0–23; money-out only)
       - `txn.geo_is_home` (`geo == customer.home_geo`; money-out events carrying `geo`)
       - `txn.amount_pct_of_monthly_avg` (`(amount * 100) // max(1, avg_monthly_out)`; money-out only)
       - `counterparty.is_new`, `counterparty.first_seen_days` (Dhaka calendar diff), `counterparty.confirmed_fraud`, `counterparty.mins_since_beneficiary_add` (`TRANSFER` only)
     - Compute all **49 features** (`f.agents_90m` through `f.tr_max_60m`, including all `{N}` variants):
       - Return `None` (`null`) immediately if the current event lacks the grouping key (`account_id`, `customer.id`, `card_id`, `device_id`, `counterparty.account_id`)!
       - Enforce exact `[t - W, t]` inclusive window (`0 <= (t - past_ts).total_seconds() <= W * 60`).
       - Strictly distinguish the **6 inclusive features** (`f.agents_90m`, `f.card_max_120m`, `f.cp_senders_30m`, `f.out_sum_30m_inc`, `f.senders_15m`, `f.senders_to_cp_60m`) from all other **exclusive** features!
       - Type-sensitive distinct count (`(type(v).__name__, v)`).
       - Exact empty defaults (`0` for counts/sums; `None` for `max`, `last_*`, `mins_since_*`).
     - Support lookup of `event.<dotted.path>` for rule evaluation, while ensuring ONLY `ruleset.referenced_facts` (built-in + `f.*` on enabled rules) are returned in response `facts`!
  2. `app/ledger.py` (`NightSessionState` implementing `NightSessionProtocol`):
     - Track `available_balance` per account, `frozen_accounts`, `open_holds`, `holds_per_dhaka_hour` (keyed by `(dhaka_date, dhaka_hour)`), `confirmed_fraud_payees`, `beneficiary_adds`, and ordered `event_history`.
     - Implement exact 7-step Decision Pipeline (`Problem Statement §10.2`), including `UNKNOWN_ACCOUNT` check, `HOLD_CAPACITY_EXCEEDED` override (preserving `matched_rules` and NOT consuming capacity!), `FREEZE` actions, and `INTERNAL` transfer credits (immediate on `APPROVE`, delayed until `LEGIT` on `HOLD`).
     - Implement `ANALYST_VERDICT` (`§10.4`): release/capture open holds + permanently flag `counterparty.confirmed_fraud` on `FRAUD` verdict for any `TRANSFER`.
  3. End-to-end Night 0 verifier (`tests/test_night0.py`) + unit tests (`tests/test_facts_ledger.py`).

### Copy-Paste Antigravity Prompt for Tanvir
> Read `docs/PROBLEM_ANALYSIS.md`, `docs/TEAM_WORK_SPLIT.md`, `app/contracts.py`, `Night_Watch_Problem_Statement.pdf`, and `Night_Watch_Rule_Language.pdf` first. My track is **Member 3 (Tanvir)** on branch `feat/bank-facts-ledger`.
> First run `git checkout -b feat/bank-facts-ledger`. Implement ONLY my assigned files: `app/facts_features.py`, `app/ledger.py`, `tests/test_facts_ledger.py`, and `tests/test_night0.py` (do NOT edit `app/contracts.py` or other teammates' files).
> Follow `NightSessionProtocol` and `RuleEvaluatorProtocol` from `app/contracts.py`:
> - Implement ALL 8 built-in facts and ALL 49 `f.*` features (including every `{N}` window) in `app/facts_features.py`. Double-check: (1) missing grouping key on current event returns `None`; (2) only the 6 inclusive features (`f.agents_90m`, `f.card_max_120m`, `f.cp_senders_30m`, `f.out_sum_30m_inc`, `f.senders_15m`, `f.senders_to_cp_60m`) include the current event; (3) `[t-W, t]` window includes both endpoints; (4) `history` includes every valid non-duplicate earlier event regardless of its decision.
> - Implement `NightSessionState` in `app/ledger.py` covering the exact 7-step pipeline: Money-in (`SALARY_CREDIT`, `REMITTANCE_IN`) even to frozen accounts, `ACCOUNT_FROZEN`, `INSUFFICIENT_FUNDS`, Rule evaluation + `facts` dict, Dhaka-hour `HOLD_CAPACITY_EXCEEDED` (keeping `matched_rules`), `FREEZE`, `INTERNAL` transfer receiver credit, and `ANALYST_VERDICT` (`FRAUD`/`LEGIT` hold resolution + `confirmed_fraud`).
> - Write unit tests in `tests/test_facts_ledger.py` and an end-to-end Night 0 test in `tests/test_night0.py` loading `tests/fixtures/Night_Watch_Night_0.json` (and replaying `waves[].order` out-of-order sequences, using a local stub or Ridoy's evaluator once merged). Run `pytest` and verify all tests pass.

---

## Git Workflow for Everyone

```bash
# 1. Accept invite: https://github.com/arengshuddho-hue/byte-city-mission-01/invitations
# 2. Clone and create your branch:
git clone https://github.com/arengshuddho-hue/byte-city-mission-01.git
cd byte-city-mission-01
git checkout -b <your-branch-name>

# 3. Commit early and often at milestones:
git add <your-files>
git commit -m "feat(<scope>): <clear milestone message>"
git push -u origin <your-branch-name>
```

**Merge order at ~8:30 PM:**
1. Merge `feat/rule-compiler-eval` (Ridoy) → `main`
2. Merge `feat/bank-facts-ledger` (Tanvir) → `main`
3. Merge `feat/engine-session-api` (Shuddha) → `main`
4. Run full integrated test suite on `main` (including `Night_Watch_Night_0.json` over real HTTP `POST /decide`)!
