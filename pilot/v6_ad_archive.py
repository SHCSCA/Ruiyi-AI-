"""Read-only SB/SD projections, snapshot evidence and collection gaps for the PG application."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, timezone

from lx_collect_routes import Job, PATHS
import v6_ad_routes as ad
from v6_ad_facts import _action, _changes, _pacific
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import days
from v6_store import canonical, digest, scope_of

ID = {v: k for k, v in PATHS.items()}
REPORT = {"SB": {ad.PRODUCT: 13, ad.PLACEMENT: 12, ad.QUERY: 15}, "SD": {ad.PRODUCT: 20}}
# Secondary source inventories are verified at receipt grain. They never enter the performance sum.
ARCHIVE_ONLY = {"SP": (3, 5, 7, 8, 9), "SB": (11, 14, 16, 17), "SD": (19, 21, 22, 23, 24)}
NEGATIVE = {"SP": (53,), "SB": (58, 59), "SD": (64,)}
CAMPAIGN = {"SP": 48, "SB": 54, "SD": 60}
GROUP = {"SP": 49, "SB": 55, "SD": 61}
ROOTS = ("campaign_id", "ad_group_id")
KEYS = {12: ("campaign_id", "placement_type", "creative_type"), 13: ROOTS, 20: ROOTS,
        15: (*ROOTS, "target_id", "match_type", "query")}
SD_FIELDS = {c for c in ad.COLUMNS if not c.startswith("same_units")}
VARIANTS = {1: ad.VARIANTS[ad.LOG], 15: ("keyword", "target"), 53: ("keyword", "target")}


def _scope(i, variant, day, ctx, q):
    job = Job(i, ctx["sid"], str(day), q.profile_id,
              sponsored_type=q.ad_type.lower() if i == 1 else "",
              operate_type=variant if i == 1 else "", target_type=variant if i == 15 else "")
    return scope_of(job.path, job.filters)


def _payload_guard(i, q):
    """Safe static expressions. Every row must have the source profile, day and source-grain identity."""
    if i == 1:
        guard = """a->>'sponsored_type'=lower(p.channel)
                   AND (a->>'operate_type'=p.variant OR
                        (p.channel='SB' AND p.variant='campaigns' AND a->>'operate_type'='sbCampaigns'))
                   AND left(a->>'operate_time',10)=p.day
                   AND jsonb_typeof(a->'operate_before')='array' AND jsonb_typeof(a->'operate_after')='array'
                   AND a->>'campaign_id' IS NOT NULL AND a->>'object_id' IS NOT NULL"""
        return "profile_id", guard, "true"
    if i == 2:
        return "profileId", "left(a->>'actionAt',10)=p.day", "true"
    if i in (7,8) and q.ad_type=="SP":
        # One source row per group and target. A second matching keyword in
        # another ad group is a separate observation, even with the same text.
        field="keyword_id" if i==7 else "target_id"
        key=("profile_id","campaign_id","ad_group_id",field)
        guard=["a->>'report_date'=p.day"]
        guard.extend(f"jsonb_typeof(a->'{k}')='number' AND a->>'{k}' ~ '^[1-9][0-9]{{0,30}}$'" for k in key)
        for k in ("impressions","clicks","orders","units","cost","sales"):
            pattern="^[0-9]+([.][0-9]+)?$" if k in ("sales","cost") else "^[0-9]+([.]0+)?$"
            guard.append(f"jsonb_typeof(a->'{k}')='number' AND a->>'{k}' ~ '{pattern}'")
        return ("profile_id"," AND ".join(guard),
                f"count(DISTINCT (a->>'campaign_id',a->>'ad_group_id',a->>'{field}'))=count(*)")
    if i==41 and q.ad_type=="SB":
        # Brand allocation rows can include fractional orders and clicks.
        # Retain provider amounts and never multiply by percent a second time.
        guard=["a->>'report_date'=p.day","a->>'asin' ~ '^[A-Z0-9]{10}$'",
               "a->>'campaign_id' ~ '^[1-9][0-9]{0,30}$'","a->>'ad_group_id' ~ '^[1-9][0-9]{0,30}$'",
               "a->>'divide_asin_md5' ~ '^[a-fA-F0-9]{32}$'",
               "jsonb_typeof(a->'sku')='string'","nullif(btrim(a->>'sku'),'') IS NOT NULL",
               "a->>'percent' ~ '^(0([.][0-9]+)?|1([.]0+)?)$'"]
        guard.extend(f"jsonb_typeof(a->'{field}')='number'" for field in
                     ("profile_id","campaign_id","ad_group_id","spends","sales","orders","percent"))
        guard.extend(f"a->>'{field}' ~ '^[0-9]+([.][0-9]+)?$'" for field in
                     ("spends","sales","orders","percent"))
        return ("profile_id"," AND ".join(guard),
                "count(DISTINCT lower(a->>'divide_asin_md5'))=count(*) AND "
                "count(DISTINCT (a->>'campaign_id',a->>'ad_group_id',a->>'asin',a->>'sku'))=count(*)")
    if i==21 and q.ad_type=="SD":
        guard=["a->>'report_date'=p.day","a->>'asin' ~ '^[A-Z0-9]{10}$'",
               "nullif(btrim(a->>'sku'),'') IS NOT NULL","a->>'tactic' IN ('T00020','T00030')"]
        guard.extend(f"jsonb_typeof(a->'{k}')='number' AND a->>'{k}' ~ '^[1-9][0-9]{{0,30}}$'"
                     for k in ("profile_id","campaign_id","ad_group_id","ad_id"))
        for k in ("cost","orders","sales","units","impressions","clicks","view_impressions"):
            pattern="^[0-9]+([.][0-9]+)?$" if k in ("sales","cost") else "^[0-9]+([.]0+)?$"
            guard.append(f"jsonb_typeof(a->'{k}')='number' AND a->>'{k}' ~ '{pattern}'")
        return ("profile_id"," AND ".join(guard),
                "count(DISTINCT (a->>'campaign_id',a->>'ad_group_id',a->>'ad_id'))=count(*)")
    if i==16 and q.ad_type=="SB":
        # Purchase evidence may contain explicit null attribution IDs. A missing
        # field is not a null. Never use these records as campaign associations.
        guard="""a->>'report_date'=p.day AND a->>'asin' ~ '^[A-Z0-9]{10}$'
                 AND jsonb_typeof(a->'attribution_type')='string'
                 AND length(btrim(a->>'attribution_type'))>0
                 AND (a->'campaign_id'='null'::jsonb OR
                      (jsonb_typeof(a->'campaign_id')='number' AND a->>'campaign_id' ~ '^[1-9][0-9]{0,30}$'))
                 AND (a->'ad_group_id'='null'::jsonb OR
                      (jsonb_typeof(a->'ad_group_id')='number' AND a->>'ad_group_id' ~ '^[1-9][0-9]{0,30}$'))"""
        return ("profile_id",guard,
                "count(DISTINCT (a->>'campaign_id',a->>'ad_group_id',a->>'asin',a->>'attribution_type'))=count(*)")
    if i in ARCHIVE_ONLY[q.ad_type]:
        return ("profile_id", "a->>'report_date'=p.day AND nullif(a->>'campaign_id','') IS NOT NULL",
                "count(DISTINCT a)=count(*)")
    keys = KEYS[i]
    key = ",".join(f"a->>'{field}'" for field in keys)
    guard = ["a->>'report_date'=p.day"]
    guard.extend(f"a->>'{k}' IS NOT NULL" for k in keys)
    guard.extend(f"nullif(a->>'{k}','') IS NOT NULL" for k in keys if k != "match_type")
    if i == 15:
        guard.append("(a->>'target_type' IS NULL OR a->>'target_type'=p.variant)")
    metrics = SD_FIELDS if i == 20 else set(ad.BASE + ad.STEMS)
    for k in sorted(metrics):
        # PG numeric accepts NaN and Infinity. Reject these before any ratio is computed.
        pattern = r"^[+-]?[0-9]+([.][0-9]+)?$" if "sales" in k or k == "cost" else r"^[+-]?[0-9]+$"
        expr = f"a->>'{k}' ~ '{pattern}'"
        if k not in ad.BASE:
            expr = f"(a->>'{k}' IS NULL OR {expr})"
        guard.append(expr)
    return "profile_id", " AND ".join(guard), f"count(DISTINCT ({key}))=count(*)"


def _verify(db, q, i, selected):
    if not selected:
        return {}
    account, guard, unique = _payload_guard(i, q)
    selected_rows = [dict(bid=r.batch_id, variant=r.variant, day=str(r.day), channel=q.ad_type)
                     for r in selected]
    sql = f"""
        WITH picked AS (SELECT * FROM jsonb_to_recordset(%s::jsonb)
            p(bid text,variant text,day text,channel text)),
        origin AS (SELECT p.*, o.raw_payload AS a FROM picked p
                   JOIN v6.ods_record o ON o.batch_id=p.bid)
        SELECT p.bid, count(*), bool_and(coalesce(a->>'{account}'=%s AND ({guard}),false)),
               {unique}
        FROM origin p GROUP BY p.bid"""
    return {bid: (n, valid and no_duplicates)
            for bid, n, valid, no_duplicates in db.execute(sql, (canonical(selected_rows), q.profile_id))}


def daily(db, ctx, q, ids):
    """One full-store source per requested PT date, role and account. No legacy lookup."""
    slots = {(d, PATHS[i], v): [] for d in days(q.start, q.end)
             for i in ids for v in VARIANTS.get(i, ("",))}
    rows = db.execute("""
        SELECT batch_id,endpoint,scope_id,scope,sid,currency,contract_version,received_at,source_kind,
               state,(verified_at IS NOT NULL AND verified_at>=received_at),expected_rows,received_rows,page_count,
               (issues->'blocking' IS DISTINCT FROM '[]'::jsonb OR
                 (endpoint='/pb/openapi/newad/sdProductAdReports' AND state='captured'
                  AND issues->>'sd_schema' IS DISTINCT FROM 'sd-product/1')),first_day
        FROM v6.sys_batch WHERE store_id=%s AND sid=%s AND endpoint=ANY(%s::text[])
          AND first_day=last_day AND first_day BETWEEN %s AND %s
          AND received_at<=%s AND verified_at<=%s""",
        (ctx["store_id"], ctx["sid"], [PATHS[i] for i in ids], q.start, q.end, ctx["published"], ctx["published"]))
    for row in rows:
        b = ad.Candidate(*row[:-1])
        i = ID[b.endpoint]
        if b.profile is not None and b.profile != q.profile_id:
            continue
        if i == 1 and b.filters.get("sponsored_type") != q.ad_type.lower():
            continue
        role = b.filters.get("operate_type") if i == 1 else b.filters.get("target_type", "") if i == 15 else ""
        key = (row[-1], b.endpoint, role)
        if key in slots:
            slots[key].append(b)
    refs, selected = [], {}
    for key, candidates in slots.items():
        if not candidates:
            refs.append(ad.Batch(*key))
            continue
        candidates.sort(key=ad.Candidate.rank, reverse=True)
        b = candidates[0]
        day, path, variant = key
        expected = _scope(ID[path], variant, day, ctx, q)
        if "profile_id" in b.scope:
            expected["profile_id"] = q.profile_id
        item = ad.Batch(*key, b.state, b.batch_id, b.scope_id, b.received_at, b.version, b.source, rows=b.received)
        if len(candidates) > 1 and candidates[1].rank() == b.rank():
            item = replace(item, state="conflict", reason="ambiguous_latest_batch")
        elif b.scope != expected or b.scope_id != digest(canonical(expected)):
            item = replace(item, state="conflict", reason="incompatible_request_scope")
        elif (b.sid != ctx["sid"] or b.currency != "USD" or b.source not in ("response", "extracted")
              or b.expected != b.received or b.blocking or not b.verified or b.pages < 1
              or b.state not in ad.OK or (b.state == "empty") != (b.received == 0)):
            item = replace(item, state="conflict", reason="incomplete_or_blocked_batch")
        elif not b.profile and b.state == "empty":
            item = replace(item, state="missing", reason="empty_profile_unproven")
        else:
            selected[b.batch_id] = b
        refs.append(item)
    if not selected:
        return refs
    pages = defaultdict(list)
    for bid, page, request, total, n, observed, count, last in db.execute("""
          SELECT p.batch_id,p.page_no,p.request,p.total,p.row_count,p.observed_at,
                 count(o.row_no),coalesce(max(o.row_no),0)
          FROM v6.ods_response p LEFT JOIN v6.ods_record o USING(batch_id,page_no)
          WHERE p.batch_id=ANY(%s::text[]) GROUP BY p.batch_id,p.page_no ORDER BY p.batch_id,p.page_no""",
          (list(selected),)):
        if count == n == last:
            pages[bid].append((page, request, total, n, observed))
    checked = {}
    for i in ids:
        checked.update(_verify(db, q, i, [r for r in refs if r.state == "captured" and r.endpoint == PATHS[i]]))
    for n, r in enumerate(refs):
        if r.state in ad.OK:
            if not ad._pages_ok(selected[r.batch_id], r.day, r.day, pages[r.batch_id]):
                refs[n] = replace(r, state="conflict", reason="incomplete_pages")
            elif r.state == "captured" and checked.get(r.batch_id) != (r.rows, True):
                refs[n] = replace(r, state="conflict", reason="source_identity_or_scope_mismatch")
            else:
                refs[n] = ad._day_evidence(r, ctx["published"], min(page[-1] for page in pages[r.batch_id]))
    return refs


def _picked(refs, i):
    return canonical([dict(bid=r.batch_id, day=str(r.day), variant=r.variant) for r in refs
                      if r.endpoint == PATHS[i] and r.state == "captured"])


def _origin():
    return """WITH picked AS (SELECT * FROM jsonb_to_recordset(%s::jsonb)
             p(bid text,day date,variant text)),
        origin AS (SELECT p.*,o.page_no,o.row_no,o.raw_payload AS a FROM picked p
                   JOIN v6.ods_record o ON o.batch_id=p.bid)"""


def report_facts(q, refs, endpoint, query=None, target_type=None, target_id=None, search=""):
    i = REPORT[q.ad_type][endpoint]
    args = [_picked(refs, i), q.profile_id]
    where = ["a->>'profile_id'=%s", "a->>'report_date'=day::text"]
    for name, value in (("campaign_id", q.campaign_id), ("ad_group_id", q.ad_group_id if i != 12 else None),
                        ("query", query), ("target_id", target_id)):
        if value is not None:
            where.append(f"""(a->>'{name}') COLLATE "C"=%s""")
            args.append(value)
    if target_type:
        where.append("variant=%s")
        args.append(target_type)
    if search:
        where.append("strpos(lower(a->>'query'),lower(%s))>0")
        args.append(search)
    fields = SD_FIELDS if i == 20 else set(ad.BASE + ad.STEMS)
    metrics = ",".join(f"(a->>'{c}')::numeric AS {c}" if c in fields else f"NULL::numeric AS {c}"
                       for c in ad.COLUMNS)
    extra = ""
    if i == 12:
        extra = """a->>'placement_type' AS placement_code,a->>'creative_type' AS creative_type,
                   NULL::text AS bidding_strategy,NULL::numeric AS bid_adjustment_pct,"""
    elif i == 15:
        extra = """a->>'query' AS query_raw,variant AS target_type,a->>'target_id' AS target_id,
                   a->>'target_text' AS target_text,a->>'match_type' AS match_type,"""
    return _origin() + f""", facts AS (
        SELECT day AS report_date,bid AS batch_id,a->>'campaign_id' AS campaign_id,
               a->>'ad_group_id' AS ad_group_id,NULL::text AS ad_id,{extra}{metrics}
        FROM origin WHERE {' AND '.join(where)})""", args


def _event_rows(row, q):
    """Flatten only observed changes, retaining the source identity and operation enum."""
    a = row["a"]
    when = _pacific(a["operate_time"])
    stamp = row.get("observed_at")
    if (not stamp or stamp.utcoffset() is None or when.date() != row["day"]
            or not when.astimezone(timezone.utc) <= stamp.astimezone(timezone.utc)
                   <= row["received_at"].astimezone(timezone.utc)):
        raise InvalidEvidence("invalid_operation_time")
    level = ad.LEVELS[row["variant"]]
    if not all(isinstance(x, dict) and isinstance(x.get("code"), str)
               and (x["value"] is None or isinstance(x["value"], str))
               for x in (*a["operate_before"], *a["operate_after"])):
        raise InvalidEvidence("unverified_operation_value")
    source = a.get("function_name")
    origin = {"TimingTactics": "DAYPARTING", "WebPage": "MANUAL"}.get(source, "API_LOG")
    negative = level in {"NEGATIVE_KEYWORD", "NEGATIVE_TARGET"}
    match, negative_details = None, None
    if negative:
        values = {x["value"] for x in a["operate_after"]
                  if x["code"] in {"NEGATIVE_MATCH_TYPE", "MATCH_TYPE"} and x["value"]}
        match = next(iter(values)) if len(values) == 1 else None
        negative_details = dict(text=a.get("object_name"), match_type=match,
                                match_source="operate_after" if match else None)
    batch = row["bid"]
    scope = ("group" if level != "CAMPAIGN" and
             (str(a.get("ad_group_id")) == q.ad_group_id or level == "AD_GROUP") else "campaign")
    for seq, (note, key, old, new) in enumerate(_changes(a), 1):
        if note != "unchanged":
            event = dict(day=row["day"], batch_id=batch, occurred_at=when,
                       event_id=f"{batch}:{row['page_no']}:{row['row_no']}:{seq}", level=scope,
                       object_id=str(a["object_id"]), object_type=level, object_name=a.get("object_name"),
                       operate_type=a["operate_type"], execution_source=origin, function_name=source,
                       action_type=_action(note, key, new, negative, origin == "DAYPARTING"),
                       field_changed=key, before_value=old, after_value=new, context_note=note,
                       negative_match_type=match, negative_details=negative_details)
            yield ad.attach_removal_evidence(event,a["operate_before"],a["operate_after"])


def _timeline(db, q, refs, page, size, include_campaign, action_type=None, object_type=None):
    # Parse only operations of the requested group and its shared campaign in this snapshot.
    sql = _origin() + """
        SELECT o.bid,o.day,o.variant,o.page_no,o.row_no,o.a,p.observed_at FROM origin o
        JOIN v6.ods_response p ON p.batch_id=o.bid AND p.page_no=o.page_no
        WHERE a->>'profile_id'=%s AND a->>'campaign_id'=%s
          AND (a->>'ad_group_id'=%s OR
              (coalesce(a->>'ad_group_id','')='' AND
               ((variant='adGroups' AND a->>'object_id'=%s)
                OR (%s AND (variant='campaigns' OR
                    (variant IN ('negativeKeywords','negativeTargets') AND a->'ad_group_id'='null'::jsonb))))))
        ORDER BY o.day DESC,o.bid,o.page_no,o.row_no"""
    args = (_picked(refs, 1), q.profile_id, q.campaign_id, q.ad_group_id, q.ad_group_id, include_campaign)
    observed = {r.batch_id: r.received_at for r in refs}
    events = []
    for bid, day, variant, no, n, raw, stamp in db.execute(sql, args):
        row = dict(bid=bid, day=day, variant=variant, page_no=no, row_no=n, a=raw,
                   observed_at=stamp, received_at=observed[bid])
        try:
            events.extend(e for e in _event_rows(row, q)
                          if (not action_type or e["action_type"] == action_type)
                          and (not object_type or e["object_type"] == object_type))
        except (ValueError, KeyError, TypeError) as exc:
            raise InvalidEvidence("unverified_ad_operation") from exc
    def identity(item):
        # The repeated 01:00 hour in November has two distinct absolute instants.
        keys = ("level", "object_type", "object_id", "action_type", "field_changed",
                "before_value", "after_value", "context_note")
        return (item["occurred_at"].astimezone(timezone.utc), *(item[key] for key in keys))
    counts = Counter(identity(e) for e in events)
    events.sort(key=lambda e: e["event_id"])
    events.sort(key=lambda e: e["occurred_at"].timestamp(), reverse=True)
    items = events[(page - 1) * size:page * size]
    for e in items:
        e["possible_duplicate"] = counts[identity(e)] > 1
    return dict(items=items, total=len(events), page=page, page_size=size, has_more=page * size < len(events))


def _configuration(db, ctx, q):
    """Use the same validated configuration snapshot as the campaign/group directories."""
    from v6_campaigns import Options, snapshots
    return snapshots(db, ctx, Options(profile_id=q.profile_id, ad_type=q.ad_type))


def _as_ref(q, i, variant, source):
    if source is None:
        return ad.Batch(q.end, PATHS[i], variant)
    day = source.received_at.astimezone(PT).date()
    state = source.state if source.state in ad.OK else "conflict"
    reason = None if state in ad.OK else "incomplete_snapshot"
    if i == 53 and source.state == "conflict":
        reason = "ambiguous_negative_snapshot"
    return ad.Batch(day, PATHS[i], variant, state, source.batch, digest(canonical(source.scope)),
                    source.received_at, source.version, source.source,
                    reason=reason, rows=source.rows, first_received_at=source.first_received_at)


def _prefer_negative(previous, candidate):
    """Compare complete #53 scopes before looking at individual negatives or filters."""
    variant, bid, scope, state, count, received, *timestamps, campaign = candidate
    first = timestamps[0] if timestamps else received
    source = "bulk_campaign" if campaign is not None else "bulk_store"
    incoming = ad.Batch(received.astimezone(PT).date(), PATHS[53], variant,
                        "captured" if state == "checked" else "empty", bid, scope, received,
                        source=source, rows=count, first_received_at=first)
    if previous and previous.received_at:
        prior = previous.first_received_at or previous.received_at
        if prior > received:
            return previous
        if first <= previous.received_at:
            # Keep the maximum observed end for comparison with a later recapture.
            # A tie needs a stable evidence ID across directory and detail scans.
            # Neither conflicting snapshot can contribute business rows.
            latest = max((previous, incoming), key=lambda r: (r.received_at, r.batch_id))
            return replace(latest, state="conflict", reason="ambiguous_negative_snapshot")
    return incoming


