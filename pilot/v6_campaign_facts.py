"""Public, optional SP campaign fields from a single verified observation.

The source's campaign dates do not specify a template's effective times.
Keep audience bids separate from placements, and never derive a budget
balance or a rule from the observed numbers.
"""
from datetime import datetime
from decimal import Decimal
import re


_STRATEGIES = ("manual", "legacyForSales", "autoForSales",
               "MANUAL", "LEGACY_FOR_SALES", "AUTO_FOR_SALES")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_NUMBER = re.compile(r"-?[0-9]{1,9}(?:\.[0-9]{1,18})?")


def strategy(raw):
    return raw if isinstance(raw, str) and raw in _STRATEGIES else None


def _date(raw, *, timestamp=False):
    if not isinstance(raw, str):
        return None
    if _STAMP.fullmatch(raw):
        fmt = "%Y-%m-%d %H:%M:%S"
    elif not timestamp and _DAY.fullmatch(raw):
        fmt = "%Y-%m-%d"
    else:
        return None
    try:
        datetime.strptime(raw, fmt)
    except ValueError:
        return None
    # Neither source declares an offset for lastOverBudgetAt. Do not infer one.
    return raw if timestamp else raw[:10]


def _number(raw, *, signed=False):
    # Exclude booleans, arbitrary labels, exponent notation and identifier-sized integers.
    if type(raw) not in (int, Decimal, str):
        return None
    text = str(raw)
    if not _NUMBER.fullmatch(text) or (not signed and text.startswith("-")):
        return None
    return text


def _audiences(entries):
    # Do not silently drop unsupported adjustments and report the rest as a
    # complete list. Only the literal empty array proves an empty return.
    if not isinstance(entries, list) or len(entries) > 64:
        return None
    result = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("shopperCohortType") != "AUDIENCE_SEGMENT":
            return None
        pct = _number(entry.get("percentage"))
        segments = entry.get("audienceSegments")
        if pct is None or not isinstance(segments, list) or not 1 <= len(segments) <= 64:
            return None
        if any(not isinstance(seg, dict) or seg.get("audienceSegmentType") != "BEHAVIOR_DYNAMIC"
               for seg in segments):
            return None
        result.append(dict(type="AUDIENCE_SEGMENT", percentage=pct,
                           segments=["BEHAVIOR_DYNAMIC" for _ in segments]))
    return result


def project(row, bidding, *, hourly=False):
    """Caller validates the store, campaign and receipt. Never return raw objects."""
    if not isinstance(bidding, dict):
        bidding = {}
    stamp = row.get("last_over_budget_at" if hourly else "lastOverBudgetAt")
    out = dict(start_date=_date(row.get("start_date")), end_date=_date(row.get("end_date")),
               last_over_budget_at=_date(stamp, timestamp=True),
               audience_adjustments=_audiences(bidding.get("shopperCohortBidding")))
    if hourly:
        balance = row.get("surplus_budget")
        if not isinstance(balance, dict):
            balance = {}
        flag = balance.get("is_over_budget")
        out.update(strategy=strategy(bidding.get("strategy")),
                   snapshot_spend=_number(balance.get("spends")),
                   remaining_budget=_number(balance.get("surplus_budget"), signed=True),
                   over_budget=flag if type(flag) is bool else None)
    return out
