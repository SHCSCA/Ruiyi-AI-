"""One Beijing 07:00 service invocation, retaining Pacific business dates.

The ordinary collector and operator-pinned repairs keep their original hours.
Only an unsent date can continue in the second window. A reported error or
an ambiguous transport result is never turned into a new supplier request.
"""
from contextlib import ExitStack, contextmanager
from datetime import timedelta
import os
import time
from zoneinfo import ZoneInfo

import v6_focus_capture as cap
import v6_focus_job as job
import v6_primary as primary
from v6_metrics import InvalidEvidence, PT
from v6_release import require
from w5_publish import capacity


BEIJING=ZoneInfo("Asia/Shanghai")
# Times relative to 07:00. Leave the product lane free at :01, :16, :22
# and :31. End dispatch with room for the 30s HTTP timeout and a full
# rolling minute before :06 SP and :46 intraday. W8 follows this oneshot.
WINDOWS=((90,265),(1950,2605))
QUIET=61
MAX_ELAPSED=44*60


def enabled():
    return os.environ.get("RUIYI_PRODUCT_PACING")=="1"


def morning(at):
    local=at.astimezone(BEIJING)
    return (local.hour,local.minute)==(7,0)


def release_requested():
    return os.environ.get("RUIYI_RECHECK_RELEASE")=="1"


class ReleaseWindow(job._Round):
    """The drained one-shot can accommodate a slower 16-day pass, still within :10..:53."""
    rpc_budget=720

    def _before_rpc(self):
        require(enabled() and release_requested(),"invalid_recheck_approval")
        capacity(self.db)
        super()._before_rpc()


class BeforeDispatch(Exception):
    """Local pre-send boundary only. Never catch a network error as this type."""


class Window(job._Round):
    def __init__(self,db,scope,now,pause,since,limits):
        super().__init__(db,scope,now,pause,since)
        require(morning(now) and limits in WINDOWS and enabled(),"invalid_recheck_slot")
        self.begin=self.slot+timedelta(seconds=limits[0])
        self.end=self.slot+timedelta(seconds=limits[1])
        self.open_at=None

    def wait_until(self,when):
        """No transaction or supplier connection is held across a sleep."""
        while True:
            now=self._clock()
            if self._elapsed(now)>=MAX_ELAPSED:
                raise job._Deferred("wait_expired")
            if now>=self.end:
                raise BeforeDispatch()
            if now>=when:
                return
            self.pause(min((when-now).total_seconds(),30))
            cap._service(self.db)

    def quiet(self):
        # The quarter-hour worker shares job.LOCK but uses its own cooldown.
        # Reserve a full quiet minute after acquiring it, even if D0 ran late.
        now=self._clock()
        require(now>=self.begin,"invalid_recheck_slot")
        self.open_at=now+timedelta(seconds=QUIET)
        self.wait_until(self.open_at)

    @contextmanager
    def lane(self,guard):
        """A slow :01 or :31 refresh gets to finish. No RPC or transaction while waiting."""
        with ExitStack() as stack:
            while True:
                try:
                    stack.enter_context(guard(self.db,job.LOCK))
                    break
                except InvalidEvidence as exc:
                    if str(exc)!="focus_publisher_busy":
                        raise
                    now=self._clock()
                    if now+timedelta(seconds=QUIET+3)>=self.end:
                        raise BeforeDispatch() from None
                    self.wait_until(now+timedelta(seconds=3))
            self.quiet()
            yield

    def _admit(self):
        clock=self._clock()
        if self._elapsed(clock)>=MAX_ELAPSED:
            raise job._Deferred("wait_expired")
        if clock>=self.end:
            raise BeforeDispatch()
        require(self.open_at is not None and self.open_at<=clock and enabled(),"invalid_recheck_slot")
        require(primary.current_primary() is not None,"missing_explicit_connector")

    def ready(self):
        self._admit()
        with cap.snapshot(self.db):
            capacity(self.db)
            require(job.bound(self.db)==self.scope,"invalid_focus_binding")
            reason=job._openapi_priority(self.db,self.scope)
            if reason:
                raise job._Deferred(reason)
            # Check the SP/campaign lock without keeping it during I/O.
            require(self.db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                ("v6:preview-daemon:"+self.scope[0],)).fetchone()==(True,),"collector_busy")

    def _before_rpc(self):
        # Recheck after the quota wait, authentication and connector setup,
        # including the transport's final guard just before the business POST.
        capacity(self.db)
        self._admit()


def run(db,activated,since):
    import v6_focus_recheck as review
    today=activated.astimezone(PT).date()
    with cap.snapshot(db):
        scope=job.bound(db)
        capacity(db)
        _,prior,targets,token=review._plan(db,scope,today,None)
    release=prior["release_id"]
    if not targets:
        return dict(status="already_checked",plan=token,release_id=release,dates={},quota_wait_ms=0)
    completed=[]
    failures=[]
    remaining=dict(targets)
    interrupted=None
    waited=0
    phases=[]
    for limits in WINDOWS:
        if not remaining:
            break
        window=Window(db,scope,activated,time.sleep,since,limits)
        try:
            # First wake and long intermission are outside all locks and
            # transactions, so :01, :06, :16, :22, :28 and :31 stay available.
            window.wait_until(window.begin)
            with window.lane(review._guard):
                with cap.snapshot(db):
                    require(job.bound(db)==scope,"invalid_focus_binding")
                    capacity(db)
                    legacy,head,current,pin=review._plan(db,scope,today,None)
                    require(head["release_id"]==release and remaining.items()<=current.items(),
                            "recheck_plan_changed")
                with primary.session():
                    reader=primary.current_primary()
                    require(reader is not None,"missing_explicit_connector")
                    reader.single_attempt=True
                    progress=review._scheduled(db,scope,today,window,reader,(legacy,head,remaining,pin))
                release=progress["release_id"]
                completed.extend(progress["days"])
                failures.extend(progress["failures"])
                waited+=progress["quota_wait_ms"]
                phases.append(dict(days=len(progress["days"]),failures=len(progress["failures"]),
                                   seconds=limits))
                # Same-day zero-write reviews do not have a PG ledger row.
                # Keep their in-process completions as well as failed attempts.
                seen={row["day"] for row in completed+failures}
                remaining={day:age for day,age in remaining.items() if str(day) not in seen}
                interrupted=progress.get("reason")
                if interrupted!="window_end":
                    break
        except BeforeDispatch:
            interrupted="window_end"
        except Exception as exc:
            interrupted=review._reason(exc)
            break
    confirmed={row["day"] for row in completed}
    pending=[str(day) for day in targets if str(day) not in confirmed]
    status="partial" if pending or interrupted or failures else (
        "reviewed" if release==prior["release_id"] else "revised")
    return dict(status=status,prior_release_id=prior["release_id"],release_id=release,
                days=completed,rows=28*len(completed),pending=pending,failures=failures,
                quota_wait_ms=waited,phases=phases,**({"reason":interrupted} if interrupted else {}))