def _negative_sources(db, ctx, q, snapshots):
    refs = {(i, v): _as_ref(q, i, v, snapshots.get((q.profile_id, i, v)))
            for i in NEGATIVE[q.ad_type] for v in VARIANTS.get(i, ("",))}
    if q.ad_type != "SP":
        return list(refs.values())
    from v6_focus_negative_snapshot import merge
    installed = db.execute("""
        SELECT to_regclass('v6.negative_coverage') IS NOT NULL
           AND to_regclass('v6.negative_snapshot') IS NOT NULL""").fetchone()[0]
    if not installed:
        return merge(db,ctx,q,list(refs.values()))
    # Select coverage first. If the latest applicable snapshot has no match,
    # querying row data first would silently resurrect obsolete negatives.
    rows = db.execute("""
        SELECT target_type,batch_id,scope_id,state,received_rows,received_at,first_received_at,campaign_id
        FROM v6.negative_coverage
        WHERE store_id=%s AND sid=%s AND profile_id=%s
          AND (campaign_id IS NULL OR campaign_id=%s)
          AND state IN ('checked','empty') AND received_at<=%s AND verified_at<=%s
        ORDER BY campaign_id NULLS FIRST,received_at DESC,batch_id""",
        (ctx["store_id"], ctx["sid"], q.profile_id, q.campaign_id, ctx["published"], ctx["published"]))
    for row in rows:
        key = (53, row[0])
        if key in refs:
            refs[key] = _prefer_negative(refs[key], row)
    return merge(db,ctx,q,list(refs.values()))


