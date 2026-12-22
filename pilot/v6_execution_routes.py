"""Scoped, read-only history of independent Lingxing MCP operation receipts."""
from __future__ import annotations
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import re

from fastapi import APIRouter, HTTPException, Query, Request

from lx_contract import strict_loads
from v6_context import current
from v6_data_routes import Category,response
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_lingxing_read import LOG, business, verify_filter
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import require
from v6_store import canonical, connect, digest

router = APIRouter(prefix="/api/v2/ads")
_ID = re.compile(r"[1-9][0-9]{0,30}")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
_MAX_ITEMS, _MAX_INPUT, _MAX_CAPTURES = 5000, 20000, 400
_MONEY = {"budget": re.compile(r"(?:每日预算|预算)\s*[:：]\s*([0-9]{1,16}(?:\.[0-9]{1,12})?)"),
          "bid": re.compile(r"(?:竞价|出价)\s*[:：]\s*([0-9]{1,16}(?:\.[0-9]{1,12})?)")}
_TYPES = {"sp":"SP", "sb":"SB", "sbv":"SB", "hsa":"SB", "sd":"SD"}

# Group the requested business events before applying either the event cap or
# the full-receipt replay budget. An older observation can be the only one
# containing an event that subsequently disappeared from the upstream report.
# Raw JSON, employee fields and the full receipt body stay out of this result.
_CATALOG = """
    WITH scope AS MATERIALIZED (
        SELECT capture_id,store_id,expected,last_seen,filters->'operate_type' AS operations
        FROM lx_source.ad_capture
        WHERE store_id=%(store)s AND sid=%(sid)s AND profile_id=%(profile)s
          AND tool_id='ad_operation_log_standard'
          AND filters->'operate_type' IN ('["budget"]'::jsonb,'["bid"]'::jsonb)
          AND (%(start)s::date IS NULL OR last_day >= %(start)s)
          AND (%(end)s::date IS NULL OR first_day <= %(end)s)
    ), observations AS MATERIALIZED (
        SELECT r.capture_id,r.object_key,r.raw_payload->>'local_time' AS wall_time,
          ((%(campaign)s::text IS NULL OR r.campaign_id=%(campaign)s)
           AND (%(campaign_access)s::bool OR
                (r.group_id=%(group)s AND c.operations='["bid"]'::jsonb AND
                 r.raw_payload->>'operate_object' IN ('keyword','target','auto_target','product_target','group','ad_group')))
           AND (%(group)s::text IS NULL OR r.group_id=%(group)s OR
                  (r.group_id IS NULL AND r.raw_payload->>'operate_object'='campaign'))
           AND (%(channel)s::text IS NULL OR
                CASE r.raw_payload->>'sponsored_type'
                  WHEN 'sp' THEN 'SP' WHEN 'sb' THEN 'SB' WHEN 'sbv' THEN 'SB'
                  WHEN 'hsa' THEN 'SB' WHEN 'sd' THEN 'SD'
                END=%(channel)s)) AS selected
        FROM scope c JOIN lx_source.ad_row r USING(store_id,capture_id)
        WHERE r.store_id=%(store)s
    ), inventory AS (
        SELECT count(*) AS capture_count,
               bool_and(c.expected=coalesce(n.rows,0)) AS complete,
               (array_agg(c.capture_id ORDER BY c.last_seen DESC,c.capture_id DESC))[1] AS newest
        FROM scope c LEFT JOIN (SELECT capture_id,count(*) AS rows FROM observations GROUP BY capture_id) n
             USING(capture_id)
    ), wanted AS MATERIALIZED (
        SELECT object_key,max(wall_time) AS wall_time,count(*) OVER () AS total,
               sum(count(*)) OVER ()::bigint AS observations
        FROM observations
        WHERE selected AND (%(start)s::date IS NULL OR
              left(wall_time,10) BETWEEN %(start)s::date::text AND %(end)s::date::text)
        GROUP BY object_key
        ORDER BY max(wall_time) DESC,object_key DESC LIMIT %(limit)s
    ), versions AS (
        -- Check every observation of a selected ID, including one whose date,
        -- campaign, group or channel drifted outside the requested filter.
        -- Replay each distinct amount representation once, so '1' and '1.00'
        -- compare as Decimal and discrepant values still fail closed.
        SELECT DISTINCT ON (r.object_key,identity.value,r.raw_payload->'old_logs',r.raw_payload->'new_logs')
               r.object_key,identity.value AS identity_key,r.capture_id,c.expected,s.acquired_at
        FROM wanted w JOIN lx_source.ad_row r USING(object_key)
        JOIN lx_source.ad_capture c USING(store_id,capture_id)
        LEFT JOIN lx_source.receipt s USING(store_id,receipt_id)
        CROSS JOIN LATERAL (SELECT jsonb_build_array(
           c.filters->'operate_type',r.campaign_id,r.group_id,r.raw_payload->>'id',
           r.raw_payload->>'campaignId',r.raw_payload->>'adGroupId',r.raw_payload->>'local_time',
           r.raw_payload->>'sponsored_type',r.raw_payload->>'from_source',r.raw_payload->>'operate_object',
           r.raw_payload->>'code',r.raw_payload->>'keywordId',r.raw_payload->>'targetId',
           r.raw_payload->>'adId',coalesce(r.raw_payload->>'profile_id',c.profile_id),
           r.raw_payload->'entity_type',r.raw_payload->'expression',r.raw_payload->'targeting_text',
           r.raw_payload->'exp_type',r.raw_payload->'exp_value'
        ) AS value) identity
        WHERE r.store_id=%(store)s AND c.sid=%(sid)s AND c.profile_id=%(profile)s
          AND c.tool_id='ad_operation_log_standard'
          AND c.filters->'operate_type' IN ('["budget"]'::jsonb,'["bid"]'::jsonb)
        ORDER BY r.object_key,identity.value,r.raw_payload->'old_logs',r.raw_payload->'new_logs',
                 s.acquired_at DESC,c.reviewed_at DESC,r.capture_id DESC
    ), candidates AS (
        SELECT v.object_key,count(DISTINCT v.identity_key)=1 AND bool_and(v.acquired_at IS NOT NULL) AS consistent,
               array_agg(v.capture_id ORDER BY v.acquired_at DESC,v.capture_id DESC) AS ids,
               array_agg(v.expected ORDER BY v.acquired_at DESC,v.capture_id DESC) AS sizes
        FROM versions v GROUP BY v.object_key
    )
    SELECT i.capture_count,i.complete,i.newest,w.total,w.observations,w.object_key,w.wall_time,
           c.consistent,c.ids,c.sizes
    FROM inventory i LEFT JOIN wanted w ON true LEFT JOIN candidates c ON c.object_key=w.object_key
    ORDER BY w.wall_time DESC,w.object_key DESC
"""
_CAPTURES = """
    SELECT capture_id,first_day,last_day,first_seen,last_seen,reviewed_at,status,expected,page_count,filters
    FROM lx_source.ad_capture
    WHERE store_id=%s AND sid=%s AND profile_id=%s AND tool_id='ad_operation_log_standard'
      AND filters->'operate_type' IN ('["budget"]'::jsonb,'["bid"]'::jsonb)
      AND capture_id=ANY(%s::text[])
"""
_PAGES = """
    SELECT p.capture_id,p.page_no,p.row_count,p.receipt_id,s.content,s.byte_sha256,s.acquired_at,s.attrs
    FROM lx_source.ad_page p JOIN lx_source.receipt s USING(store_id,receipt_id)
    WHERE p.store_id=%s AND p.capture_id=ANY(%s::text[])
      AND s.origin='lingxing-mcp' AND s.object_name='ad_operation_log_standard'
    ORDER BY p.capture_id,p.page_no
"""
_ROWS = """
    SELECT capture_id,page_no,receipt_id,row_no,object_key,campaign_id,group_id,raw_payload
    FROM lx_source.ad_row WHERE store_id=%s AND capture_id=ANY(%s::text[])
    ORDER BY capture_id,page_no,row_no
"""


