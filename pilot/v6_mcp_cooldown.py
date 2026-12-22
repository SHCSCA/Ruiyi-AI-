"""Single-provider cooldown across collector services, independent of report commits."""
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
import time

from v6_metrics import InvalidEvidence

_SESSION = ContextVar("v6_mcp_rate_window", default=None)
_REASON = "mcp_rate_limited"
_SPACING = 1.25
_SLOT = """UPDATE lx_source.mcp_rate_window SET last_request_at=clock_timestamp()
    WHERE source='GOTONOVO-US' AND (blocked_until IS NULL OR blocked_until<=clock_timestamp())
    AND (last_request_at IS NULL OR last_request_at<=clock_timestamp()-make_interval(secs=>%s))
    RETURNING true"""
_WAIT = """SELECT COALESCE(blocked_until>clock_timestamp(),false),
    extract(epoch from last_request_at+make_interval(secs=>%s)-clock_timestamp())
    FROM lx_source.mcp_rate_window WHERE source='GOTONOVO-US'"""
_READ = """SELECT COALESCE(blocked_until>clock_timestamp(),false)
           FROM lx_source.mcp_rate_window WHERE source='GOTONOVO-US'"""
# Serialize observations from different services on the singleton. A second
# in-flight request must not count twice or shorten a prior Retry-After.
_WRITE = """
WITH locked AS MATERIALIZED (
    SELECT source,limited_at,blocked_until,strikes FROM lx_source.mcp_rate_window
    WHERE source='GOTONOVO-US' FOR UPDATE
), observed AS MATERIALIZED (
    SELECT *,clock_timestamp() AS instant FROM locked
), next_window AS (
    SELECT *,CASE WHEN blocked_until>instant THEN strikes
                  WHEN blocked_until>instant-interval '2 hours' THEN least(strikes+1,4)
                  ELSE 1 END AS step
    FROM observed
)
UPDATE lx_source.mcp_rate_window t SET
 limited_at=CASE WHEN w.blocked_until>w.instant THEN w.limited_at ELSE w.instant END,
 strikes=w.step,
 blocked_until=greatest(w.blocked_until,
    w.instant+make_interval(secs=>greatest(%s::bigint,
        CASE WHEN w.blocked_until>w.instant THEN 0
             ELSE (ARRAY[900,1800,2700,3600])[w.step] END)::double precision))
FROM next_window w WHERE w.source=t.source
RETURNING t.strikes,t.blocked_until,t.limited_at,w.instant
"""
_DIAGNOSTIC = """INSERT INTO lx_source.mcp_rate_diagnostic
    (window_started_at,received_at,rpc_method,tool,target_tool,trace_id,request_id)
    VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING"""


@contextmanager
def using(factory):
    """Lazily open an autocommit connection. Never commit the business session."""
    with ExitStack() as stack:
        connection=None
        def get():
            nonlocal connection
            if connection is None or connection.closed:
                connection=stack.enter_context(factory())
                if connection.autocommit is not True:
                    raise InvalidEvidence("mcp_cooldown_unavailable")
            return connection
        token=_SESSION.set(get)
        try:
            yield
        finally:
            _SESSION.reset(token)


def _reserve(db):
    # Use one PG clock for every process, including initialization and schema
    # discovery. The conditional UPDATE commits before any sleep or network IO.
    until=time.monotonic()+12
    while True:
        if db.execute(_SLOT,(_SPACING,)).fetchone()==(True,):
            return True
        waiting,left=db.execute(_WAIT,(_SPACING,)).fetchone()
        if waiting is True:
            return False
        seconds=max(0.025,float(left))
        if seconds>_SPACING+0.5 or time.monotonic()+seconds>until:
            raise ValueError()
        time.sleep(seconds)


def check(*,reserve=False):
    session=_SESSION.get()
    if session is None:
        return
    try:
        db=session()
        row=(not _reserve(db),) if reserve else db.execute(_READ).fetchone()
        if not row or type(row[0]) is not bool:
            raise ValueError()
    except Exception:
        raise InvalidEvidence("mcp_cooldown_unavailable") from None
    if row[0]:
        raise InvalidEvidence(_REASON)


def limited(retry_after=None, *, diagnostic=None):
    """Commit the original cooldown first, even if the optional diagnostic fails.

    Only a confirmed provider response supplies a callback. Local refusals
    from check() never fabricate a second upstream incident.
    """
    session=_SESSION.get()
    if session is not None:
        delay=retry_after if type(retry_after) is int and retry_after>=0 else 0
        try:
            db=session()
            row=db.execute(_WRITE,(delay,)).fetchone()
            if not row or row[0] not in (1,2,3,4):
                raise ValueError()
        except Exception:
            raise InvalidEvidence("mcp_cooldown_unavailable") from None
        if diagnostic is not None:
            try:
                method,tool,target,trace_id,request_id=diagnostic()
                db.execute(_DIAGNOSTIC,(row[2],row[3],method,tool,target,trace_id,request_id))
            except Exception:
                # No handler may log the body, headers or SQL exception.
                # The rate window lives on the independent autocommit session.
                pass
    raise InvalidEvidence(_REASON) from None
