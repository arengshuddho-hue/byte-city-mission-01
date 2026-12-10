"""NightSessionState implementing NightSessionProtocol and the 7-step decision pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.contracts import (
    CompiledRuleset,
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    NightSessionProtocol,
    RuleEvaluatorProtocol,
    make_ack_body,
)
from app.facts_features import (
    FactsAndFeaturesComputer,
    HistoryEntry,
    get_event_path,
    parse_ts,
)


@dataclass
class OpenHold:
    """An open HOLD reservation awaiting an ANALYST_VERDICT."""

    account_id: str
    amount: int
    receiver_account_id: str | None = None


class NightSessionState(NightSessionProtocol):
    """Isolated per-session banking ledger, history, and 7-step decision pipeline."""

    def __init__(
        self,
        session_id: str,
        config: dict[str, Any],
        ruleset: CompiledRuleset,
    ) -> None:
        self.session_id = session_id
        self.config = config
        self.ruleset = ruleset
        self.hold_capacity_per_hour: int = int(config["hold_capacity_per_hour"])

        self.available_balances: dict[str, int] = {
            acc["account_id"]: int(acc["balance"])
            for acc in config.get("accounts", [])
        }
        self.frozen_accounts: set[str] = set()
        self.open_holds: dict[int, OpenHold] = {}
        self.holds_per_dhaka_hour: dict[tuple[date, int], int] = {}
        self.confirmed_fraud_payees: set[str] = set()
        self.beneficiary_adds: dict[tuple[str, str], datetime] = {}
        self.events_by_seq: dict[int, dict[str, Any]] = {}
        self.history: list[HistoryEntry] = []

    def has_account(self, account_id: str) -> bool:
        """Return True if account_id belongs to this session's config.accounts."""
        return account_id in self.available_balances

    def update_ruleset(self, ruleset: CompiledRuleset) -> None:
        """Replace active compiled ruleset for subsequent events."""
        self.ruleset = ruleset

    def process_event(
        self,
        event: dict[str, Any],
        evaluator: RuleEvaluatorProtocol,
    ) -> dict[str, Any]:
        """Process one valid, in-order event and return its HTTP 200 JSON body."""
        seq: int = event["seq"]
        event_type: str = event["type"]
        curr_ts = parse_ts(event["ts"])
        self.events_by_seq[seq] = event

        # Non-money events
        if event_type not in MONEY_IN_TYPES and event_type not in MONEY_OUT_TYPES:
            self._handle_non_money_side_effects(event_type, curr_ts, event)
            self.history.append(HistoryEntry(seq, event_type, curr_ts, event))
            return make_ack_body()

        account_id: str = event["account_id"]
        amount: int = event["amount"]

        # Step 1: Money coming in (always credited, even into a frozen account)
        if event_type in MONEY_IN_TYPES:
            self.available_balances[account_id] += amount
            self.history.append(HistoryEntry(seq, event_type, curr_ts, event))
            return {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": self.available_balances[account_id],
                "explanation": f"{event_type} of {amount} credited to {account_id}.",
            }

        # Step 2: Frozen account
        if account_id in self.frozen_accounts:
            self.history.append(HistoryEntry(seq, event_type, curr_ts, event))
            return {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": self.available_balances[account_id],
                "explanation": f"Account {account_id} is frozen.",
            }

        # Step 3: Insufficient funds
        if self.available_balances[account_id] < amount:
            self.history.append(HistoryEntry(seq, event_type, curr_ts, event))
            return {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": self.available_balances[account_id],
                "explanation": f"Insufficient funds on {account_id}.",
            }

        # Step 4: Rule engine + facts dict (only enabled rules' built-ins & f.* features)
        computer = FactsAndFeaturesComputer(
            event=event,
            curr_ts=curr_ts,
            available_balances=self.available_balances,
            confirmed_fraud_payees=self.confirmed_fraud_payees,
            beneficiary_adds=self.beneficiary_adds,
            history=self.history,
        )
        eval_res = evaluator.evaluate(self.ruleset, computer.get)
        facts: dict[str, Any] = {
            fact_name: computer.get(fact_name)
            for fact_name in sorted(self.ruleset.referenced_facts)
        }

        decision = eval_res.decision
        reason_codes = list(eval_res.reason_codes)
        matched_rules = list(eval_res.matched_rules)
        explanation = eval_res.explanation

        # Step 5: Hold capacity (per Dhaka hour)
        hour_key = (curr_ts.date(), curr_ts.hour)
        if decision == "HOLD":
            used = self.holds_per_dhaka_hour.get(hour_key, 0)
            if used >= self.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
                explanation += " Overridden to APPROVE (HOLD_CAPACITY_EXCEEDED)."

        # Step 6: Freeze (only on final DECLINE when any matched DECLINE rule has freeze=True)
        actions: list[dict[str, str]] = []
        if decision == "DECLINE" and eval_res.freeze:
            actions = [{"type": "FREEZE", "account_id": account_id}]
            self.frozen_accounts.add(account_id)

        # Step 7: Apply money effect, update history, and return
        receiver_id: str | None = None
        if event_type == "TRANSFER" and event.get("rail") == "INTERNAL":
            cp_acc = get_event_path(event, "counterparty.account_id")
            if isinstance(cp_acc, str) and cp_acc in self.available_balances:
                receiver_id = cp_acc

        if decision == "APPROVE":
            self.available_balances[account_id] -= amount
            if receiver_id is not None:
                self.available_balances[receiver_id] += amount
        elif decision == "HOLD":
            self.available_balances[account_id] -= amount
            self.holds_per_dhaka_hour[hour_key] = self.holds_per_dhaka_hour.get(hour_key, 0) + 1
            self.open_holds[seq] = OpenHold(
                account_id=account_id,
                amount=amount,
                receiver_account_id=receiver_id,
            )

        self.history.append(HistoryEntry(seq, event_type, curr_ts, event))
        return {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": self.available_balances[account_id],
            "facts": facts,
            "explanation": explanation,
        }

    def _handle_non_money_side_effects(
        self,
        event_type: str,
        curr_ts: datetime,
        event: dict[str, Any],
    ) -> None:
        if event_type == "BENEFICIARY_ADD":
            cust_id = get_event_path(event, "customer.id")
            ben_acc = get_event_path(event, "beneficiary.account_id")
            if isinstance(cust_id, str) and isinstance(ben_acc, str):
                self.beneficiary_adds[(cust_id, ben_acc)] = curr_ts
            return

        if event_type == "ANALYST_VERDICT":
            ref_seq = event.get("ref_seq")
            verdict = event.get("verdict")
            if not isinstance(ref_seq, int) or isinstance(ref_seq, bool):
                return

            ref_event = self.events_by_seq.get(ref_seq)
            if (
                verdict == "FRAUD"
                and ref_event is not None
                and ref_event.get("type") == "TRANSFER"
            ):
                cp_acc = get_event_path(ref_event, "counterparty.account_id")
                if isinstance(cp_acc, str):
                    self.confirmed_fraud_payees.add(cp_acc)

            open_hold = self.open_holds.pop(ref_seq, None)
            if open_hold is not None:
                if verdict == "FRAUD":
                    self.available_balances[open_hold.account_id] += open_hold.amount
                elif verdict == "LEGIT":
                    if open_hold.receiver_account_id is not None:
                        self.available_balances[open_hold.receiver_account_id] += open_hold.amount
