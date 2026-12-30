"""Test-host-only targeted product intake. No CLI override or all-store fallback."""
from datetime import timedelta
import os
import sys
import time
import v6_primary

from v6_ad_host import host_connection, _product_capacity as _capacity
from v6_ad_host_audit import _services
from v6_ad_pulse import _hour, snapshot as pulse
from v6_context import current
from v6_deployment import ENV as DEPLOYMENT_ENV
from v6_focus_capture import collect, _clock, _service
from v6_history_worker import _reserved as _reservation
from v6_lingxing_pg import bound
from v6_lingxing_read import Reader, checked_requests
from v6_metrics import PT, InvalidEvidence
from v6_read import snapshot
from v6_release import require
from v6_store import canonical

LOCK="ruiyi:gotonovo-us:four-parents:v1"
SAFE_STATUS={"new","reference","archive"}
_TRANSIENT={"collector_busy","timing_priority"}
_PAUSES=(5,9,13)
_WAIT_LIMIT=150
_BACKOFF=45
# The oneshot has TimeoutStartSec=360. Leave two minutes to start a
# replacement reader and at least a minute for the last RPC and PG commit.
_RETRY_BEFORE=240
_RPC_BEFORE=300
_OWNED="""SELECT count(DISTINCT k.name)=2 FROM unnest(%s::text[]) AS k(name)
    JOIN pg_catalog.pg_locks l ON l.classid::bigint=((hashtextextended(k.name,0)>>32)&4294967295)
       AND l.objid::bigint=(hashtextextended(k.name,0)&4294967295)
    WHERE l.locktype='advisory' AND l.objsubid=1 AND l.pid=pg_backend_pid()
       AND l.mode='ExclusiveLock' AND l.granted"""


def _openapi_priority(db,scope):
    """Shared ownership vetoes. Each lane also enforces its own admission clock."""
    services,locks=_services(db)
    # MCP is optional. Only a fully absent service has no scheduling
    # claim. A partial registration or an unrecognised holder still vetoes.
    if (set(services)!={"timing","reports"} or set(locks)!={"timing","terms","sp","brand"}
            or any(not s["exclusive"] and not
                   (s.get("connections")==s.get("lock_holders")==s.get("matching_holders")==0)
                   for s in services.values())):
        return "services_unavailable"
    if any(status not in {"idle","held"} for status in locks.values()):
        return "unexpected_holder"
    if "held" in locks.values():
        return "collector_busy"
    if services["timing"]["exclusive"]:
        timing=pulse(db,scope)
        if not timing.online:
            return "timing_offline"
        if timing.pending:
            return "timing_priority"
    return None


def _reserved(db,p):
    """The shared guard groups unknown lock owners and expected work together."""
    if v6_primary.current_primary() is not None:
        if not 10<=p["now"].astimezone(PT).minute<54:
            return "hourly_priority"
        return _openapi_priority(db,p["scope"])
    reason=_reservation(db,p)
    if reason=="collector_busy":
        services,locks=_services(db)
        if not all(s["exclusive"] for s in services.values()):
            return "services_unavailable"
        if any(v not in ("idle","held") for v in locks.values()):
            return "unexpected_holder"
    elif reason=="timing_priority" and not pulse(db,p["scope"]).online:
        return "timing_offline"
    return reason


class _Deferred(Exception):
    """Internal, fixed reasons only. No provider or database text."""


