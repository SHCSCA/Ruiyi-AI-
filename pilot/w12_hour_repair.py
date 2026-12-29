"""Recheck three exact, failed D-2 #27 envelopes. No supplier session or queue update."""
from datetime import date,timedelta
import os
import sys
from types import SimpleNamespace

from lx_collect_routes import Job, PATHS
from lx_contract import V3_VERSION
import v6_focus as focus
from v6_focus_hour_roster import discover
from v6_focus_release import head
from v6_lingxing_pg import bound
from v6_metrics import PT, bounds
from v6_queue import Task
from v6_release import require
import v6_schedule as schedule
from v6_store import canonical, connect, digest, ingest
from w12_hours import record,verify_batch

CASES={date(2026,12,24):(287,[-4,-1]),date(2026,12,26):(193,[-12]),date(2026,12,27):(174,[-2])}
OWNER="host=/tmp port=5432 dbname=ruiyi user=ruiyi application_name=w12-hour-review"


def retrieve(src,scope,day):
    """Only complete, failed manual slots. No transport is supplied to the replay path."""
    n,_=CASES[day]
    slot=bounds(day+timedelta(days=2))[0]+timedelta(seconds=5)
    rows=src.execute("""SELECT q.task_key,q.scope_id,q.run_id::text,q.next_offset,
               i.meta->'request'->'campaign_ids',p.page_sha256,p.committed_at
        FROM v6.sys_capture_checkpoint q
        JOIN v6.sys_capture_page p USING(store_id,task_key,run_id,page_no)
        JOIN v6.sys_product_inflight i USING(store_id,task_key,run_id,page_no)
        WHERE q.store_id=%s AND q.report_date=%s AND q.endpoint=%s AND q.slot=%s
          AND q.phase='manual' AND q.page_no=1 AND q.status='failed' AND q.last_error='validation'
          AND q.last_batch IS NULL AND q.lease_id IS NULL AND q.next_offset=q.expected_rows
          AND p.next_offset=q.expected_rows AND p.expected_rows=q.expected_rows
          AND p.page_sha256=i.meta->>'sha256' AND i.compressed_sha256=sha256(i.body_gzip)
          AND (SELECT count(*) FROM v6.sys_capture_page z WHERE z.store_id=q.store_id
               AND z.task_key=q.task_key AND z.run_id=q.run_id)=1""",
        (scope[0],day,PATHS[27],slot)).fetchall()
    require(len(rows)==1,"unverified_hour_review_slot")
    key,identity,run,count,ids,sha,staged=rows[0]
    require(isinstance(ids,list) and all(type(i) is int for i in ids) and count==n,"hour_review_identity")
    job=Job(27,scope[1],str(day),scope[2],campaign_ids=tuple(ids))
    task=Task(scope[0],job.path,identity,day,"manual",slot)
    require(task.task_key==key and schedule._scope(job)==identity,"staged_scope_difference")
    lease=SimpleNamespace(store_id=task.store_id,endpoint=task.endpoint,scope_id=task.scope_id,
                          phase=task.phase,slot=task.slot,report_date=day,task_key=task.task_key,
                          run_id=run,page=1,offset=count,total=count)
    pages=schedule._receive(src,lease,job,schedule.Policy(scope[2],(27,),max_pages=1))
    page,=pages
    require(not page.extracted and len(page.data)==n and page.observed<=staged
            and page.observed.astimezone(PT).date()==slot.astimezone(PT).date()
            and digest(page.body)==sha,"hour_review_digest")
    # Verify ownership with the real publication that authorized this historical request.
    row=src.execute("""SELECT release_id FROM v6.focus_manifest
          WHERE store_id=%s AND sid=%s AND scope_id=%s AND last_day=%s AND published_at<=%s
          ORDER BY release_id DESC LIMIT 1""",(*scope[:2],focus.data_scope(scope[1]),
              slot.astimezone(PT).date(),page.observed)).fetchone()
    require(bool(row),"hour_review_missing_calendar")
    ctx=head(src,dict(store_id=scope[0],sid=scope[1],stage="preview"),row[0])
    roster=discover(src,ctx,scope[2],day)
    require(job.campaign_ids in [roster[i:i+50] for i in range(0,len(roster),50)],"hour_review_binding")
    return lease,job,pages


def write_verified(db,evidence):
    """Validate and append all ODS rows plus the group-level review in the same transaction."""
    from v6_ad_backfill import _coverage
    lease,job,pages=evidence
    day=lease.report_date
    ctx=dict(store_id=lease.store_id,sid=job.sid)
    info=ingest(db,lease.store_id,job.sid,pages,version=V3_VERSION)
    require(info["state"]=="captured" and info["scope"]==lease.scope_id and
            info["rows"]==lease.total and info["first"]==info["last"]==str(day),"hour_review_ingest")
    bid=info["batch"]
    good,blocked=verify_batch(db,job,bid,info["state"],info["rows"])
    anomalies=sorted(x for _,items in blocked.values() for x in items)
    require(sorted(x[2] for x in anomalies)==CASES[day][1] and len(blocked)==len(anomalies)
            and len(good)+sum(n for n,_ in blocked.values())==info["rows"],"hour_review_anomalies")
    if day==date(2026,12,27):
        require(anomalies==[[43,5,-2]],"hour_review_ordinal")
    record(db,lease,bid,pages,blocked,"staged_review")
    grades=_coverage(db,ctx,{lease.scope_id:job},day,day,schedule._now(db),expected=bid)
    require(grades.get((day,lease.scope_id))=="captured","hour_review_conflict")
    return dict(day=str(day),rows=info["rows"],source_sha256=digest(pages[0].body),retained=len(good),
                groups=len({(r["campaign_id"],r["group_id"]) for _,r in good}),
                isolated_groups=len(blocked),anomalies=anomalies,replayed=info["replayed"])


def run(db):
    from w5_publish import fixed
    focus.require_private_roster()
    focus.enable(independent=True)
    require(os.path.ismount("/data") and db.info.host=="/tmp" and db.autocommit,"hour_review_host")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        fixed(db)
        scope=bound(db)
        require(scope[0]=="GOTONOVO-US" and db.execute("""SELECT pg_try_advisory_xact_lock(
                hashtextextended(%s,0))""",("v6:preview-daemon:"+scope[0],)).fetchone()==(True,),
                "hour_review_busy")
        schedule._authorize(db,dict(store_id=scope[0],sid=scope[1]),scope[2])
        report=[write_verified(db,retrieve(db,scope,day)) for day in CASES]
        fixed(db)
        return dict(passed=True,days=report,requests=0)


if __name__=="__main__":
    if sys.argv[1:]!=["--apply"]:
        raise SystemExit(2)
    try:
        with connect(OWNER) as db:
            result=run(db)
        print(canonical(result),flush=True)
    except Exception as exc:
        import traceback
        from pathlib import Path
        print(canonical(dict(passed=False,error=type(exc).__name__,sqlstate=getattr(exc,"sqlstate",None),
            frames=[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-6:]])))
        raise SystemExit(3)