def _check(ok):
    require(ok, "invalid_execution_receipt")


class _Observation(dict):
    # Only the mapping is public. The comparison data stays on the Python
    # instance for the second filter's replay, never in JSON or an export.
    __slots__=("_facts",)


def _value(lines, kind):
    """Keep an explicitly inherited bid distinct from an absent amount."""
    if not isinstance(lines, list):
        return None,None
    values=[line.strip() for line in lines if isinstance(line,str)]
    # Count placeholders too. One numeric value plus a second empty or
    # malformed value under the same subject is not a unique amount.
    label=r"^(?:竞价|出价|默认竞价)\s*[:：]" if kind=="bid" else r"^(?:每日预算|预算)\s*[:：]"
    values=[line for line in values if re.match(label,line)]
    if len(values)!=1:
        return None,None
    if kind=="bid" and values[0]=="竞价 : 广告组默认竞价":
        return None,"group_default"
    match=_MONEY[kind].fullmatch(values[0])
    return (match[1] if match else None),None


def _wall_time(when,at):
    # A spring gap has no valid instant. During a fall fold the original
    # wall time is still evidence, but there is no supplied UTC offset.
    _check(isinstance(at,datetime) and at.utcoffset() is not None)
    wall=datetime.strptime(when,"%Y-%m-%d %H:%M:%S")
    candidates={wall.replace(tzinfo=PT,fold=fold).astimezone(timezone.utc) for fold in (0,1)}
    valid=[stamp for stamp in candidates if stamp.astimezone(PT).replace(tzinfo=None)==wall]
    _check(valid and min(valid)<=at.astimezone(timezone.utc))
    return len(valid)>1


