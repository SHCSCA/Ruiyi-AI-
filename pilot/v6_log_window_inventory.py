"""Read-only SP #1 window inventory for the designated test-host role.

stdin: verified/logspan114-window-plans.json. Only metadata is inspected.
The output can propose a fresh --plan. It cannot claim, reset, or fill jobs.
"""
from __future__ import annotations

from collections import Counter,defaultdict
from dataclasses import dataclass
from datetime import date,datetime,timedelta,timezone
import json
import shutil
import sys

from lx_contract import strict_loads
import v6_ad_routes as ads
from v6_api_ads_host import LOGIN
from v6_context import current
from v6_deployment import HISTORY_LIMIT_MIB,DATA_RESERVE_MIB,STORE
import v6_focus_log_gaps as gaps
import v6_log_span as span
from v6_metrics import PT,bounds
import v6_queue as queue
from v6_release import days,require
import v6_schedule as live

DAY=timedelta(days=1)
UTC=timezone.utc
MIB=1024**2
MAX_INPUT=128*1024
_ACTIVE={"pending","running","retry"}

# Same role selection as the PC, including damaged, empty and competing
# receipts. Keep a separate overlap veto for _allowed's broad 'all' case.
_BATCHES="""
 SELECT batch_id,endpoint,scope_id,scope,sid,currency,contract_version,received_at,
        source_kind,state,(verified_at IS NOT NULL AND verified_at>=received_at),
        expected_rows,received_rows,page_count,(issues->'blocking' IS DISTINCT FROM '[]'::jsonb),
        first_day,last_day,verified_at
 FROM v6.sys_batch
 WHERE store_id=%(store)s AND sid=%(sid)s AND endpoint=%(endpoint)s
   AND first_day<=%(last)s AND last_day>=%(first)s
   AND lower(coalesce(scope#>>'{filters,sponsored_type}','sp'))='sp'
   AND coalesce(scope->>'profile_id',scope#>>'{filters,profile_id}',%(profile)s)=%(profile)s
"""
_PAGES="""
 SELECT batch_id,page_no,request,total,row_count,observed_at
 FROM v6.ods_response WHERE batch_id=ANY(%s::text[]) ORDER BY batch_id,page_no
"""
# Distinguish a live complete checkpoint from bytes of a prior run. A
# reset cursor (page 0) does not make its old prefix safe to append to.
_CHECKPOINTS="""
 SELECT q.task_key,q.report_date,q.scope_id,q.slot,q.status,q.attempt,q.last_error,q.last_batch,
        q.page_no,q.next_offset,q.expected_rows,q.not_before,q.lease_until,
        coalesce(f.slot>q.slot,false),p.current_pages,p.old_pages,p.old_runs,p.prior_offset,p.prior_total,
        p.bytes,p.valid,EXISTS(SELECT FROM v6.sys_capture_page a WHERE a.store_id=q.store_id
                          AND a.task_key=q.task_key AND a.run_id<>q.run_id)
 FROM v6.sys_capture_checkpoint q
 LEFT JOIN v6.sys_capture_fence f USING(store_id,endpoint,scope_id,report_date)
 CROSS JOIN LATERAL (
     SELECT count(*) FILTER (WHERE i.run_id=q.run_id) AS current_pages,
            count(*) FILTER (WHERE i.run_id<>q.run_id) AS old_pages,
            count(DISTINCT i.run_id) FILTER (WHERE i.run_id<>q.run_id) AS old_runs,
            max(a.next_offset) FILTER (WHERE i.run_id<>q.run_id) AS prior_offset,
            max(a.expected_rows) FILTER (WHERE i.run_id<>q.run_id) AS prior_total,
            coalesce(sum(octet_length(i.body_gzip)),0)::bigint AS bytes,
            bool_and((i.page_no<=q.page_no AND a.page_sha256=i.meta->>'sha256'
                      AND i.page_no::text=i.meta->>'page' AND a.expected_rows=q.expected_rows
                      AND (i.page_no<>q.page_no OR a.next_offset=q.next_offset)) IS TRUE)
                 FILTER (WHERE i.run_id=q.run_id) AS valid
     FROM v6.sys_product_inflight i
     LEFT JOIN v6.sys_capture_page a USING(store_id,task_key,run_id,page_no)
     WHERE i.store_id=q.store_id AND i.task_key=q.task_key
 ) p
 WHERE q.store_id=%(store)s AND q.endpoint=%(endpoint)s AND q.phase='manual'
   AND q.report_date BETWEEN %(prior)s AND %(last)s AND q.scope_id IS NOT NULL
"""
_GATE="""SELECT paused,not_before FROM v6.sys_capture_gate WHERE store_id=%s AND endpoint=%s"""
_HOST="""SELECT current_setting('transaction_read_only')='on'
             AND current_setting('transaction_isolation')='repeatable read'
             AND current_user=%s AND session_user=current_user,
             pg_database_size(current_database()),clock_timestamp()"""


