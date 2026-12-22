"""Bounded feeder for the single-store PG preview. Never fetch or publish here."""
from datetime import date, timedelta
import sys
import time
from v6_context import current
from v6_deployment import DATABASE
from v6_metrics import InvalidEvidence, PERFORMANCE, PT
from v6_periods import planned
from v6_product_history import plan, enqueue
from v6_queue import guard_writes
from v6_release import require
from v6_schedule import Policy
from v6_store import connect, canonical

FIRST = date(2025, 12, 8)
LIMIT = 89
POLICY = Policy(storage_path="/data", min_free_mib=4500, max_db_mib=13000)
RESERVE = timedelta(seconds=75)


def _waiting(control):
    """An ordinary midnight rollover or a transient cooldown is not a terminal fault."""
    blockers = set(control['blockers'])
    waiting = {'close_previous_day_first', 'endpoint_cooldown'}
    active = control['existing']
    if not active:
        return bool(blockers) and blockers <= waiting
    return (len(active) == 1 and active[0]['count'] == 1 and active[0]['phase'] == 'manual'
            and active[0]['status'] in ('pending', 'running', 'retry')
            and blockers <= waiting | {'existing_task', 'day_fenced'})


def _open_hour(now, received):
    # The first publication of each elapsed hour belongs to the live collector.
    # A local wall clock would merge the two fall-back 01:00 hours.
    return (received <= now and int(received.timestamp()) // 3600 ==
            int(now.timestamp()) // 3600 == int((now + RESERVE).timestamp()) // 3600)


def _reserved(db, ctx):
    if not ctx['intraday']:
        return True
    now, received = db.execute("""SELECT clock_timestamp(),received_at FROM v6.sys_batch
        WHERE store_id=%s AND scope_id=%s AND batch_id=%s AND first_day=last_day
          AND last_day=%s AND state='checked' AND source_kind='response'""",
        (ctx['store_id'],ctx['scope_id'],ctx['batches'][ctx['last']],ctx['last'])).fetchone()
    if now.astimezone(PT).date() != ctx['last'] or not _open_hour(now, received):
        return True
    # The coordinator adds period controls only on an idle pass. Reserve the
    # slot even when it has not inserted the control yet, including the 1-day
    # check whose phase is 'manual'. Never compete with another manual job.
    controls = [job.task_key for job in planned(ctx,ctx,now) if job.slot <= now + RESERVE]
    return db.execute("""SELECT EXISTS(SELECT FROM v6.sys_capture_checkpoint
          WHERE store_id=%s AND endpoint=%s AND status IN ('pending','retry','running')
          AND (status='running' OR phase='manual' OR not_before<=clock_timestamp()+%s::interval))
        OR EXISTS(SELECT FROM unnest(%s::text[]) t(task_key) WHERE NOT EXISTS(
          SELECT FROM v6.sys_capture_checkpoint q WHERE q.store_id=%s AND q.task_key=t.task_key))""",
        (ctx['store_id'],PERFORMANCE,RESERVE,controls,ctx['store_id'])).fetchone() != (False,)


def step(db):
    ctx = current(db)
    require(db.info.dbname == DATABASE and db.info.host == '/tmp' and db.info.port == 5432
            and ctx['stage'] == 'preview' and ctx['store_id'].lower() == 'gotonovo-us',
            'designated_warehouse_required')
    require(db.execute("""SELECT EXISTS (
        SELECT FROM pg_stat_activity p JOIN pg_locks l USING(pid)
        WHERE p.datname=current_database() AND p.application_name='ruiyi-pg-collector24'
          AND p.usename='ruiyi' AND l.locktype='advisory' AND l.granted)""").fetchone() == (True,),
        'collector_offline')
    control = plan(db, FIRST, POLICY)
    if not control['missing_days']:
        return 'complete', control
    require(0 < control['missing_days'] <= LIMIT and control['storage']=='ready','outside_approved_range')
    if control['blockers'] or control['existing']:
        return ('remaining' if _waiting(control) else 'hold'), control
    require(control['release_id']==ctx['release_id'], 'release_changed')
    adjacent = ctx['first'] - timedelta(days=1)
    require(control['can_enqueue'] and FIRST <= adjacent and control['candidate_day']==str(adjacent)
            and control['missing_days']==(ctx['first']-FIRST).days, 'invalid_adjacent_plan')
    # The guard prevents another writer from inserting a competing request
    # between the priority check and the single adjacent-day insertion.
    with db.transaction():
        guard_writes(db)
        if _reserved(db,ctx):
            return 'remaining',control
        outcome=enqueue(db,FIRST,release_id=control['release_id'],plan_sha256=control['plan_sha256'],policy=POLICY)
        require(outcome['report_date']==control['candidate_day'] and outcome['status']=='enqueued'
                and outcome['phase']=='manual' and outcome['published'] is False,'invalid_receipt')
    return 'queued',control


def main():
    deadline=time.monotonic()+4*3600
    last=None
    with connect() as db:
        require(db.execute("SELECT pg_try_advisory_lock(hashtextextended('ruiyi-test-history-24',0))").fetchone()==(True,),
                'already_active')
        while time.monotonic() < deadline:
            try:
                state, check=step(db)
            except InvalidEvidence as exc:
                if str(exc) in ('queue_changed','publication_busy','release_changed','replan_required','business_day_changed'):
                    time.sleep(12)
                    continue
                raise
            point=(state,check['missing_days'])
            if point != last:
                print(canonical(dict(status=state,first=check['closed_first'],missing=check['missing_days'],
                                     release=check['release_id'])),flush=True)
                last=point
            if state=='complete':
                return 0
            if state=='hold':
                return 2
            time.sleep(30 if state=='queued' else 18)
    return 3


if __name__=="__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(canonical(dict(status='held',error=type(exc).__name__)),flush=True)
        sys.exit(2)