def _negative_query(ctx, q, refs, include_campaign, search):
    selects, args = [], []
    for r in refs:
        if r.state != "captured":
            continue
        i = ID[r.endpoint]
        if r.source in {"bulk_campaign", "bulk_store"}:
            selects.append("""SELECT batch_id,page_no,row_no,observed_at,ad_group_id AS gid,
                     target_id AS object_id,negative_text AS text,negative_match_type AS match_type,
                     negative_type,state
                FROM v6.negative_snapshot
                WHERE batch_id=%s AND scope_id=%s AND target_type=%s AND store_id=%s AND sid=%s
                  AND profile_id=%s AND campaign_id=%s AND received_at<=%s AND verified_at<=%s
                  AND (ad_group_id=%s OR (%s AND ad_group_id IS NULL))""")
            args.extend([r.batch_id, r.scope_id, r.variant, ctx["store_id"], ctx["sid"], q.profile_id,
                         q.campaign_id, ctx["published"], ctx["published"], q.ad_group_id, include_campaign])
        else:
            fields = {
                53: ("target_id", "negative_text", "negative_match_type", "raw_payload->>'negative_type'"),
                58: ("keyword_id", "keyword_text", "match_type", "'keyword'::text"),
                59: ("target_id", "expression", None, "'target'::text"),
                64: ("target_id", "expression", None, "'target'::text"),
            }
            key, text, match, kind = fields[i]
            match_expression = f"raw_payload->>'{match}'" if match else "NULL::text"
            selects.append(f"""SELECT o.batch_id,o.page_no,o.row_no,p.observed_at,
                         raw_payload->>'ad_group_id' AS gid,raw_payload->>'{key}' AS object_id,
                         raw_payload->>'{text}' AS text,{match_expression} AS match_type,
                         {kind} AS negative_type,raw_payload->>'state' AS state
                    FROM v6.ods_record o JOIN v6.ods_response p USING(batch_id,page_no)
                    WHERE o.batch_id=%s AND raw_payload->>'profile_id'=%s AND raw_payload->>'campaign_id'=%s
                      AND (raw_payload->>'ad_group_id'=%s OR (%s AND raw_payload->'ad_group_id'='null'::jsonb))""")
            args.extend([r.batch_id, q.profile_id, q.campaign_id, q.ad_group_id, include_campaign])
    if not selects:
        return None, []
    sql = "WITH src AS (" + " UNION ALL ".join(selects) + """), result AS (
        SELECT CASE WHEN gid IS NULL THEN 'campaign' ELSE 'group' END AS level,
               batch_id,page_no,row_no,observed_at,object_id,text,match_type,negative_type,state
        FROM src"""
    conditions = []
    if ad.focus.active() and q.ad_type == "SP":
        # Scope even the count and search to the actual page observation.
        # A legacy header alone cannot prove the time of every source row.
        conditions.append("observed_at>=%s AND observed_at<%s")
        args.extend([bounds(q.start)[0], bounds(q.end)[1]])
    if search:
        conditions.append("strpos(lower(text),lower(%s))>0")
        args.append(search)
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    return sql + ")", args