@dataclass(frozen=True)
class Window:
    first:date
    last:date
    planned:datetime
    seconds:int
    cutoff:int


@dataclass(frozen=True)
class Checkpoint:
    key:str
    day:date
    scope:str
    slot:datetime
    status:str
    attempt:int
    reason:str|None
    batch:str|None
    page:int
    offset:int
    total:int|None
    not_before:datetime|None
    lease_until:datetime|None
    superseded:bool
    staged:int
    old_pages:int
    old_runs:int
    prior_offset:int|None
    prior_total:int|None
    size:int
    valid:bool|None
    prior_trace:bool


def parse(document):
    require(document.get("status")=="plan" and document.get("publication") is False
            and isinstance(document.get("windows"),list) and 0<len(document["windows"])<=52,
            "invalid_window_inventory")
    first,last,run=(date.fromisoformat(document[k]) for k in ("first","last","run_day"))
    require(1<=(last-first).days<350,"invalid_window_inventory")
    result=[]
    next_end=last
    for r in document["windows"]:
        a,b=date.fromisoformat(r["first"]),date.fromisoformat(r["last"])
        at=datetime.fromisoformat(r["utc"])
        seconds,stop=r["seconds"],r["cutoff"]
        require(r["status"]=="planned" and r["publication"] is False and r["tasks"]==r["roles"]==7
                and 1<=(b-a).days<=6 and b==next_end and r["date_count"]==(b-a).days+1
                and queue.HASH.fullmatch(r["plan_sha256"]) and at.utcoffset()==timedelta(0) and at.date()==run
                and type(seconds) is int and 5<=seconds<=740 and type(stop) is int
                and (stop in (5,20) or 27<=stop<=59),"invalid_window_inventory")
        result.append(Window(a,b,at,seconds,stop))
        next_end=a-DAY
    require(next_end==first-DAY and len({r.planned for r in result})==len(result),"invalid_window_inventory")
    return result


def _receipts(db,ctx,scope,params,now):
    original={}
    overlap=set()
    candidates=[]
    for row in db.execute(_BATCHES,params):
        b=ads.Candidate(*row[:-3])
        a,z,checked=row[-3:]
        require(a<=z and b.batch_id not in original,"invalid_window_evidence")
        original[b.batch_id]=(a,z,checked)
        roles=span.ROLES if b.filters.get("operate_type") in (None,"all") else (b.filters.get("operate_type"),)
        for d in days(max(a,params["first"]),min(z,params["last"])):
            overlap.update((d,k) for k in roles)
        if checked is not None and checked<=now:
            candidates.append((b,a,z))
    def select(limit):
        return ads._pick([v for v in candidates if original[v[0].batch_id][2]<=limit],
                         {**ctx,"published":limit},params["first"],params["last"],scope[2],[ads.LOG])
    latest,batches=select(now)
    visible,older=select(ctx["published"])
    chosen=older|batches
    pages=defaultdict(list)
    if chosen:
        for bid,*values in db.execute(_PAGES,(list(chosen),)):
            pages[bid].append(values)
    acceptable=set()
    for bid,(b,a,z) in chosen.items():
        p=pages[bid]
        if (b.source=="response" and b.version in (gaps.V2,gaps.V3) and ads._pages_ok(b,a,z,p)
                and p and all(x[-1]<=y[-1] for x,y in zip(p,p[1:]))
                and bounds(z)[1]<=p[0][-1] and p[0][-1].astimezone(PT).date()==p[-1][-1].astimezone(PT).date()):
            acceptable.add(bid)
    def accepted(slots):
        return {(d,k):r for (d,_,k),r in slots.items() if r.state in ads.OK and r.batch_id in acceptable}
    return accepted(latest),accepted(visible),original,overlap


