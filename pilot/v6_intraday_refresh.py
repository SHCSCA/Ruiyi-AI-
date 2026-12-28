"""One bounded, server-side product recheck for a late intraday ad report.

The reports daemon only requests the existing product worker. It never
publishes a product batch, contacts the provider here, or fixes an amount.
"""
from datetime import timedelta, timezone
import json
import os
import shutil

from psycopg.pq import TransactionStatus

import v6_intraday_check as check
import v6_mcp_brand as brand
import v6_mcp_product as sp
import v6_queue as queue
from v6_context import current
from v6_deployment import DATABASE, DATA_RESERVE_MIB, REPORT_LIMIT_MIB, STORE
from v6_metrics import PERFORMANCE, PT
from v6_pc_capture import _scope
from v6_pc_direct import LOGIN
from v6_read import snapshot
from v6_release import require
from v6_store import canonical

_REPORTS_SESSION = """
    WITH expected AS (
        SELECT hashtextextended('ruiyi:gotonovo-us:ads-host:reports',0) AS k
    )
    SELECT current_database()=%s AND current_user=%s AND current_user=session_user
       AND current_setting('application_name')='ruiyi-ads-reports'
       AND inet_server_port()=5432 AND inet_client_addr()=inet_server_addr()
       AND EXISTS (
         SELECT FROM pg_catalog.pg_locks,expected WHERE pid=pg_backend_pid()
           AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
           AND locktype='advisory' AND mode='ExclusiveLock' AND granted AND objsubid=1
           AND classid::bigint=((k>>32)&4294967295) AND objid::bigint=(k&4294967295))
"""


def _service(db):
    require(os.name=="posix" and db.info.dbname==DATABASE and db.info.user==LOGIN and
            db.execute(_REPORTS_SESSION,(DATABASE,LOGIN)).fetchone()==(True,),
            "not_hosted_reports_session")


def _capacity(db):
    require(os.path.ismount("/data") and shutil.disk_usage("/data").free>DATA_RESERVE_MIB*2**20
            and db.execute("SELECT pg_database_size(current_database()) BETWEEN 1 AND %s",
                           (REPORT_LIMIT_MIB*2**20-1,)).fetchone()==(True,), "recheck_capacity")


def _clock(db):
    return db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)


def _slot(now):
    # Never compete for the first UI slot, or create work near an hour
    # boundary. Folded 01:00 hours have different identities in UTC.
    t=check._utc(now)
    start=check._hour(t)
    if t-start<timedelta(seconds=30) or t.minute>=57:
        return None
    return start+timedelta(seconds=1)


def _regular(db,ctx,now,proof):
    """The selected product receipt must be the original hourly task's actual
    published batch. A transport retry can complete later than the ad reports.
    A UI refresh or our own correction cannot be the basis for another one.
    """
    day=proof["day"]
    hour=check._hour(now)
    task=queue.Task(ctx["store_id"],PERFORMANCE,ctx["scope_id"],day,"intraday",hour)
    return db.execute("""SELECT EXISTS (
        SELECT FROM v6.sys_capture_checkpoint q
          JOIN v6.sys_batch b ON b.store_id=q.store_id AND b.batch_id=q.last_batch
            AND b.scope_id=q.scope_id AND b.endpoint=q.endpoint AND b.first_day=q.report_date
            AND b.last_day=q.report_date
        WHERE q.store_id=%s AND q.scope_id=%s AND q.endpoint=%s AND q.report_date=%s
          AND q.phase='intraday' AND q.slot=%s AND q.task_key=%s AND q.status='checked'
          AND q.last_batch=%s AND b.state='checked' AND b.received_at=%s
          AND b.received_at>=q.slot AND b.received_at<=q.completed_at AND q.completed_at<=%s)""",
        (task.store_id,task.scope_id,task.endpoint,day,hour,task.task_key,ctx["batches"][day],
         proof["product_at"],now)).fetchone()==(True,)


def _pinned(db,ctx,scope,now,proof):
    day=proof["day"]
    if _scope(db)!=scope or current(db,scope[0])!=ctx or not _regular(db,ctx,now,proof):
        return False
    for name in ("sp","brand"):
        entry=proof["reports"][name]
        if check._seal(db,name,scope,day,entry["last_seen"],now)!=entry:
            return False
    return True


