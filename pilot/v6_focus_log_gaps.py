"""Bounded, pinned SP #1 gap intake on the designated test-host collector.

One closed PT day and one approved object class per task. The regular worker
owns D0..D-2. Never backfill a configuration, call MCP or reset a queue gate.
"""
from collections import Counter
from datetime import date,timedelta,timezone
from itertools import islice
import json
import math
from os import environ
import re
import sys
from types import SimpleNamespace
import zlib

from lx_contract import V2_VERSION,V3_VERSION,endpoint_contract
import v6_ad_backfill as backfill
import v6_ad_facts as facts
import v6_ad_routes as ads
from v6_deployment import DATA_RESERVE_MIB,HISTORY_LIMIT_MIB,STORE
import v6_focus as focus
from v6_focus_ad_gaps import connection,connection_options,_session
from v6_focus_api_ads import _jobs
from v6_lingxing_pg import bound
from v6_metrics import PT,VERSION,InvalidEvidence,bounds
from v6_operation_fragments import _read_batch
from v6_release import require
import v6_schedule as live
from v6_store import canonical,digest


ROLES=ads.VARIANTS[ads.LOG]
V2,V3=(VERSION+"+"+v for v in (V2_VERSION,V3_VERSION))
_DAY=timedelta(days=1)
_MARGIN=35


def request(ctx,profile,now,first,last,*,seconds=740,cutoff_minute=59):
    today=now.astimezone(PT).date()
    require(type(first) is date and type(last) is date and ctx["last"]==today
            and ctx["closed_through"]==today-_DAY and ctx["published"]<=now
            and max(ctx["first"],today-365*_DAY)<=first<=last<=today-3*_DAY
            and (last-first).days<7,"outside_focus_history")
    require(type(seconds) is int and 5<=seconds<=740 and type(cutoff_minute) is int
            and (cutoff_minute==5 and seconds+_MARGIN<=5*60
                 or cutoff_minute==20 and 12*60+seconds+_MARGIN<=20*60
                 or 27<=cutoff_minute<=59 and 26*60+seconds+_MARGIN<=cutoff_minute*60),
            "invalid_history_budget")
    policy=live.Policy(profile,(1,),hourly=(),history_days=1,ad_history_days=1,
                       storage_path="/data",min_free_mib=DATA_RESERVE_MIB,max_db_mib=HISTORY_LIMIT_MIB)
    cap=7*((last-first).days+1)
    return backfill.Request(first,last,policy,max_jobs=cap,max_requests=3*cap,max_seconds=seconds,
                            sp_logs_only=True,cutoff_minute=cutoff_minute)


def check_slot(req,now,n):
    """Narrow the UTC slot only. Reserve one transport timeout before the hard boundary."""
    stamp=now.astimezone(timezone.utc)
    end=stamp.replace(minute=req.cutoff_minute,second=0,microsecond=0)
    # A dedicated first-five-minute lane can finish a held SP window
    # before the hourly :06 collector. Never use PT midnight before release.
    start={5:0,20:12}.get(req.cutoff_minute,26)
    if req.cutoff_minute==5:
        require(now.astimezone(PT).hour!=0,"outside_history_slot")
    require(stamp.minute>=start and (end-stamp).total_seconds()>=req.max_seconds+_MARGIN,
            "outside_history_slot")
    require(type(n) is int and 0<=n<=min(req.max_jobs,req.max_requests),"invalid_history_budget")
    # Minimum time for one page per missing scope. Actual retries and extra
    # pages share the ordinary sliding permit gate and elapsed-time budget.
    if n:
        rounds,tail=divmod(n-1,min(req.policy.ad_budget,req.policy.endpoint_budget))
        require(rounds*60+math.ceil(1.1*(tail+1))<=req.max_seconds,"invalid_history_budget")


def _dictionary(db):
    accepted={}
    for version,path,checksum,spec in db.execute("""SELECT version,endpoint,definition_hash,definition
             FROM v6.sys_contract WHERE endpoint_id=1 AND version=ANY(%s::text[])""",
             ([V2_VERSION,V3_VERSION],)):
        expected=endpoint_contract(1,version)
        if (path==ads.LOG==expected["path"] and canonical(spec)==canonical(expected)
                and checksum==digest(canonical(expected))):
            accepted[VERSION+"+"+version]=spec
    require(V3 in accepted,"ad_contract_mismatch")
    return accepted