def _complete_days(period,refs):
    result=[]
    for d in period:
        group=[refs.get((d,role)) for role in span.ROLES]
        if (all(group) and len({r.batch_id for r in group})==7
                and len({r.contract_version for r in group})==1):
            result.append(str(d))
    return result


def _classify(window,role,task,checkpoint,dates,refs,original,overlap,now):
    selected=[refs.get((d,role)) for d in dates]
    q=checkpoint
    if q and (q.day,q.scope,q.slot)!=(task.report_date,task.scope_id,task.slot):
        return "identity_hold"
    if q and q.status=="captured":
        if (all(selected) and all(r.batch_id==q.batch for r in selected)
                and original[q.batch][:2]==(window.first,window.last)
                and len({r.contract_version for r in selected})==1):
            return "retained"
        return "receipt_hold"
    if q and (q.status=="failed" or q.superseded):
        return "failed_hold"
    if q and (q.reason=="validation" or q.prior_trace or q.old_pages):
        return "prior_run_hold"
    if any((d,role) in overlap for d in dates):
        return "existing_hold"
    if not q:
        return "missing"
    if q.status not in _ACTIVE or q.batch or q.not_before is None:
        return "checkpoint_hold"
    if q.lease_until and q.lease_until>now or q.not_before>now:
        return "waiting"
    if q.page!=q.staged or (q.page and (q.valid is not True or q.total is None or q.offset!=q.total)):
        return "partial_hold"
    if not q.page and (q.offset or q.total is not None):
        return "checkpoint_hold"
    return "replay_candidate" if q.page else "retry_candidate"


def _window(ctx,scope,window,records,checkpoints,now,holds):
    refs,visible,original,overlap=records
    dates=days(window.first,window.last)
    tasks={j.operate_type:span.task(ctx,j) for j in span.jobs(scope[1],scope[2],window.first,window.last)}
    keys={task.task_key for task in tasks.values()}
    complete=_complete_days(dates,refs)
    published=_complete_days(dates,visible)
    problems=list(holds)
    if not max(ctx["first"],now.astimezone(PT).date()-365*DAY)<=window.first<=window.last<=now.astimezone(PT).date()-3*DAY:
        problems.append("outside_history")
    # The worker checks adjacent overlapping ranges too. Never suggest
    # splitting a prior identity hold into smaller tasks.
    for c in checkpoints.values():
        if (window.first-6*DAY<=c.day<=window.last and c.slot>bounds(window.first)[0] and c.key not in keys
                and c.status in _ACTIVE|{"failed"}):
            problems.append("other_window_hold")
            break
    states=defaultdict(list)
    issues=[]
    requests=0
    for role,task in tasks.items():
        q=checkpoints.get(task.task_key)
        verdict=_classify(window,role,task,q,dates,refs,original,overlap,now)
        states[verdict].append(role)
        if verdict.endswith("_hold") or verdict=="waiting":
            problems.append(verdict)
        if verdict in ("missing","retry_candidate"):
            requests+=1
        if q and (verdict!="retained" or q.old_pages):
            issues.append(dict(role=role,state=verdict,status=q.status,attempt=q.attempt,
                               reason=q.reason if q.reason in queue.REASONS else None,staged_pages=q.staged,
                               staged_offset=q.offset,expected=q.total,old_runs=q.old_runs,old_pages=q.old_pages,
                               prior_offset=q.prior_offset,prior_expected=q.prior_total,staged_bytes=q.size))
    if len(states.get("retained",[]))==7:
        state="complete" if len(complete)==len(dates) else "version_hold"
    elif problems:
        state="held"
    elif now<window.planned:
        state="planned_future"
    elif now<window.planned+timedelta(seconds=window.seconds+52):
        state="in_slot"
    else:
        state="replan"
    result=dict(first=str(window.first),last=str(window.last),planned_utc=window.planned.isoformat(),
                seconds=window.seconds,cutoff=window.cutoff,status=state,roles=dict(states),
                complete_days=complete,published_days=published,issues=issues)
    if state=="version_hold":
        problems.append("version_hold")
    if state!="complete" and problems:
        result["holds"]=sorted(set(problems))
    if state=="replan":
        req=gaps.request(ctx,scope[2],now,window.first,window.last,seconds=window.seconds,
                         cutoff_minute=window.cutoff)
        result["minimum_requests"]=requests
        # Plans are always recalculated. Do not emit an execution command,
        # a stale plan pin, or modify queue state even for an idle window.
        result["inspect"]=(f"python -B v6_log_span_worker.py --plan {window.first} {window.last} "
                           f"{req.max_seconds} {req.cutoff_minute}")
    return result