def _object_id(value,profile):
    if value is None or type(value) in (str,int) and value in ("","0",0):
        return None
    _check(type(value) in (str,int) and _ID.fullmatch(str(value)) and str(value)!=profile)
    return str(value)


def _event(entry, kind, page, at, profile):
    from v6_operation_summary import _facts, _private, _safe
    ordinal, key, campaign, group, raw = entry
    channel = _TYPES.get(raw.get("sponsored_type"))
    when = raw.get("local_time")
    _check(channel and _ID.fullmatch(campaign or "") and (group is None or _ID.fullmatch(group))
           and _ID.fullmatch(str(raw["id"])) and isinstance(when,str) and _TIME.fullmatch(when))
    ambiguous=_wall_time(when,at)
    source = raw.get("from_source")
    obj = raw.get("operate_object")
    if obj=="ad_group":
        obj="group"
    if obj not in ("campaign","keyword","target","group","auto_target","product_target"):
        obj = "other"
    if obj=="campaign":
        _check(group is None)
    (before,before_basis),(after,after_basis)=(_value(raw.get(k),kind) for k in ("old_logs","new_logs"))
    code=raw.get("code")
    success=True if code=="SUCCESS" else False if code=="FAIL" else None
    changed = None if success is not True or before is None or after is None else Decimal(before)!=Decimal(after)
    private=_private(raw,profile)
    def label(field):
        return _safe(raw.get(field),private)
    match = raw.get("entity_type") if obj=="keyword" else None
    obj_id={"campaign":campaign,"group":group,"keyword":raw.get("keywordId"),
            "target":raw.get("targetId"),"auto_target":raw.get("targetId"),
            "product_target":raw.get("targetId")}.get(obj)
    target=label("targeting_text") if obj in ("auto_target","product_target") else (
        label("expression") if obj in ("keyword","target") else None)
    result=_Observation(day=when[:10], local_time=when, time_ambiguous=ambiguous, ad_type=channel, campaign_id=campaign,
                campaign_name=label("campaigns_name"), group_id=group,
                group_name=label("ad_groups_name") if group else None,
                source=source if source in ("分时策略","网页操作") else "其他来源",
                kind=kind, before=before, after=after, before_basis=before_basis, after_basis=after_basis,
                changed=changed, success=success,
                match_type=match if match in ("广泛匹配","精准匹配","词组匹配","精确匹配") else None,
                target_label=target, object_id=_object_id(obj_id,profile),
                object_type=obj,event_id=key,page=page,row=ordinal,received_at=at)
    result._facts=_facts(raw)
    return result


