"""Built-in facts (8) and historical features (49) computer (Rule Language §1.5–§2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from app.contracts import MONEY_OUT_TYPES

DHAKA_TZ = timezone(timedelta(hours=6))


def parse_ts(ts_str: str) -> datetime:
    """Parse an ISO-8601 timestamp and normalize to Dhaka timezone."""
    return datetime.fromisoformat(ts_str).astimezone(DHAKA_TZ)


def get_event_path(event: dict[str, Any], path: str) -> Any:
    """Resolve event.<dotted.path> from an event dict; return None if absent/null."""
    curr: Any = event
    for part in path.split("."):
        if not isinstance(curr, dict) or part not in curr:
            return None
        curr = curr[part]
        if curr is None:
            return None
    return curr


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _in_window(curr_ts: datetime, past_ts: datetime, window_minutes: int) -> bool:
    delta_s = (curr_ts - past_ts).total_seconds()
    return 0.0 <= delta_s <= window_minutes * 60.0


def _mins_since(curr_ts: datetime, past_ts: datetime) -> int:
    return int((curr_ts - past_ts).total_seconds() // 60)


@dataclass(frozen=True)
class HistoryEntry:
    """Normalized record of a previously processed valid event."""

    seq: int
    event_type: str
    ts: datetime
    event: dict[str, Any]


@dataclass(frozen=True)
class _FeatureSpec:
    kind: str  # "count", "sum", "max", "distinct", "last", "mins_since"
    key_path: str
    event_types: frozenset[str]
    window_m: int | None = None
    include_current: bool = False
    value_path: str | None = None
    predicate: Callable[[dict[str, Any]], bool] | None = None


def _is_failed_login(e: dict[str, Any]) -> bool:
    return e.get("success") is False


def _is_ok_login(e: dict[str, Any]) -> bool:
    return e.get("success") is True


def _is_big_amount(e: dict[str, Any]) -> bool:
    amt = e.get("amount")
    return _is_strict_int(amt) and amt >= 10000


def _is_small_amount(e: dict[str, Any]) -> bool:
    amt = e.get("amount")
    return _is_strict_int(amt) and amt <= 100


def _is_new_cp_transfer(e: dict[str, Any]) -> bool:
    cp = e.get("counterparty")
    return isinstance(cp, dict) and cp.get("first_seen") is None


_FEATURE_SPECS: dict[str, _FeatureSpec] = {
    "f.agents_90m": _FeatureSpec(
        kind="distinct",
        key_path="account_id",
        event_types=frozenset({"MFS_CASHOUT"}),
        window_m=90,
        include_current=True,
        value_path="agent_id",
    ),
    "f.bills_20m": _FeatureSpec(
        kind="count",
        key_path="account_id",
        event_types=frozenset({"BILL_PAY"}),
        window_m=20,
    ),
    "f.card_30m": _FeatureSpec(
        kind="count",
        key_path="card_id",
        event_types=frozenset({"CARD_TXN"}),
        window_m=30,
    ),
    "f.card_cnt_5m": _FeatureSpec(
        kind="count",
        key_path="card_id",
        event_types=frozenset({"CARD_TXN"}),
        window_m=5,
    ),
    "f.card_count_10m": _FeatureSpec(
        kind="count",
        key_path="card_id",
        event_types=frozenset({"CARD_TXN"}),
        window_m=10,
    ),
    "f.card_max_120m": _FeatureSpec(
        kind="max",
        key_path="card_id",
        event_types=frozenset({"CARD_TXN"}),
        window_m=120,
        include_current=True,
        value_path="amount",
    ),
    "f.card_max_30m": _FeatureSpec(
        kind="max",
        key_path="card_id",
        event_types=frozenset({"CARD_TXN"}),
        window_m=30,
        value_path="amount",
    ),
    "f.card_txn_15m": _FeatureSpec(
        kind="count",
        key_path="card_id",
        event_types=frozenset({"CARD_TXN"}),
        window_m=15,
    ),
    "f.cash_count_60m": _FeatureSpec(
        kind="count",
        key_path="customer.id",
        event_types=frozenset({"MFS_CASHOUT"}),
        window_m=60,
    ),
    "f.cash_max_45m": _FeatureSpec(
        kind="max",
        key_path="account_id",
        event_types=frozenset({"MFS_CASHOUT"}),
        window_m=45,
        value_path="amount",
    ),
    "f.cashouts_10m": _FeatureSpec(
        kind="count",
        key_path="account_id",
        event_types=frozenset({"MFS_CASHOUT"}),
        window_m=10,
    ),
    "f.cp_senders_30m": _FeatureSpec(
        kind="distinct",
        key_path="counterparty.account_id",
        event_types=frozenset({"TRANSFER"}),
        window_m=30,
        include_current=True,
        value_path="account_id",
    ),
    "f.cust_amt_60m": _FeatureSpec(
        kind="sum",
        key_path="customer.id",
        event_types=frozenset({"TRANSFER", "LOGIN"}),
        window_m=60,
        value_path="amount",
    ),
    "f.dev_big_60m": _FeatureSpec(
        kind="count",
        key_path="device_id",
        event_types=frozenset({"TRANSFER", "MFS_CASHOUT"}),
        window_m=60,
        predicate=_is_big_amount,
    ),
    "f.dev_fail_30m": _FeatureSpec(
        kind="count",
        key_path="device_id",
        event_types=frozenset({"LOGIN"}),
        window_m=30,
        predicate=_is_failed_login,
    ),
    "f.dev_people_60m": _FeatureSpec(
        kind="distinct",
        key_path="device_id",
        event_types=frozenset({"LOGIN", "TRANSFER"}),
        window_m=60,
        value_path="customer.id",
    ),
    "f.devices_60m": _FeatureSpec(
        kind="distinct",
        key_path="customer.id",
        event_types=frozenset({"LOGIN"}),
        window_m=60,
        value_path="device_id",
    ),
    "f.failed_25m": _FeatureSpec(
        kind="count",
        key_path="customer.id",
        event_types=frozenset({"LOGIN"}),
        window_m=25,
        predicate=_is_failed_login,
    ),
    **{
        f"f.failed_logins_{n}m": _FeatureSpec(
            kind="count",
            key_path="customer.id",
            event_types=frozenset({"LOGIN"}),
            window_m=n,
            predicate=_is_failed_login,
        )
        for n in (20, 30, 45, 60)
    },
    "f.last_memo": _FeatureSpec(
        kind="last",
        key_path="account_id",
        event_types=frozenset({"TRANSFER"}),
        value_path="memo",
    ),
    "f.last_out_memo": _FeatureSpec(
        kind="last",
        key_path="account_id",
        event_types=frozenset({"TRANSFER", "MFS_CASHOUT"}),
        value_path="memo",
    ),
    "f.last_reset_method": _FeatureSpec(
        kind="last",
        key_path="customer.id",
        event_types=frozenset({"PASSWORD_RESET"}),
        value_path="method",
    ),
    "f.mins_since_device_change": _FeatureSpec(
        kind="mins_since",
        key_path="customer.id",
        event_types=frozenset({"DEVICE_CHANGE"}),
    ),
    "f.mins_since_fail": _FeatureSpec(
        kind="mins_since",
        key_path="customer.id",
        event_types=frozenset({"LOGIN"}),
        predicate=_is_failed_login,
    ),
    "f.mins_since_login": _FeatureSpec(
        kind="mins_since",
        key_path="customer.id",
        event_types=frozenset({"LOGIN"}),
        predicate=_is_ok_login,
    ),
    "f.mins_since_out": _FeatureSpec(
        kind="mins_since",
        key_path="account_id",
        event_types=MONEY_OUT_TYPES,
    ),
    "f.mins_since_reset": _FeatureSpec(
        kind="mins_since",
        key_path="customer.id",
        event_types=frozenset({"PASSWORD_RESET"}),
    ),
    "f.mins_since_sim_swap": _FeatureSpec(
        kind="mins_since",
        key_path="customer.id",
        event_types=frozenset({"SIM_SWAP"}),
    ),
    "f.new_device": _FeatureSpec(
        kind="last",
        key_path="customer.id",
        event_types=frozenset({"DEVICE_CHANGE"}),
        value_path="new_device_id",
    ),
    "f.out_cnt_60m": _FeatureSpec(
        kind="count",
        key_path="account_id",
        event_types=MONEY_OUT_TYPES,
        window_m=60,
    ),
    **{
        f"f.out_count_{n}m": _FeatureSpec(
            kind="count",
            key_path="account_id",
            event_types=MONEY_OUT_TYPES,
            window_m=n,
        )
        for n in (10, 15, 20, 25, 30)
    },
    "f.out_new_sum_90m": _FeatureSpec(
        kind="sum",
        key_path="account_id",
        event_types=frozenset({"TRANSFER"}),
        window_m=90,
        value_path="amount",
        predicate=_is_new_cp_transfer,
    ),
    "f.out_sum_30m_inc": _FeatureSpec(
        kind="sum",
        key_path="account_id",
        event_types=MONEY_OUT_TYPES,
        window_m=30,
        include_current=True,
        value_path="amount",
    ),
    **{
        f"f.out_sum_{n}m": _FeatureSpec(
            kind="sum",
            key_path="account_id",
            event_types=MONEY_OUT_TYPES,
            window_m=n,
            value_path="amount",
        )
        for n in (15, 30, 60, 90)
    },
    "f.payers_60m": _FeatureSpec(
        kind="distinct",
        key_path="counterparty.account_id",
        event_types=frozenset({"TRANSFER"}),
        window_m=60,
        value_path="account_id",
    ),
    "f.senders_15m": _FeatureSpec(
        kind="distinct",
        key_path="counterparty.account_id",
        event_types=frozenset({"TRANSFER"}),
        window_m=15,
        include_current=True,
        value_path="account_id",
    ),
    "f.senders_to_cp_60m": _FeatureSpec(
        kind="distinct",
        key_path="counterparty.account_id",
        event_types=frozenset({"TRANSFER"}),
        window_m=60,
        include_current=True,
        value_path="account_id",
    ),
    "f.small_card_10m": _FeatureSpec(
        kind="count",
        key_path="card_id",
        event_types=frozenset({"CARD_TXN"}),
        window_m=10,
        predicate=_is_small_amount,
    ),
    "f.tr_max_60m": _FeatureSpec(
        kind="max",
        key_path="account_id",
        event_types=frozenset({"TRANSFER"}),
        window_m=60,
        value_path="amount",
    ),
}


class FactsAndFeaturesComputer:
    """Computes event.*, built-in facts, and all 49 f.* features for an event."""

    def __init__(
        self,
        event: dict[str, Any],
        curr_ts: datetime,
        available_balances: dict[str, int],
        confirmed_fraud_payees: set[str],
        beneficiary_adds: dict[tuple[str, str], datetime],
        history: Sequence[HistoryEntry],
    ) -> None:
        self.event = event
        self.curr_ts = curr_ts
        self.event_type: str = event.get("type", "")
        self.available_balances = available_balances
        self.confirmed_fraud_payees = confirmed_fraud_payees
        self.beneficiary_adds = beneficiary_adds
        self.history = history
        self._cache: dict[str, Any] = {}

    def get(self, name: str) -> Any:
        """Look up event.<path>, built-in fact, or f.<feature>; return None if missing."""
        if name in self._cache:
            return self._cache[name]

        if name.startswith("event."):
            val = get_event_path(self.event, name[6:])
        elif name.startswith("f."):
            val = self._compute_feature(name)
        else:
            val = self._compute_builtin(name)

        self._cache[name] = val
        return val

    def _compute_builtin(self, name: str) -> Any:
        is_money_out = self.event_type in MONEY_OUT_TYPES
        is_transfer = self.event_type == "TRANSFER"

        if name == "account.balance":
            if not is_money_out:
                return None
            acc_id = self.event.get("account_id")
            return self.available_balances.get(acc_id) if acc_id else None

        if name == "txn.hour":
            return self.curr_ts.hour if is_money_out else None

        if name == "txn.geo_is_home":
            if not is_money_out:
                return None
            geo = self.event.get("geo")
            if geo is None:
                return None
            home_geo = get_event_path(self.event, "customer.home_geo")
            if home_geo is None:
                return None
            return geo == home_geo

        if name == "txn.amount_pct_of_monthly_avg":
            if not is_money_out:
                return None
            amount = self.event.get("amount")
            avg = get_event_path(self.event, "customer.avg_monthly_out")
            if not (_is_strict_int(amount) and _is_strict_int(avg)):
                return None
            return (amount * 100) // max(1, avg)

        if name == "counterparty.is_new":
            if not is_transfer:
                return None
            cp = self.event.get("counterparty")
            if not isinstance(cp, dict) or "first_seen" not in cp:
                return None
            return cp["first_seen"] is None

        if name == "counterparty.first_seen_days":
            if not is_transfer:
                return None
            first_seen = get_event_path(self.event, "counterparty.first_seen")
            if not isinstance(first_seen, str):
                return None
            return (self.curr_ts.date() - date.fromisoformat(first_seen)).days

        if name == "counterparty.confirmed_fraud":
            if not is_transfer:
                return None
            cp_id = get_event_path(self.event, "counterparty.account_id")
            if cp_id is None:
                return None
            return cp_id in self.confirmed_fraud_payees

        if name == "counterparty.mins_since_beneficiary_add":
            if not is_transfer:
                return None
            cust_id = get_event_path(self.event, "customer.id")
            cp_id = get_event_path(self.event, "counterparty.account_id")
            if cust_id is None or cp_id is None:
                return None
            add_ts = self.beneficiary_adds.get((cust_id, cp_id))
            if add_ts is None:
                return None
            return _mins_since(self.curr_ts, add_ts)

        return None

    def _compute_feature(self, name: str) -> Any:
        spec = _FEATURE_SPECS.get(name)
        if spec is None:
            return None

        curr_key = get_event_path(self.event, spec.key_path)
        if curr_key is None:
            return None

        def _matches(ev_type: str, ev_ts: datetime, ev: dict[str, Any]) -> bool:
            if ev_type not in spec.event_types:
                return False
            if spec.window_m is not None and not _in_window(self.curr_ts, ev_ts, spec.window_m):
                return False
            past_key = get_event_path(ev, spec.key_path)
            if past_key is None or type(past_key) is not type(curr_key) or past_key != curr_key:
                return False
            if spec.predicate is not None and not spec.predicate(ev):
                return False
            return True

        # Iterate history (plus current event if spec.include_current)
        if spec.kind == "count":
            cnt = 0
            for h in self.history:
                if _matches(h.event_type, h.ts, h.event):
                    cnt += 1
            if spec.include_current and _matches(self.event_type, self.curr_ts, self.event):
                cnt += 1
            return cnt

        if spec.kind == "sum":
            total = 0
            assert spec.value_path is not None
            for h in self.history:
                if _matches(h.event_type, h.ts, h.event):
                    v = get_event_path(h.event, spec.value_path)
                    if _is_strict_int(v):
                        total += v
            if spec.include_current and _matches(self.event_type, self.curr_ts, self.event):
                v = get_event_path(self.event, spec.value_path)
                if _is_strict_int(v):
                    total += v
            return total

        if spec.kind == "max":
            best: int | None = None
            assert spec.value_path is not None
            for h in self.history:
                if _matches(h.event_type, h.ts, h.event):
                    v = get_event_path(h.event, spec.value_path)
                    if _is_strict_int(v) and (best is None or v > best):
                        best = v
            if spec.include_current and _matches(self.event_type, self.curr_ts, self.event):
                v = get_event_path(self.event, spec.value_path)
                if _is_strict_int(v) and (best is None or v > best):
                    best = v
            return best

        if spec.kind == "distinct":
            seen: set[tuple[str, Any]] = set()
            assert spec.value_path is not None
            for h in self.history:
                if _matches(h.event_type, h.ts, h.event):
                    v = get_event_path(h.event, spec.value_path)
                    if v is not None:
                        seen.add((type(v).__name__, v))
            if spec.include_current and _matches(self.event_type, self.curr_ts, self.event):
                v = get_event_path(self.event, spec.value_path)
                if v is not None:
                    seen.add((type(v).__name__, v))
            return len(seen)

        if spec.kind == "last":
            assert spec.value_path is not None
            for h in reversed(self.history):
                if _matches(h.event_type, h.ts, h.event):
                    return get_event_path(h.event, spec.value_path)
            return None

        if spec.kind == "mins_since":
            for h in reversed(self.history):
                if _matches(h.event_type, h.ts, h.event):
                    return _mins_since(self.curr_ts, h.ts)
            return None

        return None
