"""Closed Pacific days. Pin product receipts and inspect independent daily ad feeds.

This read-only index uses the same product manifest and independent ad selectors
as the workbench. It inventories received reports, not individual ASIN activity,
and never schedules history reads or substitutes one provider report for another.
"""
from datetime import datetime, timedelta
from itertools import groupby
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from psycopg.errors import QueryCanceled

import v6_brand_routes as brands
import v6_mcp_product_routes as sp
import v6_mcp_terms as terms
from v6_context import current
from v6_data_routes import response
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds
from v6_read import snapshot
from v6_release import product_scope, require
from v6_store import canonical, connect, digest, scope_of

router = APIRouter(prefix="/api/v2/audit")
_DAYS = 365
_AD_TABLES = {"sp": "product_day", "brand": "brand_day"}
_TABLES = {
    "terms": {"term_batch", "term_item", "ad_page", "ad_capture"},
    **{k: {v+"_"+s for s in ("item", "page", "batch")} for k,v in _AD_TABLES.items()}
}
_BAD = (InvalidEvidence, ValueError, TypeError, KeyError, IndexError, ArithmeticError, AttributeError)

# Only the page index is needed here. Reading raw compressed pages through the
# operator endpoint would require broader permissions and defeat on-demand use.
_PRODUCT = """
SELECT r.report_date,r.batch_id,b.source_kind,b.received_rows,b.received_at,b.page_count,
       (b.first_day=r.report_date AND b.last_day=r.report_date AND b.sid=%s AND b.endpoint=%s
        AND b.currency='USD' AND b.state='checked' AND b.expected_rows=b.received_rows
        AND b.issues->'blocking'='[]'::jsonb AND b.received_at<=b.verified_at
        AND b.verified_at<=%s) IS TRUE,b.scope,p.page_no,p.row_count,p.total,p.observed_at,p.request
FROM v6.sys_release_day r
JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
LEFT JOIN v6.ods_response p USING(batch_id)
WHERE r.store_id=%s AND r.scope_id=%s AND r.release_id=%s AND r.report_date BETWEEN %s AND %s
ORDER BY r.report_date DESC,p.page_no
"""


def _cell(state, rows=None, received_at=None):
    return dict(state=state,rows=rows,received_at=received_at)


def _received(day, n, first, last, cutoff, kind=None):
    require(type(n) is int and 0<=n<2**53 and
            all(isinstance(t,datetime) and t.utcoffset() is not None for t in (first,last,cutoff))
            and bounds(day)[0]<=first<=last<=cutoff
            and first.astimezone(PT).date()==last.astimezone(PT).date(),
            "invalid_annual_receipt")
    if not kind:
        kind="intraday" if first<bounds(day)[1] else "ready" if n else "empty"
    return _cell(kind,n,last)


def _product_day(ctx, day, records):
    _,bid,source,n,received,pages,valid,scope=records[0][:8]
    require(valid and source in ("response","extracted") and n>0
            and pages==len(records) and ctx["batches"][day]==bid
            and digest(canonical(scope))==ctx["scope_id"], "invalid_product_day")
    offset=0
    stamps=[]
    for page,record in enumerate(records,1):
        no,count,total,stamp,q=record[8:]
        require(record[:8]==records[0][:8] and page==no and type(count) is int and count>=0
                and total==n and q.get("offset")==offset
                and str(q.get("sid"))==str(ctx["sid"])
                and q.get("start_date")==q.get("end_date")==day.isoformat()
                and canonical(scope_of(PERFORMANCE,q))==canonical(scope),
                "invalid_product_page")
        stamps.append(stamp)
        offset+=count
    require(offset==n and max(stamps)==received, "incomplete_product_day")
    return _received(day,n,min(stamps),received,ctx["published"],
                     "extracted" if source=="extracted" else None)


def product_days(db, ctx, dates):
    result = {day:_cell("invalid") for day in dates}
    records = db.execute(_PRODUCT, (ctx["sid"],PERFORMANCE,ctx["published"],
        ctx["store_id"],ctx["scope_id"],ctx["release_id"],dates[-1],dates[0])).fetchall()
    for day,group in groupby(records, key=lambda r:r[0]):
        require(day in result, "outside_annual_product_scope")
        try:
            result[day]=_product_day(ctx,day,list(group))
        except _BAD:
            result[day]=_cell("invalid")
    return result