def _check_scope(scope,start,end,envelope,body):
    """Older replies can omit identity fields. Every explicit copy must agree."""
    shop,sid,profile=scope
    period=f"{start} - {end}"
    for i,record in enumerate((envelope,body,*body["data"])):
        single=str(start) if start==end else record["local_time"][:10] if i>=2 else None
        _check(record.get("report_date") in (None,period,single)
               and record.get("currency_code") in (None,"USD"))
        for key,expected in (("sid",sid),("profile_id",profile),("profileId",profile)):
            value=record.get(key)
            _check(value is None or type(value) in (int,str) and str(value)==str(expected))
        for key in ("store_country","storeCountry"):
            _check(record.get(key) in (None,"US"))
        for key in ("store_name","storeName"):
            name=record.get(key)
            _check(name is None or isinstance(name,str) and name.lower()==shop.lower())


def _verified(scope, capture, pages, records):
    shop,sid,profile = scope
    key,start,end,first,last,reviewed,state,expected,count,filters = capture
    _check(start<=end and first<=last<=reviewed and expected>=0 and count==len(pages)>0
           and state==("checked" if expected else "empty") and isinstance(filters,dict)
           and filters.get("report_date")==f"{start} - {end}" and "page" not in filters
           and filters.get("operate_type") in (["bid"],["budget"]))
    trace,seen,items = [],set(),[]
    for n,(page,size,receipt_id,content,sha,received,attrs) in enumerate(pages,1):
        args = dict(filters,page=n)
        verify_filter(LOG,args,profile)
        _check(page==n and first<=received<=last and (n!=1 or received==first)
               and (n!=count or received==last) and digest(content)==sha
               and attrs==dict(query=args,at=received.isoformat())
               and digest(canonical([shop,'lingxing-mcp',LOG,sha,attrs]))==receipt_id)
        trace.append([received.isoformat(),sha])
        data = strict_loads(content)
        _check(isinstance(data,dict) and data.get("success") is True
               and type(data.get("code")) is int and data["code"]==1)
        body = data["data"]
        rows = business(body,LOG,shop,profile,start,end)
        _check_scope(scope,start,end,data,body)
        _check(body["recordsFiltered"]==expected and len(rows)==size<=100 and (size>0 or count==1))
        # Rebuild from the original page, checking the whole indexed row and its
        # exact position. Personnel, endpoints, remarks and query strings stay private.
        stored=records.get(n,[])
        _check(len(stored)==size)
        for entry, projection in zip(rows,stored,strict=True):
            _check(projection[0]==receipt_id and projection[1:5]==entry[:4]
                   and canonical(projection[5])==canonical(entry[4]) and entry[1] not in seen)
            if "campaign_id" in filters:
                _check(entry[2] in filters["campaign_id"])
            if filters.get("module_name")==["TimingTactics"]:
                _check(entry[4].get("from_source")=="分时策略")
            seen.add(entry[1])
            items.append(_event(entry,filters["operate_type"][0],n,received,profile))
    _check(len(items)==expected and sum(map(len,records.values()))==expected
           and digest(canonical([shop,sid,profile,LOG,filters,trace]))==key)
    return items


