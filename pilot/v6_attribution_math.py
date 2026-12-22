"""Direct/indirect order and sales checks for one authorized MCP SP group-day."""
from decimal import Decimal, localcontext
import re

from v6_metrics import InvalidEvidence


_BASE = {"impressions":"impressions", "clicks":"clicks", "spends":"cost",
         "sales":"sales", "orders":"orders", "ad_units":"units"}
_PARTS = ("direct_sales", "indirect_sales", "direct_orders", "indirect_orders")
_FIELDS = (*_BASE, *_PARTS)
_COUNTS = {"impressions", "clicks", "orders", "ad_units", "direct_orders", "indirect_orders"}
_NUMBER = re.compile(r"-?[0-9]{1,24}(?:\.[0-9]{1,18})?")
_EMPTY = ("", "-", "--", "—")


def _check(ok):
    if not ok:
        raise InvalidEvidence("invalid_group_attribution")


def _value(value, field, *, aggregate=False):
    if value is None or type(value) is str and value in _EMPTY:
        return None
    _check(type(value) in (int, str, Decimal))
    if type(value) is str:
        _check(_NUMBER.fullmatch(value))
    n = Decimal(value)
    # The detail contract has 24 integer and 18 fractional places. Sums
    # across pages may carry additional integer places.
    _check(n.is_finite() and n >= 0 and n.adjusted() < (32 if aggregate else 24)
           and n.as_tuple().exponent >= -18)
    if field in _COUNTS:
        _check(n == n.to_integral_value() and n <= 2**53-1)
        return int(n)
    return n


def _reconcile(total, known, complete):
    # With a missing component the known nonnegative subtotal is a lower
    # bound. It can disprove a total, but it cannot fill the missing field.
    if total is not None:
        _check(known == total if complete else known <= total)


def split(rows, values, *, product):
    """Validate raw rows against a single side of v6_group_compare.

    Both MCP reports use the same split field names. Promotion counts may
    be decimal strings, while term counts are commonly integers. Only the
    four explicit source fields are returned; no ratio or residual is used.
    """
    _check(type(product) is bool and isinstance(rows, (list, tuple))
           and (values is None or isinstance(values, dict)))
    expected = {k:_value((values or {}).get(name),k,aggregate=True) for k,name in _BASE.items()}
    sums = {k:0 if k in _COUNTS else Decimal(0) for k in _FIELDS}
    missing = set()
    with localcontext() as context:
        context.prec = 80
        for row in rows:
            _check(isinstance(row,dict))
            data = {k:_value(row.get(k),k) for k in _FIELDS}
            for key, amount in data.items():
                if amount is None:
                    missing.add(key)
                else:
                    sums[key] += amount
            for key in ("sales","orders"):
                parts = (data["direct_"+key],data["indirect_"+key])
                _reconcile(data[key],sum(v for v in parts if v is not None),None not in parts)
        if rows:
            for field, value in expected.items():
                _reconcile(value,sums[field],field not in missing)
            for field in ("sales","orders"):
                direct,indirect = "direct_"+field,"indirect_"+field
                _reconcile(expected[field],sums[direct]+sums[indirect],
                           direct not in missing and indirect not in missing)
    if (not rows or expected["sales"] is None or expected["orders"] is None
            or missing.intersection(("sales","orders",*_PARTS))):
        return dict(status="missing",**dict.fromkeys(_PARTS))
    return dict(status="ready",**{field:sums[field] for field in _PARTS})
