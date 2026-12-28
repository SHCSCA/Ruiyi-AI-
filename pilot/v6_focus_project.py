"""Project one verified, single-day MCP product response, without storing its bytes again."""
from __future__ import annotations

import re

from lx_contract import strict_loads
import v6_focus as focus
import v6_focus_capture as cap
from v6_metrics import ADDITIVE, COUNT_FIELDS, RATIOS, InvalidEvidence, decimal, validate_product
from v6_product_parity import inspect
from v6_read import _image
from v6_release import require
from v6_store import PRODUCT_FIELDS, canonical, digest
from v6_timing_routes import _text
from v6_traffic_fields import project as project_traffic


# Keep the same names and bigint columns as the legacy daily product projection.
_COUNTS=COUNT_FIELDS | {
    "b2b_volume","b2b_order_items","promotion_volume","promotion_order_items",
    "sessions_total","sessions_browser","sessions_mobile",
    "page_views_total","page_views_browser","page_views_mobile",
}
_REQUIRED=frozenset((*ADDITIVE,*RATIOS))
_NUMBER=re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def _value(row,name):
    raw=row.get(name)
    if raw is None or raw=="":
        require(name not in _REQUIRED,"missing_focus_measure")
        return None
    require(not isinstance(raw,str) or _NUMBER.fullmatch(raw),"invalid_focus_measure")
    value=decimal(raw,name)
    if name in _COUNTS:
        require(value==value.to_integral_value() and -(2**63)<=value<2**63,"invalid_focus_count")
        return int(value)
    return value


def _project(scope,day,query,raw):
    require(isinstance(scope,tuple) and len(scope)==3 and isinstance(scope[2],str)
            and re.fullmatch("[1-9][0-9]{0,30}",scope[2]),"invalid_focus_scope")
    facts=cap._inspect(scope,day,query,raw)
    # The capture's comparison dictionary contains seven fields only. Parse
    # the verified bytes, retaining the order and ordinal of the original list.
    rows=strict_loads(raw)["data"]["data"]["list"]
    projected=[]
    seen=set()
    for ordinal,row in enumerate(rows,1):
        identity=validate_product(row,scope[1],"USD")
        child,parent=identity.child,identity.parent
        require(parent in focus.PARENTS and child in focus.members(parent)
                and child not in seen and child in facts,"invalid_focus_projection_pair")
        seen.add(child)
        skus=list(identity.skus)
        require(all(isinstance(s,str) and s.strip() and "\x00" not in s for s in skus),
                "invalid_focus_projection_sku")
        labels={name:_text(row.get(name),[scope[2]]) for name in ("item_name","local_name")}
        labels.update(small_image_url=_image(row.get("small_image_url")),
                      _focus_row_sha256=digest(canonical(row)))
        fields={column:_value(row,source) for source,column in PRODUCT_FIELDS.items()}
        project_traffic(row,fields,labels)
        require(len(fields)==len(PRODUCT_FIELDS) and
                {field:fields[PRODUCT_FIELDS[field]] for field in cap.FIELDS}==facts[child],
                "focus_projection_difference")
        projected.append(dict(row_no=ordinal,child_asin=child,parent_asin=parent,
                              seller_skus=skus,raw_payload=labels,**fields))
    require(len(projected)==len(focus.CHILDREN)==28 and seen==focus.CHILDREN==set(facts),
            "incomplete_focus_projection")
    parity=inspect(projected)
    require(parity["status"]=="matched" and parity["fields"]==len(projected)*len(RATIOS),
            "focus_ratio_mismatch")
    return projected


def project(scope,day,query,raw):
    """Return one complete, verified 28-row projection or fail the whole batch."""
    try:
        return _project(scope,day,query,raw)
    except InvalidEvidence:
        raise
    except (ValueError,TypeError,KeyError,IndexError,ArithmeticError,AttributeError,RecursionError):
        raise InvalidEvidence("invalid_focus_projection") from None