def _state(db,task):
    # Both a terminal automatic request and a later manual request supersede
    # this hour's candidate. No failed task or paused gate is reset here.
    row=db.execute("""
        SELECT EXISTS (SELECT FROM v6.sys_capture_gate
                   WHERE store_id=%s AND endpoint=%s AND (paused OR not_before>clock_timestamp())),
               EXISTS (SELECT FROM v6.sys_capture_checkpoint WHERE store_id=%s AND task_key=%s),
               EXISTS (SELECT FROM v6.sys_capture_checkpoint
                   WHERE store_id=%s AND endpoint=%s AND scope_id=%s AND report_date=%s
                     AND phase='intraday' AND status IN ('pending','running','retry')),
               EXISTS (SELECT FROM v6.sys_capture_fence
                   WHERE store_id=%s AND endpoint=%s AND scope_id=%s AND report_date=%s AND slot>=%s),
               EXISTS (SELECT FROM v6.sys_capture_checkpoint WHERE store_id=%s AND endpoint=%s
                   AND scope_id=%s AND report_date=%s AND slot>=%s)""",
         (task.store_id,task.endpoint,task.store_id,task.task_key,
          task.store_id,task.endpoint,task.scope_id,task.report_date,
          task.store_id,task.endpoint,task.scope_id,task.report_date,task.slot,
          task.store_id,task.endpoint,task.scope_id,task.report_date,task.slot)).fetchone()
    paused,seen,active,fenced,later=row
    if paused:
        return "paused"
    if seen:
        return "already_requested"
    if active:
        return "busy"
    if fenced or later:
        return "superseded"
    return None


def _submit(db,ctx,scope,now,proof):
    """Recheck all pins under short try-locks. No provider IO in this transaction."""
    day=now.astimezone(PT).date()
    slot=_slot(now)
    require(ctx["store_id"].lower()==STORE and ctx["stage"]=="preview" and
            (ctx["store_id"],ctx["sid"])==scope[:2] and ctx["intraday"] is True and
            day==ctx["last"]==proof["day"] and day in ctx["batches"],"invalid_refresh_scope")
    if slot is None or proof["status"]!="mismatch" or not proof["different_channels"]:
        return "waiting"
    task=queue.Task(scope[0],PERFORMANCE,ctx["scope_id"],day,"intraday",slot)
    domain=(task.store_id,task.endpoint,task.scope_id,str(day))
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='1s'")
        db.execute("SET LOCAL statement_timeout='6s'")
        _service(db)
        live="v6:live:"+json.dumps(domain)
        publication=canonical(["v6-release",scope[0],ctx["scope_id"],"preview"])
        for key in (live,publication):
            if db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(key,)).fetchone()!=(True,):
                return "busy"
        for query in (sp._LOCK,brand._LOCK):
            if db.execute(query).fetchone()!=(True,):
                return "busy"
        # The queue guard also freezes lease/gate/fence and store changes.
        queue.guard_writes(db)
        stamp=_clock(db)
        if _slot(stamp)!=slot or stamp<now or not _pinned(db,ctx,scope,stamp,proof):
            return "changed"
        stop=_state(db,task)
        if stop:
            return stop
        _capacity(db)
        if queue.enqueue(db,task)!=task.task_key:
            return "busy"
        row=db.execute("""SELECT phase,status,slot,not_before,attempt
            FROM v6.sys_capture_checkpoint WHERE store_id=%s AND task_key=%s AND endpoint=%s
            AND scope_id=%s AND report_date=%s""",(task.store_id,task.task_key,task.endpoint,
                                                  task.scope_id,day)).fetchone()
        require(row==("intraday","pending",slot,slot,0),"invalid_refresh_readback")
        end=_clock(db)
        require(end>=stamp and _slot(end)==slot,"refresh_hour_changed")
    return "queued"


def _same_reports(db,scope,day,prior):
    # Products and ads are published independently. A same-hour replacement
    # must invalidate an earlier comparison even if the product head is fixed.
    for feed,table in check._TABLES.items():
        rows=db.execute(f"""SELECT capture_id,last_seen FROM lx_source.{table}
                  WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day=%s
                  ORDER BY last_seen DESC,sealed_at DESC,capture_id DESC LIMIT 2""",
                        (*scope,day)).fetchall()
        if not rows or (len(rows)>1 and rows[0][1]==rows[1][1]):
            return False
        if rows[0]!=(prior[feed]["capture_id"],prior[feed]["last_seen"]):
            return False
    return True


def tick(db,completed=None):
    """Called only by the continuously running reports lane after its commits."""
    require(db.autocommit and db.info.transaction_status==TransactionStatus.IDLE,
            "idle_refresh_session_required")
    with snapshot(db):
        _service(db)
        now=_clock(db)
        slot=_slot(now)
        if slot is None:
            return "waiting",completed
        ctx=current(db)
        scope=_scope(db)
        mark=(slot,ctx["release_id"])
        if completed==mark or (completed and completed[:2]==mark and len(completed)==3 and
                               _same_reports(db,scope,now.astimezone(PT).date(),completed[2])):
            return "unchanged",completed
        proof=check.inspect_today(db,ctx,scope,now)
        if proof["status"]=="mismatch" and not _regular(db,ctx,now,proof):
            return "still_different",(*mark,proof["reports"])
    if proof["status"]=="matched":
        return "matched",(*mark,proof["reports"])
    if proof["status"]!="mismatch":
        return "waiting",completed
    outcome=_submit(db,ctx,scope,now,proof)
    return outcome,mark if outcome in ("queued","already_requested","superseded") else completed
