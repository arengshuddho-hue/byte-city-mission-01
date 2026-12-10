"""Strict HTTP request JSON parsing and schema validation for Night Watch.

Maps every malformed or schema-invalid payload to exact HTTP 400 error codes
defined in Problem Statement §8.4 without consuming a seq turn.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any

from app.contracts import (
    AGE_BANDS,
    ALL_RULE_REASONS,
    CUSTOMER_SEGMENTS,
    DECISIONS,
    ENTRY_MODES,
    EVENT_TYPES,
    MONEY_TYPES,
    RAILS,
    VERDICTS,
    ApiError,
)

# Whole-second timestamp with Bangladesh +06:00 offset (Problem Statement §7.2)
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _reject_json_constant(val: str) -> Any:
    raise ValueError(f"Invalid JSON constant: {val}")


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_valid_ts(val: Any) -> bool:
    if not isinstance(val, str) or not _TS_RE.match(val):
        return False
    try:
        datetime.fromisoformat(val)
        return True
    except ValueError:
        return False


def _is_valid_date(val: Any) -> bool:
    if not isinstance(val, str) or not _DATE_RE.match(val):
        return False
    try:
        date.fromisoformat(val)
        return True
    except ValueError:
        return False


def _require_present(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise ApiError(400, "MISSING_FIELD")
    return obj[key]


def _require_str(obj: dict[str, Any], key: str, *, non_empty: bool = False) -> str:
    val = _require_present(obj, key)
    if not isinstance(val, str):
        raise ApiError(400, "INVALID_FIELD")
    if non_empty and len(val) == 0:
        raise ApiError(400, "INVALID_FIELD")
    return val


def _require_int(obj: dict[str, Any], key: str, *, min_value: int = 0) -> int:
    val = _require_present(obj, key)
    if not _is_strict_int(val) or val < min_value:
        raise ApiError(400, "INVALID_FIELD")
    return val


def _require_bool(obj: dict[str, Any], key: str) -> bool:
    val = _require_present(obj, key)
    if not isinstance(val, bool):
        raise ApiError(400, "INVALID_FIELD")
    return val


def _require_enum(obj: dict[str, Any], key: str, allowed: frozenset[str]) -> str:
    val = _require_str(obj, key)
    if val not in allowed:
        raise ApiError(400, "INVALID_FIELD")
    return val


def _require_ts(obj: dict[str, Any], key: str) -> str:
    val = _require_present(obj, key)
    if not _is_valid_ts(val):
        raise ApiError(400, "INVALID_FIELD")
    return val


def _require_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    val = _require_present(obj, key)
    if not isinstance(val, dict):
        raise ApiError(400, "INVALID_FIELD")
    return val


def _validate_optional_memo(obj: dict[str, Any]) -> None:
    if "memo" in obj and obj["memo"] is not None and not isinstance(obj["memo"], str):
        raise ApiError(400, "INVALID_FIELD")


def _validate_customer(event: dict[str, Any]) -> None:
    cust = _require_dict(event, "customer")
    _require_str(cust, "id", non_empty=True)
    _require_enum(cust, "segment", CUSTOMER_SEGMENTS)
    _require_enum(cust, "age_band", AGE_BANDS)
    _require_int(cust, "account_age_days", min_value=0)
    _require_int(cust, "last_active_days", min_value=0)
    _require_int(cust, "avg_monthly_out", min_value=0)
    _require_str(cust, "home_geo")


def _validate_counterparty(event: dict[str, Any]) -> None:
    cp = _require_dict(event, "counterparty")
    _require_str(cp, "account_id", non_empty=True)
    _require_str(cp, "bank")
    _require_str(cp, "name")
    # Problem Statement §7.6: key "first_seen" is required, value may be date or null.
    if "first_seen" not in cp:
        raise ApiError(400, "MISSING_FIELD")
    first_seen = cp["first_seen"]
    if first_seen is not None and not _is_valid_date(first_seen):
        raise ApiError(400, "INVALID_FIELD")


def _validate_beneficiary(event: dict[str, Any]) -> None:
    ben = _require_dict(event, "beneficiary")
    _require_str(ben, "account_id", non_empty=True)
    _require_str(ben, "bank")
    _require_str(ben, "name")


def _validate_merchant(event: dict[str, Any]) -> None:
    merchant = _require_dict(event, "merchant")
    _require_str(merchant, "id", non_empty=True)
    _require_str(merchant, "category")
    _require_str(merchant, "country")


def _validate_rules_container(rules: dict[str, Any]) -> None:
    _require_str(rules, "version")
    default = _require_dict(rules, "default")
    _require_enum(default, "decision", DECISIONS)
    _require_enum(default, "reason", ALL_RULE_REASONS)
    rules_list = _require_present(rules, "rules")
    if not isinstance(rules_list, list):
        raise ApiError(400, "INVALID_FIELD")
    for item in rules_list:
        if not isinstance(item, dict):
            raise ApiError(400, "INVALID_FIELD")
        _require_str(item, "id", non_empty=True)
        _require_int(item, "priority", min_value=-10**18)
        _require_bool(item, "enabled")
        _require_str(item, "text")


def _validate_session_start(event: dict[str, Any]) -> None:
    if event["seq"] != 1:
        raise ApiError(400, "INVALID_FIELD")
    cfg = _require_dict(event, "config")
    _require_ts(cfg, "night_start")
    _require_ts(cfg, "night_end")
    _require_int(cfg, "hold_capacity_per_hour", min_value=0)
    _require_int(cfg, "gap_timeout_ms", min_value=0)
    accounts = _require_present(cfg, "accounts")
    if not isinstance(accounts, list):
        raise ApiError(400, "INVALID_FIELD")
    for acc in accounts:
        if not isinstance(acc, dict):
            raise ApiError(400, "INVALID_FIELD")
        _require_str(acc, "account_id", non_empty=True)
        _require_str(acc, "customer_id", non_empty=True)
        _require_int(acc, "balance", min_value=0)
    rules = _require_dict(cfg, "rules")
    _validate_rules_container(rules)


def parse_and_validate_event(raw_body: bytes) -> dict[str, Any]:
    """Parse raw HTTP request body and validate event schema strictly."""
    try:
        text = raw_body.decode("utf-8")
        data = json.loads(text, parse_constant=_reject_json_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ApiError(400, "MALFORMED_JSON") from exc

    if not isinstance(data, dict):
        raise ApiError(400, "MALFORMED_JSON")

    # Envelope validation (Problem Statement §7.2)
    _require_str(data, "session_id", non_empty=True)
    _require_int(data, "seq", min_value=1)
    event_type = _require_str(data, "type")
    if event_type not in EVENT_TYPES:
        raise ApiError(400, "UNKNOWN_TYPE")
    _require_ts(data, "ts")
    _require_ts(data, "received_at")

    # Event-type-specific validation (Problem Statement §7.3–§7.7)
    if event_type == "SESSION_START":
        _validate_session_start(data)
    elif event_type == "SESSION_END":
        pass
    elif event_type == "RULES_UPDATE":
        rules = _require_dict(data, "rules")
        _validate_rules_container(rules)
    elif event_type == "ANALYST_VERDICT":
        _require_int(data, "ref_seq", min_value=1)
        _require_enum(data, "verdict", VERDICTS)
    elif event_type == "BENEFICIARY_ADD":
        _validate_customer(data)
        _validate_beneficiary(data)
    elif event_type == "BILL_PAY":
        _validate_customer(data)
        _require_str(data, "account_id", non_empty=True)
        _require_int(data, "amount", min_value=1)
        _require_str(data, "biller_category")
    elif event_type == "CARD_TXN":
        _validate_customer(data)
        _require_str(data, "account_id", non_empty=True)
        _require_int(data, "amount", min_value=1)
        _require_str(data, "card_id", non_empty=True)
        _validate_merchant(data)
        _require_enum(data, "entry_mode", ENTRY_MODES)
    elif event_type == "DEVICE_CHANGE":
        _validate_customer(data)
        _require_str(data, "old_device_id", non_empty=True)
        _require_str(data, "new_device_id", non_empty=True)
    elif event_type == "LOGIN":
        _validate_customer(data)
        _require_str(data, "device_id", non_empty=True)
        _require_str(data, "geo")
        _require_bool(data, "success")
    elif event_type == "MFS_CASHOUT":
        _validate_customer(data)
        _require_str(data, "account_id", non_empty=True)
        _require_int(data, "amount", min_value=1)
        _require_str(data, "agent_id", non_empty=True)
        _require_str(data, "geo")
        _validate_optional_memo(data)
    elif event_type == "PASSWORD_RESET":
        _validate_customer(data)
        _require_str(data, "device_id", non_empty=True)
        _require_str(data, "method")
    elif event_type == "REMITTANCE_IN":
        _validate_customer(data)
        _require_str(data, "account_id", non_empty=True)
        _require_int(data, "amount", min_value=1)
        _require_str(data, "source_country")
    elif event_type == "SALARY_CREDIT":
        _validate_customer(data)
        _require_str(data, "account_id", non_empty=True)
        _require_int(data, "amount", min_value=1)
        _require_str(data, "source")
    elif event_type == "SIM_SWAP":
        _validate_customer(data)
    elif event_type == "TRANSFER":
        _validate_customer(data)
        _require_str(data, "account_id", non_empty=True)
        _require_int(data, "amount", min_value=1)
        _require_enum(data, "rail", RAILS)
        _require_str(data, "device_id", non_empty=True)
        _require_str(data, "geo")
        _validate_counterparty(data)
        _validate_optional_memo(data)

    return data


def validate_session_accounts(
    event: dict[str, Any],
    known_accounts: frozenset[str],
) -> None:
    """Validate account_id (and INTERNAL transfer counterparty) against config.accounts."""
    event_type = event["type"]
    if event_type not in MONEY_TYPES:
        return
    if event["account_id"] not in known_accounts:
        raise ApiError(400, "UNKNOWN_ACCOUNT")
    if event_type == "TRANSFER" and event["rail"] == "INTERNAL":
        if event["counterparty"]["account_id"] not in known_accounts:
            raise ApiError(400, "UNKNOWN_ACCOUNT")
