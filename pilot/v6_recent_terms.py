"""Read three independent, Pacific-day advertising reports on the bound test server."""
from dataclasses import dataclass
from datetime import timedelta
import os
import time

from v6_deployment import REPORT_LIMIT_MIB
from v6_lingxing_read import AD_PRODUCT, TERM, Reader, capture
from v6_metrics import InvalidEvidence, PT
from v6_pc_capture import _scope, _day
from v6_release import require
from v6_term_seal import seal


class ReadDay:
    def __init__(self, db, today, day, profile):
        self.db, self.today, self.day, self.profile = db, today, day, profile
        self.reader=Reader()

    def fetch(self, tool, params, profile):
        require(tool==TERM and profile==self.profile and
                params.get("report_date")==f"{self.day} - {self.day}" and
                0 <= (self.today-self.day).days < 3 and _day(self.db)==self.today,
                "invalid_report_date")
        return self.reader.fetch(tool,params,profile)


def next_date(now, latest, *, age=None):
    # Use UTC hours to keep the two fall-back 01:00s distinct.
    require(age is None or type(age) is int and 0<=age<3,'outside_recent_window')
    pt=now.astimezone(PT)
    if pt.hour==23 and pt.minute>=57:
        return None
    for offset in ((0,1,2) if age is None else (age,)):
        day=pt.date()-timedelta(days=offset)
        stamp=latest.get(day)
        if stamp is None or int(stamp.timestamp())//3600 < int(now.timestamp())//3600:
            return day
    return None


def tick(db,*,age=None):
    """The original pages and normalized rows become visible at the same commit."""
    require(db.autocommit,"autocommit_required")
    with db.transaction():
        if db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended('ruiyi:gotonovo-us:term-hour',0))").fetchone()!=(True,):
            return dict(status="busy")
        scope=_scope(db)
        now,size=db.execute("SELECT clock_timestamp(),pg_database_size(current_database())").fetchone()
        if size>=REPORT_LIMIT_MIB*1024**2:
            return dict(status="capacity")
        today=now.astimezone(PT).date()
        seen=dict(db.execute("""SELECT report_day,max(last_seen) FROM lx_source.term_batch
               WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s
               GROUP BY report_day""", (*scope,today-timedelta(days=2),today)))
        day=next_date(now,seen,age=age)
        if day is None:
            return dict(status="idle")
        source=ReadDay(db,today,day,scope[2])
        data=capture(db,source,TERM,day,day,include_capture_id=True)
        proof=seal(db,scope,day,data["capture_id"])
        require(proof["verified"] and proof["rows"]==data["rows"] and proof["pages"]==data["pages"]
                and _scope(db)==scope and _day(db)==today, "term_round_mismatch")
        return dict(status="committed",day=str(day),rows=data["rows"],pages=data["pages"])


@dataclass(frozen=True)
class CycleResult:
    states: tuple[str,...]

    @property
    def delay(self):
        if "capacity" in self.states:
            return 90
        return 300 if any(s in ("failed","pending","rate_limited") for s in self.states) else 90

    @property
    def allow_operations(self):
        # A pending receipt passed its own validation and committed. Only
        # a complete, healthy pass over all three dates can yield to logs.
        return len(self.states)==9 and all(s in ("idle","committed","pending","openapi") for s in self.states)


def cycle_result(db, *, pause=time.sleep, before_job=None):
    """Each day's independent reports own their own verified PG commit."""
    from v6_mcp_product import tick as product_tick
    from v6_mcp_brand import tick as brand_tick
    primary=None
    if os.environ.get("RUIYI_MCP_PRIMARY_COVER")=="1":
        try:
            from v6_mcp_primary_cover import covered as primary
        except ImportError:
            # Older MCP-only hosts may lack the optional OpenAPI selectors.
            # Retain the existing reports rather than claiming coverage.
            pass
    results=[]
    for age in range(3):
        for feed,job in ((TERM,tick),(AD_PRODUCT,product_tick),(None,brand_tick)):
            if before_job is not None:
                block=before_job()
                if block is not None:
                    require(block in ("busy","capacity"),"invalid_report_gate")
                    return CycleResult(tuple(results)+(block,))
            try:
                if primary and feed and primary(db,feed,age):
                    results.append("openapi")
                    continue
                result=job(db,age=age)
                status=result["status"]
            except Exception as exc:
                if db.closed:
                    raise
                # The same MCP authorization serves every feed and date.
                # Preserve prior commits but do not authenticate eight more
                # collectors after a provider throttle.
                if isinstance(exc,InvalidEvidence) and str(exc)=="mcp_rate_limited":
                    return CycleResult(tuple(results)+("rate_limited",))
                # A report can drift between pages. Don't promote its partial data,
                # suppress another date's update or disclose a provider reply.
                results.append("failed")
                continue
            if type(status) is not str or status not in ("idle","committed","pending","failed","busy","capacity","rate_limited"):
                status="unknown"
            results.append(status)
            if status in ("capacity","rate_limited"):
                return CycleResult(tuple(results))
            if status=="committed":
                pause(3)
    outcome=CycleResult(tuple(results))
    if before_job is not None and outcome.allow_operations:
        block=before_job()
        if block is not None:
            require(block in ("busy","capacity"),"invalid_report_gate")
            return CycleResult(outcome.states+(block,))
    return outcome


def cycle(db, *, pause=time.sleep):
    """Keep the integer delay contract for existing callers."""
    return cycle_result(db,pause=pause).delay


if __name__ == "__main__":
    raise SystemExit("Use the managed ad services on the test server.")
