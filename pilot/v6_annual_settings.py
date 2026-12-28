"""Configuration snapshots observed on each Pacific day of a pinned release.

One complete receipt establishes a roster at its observation time. It never
establishes a day's changes, or a configuration on any neighbouring day.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from lx_collect_routes import Job, PATHS
import v6_campaigns as campaigns
import v6_interface_coverage as interfaces
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_metrics import PT, bounds
from v6_release import days, product_scope, require
from v6_store import canonical, digest, scope_of


_LABELS = {
    (48,""):"活动清单", (49,""):"广告组清单", (50,""):"推广商品配置",
    (53,"keyword"):"否定关键词", (53,"target"):"否定商品",
    (54,""):"活动清单", (55,""):"广告组清单", (57,""):"推广商品创意",
    (58,""):"否定关键词", (59,""):"否定商品",
    (60,""):"活动清单", (61,""):"广告组清单", (62,""):"推广商品配置", (64,""):"否定商品",
}
_IDS=sorted({i for i,_ in _LABELS})
_GUARD="""SELECT current_setting('transaction_read_only')='on' AND
                   current_setting('transaction_isolation') IN ('repeatable read','serializable'),
                 to_regclass('v6.negative_coverage') IS NOT NULL,
                 to_regclass('v6.negative_index') IS NOT NULL"""

# Reuse the interface inventory's exact registry and response metadata checks.
# Rank every eligible *scope* before accepting its state or projection.
_BATCHES=interfaces._EVIDENCE+"""
    SELECT b.endpoint,b.batch_id,b.scope,b.scope_id,
           CASE WHEN b.scope->>'profile_id' IS NULL THEN (
             SELECT CASE WHEN count(*)=count(raw_payload->>'profile_id')
                             AND min(raw_payload->>'profile_id')=max(raw_payload->>'profile_id')
                         THEN min(raw_payload->>'profile_id') END
             FROM v6.ods_record WHERE batch_id=b.batch_id) END,
           b.received_at,b.contract_version,b.source_kind,b.state,b.page_count,
           b.expected_rows,b.received_rows,
           e.category IN ('observed','empty','extracted') AND b.first_day=b.last_day
             AND b.first_day=(b.received_at AT TIME ZONE 'America/Los_Angeles')::date
    FROM evidence e JOIN v6.sys_batch b USING(batch_id)
    WHERE e.endpoint_id=ANY(%s::int[]) AND b.received_at>=%s AND b.received_at<%s
      AND (b.scope->>'profile_id' IS NULL OR b.scope->>'profile_id'=%s)
"""

# The app can read whitelisted page metadata and original JSON columns, not
# compressed bytes. Check the complete source population, never filtered hits.
_PAGES="""
    WITH chosen AS (
        SELECT * FROM jsonb_to_recordset(%s::jsonb) s(batch_id text,ep int,variant text)
    ), identities AS (
        SELECT o.batch_id,o.page_no,o.row_no,c.ep,c.variant,
               o.raw_payload->>'profile_id' AS account,o.raw_payload->>'campaign_id' AS cid,
               o.raw_payload->>'ad_group_id' AS gid,
               o.raw_payload->'ad_group_id'='null'::jsonb AS at_campaign,
               CASE WHEN c.ep IN (48,54,60) THEN o.raw_payload->>'campaign_id'
                    WHEN c.ep IN (49,55,61) THEN o.raw_payload->>'ad_group_id'
                    WHEN c.ep IN (50,62) THEN o.raw_payload->>'ad_id'
                    -- A zero ad_creative_id is not the creative identity.
                    WHEN c.ep=57 AND jsonb_typeof(o.raw_payload->'creative_id')='number'
                         AND jsonb_typeof(o.raw_payload->'ad_creative_id')='number'
                         AND o.raw_payload->>'ad_creative_id' ~ '^(0|[1-9][0-9]{0,30})$'
                         THEN o.raw_payload->>'creative_id'
                    WHEN c.ep=57 THEN NULL
                    WHEN c.ep=58 THEN o.raw_payload->>'keyword_id'
                    ELSE o.raw_payload->>'target_id' END AS entity,
               CASE WHEN c.ep=53 THEN lower(translate(o.raw_payload->>'negative_type','_-','')) END AS kind
        FROM chosen c JOIN v6.ods_record o USING(batch_id)
        WHERE o.batch_id=ANY(%s::text[])
    ), numbered AS (
        SELECT *,count(*) OVER (PARTITION BY batch_id,cid,gid,entity) AS copies FROM identities
    ), counts AS (
        SELECT batch_id,page_no,count(*) AS n,max(row_no) AS tail,
               bool_and((account=%s AND cid ~ '^[1-9][0-9]{0,30}$'
                    AND entity ~ '^[1-9][0-9]{0,30}$' AND copies=1
                    AND (ep IN (48,54,60) OR gid ~ '^[1-9][0-9]{0,30}$'
                         OR (ep IN (53,58,59,64) AND at_campaign))
                    AND CASE WHEN kind IN ('negativekeyword','negativeasin','negativebrand','negativetarget')
                             THEN (kind='negativekeyword')=(variant='keyword') ELSE true END) IS TRUE) AS valid
        FROM numbered GROUP BY batch_id,page_no
    )
    SELECT p.batch_id,p.page_no,p.request,p.row_count,p.total,coalesce(n,0),coalesce(tail,0),
           coalesce(valid,true),p.observed_at
    FROM chosen s JOIN v6.ods_response p USING(batch_id)
    LEFT JOIN counts USING(batch_id,page_no) ORDER BY p.batch_id,p.page_no
