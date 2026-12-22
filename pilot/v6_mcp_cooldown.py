"""Single-provider cooldown across collector services, independent of report commits."""
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
import os
import re
import secrets
import time

from v6_metrics import InvalidEvidence

_SESSION = ContextVar("v6_mcp_rate_window", default=None)
_REASON = "mcp_rate_limited"
_TICKET = ContextVar("mcp_template_ticket",default=None)
_SLOT = "SELECT lx_source.reserve_mcp_supplement(%s,%s,%s)"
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


@contextmanager
def _fixed_ticket(proof,profile,day,*,catalog):
    from v6_store import canonical
    if (_SESSION.get() is None or _TICKET.get() is not None
            or not isinstance(proof,str) or not re.fullmatch("[a-f0-9]{64}",proof)):
        raise InvalidEvidence("mcp_supplement_required")
    if catalog:
        requests=[("help",dict(query="分时",limit=50))]
    else:
        from v6_lingxing_read import CAMPAIGN,request
        args=request(CAMPAIGN,profile,day,day,ads_strategy=["TimingTactics"])
        requests=[("help",dict(query=CAMPAIGN,limit=50)),("search",dict(toolId=CAMPAIGN)),
                  *(("action",dict(toolId=CAMPAIGN,params=dict(args,page=n))) for n in (1,2))]
    sequence=[
        ("initialize",canonical(dict(protocolVersion="2025-03-26",capabilities={},
            clientInfo=dict(name="Ruiyi Ads",version="1.0"))),False),
        ("notifications/initialized","{}",True),("tools/list","{}",False),
        *(("tools/call",canonical(dict(name=name,arguments=params)),False) for name,params in requests)]
    token=_TICKET.set((proof,secrets.token_hex(16),iter(enumerate(sequence,1))))
    try:
        yield
    finally:
        _TICKET.reset(token)


def timing_ticket(proof,profile,day):
    """One fixed discovery sequence and at most two pages of the same read."""
    return _fixed_ticket(proof,profile,day,catalog=False)


def catalog_ticket(proof):
    """Use the same reserved quota as the existing one-off report. No action."""
    return _fixed_ticket(proof,None,None,catalog=True)


def _reserve(db,rpc):
    from v6_store import canonical
    ticket=_TICKET.get()
    if ticket is None or rpc is None or db.autocommit is not True:
        raise InvalidEvidence("mcp_supplement_required")
    proof,nonce,steps=ticket
    method,params,notify=rpc
    ordinal,expected=next(steps,(None,None))
    if expected!=(method,canonical(params),notify) or type(notify) is not bool:
        raise InvalidEvidence("mcp_supplement_scope")
    # Every slot is charged in its own transaction, including failed HTTP
    # attempts. Only a positive pacing delay may be checked one more time.
    for attempt in (0,1):
        seconds,=db.execute(_SLOT,(proof,nonce,ordinal)).fetchone()
        if type(seconds) not in (float,int):
            raise ValueError()
        if seconds==0:
            return
        if seconds<0:
            raise InvalidEvidence("mcp_supplement_denied")
        if attempt or not 0<seconds<=15:
            raise ValueError()
        time.sleep(seconds+0.025)


def check(*,reserve=False,rpc=None):
    session=_SESSION.get()
    if session is None:
        if reserve or os.environ.get("RUIYI_LX_MCP_CREDENTIAL"):
            raise InvalidEvidence("mcp_cooldown_unavailable")
        return
    try:
        db=session()
        row=db.execute(_READ).fetchone()
        if not row or type(row[0]) is not bool:
            raise ValueError()
        if not row[0] and reserve:
            _reserve(db,rpc)
    except InvalidEvidence:
        raise
    except Exception:
        raise InvalidEvidence("mcp_cooldown_unavailable") from None
    if row[0]:
        raise InvalidEvidence(_REASON)
    if os.environ.get("RUIYI_LX_MCP_CREDENTIAL") and _TICKET.get() is None:
        raise InvalidEvidence("mcp_supplement_required")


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