def _negatives(db, ctx, q, page, size, filters):
    refs = _negative_sources(db, ctx, q, _configuration(db, ctx, q))
    # Keep all selected batches and query filters in the original evidence
    # lock. Scope the public status, rows and page count before reading data.
    head = ad._headers(ctx, q, refs, "negatives", dict(size=size, **filters))
    restricted = ad.focus.active() and q.ad_type == "SP"
    if restricted:
        refs = [ad._negative_in_period(ctx, q, ref) for ref in refs]
        head["status"] = ad._status(refs)
        head["evidence"] = [ref.evidence() for ref in refs]
    for e in head["evidence"]:
        e["snapshot_date"] = e.pop("day") if e["received_at"] else None
        e.pop("day", None)
    head["coverage"] = [dict(basis="snapshot", available=sum(b.state in ad.OK for b in refs),
                             required=len(refs), status=ad._status(refs))]
    sql, args = _negative_query(ctx, q, refs, **filters)
    body = (ad._paged(db, sql, args, "level,object_id,batch_id,page_no,row_no", page, size)
            if sql else dict(items=[], page=page, page_size=size, total=0, has_more=False))
    if restricted:
        available = {r.batch_id:r for r in refs if r.state == "captured"}
        for item in body["items"]:
            ref = available.get(item.get("batch_id"))
            if (not ref or not ad._negative_page_allowed(q, ref, item.get("observed_at"))
                    or item.get("level") != "group" and not (filters["include_campaign"] and item.get("level") == "campaign")):
                raise InvalidEvidence("invalid_negative_snapshot_scope")
    return {**head, **body, "basis": "snapshot_at_release", "historical_match_inference": False}