class _Round:
    rpc_budget=_RPC_BEFORE

    def __init__(self,db,scope,now,pause,since):
        self.db,self.scope,self.pause=db,scope,pause
        self.start=self.previous=now
        self.slot=_hour(now)
        self.day=now.astimezone(PT).date()
        self.since=since
        self.waited=self.attempt=0
        self.retried=False
        self.provider="openapi" if v6_primary.current_primary() is not None else "mcp"

    def _elapsed(self,clock):
        return max(time.monotonic()-self.since,(clock-self.start).total_seconds())

    def _clock(self):
        now=_clock(self.db)
        if now<self.previous or _hour(now)!=self.slot or now.astimezone(PT).date()!=self.day:
            raise _Deferred("focus_hour_changed")
        self.previous=now
        return now

    def _sleep(self,delay,reason):
        if (self.pause is None or self.waited+delay>_WAIT_LIMIT or self.previous.astimezone(PT).minute<10
                or self.previous+timedelta(seconds=delay)>=self.slot+timedelta(minutes=54)):
            raise _Deferred(reason)
        if self._elapsed(self.previous)+delay>=self.rpc_budget:
            raise _Deferred("wait_expired")
        started=time.monotonic()
        self.pause(delay)
        duration=max(delay,time.monotonic()-started)
        _service(self.db)
        return duration

    def ready(self,sleeping=0,*,retry_day=None):
        # Sleep outside transactions. Retry only the date still awaiting
        # evidence, retaining the pass lock and any held day lock.
        while True:
            with snapshot(self.db):
                _capacity(self.db)
                before=self.previous
                clock=self._clock()
                if sleeping:
                    self.waited+=max(sleeping,(clock-before).total_seconds())
                    if self.waited>_WAIT_LIMIT or not 10<=clock.astimezone(PT).minute<54:
                        raise _Deferred("wait_expired")
                    require(bound(self.db)==self.scope,"invalid_focus_binding")
                if retry_day is not None:
                    locks=[LOCK,f"ruiyi:focus-product:{self.scope[0]}:{retry_day}"]
                    require(self.db.execute(_OWNED,(locks,)).fetchone()==(True,),"focus_lock_lost")
                    if self._elapsed(clock)>=_RETRY_BEFORE:
                        raise _Deferred("wait_expired")
                reason=_reserved(self.db,dict(now=clock,scope=self.scope))
            if reason is None:
                return
            if reason not in _TRANSIENT:
                safe={"hourly_priority","services_unavailable","unexpected_holder","timing_offline"}
                raise _Deferred(reason if reason in safe else "unavailable")
            delay=_PAUSES[self.attempt%len(_PAUSES)]
            if retry_day is not None and self._elapsed(clock)+delay>=_RETRY_BEFORE:
                raise _Deferred("wait_expired")
            sleeping=self._sleep(delay,reason)
            self.attempt+=1

    def _before_rpc(self):
        # Initialization, schema discovery and action may each need multiple
        # RPCs. Never start another one on a stale slot or near service expiry.
        clock=self._clock()
        if self._elapsed(clock)>=self.rpc_budget or not 10<=clock.astimezone(PT).minute<54:
            raise _Deferred("wait_expired")

    def _read(self,sid,requested,children):
        self._before_rpc()
        primary=v6_primary.current_primary()
        if primary is not None:
            # Never turn a transport failure into a different data source.
            # Only a complete, verified round may publish a new version.
            self.provider="openapi"
            return primary.read(sid,requested,children,self._before_rpc)
        # Legacy explicit/offline readers are not a fallback for the deployed job.
        require(not os.environ.get(DEPLOYMENT_ENV) and not os.environ.get("RUIYI_FOCUS_OPENAPI"),
                "missing_explicit_connector")
        self.provider="mcp"
        with checked_requests(self._before_rpc):
            return Reader().product_check(sid,requested,children)

    def product_check(self,sid,requested,children):
        """The only retry boundary: the read, strictly before receipt writes."""
        if not self.retried:
            try:
                return self._read(sid,requested,children)
            except InvalidEvidence as exc:
                if str(exc)!="mcp_connection_failed":
                    raise
                if self._elapsed(self._clock())+_BACKOFF>=_RETRY_BEFORE:
                    raise
            self.retried=True
            self.ready(self._sleep(_BACKOFF,"wait_expired"),retry_day=requested)
        return self._read(sid,requested,children)