def _merge(items):
    # An operation can be observed through multiple filters or repeated captures.
    # A second observation of the same provider ID is never another change.
    chosen = {}
    fields = ("day","local_time","time_ambiguous","campaign_id","group_id","ad_type","kind","source",
              "object_type","object_id","target_label","match_type","success","before_basis","after_basis")
    for item in items:
        key=item["event_id"]
        old=chosen.get(key)
        if old is not None:
            _check(all(old[k]==item[k] for k in fields))
            for k in ("before","after"):
                x,y=old[k],item[k]
                _check(x==y or (x is not None and y is not None and Decimal(x)==Decimal(y)))
            # Check all shared fields, not just the amount extracted for the
            # primary ledger. Preserve facts absent from a later projection so
            # a third observation cannot erase an earlier contradiction.
            prior,current=getattr(old,"_facts",{}),getattr(item,"_facts",{})
            _check(all(prior[k]==current[k] for k in prior.keys() & current.keys()))
            item=_Observation(old if old["received_at"]>=item["received_at"] else item)
            item._facts=prior|current
        chosen[key]=item
    return sorted(chosen.values(),key=lambda x:(x["local_time"],x["event_id"]),reverse=True)


def _select(items, start, end, channel, campaign, group, *, campaign_access=True):
    return [x for x in items
            if (not start or str(start)<=x['day']<=str(end))
            and (campaign_access or (group and x["group_id"]==group and x["kind"]=="bid"
                 and x["object_type"] in ("keyword","target","auto_target","product_target","group")))
            and (not channel or x['ad_type']==channel)
            and (not campaign or x["campaign_id"]==campaign)
            and (not group or x["group_id"]==group
                 or (x["group_id"] is None and x['object_type']=='campaign'))]


def _plan(catalog):
    """A prefix of complete events, including all their conflicting observations."""
    _check(bool(catalog))
    count,complete,newest,total,observed=catalog[0][:5]
    if not count:
        return None
    _check(complete is True and newest)
    if total is None:
        # An empty query still needs a real receipt before it can say no record.
        return count,0,0,{newest:None},{}
    _check(0<total<=observed and len(catalog)==min(total,_MAX_ITEMS))
    selected={}
    keys={}
    cost=0
    for entry in catalog:
        key,clock,consistent,ids,sizes=entry[5:]
        _check(consistent is True and key and key not in keys and clock and ids and len(ids)==len(sizes))
        batch=dict(zip(ids,sizes))
        _check(len(batch)==len(ids) and all(v>0 for v in sizes))
        extra=sum(size for cap,size in batch.items() if cap not in selected)
        if cost+extra>_MAX_INPUT or len(selected.keys()|batch.keys())>_MAX_CAPTURES:
            break
        cost+=extra
        selected.update(batch)
        keys[key]=clock
    return count,total,observed,selected,keys


def _history(db,scope,base,start,end,channel,campaign,group):
    campaign_access=base.get("campaign_access",True)
    args=dict(store=scope[0],sid=scope[1],profile=scope[2],start=start,end=end,channel=channel,
              campaign=campaign,group=group,limit=_MAX_ITEMS,campaign_access=campaign_access)
    plan=_plan(db.execute(_CATALOG,args).fetchall())
    if plan is None:
        return dict(base,reason="missing_execution_receipts")
    count,total,observed,selected,keys=plan
    if not selected:
        return dict(base,reason="receipt_too_large",truncated=True)
    captures=db.execute(_CAPTURES,(*scope,list(selected))).fetchall()
    _check(len(captures)==len(selected) and {c[0] for c in captures}==selected.keys()
           and all(selected[c[0]] in (None,c[7]) for c in captures))
    if sum(c[7] for c in captures)>_MAX_INPUT:
        return dict(base,reason="receipt_too_large",truncated=True)
    params=(scope[0],list(selected))
    pages=defaultdict(list)
    records=defaultdict(lambda:defaultdict(list))
    for key,*values in db.execute(_PAGES,params):
        pages[key].append(tuple(values))
    for key,n,*values in db.execute(_ROWS,params):
        records[key][n].append(tuple(values))
    union=_merge(item for c in captures for item in _verified(scope,c,pages[c[0]],records[c[0]]))
    matches=_select(union,start,end,channel,campaign,group,campaign_access=campaign_access)
    items=[x for x in matches if x["event_id"] in keys]
    _check(len(items)==len(keys) and all(keys[x["event_id"]]==x["local_time"] for x in items))
    if len(keys)==total:
        _check(len(matches)==total)
    last=max(c[4] for c in captures)
    truncated=len(items)<total
    return dict(base,status="partial" if truncated else "ready",total=total,
                first_day=min((r["day"] for r in items),default=None),
                last_day=max((r["day"] for r in items),default=None),observed_at=last,
                after_release=last>base["published_at"],truncated=truncated,
                items=items,captures=count,verified_captures=len(captures),
                unique_events=total,repeated_observations=observed-total)


