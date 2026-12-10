"""Hybrid English -> CompiledRuleset compiler (Rule Language §1.1–§2).

Architecture:
1. In-memory cache keyed by normalized rule text.
2. Fast deterministic parser covering Rule Language §1.7 & §2 conventions.
3. Optional OpenAI-compatible LLM fallback (LLM_BASE_URL / LLM_API_KEY / LLM_MODEL)
   via httpx.AsyncClient with <= 4.5s timeout, strictly validated against the AST schema.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

import httpx

from app.contracts import (
    ALL_RULE_REASONS,
    CompilationError,
    CompiledOutcome,
    CompiledRule,
    CompiledRuleset,
    DECISIONS,
    RuleCompilerProtocol,
)
from app.keyword_table import (
    AGE_BAND_PLAIN_TO_ENUM,
    ALL_KEYWORD_TYPES,
    ENTRY_MODE_PLAIN_TO_ENUM,
    FAILED_LOGINS_WINDOWS,
    OUT_COUNT_WINDOWS,
    OUT_SUM_WINDOWS,
    PLAIN_TO_EVENT_TYPE,
    RAIL_PLAIN_TO_ENUM,
    REASON_PLAIN_TO_ENUM,
    SEGMENT_PLAIN_TO_ENUM,
    VALID_OPERATORS,
    VERDICT_PLAIN_TO_ENUM,
    is_referenced_fact,
)

# ---------------------------------------------------------------------------
# AST Validation & Referenced Facts Extraction
# ---------------------------------------------------------------------------


def validate_condition_ast(node: Any, depth: int = 0) -> None:
    """Validate that node is a well-formed condition AST."""
    if not isinstance(node, dict) or depth > 16:
        raise CompilationError("Invalid condition node")
    if "all" in node:
        children = node["all"]
        if not isinstance(children, list) or len(node) != 1:
            raise CompilationError("Invalid 'all' node")
        for c in children:
            validate_condition_ast(c, depth + 1)
        return
    if "any" in node:
        children = node["any"]
        if not isinstance(children, list) or len(node) != 1:
            raise CompilationError("Invalid 'any' node")
        for c in children:
            validate_condition_ast(c, depth + 1)
        return
    if "not" in node:
        if len(node) != 1:
            raise CompilationError("Invalid 'not' node")
        validate_condition_ast(node["not"], depth + 1)
        return
    if "fact" in node and "op" in node:
        fact = node["fact"]
        op = node["op"]
        if not isinstance(fact, str) or not fact:
            raise CompilationError("Invalid leaf fact")
        if op not in VALID_OPERATORS:
            raise CompilationError(f"Invalid operator: {op}")
        if op != "is_missing" and "value" not in node:
            raise CompilationError(f"Missing value for operator {op}")
        return
    raise CompilationError(f"Unrecognized condition node keys: {list(node.keys())}")


def extract_referenced_facts(node: dict[str, Any], out: set[str]) -> None:
    """Collect built-in facts and f.* features referenced in an AST."""
    if "all" in node:
        for c in node["all"]:
            extract_referenced_facts(c, out)
    elif "any" in node:
        for c in node["any"]:
            extract_referenced_facts(c, out)
    elif "not" in node:
        extract_referenced_facts(node["not"], out)
    elif "fact" in node:
        fact = node["fact"]
        if is_referenced_fact(fact):
            out.add(fact)


# ---------------------------------------------------------------------------
# Deterministic Outcome + Stop Parser
# ---------------------------------------------------------------------------

_DECISION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bdecline\s+(?:it|the\s+(?:event|transaction|transfer|payment))\b|\bdecline\b", re.I), "DECLINE"),
    (re.compile(r"\bhold\s+(?:it|the\s+(?:event|transaction|transfer|payment))(?:\s+for\s+the\s+analysts)?\b|\bhold\b", re.I), "HOLD"),
    (re.compile(r"\bapprove\s+(?:it|the\s+(?:event|transaction|transfer|payment))\b|\bapprove\b", re.I), "APPROVE"),
]

_REASON_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bas\s+(?:an\s+)?account\s+takeover\b", re.I), "ACCOUNT_TAKEOVER"),
    (re.compile(r"\bas\s+(?:a\s+)?mule\s+activity\b", re.I), "MULE_ACTIVITY"),
    (re.compile(r"\bas\s+(?:a\s+)?social\s+engineering\s+scam\b", re.I), "SOCIAL_ENGINEERING_SCAM"),
    (re.compile(r"\bas\s+(?:a\s+)?card\s+testing\b", re.I), "CARD_TESTING"),
    (re.compile(r"\bas\s+(?:a\s+)?dormant\s+reactivation\b", re.I), "DORMANT_REACTIVATION"),
    (re.compile(r"\bwith\s+no\s+fraud\s+reason\b", re.I), "NONE"),
]

_STOP_TRUE_RE = re.compile(
    r"\b(?:don't|do\s+not)\s+check\s+any\s+further\s+rules\b", re.I
)
_STOP_FALSE_RE = re.compile(r"\bkeep\s+checking\s+the\s+rest\b", re.I)
_FREEZE_RE = re.compile(r"\bfreeze\s+the\s+account\b", re.I)


def _parse_outcome_and_stop(text: str) -> tuple[CompiledOutcome, bool, str]:
    """Extract (CompiledOutcome, stop, remaining_condition_text) from rule text."""
    # Check stop flag anywhere
    stop: bool | None = None
    if _STOP_TRUE_RE.search(text):
        stop = True
    elif _STOP_FALSE_RE.search(text):
        stop = False
    if stop is None:
        raise CompilationError("Could not determine stop flag from rule text")

    # Remove stop sentence/clause from text
    cleaned = re.sub(
        r"(?:[,.]?\s*(?:once\s+that\s+matches\s*,\s*)?(?:and\s+)?(?:don't|do\s+not)\s+check\s+any\s+further\s+rules\.?)",
        "",
        text,
        flags=re.I,
    )
    cleaned = re.sub(
        r"(?:[,.]?\s*(?:once\s+that\s+matches\s*,\s*)?(?:and\s+)?keep\s+checking\s+the\s+rest\.?)",
        "",
        cleaned,
        flags=re.I,
    ).strip(" .,\t\n")

    # Separate condition vs outcome:
    # Pattern A: "If <cond>, then <outcome>" or "When <cond>, then <outcome>"
    # Pattern B: "<outcome> when/if <cond>"
    outcome_str = ""
    cond_str = ""

    # Try "..., then <outcome>"
    m_then = re.search(r",?\s*\bthen\b\s+(.*)$", cleaned, flags=re.I)
    if m_then and re.match(r"^(?:if|when)\b", cleaned, flags=re.I):
        outcome_str = m_then.group(1).strip(" .,")
        cond_str = cleaned[: m_then.start()].strip(" .,")
        cond_str = re.sub(r"^(?:if|when)\s+", "", cond_str, flags=re.I)
    else:
        # Try "<outcome> when/if <cond>" at start
        m_lead = re.match(
            r"^((?:decline|hold|approve)\b[^.!?]*?)\s+\b(?:when|if)\b\s+(.*)$",
            cleaned,
            flags=re.I,
        )
        if m_lead:
            outcome_str = m_lead.group(1).strip(" .,")
            cond_str = m_lead.group(2).strip(" .,")
        else:
            # Try "<cond>, <decline|hold|approve> it ..." at end
            m_tail = re.search(
                r",\s*((?:decline|hold|approve)\s+(?:it|the\s+\w+)\b.*)$",
                cleaned,
                flags=re.I,
            )
            if m_tail:
                outcome_str = m_tail.group(1).strip(" .,")
                cond_str = cleaned[: m_tail.start()].strip(" .,")
                cond_str = re.sub(r"^(?:if|when)\s+", "", cond_str, flags=re.I)
            else:
                raise CompilationError("Could not separate condition and outcome")

    decision: str | None = None
    for pat, dec in _DECISION_PATTERNS:
        if pat.search(outcome_str):
            decision = dec
            break
    if decision is None:
        raise CompilationError("Could not determine decision from outcome")

    reason: str | None = None
    for pat, rsn in _REASON_PATTERNS:
        if pat.search(outcome_str):
            reason = rsn
            break
    if reason is None:
        for phrase, rsn in REASON_PLAIN_TO_ENUM.items():
            if phrase in outcome_str.lower():
                reason = rsn
                break
    if reason is None:
        raise CompilationError("Could not determine reason from outcome")

    freeze = decision == "DECLINE" and bool(_FREEZE_RE.search(outcome_str))
    return CompiledOutcome(decision=decision, reason=reason, freeze=freeze), stop, cond_str


# ---------------------------------------------------------------------------
# Deterministic Condition Parser
# ---------------------------------------------------------------------------

_QUOTED_STR_RE = re.compile(r'"([^"]*)"')


def _strip_leading_prefixes(s: str) -> str:
    s = s.strip(" .,\t\n")
    prefixes = [
        r"^on\s+top\s+of\s+(?:both|all)\s+of\s+those\s*,?\s*",
        r"^in\s+addition\s*,?\s*",
        r"^also\s*,?\s*",
        r"^that\s+",
    ]
    for p in prefixes:
        s = re.sub(p, "", s, flags=re.I).strip()
    return s


_LIST_CTX_RE = re.compile(
    r"\b(?:is\s+(?:one|none)\s+of|contains\s+any\s+of)\b[^.]*$", re.I
)
_CLAUSE_START_OR_VERB_RE = re.compile(
    r"^(?:both\b|either\b|it\s+is\b|it's\b|the\b|whether\b|this\b|any\b|all\b|"
    r"on\s+top\b|a\s+transfer\b|an?\s+mfs\b|a\s+card\b|a\s+bill\b|a\s+login\b)|"
    r"\b(?:is|are|was|were|has|have|had|equals?|contains|exceeds|swapped|reset|moved|"
    r"more\s+than|less\s+than|at\s+least|at\s+most|no\s+more|or\s+more|or\s+less|minutes?\s+ago)\b",
    re.I,
)


def _inside_trailing_list(before: str, after: str) -> bool:
    """Return True if we are splitting inside an unclosed 'is one of / contains any of' list."""
    if not _LIST_CTX_RE.search(before):
        return False
    # Look at the next token before any comma/conjunction
    head = re.split(r"\s+(?:and|or)\s+|,", after, maxsplit=1, flags=re.I)[0].strip()
    return not _CLAUSE_START_OR_VERB_RE.search(head) and not _CLAUSE_START_OR_VERB_RE.search(after.split(",")[0])


def _split_top_level(text: str, sep_word: str) -> list[str]:
    """Split text by top-level 'and'/'or', respecting quotes, parens, lists, and both/either pairing."""
    parts: list[str] = []
    in_quotes = False
    paren_depth = 0
    scope_stack: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(text)
    target = sep_word.lower()

    while i < n:
        ch = text[i]
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
            i += 1
            continue
        if not in_quotes:
            if ch == "(":
                paren_depth += 1
            elif ch == ")" and paren_depth > 0:
                paren_depth -= 1

            if paren_depth == 0 and (i == 0 or text[i - 1] in " ,)("):
                rest = text[i:]
                if re.match(r"^both\s+(?!of\b)", rest, flags=re.I):
                    scope_stack.append("both")
                elif re.match(r"^either\s+(?!of\b)", rest, flags=re.I):
                    scope_stack.append("either")

                m_and_pair = re.match(r"^(?:,\s*)?\band\b\s+", rest, flags=re.I)
                m_or_pair = re.match(r"^(?:,\s*)?\bor\b\s+", rest, flags=re.I)

                if target == "and" and m_and_pair:
                    after = rest[m_and_pair.end() :].lstrip()
                    before = "".join(buf).strip()
                    if not _inside_trailing_list(before, after):
                        if scope_stack and scope_stack[-1] == "both":
                            scope_stack.pop()
                            if not scope_stack:
                                if before:
                                    parts.append(before)
                                buf = []
                                i += m_and_pair.end()
                                continue
                        elif not scope_stack:
                            if before:
                                parts.append(before)
                            buf = []
                            i += m_and_pair.end()
                            continue
                elif target == "or" and m_or_pair:
                    after = rest[m_or_pair.end() :].lstrip()
                    before = "".join(buf).strip()
                    skip_phrase = bool(
                        re.match(r"^(?:more|less|null|older|above|fewer)\b", after, flags=re.I)
                        or (
                            re.search(
                                r"(?:outgoing\s+payments?|transfers?|logins?|cash-outs?|card\s+payments?|bill\s+payments?)\s*(?:\([^)]*)?$",
                                before,
                                flags=re.I,
                            )
                            and re.match(
                                r"^(?:mfs\s+cash-?outs?|bill\s+payments?|card\s+payments?|logins?|transfers?)\b",
                                after,
                                flags=re.I,
                            )
                        )
                        or (
                            re.search(r"\bcity\s*$", before, flags=re.I)
                            and re.match(r"^district\b", after, flags=re.I)
                        )
                        or (
                            re.search(r"\bonline\s*$", before, flags=re.I)
                            and re.match(r"^(?:pos|point\s+of\s+sale)\b", after, flags=re.I)
                        )
                        or (
                            re.search(r"\bfraud\s*$", before, flags=re.I)
                            and re.match(r"^legit(?:imate)?\b", after, flags=re.I)
                        )
                        or _inside_trailing_list(before, after)
                    )
                    if not skip_phrase:
                        if scope_stack and scope_stack[-1] == "either":
                            scope_stack.pop()
                            if not scope_stack:
                                if before:
                                    parts.append(before)
                                buf = []
                                i += m_or_pair.end()
                                continue
                        elif not scope_stack:
                            if before:
                                parts.append(before)
                            buf = []
                            i += m_or_pair.end()
                            continue
                else:
                    if m_and_pair and scope_stack and scope_stack[-1] == "both":
                        after_opp = rest[m_and_pair.end() :].lstrip()
                        if not _inside_trailing_list("".join(buf).strip(), after_opp):
                            scope_stack.pop()
                    elif m_or_pair and scope_stack and scope_stack[-1] == "either":
                        after_opp = rest[m_or_pair.end() :].lstrip()
                        if not re.match(r"^(?:more|less|null|older|above|fewer)\b", after_opp, flags=re.I):
                            scope_stack.pop()

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip(" ,")
    if tail:
        parts.append(tail)
    return parts


def _split_spoken_list(text: str, sep_word: str) -> list[str]:
    """Split a spoken list ('A, B, and C' or 'A, B, or C') respecting quotes, parens, and nesting."""
    conj_parts = _split_top_level(text, sep_word)
    result: list[str] = []
    for chunk in conj_parts:
        # Further split chunk on top-level commas not inside quotes/parens/contains_any/lists/both/either
        in_quotes = False
        paren_depth = 0
        scope_stack: list[str] = []
        buf: list[str] = []
        i = 0
        n = len(chunk)
        while i < n:
            ch = chunk[i]
            if ch == '"':
                in_quotes = not in_quotes
                buf.append(ch)
                i += 1
                continue
            if not in_quotes:
                if ch == "(":
                    paren_depth += 1
                elif ch == ")" and paren_depth > 0:
                    paren_depth -= 1
                if paren_depth == 0:
                    rest = chunk[i:]
                    if i == 0 or chunk[i - 1] in " ,)(":
                        if re.match(r"^both\s+(?!of\b)", rest, flags=re.I):
                            scope_stack.append("both")
                        elif re.match(r"^either\s+(?!of\b)", rest, flags=re.I):
                            scope_stack.append("either")
                        elif scope_stack and scope_stack[-1] == "both" and re.match(r"^(?:,\s*)?\band\b\s+", rest, flags=re.I):
                            scope_stack.pop()
                        elif scope_stack and scope_stack[-1] == "either" and re.match(r"^(?:,\s*)?\bor\b\s+", rest, flags=re.I):
                            after_or = rest[re.match(r"^(?:,\s*)?\bor\b\s+", rest, flags=re.I).end() :].lstrip()
                            if not re.match(r"^(?:more|less|null|older|above|fewer)\b", after_or, flags=re.I):
                                scope_stack.pop()
                    if ch == "," and not scope_stack:
                        before = "".join(buf).strip()
                        after = chunk[i + 1 :].lstrip()
                        if (
                            not re.search(r"\bcontains\s+any\s+of(?:\s+these)?\s*$", before, flags=re.I)
                            and not _inside_trailing_list(before, after)
                            and _CLAUSE_START_OR_VERB_RE.search(after.split(",")[0])
                        ):
                            if before:
                                result.append(before)
                            buf = []
                            i += 1
                            continue
            buf.append(ch)
            i += 1
        tail = "".join(buf).strip(" ,")
        if tail:
            result.append(tail)
    return result


def _parse_typed_value(raw: str, expected_type: str | None = None) -> Any:
    """Parse a literal value from English text, honoring explicit type hints."""
    s = raw.strip(" .,\t\n")
    # Explicit type hints (§1.7: "the number 1", "the string \"7000\"")
    m_num = re.match(r"^(?:the\s+)?number\s+(-?\d+)$", s, flags=re.I)
    if m_num:
        return int(m_num.group(1))
    m_str = re.match(r'^(?:the\s+)?string\s+"([^"]*)"$', s, flags=re.I)
    if m_str:
        return m_str.group(1)

    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    if s.lower() == "null":
        return None

    m_q = re.fullmatch(r'"([^"]*)"', s)
    if m_q:
        return m_q.group(1)

    m_int = re.fullmatch(r"(-?\d+)(?:\s*(?:taka|minutes?|mins?|days?|times?))?", s, flags=re.I)
    if m_int:
        return int(m_int.group(1))

    low = re.sub(r"^(?:an?|the)\s+", "", s.lower()).strip()
    if low in RAIL_PLAIN_TO_ENUM:
        return RAIL_PLAIN_TO_ENUM[low]
    if low in SEGMENT_PLAIN_TO_ENUM:
        return SEGMENT_PLAIN_TO_ENUM[low]
    if low in AGE_BAND_PLAIN_TO_ENUM:
        return AGE_BAND_PLAIN_TO_ENUM[low]
    if low in ENTRY_MODE_PLAIN_TO_ENUM:
        return ENTRY_MODE_PLAIN_TO_ENUM[low]
    if low in VERDICT_PLAIN_TO_ENUM:
        return VERDICT_PLAIN_TO_ENUM[low]
    if low in PLAIN_TO_EVENT_TYPE:
        return PLAIN_TO_EVENT_TYPE[low]

    if expected_type == "str":
        return s.strip('"')
    return s


def _parse_list_items(raw: str, expected_type: str | None = None) -> list[Any]:
    """Parse a list of items from English ('"A", "B" or "C"' or 'the number 1, "7000"')."""
    s = raw.strip(" .,\t\n")
    if re.search(r"\bempty\s+list\b", s, flags=re.I):
        return []
    # Split outside quotes on ',' or 'or' / 'and' so mixed-type items are preserved
    tokens: list[str] = []
    buf: list[str] = []
    in_quotes = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
            i += 1
            continue
        if not in_quotes:
            rest = s[i:]
            m_sep = re.match(r"^(?:\s*,\s*(?:(?:or|and)\s+)?|\s+(?:or|and)\s+)", rest, flags=re.I)
            if m_sep:
                tok = "".join(buf).strip()
                if tok:
                    tokens.append(tok)
                buf = []
                i += m_sep.end()
                continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        tokens.append(tail)
    return [_parse_typed_value(t, expected_type) for t in tokens if t]


def _extract_number(text: str) -> int | None:
    m = re.search(r"(?<![A-Za-z0-9_.-])(-?\d+)(?:\s*(?:taka|minutes?|mins?|days?|times?|%))?", text, flags=re.I)
    return int(m.group(1)) if m else None


def _resolve_fact_and_leaf(clause: str) -> dict[str, Any] | None:
    """Resolve a single atomic English clause into a leaf AST dict."""
    s = _strip_leading_prefixes(clause)
    low = s.lower()

    # 1. Empty condition group
    if "empty list of conditions" in low:
        return {"all": []}

    # 2. Direct special boolean / event phrasing
    # "it's a transfer to a payee they have never paid before"
    if re.search(r"\btransfer\s+to\s+(?:a\s+)?payee\b.*\bnever\s+paid\s+before\b", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.search(r"\bpayee\b.*\bnever\s+paid\s+before\b|\bpayee\s+is\s+new\b|\bwhether\s+the\s+payee\s+is\s+new\b", low):
        if "not" in low and "is not equal to" not in low:
            pass
        # Check if explicit operator follows
        if not re.search(r"\b(?:equals|is\s+equal\s+to|is\s+missing)\b", low):
            return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    if re.search(r"\bconfirmed\s+fraud(?:ster)?\b|\bconfirmed\s+as\s+(?:a\s+)?fraudster\b", low):
        if not re.search(r"\b(?:equals|is\s+equal\s+to|is\s+not\s+equal\s+to|is\s+something\s+other\s+than|is\s+missing|is\s+one\s+of|is\s+none\s+of|is\s+(?:true|false))\b", low):
            val = False if re.search(r"\bnot\b", low) else True
            return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": val}

    if re.search(r"\bfrom\s+(?:the\s+)?(?:customer'?s?\s+)?home\s+(?:geo|city|district)\b|\bgeo\s+is\s+home\b", low):
        if not re.search(r"\b(?:equals|is\s+equal\s+to|is\s+not\s+equal\s+to|is\s+something\s+other\s+than|is\s+missing|is\s+one\s+of|is\s+none\s+of|is\s+(?:true|false))\b", low):
            val = False if re.search(r"\bnot\b", low) else True
            return {"fact": "txn.geo_is_home", "op": "eq", "value": val}

    # Direct event type phrasing: "it is a transfer", "this event is a card payment", etc.
    m_evt_lit = re.match(
        r"^(?:it's|it\s+is|this(?:\s+event)?\s+is|the\s+event(?:\s+type)?\s+is)\s+(?:an?\s+)?(.+)$",
        low,
    )
    if m_evt_lit:
        cand = m_evt_lit.group(1).strip()
        if cand in PLAIN_TO_EVENT_TYPE:
            return {"fact": "event.type", "op": "eq", "value": PLAIN_TO_EVENT_TYPE[cand]}

    # 3. Identify fact keyword from phrase
    fact = _identify_fact_keyword(low)
    if fact is None:
        return None

    # 4. Identify operator and value
    expected_type = ALL_KEYWORD_TYPES.get(fact)

    # is_missing
    if re.search(r"\bis\s+missing(?:\s+or\s+null)?\b|\bis\s+null\b", low):
        return {"fact": fact, "op": "is_missing", "value": None}

    # contains_any
    m_ca = re.search(r"\bcontains\s+any\s+of(?:\s+these)?(?:\s*,\s*ignoring\s+case)?\s*:\s*(.+)$", s, flags=re.I)
    if m_ca:
        return {"fact": fact, "op": "contains_any", "value": _parse_list_items(m_ca.group(1), "str")}

    # in / not_in
    m_nin = re.search(r"\bis\s+none\s+of(?:\s+these)?\s*:?\s*(.+)$", s, flags=re.I)
    if m_nin:
        return {"fact": fact, "op": "not_in", "value": _parse_list_items(m_nin.group(1), expected_type)}
    m_in = re.search(r"\bis\s+(?:one\s+of(?:\s+these)?)\s*:?\s*(.+)$", s, flags=re.I)
    if m_in:
        return {"fact": fact, "op": "in", "value": _parse_list_items(m_in.group(1), expected_type)}

    # neq
    m_neq = re.search(r"\b(?:is\s+not\s+equal\s+to|is\s+something\s+other\s+than)\s+(.+)$", s, flags=re.I)
    if m_neq:
        return {"fact": fact, "op": "neq", "value": _parse_typed_value(m_neq.group(1), expected_type)}

    # Time-ago phrasing: "60 minutes ago or less" -> lte 60
    m_ago_lte = re.search(r"\b(-?\d+)\s+minutes?\s+ago\s+or\s+less\b", low)
    if m_ago_lte:
        return {"fact": fact, "op": "lte", "value": int(m_ago_lte.group(1))}
    m_ago_lt = re.search(r"\b(?:less\s+than|fewer\s+than)\s+(-?\d+)\s+minutes?\s+ago\b", low)
    if m_ago_lt:
        return {"fact": fact, "op": "lt", "value": int(m_ago_lt.group(1))}
    m_ago_gte = re.search(r"\b(-?\d+)\s+minutes?\s+ago\s+or\s+more\b", low)
    if m_ago_gte:
        return {"fact": fact, "op": "gte", "value": int(m_ago_gte.group(1))}

    # Numeric comparisons: gte, lte, gt, lt
    m_gte = re.search(r"\b(?:is\s+)?(?:at\s+least)\s+(-?\d+)\b|\b(-?\d+)\s*(?:taka|minutes?|mins?|days?|times?|%)?\s+or\s+more\b", low)
    if m_gte:
        val = int(m_gte.group(1) or m_gte.group(2))
        return {"fact": fact, "op": "gte", "value": val}

    m_lte = re.search(r"\b(?:is\s+)?(?:no\s+more\s+than|at\s+most)\s+(-?\d+)\b|\b(-?\d+)\s*(?:taka|minutes?|mins?|days?|times?|%)?\s+or\s+less\b", low)
    if m_lte:
        val = int(m_lte.group(1) or m_lte.group(2))
        return {"fact": fact, "op": "lte", "value": val}

    m_gt = re.search(r"\b(?:is\s+)?(?:more\s+than|greater\s+than)\s+(-?\d+)\b", low)
    if m_gt:
        return {"fact": fact, "op": "gt", "value": int(m_gt.group(1))}

    m_lt = re.search(r"\b(?:is\s+)?(?:less\s+than|fewer\s+than)\s+(-?\d+)\b", low)
    if m_lt:
        return {"fact": fact, "op": "lt", "value": int(m_lt.group(1))}

    # eq: "equals X", "is equal to X", "is X", "sent by RTGS", etc.
    m_eq = re.search(r"\b(?:is\s+equal\s+to|equals|is)\s+(.+)$", s, flags=re.I)
    if m_eq:
        val_raw = m_eq.group(1).strip()
        # Handle "the number 1" or "the string \"7000\"" or enum or int
        return {"fact": fact, "op": "eq", "value": _parse_typed_value(val_raw, expected_type)}

    # Special phrasing for rails / segments / entry_mode / event.type / success
    if fact == "event.rail":
        for plain, enum_val in RAIL_PLAIN_TO_ENUM.items():
            if re.search(rf"\b{re.escape(plain)}\b", low):
                return {"fact": "event.rail", "op": "eq", "value": enum_val}
    if fact == "event.entry_mode":
        for plain, enum_val in ENTRY_MODE_PLAIN_TO_ENUM.items():
            if re.search(rf"\b{re.escape(plain)}\b", low):
                return {"fact": "event.entry_mode", "op": "eq", "value": enum_val}
    if fact == "event.customer.segment":
        for plain, enum_val in SEGMENT_PLAIN_TO_ENUM.items():
            if re.search(rf"\b{re.escape(plain)}\b", low):
                return {"fact": "event.customer.segment", "op": "eq", "value": enum_val}
    if fact == "event.customer.age_band":
        for plain, enum_val in AGE_BAND_PLAIN_TO_ENUM.items():
            if plain in low:
                return {"fact": "event.customer.age_band", "op": "eq", "value": enum_val}
    if fact == "event.type":
        for plain, enum_val in PLAIN_TO_EVENT_TYPE.items():
            if re.search(rf"\b{re.escape(plain)}\b", low):
                return {"fact": "event.type", "op": "eq", "value": enum_val}

    return None


def _identify_fact_keyword(low: str) -> str | None:
    """Map an English phrase (lowercased) to a Keyword Table keyword (or unknown.*)."""
    # --- Windowed features first ---
    # f.failed_logins_{20,30,45,60}m & f.failed_25m & f.dev_fail_30m
    if ("failed" in low and ("log in" in low or "login" in low)) or "failed logins" in low:
        m_win = re.search(r"\b(\d+)\s+minutes?\b", low)
        win = int(m_win.group(1)) if m_win else None
        if "same device" in low and win == 30:
            return "f.dev_fail_30m"
        if win == 25:
            return "f.failed_25m"
        if win in FAILED_LOGINS_WINDOWS:
            return f"f.failed_logins_{win}m"
        if win is not None:
            return f"unknown.failed_logins_{win}m"

    # f.mins_since_*
    if "sim" in low and ("swap" in low or "swapped" in low) and ("minute" in low or "ago" in low):
        return "f.mins_since_sim_swap"
    if "device change" in low or ("moved" in low and "device" in low):
        if "minute" in low or "ago" in low or "since" in low:
            return "f.mins_since_device_change"
        return "f.new_device"
    if "password reset" in low or ("reset" in low and "password" in low):
        if "method" in low or "how" in low:
            return "f.last_reset_method"
        if "minute" in low or "ago" in low or "since" in low:
            return "f.mins_since_reset"
    if "minutes" in low and "since" in low:
        if "failed" in low and ("login" in low or "log in" in low):
            return "f.mins_since_fail"
        if "login" in low or "log in" in low:
            return "f.mins_since_login"
        if "outgoing" in low:
            return "f.mins_since_out"
        if "beneficiary" in low:
            return "counterparty.mins_since_beneficiary_add"

    # f.cust_amt_60m
    if ("sum" in low or "total" in low) and "60" in low and ("transfer" in low and "login" in low):
        return "f.cust_amt_60m"

    # f.out_count_{N}m / f.out_cnt_60m / f.out_sum_{N}m / f.out_sum_30m_inc / f.out_new_sum_90m
    if "outgoing payment" in low or ("transfer" in low and "mfs cash-out" in low and "card payment" in low and "bill payment" in low):
        m_win = re.search(r"\b(\d+)\s+minutes?\b", low)
        win = int(m_win.group(1)) if m_win else None
        is_sum = "sum" in low or "total" in low
        includes_curr = "including this" in low or "current event also counts" in low
        if is_sum:
            if win == 30 and includes_curr:
                return "f.out_sum_30m_inc"
            if win in OUT_SUM_WINDOWS:
                return f"f.out_sum_{win}m"
        else:
            if win == 60:
                return "f.out_cnt_60m"
            if win in OUT_COUNT_WINDOWS:
                return f"f.out_count_{win}m"
        if win is not None:
            return f"unknown.out_{'sum' if is_sum else 'count'}_{win}m"

    # Other f.* features
    if "different" in low and "agent" in low and "90" in low:
        return "f.agents_90m"
    if "bill payment" in low and "20" in low:
        return "f.bills_20m"
    if "card payment" in low or "card_txn" in low:
        m_win = re.search(r"\b(\d+)\s+minutes?\b", low)
        win = int(m_win.group(1)) if m_win else None
        if "largest" in low or "max" in low:
            if win == 120:
                return "f.card_max_120m"
            if win == 30:
                return "f.card_max_30m"
        if "at most 100" in low and win == 10:
            return "f.small_card_10m"
        if win == 5:
            return "f.card_cnt_5m"
        if win == 10:
            return "f.card_count_10m"
        if win == 15:
            return "f.card_txn_15m"
        if win == 30:
            return "f.card_30m"
    if "mfs cash-out" in low or "mfs cashout" in low:
        m_win = re.search(r"\b(\d+)\s+minutes?\b", low)
        win = int(m_win.group(1)) if m_win else None
        if ("largest" in low or "max" in low) and win == 45:
            return "f.cash_max_45m"
        if "same customer" in low and win == 60:
            return "f.cash_count_60m"
        if "same account" in low and win == 10:
            return "f.cashouts_10m"
    if "different" in low and ("account" in low or "sender" in low or "payer" in low) and "payee" in low:
        m_win = re.search(r"\b(\d+)\s+minutes?\b", low)
        win = int(m_win.group(1)) if m_win else None
        if win == 30:
            return "f.cp_senders_30m"
        if win == 15:
            return "f.senders_15m"
        if win == 60:
            if "also counts" in low or "including" in low:
                return "f.senders_to_cp_60m"
            return "f.payers_60m"
    if "different" in low and "customer" in low and "device" in low and "60" in low:
        return "f.dev_people_60m"
    if "different" in low and "device" in low and "60" in low:
        return "f.devices_60m"
    if "same device" in low and "10000" in low and "60" in low:
        return "f.dev_big_60m"
    if ("latest" in low or "last" in low) and "memo" in low:
        if "cash-out" in low or "outgoing" in low:
            return "f.last_out_memo"
        return "f.last_memo"
    if "new payee" in low and "90" in low and ("sum" in low or "total" in low):
        return "f.out_new_sum_90m"
    if ("largest" in low or "max" in low) and "transfer" in low and "60" in low:
        return "f.tr_max_60m"

    # --- Built-in facts ---
    if "available balance" in low or "account balance" in low or "could still spend" in low:
        return "account.balance"
    if "hour" in low and ("dhaka" in low or "event happened" in low):
        return "txn.hour"
    if "geo is home" in low or ("whether" in low and "home" in low and ("geo" in low or "city" in low or "district" in low)):
        return "txn.geo_is_home"
    if ("percent" in low or "%" in low or "pct" in low) and "monthly" in low:
        return "txn.amount_pct_of_monthly_avg"
    if "whether the payee is new" in low or "payee is new" in low:
        return "counterparty.is_new"
    if "first paid this payee" in low and "days" in low:
        return "counterparty.first_seen_days"
    if "confirmed" in low and "fraud" in low:
        return "counterparty.confirmed_fraud"
    if "beneficiary" in low and "minute" in low:
        return "counterparty.mins_since_beneficiary_add"

    # --- Event fields (all 36 event.* keywords) ---
    if "memo" in low:
        return "event.memo"
    if "average monthly" in low or "avg_monthly_out" in low:
        return "event.customer.avg_monthly_out"
    if "amount" in low:
        return "event.amount"
    if "rail" in low or any(re.search(rf"\b{r}\b", low) for r in ("npsb", "beftn", "rtgs", "internal")):
        return "event.rail"
    if "merchant" in low:
        if "category" in low:
            return "event.merchant.category"
        if "country" in low:
            return "event.merchant.country"
        return "event.merchant.id"
    if "entry mode" in low or re.search(r"\b(?:online|pos|point of sale)\b", low):
        return "event.entry_mode"
    if "biller" in low and "category" in low:
        return "event.biller_category"
    if "beneficiary" in low:
        if "bank" in low:
            return "event.beneficiary.bank"
        if "name" in low:
            return "event.beneficiary.name"
        return "event.beneficiary.account_id"
    if "payee" in low or "counterparty" in low:
        if "bank" in low:
            return "event.counterparty.bank"
        if "name" in low:
            return "event.counterparty.name"
        if "first_seen" in low or "first paid" in low:
            return "event.counterparty.first_seen"
        return "event.counterparty.account_id"
    if "segment" in low or any(re.search(rf"\b{re.escape(seg)}\b", low) for seg in SEGMENT_PLAIN_TO_ENUM):
        return "event.customer.segment"
    if "age band" in low or "aged " in low or any(ab in low for ab in AGE_BAND_PLAIN_TO_ENUM):
        return "event.customer.age_band"
    if "account_age" in low or "account was opened" in low or "account age" in low:
        return "event.customer.account_age_days"
    if "last active" in low:
        return "event.customer.last_active_days"
    if "home_geo" in low or "usual city" in low or "usual district" in low or "home city" in low or "home district" in low:
        return "event.customer.home_geo"
    if "customer" in low and ("id" in low or "identifier" in low):
        return "event.customer.id"
    if "account" in low and ("id" in low or "own account" in low):
        return "event.account_id"
    if "old device" in low or "device before" in low:
        return "event.old_device_id"
    if "new device" in low or "device after" in low:
        return "event.new_device_id"
    if "device" in low:
        return "event.device_id"
    if "agent" in low:
        return "event.agent_id"
    if "card" in low:
        return "event.card_id"
    if "reset method" in low or "password was reset" in low or "method" in low:
        return "event.method"
    if "source country" in low or "from abroad" in low:
        return "event.source_country"
    if "paid the salary" in low or "salary source" in low or ("source" in low and "salary" in low):
        return "event.source"
    if "login worked" in low or "login succeeded" in low or "success" in low:
        return "event.success"
    if "event type" in low or "type of event" in low:
        return "event.type"
    if "geo" in low or "location" in low or "place" in low:
        return "event.geo"
    if "ref_seq" in low or "earlier event" in low:
        return "event.ref_seq"
    if "verdict" in low:
        return "event.verdict"

    # Unknown fact fallback (Rule Language §1.5: anything else counts as missing)
    if re.search(r"\b(?:risk\s+score|credit\s+score|fraud\s+score|trust\s+score|score|unknown)\b", low):
        return "unknown.external_fact"
    return None


def _parse_condition_expr(text: str) -> dict[str, Any] | None:
    """Recursively parse an English condition expression into an AST."""
    s = _strip_leading_prefixes(text)
    if not s:
        return None

    low = s.lower()

    # Empty all
    if "empty list of conditions" in low:
        return {"all": []}

    # Leading "it is not the case that ..."
    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, flags=re.I)
    if m_not:
        inner = _parse_condition_expr(m_not.group(1))
        if inner is None:
            return None
        return {"not": inner}

    # Explicit group header: "three things come together: ..." / "all of these: ..."
    m_all_hdr = re.match(
        r"^(?:all\s+of\s+these|(?:two|three|four|five|six)\s+things(?:\s+come\s+together)?)\s*:\s*(.+)$",
        s,
        flags=re.I,
    )
    if m_all_hdr:
        items = _split_spoken_list(m_all_hdr.group(1), "and")
        children = [_parse_condition_expr(it) for it in items]
        if any(c is None for c in children):
            return None
        return {"all": [c for c in children if c is not None]}

    m_any_hdr = re.match(r"^(?:any\s+(?:one\s+)?of\s+these)\s*:\s*(.+)$", s, flags=re.I)
    if m_any_hdr:
        items = _split_spoken_list(m_any_hdr.group(1), "or")
        children = [_parse_condition_expr(it) for it in items]
        if any(c is None for c in children):
            return None
        return {"any": [c for c in children if c is not None]}

    # Top-level "either ... or ..." (Rule Language §1.7)
    m_either = re.match(r"^either\s+(?!of\b)(.+)$", s, flags=re.I)
    if m_either:
        or_parts = _split_top_level(m_either.group(1).strip(), "or")
        if len(or_parts) > 1:
            children = [_parse_condition_expr(p) for p in or_parts]
            if any(c is None for c in children):
                return None
            return {"any": [c for c in children if c is not None]}

    # Split by top-level "and"
    and_parts = _split_top_level(s, "and")
    if len(and_parts) > 1:
        children = [_parse_condition_expr(p) for p in and_parts]
        if any(c is None for c in children):
            return None
        return {"all": [c for c in children if c is not None]}

    # Split by top-level "or"
    or_parts = _split_top_level(s, "or")
    if len(or_parts) > 1:
        children = [_parse_condition_expr(p) for p in or_parts]
        if any(c is None for c in children):
            return None
        return {"any": [c for c in children if c is not None]}

    # Strip "both ..."
    m_both = re.match(r"^both\s+(?!of\b)(.+)$", s, flags=re.I)
    if m_both:
        return _parse_condition_expr(m_both.group(1))

    # Leaf
    return _resolve_fact_and_leaf(s)


def parse_rule_deterministic(text: str) -> tuple[dict[str, Any], CompiledOutcome, bool]:
    """Deterministically compile a single English rule text."""
    outcome, stop, cond_str = _parse_outcome_and_stop(text)
    when = _parse_condition_expr(cond_str)
    if when is None:
        raise CompilationError(f"Deterministic parser could not parse condition: {cond_str!r}")
    validate_condition_ast(when)
    return when, outcome, stop


# ---------------------------------------------------------------------------
# LLM Fallback
# ---------------------------------------------------------------------------

_LLM_SYSTEM_PROMPT = """You are a strict compiler for the Night Watch Fraud Rule Language.
Convert the given English rule into ONE JSON object with keys: "when", "then", "stop".

