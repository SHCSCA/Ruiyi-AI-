"""Bound, in-query SP group rows for the existing customer-term SQL.

The caller selects authorized day/group keys, checks the original pages and
assigns a synthetic day ID disjoint from the selected account captures. This
module never adds an account batch, alters a term identity or copies a receipt.
"""
from decimal import Decimal
import re

from v6_metrics import InvalidEvidence
from v6_release import require
from v6_store import canonical
from v6_term_seal import _ITEM


# v6_term_seal._ITEM orders sales before orders; the physical term_item table
# does not. Both UNION arms must name every column in the same explicit order.
_TYPES=(
    ("store_id","text"),("capture_id","text"),("page_no","integer"),("row_no","integer"),
    ("ad_type","text"),("campaign_id","text"),("campaign_name","text"),
    ("group_id","text"),("group_name","text"),("query_raw","text"),
    ("target_type","text"),("target_text","text"),("match_type","text"),("target_id","text"),
    ("impressions","bigint"),("clicks","bigint"),("cost","numeric"),("sales","numeric"),
    ("orders","bigint"),("units","bigint"),("cpc","numeric"),("acos","numeric"),("roas","numeric"),
)
_COLUMNS=tuple(k for k,_ in _TYPES)
if ",".join(_COLUMNS)!=_ITEM:
    raise RuntimeError("group_word_column_mismatch")
_SPEC=", ".join(f"{k} {t}" for k,t in _TYPES)
_PROJECT=", ".join(_COLUMNS)
_TABLE=re.compile(r"\b(FROM|JOIN)\s+(lx_source\.term_item)\b",re.IGNORECASE)
_HASH=re.compile(r"[0-9a-f]{64}")
_ID=re.compile(r"[1-9][0-9]{0,30}")
_BIND="group_word_rows"
_SCOPE="store_id=%(store)s AND capture_id=ANY(%(ids)s::text[])"
_UNION=f"""(
    SELECT {_PROJECT} FROM lx_source.term_item WHERE {_SCOPE}
    UNION ALL
    SELECT {_PROJECT} FROM jsonb_to_recordset(%({_BIND})s::jsonb) AS extra({_SPEC})
    WHERE {_SCOPE}
)"""
_TARGET=f"jsonb_to_recordset(%s::jsonb) AS extra({_SPEC})"


def _payload(rows):
    records=[]
    seen=set()
    for row in rows:
        require(isinstance(row,(tuple,list)) and len(row)==len(_COLUMNS),"invalid_group_word_row")
        record=dict(zip(_COLUMNS,row,strict=True))
        for name,kind in _TYPES:
            value=record[name]
            if value is None:
                continue
            if kind=="text":
                valid=isinstance(value,str) and "\x00" not in value
            elif kind=="numeric":
                valid=type(value) is Decimal and value.is_finite()
            else:
                valid=type(value) is int and 0<=value<(2**31 if kind=="integer" else 2**63)
            require(valid,"invalid_group_word_type")
        require(record["store_id"] and _HASH.fullmatch(record["capture_id"] or "")
                and record["ad_type"]=="SP" and _ID.fullmatch(record["campaign_id"] or "")
                and _ID.fullmatch(record["group_id"] or "") and (record["query_raw"] or "").strip()
                and record["target_type"] in ("keyword","target")
                and (record["page_no"] or 0)>0 and (record["row_no"] or 0)>1,
                "invalid_group_word_row")
        # Page and ordinal are local to each exact group query. Distinct
        # groups in the same synthetic day capture can both have row 1/2.
        key=tuple(record[k] for k in ("store_id","capture_id","campaign_id","group_id","page_no","row_no"))
        require(key not in seen,"duplicate_group_word_position")
        seen.add(key)
        records.append(record)
    # canonical encodes Decimal as JSON numbers, never as binary floats.
    return canonical(records)


def overlay(sql,rows,*,target=False):
    """Return SQL and extra bind values for a trusted internal term statement.

    Normal callers merge the mapping with their existing parameters. The
    positional target lookup prepends its one parameter to the original tuple.
    Existing COLLATE "C", filters, rollups, sort and pagination stay in place.
    """
    if not rows:
        return sql,() if target else {}
    require(isinstance(sql,str) and isinstance(rows,(list,tuple)) and type(target) is bool,
            "invalid_group_word_query")
    refs=list(_TABLE.finditer(sql))
    require(len(refs)==1 and sql.lower().count("lx_source.term_item")==1,"invalid_group_word_query")
    match=refs[0]
    start,end=match.span(2)
    if target:
        require(match[1].upper()=="FROM" and re.match(r"\s+WHERE\b",sql[end:],re.IGNORECASE)
                and "%s" not in sql[:start] and "%(" not in sql,"invalid_group_word_query")
    else:
        require("%(ids)s" in sql and "%(store)s" in sql and f"%({_BIND})s" not in sql
                and re.match(r"\s+(?:AS\s+)?i\b",sql[end:],re.IGNORECASE),"invalid_group_word_query")
    try:
        payload=_payload(rows)
    except InvalidEvidence:
        raise
    except (TypeError,ValueError,ArithmeticError,RecursionError):
        raise InvalidEvidence("invalid_group_word_row") from None
    return sql[:start]+(_TARGET if target else _UNION)+sql[end:],((payload,) if target else {_BIND:payload})
