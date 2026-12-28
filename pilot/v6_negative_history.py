"""Read-only #53 keyword configuration evidence, independent of historical SP log fields."""
from __future__ import annotations

from collections import defaultdict
from datetime import timezone
import re

from lx_collect_routes import PATHS
from v6_metrics import InvalidEvidence, PT, instant


_ID = re.compile("[1-9][0-9]{0,30}")
_BULK = ("bulk_store", "bulk_campaign")
_MODES = ("negativeExact", "negativePhrase")


def _id(value):
    return str(value) if type(value) in (int, str) and _ID.fullmatch(str(value)) else None


def _validate(ctx, q):
    if (q.ad_type != "SP" or not all(_id(x) for x in (q.profile_id, q.campaign_id, q.ad_group_id))
            or q.store_id not in (None, ctx["store_id"]) or q.release_id not in (None, ctx["release_id"])):
        raise InvalidEvidence("invalid_negative_history_scope")


def select_snapshot(db, ctx, q):
    """Resolve the same full scope as /negatives, before seeing this page's object IDs."""
    _validate(ctx, q)
    from v6_ad_archive import _configuration, _negative_sources

    refs = _negative_sources(db, ctx, q, _configuration(db, ctx, q))
    chosen = [r for r in refs if r.endpoint == PATHS[53] and r.variant == "keyword"]
    if len(chosen) != 1:
        raise InvalidEvidence("invalid_negative_history_selection")
    return chosen[0]


def _utc(value):
    try:
        return instant(value).astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _status(ctx, ref):
    if ref is None:
        return "missing"
    if ref.endpoint != PATHS[53] or ref.variant != "keyword":
        return "unverified"
    if ref.state in ("empty", "conflict", "missing"):
        return ref.state
    at = _utc(ref.received_at)
    if (ref.state != "captured" or ref.source not in (*_BULK, "response", "extracted")
            or not ref.scope_id or not ref.batch_id or not at or at > instant(ctx["published"])):
        return "unverified"
    return None


# No read of bulk_page, negative_index or unsealed staging tables. This path needs the
# explicit JSON null for campaign negatives, not just a missing JSON key. Both sources
# use text identities so a large provider ID never passes through a floating-point type.
_BULK_ROWS = """
    SELECT n.batch_id,n.page_no,n.row_no,n.observed_at,n.profile_id,n.campaign_id,
           n.ad_group_id AS gid,n.target_id,n.raw_payload
    FROM v6.negative_snapshot n
    WHERE n.store_id=%s AND n.sid=%s AND n.batch_id=%s AND n.scope_id=%s
      AND n.target_type='keyword' AND n.received_at=%s AND n.verified_at<=%s
      AND n.per_campaign=%s"""
_ODS_ROWS = """
    SELECT b.batch_id,o.page_no,o.row_no,p.observed_at,
           o.raw_payload->>'profile_id' AS profile_id,o.raw_payload->>'campaign_id' AS campaign_id,
           o.raw_payload->>'ad_group_id' AS gid,o.raw_payload->>'target_id' AS target_id,o.raw_payload
    FROM v6.ods_record o JOIN v6.ods_response p USING(batch_id,page_no)
    JOIN v6.sys_batch b USING(batch_id)
    WHERE b.store_id=%s AND b.sid=%s AND b.batch_id=%s AND b.scope_id=%s
      AND b.scope#>>'{filters,target_type}'='keyword' AND b.received_at=%s AND b.verified_at<=%s
      AND b.source_kind=%s AND b.endpoint=%s AND b.state='captured' AND b.currency='USD'
      AND b.expected_rows=b.received_rows AND b.issues->'blocking'='[]'::jsonb"""
_CANDIDATES = """
    SELECT batch_id,page_no,row_no,observed_at,profile_id,campaign_id,gid,target_id,
           raw_payload->>'negative_text' AS name,raw_payload->>'negative_type' AS kind,
           raw_payload->>'negative_match_type' AS mode,raw_payload->>'state' AS state
    FROM scoped WHERE profile_id=%s AND campaign_id=%s
      AND ((gid=%s AND target_id=ANY(%s::text[]))
        OR (gid IS NULL AND raw_payload->'ad_group_id'='null'::jsonb AND target_id=ANY(%s::text[])))"""