def _compatible(contracts):
    """Compatibility cannot be inferred from matching route names or field counts."""
    def norm(doc):
        return canonical({k:v for k,v in doc.items() if k!="v2_status"})
    return V2 in contracts and norm(contracts[V2])==norm(contracts[V3])


def _replay(db,ctx,profile,ref):
    """Re-read the complete wire response and compare every projected field without writes."""
    bid=ref.batch_id
    row=db.execute("""SELECT b.first_day,b.last_day,b.page_count,b.scope,b.contract_version,
              (SELECT count(*) FROM v6.dwd_ad_operation_timeline d
               WHERE d.store_id=b.store_id AND d.scope_id=b.scope_id AND d.batch_id=b.batch_id)
          FROM v6.sys_batch b WHERE b.batch_id=%s AND b.store_id=%s AND b.sid=%s AND b.endpoint=%s
              AND b.scope_id=%s AND b.received_at<=b.verified_at AND b.verified_at<=%s""",
          (bid,ctx["store_id"],ctx["sid"],ads.LOG,ref.scope_id,ctx["published"])).fetchone()
    require(row,"invalid_log_receipt")
    first,last,pages,scope,version,expected=row
    require(first<=ref.day<=last and version==ref.contract_version and 1<=pages<=64
            and scope.get("profile_id",profile)==profile,"invalid_log_receipt")
    # _read_batch validates all pages and all original rows before filtering
    # to the chosen date. Exhaust it, even for a multi-day or empty result.
    for _ in _read_batch(db,ctx,ref,{ref.day:ref.day},profile):
        pass
    base=dict(batch_id=bid,store_id=ctx["store_id"],scope_id=ref.scope_id,sid=ctx["sid"],ad_type="SP")
    stats=dict(source_rows=0,actions=Counter(),notes=Counter())
    projected=0
    with db.cursor(name="gap_"+bid[:24]) as cursor:
        cursor.execute("""SELECT o.page_no,o.row_no,o.raw_payload::text,p.observed_at
            FROM v6.ods_record o JOIN v6.ods_response p USING(batch_id,page_no)
            WHERE o.batch_id=%s ORDER BY o.page_no,o.row_no""",(bid,))
        rows=facts._facts(cursor,bid,ads.LOG,scope["filters"],base,first,last,stats,db=db)
        while chunk:=list(islice(rows,facts.CHUNK)):
            facts._chunk(db,bid,ads.LOG,chunk,replay=True)
            projected+=len(chunk)
    require(stats["source_rows"]==ref.rows and projected==expected and (not projected)==(ref.state=="empty"),
            "invalid_log_projection")


def _grade(db,ctx,profile,ref,contracts,seen):
    if ref.state=="missing":
        return "missing" if ref==ads.Batch(ref.day,ads.LOG,ref.variant) else "review_receipt"
    if ref.contract_version not in contracts:
        return "review_version"
    if (ref.state not in ads.OK or ref.source!="response" or ref.reason is not None
            or not ref.first_received_at or not ref.received_at
            or not bounds(ref.day)[1]<=ref.first_received_at<=ref.received_at<=ctx["published"]
            or ref.first_received_at.astimezone(PT).date()!=ref.received_at.astimezone(PT).date()
            or type(ref.rows) is not int or ref.rows<0 or (ref.state=="empty")!=(ref.rows==0)
            or not backfill.queue.HASH.fullmatch(ref.batch_id or "")
            or not backfill.queue.HASH.fullmatch(ref.scope_id or "")):
        return "review_receipt"
    key=ref.batch_id
    identity=(ref.variant,ref.scope_id,ref.contract_version,ref.rows,ref.first_received_at,ref.received_at)
    if key not in seen:
        try:
            with db.transaction():
                _replay(db,ctx,profile,ref)
        except (ValueError,TypeError,KeyError,AttributeError,IndexError,ArithmeticError,
                OSError,EOFError,RecursionError,zlib.error):
            seen[key]=None
        else:
            seen[key]=identity
    return ref.state if seen[key]==identity else "review_receipt"


