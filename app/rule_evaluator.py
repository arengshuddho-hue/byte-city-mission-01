"""AST RuleEvaluator implementing RuleEvaluatorProtocol (Rule Language §1.2–§1.4)."""

from __future__ import annotations

import unicodedata
from typing import Any, Callable

from app.contracts import CompiledRule, CompiledRuleset, RuleEvalResult, RuleEvaluatorProtocol
from app.keyword_table import is_known_keyword

_DECISION_SEVERITY: dict[str, int] = {
    "APPROVE": 0,
    "HOLD": 1,
    "DECLINE": 2,
}


def _is_strict_int(value: Any) -> bool:
    """Return True iff value is an int and NOT a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _strict_equal(a: Any, b: Any) -> bool:
    """Compare two JSON values strictly (bool != int, exact string)."""
    return type(a) is type(b) and a == b


def _normalize_text(text: str) -> str:
    """Unicode NFC normalize and lowercase."""
    return unicodedata.normalize("NFC", text).lower()


def eval_condition(node: dict[str, Any], get_fact: Callable[[str], Any]) -> bool:
    """Evaluate a compiled condition AST node against get_fact(name)."""
    if "all" in node:
        return all(eval_condition(child, get_fact) for child in node["all"])
    if "any" in node:
        return any(eval_condition(child, get_fact) for child in node["any"])
    if "not" in node:
        return not eval_condition(node["not"], get_fact)

    fact_name: str = node["fact"]
    op: str = node["op"]
    target: Any = node.get("value")

    if not is_known_keyword(fact_name):
        fact_val = None
    else:
        fact_val = get_fact(fact_name)

    if op == "is_missing":
        return fact_val is None

    # Every operator other than is_missing is False when fact is missing/null
    if fact_val is None:
        return False

    if op == "eq":
        return _strict_equal(fact_val, target)

    if op == "neq":
        return type(fact_val) is type(target) and fact_val != target

    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_strict_int(fact_val) and _is_strict_int(target)):
            return False
        if op == "gt":
            return fact_val > target
        if op == "gte":
            return fact_val >= target
        if op == "lt":
            return fact_val < target
        return fact_val <= target

    if op == "in":
        if not isinstance(target, list):
            return False
        return any(_strict_equal(fact_val, elem) for elem in target)

    if op == "not_in":
        if not isinstance(target, list):
            return False
        return all(not _strict_equal(fact_val, elem) for elem in target)

    if op == "contains_any":
        if not (isinstance(fact_val, str) and isinstance(target, list)):
            return False
        fact_norm = _normalize_text(fact_val)
        for elem in target:
            if isinstance(elem, str) and _normalize_text(elem) in fact_norm:
                return True
        return False

    return False


class RuleEvaluator(RuleEvaluatorProtocol):
    """Evaluates a CompiledRuleset against event & historical facts."""

    def evaluate(
        self,
        ruleset: CompiledRuleset,
        get_fact: Callable[[str], Any],
    ) -> RuleEvalResult:
        # Ensure enabled rules are evaluated in (priority ASC, id ASC) order
        ordered_rules: list[CompiledRule] = sorted(
            (r for r in ruleset.rules if r.enabled),
            key=lambda r: (r.priority, r.id),
        )

        matched: list[CompiledRule] = []
        for rule in ordered_rules:
            if eval_condition(rule.when, get_fact):
                matched.append(rule)
                if rule.stop:
                    break

        if not matched:
            default_reason = ruleset.default_reason or "NONE"
            return RuleEvalResult(
                decision=ruleset.default_decision,
                reason_codes=[default_reason],
                matched_rules=[],
                freeze=False,
                explanation=f"No rules matched; applied default {ruleset.default_decision} ({default_reason}).",
            )

        # Combine matched rules: highest severity decision wins (DECLINE > HOLD > APPROVE)
        final_decision = max(
            (r.then.decision for r in matched),
            key=lambda d: _DECISION_SEVERITY.get(d, -1),
        )

        # Ordered, deduplicated reason codes; ["NONE"] when only NONE
        seen_reasons: set[str] = set()
        reason_codes: list[str] = []
        for r in matched:
            code = r.then.reason
            if code != "NONE" and code not in seen_reasons:
                seen_reasons.add(code)
                reason_codes.append(code)
        if not reason_codes:
            reason_codes = ["NONE"]

        freeze = final_decision == "DECLINE" and any(
            r.then.freeze for r in matched if r.then.decision == "DECLINE"
        )

        matched_ids = [r.id for r in matched]
        explanation = (
            f"Matched rule(s) {', '.join(matched_ids)} -> "
            f"{final_decision} ({', '.join(reason_codes)})"
            + ("; account frozen" if freeze else "")
            + "."
        )

        return RuleEvalResult(
            decision=final_decision,
            reason_codes=reason_codes,
            matched_rules=matched_ids,
            freeze=freeze,
            explanation=explanation,
        )
