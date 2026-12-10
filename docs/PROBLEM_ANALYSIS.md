# Night Watch — Deep Problem Analysis (Mission 01)

> **Event:** Byte City AI Hackathon (RUET CSE Fest 2K27) — Online Preliminary
> **Window:** 10 December 2026, 6:00 PM – 10:00 PM BST (Submissions lock at 10:00 PM)
> **Evaluation:** 48-hour automated grading (`10 Dec 10:00 PM – 12 Dec 10:00 PM`), zero reruns, no redeploys after 10:00 PM.

---

## 1. Core System Overview

You are building **Night Watch**, a stateful, real-time fraud rule engine exposed as an HTTP JSON service:
- `GET /health` → `200 {"status": "ok"}` (within 90s cold-start window)
- `POST /decide` → receives one event JSON per request, returns synchronous HTTP response (`200`, `400`, `409`, or `422`) within **8 seconds** (including any out-of-order hold-back time).

Each `session_id` is an isolated simulated banking night (`seq = 1..N`), running concurrently with other sessions (`Isolation = 6 marks`, `Concurrency = 12 marks`, rush bursts up to ~30 requests).

---

## 2. Scoring Breakdown (100 Marks + Taka Saved Tie-Breaker)

| Dimension | Marks | Core Requirement |
|---|---:|---|
| Facts & features | 18 | Exact built-in facts + 49 historical features on enabled rules |
| Rule engine | 14 | Exact English rule compilation + AST evaluation |
| Concurrency | 12 | Same-account / same-session bursts never race on balances |
| Out-of-order handling | 12 | Reorder buffer + `gap_timeout_ms` (1500 ms) + `409 STALE_SEQ` |
| Consequences (Taka) | 12 | Follow official rules & analyst verdicts (`Saved_you / Saved_ref`) |
| Ledger | 10 | Balance math, hold reservations, hour capacity, `INTERNAL` credits, freezes |
| Idempotency | 9 | Exact cached `(status, body)` replay on duplicate `seq`, `409 PAYLOAD_MISMATCH` |
| Validation | 7 | Exact `400` error codes without consuming `seq` turn |
| Isolation | 6 | Zero state leakage across `session_id`s |

**Ranking tie-breakers:** Total Score → Total Taka Saved → Explanation Video.

---

## 3. Critical Rules & Hidden Traps (Checklist)

### A. HTTP Validation & Error Ordering (`400` vs `409` vs `422`)
1. **Override FastAPI's default 422!** FastAPI returns `422` on schema errors by default; the spec requires `400 {"error": "<CODE>"}` for all request validation errors. Only `COMPILATION_FAILED` uses `422`.
2. **Invalid `400` events take NO `seq` turn:** Do not store them, do not advance `next_expected_seq`, do not mutate state.
3. **`422 COMPILATION_FAILED` DOES take `seq`'s turn:**
   - Cache `(422, {"error": "COMPILATION_FAILED"})` under `seq` so duplicates replay `422`.
   - Failed `SESSION_START`: session still exists with its `config` and `accounts`, and a fallback empty ruleset (uses `rules.default`).
   - Failed `RULES_UPDATE`: previous compiled ruleset stays active.
4. **Ignore unknown extra fields:** Never reject unrecognized keys (`§7.2`).
5. **Strict types (Python `bool` is an `int` trap!):**
   - `isinstance(True, int)` is `True` in Python — always check `isinstance(x, int) and not isinstance(x, bool)`.
   - `amount > 0` integer; `avg_monthly_out`, `account_age_days`, `last_active_days` integers `>= 0`; `seq >= 1` integer.
   - `ts`, `received_at`: valid calendar timestamps in `YYYY-MM-DDTHH:MM:SS+06:00`.
   - Optional vs null: `memo` may be absent or `null`; `counterparty.first_seen` **key is required**, value may be `YYYY-MM-DD` or `null`. All other listed fields for an event type are required and non-null.
6. **`UNKNOWN_ACCOUNT` check:** Check immediately (since `config.accounts` is fixed at `SESSION_START`) for money events (`account_id`) and `INTERNAL` `TRANSFER` (`counterparty.account_id`).