AST Schema:
- "when":
  {"fact": "<keyword>", "op": "<op>", "value": <val>}
  | {"all": [ <condition>, ... ]}
  | {"any": [ <condition>, ... ]}
  | {"not": <condition>}
- Valid ops:
  - eq, neq (value must match fact JSON type; bool != int)
  - gt, gte, lt, lte (integer numeric comparison)
  - in, not_in (array of values)
  - contains_any (array of strings, case-insensitive substring)
  - is_missing (value: null)
- "then":
  {"decision": "APPROVE"|"HOLD"|"DECLINE",
   "reason": "ACCOUNT_TAKEOVER"|"MULE_ACTIVITY"|"SOCIAL_ENGINEERING_SCAM"|"CARD_TESTING"|"DORMANT_REACTIVATION"|"NONE",
   "freeze": true|false}  (freeze only true on DECLINE when "freeze the account" is stated)
- "stop": true ("don't check any further rules") | false ("keep checking the rest")

Exact Keyword Table (use ONLY these keywords for defined concepts; use "unknown.<slug>" for any undefined concept like risk score):
- Event types (for event.type): LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT
- Event fields: event.type, event.amount, event.account_id, event.customer.id, event.customer.segment (STUDENT|SALARIED|BUSINESS|ELDERLY|EXPAT_FAMILY|GENERAL), event.customer.age_band (18-25|26-35|36-45|46-59|60+), event.customer.account_age_days, event.customer.last_active_days, event.customer.avg_monthly_out, event.customer.home_geo, event.geo, event.device_id, event.rail (NPSB|BEFTN|RTGS|INTERNAL), event.memo, event.counterparty.account_id, event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen, event.agent_id, event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode (ONLINE|POS), event.biller_category, event.source, event.source_country, event.success, event.old_device_id, event.new_device_id, event.method, event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict (FRAUD|LEGIT)
- Built-in facts: account.balance, txn.hour, txn.geo_is_home, txn.amount_pct_of_monthly_avg, counterparty.is_new, counterparty.first_seen_days, counterparty.confirmed_fraud, counterparty.mins_since_beneficiary_add
- Features: f.agents_90m, f.bills_20m, f.card_30m, f.card_cnt_5m, f.card_count_10m, f.card_max_120m, f.card_max_30m, f.card_txn_15m, f.cash_count_60m, f.cash_max_45m, f.cashouts_10m, f.cp_senders_30m, f.cust_amt_60m, f.dev_big_60m, f.dev_fail_30m, f.dev_people_60m, f.devices_60m, f.failed_25m, f.failed_logins_{20|30|45|60}m, f.last_memo, f.last_out_memo, f.last_reset_method, f.mins_since_device_change, f.mins_since_fail, f.mins_since_login, f.mins_since_out, f.mins_since_reset, f.mins_since_sim_swap, f.new_device, f.out_cnt_60m, f.out_count_{10|15|20|25|30}m, f.out_new_sum_90m, f.out_sum_30m_inc, f.out_sum_{15|30|60|90}m, f.payers_60m, f.senders_15m, f.senders_to_cp_60m, f.small_card_10m, f.tr_max_60m

