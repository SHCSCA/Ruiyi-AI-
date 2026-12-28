"""Read one SP configuration at the requested publication, never a historical rule.

The reporting-period product link and the observation-day ad roster are
independent proofs. A roster cannot unlock a report, or vice versa.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date,datetime
from typing import Literal
import re

from fastapi import APIRouter,HTTPException,Query,Request
from psycopg import Error as DatabaseError

from lx_contract import strict_loads
import v6_campaigns as campaigns
import v6_campaign_facts
from v6_context import current
from v6_data_routes import Category,public,response
from v6_deployment import DATABASE,STORE
import v6_focus as focus
from v6_group_sources import _verified
from v6_lingxing_pg import bound
from v6_mcp_product_routes import _members
from v6_metrics import InvalidEvidence,PT,decimal
from v6_operation_summary import _private,_safe
from v6_product_terms import focus_links
from v6_release import days,require
from v6_store import canonical,connect,digest,scope_of

router=APIRouter(prefix="/api/v2/ads")
_HASH=re.compile(r"[0-9a-f]{64}")
_CODE=re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,95}")
_NUMBER=re.compile(r"[0-9]{1,24}(?:[.][0-9]{1,18})?")
_CAMPAIGN=(48,50)
_GROUP=(48,49,50,51,52)
_FIELDS={48:"campaign_id",49:"ad_group_id",50:"ad_id",51:"keyword_id",52:"target_id"}
_DENIED="未核实此商品在所选期间的广告关联。"
_BAD=(InvalidEvidence,ValueError,TypeError,ArithmeticError,AttributeError,IndexError,KeyError,RecursionError)

# For #50 look up every sibling, including archived ads, null ASINs and
# records missing a group. Do not preselect a product, SKU or state. The
# optional group clause also catches a group bound to a different campaign.
_ROWS="""
    SELECT o.page_no,o.row_no,p.row_count,p.observed_at,o.raw_payload::text
    FROM v6.ods_record o JOIN v6.ods_response p USING(batch_id,page_no)
    WHERE o.batch_id=%(batch)s AND (
      (o.raw_payload->>'campaign_id'=%(campaign)s AND
        (%(whole)s OR o.raw_payload->>'ad_group_id'=%(group)s))
      OR (%(roster)s AND %(group)s::text IS NOT NULL AND o.raw_payload->>'ad_group_id'=%(group)s))
    ORDER BY o.page_no,o.row_no
