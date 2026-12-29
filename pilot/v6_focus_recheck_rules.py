"""Pacific-day recheck policy and exact comparisons of verified projections.

Dates are business dates supplied by the caller. No clock, storage or transport
is consulted here. The projection decoder owns the provider's ratio formulas.
"""
from datetime import date, timedelta
from decimal import Decimal

import v6_focus as focus
from v6_focus_project import _COUNTS
from v6_focus_schema import COLUMNS
from v6_metrics import ADDITIVE, EXTRAS, RATIOS
from v6_release import require
from v6_store import PRODUCT_FIELDS
from v6_traffic_fields import ALIASES, changed as traffic_changed, normalized


# The automatic writer no longer schedules D+15. Its immutable legacy evidence
# remains valid and must continue to be readable in old release chains.
LEGACY = (3, 8, 15, 30, 60)
CHECKPOINTS = checkpoints = (*range(1, 15), 30, 60)
RECORDED = tuple(sorted(set(LEGACY) | set(CHECKPOINTS)))
ROLLING_FROM = date(2026, 12, 29)  # first Pacific execution under v1.2.4
MONEY = frozenset({"amount", "spend", "ad_sales_amount", "ads_sp_cost", "ads_sd_cost",
                   "shared_ads_sb_cost", "shared_ads_sbv_cost", "ads_sp_sales", "ads_sd_sales",
                   "shared_ads_sb_sales", "shared_ads_sbv_sales", "direct_ad_sales",
                   "b2b_amount", "promotion_amount"})
_COUNTERS = frozenset(PRODUCT_FIELDS[key] for key in _COUNTS)
_REQUIRED = frozenset(ADDITIVE)
# Older reports can legitimately lack ad breakdowns. Never replace present
# amounts or primary counters with an unavailable value on a later observation.
_PROTECTED = _REQUIRED | set(RATIOS) | {PRODUCT_FIELDS[k] for k in EXTRAS} | {
    "ads_sp_sales", "ads_sd_sales", "shared_ads_sb_sales", "shared_ads_sbv_sales",
}
_COMPARE = tuple(sorted((*COLUMNS, "seller_skus")))


def due(today: date, first: date, completed: set[tuple[date, int]]) -> dict[date, int]:
    """Only today's exact milestones, bounded by the first available business day."""
    require(type(today) is date and type(first) is date and first <= today,
            "invalid_recheck_calendar")
    require(isinstance(completed, (set, frozenset)) and all(
        isinstance(pair, tuple) and len(pair) == 2 and type(pair[0]) is date
        and type(pair[1]) is int and pair[1] in RECORDED for pair in completed
    ), "invalid_recheck_completion")
    result = {}
    for age in CHECKPOINTS:
        if age > (today - first).days:
            break
        day = today - timedelta(days=age)
        if (day, age) not in completed:
            result[day] = age
    return result


def _index(rows):
    require(isinstance(rows, (list, tuple)) and len(rows) == len(focus.CHILDREN) == 28,
            "incomplete_recheck_projection")
    result = {}
    for row in rows:
        require(isinstance(row, dict) and all(name in row or name in ALIASES for name in _COMPARE),
                "incomplete_recheck_projection")
        child, parent = row.get("child_asin"), row.get("parent_asin")
        require(type(child) is str and type(parent) is str and child in focus.members(parent)
                and child not in result, "invalid_recheck_membership")
        skus = row["seller_skus"]
        require(isinstance(skus, (list, tuple))
                and all(type(s) is str and s.strip() and "\x00" not in s for s in skus)
                and len(set(skus)) == len(skus), "invalid_recheck_skus")
        values = {"seller_skus": frozenset(skus)}
        aliases = normalized(row) if any(alias in row for alias in ALIASES.values()) else {}
        for name in COLUMNS:
            value = aliases[name] if name in aliases else row.get(name)
            if value is None:
                require(name not in _REQUIRED, "missing_recheck_measure")
            else:
                require(type(value) is int or type(value) is Decimal and value.is_finite(),
                        "invalid_recheck_measure")
                if name in _COUNTERS:
                    require(-(2**63) <= value < 2**63 and value == int(value),
                            "invalid_recheck_count")
            values[name] = value
        result[child] = values
    require(result.keys() == focus.CHILDREN, "incomplete_recheck_projection")
    return result


def compare(before, after) -> dict[str, list[str]]:
    """Report changed business columns per child. Never compare receipt metadata."""
    previous, current = _index(before), _index(after)
    changed = {}
    for child in sorted(previous):
        old, new = previous[child], current[child]
        require(all(old[k] is None or new[k] is not None for k in _PROTECTED),
                "missing_recheck_measure")
        fields = [k for k in _COMPARE if traffic_changed(k, old[k], new[k])]
        if fields:
            changed[child] = fields
    return changed


def revision(before, after):
    """Gate a complete day's replacement on a real per-child amount change.

    Preserve the full field-level diff if the day is revised. Availability of
    an optional zero, SKU order, ratios or new traffic alone cannot issue a
    product version. Opposing changes to different children must not cancel.
    """
    changes = compare(before, after)
    left = {r["child_asin"]: r for r in before}
    right = {r["child_asin"]: r for r in after}
    for child, fields in changes.items():
        for key in MONEY.intersection(fields):
            old, new = left[child][key], right[child][key]
            if new is not None and (old is not None or new != 0):
                return changes
    return {}