Return ONLY valid JSON, no markdown."""


def _strip_json_fences(content: str) -> str:
    s = content.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
        s = re.sub(r"\s*```$", "", s)
    return s.strip()


class RuleCompiler(RuleCompilerProtocol):
    """Hybrid deterministic + cached + optional LLM-fallback rule compiler."""

    def __init__(
        self,
        llm_base_url: str | None = None,
        llm_api_key: str | None = None,
        llm_model: str | None = None,
        llm_timeout_s: float = 4.0,
    ) -> None:
        self._cache: dict[str, tuple[dict[str, Any], CompiledOutcome, bool]] = {}
        self.llm_base_url = (
            llm_base_url
            if llm_base_url is not None
            else (
                os.getenv("LLM_BASE_URL")
                or os.getenv("OMNIROUTE_BASE_URL")
                or os.getenv("OPENAI_BASE_URL")
                or ""
            )
        )
        self.llm_api_key = (
            llm_api_key
            if llm_api_key is not None
            else (os.getenv("LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or "")
        )
        self.llm_model = (
            llm_model
            if llm_model is not None
            else os.getenv("LLM_MODEL", "hackathon-architect")
        )
        self.llm_timeout_s = min(llm_timeout_s, 4.5)

    @staticmethod
    def _normalize_key(text: str) -> str:
        return " ".join(text.split())

    async def _compile_with_llm(self, text: str) -> tuple[dict[str, Any], CompiledOutcome, bool]:
        if not (self.llm_base_url and self.llm_api_key):
            raise CompilationError("LLM fallback not configured")

        url = self.llm_base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.llm_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.llm_model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": _LLM_SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=self.llm_timeout_s) as client:
                resp = await client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
            content = _strip_json_fences(data["choices"][0]["message"]["content"])
            parsed = json.loads(content)
        except Exception as exc:
            raise CompilationError(f"LLM fallback failed: {exc}") from exc

        if not isinstance(parsed, dict):
            raise CompilationError("LLM response is not a JSON object")

        when = parsed.get("when")
        then_raw = parsed.get("then")
        stop = parsed.get("stop")
        validate_condition_ast(when)
        if not isinstance(then_raw, dict) or not isinstance(stop, bool):
            raise CompilationError("Invalid 'then' or 'stop' in LLM output")

        decision = then_raw.get("decision")
        reason = then_raw.get("reason")
        freeze = then_raw.get("freeze", False)
        if decision not in DECISIONS or reason not in ALL_RULE_REASONS or not isinstance(freeze, bool):
            raise CompilationError("Invalid outcome enum in LLM output")
        if decision != "DECLINE":
            freeze = False

        return when, CompiledOutcome(decision=decision, reason=reason, freeze=freeze), stop

    async def compile_rule_text(self, text: str) -> tuple[dict[str, Any], CompiledOutcome, bool]:
        key = self._normalize_key(text)
        if key in self._cache:
            return self._cache[key]

        try:
            compiled = parse_rule_deterministic(text)
        except CompilationError:
            compiled = await self._compile_with_llm(text)

        self._cache[key] = compiled
        return compiled

    async def compile_ruleset(self, ruleset_raw: dict[str, Any]) -> CompiledRuleset:
        if not isinstance(ruleset_raw, dict):
            raise CompilationError("Ruleset must be an object")

        version = str(ruleset_raw.get("version", ""))
        default_raw = ruleset_raw.get("default") or {}
        default_decision = default_raw.get("decision", "APPROVE")
        default_reason = default_raw.get("reason", "NONE")
        if default_decision not in DECISIONS or default_reason not in ALL_RULE_REASONS:
            raise CompilationError("Invalid ruleset default")

        raw_rules = ruleset_raw.get("rules", [])
        if not isinstance(raw_rules, list):
            raise CompilationError("ruleset.rules must be a list")

        enabled_specs: list[tuple[str, int, str]] = []
        for r in raw_rules:
            if not isinstance(r, dict):
                raise CompilationError("Rule entry must be an object")
            enabled = bool(r.get("enabled", True))
            if not enabled:
                continue

            rule_id = str(r["id"])
            priority = r["priority"]
            if not isinstance(priority, int) or isinstance(priority, bool):
                raise CompilationError(f"Invalid priority on rule {rule_id}")
            text = r.get("text")
            if not isinstance(text, str) or not text.strip():
                raise CompilationError(f"Empty text on rule {rule_id}")
            enabled_specs.append((rule_id, priority, text))

        compiled_tuples = await asyncio.gather(
            *(self.compile_rule_text(text) for _, _, text in enabled_specs)
        )

        compiled_enabled: list[CompiledRule] = []
        referenced_facts: set[str] = set()
        for (rule_id, priority, _), (when, then_outcome, stop) in zip(
            enabled_specs, compiled_tuples
        ):
            extract_referenced_facts(when, referenced_facts)
            compiled_enabled.append(
                CompiledRule(
                    id=rule_id,
                    priority=priority,
                    enabled=True,
                    when=when,
                    then=then_outcome,
                    stop=stop,
                )
            )

        compiled_enabled.sort(key=lambda rule: (rule.priority, rule.id))
        return CompiledRuleset(
            version=version,
            default_decision=default_decision,
            default_reason=default_reason,
            rules=compiled_enabled,
            referenced_facts=referenced_facts,
        )