def _strategy(db, q, snapshots):
    from v6_campaigns import _configuration as describe, _inside
    if not q.campaign_id:
        return None
    result = {}
    for i, level in ((CAMPAIGN[q.ad_type], "campaign"), (GROUP[q.ad_type], "group")):
        source = snapshots.get((q.profile_id, i, ""))
        if not source or source.state != "captured" or level == "group" and not q.ad_group_id:
            continue
        where = ""
        args = [source.batch, q.profile_id, q.campaign_id]
        if level == "group":
            where = "AND raw_payload->>'ad_group_id'=%s"
            args.append(q.ad_group_id)
        from v6_settings_reuse import sql as settings_read
        rows = db.execute(settings_read(db,"""SELECT raw_payload,page_no,row_no FROM v6.ods_record
                             WHERE batch_id=%s AND raw_payload->>'profile_id'=%s
                               AND raw_payload->>'campaign_id'=%s """ + where + " LIMIT 2"), args).fetchall()
        if len(rows) > 1:
            raise InvalidEvidence("ambiguous_campaign_configuration")
        if rows:
            value, page, ordinal = rows[0]
            result[level] = _inside(describe(source, value, is_group=level == "group",
                                             position=(page, ordinal)), q.start, q.end)
    return result or None


def _next(r):
    if r.reason=="ambiguous_pacific_time":
        return "inspect_receipts"
    return {"captured": "none", "empty": "verify_on_active_day", "missing": "collect", "intraday_only": "collect",
            "conflict": "inspect_receipts", "unprojected": "project_verified_batch"}[r.state]