"""


def _check(ok):
    require(ok,"invalid_focus_settings")


def _id(value):
    _check(type(value) in (str,int) and campaigns.ID.fullmatch(str(value)))
    return str(value)


def _aware(stamp):
    return isinstance(stamp,datetime) and stamp.utcoffset() is not None


def _scope(db,ctx,q):
    if (not focus.independent() or db.info.dbname!=DATABASE or ctx.get("release_kind")!="focus"
            or ctx["stage"]!="preview" or ctx["store_id"].lower()!=STORE
            or q.store_id.lower()!=STORE or ctx["release_id"]!=q.release_id
            or not focus.MIN_RELEASE<=q.release_id<=focus.MAX_RELEASE or q.ad_type!="SP"
            or not (q.parent_asin or q.child_asin) or q.unassigned
            or not focus.allowed(q.parent_asin,q.child_asin)):
        raise HTTPException(403,_DENIED)
    scope=bound(db)
    if (scope[:2]!=(ctx["store_id"],ctx["sid"]) or ctx["scope_id"]!=focus.data_scope(ctx["sid"])
            or q.profile_id not in (None,scope[2]) or scope[2] in (q.campaign_id,q.ad_group_id)):
        raise HTTPException(403,_DENIED)
    _verified(ctx)
    _check(_aware(ctx["published"]) and _id(scope[2]) and _id(q.campaign_id)
           and (q.ad_group_id is None or _id(q.ad_group_id)))
    if not ctx["first"]<=q.start_date<=q.end_date<=ctx["last"] or (q.end_date-q.start_date).days>=365:
        raise HTTPException(409,"日期不在该商品版本内。")
    return scope


def _link_proof(ctx,q,period,refs,supplements,day,cid,gid,advertised,chosen):
    _check(day in period and day in ctx["batches"] and cid==q.campaign_id and _id(gid)
           and q.ad_group_id in (None,gid) and chosen and set(chosen)<=set(advertised)<=focus.CHILDREN
           and (not q.parent_asin or set(chosen)<=focus.members(q.parent_asin))
           and (not q.child_asin or set(chosen)=={q.child_asin}))
    ref=refs[day]
    if day in supplements:
        s=supplements[day]
        _check(ref.state not in campaigns.OK and s["row_count"]>0
               and not any(s.get(k) for k in ("targeted_children","partial","pending"))
               and _HASH.fullmatch(s["capture_id"]) and _HASH.fullmatch(s["manifest_sha256"])
               and _aware(s["first_seen"]) and _aware(s["last_seen"]) and s["first_seen"]<=s["last_seen"])
        if s["last_seen"]>ctx["published"]:
            return None
        proof=s["capture_id"],s["manifest_sha256"]
    else:
        _check((ref.day,ref.endpoint,ref.variant)==(day,campaigns.PRODUCT,"")
               and ref.state=="captured" and ref.source=="response" and _HASH.fullmatch(ref.batch_id)
               and _HASH.fullmatch(ref.scope_id) and ref.rows>0 and _aware(ref.received_at)
               and _aware(ref.first_received_at) and ref.first_received_at<=ref.received_at<=ctx["published"])
        proof=ref.batch_id,ref.scope_id
    return proof


def _report(db,ctx,q):
    """Require at least one independently confirmed association in the displayed period.

    A shared campaign may still contain an exclusive pilot group. Group-only
    or ASIN-targeted originals never broaden access to an account snapshot.
    """
    period=days(q.start_date,q.end_date)
    for wide in ((True,False) if q.ad_group_id else (True,)):
        links,refs,supplements=focus_links(db,ctx,q.profile_id,period,q,campaign_wide=wide)
        proofs=[]
        for (day,cid,gid),(advertised,chosen) in sorted(links.items()):
            proof=_link_proof(ctx,q,period,refs,supplements,day,cid,gid,advertised,chosen)
            if proof is None:
                continue
            proofs.append([str(day),gid,proof])
        if proofs:
            return wide,digest(canonical(proofs))
    raise HTTPException(403,_DENIED)


def _grade(s,ep,scope,ctx):
    if s is None:
        return "missing"
    expected=scope_of(campaigns.PATHS[ep],{"sid":scope[1]})
    expected["profile_id"]=scope[2]
    if (s.state not in campaigns.OK or s.source!="response" or s.scope!=expected
            or (s.profile,s.endpoint,s.variant)!=(scope[2],ep,"") or not _HASH.fullmatch(s.batch)
            or type(s.rows) is not int or s.rows<0 or (s.rows==0)!=(s.state=="empty")
            or not s.page_times or len(s.page_times)!=s.pages or not all(map(_aware,s.page_times))
            or tuple(sorted(s.page_times))!=s.page_times or s.first_received_at!=s.page_times[0]
            or s.received_at!=s.page_times[-1] or s.received_at>ctx["published"]
            or s.first_received_at.astimezone(PT).date()!=s.received_at.astimezone(PT).date()):
        return "unverified"
    return s.state


def _checked_rows(s,scope,q,records):
    seen=set()
    positions=set()
    for page,ordinal,size,seen_at,payload in records:
        _check(type(page) is int and 1<=page<=s.pages and type(ordinal) is int and 1<=ordinal<=size<=s.rows
               and (page,ordinal) not in positions and seen_at==s.page_times[page-1])
        positions.add((page,ordinal))
        row=strict_loads(payload)
        _check(isinstance(row,dict) and _id(row["profile_id"])==scope[2]
               and _id(row["campaign_id"])==q.campaign_id and _id(row.get("sid",scope[1]))==str(scope[1])
               and row.get("currency_code") in (None,"USD") and row.get("sponsored_type","sp") in ("sp","SP"))
        if s.endpoint!=48:
            gid=_id(row["ad_group_id"])
            _check(s.endpoint==50 or gid==q.ad_group_id)
        entity=_id(row[_FIELDS[s.endpoint]])
        _check(entity not in seen and len(seen)<s.rows)
        seen.add(entity)
        yield row,seen_at


def _rows(db,s,scope,q):
    args=dict(batch=s.batch,campaign=q.campaign_id,group=q.ad_group_id,
              whole=s.endpoint in (48,50),roster=s.endpoint==50)
    from v6_settings_reuse import sql as settings_read
    yield from _checked_rows(s,scope,q,db.execute(settings_read(db,_ROWS),args))


def _roster_selection(db,ctx,q,day):
    all_children,_=_members(db,ctx,campaigns.Options(ad_type="SP"),day,day)
    _check(all(d==day and a in focus.members(p) for (d,a),p in all_children.items()))
    if q.category!="ALL":
        selected,_=_members(db,ctx,q,day,day)
        _check(all(all_children.get(k)==p for k,p in selected.items()))
    else:
        selected={k:p for k,p in all_children.items() if campaigns._matches(q,k[1],p)}
    return all_children,selected


def _owner(db,ctx,scope,q,s,day,wide):
    """Use #50 and the corresponding immutable 28-child release batch.

    Missing, null and non-pilot children invalidate exclusivity, even when
    the item was paused. The selection predicate is applied only afterwards.
    """
    all_children,selected=_roster_selection(db,ctx,q,day)
    matched=False
    exclusive=True
    for row,_ in _rows(db,s,scope,q):
        asin=row["asin"]
        valid=isinstance(asin,str) and (day,asin) in all_children
        in_scope=not q.ad_group_id or _id(row["ad_group_id"])==q.ad_group_id
        if not valid:
            wide=False
            if in_scope:
                exclusive=False
        elif in_scope and (day,asin) in selected:
            matched=True
    return bool(wide and matched),bool(q.ad_group_id and exclusive and matched)


def _amount(v):
    if v is None:
        return None
    _check(_NUMBER.fullmatch(str(v)))
    return format(decimal(v,"setting"),"f")


def _code(v):
    if v is None:
        return None
    _check(isinstance(v,str) and _CODE.fullmatch(v))
    return v


def _expression(value,private):
    if value is None or value=="":
        return None
    parts=strict_loads(value) if isinstance(value,str) else value
    _check(isinstance(parts,list) and len(parts)<=64)
    result=[]
    for part in parts:
        kind=_code(part["type"])
        _check(kind)
        if part.get("value") is not None:
            term=_safe(part["value"],private)
            if not term:
                return None
            kind+=" = "+term
        result.append(kind)
    return " · ".join(result) or None


def _project(ep,row,stamp,profile):
    item=dict(state=_code(row["state"]),serving_status=_code(row["serving_status"]),observed_at=stamp)
    if ep==48:
        bidding=row["bidding"]
        if isinstance(bidding,str):
            bidding=strict_loads(bidding)
        _check(isinstance(bidding,dict))
        changes=bidding.get("adjustments") or []
        _check(isinstance(changes,list) and len(changes)<=64)
        placements={}
        for value in changes:
            predicate=_code(value["predicate"])
            _check(predicate and predicate not in placements)
            placements[predicate]=_amount(value["percentage"])
        daily=row.get("daily_budget")
        if daily in (None,""):
            daily=row.get("budget")
        return dict(item,daily_budget=_amount(daily) if daily!="" else None,strategy=v6_campaign_facts.strategy(bidding.get("strategy")),
                    campaign_facts=v6_campaign_facts.project(row,bidding),
                    premium_bid_adjustment=_amount(row.get("premium_bid_adjustment")),
                    placement_adjustments=[dict(placement=p,percentage=a) for p,a in placements.items()],
                    targeting_type=_code(row.get("targeting_type")))
    if ep==49:
        return dict(item,default_bid=_amount(row["default_bid"]))
    private=_private(row,profile)
    keyword=ep==51
    return dict(item,kind="keyword" if keyword else "target",target_id=_id(row[_FIELDS[ep]]),
                text=_safe(row["keyword_text"],private) if keyword else _expression(row["expression"],private),
                match_type=_code(row["match_type" if keyword else "expression_type"]),
                resolved_text=None if keyword else _expression(row.get("resolved_expression"),private),
                bid=_amount(row["bid"]))


def read(db,ctx,q,*,evidence_id=None):
    """Called in the same read-only repeatable-read transaction as current()."""
    scope=_scope(db,ctx,q)
    q=replace(q,profile_id=scope[2])
    wide,report=_report(db,ctx,q)
    roles=_GROUP if q.ad_group_id else _CAMPAIGN
    sources=campaigns.snapshots(db,ctx,q,endpoint_ids=set(roles),prefer_period=True)
    states={ep:dict(endpoint_id=ep,state="restricted",observed_at=None) for ep in roles}
    result=dict(store_id=scope[0],release_id=ctx["release_id"],published_at=ctx["published"],stage="preview",
                timezone=PT.key,currency="USD",source="lingxing-openapi",basis="snapshot",rule_definition=None,
                start_date=q.start_date,end_date=q.end_date,ad_type="SP",campaign_id=q.campaign_id,
                ad_group_id=q.ad_group_id,parent_asin=q.parent_asin,child_asin=q.child_asin,category=q.category,
                campaign_access=False,group_access=False,campaign=None,group=None,
                snapshot_date=None,outside_period=None,coverage=list(states.values()),
                status="unavailable",reason=None,page_size=q.page_size)
    chosen={}
    target_rows=[]

    def finish():
        target_rows.sort(key=lambda t:(t["kind"],int(t["target_id"])))
        # Pin the full authorized result, including its rejected/missing states
        # and exact source selection. Never send profile or account row counts.
        pin=digest(canonical(["sp-settings/1",scope,ctx["manifest_sha256"],report,
                              chosen,public(result),public(target_rows)]))
        if evidence_id is not None and evidence_id!=pin:
            raise HTTPException(409,"投放设置依据已更新，请重新打开。")
        offset=(q.page-1)*q.page_size
        if q.page>1 and offset>=len(target_rows):
            raise HTTPException(409,"该设置页已超出范围。")
        result.update(evidence_id=pin,items=target_rows[offset:offset+q.page_size],page=q.page,
                      total=len(target_rows),has_more=len(target_rows)>offset+q.page_size)
        return campaigns.focus_public(result)

    roster=sources.get((scope[2],50,""))
    state=_grade(roster,50,scope,ctx)
    if state!="captured":
        states[50]["state"]=state
        result["reason"]="snapshot_missing" if state=="missing" else "snapshot_unverified"
        return finish()
    day=roster.received_at.astimezone(PT).date()
    if day not in ctx["batches"] or not ctx["first"]<=day<=ctx["last"]:
        states[50]["state"]="outdated"
        result["reason"]="snapshot_unverified"
        return finish()
    try:
        campaign,group=_owner(db,ctx,scope,q,roster,day,wide)
    except _BAD:
        states[50]["state"]="unverified"
        result["reason"]="snapshot_unverified"
        return finish()
    if not (campaign or group):
        result["reason"]="ownership_unverified"
        return finish()
    chosen["50"]=roster.batch
    states[50].update(state="captured",observed_at=roster.received_at)
    result.update(snapshot_date=day,outside_period=not q.start_date<=day<=q.end_date,
                  campaign_access=campaign,group_access=group)
    for ep in roles:
        if ep==50 or not (campaign if ep==48 else group):
            continue
        source=sources.get((scope[2],ep,""))
        card=states[ep]
        card["state"]=_grade(source,ep,scope,ctx)
        if card["state"] not in campaigns.OK:
            continue
        if source.received_at.astimezone(PT).date()!=day:
            card["state"]="outdated"
            continue
        # Do not publish a partial projection from one endpoint. An invalid
        # keyword projection cannot invalidate a separately verified bid.
        try:
            values=[_project(ep,row,stamp,scope[2]) for row,stamp in _rows(db,source,scope,q)]
            _check(not (source.state=="empty" and values) and (ep not in (48,49) or len(values)<=1))
        except _BAD:
            card["state"]="unverified"
            continue
        chosen[str(ep)]=source.batch
        card.update(state=source.state if values or source.state=="empty" else "no_match",
                    observed_at=source.received_at)
        if ep in (48,49):
            result["campaign" if ep==48 else "group"]=values[0] if values else None
        else:
            target_rows.extend(values)
    complete=all(card["state"]=="captured" or ep in (51,52) and card["state"] in ("empty","no_match")
                 for ep,card in states.items())
    result.update(status="ready" if complete else "partial",reason=None if complete else "partial_settings")
    return finish()


_TEMPLATE_DAY="""
    SELECT t.report_day, a.receipt_id, r.acquired_at
    FROM lx_source.timing_run t
    JOIN lx_source.timing_member m USING(store_id,run_id)
    JOIN lx_source.ad_capture c USING(store_id,capture_id)
    JOIN lx_source.ad_row a USING(store_id,capture_id)
    JOIN lx_source.receipt r USING(store_id,receipt_id)
    WHERE t.store_id=%s AND t.sid=%s AND t.profile_id=%s
      AND t.report_day BETWEEN %s AND %s AND t.finished_at<=%s
      AND t.phase IN ('hour','refresh') AND t.error_code IS NULL AND m.ordinal=1
      AND c.tool_id='ad_campaign_report' AND a.campaign_id=%s AND a.group_id IS NULL
      AND t.started_at<=r.acquired_at AND r.acquired_at<=t.finished_at
    ORDER BY r.acquired_at DESC LIMIT 2
