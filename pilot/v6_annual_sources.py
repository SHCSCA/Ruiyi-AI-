"""Read-only annual inventory of legacy ad sources and recoverable MCP term pages.

Run inside v6_read.snapshot(db) with current(db) and bound(db). OpenAPI counts
are pinned to the publication. MCP receipts are independent of that release.
All output is limited to dates, day counts and aggregate row counts.
"""
from collections import defaultdict
from datetime import date

from lx_collect_routes import PATHS
import v6_ad_archive as archive
import v6_ad_routes as ads
from v6_deployment import STORE
from v6_lingxing_pg import bound
from v6_lingxing_read import TERM
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import days, require
import v6_term_seal as terms


_UNSEALED = """
    WITH ranked AS (
        SELECT c.first_day,c.capture_id,c.last_seen,c.reviewed_at,
               row_number() OVER w AS seq,lead(c.last_seen) OVER w AS second_at,
               EXISTS (SELECT 1 FROM lx_source.term_batch t
                       WHERE t.store_id=c.store_id AND t.capture_id=c.capture_id) AS sealed,
               EXISTS (SELECT 1 FROM lx_source.term_batch t
                       WHERE t.store_id=c.store_id AND t.sid=c.sid AND t.profile_id=c.profile_id
                         AND t.report_day=c.first_day) AS has_seal
        FROM lx_source.ad_capture c
        WHERE c.store_id=%s AND c.sid=%s AND c.profile_id=%s AND c.tool_id=%s
          AND c.first_day=c.last_day AND c.first_day BETWEEN %s AND %s
        WINDOW w AS (PARTITION BY c.first_day ORDER BY c.last_seen DESC,c.reviewed_at DESC,c.capture_id DESC)
    )
    SELECT first_day,capture_id,last_seen=second_at,has_seal FROM ranked
    WHERE seq=1 AND NOT sealed ORDER BY first_day
"""


def _add(counts,state,day,n=0):
    value=counts.setdefault(state,dict(days=0,dates=[],rows=0))
    value["days"]+=1
    value["dates"].append(str(day))
    value["rows"]+=n


def _grade(ref):
    if ref.state=="missing" and not ref.reason:
        return "missing"
    if ref.state=="unprojected":
        return "unprojected"
    if ref.state not in (*ads.OK,"intraday_only"):
        return "conflict"
    if ref.source=="extracted":
        return "extracted_only"
    if ref.source!="response" or ref.first_received_at is None:
        return "conflict"
    if ref.state=="intraday_only" or ref.first_received_at<bounds(ref.day)[1]:
        return "intraday_only"
    return ref.state


def _openapi(db,ctx,profile,first,last):
    # The selectors check the winning batch, pages, projections and profile.
    # SB #11 is archive evidence only. It cannot prove an SB/SBV split.
    sp=ads.select_batches(db,ctx,first,last,profile,[PATHS[6],PATHS[10]])
    sb=archive.daily(db,ctx,ads.Scope(first,last,profile,ad_type="SB"),[11,15])
    endpoints={PATHS[i]:i for i in (6,10,11,15)}
    grouped=defaultdict(dict)
    for ref in (*sp.values(),*sb):
        key=ref.day,endpoints[ref.endpoint]
        require(first<=ref.day<=last and ref.variant not in grouped[key],"duplicate_annual_scope")
        grouped[key][ref.variant]=ref
    out={}
    for i in endpoints.values():
        tally=out[str(i)]={}
        required={"keyword","target"} if i in (10,15) else {""}
        for day in days(first,last):
            slots=grouped[day,i]
            require(set(slots)==required,"missing_annual_slot")
            states={_grade(r) for r in slots.values()}
            # A single good search-term variant is never a complete day.
            if states<=ads.OK:
                status="captured" if "captured" in states else "empty"
            elif states=={"missing"}:
                status="missing"
            else:
                status=next(k for k in ("conflict","unprojected","extracted_only","intraday_only","partial")
                            if k in states or k=="partial")
            _add(tally,status,day,sum(r.rows or 0 for r in slots.values()))
    return out


def _unsealed_terms(db,scope,first,last):
    # Never write a seal or fall back to an older capture after a failed check.
    # Even a valid newer capture does not fill a gap if a seal already exists.
    out={}
    candidates=db.execute(_UNSEALED,(*scope,TERM,first,last)).fetchall()
    for day,key,tied,has_seal in candidates:
        if tied:
            _add(out,"conflict",day)
            continue
        try:
            cap=db.execute(terms._CAPTURE,(*scope,key,TERM,day,day)).fetchone()
            pages=db.execute(terms._PAGES,(scope[0],key,TERM))
            facts,meta=terms._verify(scope,day,key,cap,pages)
        except (InvalidEvidence,ValueError,TypeError,IndexError,KeyError,ArithmeticError):
            _add(out,"invalid",day)
            continue
        if meta[5]<bounds(day)[1]:
            status="intraday_only"
        elif has_seal:
            status="already_sealed_day"
        else:
            status="recoverable" if facts else "recoverable_empty"
        _add(out,status,day,len(facts))
    return out


def inventory(db,ctx,scope,first,last):
    """Only successful closed-day originals are counted as captured or recoverable."""
    require(ctx["stage"]=="preview" and scope[0].lower()==STORE and scope[:2]==(ctx["store_id"],ctx["sid"])
            and scope==bound(db),"store_not_authorized")
    require(type(first) is date and type(last) is date and (last-first).days==364
            and ctx["closed_through"] and last<=ctx["closed_through"]<ctx["published"].astimezone(PT).date(),
            "invalid_closed_annual_window")
    require(db.execute("SELECT current_setting('transaction_read_only')='on' AND "
                       "current_setting('transaction_isolation')='repeatable read'").fetchone()==(True,),
            "annual_read_snapshot_required")
    return dict(first=str(first),last=str(last),days=365,openapi=_openapi(db,ctx,scope[2],first,last),
                mcp_unsealed_terms=_unsealed_terms(db,scope,first,last))
