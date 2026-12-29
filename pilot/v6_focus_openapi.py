"""Validate one direct OpenAPI asinList response for the four-family pilot.

The caller owns the transport, receipt bytes, acquisition clock and transaction.
The native response envelope and original rows are never rewritten.
"""
from datetime import date
import re

from lx_contract import redact_sensitive, strict_loads
import v6_focus as focus
from v6_deployment import STORE
from v6_lingxing_read import clean_keys
from v6_metrics import InvalidEvidence, RATIOS
from v6_product_parity import inspect
from v6_read import _image
from v6_release import require
from v6_store import PRODUCT_FIELDS, canonical, digest
from v6_timing_routes import _text
from v6_traffic_fields import project as project_traffic


def _query(sid, day, children):
    require(type(sid) is int and sid > 0 and type(day) is date
            and len(focus.PARENTS) == 4 and len(focus.CHILDREN) == 28
            and children and set(children) <= focus.CHILDREN, "invalid_focus_request")
    return dict(sid=str(sid), start_date=str(day), end_date=str(day), offset=0, length=len(children),
                summary_field="asin", search_field="asin", search_value=sorted(children),
                stat_scope="ALL", currency_code="USD", is_recently_enum=False,
                sort_field="volume", sort_type="desc")


def query(sid, day):
    """One store, one Pacific date, all 28 verified children in one page."""
    return _query(sid, day, focus.CHILDREN)


def period_query(sid, first, last):
    """A separate four-family control total, never a daily publication source."""
    require(type(first) is date and type(last) is date and 0 < (last-first).days < 31,
            "invalid_focus_request")
    return dict(query(sid, first), end_date=str(last))


def manual_query(sid, day, *, parent, child):
    """One authorized family or child. Never infer a wider scope from a missing selection."""
    require((child is None and type(parent) is str and parent in focus.PARENTS)
            or (parent is None and type(child) is str and child in focus.CHILDREN),
            "invalid_focus_request")
    return _query(sid, day, focus.members(parent) if parent is not None else (child,))


def _labels(obj, scope, day, last=None):
    from v6_focus_capture import _validate_labels
    store, sid, profile = scope
    if last is None:
        _validate_labels(obj, sid, day)
        last = day
    else:
        require(isinstance(obj, dict) and obj.get("end_date") in (None, str(last))
                and obj.get("report_date") in (None, f"{day} - {last}"), "invalid_focus_scope")
        _validate_labels({k:v for k,v in obj.items() if k not in ("end_date", "report_date")}, sid, day)
    for field, expected in (("sid", sid), ("profile_id", profile), ("profileId", profile)):
        value = obj.get(field)
        require(value is None or type(value) in (str, int) and str(value) == str(expected),
                "invalid_focus_scope")
    for field in ("store_name", "storeName"):
        name = obj.get(field)
        require(name is None or isinstance(name, str) and name.lower() == store.lower(), "invalid_focus_scope")
    require(obj.get("stat_scope") in (None, "ALL")
            and obj.get("currencyCode") in (None, "USD") and obj.get("storeCountry") in (None, "US")
            and obj.get("startDate") in (None, str(day)) and obj.get("endDate") in (None, str(last))
            and obj.get("reportDate") in (None, str(day) if last == day else None, f"{day} - {last}"),
            "invalid_focus_scope")


def _decode(scope, day, params, raw, *, manual=None, last=None):
    from v6_focus_capture import _values, FIELDS
    from v6_focus_project import _value

    store, sid, profile = scope
    expected = query(sid, day) if manual is None else manual_query(sid, day, **manual)
    if last is not None:
        require(manual is None, "invalid_focus_request")
        expected = period_query(sid, day, last)
    children = focus.CHILDREN if manual is None else frozenset(expected["search_value"])
    count = len(children)
    require(isinstance(store, str) and store.lower() == STORE and isinstance(profile, str)
            and re.fullmatch("[1-9][0-9]{0,30}", profile) and isinstance(params, dict)
            and params == expected and all(type(params[k]) is type(v) for k, v in expected.items()),
            "invalid_focus_request")
    require(type(raw) is bytes and 0 < len(raw) < 16*1024**2, "invalid_focus_bytes")
    doc = strict_loads(raw)
    require(isinstance(doc, dict) and clean_keys(doc) and redact_sensitive(doc) == doc
            and type(doc.get("code")) in (int, str) and doc["code"] in (0, "0"),
            "invalid_focus_response")
    data = doc.get("data")
    require(isinstance(data, dict), "invalid_focus_envelope")
    for obj in (doc, data):
        _labels(obj, scope, day, last)
        require(obj.get("success", True) is True and type(obj.get("code", 0)) in (int, str)
                and obj.get("code", 0) in (0, "0") and not obj.get("next_token") and not obj.get("has_more"),
                "invalid_focus_envelope")
        for key, value in (("offset", 0), ("page", 1), ("length", count), ("total", count)):
            require(key not in obj or type(obj[key]) is int and obj[key] == value, "incomplete_focus_products")
        require(obj.get("search_field") in (None, "asin")
                and obj.get("search_value") in (None, expected["search_value"])
                and obj.get("sids") in (None, str(sid), [sid], [str(sid)]), "invalid_focus_scope")
    rows = data.get("list")
    require(isinstance(rows, list) and data.get("total") == len(rows) == count,
            "incomplete_focus_products")
    facts, projected = {}, []
    for ordinal, row in enumerate(rows, 1):
        _labels(row, scope, day, last)
        identity, values = _values(row, sid)
        child = identity.child
        require(child not in facts, "duplicate_focus_product")
        facts[child] = values
        skus = list(identity.skus)
        require(all(isinstance(s, str) and s.strip() and "\x00" not in s for s in skus),
                "invalid_focus_projection_sku")
        labels = {key:_text(row.get(key), [profile]) for key in ("item_name", "local_name")}
        labels.update(small_image_url=_image(row.get("small_image_url")), _focus_row_sha256=digest(canonical(row)))
        fields = {column:_value(row, name) for name, column in PRODUCT_FIELDS.items()}
        project_traffic(row, fields, labels)
        require(len(fields) == len(PRODUCT_FIELDS) and {k:fields[PRODUCT_FIELDS[k]] for k in FIELDS} == values,
                "focus_projection_difference")
        projected.append(dict(row_no=ordinal, child_asin=child, parent_asin=identity.parent,
                              seller_skus=skus, raw_payload=labels, **fields))
    require(facts.keys() == children, "incomplete_focus_products")
    parity = inspect(projected)
    require(parity["status"] == "matched" and parity["fields"] == len(projected)*len(RATIOS),
            "focus_ratio_mismatch")
    return facts, projected


def _validated(scope, day, params, raw, *, manual, last=None):
    try:
        return _decode(scope, day, params, raw, manual=manual, last=last)
    except InvalidEvidence:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, ArithmeticError, RecursionError):
        raise InvalidEvidence("invalid_focus_payload") from None


def decode(scope, day, params, raw):
    """Return validated product facts and the exact 28-child v6.focus_item projection."""
    return _validated(scope, day, params, raw, manual=None)


def period_decode(scope, first, last, params, raw):
    require(type(last) is date, "invalid_focus_request")
    return _validated(scope, first, params, raw, manual=None, last=last)


def manual_decode(scope, day, params, raw, *, parent, child):
    """Check the exact selection again, independently of the provider's search echoes."""
    return _validated(scope, day, params, raw, manual=dict(parent=parent, child=child))
