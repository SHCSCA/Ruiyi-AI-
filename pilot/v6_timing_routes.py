"""Independent, read-only observations of scheduled advertising templates.

The campaign report records associations at collection time. It is never
evidence of past execution, a schedule or a campaign's effective daily budget.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from lx_contract import redact_sensitive
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT
from v6_release import require
from v6_store import canonical, connect, digest


router = APIRouter(prefix="/api/v2/ads")
_TYPES = {"sp": "SP", "hsa": "SB", "sd": "SD"}
_ID = re.compile(r"[1-9][0-9]{0,30}")
_AMOUNT = re.compile(r"[0-9]{1,24}(?:\.[0-9]{1,18})?")
_DATETIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
_FIELDS = ("name", "status", "timezone", "template_type", "start_date", "end_date",
           "is_valid", "base_value_type", "range_type", "base_strategy")
_UNKNOWN = dict.fromkeys(("periods", "adjustment", "minimum", "maximum", "callback"))

# All three relations belong to one store. The reader does not need the private
# response envelope, query parameters, or links to external accounts.
_SCHEMA = """
    SELECT count(*)=4 FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='lx_source' AND c.relkind='r'
      AND c.relname IN ('binding','ad_capture','ad_page','ad_row')
"""
_LATEST = """
    SELECT c.capture_id,c.first_day,c.last_day,c.first_seen,c.last_seen,c.reviewed_at,
           c.status,c.expected,c.page_count,c.filters
    FROM lx_source.ad_capture c
    WHERE c.store_id=%s AND c.sid=%s AND c.profile_id=%s
      AND c.tool_id='ad_campaign_report'
      AND c.filters->'ads_strategy'='["TimingTactics"]'::jsonb
      AND c.filters->'profile_ids'=to_jsonb(ARRAY[%s::text])
    ORDER BY c.last_seen DESC,c.reviewed_at DESC,c.capture_id DESC LIMIT 2
"""
_PAGES = """
    SELECT p.page_no,p.row_count,count(r.row_no),min(r.row_no),max(r.row_no),
           count(*) FILTER (WHERE r.receipt_id<>p.receipt_id)
    FROM lx_source.ad_page p LEFT JOIN lx_source.ad_row r
      USING (store_id,capture_id,page_no)
    WHERE p.store_id=%s AND p.capture_id=%s
    GROUP BY p.page_no,p.row_count ORDER BY p.page_no
"""
_ROWS = """
    SELECT r.campaign_id,r.object_key,r.raw_payload->>'campaign_id',
           r.raw_payload->>'profile_id',r.raw_payload->>'store_country',r.raw_payload->>'store_name',
           r.raw_payload->>'sponsored_type',r.raw_payload->'is_apply_time',
           r.raw_payload->'applied_templates',r.raw_payload->'timing_base_value'
    FROM lx_source.ad_row r WHERE r.store_id=%s AND r.capture_id=%s
    ORDER BY r.page_no,r.row_no
