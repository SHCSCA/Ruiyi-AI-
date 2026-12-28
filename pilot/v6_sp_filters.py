"""SP product report filters, applied to scoped aggregates before pagination."""
from decimal import Decimal
import re

from fastapi import HTTPException


_STATES = frozenset(("enabled", "paused", "archived"))
_CHOICES = {
    "config_state": ("ALL", "enabled", "paused", "archived", "unknown"),
    "period_status": ("ALL", "complete", "partial", "pending", "config"),
    "amount_basis": ("complete", "observed"),
    "order_by": ("cost_desc", "cost_asc", "orders_desc", "acos_desc", "sales_desc", "name_asc"),
}
_LIMITS = ("cost", "orders", "acos")
_FIELDS = ("impressions", "clicks", "cost", "orders", "sales", "units")
_INTEGER = re.compile(r"[0-9]{1,19}")
_DECIMAL = re.compile(r"(?:[0-9]{1,24}(?:\.[0-9]{1,4})?|\.[0-9]{1,4})")
KEYS = frozenset(("keyword", *_CHOICES, *(side+"_"+k for k in _LIMITS for side in ("min","max"))))


def parse(params):
    """Return only supplied, non-default SP filters. The route owns other query keys."""
    result = {}
    for key in sorted(KEYS.intersection(params)):
        value = params[key]
        if not isinstance(value, str) or (hasattr(params, "getlist") and len(params.getlist(key)) != 1):
            raise HTTPException(422, "请为每项推广商品筛选条件只填写一个值。")
        if key == "keyword":
            value = value.strip()
            if not 1 <= len(value) <= 120 or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", value):
                raise HTTPException(422, "请输入 1 至 120 个可显示的搜索字符。")
        elif key in _CHOICES:
            choices = _CHOICES[key]
            if value not in choices:
                raise HTTPException(422, "请核对推广商品状态、金额范围和排序选项。")
            if value == choices[0]:
                continue
        elif key.endswith("_orders"):
            if not _INTEGER.fullmatch(value):
                raise HTTPException(422, "订单数应为不超过 19 位的非负整数。")
        elif not _DECIMAL.fullmatch(value):
            raise HTTPException(422, "花费和 ACOS 应为非负数，整数部分最多 24 位，小数最多 4 位。")
        result[key] = value
    for field in _LIMITS:
        low, high = result.get("min_"+field), result.get("max_"+field)
        if low is not None and high is not None and Decimal(low) > Decimal(high):
            raise HTTPException(422, "筛选下限不能大于上限。")
    return result


def _amount(metrics, field):
    value = metrics.get(field)
    if type(value) is int:
        return Decimal(value)
    if isinstance(value, Decimal) and value.is_finite():
        return value
    return None


def classify(item, complete_days, expected_days):
    """Undefined derived ratios do not invalidate an otherwise complete zero day."""
    if item.get("configuration_only"):
        return "config"
    if item.get("pending_days") or item.get("conversion_pending_days"):
        return "pending"
    metrics = item.get("metrics") or {}
    if (type(expected_days) is int and expected_days > 0
            and type(complete_days) is int and type(item.get("observed_days")) is int
            and complete_days == item["observed_days"] == expected_days
            and all(_amount(metrics, field) is not None for field in _FIELDS)):
        return "complete"
    return "partial"


def _state(item):
    state = item.get("state")
    if item.get("configuration_day") and isinstance(state, str):
        state = state.strip().casefold()
        if state in _STATES:
            return state
    return "unknown"


def _matches_text(item, keyword, group_index):
    labels = (item.get("campaign_name"), item.get("campaign_id"),
              item.get("group_name"), item.get("ad_group_id"))
    if any(isinstance(v, str) and keyword in v.casefold() for v in labels):
        return True
    # At campaign level a group hit locates its parent without removing
    # siblings or changing the underlying spend, conversions or day counts.
    return item.get("ad_group_id") is None and any(
        isinstance(v, str) and keyword in v.casefold()
        for v in group_index.get(item["campaign_id"], ()))


def _measure(item, field):
    metrics = item.get("metrics") or {}
    if field == "acos":
        sales = _amount(metrics, "sales")
        if sales is None or sales <= 0 or _amount(metrics, "cost") is None:
            return None  # A direct zero-denominator sentinel is not a percentage.
    return _amount(metrics, field)


def apply(items, filters, group_index):
    """Return a fresh list. Equal ranks retain the caller's deterministic order."""
    keyword = filters.get("keyword", "").casefold()
    state = filters.get("config_state", "ALL")
    period = filters.get("period_status", "ALL")
    observed = filters.get("amount_basis") == "observed"
    limits = []
    for key in _LIMITS:
        low, high = filters.get("min_"+key), filters.get("max_"+key)
        if low is not None or high is not None:
            limits.append((key, Decimal(low) if low is not None else None,
                           Decimal(high) if high is not None else None))

    def matches(item):
        status = item["period_status"]
        if (period != "ALL" and status != period) or (state != "ALL" and _state(item) != state):
            return False
        if keyword and not _matches_text(item, keyword, group_index):
            return False
        if limits and (status == "config" or (not observed and status != "complete")):
            return False
        for key, low, high in limits:
            value = _measure(item, key)
            if value is None or (low is not None and value < low) or (high is not None and value > high):
                return False
        return True

    field, direction = filters.get("order_by", "cost_desc").split("_")

    def rank(item):
        if field == "name":
            name = item.get("campaign_name" if item.get("ad_group_id") is None else "group_name")
            value = (name.strip().casefold() or None) if isinstance(name, str) else None
        else:
            value = _measure(item, field)
            if value is not None and direction == "desc":
                value = value.copy_negate()
        return value is None, value

    return sorted(filter(matches, items), key=rank)