def read(db,ctx,start=None,end=None,channel=None,campaign=None,group=None,profile=None,*,campaign_access=True):
    # The legacy "all dates" caller expects null filters in the response. Its
    # actual business dates still belong to the requested product release.
    # A later receipt may verify an in-range event, never add a later day.
    if start is None and end is None:
        first,last=ctx["first"],ctx["last"]
    elif start is None or end is None or not 0<=(end-start).days<366:
        raise HTTPException(422,"invalid_report_period_or_window")
    elif not ctx["first"]<=start<=end<=ctx["last"]:
        raise HTTPException(409,"outside_release_scope")
    else:
        first,last=start,end
    base=dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage=ctx["stage"],
              timezone=PT.key,source="lingxing-mcp", independent_snapshot=True,historical_metrics=False,
              published_at=ctx["published"],observed_at=None,after_release=None,
              start_date=start,end_date=end,first_day=None,last_day=None,ad_type=channel,
              campaign_id=campaign,group_id=group,truncated=False,total=0,items=[],status="unavailable")
    if not campaign_access:
        if not (campaign and group and start and end):
            raise HTTPException(403,"缺少组内复盘范围。")
        base["campaign_access"]=False
    if db.info.dbname!=DATABASE or db.execute("SELECT to_regclass('lx_source.ad_capture') IS NOT NULL").fetchone()!=(True,):
        return dict(base,reason="missing_source_schema")
    scope=bound(db)
    require(scope[:2]==(ctx['store_id'],ctx['sid']) and scope[0].lower()==STORE
            and ctx['stage']=='preview',"store_not_authorized")
    if profile and profile!=scope[2]:
        return dict(base,reason="outside_profile")
    try:
        return _history(db,scope,base,first,last,channel,campaign,group)
    except (InvalidEvidence,TypeError,ValueError,KeyError,OverflowError,IndexError):
        return dict(base,reason="invalid_execution_receipt")


def _authorized_scope(db,ctx,profile,campaign,group,start,end,ad_type,*,product=None):
    """A shared campaign can contain a separately provable pilot group."""
    from v6_campaigns import require_focus_group
    options={"product":product} if product is not None else {}
    try:
        return require_focus_group(db,ctx,profile,campaign,group,start,end,
                                   ad_type=ad_type,campaign_wide=True,**options),True
    except HTTPException as exc:
        if exc.status_code!=403:
            raise
    # The narrower query has to prove every dated group membership itself.
    return require_focus_group(db,ctx,profile,campaign,group,start,end,
                               ad_type=ad_type,campaign_wide=False,**options),False


