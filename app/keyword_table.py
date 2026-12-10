"""Exact Keyword Table and enum mappings from Night Watch Rule Language §1.3–§2."""

from __future__ import annotations

from app.contracts import (
    AGE_BANDS,
    ALL_RULE_REASONS,
    BUILTIN_FACTS,
    CUSTOMER_SEGMENTS,
    DECISIONS,
    ENTRY_MODES,
    EVENT_TYPES,
    RAILS,
    VERDICTS,
)

# ---------------------------------------------------------------------------
# Operators (Rule Language §1.4)
# ---------------------------------------------------------------------------

VALID_OPERATORS = frozenset({
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "in",
    "not_in",
    "contains_any",
    "is_missing",
})

# ---------------------------------------------------------------------------
# Event Types: plain-English <-> keyword
# ---------------------------------------------------------------------------

EVENT_TYPE_PLAIN_NAMES: dict[str, str] = {
    "LOGIN": "login",
    "DEVICE_CHANGE": "device change",
    "SIM_SWAP": "SIM swap",
    "PASSWORD_RESET": "password reset",
    "BENEFICIARY_ADD": "beneficiary add",
    "TRANSFER": "transfer",
    "MFS_CASHOUT": "MFS cash-out",
    "CARD_TXN": "card payment",
    "BILL_PAY": "bill payment",
    "SALARY_CREDIT": "salary credit",
    "REMITTANCE_IN": "incoming remittance",
    "ANALYST_VERDICT": "analyst verdict",
}

PLAIN_TO_EVENT_TYPE: dict[str, str] = {
    "login": "LOGIN",
    "log in": "LOGIN",
    "device change": "DEVICE_CHANGE",
    "sim swap": "SIM_SWAP",
    "password reset": "PASSWORD_RESET",
    "beneficiary add": "BENEFICIARY_ADD",
    "transfer": "TRANSFER",
    "mfs cash-out": "MFS_CASHOUT",
    "mfs cashout": "MFS_CASHOUT",
    "mfs cash out": "MFS_CASHOUT",
    "card payment": "CARD_TXN",
    "bill payment": "BILL_PAY",
    "salary credit": "SALARY_CREDIT",
    "incoming remittance": "REMITTANCE_IN",
    "analyst verdict": "ANALYST_VERDICT",
}

# ---------------------------------------------------------------------------
# Event Fields: all 36 event.* keywords and their JSON value types
# ---------------------------------------------------------------------------

EVENT_FIELD_TYPES: dict[str, str] = {
    "event.type": "str",
    "event.amount": "int",
    "event.account_id": "str",
    "event.customer.id": "str",
    "event.customer.segment": "str",
    "event.customer.age_band": "str",
    "event.customer.account_age_days": "int",
    "event.customer.last_active_days": "int",
    "event.customer.avg_monthly_out": "int",
    "event.customer.home_geo": "str",
    "event.geo": "str",
    "event.device_id": "str",
    "event.rail": "str",
    "event.memo": "str",
    "event.counterparty.account_id": "str",
    "event.counterparty.bank": "str",
    "event.counterparty.name": "str",
    "event.counterparty.first_seen": "str",
    "event.agent_id": "str",
    "event.card_id": "str",
    "event.merchant.id": "str",
    "event.merchant.category": "str",
    "event.merchant.country": "str",
    "event.entry_mode": "str",
    "event.biller_category": "str",
    "event.source": "str",
    "event.source_country": "str",
    "event.success": "bool",
    "event.old_device_id": "str",
    "event.new_device_id": "str",
    "event.method": "str",
    "event.beneficiary.account_id": "str",
    "event.beneficiary.bank": "str",
    "event.beneficiary.name": "str",
    "event.ref_seq": "int",
    "event.verdict": "str",
}

# ---------------------------------------------------------------------------
# Built-in Facts: all 8 keywords and their JSON value types
# ---------------------------------------------------------------------------

BUILTIN_FACT_TYPES: dict[str, str] = {
    "account.balance": "int",
    "txn.hour": "int",
    "txn.geo_is_home": "bool",
    "txn.amount_pct_of_monthly_avg": "int",
    "counterparty.is_new": "bool",
    "counterparty.first_seen_days": "int",
    "counterparty.confirmed_fraud": "bool",
    "counterparty.mins_since_beneficiary_add": "int",
}

# ---------------------------------------------------------------------------
# Features: all 49 f.* keywords (including expanded {N} windows) and types
# ---------------------------------------------------------------------------

FAILED_LOGINS_WINDOWS = (20, 30, 45, 60)
OUT_COUNT_WINDOWS = (10, 15, 20, 25, 30)
OUT_SUM_WINDOWS = (15, 30, 60, 90)

FEATURE_TYPES: dict[str, str] = {
    "f.agents_90m": "int",
    "f.bills_20m": "int",
    "f.card_30m": "int",
    "f.card_cnt_5m": "int",
    "f.card_count_10m": "int",
    "f.card_max_120m": "int",
    "f.card_max_30m": "int",
    "f.card_txn_15m": "int",
    "f.cash_count_60m": "int",
    "f.cash_max_45m": "int",
    "f.cashouts_10m": "int",
    "f.cp_senders_30m": "int",
    "f.cust_amt_60m": "int",
    "f.dev_big_60m": "int",
    "f.dev_fail_30m": "int",
    "f.dev_people_60m": "int",
    "f.devices_60m": "int",
    "f.failed_25m": "int",
    **{f"f.failed_logins_{n}m": "int" for n in FAILED_LOGINS_WINDOWS},
    "f.last_memo": "str",
    "f.last_out_memo": "str",
    "f.last_reset_method": "str",
    "f.mins_since_device_change": "int",
    "f.mins_since_fail": "int",
    "f.mins_since_login": "int",
    "f.mins_since_out": "int",
    "f.mins_since_reset": "int",
    "f.mins_since_sim_swap": "int",
    "f.new_device": "str",
    "f.out_cnt_60m": "int",
    **{f"f.out_count_{n}m": "int" for n in OUT_COUNT_WINDOWS},
    "f.out_new_sum_90m": "int",
    "f.out_sum_30m_inc": "int",
    **{f"f.out_sum_{n}m": "int" for n in OUT_SUM_WINDOWS},
    "f.payers_60m": "int",
    "f.senders_15m": "int",
    "f.senders_to_cp_60m": "int",
    "f.small_card_10m": "int",
    "f.tr_max_60m": "int",
}