def _daypart_counts(db, ctx, q, refs):
    """Count original TimingTactics receipts, not expanded fields or assumed rules."""
    if not any(r.endpoint == ad.LOG and r.state == "captured" for r in refs):
        return []
    args = [_picked(refs, 1)]
    if q.ad_type == "SP":
        sql = """WITH picked AS (SELECT * FROM jsonb_to_recordset(%s::jsonb)
                     p(bid text,day date,variant text))
            SELECT p.day,p.variant,count(DISTINCT (p.bid,split_part(d.event_id,':',2),
                                                     split_part(d.event_id,':',3)))
            FROM picked p JOIN v6.dwd_ad_operation_timeline d
              ON d.batch_id=p.bid AND d.event_date_pst=p.day
            WHERE d.store_id=%s AND d.sid=%s AND d.profile_id=%s AND d.ad_type='SP'
              AND d.event_date_pst BETWEEN %s AND %s AND d.execution_source='DAYPARTING'"""
        args.extend([ctx["store_id"], ctx["sid"], q.profile_id, q.start, q.end])
        campaign, group, obj = "d.campaign_id", "d.ad_group_id", "d.object_id"
    else:
        sql = _origin() + """ SELECT p.day,p.variant,count(*) FROM origin p
               WHERE a->>'profile_id'=%s AND a->>'function_name'='TimingTactics'"""
        args.append(q.profile_id)
        campaign, group, obj = "a->>'campaign_id'", "a->>'ad_group_id'", "a->>'object_id'"
    if q.campaign_id:
        sql += f" AND {campaign}=%s"
        args.append(q.campaign_id)
    if q.ad_group_id:
        sql += f""" AND ({group}=%s OR (coalesce({group},'')='' AND
                       (p.variant='campaigns' OR (p.variant='adGroups' AND {obj}=%s))))"""
        args.extend([q.ad_group_id, q.ad_group_id])
    return [dict(day=day, variant=variant, source_records=count)
            for day, variant, count in db.execute(sql + " GROUP BY p.day,p.variant ORDER BY 1,2", args)]


