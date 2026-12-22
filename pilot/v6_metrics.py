"""One definition of Lingxing productPerformance measures for every read model.

Amounts stay Decimal, counts remain integers. A missing receipt is never a zero.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from typing import Iterable, Mapping
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
PERFORMANCE = "/bd/productPerformance/openApi/asinList"
VERSION = "lx-product-20261214.1"
ADDITIVE = ("amount", "spend", "ad_sales_amount", "order_items", "volume",
            "ads_sp_cost", "ads_sd_cost", "shared_ads_sb_cost", "shared_ads_sbv_cost")
RATIOS = {"acos": ("spend", "ad_sales_amount"),
          "tacos": ("spend", "amount"), "roas": ("ad_sales_amount", "spend")}
COUNT_FIELDS = {"order_items", "volume", "clicks", "impressions", "ad_order_quantity",
                "ads_sales_volume_quantity", "nature_order_items"}
EXTRAS = ("clicks", "impressions", "ad_order_quantity", "ads_sales_volume_quantity",
          "nature_order_items", "ad_direct_sales_amount")


class InvalidEvidence(ValueError):
    """Reason codes only. No source values, response bodies or secrets in logs."""


def report_rate(value):
    """Format an already scaled ratio for a business CSV, never for arithmetic."""
    if value is None:
        return None
    number=decimal(value,"report_rate")
    with localcontext() as ctx:
        ctx.prec=max(60,number.adjusted()+4)
        rounded=number.quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
    return format(rounded if rounded else Decimal("0.00"),"f")


def bounds(day: date):
    """Exclusive right endpoint. Adjacent Pacific midnights can be 23 or 25 h apart."""
    return tuple(datetime.combine(day + timedelta(days=i), datetime.min.time(), tzinfo=PT)
                 .astimezone(timezone.utc) for i in (0, 1))


def instant(value):
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise InvalidEvidence("missing_timezone")
    return stamp


def decimal(value, key, *, optional=False):
    if optional and value is None:
        return None
    if isinstance(value, (bool, float)) or not isinstance(value, (Decimal, int, str)):
        raise InvalidEvidence("invalid_type:" + key)
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise InvalidEvidence("invalid_number:" + key) from None
    if not result.is_finite() or (key in COUNT_FIELDS and result != result.to_integral_value()):
        raise InvalidEvidence("invalid_precision:" + key)
    return result


def display(key, value):
    if value is None:
        return None
    multiple = 100 if key in {"acos", "tacos"} else 1
    return (value * multiple).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def aggregate(rows: Iterable[Mapping], *, original=False, period_fallback=False):
    """Exact daily source rows preserve nulls and sentinels. Derive only aggregate ratios."""
    count = 0
    totals = dict.fromkeys(ADDITIVE + EXTRAS, Decimal(0))
    last = None
    for row in rows:
        count += 1
        last = row
        for key in totals:
            value = decimal(row.get(key), key, optional=key in EXTRAS)
            totals[key] = None if value is None or totals[key] is None else totals[key] + value
    if not count:
        raise InvalidEvidence("no_matching_rows")
    if original and count != 1:
        raise InvalidEvidence("not_a_single_source_row")
    origins = {}
    for key, (numerator, denominator) in RATIOS.items():
        if original and (last.get(key) is not None or not period_fallback):
            totals[key] = decimal(last.get(key), key, optional=True)
            origins[key] = "lingxing" if totals[key] is not None else "not_returned"
        else:
            base = totals[denominator]
            totals[key] = totals[numerator] / base if base > 0 else None
            origins[key] = ("ratio_of_sums" if base > 0 else
                            "zero_denominator" if base == 0 else "negative_denominator")
    return {"values": totals, "sources": origins, "row_count": count,
            "display": {key: display(key, totals[key]) for key in RATIOS}, "dictionary": VERSION}


@dataclass(frozen=True)
class Identity:
    child: str
    parent: str | None
    skus: tuple[str, ...]


def identity(row, sid, currency):
    if row.get("currency_code") != currency or [str(i) for i in row.get("sids", [])] != [str(sid)]:
        raise InvalidEvidence("store_or_currency_mismatch")
    children = row.get("asins")
    if not isinstance(children, list) or len(children) != 1 or str(children[0].get("sid")) != str(sid):
        raise InvalidEvidence("invalid_asin_grain")
    child = children[0].get("asin")
    if not isinstance(child, str) or not child.strip():
        raise InvalidEvidence("missing_child")
    parents = row.get("parent_asins") or []
    if any(str(r.get("sid")) != str(sid) for r in parents):
        raise InvalidEvidence("parent_store_mismatch")
    known = {r["parent_asin"] for r in parents if r.get("parent_asin") not in ("", "-", None)}
    # An unresolved parent remains part of the store total, without an invented owner.
    parent = next(iter(known)) if len(known) == 1 else None
    links = row.get("price_list") or []
    if any(str(x.get("sid", sid)) != str(sid) for x in links):
        raise InvalidEvidence("sku_store_mismatch")
    skus = tuple(sorted({s["seller_sku"] for s in links if s.get("seller_sku")}))
    return Identity(child, parent, skus)


def validate_product(row, sid, currency):
    item = identity(row, sid, currency)
    sums = {k: decimal(row.get(k), k) for k in ADDITIVE}
    for k in RATIOS:
        if k not in row:
            raise InvalidEvidence("missing_ratio_field:" + k)
        decimal(row[k], k, optional=True)
    for k in EXTRAS:
        decimal(row.get(k), k, optional=True)
    if item.child == "-" and any(sums.values()):
        raise InvalidEvidence("nonzero_placeholder")
    return item