def run(db,*,pause=None,since=None):
    """Refresh D0 through D-2; only an interrupted focus head can authorize repairs."""
    if since is None:
        since=time.monotonic()
    _service(db)
    if db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(LOCK,)).fetchone()!=(True,):
        return dict(status="busy",results=[])
    try:
        with snapshot(db):
            scope=bound(db)
            ctx=current(db)
            now=_clock(db)
            day=now.astimezone(PT).date()
            require(scope[:2]==(ctx["store_id"],ctx["sid"]) and scope[0]=="GOTONOVO-US"
                    and ctx["stage"]=="preview","invalid_focus_binding")
        results=[]
        window=_Round(db,scope,now,pause,since)
        for age in range(3):
            requested=day-timedelta(days=age)
            try:
                window.ready()
                if pause is None and not os.environ.get(DEPLOYMENT_ENV) and v6_primary.current_primary() is None:
                    entry=collect(db,requested)
                else:
                    entry=collect(db,requested,reader=window)
            except _Deferred as stop:
                return dict(status="deferred",reason=stop.args[0],results=results)
            if entry.get("source")=="busy":
                return dict(status="busy",results=results)
            require(entry["day"]==str(requested) and entry["rows"]==28
                    and entry["source"] in SAFE_STATUS,"invalid_targeted_result")
            compare=entry["comparison"]
            rates=entry["rate_check"]
            require(rates["fields"]==84 and rates["rows"]==28,"invalid_rate_count")
            results.append(dict(day=str(requested),rows=28,source=entry["source"],at=entry["at"],
                                provider=entry.get("provider","mcp"),
                                rate_status=rates["status"],rate_checks=rates["fields"],
                                zero_conventions=rates["zero_convention"],rate_differences=rates["different"],
                                rate_unknown=rates["unknown"],
                                comparison=compare["status"],checked=compare["compared"],
                                different=compare["different"],version=compare["release_id"]))
        status="review" if any(r["rate_status"]!="matched" or r["comparison"]!="matched"
                               for r in results) else "observed"
        if all(r["rate_status"]=="matched" for r in results):
            from v6_focus_release import missing_closes
            with snapshot(db):
                missing=missing_closes(db,scope,ctx,now)
            for requested,pin in missing.items():
                try:
                    window.ready()
                    entry=collect(db,requested,reader=window,_closing=pin)
                except _Deferred as stop:
                    return dict(status="deferred",reason=stop.args[0],results=results)
                if entry.get("source")=="busy":
                    return dict(status="busy",results=results)
                require(entry["day"]==str(requested) and entry["rows"]==28 and
                        entry["intraday"] is False and entry["source"] in SAFE_STATUS and
                        entry["rate_check"]["status"]=="matched" and entry["rate_check"]["fields"]==84,
                        "stale_focus_close")
            if missing:
                return dict(status=status,results=results,repaired_closes=len(missing))
        return dict(status=status,results=results)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(LOCK,)).fetchone()==(True,),
                    "focus_lock_lost")


def available_cycle(db,*,pause=time.sleep,since=None):
    """Share the wait budget and one transport retry across the rolling dates."""
    with v6_primary.session():
        if os.environ.get(DEPLOYMENT_ENV):
            require(v6_primary.current_primary() is not None,"missing_explicit_connector")
        return run(db,pause=pause,since=since)


def main(args):
    if args!=["--rolling"]:
        return 2
    since=time.monotonic()
    try:
        with host_connection("check") as db:
            if os.environ.get("RUIYI_INTRADAY_SLOT")=="1":
                from w11_close import roll
                print(canonical(roll(db)),flush=True)
                return 0
            report=available_cycle(db,since=since)
            print(canonical(report),flush=True)
            if report["status"] not in ("observed","review"):
                return 3
            # The legacy comparison can change as Lingxing updates attribution.
            # A same-receipt math error, missing ASIN or stale date is fatal.
            if len(report["results"])!=3 or any(r["rate_status"]!="matched" for r in report["results"]):
                print(canonical(dict(status="withheld",reason="invalid_rates")),flush=True)
                return 3
            from v6_focus_release import publish
            event=publish(db)
            print(canonical(event),flush=True)
            return 0
    except InvalidEvidence as exc:
        safe={"focus_backfill_required","stale_focus_close","incomplete_focus_round",
              "focus_hour_changed","focus_ratio_mismatch","focus_members_incomplete",
              "invalid_focus_pair","incomplete_focus_products","focus_publisher_busy",
              "mcp_connection_failed","mcp_http_rejected","mcp_query_rejected","mcp_tool_unavailable",
              "mcp_rate_limited","focus_input_changed","focus_lock_lost",
              "invalid_api_account","openapi_rate_limited","openapi_rejected","openapi_grant_rejected",
              "missing_explicit_connector","invalid_relay_config","invalid_focus_provider",
              "primary_temporarily_unavailable"}
        reason=str(exc) if str(exc) in safe else "invalid_evidence"
        print(canonical(dict(status="withheld",reason=reason)),flush=True)
        return 2
    except Exception:
        # Do not serialize upstream payloads, connection details or headers.
        print(canonical(dict(status="unavailable")),flush=True)
        return 2


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