def _term_days(db, scope, dates, now):
    result = {day:_cell("missing") for day in dates}
    grouped={}
    for row in db.execute(terms._BATCHES, (*scope,dates[-1],dates[0],terms._TOOL)).fetchall():
        require(row[0] in result, "outside_term_scope")
        grouped.setdefault(row[0],[]).append(row)
    for day,rows in grouped.items():
        try:
            proof=terms._inventory(rows,scope,[day])[day]
            require(rows[0][4]<=now,"future_term_seal")
            result[day]=_received(day,proof[3],rows[0][2],proof[2],now)
        except _BAD:
            result[day]=_cell("invalid")
    return result


def _reports(db, ctx, scope, key, dates, now):
    source=sp if key=="sp" else brands
    selected=source._selected(db,ctx,scope[2],dates[-1],dates[0])
    sp._inventory(selected,dates)
    ids=[v["capture_id"] for v in selected.values() if not v.get("partial") and not v.get("pending")]
    sealed={}
    if ids:
        # The relation comes exclusively from _AD_TABLES. Check the exact
        # selected batch, never an older batch that happened to pass checks.
        rows=db.execute(f"""SELECT report_day,capture_id,sealed_at
                    FROM lx_source.{_AD_TABLES[key]}_batch
                    WHERE store_id=%s AND sid=%s AND profile_id=%s AND capture_id=ANY(%s::text[])""",
                        (*scope,ids)).fetchall()
        sealed={(d,bid):at for d,bid,at in rows}
    out={day:_cell("missing") for day in dates}
    for day,entry in selected.items():
        try:
            kind="partial" if entry.get("partial") else "pending" if entry.get("pending") else None
            if not kind:
                at=sealed[(day,entry["capture_id"])]
                require(entry["last_seen"]<=at<=now, "invalid_daily_seal")
            out[day]=_received(day,entry["row_count"],entry["first_seen"],entry["last_seen"],now,kind)
        except _BAD:
            out[day]=_cell("invalid")
    return out


def ad_days(db, ctx, scope, key, dates, now):
    require(key in _TABLES and scope[:2]==(ctx["store_id"],ctx["sid"]) and ctx["stage"]=="preview",
            "store_not_authorized")
    if key=="terms":
        return _term_days(db,scope,dates,now)
    # Normally one set-based selection. On invalid proof split only the bad
    # ranges, limiting retries even if every daily capture is damaged.
    budget=24
    def read(span):
        nonlocal budget
        if budget:
            budget-=1
            try:
                return _reports(db,ctx,scope,key,span,now)
            except _BAD:
                if len(span)>1:
                    mid=len(span)//2
                    return {**read(span[:mid]),**read(span[mid:])}
                return {span[0]:_cell("invalid")}
        return {day:_cell("unavailable") for day in span}
    return read(dates)


def _apply_holds(db,scope,dates,feeds,now):
    """Annotate only missing cells. Never turn an attempt into a daily batch."""
    from v6_gap_attempts import latest
    from v6_term_recovery import _original
    records=latest(db,scope,dates[-1],dates[0])
    for feed in feeds:
        key=feed["key"]
        if key=="product":
            continue
        for row in feed["days"]:
            if row["state"]!="missing":
                continue
            day=row["day"]
            entry=records.get((day,key))
            if not entry or entry["state"]!="held":
                continue
            reason=entry["reason"]
            state="held_review"
            if entry["attempted_at"]>now:
                state="invalid"
            elif key in ("sp","brand"):
                if reason=="incomplete_recovery_summary":
                    state="held_incomplete"
                elif reason=="independent_daily_totals_differ":
                    state="held_conflict"
            elif key=="terms" and reason=="verified_empty_term":
                # Replay the original. The audit label alone is insufficient.
                try:
                    with db.transaction():
                        capture,empty=_original(db,scope,day)
                    state="held_empty" if capture and empty else "held_review"
                except _BAD:
                    state="invalid"
            row.update(_cell(state))


