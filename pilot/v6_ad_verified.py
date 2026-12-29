"""Receipt-level account, page and native-key checks shared by reporting and collection."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from lx_collect_routes import Job, PATHS
import v6_ad_routes as ad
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


def verification_query(q,i,selected):
    """Bound the driving relation explicitly. The PK handles a batch even for generic plans."""
    account, guard, unique = _payload_guard(i, q)
    selected_rows = [dict(bid=r.batch_id, variant=r.variant, day=str(r.day), channel=q.ad_type)
                     for r in selected]
    sql = f"""
        WITH picked AS MATERIALIZED (SELECT * FROM jsonb_to_recordset(%s::jsonb)
            p(bid text,variant text,day text,channel text)),
        origin AS (SELECT p.*, o.raw_payload AS a FROM picked p
                   CROSS JOIN LATERAL (
                       SELECT r.raw_payload FROM v6.ods_record r
                       WHERE r.batch_id=p.bid OFFSET 0
                   ) o)
        SELECT p.bid, count(*), bool_and(coalesce(a->>'{account}'=%s AND ({guard}),false)),
               {unique}
        FROM origin p GROUP BY p.bid"""
    return sql,(canonical(selected_rows), q.profile_id)


def _verify(db, q, i, selected):
    if not selected:
        return {}
    return {bid: (n, valid and no_duplicates)
            for bid,n,valid,no_duplicates in db.execute(*verification_query(q,i,selected))}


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
                 checked.n,checked.last_row
          FROM v6.ods_response p CROSS JOIN LATERAL (
               SELECT count(o.row_no) AS n,coalesce(max(o.row_no),0) AS last_row
               FROM v6.ods_record o WHERE o.batch_id=p.batch_id AND o.page_no=p.page_no
          ) checked
          WHERE p.batch_id=ANY(%s::text[]) ORDER BY p.batch_id,p.page_no""",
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