def _attach_native(db,ctx,profile,data):
    """A targeted roster alone cannot grant access to an account log."""
    from v6_group_sources import enabled
    if (not enabled(ctx) or data.get("ad_type")!="SP" or not data.get("group_id")
            or not data.get("campaign_id") or not data.get("start_date") or not data.get("end_date")
            or type(data.get("campaign_access")) is not bool):
        return data
    from psycopg import Error as DatabaseError
    from v6_campaigns import require_focus_group
    from v6_native_operations import read as native
    campaign,group=data["campaign_id"],data["group_id"]
    start,end=data["start_date"],data["end_date"]
    access=data["campaign_access"]
    try:
        with db.transaction():
            scope=bound(db)
            _check(scope==(ctx["store_id"],ctx["sid"],profile))
            # Campaign access was already proved without the targeted extension.
            # For a single group, recheck all dates using only account rosters.
            if not access:
                _check(require_focus_group(db,ctx,profile,campaign,group,start,end,
                       ad_type="SP",campaign_wide=False)==profile)
            # Only the campaign-authorized selector knows whether a repeated
            # Pacific hour affects this campaign. Do not query the registry
            # again or disclose account-wide days to a group-only reader.
            withheld=[]
            receipt_days=[]
            response=native(db,ctx,scope,start,end,campaign,group,campaign_access=access,
                            **({"withheld_days":withheld,"receipt_days":receipt_days} if access else {}))
            extra={}
            if receipt_days:
                _check(access and len(receipt_days)==(end-start).days+1 and
                       all(v["day"]==str(start+timedelta(days=i)) and len(v["parts"])==7
                           for i,v in enumerate(receipt_days)))
                complete=[v["day"] for v in receipt_days
                          if all(p["status"] in ("captured","empty") for p in v["parts"])]
                _check(complete==([] if response is None else response["days"]))
                extra["native_receipt_days"]=receipt_days
            if withheld:
                _check(access and len(withheld)<=(end-start).days+1 and
                       all(isinstance(v,str) for v in withheld) and withheld==sorted(set(withheld)))
                for value in withheld:
                    day=date.fromisoformat(value)
                    lo,hi=bounds(day)
                    _check(str(day)==value and start<=day<=end and hi-lo==timedelta(hours=25)
                           and hi<=ctx["published"] and (response is None or value not in response["days"]))
                extra["native_withheld_days"]=withheld
            if response is None:
                return dict(data,**extra) if extra else data
            _check(response["source"]=="lingxing-openapi" and response["observed_at"]<=ctx["published"]
                   and all(response[k]==data[k] for k in ("store_id","stage","release_id","timezone",
                       "published_at","ad_type","start_date","end_date","campaign_id","group_id","campaign_access")))
            return dict(data,native_operations=response,**extra)
    except HTTPException as exc:
        if exc.status_code==403:
            return data
        raise
    except (InvalidEvidence,DatabaseError,ArithmeticError,TypeError,ValueError,KeyError,IndexError):
        return dict(data,native_operations_error="invalid_operation_receipt")


def _attach_timing(db,ctx,profile,data):
    """An unusable observation may not erase a verified operation ledger."""
    if (not data.get("campaign_access") or data.get("ad_type")!="SP" or not data.get("start_date")
            or data["start_date"]!=data["end_date"] or not data.get("campaign_id") or not data.get("group_id")):
        return data
    from v6_focus_timing import read as observations
    from psycopg.errors import QueryCanceled
    # OpenAPI configuration can be present even on days without an MCP
    # timing roster. Bind configuration to the selected day and publication
    # independently of either operation ledger.
    if ctx.get("release_kind")=="focus" and data.get("campaign_access") is True:
        from v6_focus_day_budget import read as day_budget
        from psycopg import Error as DatabaseError
        try:
            with db.transaction():
                stamp=day_budget(db,ctx,profile,data["campaign_id"],data["group_id"],data["start_date"])
                if stamp is not None:
                    _check(stamp["campaign_id"]==data["campaign_id"] and stamp["group_id"]==data["group_id"]
                           and stamp["release_id"]==ctx["release_id"] and stamp["source"]=="lingxing-openapi"
                           and stamp["basis"]=="day_snapshot" and stamp["day"]==str(data["start_date"])
                           and stamp["rule_definition"] is None)
                    data=dict(data,day_budget=stamp)
        except (DatabaseError,InvalidEvidence,HTTPException,TypeError,KeyError,ValueError,ArithmeticError):
            data=dict(data,day_budget_error="unverified_snapshot")
    try:
        with db.transaction():
            info=observations(db,ctx,profile,data["campaign_id"],data["group_id"],data["start_date"])
            _check(info["day"]==str(data["start_date"]) and info["timezone"]==PT.key
                   and info["campaign_id"]==data["campaign_id"] and info["group_id"]==data["group_id"]
                   and info["ad_type"]=="SP" and info["basis"]=="campaign_snapshot")
    except (InvalidEvidence,QueryCanceled,ArithmeticError,TypeError,ValueError,KeyError,IndexError):
        return dict(data,timing_error="invalid_timing_receipt")
    return dict(data,timing_observations=info)


