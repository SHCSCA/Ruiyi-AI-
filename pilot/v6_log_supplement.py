"""Bounded read-only Lingxing operation supplement for one US business day.

Use the existing receipt ledger. Filter out bid/budget requests already
covered by the live collectors. Never attach these pages to timing_run or
infer an operation type from a multi-option request.
"""
from __future__ import annotations
from datetime import date,datetime,timedelta,timezone
import re

from psycopg.pq import TransactionStatus

from lx_contract import strict_loads
from v6_context import current
from v6_deployment import DATABASE,STORE
from v6_execution_routes import _PAGES,_ROWS,_wall_time
from v6_lingxing_pg import bound
from v6_lingxing_read import LOG,Reader,business,clean_keys,receive_pages,request,store_pages
from v6_metrics import InvalidEvidence,PT,bounds
from v6_pc_capture import _scope
from v6_read import snapshot
from v6_release import require
from v6_report_gaps import _capacity,_stamp
from v6_store import canonical,digest

TYPES=("created","archived","state","date","bidding_strategy","bidding","bidding_placement","other")
MAX_PAGES=100
MAX_BYTES=32*1024**2
_LIMIT=100
_ID=re.compile(r"[1-9][0-9]{0,30}")


def query(profile,day,page):
    require(type(day) is date and type(page) is int and 1<=page<=MAX_PAGES,"invalid_operation_page")
    return request(LOG,profile,day,day,page=page,show_child="1",operate_type=list(TYPES))


def _filter(profile,day):
    params=query(profile,day,1)
    del params['page']
    return params


