"""Operator repair of one SP history gap after a verified paging failure.

This only appends a dated request to the existing worker's attempt ledger.
There is no provider client here, no second writer and no batch replacement.
"""
from datetime import date,timedelta
import os

from psycopg.pq import TransactionStatus

import v6_gap_attempts as events
import v6_report_gaps as gaps
from v6_ad_host import host_connection
from v6_context import current
from v6_history_worker import LOCK
from v6_release import require


_REASON="sp_pagination_review"
_OWNER="""WITH k AS (select hashtextextended(%s,0) as key)
    SELECT count(*)=1 AND bool_and(a.application_name='ruiyi-ads-history'
        AND a.datname=current_database() AND a.usename=current_user AND a.pid<>pg_backend_pid())
    FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_stat_activity a USING(pid) CROSS JOIN k
    WHERE l.locktype='advisory' AND l.objsubid=1 AND l.granted AND l.mode='ExclusiveLock'
      AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
      AND l.classid::bigint=((k.key>>32)&4294967295) AND l.objid::bigint=(k.key&4294967295)"""


def _active(db):
    return db.execute(_OWNER,(LOCK,)).fetchone()==(True,)


def _request(db,day,submit):
    scope=gaps._scope(db)
    identity=f"ruiyi:ad-recovery:{scope[0]}:{scope[2]}:sp:{day}"
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='1s'")
        require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                           (identity,)).fetchone()==(True,),"review_busy")
        ctx=current(db)
        stamp=gaps._stamp(db)
        today=gaps._validate(ctx,scope,"sp",day,stamp)
        existing=gaps.ad_days(db,ctx,scope,"sp",[day],stamp)[day]["state"]
        if existing!="missing" or not gaps._absent(db,scope,"sp",day):
            return dict(day=str(day),status="preserved",existing=existing)
        entries=db.execute("""SELECT state,reason,attempted_at FROM lx_source.report_recovery_attempt
              WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day=%s AND feed='sp'
              ORDER BY attempt_id DESC LIMIT 3""",(*scope,day)).fetchall()
        if len(entries)!=2 or [(state,code) for state,code,_ in entries]!=[
                ("held","product_page_drift"),("started","collecting")]:
            return dict(day=str(day),status="not_eligible")
        require(entries[1][2]<=entries[0][2]<=stamp,"invalid_attempt_clock")
        require(_active(db),"history_worker_not_running")
        gaps._capacity(db)
        expected=gaps._control(db,ctx,"sp",day)
        result=dict(day=str(day),status="eligible",expected_spend=str(expected),
                    release=ctx["release_id"],restart_page=1)
        if not submit:
            return result
        final=gaps._stamp(db)
        live=current(db)
        require(final>=stamp and live["batches"].get(day)==ctx["batches"][day] and gaps._scope(db)==scope
                and gaps._validate(live,scope,"sp",day,final)==today and gaps._absent(db,scope,"sp",day)
                and _active(db),"review_scope_changed")
        gaps._capacity(db)
        at=final+timedelta(seconds=5)
        events.record(db,scope,day,"sp","retry",_REASON,at)
        last=events.latest(db,scope,day,day)[day,"sp"]
        require(last["state"]=="retry" and last["reason"]==_REASON and last["attempts"]==1
                and last["retry_at"]==at,"review_request_not_recorded")
        return dict(result,status="requested",retry_at=at.isoformat(timespec="seconds"))


def request(day,*,submit=False):
    require(type(day) is date and type(submit) is bool and os.name=="posix","invalid_host_review")
    with host_connection("history") as db:
        require(db.autocommit and db.info.transaction_status==TransactionStatus.IDLE,"review_session")
        return _request(db,day,submit)