def _plan(db, ctx, q):
    if q.ad_type == "SP":
        report = list(ad.select_batches(db, ctx, q.start, q.end, q.profile_id,
                                         [ad.PRODUCT, ad.PLACEMENT, ad.QUERY, ad.LOG]).values())
        report += daily(db, ctx, q, (2, *ARCHIVE_ONLY[q.ad_type]))
    else:
        report = daily(db, ctx, q, (1, 2, *REPORT[q.ad_type].values(), *ARCHIVE_ONLY[q.ad_type]))
    snapshots = _configuration(db, ctx, q)
    config = [_as_ref(q, i, "", snapshots.get((q.profile_id, i, "")))
              for i in (CAMPAIGN[q.ad_type], GROUP[q.ad_type])]
    config += _negative_sources(db, ctx, q, snapshots)
    head = ad._headers(ctx, q, report, "archive-plan", {"snapshots": [r.evidence() for r in config]})
    tasks = []
    for r in report:
        action = _next(r)
        if action == "none":
            continue
        i = ID[r.endpoint]
        job = Job(i, ctx["sid"], str(r.day), q.profile_id,
                  sponsored_type=q.ad_type.lower() if i == 1 else "",
                  operate_type=r.variant if i == 1 else "",
                  target_type=r.variant if i in (10, 15) else "")
        tasks.append(dict(endpoint_id=i, day=str(r.day), variant=r.variant, status=r.state,
                          job_key=job.key, action=action, scope="account" if i == 2 else q.ad_type))
    snapshot_evidence = []
    for r in config:
        e = r.evidence()
        e.pop("day")
        e.update(endpoint_id=ID[r.endpoint], action=_next(r))
        snapshot_evidence.append(e)
    return {**head, "read_only": True, "items": tasks, "total": len(tasks),
            "configuration": snapshot_evidence, "configuration_status": ad._status(config),
            "archive_only_endpoint_ids": ARCHIVE_ONLY[q.ad_type],
            "strategy_snapshot": _strategy(db, q, snapshots), "strategy_basis": "snapshot_at_release",
            "rules": {"operations": "apiLogStandard", "daypart_source": "TimingTactics",
                      "automatic_rule_log": [r.evidence() for r in report if r.endpoint == PATHS[2]],
                      "daypart_occurrences": _daypart_counts(db, ctx, q, report),
                      "schedule": None, "schedule_reason": "no_verified_schedule_endpoint",
                      "rule_log_scope": "account"},
            "limitations": {"query_words": q.ad_type != "SD", "explicit_windows": q.ad_type != "SB",
                            "historical_configuration_inferred": False}}