def _inspect(scope,day,packets):
    """Replay exact daily account filters, raw envelopes, row identity and page positions."""
    store,sid,profile=scope
    require(type(day) is date and type(sid) is int and sid>0 and store.lower()==STORE and
            0<len(packets)<=MAX_PAGES,"invalid_operation_input")
    seen=set()
    events=[]
    size=0
    first=None
    prior=None
    for n,(at,params,raw) in enumerate(packets,1):
        require(isinstance(at,datetime) and at.utcoffset() is not None and
                isinstance(raw,bytes) and 0<len(raw)<16*1024**2 and
                canonical(params)==canonical(query(profile,day,n)),"invalid_operation_request")
        size+=len(raw)
        stamp=at.astimezone(timezone.utc)
        first=first or stamp
        require(size<=MAX_BYTES and (prior is None or prior<=stamp)
                and day<=first.astimezone(PT).date()==stamp.astimezone(PT).date(),
                "invalid_operation_receipt_time")
        prior=stamp
        try:
            doc=strict_loads(raw)
        except (ValueError,TypeError,UnicodeError):
            require(False,"invalid_operation_json")
        require(isinstance(doc,dict) and doc.get("success") is True and type(doc.get("code")) is int
                and doc["code"]==1 and clean_keys(doc),"invalid_operation_envelope")
        data=doc.get("data")
        records=business(data,LOG,store,profile,day,day)
        require(all(x.get("report_date") in (None,str(day),params["report_date"]) and
                    x.get("currency_code") in (None,"USD") and x.get("store_country") in (None,"US")
                    and (x.get("profile_id") is None or str(x["profile_id"])==profile)
                    for x in (doc,data,*data["data"])),"invalid_operation_scope")
        if n==1:
            expected=data['recordsFiltered']
            require(0<=expected<=MAX_PAGES*_LIMIT and len(packets)==max(1,(expected+_LIMIT-1)//_LIMIT),
                    "incomplete_operation_pages")
        require(data['recordsFiltered']==expected and len(records)==min(_LIMIT,expected-len(events)),
                "invalid_operation_count")
        for entry in records:
            ordinal,key,cid,gid,row=entry
            require(key not in seen,"duplicate_operation")
            seen.add(key)
            ambiguous=_wall_time(row["local_time"],stamp)
            require(all(v in (None,"","0") or _ID.fullmatch(v) for v in (cid,gid)),
                    "invalid_operation_object")
            events.append(dict(page=n,row=ordinal,event_id=key,day=day,at=at,ambiguous=ambiguous,
                               campaign_id=cid,group_id=gid,raw=row))
    require(len(events)==expected,"incomplete_operation_day")
    return dict(rows=expected,pages=len(packets),events=events)


def _stored(db,scope,day,*,intraday=False):
    """Only an exact original query counts. A damaged capture blocks a second collection."""
    store,sid,profile=scope
    args=_filter(profile,day)
    lo,hi=bounds(day)
    rows=db.execute("""SELECT capture_id,first_seen,last_seen,reviewed_at,status,expected,page_count,filters
              FROM lx_source.ad_capture
              WHERE store_id=%s AND sid=%s AND profile_id=%s AND tool_id=%s
                AND first_day=%s AND last_day=%s AND filters=%s::jsonb
                AND (first_seen<%s)=%s ORDER BY last_seen DESC,capture_id DESC LIMIT 2""",
              (*scope,LOG,day,day,canonical(args),hi,intraday)).fetchall()
    if not rows:
        return None
    # Closed days have one snapshot. A newer in-day observation must have
    # strictly later receipt time; ties never pick an arbitrary winner.
    require(len(rows)==1 or (intraday and rows[0][2]>rows[1][2]),"ambiguous_operation_capture")
    capture,start,finish,reviewed,status,count,n,filters=rows[0]
    require(lo<=start<=finish<=reviewed<=_stamp(db) and start.astimezone(PT).date()==finish.astimezone(PT).date()
            and (start<hi)==intraday and filters==args and 0<=count<=MAX_PAGES*_LIMIT
            and 1<=n<=MAX_PAGES and status==("checked" if count else "empty"),"invalid_operation_capture")
    packets=[]
    trace=[]
    pages=[]
    for cap,no,num,oid,body,sha,t,attrs in db.execute(_PAGES,(store,[capture])):
        q=query(profile,day,len(packets)+1)
        clock=t.astimezone(timezone.utc).isoformat()
        require(no==q["page"] and cap==capture and start<=t<=finish and digest(body)==sha
                and canonical(attrs)==canonical(dict(at=clock,query=q))
                and oid==digest(canonical([store,"lingxing-mcp",LOG,sha,attrs])),
                "invalid_operation_receipt")
        trace.append([clock,sha])
        packets.append((t,q,body))
        pages.append((oid,num))
    require(len(packets)==n and packets[0][0]==start and packets[-1][0]==finish
            and capture==digest(canonical([*scope,LOG,args,trace])),"invalid_operation_manifest")
    result=_inspect(scope,day,packets)
    require(result["rows"]==count,"invalid_operation_replay_count")
    found=[0]*n
    saved=db.execute(_ROWS,(store,[capture])).fetchall()
    require(len(saved)==count,"unverified_operation_rows")
    for item,record in zip(result["events"],saved):
        cap,page,receipt,ordinal,key,cid,gid,raw=record
        require(cap==capture and page==item["page"] and receipt==pages[page-1][0] and ordinal==item["row"]
                and key==item["event_id"] and (cid,gid)==(item["campaign_id"],item["group_id"])
                and canonical(raw)==canonical(item["raw"]),"invalid_operation_projection")
        found[page-1]+=1
    require(found==[v for _,v in pages],"operation_projection_page_mismatch")
    return dict(result,capture=capture,first=start,last=finish)


def _product_calendar(db):
    import v6_focus
    ctx=current(db)
    if ctx.get("release_kind")=="focus" or not v6_focus.hosted_publication(db):
        return ctx
    # Ads use the same sole US profile. Only the business calendar is
    # provided by the pilot, never a second publication of account amounts.
    from v6_focus_release import head
    return head(db,ctx)


def _guard(db,scope,day):
    from v6_history_worker import _reserved
    now=_stamp(db)
    today=now.astimezone(PT).date()
    ctx=_product_calendar(db)
    require(db.info.dbname==DATABASE and ctx["stage"]=="preview" and _scope(db)==scope==bound(db)
            and scope[:2]==(ctx['store_id'],ctx['sid']) and 0<=(today-day).days<=365
            and day in ctx['batches'] and ((day==today and ctx["intraday"] and ctx["last"]==day) or
               (day<today and ctx["closed_through"] and day<=ctx["closed_through"])),
            "invalid_operation_day")
    if (today-day).days<=2:
        from v6_ad_host import _capacity as recent_capacity
        recent_capacity(db)
    else:
        _capacity(db)
    require(_reserved(db,dict(now=now,scope=scope)) is None,"live_priority")
    return today,ctx["batches"][day]


class _Bounded:
    def __init__(self,db,scope,day,pin):
        self.db,self.scope,self.day,self.pin=db,scope,day,pin
        self.calls=self.size=0
        self.source=Reader()
        properties=self.source.schema(LOG)["properties"]
        require(set(TYPES)<=set(properties["operate_type"]["items"]["enum"]) and
                "1" in properties["show_child"]["enum"],"unexpected_log_contract")

    def fetch(self,tool,params,profile):
        self.calls+=1
        require(tool==LOG and profile==self.scope[2] and
                canonical(params)==canonical(query(profile,self.day,self.calls)) and
                _guard(self.db,self.scope,self.day)==self.pin,"operation_scope_changed")
        raw,doc=self.source.fetch(tool,params,profile)
        self.size+=len(raw)
        require(self.size<=MAX_BYTES and _stamp(self.db).astimezone(PT).date()==self.pin[0],
                "operation_response_outside_guard")
        return raw,doc


def review(db,day,*,collect=False,intraday=False):
    """Explicit scoped request on the managed host only. The UI uses only _stored()."""
    require(type(day) is date and type(collect) is bool and type(intraday) is bool and db.autocommit and
            db.info.transaction_status==TransactionStatus.IDLE,"invalid_operation_review")
    scope=_scope(db)
    lock=f"ruiyi:daily-operations:{scope[0]}:{scope[2]}:{day}"
    require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(lock,)).fetchone()==(True,),
            "operation_review_busy")
    try:
        return _review(db,scope,day,collect,intraday=intraday)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                               (lock,)).fetchone()==(True,),"operation_lock_lost")


