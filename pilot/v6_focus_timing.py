"""Read one authorized SP campaign's template observations on one Pacific day.

The caller owns the request's repeatable-read transaction. A snapshot can show
a configuration then observed, never a schedule or an execution event.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta, timezone
from itertools import groupby
import re

from fastapi import HTTPException
from psycopg import Error as DatabaseError

import v6_ad_pulse as pulse
import v6_campaigns as campaigns
import v6_campaign_facts
import v6_focus as focus
import v6_timing_routes as timing
from v6_deployment import DATABASE
from v6_lingxing_read import CAMPAIGN, request
from v6_metrics import InvalidEvidence, PT, bounds
from v6_operation_summary import _safe
from v6_pc_capture import _ROSTER
from v6_release import require
from v6_store import canonical, digest


# _ROSTER compares the whole indexed roster to the original page by ordinal
# and checks the receipt SHA in PG. Only the requested campaign has fields.
_OBSERVATIONS=f"""
    WITH checked AS ({_ROSTER})
    SELECT p.*,a.row_no,
           CASE WHEN a.row_no IS NOT NULL THEN jsonb_build_object(
             'channel',a.raw_payload->'sponsored_type','state',a.raw_payload->'state',
             'serving_status',a.raw_payload->'serving_status','service_status',a.raw_payload->'service_status',
             'budget_type',a.raw_payload->'budget_type','daily_budget',a.raw_payload->'daily_budget',
             'budget',a.raw_payload->'budget','base',a.raw_payload->'timing_base_value',
             'templates',a.raw_payload->'applied_templates','adjustments',a.raw_payload#>'{{bidding,adjustments}}',
             'start_date',a.raw_payload->'start_date','end_date',a.raw_payload->'end_date',
             'last_over_budget_at',a.raw_payload->'last_over_budget_at',
             'bidding',jsonb_build_object('strategy',a.raw_payload#>'{{bidding,strategy}}',
                 'shopperCohortBidding',a.raw_payload#>'{{bidding,shopperCohortBidding}}'),
             'surplus_budget',jsonb_build_object('spends',a.raw_payload#>'{{surplus_budget,spends}}',
                 'surplus_budget',a.raw_payload#>'{{surplus_budget,surplus_budget}}',
                 'is_over_budget',a.raw_payload#>'{{surplus_budget,is_over_budget}}'),
             'top',a.raw_payload->'placement_top','product',a.raw_payload->'placement_product_page',
             'rest',a.raw_payload->'placement_rest_of_search') END
    FROM checked p LEFT JOIN lx_source.ad_row a
      ON a.store_id=%s AND a.capture_id=p.capture_id AND a.page_no=p.page_no
      AND a.receipt_id=p.receipt_id AND a.campaign_id=%s
    WHERE p.capture_id=ANY(%s::text[])
    ORDER BY p.capture_id,p.page_no
"""
_HOUR=timedelta(hours=1)
_INSTALLED="SELECT to_regclass('lx_source.mcp_timing_supplement') IS NOT NULL"
_SUPPLEMENT_DAY="""
    SELECT s.report_day,a.receipt_id,r.acquired_at,s.capture_id,s.verified_at,s.release_id,m.published_at
    FROM lx_source.mcp_timing_supplement s
    JOIN v6.focus_manifest m ON m.release_id=s.release_id AND m.store_id=s.store_id AND m.sid=s.sid
         AND m.scope_id=%s AND m.last_day=s.report_day
    JOIN lx_source.ad_capture c ON c.store_id=s.store_id AND c.sid=s.sid AND c.profile_id=s.profile_id
         AND c.capture_id=s.capture_id AND c.first_day=s.report_day AND c.last_day=s.report_day
    JOIN lx_source.ad_row a ON a.store_id=c.store_id AND a.capture_id=c.capture_id
    JOIN lx_source.receipt r ON r.store_id=a.store_id AND r.receipt_id=a.receipt_id
    WHERE s.store_id=%s AND s.sid=%s AND s.profile_id=%s AND s.report_day BETWEEN %s AND %s
      AND s.release_id<%s AND s.verified_at<=%s AND m.published_at<=c.first_seen
      AND c.last_seen<=c.reviewed_at AND c.reviewed_at<=s.verified_at
      AND c.tool_id='ad_campaign_report' AND a.campaign_id=%s AND a.group_id IS NULL
      AND c.page_count BETWEEN 1 AND 2 AND c.expected BETWEEN 1 AND 400
      AND NOT EXISTS (SELECT FROM lx_source.timing_member t
                      WHERE t.store_id=s.store_id AND t.capture_id=s.capture_id)
    ORDER BY r.acquired_at DESC LIMIT 2
"""
_PREDICATES={"placementTop":"top","placementProductPage":"product",
             "placementRestOfSearch":"rest","siteAmazonBusiness":"business"}
_SERVING=("CAMPAIGN_OUT_OF_BUDGET","CAMPAIGN_PAUSED","CAMPAIGN_STATUS_ENABLED")
_TEMPLATE_CODES=("is_valid","base_value_type","range_type","base_strategy")
_TEMPLATE_NUMBERS=("base_bid","base_top_percentage","base_product_page_percentage",
                   "base_rest_search_percentage")
_BASIC_TEMPLATE=("name","template_type","status","timezone","start_date","end_date","base_budget")
TEMPLATE_FIELDS=(*_BASIC_TEMPLATE,*_TEMPLATE_CODES,*_TEMPLATE_NUMBERS)
_BAD=(InvalidEvidence,ValueError,TypeError,KeyError,IndexError,AttributeError,ArithmeticError)
_HIDDEN=re.compile(r"(?i)(?:[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}|[a-f0-9]{24,}|\d{10,})")


def _check(value):
    require(value,"invalid_focus_timing")


def _amount(values):
    """Return an explicit value only. A conflict or malformed input stays unknown."""
    known={timing._amount(x) for x in values if x not in (None,"")}
    if len(known)!=1 or None in known:
        return None
    return format(known.pop(),"f")


def _placements(fields):
    values={key:[fields.get(key)] for key in _PREDICATES.values()}
    adjustments=fields.get("adjustments")
    if isinstance(adjustments,list):
        for change in adjustments:
            if isinstance(change,dict) and change.get("predicate") in _PREDICATES:
                values[_PREDICATES[change["predicate"]]].append(change.get("percentage"))
    return {key:_amount(raw) for key,raw in values.items()}


def _snapshot(scope,cid,fields):
    store,_,profile=scope
    _check(isinstance(fields["channel"],str) and fields["channel"].lower()=="sp")
    specs=fields.get("templates")
    base=fields.get("base")
    row=(cid,digest(canonical([cid])),cid,profile,"US",store,"sp",True,specs,base)
    verified=timing._aggregate([row],store,profile,"SP",cid)
    private={profile,*(s["uuid"] for s in specs or [])}
    for spec in specs or []:
        for key in ("user_name","operator_name","operator","employee_name","remark"):
            label=spec.get(key)
            if isinstance(label,str) and label.strip():
                private.add(label.strip())
    templates=[]
    # _aggregate validates the whole roster, including unique template IDs,
    # but sorts and removes the IDs. Read the extra fields from their own
    # original object, never by matching a display name or array position.
    for spec in specs or []:
        item=timing._attributes(spec,private)
        name=_safe(item["name"],private)
        if name and _HIDDEN.search(name):
            name=None
        zone=_safe(item["timezone"],private)
        if zone and not re.fullmatch("[A-Za-z_]+(?:/[A-Za-z_+-]+){1,2}|UTC|PDT|PST",zone):
            zone=None
        budget=(verified["items"][0]["base_value"] if len(specs)==1 else _amount([spec.get("base_budget")]))
        numbers={k:_amount([spec.get(k)]) for k in _TEMPLATE_NUMBERS}
        templates.append(dict(name=name,status=item["status"],template_type=item["template_type"],
                              timezone=zone,start_date=item["start_date"],end_date=item["end_date"],
                              base_budget=budget if budget not in private else None,
                              **{k:item[k] for k in _TEMPLATE_CODES},
                              **{k:v if v not in private else None for k,v in numbers.items()}))
    templates.sort(key=lambda v:v["name"] or "")
    # An activity-level timing_base_value is not a bid and need not be
    # shared by multiple templates. Never use it to fill missing base_budget.
    serving=fields.get("serving_status")
    fallback=fields.get("service_status")
    if serving in (None,""):
        serving=fallback
    serving=serving if serving in _SERVING and fallback in (None,"",serving) else None
    state=fields.get("state")
    return dict(campaign_state=state if state in ("enabled","paused","archived") else None,
                serving_status=serving,budget_type="daily" if fields.get("budget_type")=="daily" else None,
                daily_budget=_amount([fields.get("daily_budget")]),budget=_amount([fields.get("budget")]),
                base_budget=templates[0]["base_budget"] if len(templates)==1 else None,
                campaign_facts=v6_campaign_facts.project(fields,fields.get("bidding"),hourly=True),
                placements=_placements(fields),templates=templates)


def _observation(scope,cid,run,records,pages):
    # A valid run includes one full TimingTactics roster, budget shards
    # partitioning that roster and one bid query. Close runs have no snapshot.
    _check(pulse._verified_hour(scope,run,records))
    first=[r for r in records if r[0]==1]
    _check(len(first)==len(pages)>0)
    expected={k for r in records if 1<r[0]<run.shards+2 for k in r[3]["campaign_id"]}
    seen=set()
    observed=None
    for original,p in zip(first,pages,strict=True):
        capture,filters,n,count,lo,hi,status,page,size,receipt,at,sha,attrs,valid,ids,ordinal,fields=p
        _check(valid is True and (capture,filters,n,count,lo,hi)==
               (original[1],original[3],original[5],original[4],original[6],original[7])
               and (page,size,receipt,at,sha)==original[8:13]
               and attrs==dict(query=dict(filters,page=page),at=at.astimezone(timezone.utc).isoformat())
               and len(ids)==size<=filters["length"] and (size or n==1)
               and status==("checked" if count else "empty"))
        found=False
        for ident,key in ids:
            _check(ident in expected and ident not in seen and key==digest(canonical([ident])))
            seen.add(ident)
            found|=ident==cid
        _check(found==(fields is not None)==(ordinal is not None))
        if found:
            _check(type(ordinal) is int and 1<=ordinal<=size+1 and not observed)
            observed=(at,dict(observed_at=at.astimezone(PT).isoformat(timespec="seconds"),
                              phase=run.phase,page=page,row=ordinal,**_snapshot(scope,cid,fields)))
    _check(seen==expected)
    # A later verified roster without this campaign is a real non-match.
    return observed or (first[-1][11],None)


def _supplement(db,ctx,scope,cid,first,last):
    """Locate only the requested campaign. A later release must cover verification."""
    if (ctx.get("release_kind")!="focus" or not focus.independent() or not ctx.get("effective_day")
            or last<ctx["effective_day"] or ctx["release_id"]<=focus.MIN_RELEASE):
        return None
    from v6_group_sources import _verified
    try:
        _verified(ctx)
        _check(scope[:2]==(ctx["store_id"],ctx["sid"]) and ctx["scope_id"]==focus.data_scope(scope[1])
               and ctx["first"]<=first<=last<=ctx["last"] and ctx["release_id"]<=focus.MAX_RELEASE)
        with db.transaction():
            if db.execute(_INSTALLED).fetchone()!=(True,):
                return None
            rows=db.execute(_SUPPLEMENT_DAY,(ctx["scope_id"],*scope,first,last,ctx["release_id"],
                                             ctx["published"],cid)).fetchall()
        if not rows:
            return None
        day,key,at,capture,verified,base,stamp=rows[0]
        _check((len(rows)==1 or rows[1][2]<at) and first<=day<=last and day in ctx["batches"]
               and day==at.astimezone(PT).date()==stamp.astimezone(PT).date()==verified.astimezone(PT).date()
               and focus.MIN_RELEASE<=base<ctx["release_id"] and stamp<=at<=verified<=ctx["published"]
               and all(re.fullmatch("[0-9a-f]{64}",k) for k in (capture,key)))
        return rows[0]
    except (*_BAD,DatabaseError):
        # An unavailable optional table must not discard a complete hourly run.
        return None


def _standalone(db,scope,cid,ref):
    """Verify every indexed row, page and original, even on a sibling page."""
    day,key,stamp,capture,verified,_,base_at=ref
    lo,hi=bounds(day)
    filters=request(CAMPAIGN,scope[2],day,day,ads_strategy=["TimingTactics"])
    del filters["page"]
    with db.transaction():
        pages=list(db.execute(_OBSERVATIONS,(*scope,CAMPAIGN,day,day,lo,hi,scope[0],cid,[capture])))
    _check(1<=len(pages)<=2)
    total,start,end=pages[0][3:6]
    _check(lo<=base_at<=start<=end<=verified and end<hi and type(total) is int and 1<=total<=400)
    trace,seen,found=[],set(),None
    prior=start
    for index,p in enumerate(pages,1):
        page,count,oid,at,sha,attrs,valid,ids,ordinal,fields=p[7:]
        _check(p[:7]==(capture,filters,len(pages),total,start,end,"checked") and valid is True
               and page==index and 1<=count==len(ids)<=200 and prior<=at<=end
               and (index!=1 or at==start) and (index!=len(pages) or at==end)
               and re.fullmatch("[0-9a-f]{64}",sha))
        prior=at
        utc=at.astimezone(timezone.utc).isoformat()
        _check(attrs==dict(query=dict(filters,page=page),at=utc)
               and oid==digest(canonical([scope[0],"lingxing-mcp",CAMPAIGN,sha,attrs])))
        trace.append([utc,sha])
        position=None
        for offset,(ident,identity) in enumerate(ids,1):
            _check(re.fullmatch("[1-9][0-9]{0,30}",ident) and ident not in seen
                   and identity==digest(canonical([ident])))
            seen.add(ident)
            if ident==cid:
                position=offset
        _check((position is not None)==(fields is not None)==(ordinal is not None))
        if position is not None:
            # A single unindexed summary row may precede the activity.
            _check((oid,at)==(key,stamp) and type(ordinal) is int and ordinal in (position,position+1))
            found=dict(observed_at=at.astimezone(PT).isoformat(timespec="seconds"),
                       phase="snapshot",page=page,row=ordinal,**_snapshot(scope,cid,fields))
    _check(found and len(seen)==total and capture==digest(canonical([*scope,CAMPAIGN,filters,trace])))
    return found


def _read(db,scope,cid,day,now,*,supplement=None):
    lo,hi=bounds(day)
    _check(now>=lo)
    stop=min(hi,pulse._hour(now))
    expected=(stop-lo)//_HOUR
    rows=db.execute(pulse._HOUR_PAGES,(*scope,day,day,lo,hi,now))
    candidates=[]
    for header,parts in groupby(rows,key=lambda r:r[:13]):
        run=pulse.Run(*header[1:])
        records=[r[13:] for r in parts]
        if (run.day==day and run.phase in ("hour","refresh") and run.error is None and
                run.received and lo<=run.started<=run.received<=run.finished<=now and run.finished<hi and records):
            candidates.append((run,records))
    by_capture=defaultdict(list)
    if candidates:
        keys=list({records[0][1] for _,records in candidates})
        for page in db.execute(_OBSERVATIONS,(*scope,CAMPAIGN,day,day,lo,hi,scope[0],cid,keys)):
            by_capture[page[0]].append(page)
    slots={}
    bad=False
    for run,records in candidates:
        try:
            at,observation=_observation(scope,cid,run,records,by_capture[records[0][1]])
            _check(lo<=at<hi and at<=now)
            slot=pulse._hour(at)
            if observation is not None:
                observation["is_open_hour"]=slot==stop
            prior=slots.get(slot)
            if prior is None or at>prior[0]:
                slots[slot]=(at,observation,False)
            elif at==prior[0] and prior[1]!=observation:
                slots[slot]=(at,None,True)
        except _BAD:
            bad=True
    latest={k:r for k,(_,r,tie) in slots.items() if not tie}
    observations=[item for _,item in sorted(latest.items(),reverse=True) if item is not None]
    covered=sum(slot<stop for slot in latest)
    observed=sum(not item["is_open_hour"] for item in observations)
    status=("unavailable" if not latest else "no_record" if not observations else
            "partial" if bad or covered<expected or len(latest)<len(slots)
            or any(not item["templates"] for item in observations) else "ready")
    # A manual snapshot never validates an hour or a budget/bid log. Give
    # existing hourly runs (including verified non-matches) their own slots.
    if supplement and pulse._hour(supplement[2]) not in slots:
        try:
            item=_standalone(db,scope,cid,supplement)
        except (*_BAD,DatabaseError):
            pass
        else:
            slot=pulse._hour(supplement[2])
            item["is_open_hour"]=slot==stop
            latest[slot]=item
            observations=[row for _,row in sorted(latest.items(),reverse=True) if row is not None]
            status="partial"
    return dict(status=status,expected_hours=expected,covered_hours=covered,
                observed_hours=observed,observations=observations)


def read(db,ctx,profile,campaign_id,group_id,day):
    """Attach only to an already scoped SP request. Never open a connection."""
    if not focus.active() or db.info.dbname!=DATABASE or type(day) is not date:
        raise HTTPException(403,"仅限已核实的试点 SP 活动。")
    base=dict(day=str(day),timezone=PT.key,ad_type="SP",campaign_id=campaign_id,
              group_id=group_id,basis="campaign_snapshot")
    expected=None
    try:
        # A failed optional lookup rolls back to this savepoint so a verified
        # execution ledger from the enclosing snapshot can still be returned.
        with db.transaction():
            verified=campaigns.require_focus_group(db,ctx,profile,campaign_id,group_id,day,day,
                                                   ad_type="SP",campaign_wide=True)
            if not verified or profile is not None and verified!=profile:
                raise HTTPException(403,"仅限已核实的试点 SP 活动。")
            scope=ctx["store_id"],ctx["sid"],verified
            clock=db.execute("SELECT clock_timestamp()").fetchone()[0]
            _check(clock.utcoffset() is not None)
            now=clock.astimezone(timezone.utc)
            pinned=ctx.get("release_kind")=="focus"
            if pinned:
                cutoff=ctx.get("published")
                _check(cutoff is not None and cutoff.utcoffset() is not None
                       and cutoff.astimezone(timezone.utc)<=now)
                now=cutoff.astimezone(timezone.utc)
            lo,hi=bounds(day)
            _check(now>=lo)
            expected=(min(hi,pulse._hour(now))-lo)//_HOUR
            supplement=_supplement(db,ctx,scope,campaign_id,day,day) if pinned else None
            evidence=_read(db,scope,campaign_id,day,now,supplement=supplement)
            if not pinned:
                # Unversioned, independent snapshots retain their original
                # public fields and use the actual acquisition clock.
                for row in evidence["observations"]:
                    row.pop("campaign_facts",None)
                    row["templates"]=[{k:v[k] for k in _BASIC_TEMPLATE} for v in row["templates"]]
            return campaigns.focus_public(dict(base,**evidence))
    except (*_BAD,DatabaseError):
        return dict(base,status="unavailable",expected_hours=expected,covered_hours=0,
                    observed_hours=0,observations=[])