def _attach_coverage(db,ctx,profile,data):
    """Receipt dates belong to this authorized group and this snapshot only."""
    if (ctx.get("release_kind")!="focus" or data.get("ad_type")!="SP" or not data.get("group_id")
            or not data.get("campaign_id") or type(data.get("campaign_access")) is not bool
            or not data.get("start_date") or not data.get("end_date")):
        return data
    from v6_operation_coverage import coverage
    from psycopg.errors import QueryCanceled
    try:
        with db.transaction():
            scope=(ctx["store_id"],ctx["sid"],profile)
            _check(scope==bound(db) and data["store_id"]==scope[0] and data["release_id"]==ctx["release_id"])
            dates=coverage(db,scope,data["start_date"],data["end_date"],data["campaign_id"],
                           campaign_access=data["campaign_access"])
            _check(len(dates)==(data["end_date"]-data["start_date"]).days+1 and
                   all(x["day"]==(data["start_date"]+timedelta(days=i)).isoformat()
                       and set(x)=={"day","budget","bid"} and (data["campaign_access"] or x["budget"] is None)
                       for i,x in enumerate(dates)))
    except (InvalidEvidence,QueryCanceled,ArithmeticError,TypeError,ValueError,KeyError,IndexError):
        return dict(data,coverage_error="invalid_operation_coverage")
    return dict(data,amount_receipts=dates)


@router.get("/execution-evidence")
def execution_evidence(request:Request,store_id:str,release_id:int=Query(gt=0,lt=2**63),
                       start_date:date|None=None,end_date:date|None=None,ad_type:str|None=None,
                       campaign_id:str|None=None,group_id:str|None=None,profile_id:str|None=None,
                       parent_asin:str|None=None,child_asin:str|None=None,category:Category="ALL"):
    import v6_focus
    params=request.query_params
    if (set(params)-{"store_id","release_id","start_date","end_date","ad_type","campaign_id","group_id","profile_id",
                     "parent_asin","child_asin","category"}
            or len(params)!=len(params.multi_items()) or params.get("release_id")!=str(release_id)
            or any(i is not None and not _ID.fullmatch(i) for i in (campaign_id,group_id,profile_id))
            or group_id and not campaign_id or ad_type and ad_type not in {"SP","SB","SD"}
            or (start_date is None)!=(end_date is None)
            or start_date and not 0<=(end_date-start_date).days<366):
        raise HTTPException(422,"请核对版本、日期和广告对象。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权访问这家店铺。")
    product=None
    if {"parent_asin","child_asin","category"} & set(params):
        if (not v6_focus.independent() or not (parent_asin or child_asin) or parent_asin=="" or child_asin==""
                or not v6_focus.allowed(parent_asin,child_asin)):
            raise HTTPException(403,"仅可读取所选试点商品已核实的来源组操作。")
        product=dict(parent_asin=parent_asin,child_asin=child_asin,category=category)
    with connect() as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=current(db,store_id,release_id=release_id)
        from v6_operation_view import attach
        if not v6_focus.active():
            base=read(db,ctx,start_date,end_date,ad_type,campaign_id,group_id,profile_id)
            return response(attach(db,ctx,base,profile_id))
        from v6_campaigns import focus_public
        profile_id,access=_authorized_scope(db,ctx,profile_id,campaign_id,group_id,start_date,end_date,ad_type,
                                            **({"product":product} if product is not None else {}))
        base=read(db,ctx,start_date,end_date,ad_type,campaign_id,group_id,profile_id,campaign_access=access)
        base["campaign_access"]=access
        # Capture counts are for the account, not this group.
        base.pop("captures",None)
        base.pop("verified_captures",None)
        data=attach(db,ctx,base,profile_id)
        if product is not None:
            data["product_scope"]=product
        data=_attach_coverage(db,ctx,profile_id,data)
        data=_attach_native(db,ctx,profile_id,data)
        return response(focus_public(_attach_timing(db,ctx,profile_id,data)))