"""

# negative_coverage binds a sealed nonempty projection to its receipt hashes,
# or proves a one-page empty response. No access to bulk_page is required.
_BULK="""
    WITH ranked AS (
        SELECT b.*,row_number() OVER w AS seq,lead(received_at) OVER w AS prior
        FROM v6.negative_coverage b WHERE store_id=%s AND sid=%s AND profile_id=%s
          AND received_at>=%s AND received_at<%s AND received_at<=%s AND verified_at<=%s
        WINDOW w AS (PARTITION BY (received_at AT TIME ZONE 'America/Los_Angeles')::date,
                        target_type,campaign_id ORDER BY received_at DESC,batch_id DESC)
    )
    SELECT b.target_type,b.scope_id,b.campaign_id,b.state,b.received_rows,
           b.first_received_at,b.received_at,b.verified_at,b.prior,p.n,p.valid
    FROM ranked b CROSS JOIN LATERAL (
        SELECT coalesce(sum(jsonb_array_length(i.entries)),0)::bigint AS n,
               coalesce(bool_and(i.profile_id=b.profile_id
                  AND (b.campaign_id IS NULL OR i.campaign_id=b.campaign_id)),true) AS valid
        FROM v6.negative_index i WHERE i.batch_id=b.batch_id
    ) p WHERE b.seq=1