def inventory(db,scope,windows):
    require(db.info.user==LOGIN and db.autocommit is True and scope[0].lower()==STORE,"invalid_inventory_session")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        valid,size,now=db.execute(_HOST,(LOGIN,)).fetchone()
        require(valid is True and type(size) is int and size>0 and now.utcoffset() is not None
                and gaps.bound(db)==scope,"invalid_inventory_session")
        ctx=current(db)
        require((ctx["store_id"],ctx["sid"])==scope[:2] and ctx["release_kind"]=="focus"
                and ctx["stage"]=="preview" and ctx["published"]<=now,"invalid_inventory_binding")
        live._authorize(db,ctx,scope[2])
        gaps._dictionary(db)
        first,last=windows[-1].first,windows[0].last
        params=dict(store=scope[0],sid=scope[1],profile=scope[2],endpoint=ads.LOG,
                    first=first,last=last,prior=first-6*DAY)
        records=_receipts(db,ctx,scope,params,now)
        checkpoints={}
        for raw in db.execute(_CHECKPOINTS,params):
            q=Checkpoint(*raw)
            require(q.key not in checkpoints and q.status in _ACTIVE|{"captured","checked","failed"}
                    and q.slot is not None,"invalid_inventory_checkpoint")
            checkpoints[q.key]=q
        gate=db.execute(_GATE,(scope[0],ads.LOG)).fetchone()
        free=shutil.disk_usage("/data").free
        holds=[]
        if size>=HISTORY_LIMIT_MIB*MIB:
            holds.append("database_limit")
        if free<DATA_RESERVE_MIB*MIB:
            holds.append("data_reserve")
        if gate and (gate[0] or gate[1]>now):
            holds.append("paused" if gate[0] else "cooldown")
        today=now.astimezone(PT).date()
        if ctx["last"]!=today or ctx["closed_through"]!=today-DAY:
            holds.append("publication_pending")
        items=[_window(ctx,scope,w,records,checkpoints,now,holds) for w in windows]
        return dict(status="inventory",read_only=True,publication=False,
                    basis="selected_batch_page_metadata",requires_worker_revalidation=True,
                    as_of=now.astimezone(UTC).isoformat(),release_id=ctx["release_id"],
                    published_at=ctx["published"].astimezone(UTC).isoformat(),
                    first=str(first),last=str(last),window_count=len(items),day_count=(last-first).days+1,
                    complete_days=sum(len(r["complete_days"]) for r in items),
                    published_days=sum(len(r["published_days"]) for r in items),
                    states=dict(Counter(r["status"] for r in items)),
                    role_states=dict(sum((Counter({k:len(v) for k,v in r["roles"].items()}) for r in items),Counter())),
                    capacity=dict(database_mib=(size+MIB-1)//MIB,history_limit_mib=HISTORY_LIMIT_MIB,
                                  free_mib=free//MIB,data_reserve_mib=DATA_RESERVE_MIB,
                                  usable_mib=min(HISTORY_LIMIT_MIB-size//MIB-1,free//MIB-DATA_RESERVE_MIB)),
                    holds=holds,windows=items)


def main(args):
    if args:
        return 2
    try:
        raw=sys.stdin.buffer.read(MAX_INPUT+1)
        require(len(raw)<=MAX_INPUT,"invalid_window_inventory")
        windows=parse(strict_loads(raw))
        with gaps.connection() as (db,scope):
            ctx,profile=gaps._session(db)
            require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_inventory_binding")
            result=inventory(db,scope,windows)
    except Exception as exc:
        safe={"invalid_window_inventory","invalid_inventory_binding","invalid_inventory_session",
              "invalid_window_evidence","invalid_inventory_checkpoint","ad_profile_not_authorized",
              "ad_contract_mismatch","invalid_history_budget"}
        reason=str(exc) if isinstance(exc,gaps.InvalidEvidence) and str(exc) in safe else "unavailable"
        result=dict(status="withheld",reason=reason,read_only=True,publication=False)
    print(json.dumps(result,sort_keys=True,separators=(",",":")))
    return 0 if result["status"]=="inventory" else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