### B. Out-of-Order, Concurrency & Idempotency
1. **Per-session ordering:**
   - `SESSION_START` (`seq = 1`) arrives first alone; then `next_expected_seq = 2`.
   - If `seq == next_expected_seq`: execute, cache response, increment `next_expected_seq`, drain contiguous buffered `seq`s.
   - If `seq > next_expected_seq`: park `(payload, future)` in buffer and await it.
   - **Gap timeout (`gap_timeout_ms = 1500`):** Whenever buffered events exist ahead of `next_expected_seq`, start a 1500 ms timer for the gap. If `next_expected_seq` does not arrive before timeout expires, skip it (mark dropped/stale), increment `next_expected_seq`, and drain all contiguous buffered events until either buffer is empty or the next missing `seq` (which gets its own fresh gap timer).
   - If `seq < next_expected_seq` and `seq` was skipped → `409 {"error": "STALE_SEQ"}`.
2. **Idempotency + Concurrent Duplicates:**
   - If `seq` already completed (`200` or `422`): compare payload (`==` canonical JSON). Match → return exact stored `(status, body)` (even if rules changed!). Mismatch → `409 {"error": "PAYLOAD_MISMATCH"}`.
   - If `seq` is currently buffered or running and another request arrives with the same `seq`:
     - Payload differs → `409 PAYLOAD_MISMATCH`.
     - Payload matches → await the **same future** so `seq` executes **only once**.
3. **Concurrency:**
   - Never use a global lock across sessions (sessions run in parallel).
   - Serialize state mutation & `seq` processing per `session_id` using `asyncio` per-session locks/coordinators.

### C. Bank Mechanics & 7-Step Decision Pipeline (`§10`)
1. **Money-In (`SALARY_CREDIT`, `REMITTANCE_IN`):**
   - Always credits `account_id` immediately (even if frozen!), responds `APPROVE ["NONE"]`, `matched_rules: []`, `actions: []`, `balance_after`. No rules run, no `facts` needed.
