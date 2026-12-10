"""Shared immutable contracts, constants, and protocols for Night Watch.

All three team tracks import from this module so branches merge cleanly.
Do NOT modify this file unilaterally during parallel development.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

# ---------------------------------------------------------------------------
# Event types & enum constants (Problem Statement §7, §8, Rule Language §1-2)
# ---------------------------------------------------------------------------

CONTROL_EVENT_TYPES = frozenset({"SESSION_START", "SESSION_END", "RULES_UPDATE"})

MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

NON_MONEY_ACTION_TYPES = frozenset({
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "DEVICE_CHANGE",
    "LOGIN",
    "PASSWORD_RESET",
    "SIM_SWAP",
})

EVENT_TYPES = CONTROL_EVENT_TYPES | MONEY_TYPES | NON_MONEY_ACTION_TYPES

RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
ENTRY_MODES = frozenset({"ONLINE", "POS"})
VERDICTS = frozenset({"FRAUD", "LEGIT"})
CUSTOMER_SEGMENTS = frozenset({
    "STUDENT",
    "SALARIED",
    "BUSINESS",
    "ELDERLY",
    "EXPAT_FAMILY",
    "GENERAL",
})
AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})

DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
FRAUD_REASONS = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
})
ALL_RULE_REASONS = FRAUD_REASONS | {"NONE"}
SYSTEM_REASON_CODES = frozenset({
    "ACCOUNT_FROZEN",
    "INSUFFICIENT_FUNDS",
    "HOLD_CAPACITY_EXCEEDED",
})

ERROR_HTTP_STATUS: dict[str, int] = {
    "MALFORMED_JSON": 400,
    "MISSING_FIELD": 400,
    "INVALID_FIELD": 400,
    "UNKNOWN_TYPE": 400,
    "UNKNOWN_SESSION": 400,
    "UNKNOWN_ACCOUNT": 400,
    "PAYLOAD_MISMATCH": 409,
    "STALE_SEQ": 409,
    "COMPILATION_FAILED": 422,
}

# Built-in facts (Rule Language §1.5 & §2)
BUILTIN_FACTS = frozenset({
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})


def make_ack_body() -> dict[str, Any]:
    """Return a fresh ACK response body for non-money events."""
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def strict_json_equal(a: Any, b: Any) -> bool:
    """Compare two JSON-decoded Python objects strictly (bool != int)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        return all(strict_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        if len(a) != len(b):
            return False
        return all(strict_json_equal(x, y) for x, y in zip(a, b))
    return a == b


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class ApiError(Exception):
    """Error mapped directly to an HTTP error response {"error": code}."""

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code

    def to_body(self) -> dict[str, str]:
        return {"error": self.code}


class CompilationError(Exception):
    """Raised when an English ruleset cannot be compiled (maps to HTTP 422)."""


# ---------------------------------------------------------------------------
# Compiled Rule & Evaluation Models
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CompiledOutcome:
    decision: str
    reason: str
    freeze: bool = False


@dataclass(frozen=True)
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    then: CompiledOutcome
    stop: bool


@dataclass(frozen=True)
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    # Enabled rules sorted by (priority ASC, id ASC)
    rules: list[CompiledRule] = field(default_factory=list)
    # Built-in facts + f.* features referenced by enabled rules (no event.*)
    referenced_facts: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class RuleEvalResult:
    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool
    explanation: str


# ---------------------------------------------------------------------------
# Cross-Module Protocols
# ---------------------------------------------------------------------------

class RuleCompilerProtocol(Protocol):
    async def compile_ruleset(self, ruleset_raw: dict[str, Any]) -> CompiledRuleset:
        """Compile raw ruleset JSON into CompiledRuleset, or raise CompilationError."""
        ...


class RuleEvaluatorProtocol(Protocol):
    def evaluate(
        self,
        ruleset: CompiledRuleset,
        get_fact: Callable[[str], Any],
    ) -> RuleEvalResult:
        """Evaluate compiled enabled rules against fact lookup callback."""
        ...


class NightSessionProtocol(Protocol):
    def update_ruleset(self, ruleset: CompiledRuleset) -> None:
        """Replace active compiled ruleset for subsequent events."""
        ...

    def process_event(
        self,
        event: dict[str, Any],
        evaluator: RuleEvaluatorProtocol,
    ) -> dict[str, Any]:
        """Process one valid, in-order event and return its HTTP 200 JSON body."""
        ...