def annual(db, ctx):
    now=db.execute("SELECT clock_timestamp()").fetchone()[0]
    last=ctx["closed_through"]
    require(ctx["store_id"].lower()==STORE and ctx["stage"]=="preview"
            and ctx["scope_id"]==product_scope(ctx["sid"]), "store_not_authorized")
    require(last and ctx["first"]<=last<=ctx["last"] and ctx["published"]<=now
            and last<ctx["published"].astimezone(PT).date(), "outside_release_scope")
    dates=[last-timedelta(days=i) for i in range(_DAYS)]
    active=[d for d in dates if d>=ctx["first"]]
    installed={name for name, in db.execute("""SELECT relname FROM pg_catalog.pg_class
         WHERE relnamespace=to_regnamespace('lx_source') AND relkind='r'""")}
    scope=bound(db) if "binding" in installed else None
    if scope:
        require(scope[:2]==(ctx["store_id"],ctx["sid"]), "store_not_authorized")
    feeds=[]
    for key in ("product","sp","brand","terms"):
        if key!="product" and (not scope or not _TABLES[key]<=installed):
            data={d:_cell("unavailable") for d in active}
        else:
            # A slow source must not suppress the other inventories or be
            # reported as a year of missing receipts. Keep the outer snapshot.
            try:
                with db.transaction():
                    data=(product_days(db,ctx,active) if key=="product"
                          else ad_days(db,ctx,scope,key,active,now))
            except QueryCanceled:
                data={d:_cell("unavailable") for d in active}
        require(set(data)==set(active),"annual_dates_mismatch")
        feeds.append(dict(key=key,days=[dict(day=d,**data[d]) if d in data
                                       else dict(day=d,**_cell("outside")) for d in dates]))
    if scope and "report_recovery_attempt" in installed:
        try:
            with db.transaction():
                _apply_holds(db,scope,active,feeds,now)
        except QueryCanceled:
            # This optional audit cannot vouch for an unreceived report.
            for feed in feeds[1:]:
                for row in feed["days"]:
                    if row["state"]=="missing" or row["state"].startswith("held_"):
                        row.update(_cell("unavailable"))
    return dict(store_id=ctx["store_id"],release_id=ctx["release_id"],stage=ctx["stage"],
                timezone=PT.key,first=dates[-1],last=last,expected=_DAYS,checked_at=now,
                product_published_at=ctx["published"],independent_ad_reports=True,feeds=feeds)


@router.get("/annual-evidence")
def annual_evidence(request:Request, store_id:str, section:Literal["reports","settings","timing"],
                    release_id:int=Query(gt=0,lt=2**63)):
    from v6_annual_evidence import evidence
    params=request.query_params
    if (set(params)!={"store_id","release_id","section"} or len(params.multi_items())!=3
            or params["release_id"]!=str(release_id)):
        raise HTTPException(422,"请指定单一店铺、版本和核验类型。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权访问这家店铺。")
    with connect() as db,snapshot(db):
        db.execute("SET LOCAL statement_timeout='25s'")
        if db.info.dbname!=DATABASE:
            raise HTTPException(503,"分来源核验暂时无法读取。")
        ctx=current(db,store_id,release_id=release_id)
        try:
            return response(evidence(db,ctx,section))
        except InvalidEvidence as exc:
            if str(exc)=="store_not_authorized":
                raise HTTPException(403,"无权访问这家店铺。") from None
            raise HTTPException(503,"分来源回执未通过核验。") from None


@router.get("/annual-coverage")
def annual_coverage(request:Request, store_id:str, release_id:int=Query(gt=0,lt=2**63)):
    params=request.query_params
    if set(params)!={"store_id","release_id"} or len(params.multi_items())!=2 or params["release_id"]!=str(release_id):
        raise HTTPException(422,"请指定一个店铺和经营版本。")
    if store_id.lower()!=STORE:
        raise HTTPException(403,"无权访问这家店铺。")
    with connect() as db,snapshot(db):
        db.execute("SET LOCAL statement_timeout='12s'")
        if db.info.dbname!=DATABASE:
            raise HTTPException(503,"年度报表暂时无法读取。")
        return response(annual(db,current(db,store_id,release_id=release_id)))