def selected(db,ctx,req,now,approved):
    """Produce an explicit verdict for each role, never default a failed check to missing."""
    profile=req.policy.profile
    today=now.astimezone(PT).date()
    require(focus.independent() and ctx.get("release_kind")=="focus" and ctx["stage"]=="preview"
            and ctx["store_id"].lower()==STORE and ctx["scope_id"]==focus.data_scope(ctx["sid"])
            and (ctx["store_id"],ctx["sid"],profile)==bound(db)
            and req==request(ctx,profile,now,req.first,req.last,seconds=req.max_seconds,
                             cutoff_minute=req.cutoff_minute),"invalid_history_binding")
    templates={live._scope(j):j for j in _jobs(1,ctx["sid"],profile,today)}
    require(len(templates)==7 and {j.operate_type for j in templates.values()}==set(ROLES)
            and all(j.sponsored_type=="sp" and approved.get(key)==j for key,j in templates.items()),
            "unapproved_sp_log_scope")
    contracts=_dictionary(db)
    view={**ctx,"published":now}
    refs=ads.select_batches(db,view,req.first,req.last,profile,[ads.LOG])
    calendar=req.dates(now)
    require(set(refs)=={(d,ads.LOG,role) for d in calendar for role in ROLES},"missing_sp_log_proof")
    states,seen={},{}
    evidence=[]
    for day in calendar:
        by_role={}
        versions=set()
        for role in ROLES:
            ref=refs[day,ads.LOG,role]
            require((ref.day,ref.endpoint,ref.variant)==(day,ads.LOG,role),"missing_sp_log_proof")
            status=_grade(db,view,profile,ref,contracts,seen)
            by_role[role]=status
            if status in backfill.DONE:
                versions.add(ref.contract_version)
            evidence.append([str(day),role,ref.batch_id,ref.contract_version,ref.state,ref.reason,status])
        # Preserve a complete homogeneous historical edition. A missing
        # shard can only be fetched in V3. Never silently mix dictionaries.
        prospective=versions|({V3} if "missing" in by_role.values() else set())
        mixed=len(prospective)>1 and not _compatible(contracts)
        review=any(s not in backfill.DONE|{"missing"} for s in by_role.values())
        for scope,job in templates.items():
            grade=by_role[job.operate_type]
            if mixed:
                grade="review_version"
            elif review and grade=="missing":
                grade="review_day"
            states[day,scope]=grade
    return templates,states,digest(canonical(evidence))


def window(first,last,*,pin=None,seconds=740,cutoff_minute=59):
    if pin is not None:
        require(type(pin) is str and re.fullmatch("[a-f0-9]{64}",pin),"invalid_history_pin")
    with connection() as (db,scope):
        ctx,profile=_session(db)
        require(scope==(ctx["store_id"],ctx["sid"],profile),"invalid_history_binding")
        now=live._now(db)
        req=request(ctx,profile,now,first,last,seconds=seconds,cutoff_minute=cutoff_minute)
        mode=environ.get("RUIYI_FOCUS_OPENAPI")
        require(mode in ("direct","relay"),"missing_explicit_connector")
        if pin is not None:
            check_slot(req,now,0)
        args=SimpleNamespace(action="plan" if pin is None else "run",connector=mode,plan_sha256=pin)
        result,rc=backfill._execute(db,req,args,host_options=connection_options)
        return dict(result,returncode=rc,first=str(first),last=str(last),cutoff_minute=cutoff_minute)


def ranges(first,last):
    require(type(first) is date and type(last) is date and 0<=(last-first).days<365,"invalid_history_dates")
    while first<=last:
        end=min(first+6*_DAY,last)
        yield first,end
        first=end+_DAY


def main(args):
    try:
        if not args or args[0] not in ("--plan","--fill"):
            return 2
        fill=args[0]=="--fill"
        n=4 if fill else 3
        if len(args)<n or (len(args)-n)%2:
            return 2
        first,last=map(date.fromisoformat,args[1:3])
        if args[1:3]!=[str(first),str(last)]:
            return 2
        options={}
        for flag,value in zip(args[n::2],args[n+1::2],strict=True):
            key={"--seconds":"seconds","--cutoff-minute":"cutoff_minute"}.get(flag)
            if not key or key in options or not re.fullmatch("[1-9][0-9]{0,2}",value):
                return 2
            options[key]=int(value)
        result=window(first,last,pin=args[3] if fill else None,**options)
        print(json.dumps(result,sort_keys=True))
        return result["returncode"]
    except Exception as exc:
        safe={"invalid_history_dates","outside_focus_history","outside_history_slot","invalid_history_pin",
              "invalid_history_budget","invalid_history_binding","invalid_sp_log_window",
              "unapproved_sp_log_scope","missing_sp_log_proof","ad_contract_mismatch",
              "storage_guard","replan_required","another_scheduler_active","ad_profile_not_authorized"}
        reason=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in safe else "unavailable"
        print(json.dumps(dict(status="withheld",reason=reason)))
        return 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