"""


def _native(db,ctx,profile,lo,hi):
    args=(*interfaces._args(ctx,None,narrow=False),_IDS,lo,hi,profile)
    grouped=defaultdict(list)
    partial={}
    from v6_settings_reuse import sql as settings_read
    for row in db.execute(settings_read(db,_BATCHES),args):
        path,_,scope,_,detected,stamp=row[:6]
        ep=campaigns.ENDPOINT[path]
        if not isinstance(scope,dict) or str(scope.get("profile_id") or detected or "")!=profile:
            continue
        filters=scope.get("filters")
        if not isinstance(filters,dict):
            continue
        variant=filters.get("target_type") if ep==53 else ""
        if not isinstance(variant,str) or (ep,variant) not in _LABELS:
            continue
        key=(stamp.astimezone(PT).date(),ep,variant)
        allowed={"sid","target_type"} if ep==53 else {"sid"}
        if set(filters)-allowed:
            # A campaign slice or any other filtered result cannot count as
            # the whole profile. Never add it to a full observation.
            if (scope.get("zone")==PT.key and scope.get("endpoint")==path and
                    str(filters.get("sid"))==str(ctx["sid"]) and digest(canonical(scope))==row[3]):
                partial[key]="partial"
            continue
        grouped[key].append(row)
    cells={}
    inspect={}
    for key,rows in grouped.items():
        _,ep,variant=key
        ranked=sorted(rows,key=lambda r:(r[5],campaigns._version(r[6])),reverse=True)
        winner=ranked[0]
        cells[key]=("conflict",winner[5],winner[5])
        # Reject a damaged winner, even if _latest would filter it out and
        # find an older compatible request.
        if (len(ranked)>1 and ranked[1][5]==winner[5] and
                campaigns._version(ranked[1][6])==campaigns._version(winner[6])):
            continue
        expected=scope_of(PATHS[ep],{"sid":ctx["sid"],**({"target_type":variant} if variant else {})})
        if "profile_id" in winner[2]:
            expected["profile_id"]=profile
        if canonical(winner[2])!=canonical(expected) or winner[3]!=digest(canonical(expected)):
            continue
        source=campaigns._latest(rows,ctx["sid"],profile).get((profile,ep,variant))
        if not source or source.batch!=winner[1]:
            continue
        if source.state=="partial":
            cells[key]=("partial",source.received_at,source.received_at)
        elif source.state in campaigns.OK:
            inspect[source.batch]=(key,source)
    if inspect:
        chosen=[dict(batch_id=bid,ep=s.endpoint,variant=s.variant) for bid,(_,s) in inspect.items()]
        pages=defaultdict(list)
        for bid,*row in db.execute(settings_read(db,_PAGES),(canonical(chosen),list(inspect),profile)):
            pages[bid].append(row)
        for bid,(key,source) in inspect.items():
            observed=pages[bid]
            stamp=source.received_at
            if any(row[2]!=row[4] or row[2]!=row[5] for row in observed):
                cells[key]=("unprojected",stamp,stamp)
                continue
            if (not all(isinstance(r[1],dict) for r in observed)
                    or any(a[-1]>b[-1] for a,b in zip(observed,observed[1:]))
                    or not campaigns._validate_pages(source,observed)):
                continue
            first=min(r[-1] for r in observed)
            if source.previous_received_at and source.previous_received_at>=first:
                continue
            state="extracted_only" if source.source=="extracted" else source.state
            if first.astimezone(PT).date()!=key[0]:
                state="partial"
            cells[key]=(state,first,stamp)
    return cells,partial


def _negatives(db,scope,lo,hi,cutoff,cells,partial):
    for variant,sig,campaign,state,n,first,last,verified,prior,indexed,valid in db.execute(
            _BULK,(*scope,lo,hi,cutoff,cutoff)):
        if variant not in ("keyword","target"):
            continue
        day=last.astimezone(PT).date()
        key=(day,53,variant)
        if campaign is not None and not campaigns.ID.fullmatch(campaign):
            partial[key]="conflict"
            continue
        expected=Job(53,scope[1],str(day),scope[2],target_type=variant,campaign_id=campaign).key
        if (sig!=expected or not valid or not first<=last<=verified<=cutoff or
                (prior is not None and first<=prior) or
                not (state=="checked" and n>0 or state=="empty" and n==0)):
            status="conflict"
        elif n!=indexed:
            status="unprojected"
        elif first.astimezone(PT).date()!=day:
            status="partial"
        else:
            status="captured" if n else "empty"
        if campaign is not None:
            # Even complete per-campaign coverage can span many different
            # instants. It is not a simultaneous store-wide observation.
            if status=="conflict" or partial.get(key)!="conflict" and status=="unprojected":
                partial[key]=status
            else:
                partial.setdefault(key,"partial")
            continue
        previous=cells.get(key)
        if previous:
            if previous[1]>last:
                continue
            if first<=previous[2]:
                status="conflict"
        cells[key]=(status,first,last)


def calendar(db,ctx,scope,first,last,now):
    """One cell per receipt day and feed. The caller holds v6_read.snapshot."""
    require(type(first) is date and type(last) is date and 0<=(last-first).days<365
            and isinstance(now,datetime) and now.utcoffset() is not None
            and ctx["published"]<=now and ctx["first"]<=ctx["last"],"invalid_settings_window")
    stable,coverage,indexed=db.execute(_GUARD).fetchone()
    require(stable is True,"settings_snapshot_required")
    require(ctx["stage"]=="preview" and scope[0].lower()==STORE and scope[:2]==(ctx["store_id"],ctx["sid"])
            and ctx["scope_id"]==product_scope(ctx["sid"]) and scope==bound(db),"store_not_authorized")
    dates=days(first,last)[::-1]
    start=max(first,ctx["first"])
    end=min(last,ctx["last"],ctx["published"].astimezone(PT).date())
    cells,partial={},{}
    if start<=end:
        lo,hi=bounds(start)[0],bounds(end)[1]
        cells,partial=_native(db,ctx,scope[2],lo,hi)
        if coverage and indexed:
            _negatives(db,scope,lo,hi,ctx["published"],cells,partial)
    feeds=[]
    for (ep,variant),label in _LABELS.items():
        channel=campaigns.CHANNEL[ep]
        name=f"{channel.lower()}_{ep}"+("_"+variant if variant else "")
        entries=[]
        for d in dates:
            key=(d,ep,variant)
            state="outside" if not start<=d<=end else partial.get(key,"missing")
            if start<=d<=end and key in cells:
                state=cells[key][0]
            entries.append(dict(day=d,state=state))
        feeds.append(dict(key=name,label=f"{channel} {label}",endpoint_id=ep,channel=channel,days=entries))
    return dict(day_count=len(dates),feeds=feeds)