2. **Money-Out (`TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`):**
   - Step 2: Source `account_id` frozen → `DECLINE ["ACCOUNT_FROZEN"]`, `matched_rules: []`, `actions: []`, `balance_after`.
   - Step 3: `available_balance < amount` → `DECLINE ["INSUFFICIENT_FUNDS"]`, `matched_rules: []`, `actions: []`, `balance_after`.
   - Step 4: Evaluate live ruleset + attach `facts` (every built-in fact and `f.*` feature read by any **enabled** rule; never `event.*`, never disabled rules' facts).
   - Step 5: If rule decision is `HOLD` and `holds_in_dhaka_hour >= config.hold_capacity_per_hour`:
     - Override decision → `APPROVE`
     - Override `reason_codes` → `["HOLD_CAPACITY_EXCEEDED"]`
     - **Keep `matched_rules` unchanged!**
     - Does NOT consume hold capacity.
   - Step 6: If final decision is `DECLINE` and **any matched DECLINE rule** has `freeze: true`:
     - `actions = [{"type": "FREEZE", "account_id": account_id}]` and mark account frozen permanently for this night.
   - Step 7: Apply money effect (`APPROVE` debits sender + credits `INTERNAL` receiver; `HOLD` reserves sender amount and uses 1 hour capacity; `DECLINE` changes no balance), set `balance_after`, append event to `history`.
3. **Non-money events (`LOGIN`, `DEVICE_CHANGE`, `SIM_SWAP`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `ANALYST_VERDICT`, `SESSION_START`, `RULES_UPDATE`, `SESSION_END`):**
   - Return `{"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}`.
   - Append valid events to `history` in `seq` order!
4. **`ANALYST_VERDICT` (`§10.4`):**
   - `verdict == "FRAUD"` on an earlier `TRANSFER` (`ref_seq`) sets `counterparty.confirmed_fraud = True` for that `counterparty.account_id` permanently for the night — **regardless of what decision that earlier transfer got**!
   - If `ref_seq` was `HOLD` and is still open:
     - `FRAUD`: release reserved amount back to sender's `available_balance`.
     - `LEGIT`: capture reservation (sender balance already deducted at HOLD; if `INTERNAL` `TRANSFER`, credit receiving `A-` account now!).
   - Closed/non-HOLD/missing/future/non-money `ref_seq`: no money effect.

### D. Rule Language & Facts/Features Subtle Traps
1. **Rule evaluation order:** Sort enabled rules by `(priority ASC, id ASC)` (Unicode code-point order).
2. **Missing facts & type mismatch:**
   - Every operator EXCEPT `is_missing` evaluates to **`false`** if the fact is missing/`null` or mismatched type (including `neq` and `not_in`!). A wrapping `not` flips `false` to `true`.
   - `in` / `not_in`: element of wrong type never equals fact; `bool` ≠ `int`!
   - `contains_any`: Unicode NFC normalize + lowercase both sides; non-string fact → `false`; `""` in array matches any present string.
   - Unknown keyword not in Keyword Table → treated as missing fact (never fail compilation just because a rule mentions an undefined fact like risk score!).
3. **Facts/Features inclusion & defaults (`Rule Language §1.6, §2`):**
   - History includes **every valid, non-duplicate event already processed in this night in `seq` order, whatever decision it got** (even `DECLINE` / `ACCOUNT_FROZEN` / `INSUFFICIENT_FUNDS`).
   - Features see events from **before `RULES_UPDATE`**.
   - **Missing grouping key on current event → feature is `null` (missing), NOT `0`!** (e.g., `f.card_30m` on a `TRANSFER`).
   - **6 features that INCLUDE the current event if it qualifies:**
     1. `f.agents_90m`
     2. `f.card_max_120m`
     3. `f.cp_senders_30m`
     4. `f.out_sum_30m_inc`
     5. `f.senders_15m`
     6. `f.senders_to_cp_60m`
     *(All other 43 feature keywords EXCLUDE the current event!)*
   - Window `[t - W, t]` is **inclusive of both ends**.
   - Distinct counts distinguish types (`(type(v).__name__, v)`).
   - Empty `max` / `last_*` / `mins_since_*` → `null` (missing); empty `count` / `sum` → `0`.
   - `txn.amount_pct_of_monthly_avg = (amount * 100) // max(1, avg_monthly_out)`.
   - `counterparty.first_seen_days = (event_dhaka_date - first_seen_date).days`.
   - `counterparty.mins_since_beneficiary_add = int((t - last_add_ts).total_seconds() // 60)`.

---

## 4. Night 0 (`P-03`) Companion Fixture Reference

Stored at `tests/fixtures/Night_Watch_Night_0.json` (session `S-014`, 7 events):
1. **Out-of-order wave (`waves[0]`):** `{"kind": "ooo", "order": [4, 3]}` — `deliveries[]` lists `seq 3` before `seq 4`, so test harnesses must send `seq 4` (`SIM_SWAP`, `received_at: 23:05:04`) **before** `seq 3` (`LOGIN`, `received_at: 23:06:10`) inside `block: 0` (`<= 100 ms` apart) to simulate the actual out-of-order delivery!
2. **Rule rewording across `RULES_UPDATE` (`seq 1` vs `seq 5`):** `R-ATO-02` keeps the exact same meaning with different natural-English framing (`"on top of both of those"` vs `"when three things come together:"`, `"50000 Taka or more"` vs `"at least 50000 Taka"`).
3. **`facts` completeness (`seq 6`):** Even though `R-ATO-02` did **not** match and `R-ATO-03` did, `seq 6` `body.facts` includes all 4 built-in/feature facts read by **both** enabled rules (`f.mins_since_sim_swap: 15`, `counterparty.is_new: true`, `f.out_count_10m: 0`, `f.failed_logins_45m: 2`), and omits `event.amount`.
4. **Cross-update history (`seq 6`):** `R-ATO-03` was added in `seq 5` (`23:10:00`), yet `f.failed_logins_45m` counts `seq 2` (`22:40:00`) and `seq 3` (`23:03:00`) from before the update (`= 2`).
5. **Hold reservation (`seq 6`):** `HOLD` for `15000` lowers `balance_after` from `80000` to `65000`.

