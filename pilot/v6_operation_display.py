"""Operator projections for immutable, authorized SP operation evidence."""
from decimal import Decimal, localcontext
import re


_RATE = re.compile(r"([+-]?[0-9]{1,24}(?:\.[0-9]{1,18})?)(%?)")
_STATES = frozenset(("ENABLED", "PAUSED", "ARCHIVED", "DELETED"))
STATE_FILTER = """d.field_changed='STATUS' AND d.context_note='changed'
    AND upper(d.before_value) IN ('ENABLED','PAUSED','ARCHIVED','DELETED')
    AND upper(d.after_value) IN ('ENABLED','PAUSED','ARCHIVED','DELETED')
    AND upper(d.before_value)<>upper(d.after_value)"""


def state_change(before, after):
    left, right = (str(v).upper() for v in (before, after))
    return left in _STATES and right in _STATES and left != right


def placement_delta(before, after):
    """Compare the original units. A single value gives no adjustment."""
    a, b = (_RATE.fullmatch(v) if isinstance(v, str) else None for v in (before, after))
    if not a or not b or a[2] != b[2]:
        return None
    with localcontext() as ctx:
        ctx.prec = 48
        return Decimal(b[1]) - Decimal(a[1])


def attach_removal_evidence(row, before, after):
    """Use the same log's pre-removal fields only. Never join a later configuration."""
    if row.get("action_type")!="NEGATIVE_REMOVE" or row.get("negative_match_type"):
        return row
    def matches(values):
        return {x["value"] for x in (values or []) if isinstance(x,dict)
                and x.get("code") in {"MATCH_TYPE","NEGATIVE_MATCH_TYPE"}
                and isinstance(x.get("value"),str) and x["value"].strip()}
    old = matches(before)
    if len(old)==1 and not matches(after):
        match = next(iter(old))
        row = dict(row,negative_match_type=match,
                   negative_details={**(row.get("negative_details") or {}),
                                     "match_type":match,"match_source":"operate_before"})
    return row


def field_row(row):
    """The source drill-down still returns both physical events."""
    field = row.get("field_changed") or ""
    before, after = row.get("before_value"), row.get("after_value")
    if field.startswith("PLACEMENT_"):
        row["delta"] = placement_delta(before, after)
        if row["delta"] is None:
            row["action_label"] = "广告位记录"
    elif field == "STATUS" and row.get("action_type") == "STATE_TOGGLE" and not state_change(before, after):
        row["action_label"] = "状态记录"
    elif (field == "NAME" and row.get("object_type") == "CAMPAIGN"
          and row.get("context_note") == "changed" and before and after and before != after):
        row["action_label"] = "名称修改"
    return row


def presentation(total, pairs, release):
    """Keep chronological receipts untouched; fold only after verifying the whole ledger."""
    folded = [dict(pair, release_id=release, is_dedup_folded=True, raw_log_count=2,
                   label="含 2 条领星原始日志") for _, _, pair in pairs]
    return dict(bid_folds=folded, display_event_count=total-len(folded))