def read_archive(db, ctx, mode, q, page, size, **filters):
    if mode == "archive-plan":
        return _plan(db, ctx, q)
    if mode == "negatives":
        return _negatives(db, ctx, q, page, size, filters)
    pinned = dict(size=size, **{k: str(v) if isinstance(v, date) else v for k, v in filters.items()})
    if q.ad_type == "SD" and mode in ("terms", "term-days"):
        return {**ad._headers(ctx, q, [], mode, pinned), "status": "unsupported",
                "reason": "sd_matched_target_is_not_search_query", "items": [], "targets": [],
                "page": page, "page_size": size, "total": 0, "has_more": False}
    ids = ((1,) if mode == "timeline" else (15,) if mode != "group" else
           (13, 12) if q.ad_type == "SB" else (20,))
    refs = [r for r in daily(db, ctx, q, ids)
            if (not filters.get("target_type") or r.variant == filters["target_type"])
            and (not filters.get("object_type") or ad.LEVELS[r.variant] == filters["object_type"])
            and (filters.get("include_campaign", True) or r.variant != "campaigns")]
    head = ad._headers(ctx, q, refs, mode, pinned)
    if mode == "group":
        result = ad._group(db, ctx, q, refs)
    elif mode == "terms":
        result = ad._terms(db, ctx, q, refs, page, size, **filters)
    elif mode == "term-days":
        result = ad._term_days(db, ctx, q, refs, page, size, **filters)
    else:
        result = _timeline(db, q, refs, page, size, **filters)
        from v6_event_context import annotate
        annotate(db,ctx,q,refs,result["items"])
    if q.ad_type == "SB":
        head.update(attribution="provider_default_unverified_days", family="SB_including_SBV",
                    creative_type_inferred=False)
    return {**head, **result}