def _extends(prior,observed):
    """A later receipt may add events, never rewrite a verified business fact."""
    def index(data):
        # The same provider ID can still describe a different target or match
        # mode. Compare source fields before presentation, not the redacted
        # labels. Display names, personnel, page positions and receipt times
        # may change between pulls and do not identify the operation.
        fields=("local_time","sponsored_type","from_source","operate_object","operate_type","code",
                "type","typeid","keywordId","targetId","adId","audienceId","portfolioId",
                "expression","targeting_text","entity_type","exp_type","exp_value","old_logs","new_logs")
        return {v["event_id"]:(v["campaign_id"],v["group_id"],
                 digest(canonical({k:v["raw"].get(k) for k in fields}))) for v in data["events"]}
    old,new=index(prior),index(observed)
    require(all(new.get(k)==v for k,v in old.items()),"changed_prior_operation")


def _review(db,scope,day,collect,*,intraday=False):
    with snapshot(db):
        existing=_stored(db,scope,day,intraday=intraday)
        if not collect:
            return dict(existing,source="archive") if existing else None
        if existing and not intraday:
            return dict(existing,source="archive")
        pin=_guard(db,scope,day)
        require((pin[0]==day)==intraday,"invalid_operation_phase")
        if existing:
            from v6_ad_pulse import _hour
            if _hour(existing["last"])==_hour(_stamp(db)):
                return dict(existing,source="archive")
        prior=existing if intraday else _stored(db,scope,day,intraday=True)
    source=_Bounded(db,scope,day,pin)
    values=receive_pages(scope,source,LOG,day,day,receipt_clock=lambda:_stamp(db),
                         max_pages=MAX_PAGES,show_child="1",operate_type=list(TYPES))
    packets=[(at,params,raw) for raw,at,params,_ in values[1]]
    before=_inspect(scope,day,packets)
    if prior:
        _extends(prior,before)
        if intraday and len(prior["events"])==len(before["events"]):
            # Reusing an observation does not move its receipt time forward.
            # An actual closed-day request must still retain its own proof.
            return dict(prior,source="unchanged")
    with db.transaction():
        require(_guard(db,scope,day)==pin and _stored(db,scope,day,intraday=intraday)==existing,
                "operation_review_changed")
        if not intraday:
            require(_stored(db,scope,day,intraday=True)==prior,"operation_review_changed")
        result=store_pages(db,scope,LOG,day,day,values,include_capture_id=True)
        saved=_stored(db,scope,day,intraday=intraday)
        require(saved and saved["capture"]==result["capture_id"] and saved["events"]==before["events"]
                and saved["rows"]==values[2] and _guard(db,scope,day)==pin,"invalid_operation_readback")
    return dict(saved,source="new")


def tick(db,completed=None):
    """The reports lane has priority. Never let the follow-up claim its next hour."""
    from v6_intraday_refresh import _service
    from v6_ad_pulse import _hour
    from v6_history_worker import _reserved
    require(db.autocommit and db.info.transaction_status==TransactionStatus.IDLE,"idle_log_session_required")
    now=_stamp(db)
    slot=_hour(now)
    local=now.astimezone(PT)
    if slot==completed or not 10<=local.minute<50:
        return "idle",completed
    with snapshot(db):
        _service(db)
        scope=_scope(db)
        ctx=_product_calendar(db)
        if _reserved(db,dict(now=now,scope=scope)) is not None:
            return "deferred",completed
        today=local.date()
        if ctx["last"]!=today or not ctx["intraday"]:
            return "deferred",completed
    new=set()
    conflicts=set()
    older=today-timedelta(days=2)
    for day in (today-timedelta(days=1),today,older):
        if day not in ctx["batches"]:
            continue
        if day==older:
            # Optional recovery comes last. A verified empty close also counts.
            # review() rechecks absence under the same day lock before any fetch.
            if not ctx.get("closed_through") or day>ctx["closed_through"]:
                continue
            with snapshot(db):
                if _stored(db,scope,day,intraday=False) is not None:
                    continue
        stamp=_stamp(db)
        if _hour(stamp)!=slot or stamp.astimezone(PT).minute>=50:
            if day==older:
                break  # The live pass is complete. Do not repeat it for an optional gap.
            return "deferred",completed
        try:
            report=review(db,day,collect=True,intraday=day==today)
        except InvalidEvidence as exc:
            # Both originals passed inspection but a closed day's new response
            # contradicted an earlier observation. Leave that day unsealed.
            # Today's independent request must still pass its own full guard.
            if day==today or str(exc)!="changed_prior_operation":
                raise
            conflicts.add(day)
            continue
        if report["source"]=="new":
            new.add(day)
    if conflicts:
        kind="both_prior_conflict" if len(conflicts)==2 else "d2_conflict" if older in conflicts else "prior_conflict"
        return kind+("_today_archived" if today in new else "_today_preserved"),slot
    return ("archived" if new else "preserved"),slot