def _lookup(db, ctx, q, ref, keys):
    args = [ctx["store_id"], ctx["sid"], ref.batch_id, ref.scope_id, ref.received_at, ctx["published"]]
    if ref.source in _BULK:
        source = _BULK_ROWS
        args.append(ref.source == "bulk_campaign")
    else:
        source = _ODS_ROWS
        args.extend([ref.source, PATHS[53]])
    args.extend([q.profile_id, q.campaign_id, q.ad_group_id,
                 sorted(key for level, key in keys if level == "group"),
                 sorted(key for level, key in keys if level == "campaign")])
    # One scoped expansion for the current timeline page. Do not pre-filter the name,
    # match type or state. Doing so could hide duplicate / contradictory candidates.
    sql = "WITH scoped AS NOT MATERIALIZED (" + source + ")" + _CANDIDATES
    result = defaultdict(list)
    for batch, page, ordinal, stamp, profile, campaign, gid, ident, name, kind, mode, state in db.execute(sql, args):
        key = ("campaign" if gid is None else "group", ident)
        if (batch != ref.batch_id or profile != q.profile_id or campaign != q.campaign_id
                or gid not in (None, q.ad_group_id) or key not in keys):
            raise InvalidEvidence("negative_history_query_scope_mismatch")
        result[key].append((page, ordinal, stamp, name, kind, mode, state))
    return result


def _evidence(row, event_at, ref, candidates):
    if not candidates:
        return {"status": "not_found"}
    if len(candidates) != 1:
        return {"status": "ambiguous"}
    page, ordinal, stamp, name, kind, mode, state = candidates[0]
    observed = _utc(stamp)
    if (kind != "negativeKeyword" or mode not in _MODES or not isinstance(name, str) or not name.strip()
            or not isinstance(state, str) or not state.strip()
            or type(page) is not int or page < 1 or type(ordinal) is not int or ordinal < 1
            or not observed or observed > _utc(ref.received_at)
            or ref.first_received_at and observed < instant(ref.first_received_at)):
        return {"status": "unverified"}
    detail = row.get("negative_details") or {}
    if not isinstance(detail, dict):
        return {"status": "unverified"}
    if name != row["object_name"] or detail.get("text") not in (None, name):
        return {"status": "name_mismatch"}
    if any(value and value != mode for value in (row.get("negative_match_type"), detail.get("match_type"))):
        return {"status": "conflict"}
    relation = "before" if observed < event_at else "after" if observed > event_at else "same"
    return dict(status="matched", match_type=mode, state=state, observed_at=observed.astimezone(PT).isoformat(),
                relative_to_event=relation, batch_id=ref.batch_id, page_no=page, row_no=ordinal)


def annotate(db, ctx, q, ref, items):
    """Only add configuration_evidence. Never infer an event's match type from a snapshot."""
    if q.ad_type != "SP":
        return
    _validate(ctx, q)
    unavailable = _status(ctx, ref)
    requested = defaultdict(list)
    for row in items:
        if row.get("object_type") != "NEGATIVE_KEYWORD":
            continue
        level, obj = row.get("level"), _id(row.get("object_id"))
        name, at = row.get("object_name"), _utc(row.get("occurred_at"))
        if level not in ("campaign", "group") or not obj or not isinstance(name, str) or not name.strip() or not at:
            row["configuration_evidence"] = {"status": "invalid"}
        elif unavailable:
            row["configuration_evidence"] = {"status": unavailable}
        else:
            requested[level, obj].append((row, at))
    if requested:
        candidates = _lookup(db, ctx, q, ref, requested)
        for key, events in requested.items():
            for row, at in events:
                row["configuration_evidence"] = _evidence(row, at, ref, candidates.get(key))
