"""Cooperative scheduling at the boundary between two independent PG receipts."""
from datetime import timezone
import time

from psycopg.pq import TransactionStatus

from v6_metrics import PT
from v6_release import require


_WAIT=150
_STEP=3
# A matching process name alone cannot authorize a pause. Look only at the
# granted single-bigint advisory lock on this database and this role.
_HELD="""
WITH key AS (SELECT hashtextextended(%s,0) AS id)
SELECT current_setting('application_name')='ruiyi-ads-reports'
   AND count(*)=1 AND count(*) FILTER (
      WHERE l.mode='ExclusiveLock' AND a.application_name='ruiyi-ads-check'
        AND a.usename=current_user AND a.datname=current_database()
        AND a.backend_type='client backend' AND a.pid<>pg_backend_pid())=1
FROM key
JOIN pg_catalog.pg_locks l ON l.classid::bigint=((id>>32)&4294967295)
  AND l.objid::bigint=(id&4294967295)
LEFT JOIN pg_catalog.pg_stat_activity a USING(pid)
WHERE l.database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())
  AND l.locktype='advisory' AND l.objsubid=1 AND l.granted
"""


def _idle(db):
    require(not db.closed and db.autocommit and db.info.transaction_status==TransactionStatus.IDLE,
            "report_connection_not_idle")


def _in_window(db):
    now=db.execute("SELECT clock_timestamp()").fetchone()[0]
    if not 10<=now.astimezone(PT).minute<54:
        return None
    return now.astimezone(timezone.utc).replace(minute=0,second=0,microsecond=0)


def wait_for_product(db,*,pause=time.sleep,monotonic=time.monotonic,budget=None):
    """Yield with no open transaction. A cycle shares one bounded wait."""
    from v6_focus_job import LOCK
    _idle(db)
    slot=_in_window(db)
    if not slot:
        return True
    remaining=budget if budget is not None else [_WAIT]
    while db.execute(_HELD,(LOCK,)).fetchone()==(True,):
        _idle(db)
        if remaining[0]<=0:
            return False
        delay=min(_STEP,remaining[0])
        start=monotonic()
        pause(delay)
        remaining[0]-=max(delay,monotonic()-start)
        _idle(db)
        if remaining[0]<0 or _in_window(db)!=slot:
            return False
    return True


def before_jobs(db,check_capacity):
    """Bound all nine jobs and the subsequent operation-log probe together."""
    budget=[_WAIT]
    def ready():
        prior=budget[0]
        if not wait_for_product(db,budget=budget):
            return 'busy'
        if budget[0]!=prior:
            return check_capacity(db)
        return None
    return ready