"""


def _timing(db,ctx,q,settings):
    """Latest verified association in this selection. Never claim the actual rule body."""
    from v6_focus_timing import _read,_supplement,_standalone,TEMPLATE_FIELDS
    from v6_ad_pulse import _hour
    if not settings["campaign_access"]:
        raise HTTPException(403,_DENIED)
    scope=_scope(db,ctx,q)
    rows=db.execute(_TEMPLATE_DAY,(*scope,q.start_date,q.end_date,ctx["published"],q.campaign_id)).fetchall()
    ref=_supplement(db,ctx,scope,q.campaign_id,q.start_date,q.end_date)
    standalone=ref is not None and (not rows or _hour(ref[2])>_hour(rows[0][2]))
    if not rows and not standalone:
        return None
    day,key,at=ref[:3] if standalone else rows[0]
    _check(standalone or len(rows)<2 or rows[1][2]!=at)
    _check(_HASH.fullmatch(key) and _aware(at) and day==at.astimezone(PT).date()
           and q.start_date<=day<=q.end_date and at<=ctx["published"])
    # The roster for a different day, or a targeted one-group receipt,
    # cannot authorize this date's campaign-level data.
    try:
        wide,_=_report(db,ctx,replace(q,start_date=day,end_date=day,profile_id=scope[2]))
    except HTTPException as exc:
        if exc.status_code==403:
            return None
        raise
    if not wide:
        return None
    if standalone:
        newest=_standalone(db,scope,q.campaign_id,ref)
    else:
        observed=_read(db,scope,q.campaign_id,day,ctx["published"])
        if not observed["observations"]:
            return None
        newest=observed["observations"][0]
    _check(newest["observed_at"]==at.astimezone(PT).isoformat(timespec="seconds"))
    records=[{k:r.get(k) for k in TEMPLATE_FIELDS} for r in newest["templates"]]
    value=dict(source="lingxing-mcp",basis="observed_binding",day=day,received_at=at,
               templates=records,rule_definition=None)
    if standalone:
        value.update(phase="snapshot",status="partial")
    value["evidence_id"]=digest(canonical(["observed-template/1",settings["evidence_id"],key,public(value)]))
    return campaigns.focus_public(value)


@router.get("/focus-settings")
def settings(request:Request,store_id:str,release_id:int,start_date:date,end_date:date,
             ad_type:Literal["SP"],campaign_id:str,ad_group_id:str|None=None,profile_id:str|None=None,
             parent_asin:str|None=None,child_asin:str|None=None,category:Category="ALL",
             page:int=Query(1,ge=1,le=100000000),page_size:int=Query(25,ge=1,le=100),evidence_id:str|None=None,
             include_timing:Literal["1"]|None=None):
    params=request.query_params
    allowed={"store_id","release_id","start_date","end_date","ad_type","campaign_id","ad_group_id","profile_id",
             "parent_asin","child_asin","category","page","page_size","evidence_id","include_timing"}
    if (not focus.independent() or store_id.lower()!=STORE or not focus.MIN_RELEASE<=release_id<=focus.MAX_RELEASE
            or not (parent_asin or child_asin) or not focus.allowed(parent_asin,child_asin)):
        raise HTTPException(403,_DENIED)
    if (set(params)-allowed or len(params.multi_items())!=len(params) or params["release_id"]!=str(release_id)
            or params["start_date"]!=str(start_date) or params["end_date"]!=str(end_date)
            or not 0<=(end_date-start_date).days<365 or "" in (parent_asin,child_asin)
            or any(v is not None and not campaigns.ID.fullmatch(v) for v in (profile_id,campaign_id,ad_group_id))
            or (page>1 or include_timing) and not evidence_id or evidence_id is not None and not _HASH.fullmatch(evidence_id)):
        raise HTTPException(422,"请核对商品、活动、广告组、日期和页码。")
    q=campaigns.Options(store_id=store_id,release_id=release_id,start_date=start_date,end_date=end_date,
                        ad_type=ad_type,profile_id=profile_id,campaign_id=campaign_id,ad_group_id=ad_group_id,
                        parent_asin=parent_asin,child_asin=child_asin,category=category,page=page,page_size=page_size)
    try:
        with connect() as db,db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            ctx=current(db,store_id,release_id=release_id)
            data=read(db,ctx,q,evidence_id=evidence_id)
            if include_timing:
                data["timing_binding"]=_timing(db,ctx,q,data)
            return response(data)
    except InvalidEvidence as exc:
        if str(exc)=="store_not_authorized":
            raise HTTPException(403,_DENIED) from None
        if str(exc) in ("focus_release_unavailable","release_unavailable"):
            raise HTTPException(409,"商品版本不可用，请刷新。") from None
        raise HTTPException(503,"投放设置依据核验失败。") from None
    except (DatabaseError,*_BAD):
        raise HTTPException(503,"投放设置暂不可用。") from None