# The 6 features that INCLUDE the current event when it qualifies
INCLUSIVE_FEATURES = frozenset({
    "f.agents_90m",
    "f.card_max_120m",
    "f.cp_senders_30m",
    "f.out_sum_30m_inc",
    "f.senders_15m",
    "f.senders_to_cp_60m",
})

ALL_KEYWORD_TYPES: dict[str, str] = {
    **EVENT_FIELD_TYPES,
    **BUILTIN_FACT_TYPES,
    **FEATURE_TYPES,
}

# ---------------------------------------------------------------------------
# Published Enum Plain-English Mappings (Rule Language §1.7 & §2)
# ---------------------------------------------------------------------------

SEGMENT_PLAIN_TO_ENUM: dict[str, str] = {
    "student": "STUDENT",
    "students": "STUDENT",
    "salaried": "SALARIED",
    "business": "BUSINESS",
    "businesses": "BUSINESS",
    "elderly": "ELDERLY",
    "expat family": "EXPAT_FAMILY",
    "expat_family": "EXPAT_FAMILY",
    "expat families": "EXPAT_FAMILY",
    "general": "GENERAL",
}

AGE_BAND_PLAIN_TO_ENUM: dict[str, str] = {
    "18-25": "18-25",
    "18 to 25": "18-25",
    "26-35": "26-35",
    "26 to 35": "26-35",
    "36-45": "36-45",
    "36 to 45": "36-45",
    "46-59": "46-59",
    "46 to 59": "46-59",
    "60+": "60+",
    "60 or more": "60+",
    "60 or older": "60+",
    "60 and above": "60+",
}

ENTRY_MODE_PLAIN_TO_ENUM: dict[str, str] = {
    "online": "ONLINE",
    "pos": "POS",
    "point of sale": "POS",
    "point-of-sale": "POS",
}

RAIL_PLAIN_TO_ENUM: dict[str, str] = {
    "npsb": "NPSB",
    "beftn": "BEFTN",
    "rtgs": "RTGS",
    "internal": "INTERNAL",
}

VERDICT_PLAIN_TO_ENUM: dict[str, str] = {
    "fraud": "FRAUD",
    "legit": "LEGIT",
    "legitimate": "LEGIT",
}

# Outcome words (§2)
REASON_PLAIN_TO_ENUM: dict[str, str] = {
    "account takeover": "ACCOUNT_TAKEOVER",
    "an account takeover": "ACCOUNT_TAKEOVER",
    "mule activity": "MULE_ACTIVITY",
    "social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "a social engineering scam": "SOCIAL_ENGINEERING_SCAM",
    "card testing": "CARD_TESTING",
    "dormant reactivation": "DORMANT_REACTIVATION",
    "a dormant reactivation": "DORMANT_REACTIVATION",
    "no fraud reason": "NONE",
    "none": "NONE",
}

DECISION_PLAIN_TO_ENUM: dict[str, str] = {
    "approve": "APPROVE",
    "hold": "HOLD",
    "decline": "DECLINE",
}


def is_known_keyword(fact: str) -> bool:
    """Return True if fact is a defined event.*, built-in fact, or f.* feature."""
    return fact in ALL_KEYWORD_TYPES


def is_referenced_fact(fact: str) -> bool:
    """Return True if fact belongs in CompiledRuleset.referenced_facts (built-in or f.* only)."""
    return fact in BUILTIN_FACTS or fact in FEATURE_TYPES


__all__ = [
    "AGE_BANDS",
    "AGE_BAND_PLAIN_TO_ENUM",
    "ALL_KEYWORD_TYPES",
    "ALL_RULE_REASONS",
    "BUILTIN_FACTS",
    "BUILTIN_FACT_TYPES",
    "CUSTOMER_SEGMENTS",
    "DECISIONS",
    "DECISION_PLAIN_TO_ENUM",
    "ENTRY_MODES",
    "ENTRY_MODE_PLAIN_TO_ENUM",
    "EVENT_FIELD_TYPES",
    "EVENT_TYPES",
    "EVENT_TYPE_PLAIN_NAMES",
    "FAILED_LOGINS_WINDOWS",
    "FEATURE_TYPES",
    "INCLUSIVE_FEATURES",
    "OUT_COUNT_WINDOWS",
    "OUT_SUM_WINDOWS",
    "PLAIN_TO_EVENT_TYPE",
    "RAILS",
    "RAIL_PLAIN_TO_ENUM",
    "REASON_PLAIN_TO_ENUM",
    "SEGMENT_PLAIN_TO_ENUM",
    "VALID_OPERATORS",
    "VERDICTS",
    "VERDICT_PLAIN_TO_ENUM",
    "is_known_keyword",
    "is_referenced_fact",
]