"""


def _check(valid):
    require(valid, "invalid_timing_receipt")


def _code(v):
    # These are literal provider enum numbers, not inferred names.
    return v if type(v) is int and 0 <= v <= 999 else None


def _time_label(v):
    if isinstance(v, str) and _DATETIME.fullmatch(v):
        try:
            datetime.strptime(v, "%Y-%m-%d %H:%M:%S")
            return v
        except ValueError:
            pass
    return None


def _amount(v):
    if isinstance(v, (str, int, Decimal)) and _AMOUNT.fullmatch(str(v)):
        return Decimal(str(v))
    return None


def _text(v, private):
    if (not isinstance(v,str) or not v.strip() or len(v)>256 or any(ord(c)<32 for c in v)
            or any(secret in v for secret in private)
            or re.search(r"(?i)(?:password|app_secret|secret_key|x-mcp-key|authorization|(?:refresh|access)_token)\s*[:=]",v)
            or redact_sensitive(v)!=v):
        return None
    return v


def _attributes(template, private):
    effective=template.get("effective_time")
    if not isinstance(effective,dict):
        effective={}
    return dict(name=_text(template.get("name"),private),
                status=_code(template.get("status")),
                timezone=_text(template.get("timezone"),private),
                template_type=_code(template.get("type")),
                start_date=_time_label(effective.get("from")),
                end_date=_time_label(effective.get("to")),
                is_valid=_code(template.get("is_valid")),
                base_value_type=_code(template.get("base_value_type")),
                range_type=_code(template.get("range_type")),
                base_strategy=_code(template.get("base_strategy")))


def _aggregate(rows, store, profile, ad_type, campaign_id):
    seen=set()
    private={profile}
    groups=defaultdict(list)
    counts=Counter()
    missing=0
    for cid,key,wire,account,country,shop,ad,applied,templates,base in rows:
        _check(isinstance(cid,str) and _ID.fullmatch(cid) and cid not in seen and cid==wire
               and key==digest(canonical([cid])) and account==profile and country=="US"
               and isinstance(shop,str) and shop.lower()==store.lower()
               and isinstance(ad,str) and ad.lower() in _TYPES and applied is True)
        seen.add(cid)
        if templates is None:
            templates=[]
        _check(isinstance(templates,list))
        channel=_TYPES[ad.lower()]
        matched=(ad_type=="ALL" or channel==ad_type) and (campaign_id is None or cid==campaign_id)
        if matched:
            counts[channel]+=1
        identities=set()
        for spec in templates:
            _check(isinstance(spec,dict))
            uid=spec.get("uuid")
            _check(isinstance(uid,str) and uid.strip() and uid==uid.strip() and uid not in identities)
            identities.add(uid)
            private.add(uid)
            if matched:
                # A campaign can attach several templates. Its single top-level
                # value cannot stand in for a missing per-template base_budget.
                amount=_amount(spec.get("base_budget"))
                if len(templates)==1 and base not in (None,"") and amount!=_amount(base):
                    amount=None
                groups[uid].append((channel,spec,amount))
        if matched and not identities:
            missing+=1
    items=[]
    for uid in sorted(groups):
        bindings=groups[uid]
        values=defaultdict(set)
        budgets=Counter()
        channels=Counter()
        for channel,spec,amount in bindings:
            channels[channel]+=1
            if amount is not None:
                budgets[amount]+=1
            for key,val in _attributes(spec,private).items():
                values[key].add(val)
        attrs={k:next(iter(values[k])) if len(values[k])==1 else None for k in _FIELDS}
        unknown=len(bindings)-sum(budgets.values())
        bases=[dict(value=format(v,"f"),campaign_count=budgets[v]) for v in sorted(budgets)]
        items.append(dict(**attrs,**_UNKNOWN,campaign_count=len(bindings),ad_types=sorted(channels),
                          base_value=bases[0]["value"] if len(bases)==1 and not unknown else None,
                          base_values=bases,base_value_count=len(bases),unknown_base_campaigns=unknown,
                          conflicting_fields=[k for k in _FIELDS if len(values[k])>1]))
    items.sort(key=lambda x:(-x["campaign_count"],x["name"] or ""))
    return dict(campaign_count=sum(counts.values()),template_count=len(items),items=items,
                campaigns_without_template=missing,ad_type_counts={v:counts[v] for v in _TYPES.values()})


def _read(db,ctx,profile,ad_type,campaign_id):
    store=ctx["store_id"]
    captures=db.execute(_LATEST,(store,ctx["sid"],profile,profile)).fetchall()
    if not captures:
        return dict(status="unavailable",reason="timing_not_collected")
    capture,start,end,first,last,reviewed,status,expected,n,filters=captures[0]
    _check(len(captures)==1 or captures[1][4:6]!=(last,reviewed))
    _check(start<=end and first<=last and status in ("checked","empty")
           and expected>=0 and (status=="empty")==(expected==0) and n>0
           and isinstance(filters,dict) and filters.get("ads_strategy")==["TimingTactics"]
           and filters.get("profile_ids")==[profile] and filters.get("report_date")==f"{start} - {end}"
           and set(filters)<={"ads_strategy","profile_ids","report_date","length","sort_field","sort_type","with_ring"})
    pages=db.execute(_PAGES,(store,capture)).fetchall()
    _check(len(pages)==n)
    total=0
    for index,(no,planned,count,lo,hi,wrong) in enumerate(pages,1):
        # The upstream can include one summary row, which retains an ordinal
        # but is intentionally absent from the stored campaign projection.
        _check(no==index and count==planned and not wrong and
               ((count and lo>=1 and hi<=count+1) or (not count and expected==0 and n==1)))
        total+=count
    _check(total==expected)
    rows=db.execute(_ROWS,(store,capture)).fetchall()
    _check(len(rows)==expected)
    result=_aggregate(rows,store,profile,ad_type,campaign_id)
    state="empty" if not expected else "no_record" if not result["campaign_count"] else "ready"
    if result["campaigns_without_template"]:
        state="partial"
    return dict(status=state,reason="missing_template_details" if state=="partial" else None,
                observed_at=last,first_seen=first,reviewed_at=reviewed,
                report_start=start,report_end=end,reported_campaigns=expected,
                after_release=last.astimezone(timezone.utc)>ctx["published"].astimezone(timezone.utc),
                **result)


def read(db,ctx,ad_type="ALL",campaign_id=None):
    """Use a caller-owned read-only snapshot. A timing receipt is independent of the operation release."""
    header=dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage=ctx["stage"],
                published_at=ctx["published"],timezone=PT.key,ad_type=ad_type,campaign_id=campaign_id,
                source="lingxing-mcp",basis="independent_snapshot",historical_metrics=False,
                observed_at=None,first_seen=None,reviewed_at=None,report_start=None,report_end=None,
                after_release=None,reported_campaigns=None,campaign_count=None,template_count=None,
                campaigns_without_template=None,ad_type_counts=None,items=[])
    if db.info.dbname!=DATABASE or db.execute(_SCHEMA).fetchone()!=(True,):
        return dict(header,status="unavailable",reason="missing_source_schema")
    store,sid,profile=bound(db)
    require(store==ctx["store_id"] and sid==ctx["sid"] and store.lower()==STORE and ctx["stage"]=="preview",
            "store_not_authorized")
    try:
        data=_read(db,ctx,profile,ad_type,campaign_id)
    except InvalidEvidence as exc:
        if str(exc)!="invalid_timing_receipt":
            raise
        data=dict(status="unavailable",reason="invalid_timing_receipt")
    return {**header,**data}


@router.get("/timing-evidence")
def timing_evidence(request:Request,store_id:str,release_id:int=Query(gt=0,lt=2**63),
                    ad_type:Literal["SP","SB","SD","ALL"]="ALL",campaign_id:str|None=None):
    params=request.query_params
    if (set(params)-{"store_id","release_id","ad_type","campaign_id"}
            or len(params)!=len(params.multi_items()) or params.get("release_id")!=str(release_id)
            or campaign_id is not None and not _ID.fullmatch(campaign_id)):
        raise HTTPException(422,"请核对店铺、版本及活动筛选。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权访问这家店铺。")
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=current(db,store_id,release_id=release_id)
        return response(read(db,ctx,ad_type,campaign_id))
