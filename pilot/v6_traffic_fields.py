"""Normalize only documented wire aliases. Sessions on asinList are browser sessions."""
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

from v6_metrics import InvalidEvidence, PT, decimal


ALIASES = {"sessions_browser": "sessions", "page_views_browser": "page_views",
           "unit_session_percentage": "unit_sessions_percentage"}
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
EXTRA = "_matrix_v1"


def number(value, key, *, count=False):
    if value is None or value == "":
        return None
    if isinstance(value, str) and not NUMBER.fullmatch(value):
        raise InvalidEvidence("invalid_traffic_number")
    n = decimal(value, key)
    if n < 0 or n.adjusted() >= 30 or n.as_tuple().exponent < -30:
        raise InvalidEvidence("invalid_traffic_number")
    if count:
        if n != n.to_integral_value() or n >= 2**63:
            raise InvalidEvidence("invalid_traffic_count")
        return int(n)
    return n


def normalized(row):
    """An explicit null and a value under a second name are contradictory."""
    out = {}
    for name, alias in ALIASES.items():
        values = [number(row[k], name, count=name != "unit_session_percentage")
                  for k in (name, alias) if k in row]
        if len(values) == 2 and values[0] != values[1]:
            raise InvalidEvidence("conflicting_traffic_aliases")
        out[name] = values[0] if values else None
    for key in ("sessions", "page_views"):
        desktop = out[key + "_browser"]
        mobile = number(row.get(key + "_mobile"), key, count=True)
        total = number(row.get(key + "_total"), key, count=True)
        if None not in (desktop, mobile, total) and desktop + mobile != total:
            raise InvalidEvidence("inconsistent_traffic_parts")
    return out


def created_day(value):
    """Do not infer a launch date from a first observation or an unzoned timestamp."""
    if not isinstance(value, str):
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
        at = datetime.fromisoformat(value)
        if at.utcoffset() is not None:
            return at.astimezone(PT).date()
    except (ValueError, OverflowError):
        pass
    return None


def coverage(start, end, observed, creation):
    """Dates with a real receipt always win, including an explicit zero."""
    before = missing = 0
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        if day not in observed:
            if creation is not None and day < creation:
                before += 1
            else:
                missing += 1
    return {"before_creation_days": before, "missing_days": missing}


def project(row, fields, labels):
    """Use only typed values in compact projections. Raw receipts remain immutable."""
    aliases = normalized(row)
    fields.update(aliases)
    extra = compact_extra(row)
    if extra or any(alias in row for alias in ALIASES.values()):
        labels[EXTRA] = extra


def compact_extra(row):
    extra = {}
    for key in ("cvr", "afn_fulfillable_quantity", "available_days"):
        if key in row:
            try:
                value = number(row[key], key, count=key == "afn_fulfillable_quantity")
            except InvalidEvidence:
                # Optional inventory sentinels never become business zeroes.
                if key == "cvr":
                    raise
                value = None
            if value is not None:
                extra[key] = format(value, "f")
    created = created_day(row.get("product_create_time"))
    if created:
        extra["created"] = str(created)
    return extra


def changed(field, old, new):
    """A missing projection key is not a historical business correction."""
    return old != new and (field not in ALIASES or None not in (old, new))


def quotient(numerator, denominator, scale=100):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 96
        return (Decimal(numerator)*scale/denominator).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def notices(rates, sessions, clicks):
    notes = {}
    for field, base in (("cvr", sessions), ("volume_cvr", sessions),
                        ("unit_session_percentage", sessions), ("ad_cvr", clicks)):
        value = rates.get(field)
        if field == "unit_session_percentage" and value is None:
            continue
        if base == 0:
            notes[field] = "分母为零" + ("，保留领星原值" if value is not None else "")
        elif value is not None and Decimal(value) > 100:
            notes[field] = "超过 100%，请核对件数或订单与流量口径"
    return notes
