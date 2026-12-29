"""One parent-native Lingxing request per missing closed pilot date and child batch."""
from base64 import b64encode
from contextlib import contextmanager
from datetime import timedelta
import os
from pathlib import Path
import stat
import sys

from psycopg import sql
from lingxing_openapi_probe import (API_ORIGIN, PRODUCT_PERFORMANCE_PATH, PRODUCT_PERFORMANCE_RATE_LIMIT,
                                     RATE_LIMIT, GrantRejected, RateLimitError, TransientRequestError)
from lx_contract import strict_loads, redact_sensitive
import v6_ad_host as host
from v6_context import current
from v6_deployment import DEPLOYMENT, ENV, STORE
import v6_focus as focus
from v6_focus_capture import _clock
import v6_focus_job as job
from v6_focus_openapi import query
import v6_focus_release as release
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence, PT
import v6_primary as primary
from v6_read import snapshot
from v6_release import require
from v6_store import canonical, connect, digest
import w4_parent as parent
from w5_publish import _scope, _proofs, capacity
from w5_signal import published

OWNER = "host=/tmp port=5432 dbname=ruiyi user=ruiyi application_name=w8-parent connect_timeout=6"
STATE = Path("/var/lib/ruiyi-w8-parent")
LOCKS = [job.LOCK, release.LOCK]
SPAN = 30
DAY = timedelta(days=1)
HEADER = ("store_id","sid","scope_id","batch_id","report_date","parent_asin","child_asin",*parent.FIELDS)
_FACTS = """SELECT store_id,sid,scope_id,batch_id,report_date,parent_asin,child_asin,
                   order_items,volume,amount,spend,ad_sales_amount
              FROM v6.focus_product_daily WHERE store_id=%s AND scope_id=%s AND batch_id=%s
              AND report_date=%s AND sid=%s AND currency_code='USD' AND source_scope='asin'"""
_HOLD = {"parent_control_difference","parent_traffic_missing"}


@contextmanager
def locked(db):
    held=[]
    try:
        for key in LOCKS:
            require(db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                               (key,)).fetchone()==(True,),"collector_busy")
            held.append(key)
        yield
    finally:
        for key in reversed(held):
            if not db.closed:
                db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(key,))


def guard(db,scope,ctx,*,sending=False):
    # Reserve space for the downstream W5 projection as well as these small receipts.
    capacity(db)
    now=_clock(db)
    require(db.execute(job._OWNED,(LOCKS,)).fetchone()==(True,),"focus_lock_lost")
    require(now.astimezone(PT).date()==ctx["closed_through"]+DAY and now>=ctx["published"]
            and scope[:2]==(STORE.upper(),ctx["sid"]) and ctx["store_id"]==STORE.upper()
            and ctx["scope_id"]==focus.data_scope(ctx["sid"]) and ctx["stage"]=="preview"
            and ctx["release_kind"]=="focus","invalid_parent_binding")
    if sending:
        require(primary.current_primary() is not None,"missing_explicit_connector")
        reason=job._reserved(db,dict(scope=scope,now=now))
        require(reason is None,"collector_busy")
    return now


def missing(db,ctx):
    end=ctx["closed_through"]
    start=end-(SPAN-1)*DAY
    headers=_proofs(db,ctx)
    rows=parent.read(db,ctx,start,end,focus.PARENTS)
    needed=[]
    for offset in range(SPAN):
        day=end-offset*DAY
        require(day in ctx["batches"],"short_calendar")
        present=sum((p,day) in rows for p in focus.PARENTS)
        require(present==(4 if day in headers else 0),"incomplete_parent_proof")
        if not present:
            needed.append(day)
    return needed


def prepare(db,ctx,day):
    require(ctx["closed_through"]-SPAN*DAY<day<=ctx["closed_through"] and day in ctx["batches"],
            "outside_parent_window")
    store,sid,batch=ctx["store_id"],ctx["sid"],ctx["batches"][day]
    values=db.execute(_FACTS,(store,ctx["scope_id"],batch,day,sid)).fetchall()
    require(len(values)==28 and len(focus.PARENTS)==4
            and {(r[5],r[6]) for r in values}=={(p,a) for p in focus.PARENTS for a in focus.members(p)}
            and all(None not in r and r[:5]==(store,sid,ctx["scope_id"],batch,day) for r in values),
            "parent_child_incomplete")
    params=query(sid,day)
    params.update(length=4,search_field="parent_asin",summary_field="parent_asin",
                  search_value=sorted(focus.PARENTS))
    return dict(store_id=store,sid=sid,scope_id=ctx["scope_id"],release_id=ctx["release_id"],
                date=str(day),child_batch=batch,request=params,endpoint=PRODUCT_PERFORMANCE_PATH,
                children=[dict(dict(zip(HEADER,r,strict=True)),report_date=str(day)) for r in values])


def validate(meta,response,received):
    raw=response.content
    require(response.status_code==200 and type(raw) is bytes and 0<len(raw)<16*1024**2,
            "invalid_parent_response")
    doc=strict_loads(raw)
    require(isinstance(doc,dict) and redact_sensitive(doc)==doc,"invalid_parent_response")
    data=doc["data"]
    day=meta["date"]
    for item in (doc,data,*data["list"]):
        require(item.get("success",True) is True and item.get("sid") in (None,meta["sid"],str(meta["sid"]))
                and item.get("stat_scope","ALL")=="ALL" and item.get("currency_code","USD")=="USD"
                and item.get("store_country","US")=="US"
                and all(item.get(k,day)==day for k in ("start_date","end_date","report_date"))
                and all(item.get(k,"parent_asin")=="parent_asin" for k in ("search_field","summary_field")),
                "parent_scope_mismatch")
    for item in (doc,data):
        require(item.get("search_value",meta["request"]["search_value"])==meta["request"]["search_value"]
                and all(item.get(k,n)==n for k,n in (("offset",0),("page",1),("total",4),("length",4))),
                "parent_receipt_incomplete")
    proof=dict(meta,requests=1,http=200,received_at=received.isoformat(),body_sha256=digest(raw),
               body_bytes=len(raw),body64=b64encode(raw).decode("ascii"))
    rows=parent.project(proof)
    return (meta["store_id"],meta["sid"],meta["scope_id"],day,meta["child_batch"],meta["release_id"],
            proof["body_sha256"],digest(canonical(meta["request"])),proof["received_at"],
            len(rows),len(meta["children"]),canonical(rows))


def append(db,scope,ctx,args):
    # The same W4 SQL independently checks the frozen children and five control totals in PostgreSQL.
    with db.transaction():
        guard(db,scope,ctx)
        db.execute("SET LOCAL statement_timeout='15s'")
        statement=sql.SQL(parent._INSERT).format(*(sql.Placeholder() for _ in args))
        require(db.execute(statement,args).fetchone()==(1,),"parent_control_difference")
        capacity(db)


def marker(ctx,day):
    """No automatic retry after an uncertain transport outcome, including across service restarts."""
    key=digest(canonical([ctx["store_id"],ctx["scope_id"],str(day),ctx["batches"][day]]))
    return STATE/(str(day)+"-"+key+".claim")


def claim(path):
    with path.open("xb") as receipt:
        receipt.write(b"one attempt\n")
        receipt.flush()
        os.fsync(receipt.fileno())
    directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def authenticate(api):
    # Only this private connection is used. Disable token retries as well as business retries.
    api.request=lambda send,*,success_code,declined,rate_limit_codes=(RATE_LIMIT,): api._request_once(
        send,success_code,declined,rate_limit_codes)
    return api.authenticate()


def fetch(api,token,meta):
    params=meta["request"]
    result=None
    def send():
        nonlocal result
        api.sleep(1.25)
        result=api.transport.post(API_ORIGIN+PRODUCT_PERFORMANCE_PATH,json=params,
            params=api.signed_query(token,params),headers={"Authorization":"Bearer "+token})
        return result
    api._request_once(send,0,"parent_request_declined",(RATE_LIMIT,PRODUCT_PERFORMANCE_RATE_LIMIT))
    return result


def collect(db,scope,ctx,days,report):
    attempted=set()
    pending=None
    def permit():
        require(pending in days and pending not in attempted and len(attempted)<SPAN,"duplicate_parent_call")
        with snapshot(db):
            guard(db,scope,ctx,sending=True)
        claim(marker(ctx,pending))
        attempted.add(pending)
        report["requests"]+=1

    with primary.connect(scope[1],permit=permit) as api:
        token=authenticate(api)
        for day in days:
            pending=day
            with snapshot(db):
                meta=prepare(db,ctx,day)
            response=fetch(api,token,meta)
            require(day in attempted,"unverified_parent_request")
            try:
                args=validate(meta,response,_clock(db))
            except InvalidEvidence as exc:
                if str(exc) not in _HOLD:
                    raise
                report["withheld"].append(dict(day=str(day),reason=str(exc)))
                continue
            append(db,scope,ctx,args)
            report["accepted"].append(str(day))


def run(db,report):
    with locked(db),primary.session():
        with snapshot(db):
            require(db.info.host=="/tmp" and db.autocommit and db.execute("""SELECT current_database(),
                current_user,session_user,current_setting('port'),current_setting('server_version_num')::int/10000,
                pg_is_in_recovery(),inet_server_addr() IS NULL""").fetchone()==
                ("ruiyi","ruiyi","ruiyi","5432",18,False,True),"owner_connection_required")
            scope=bound(db)
            ctx=current(db,STORE.upper())
            guard(db,scope,ctx)
            _scope(db,ctx)
            require(db.execute("""SELECT source_release_id,scope_id,scope_version,closed_through
                FROM w5.publish_manifest WHERE store_id=%s AND sid=%s AND marketplace='US'
                AND head AND published_at<=transaction_timestamp()""",scope[:2]).fetchone()==(
                    ctx["release_id"],ctx["scope_id"],ctx["scope_version"],ctx["closed_through"]),
                    "projection_pending")
            days=[]
            for day in missing(db,ctx):
                if marker(ctx,day).exists():
                    report["withheld"].append(dict(day=str(day),reason="already_attempted"))
                else:
                    days.append(day)
            report.update(through=str(ctx["closed_through"]),source_release_id=ctx["release_id"],
                          existing=SPAN-len(days)-len(report["withheld"]))
            if not days:
                return
            guard(db,scope,ctx,sending=True)
        try:
            collect(db,scope,ctx,days,report)
        finally:
            if report["accepted"] and not db.closed:
                published(db)


def main(argv):
    if argv!=["--closed-gaps"]:
        return 2
    report=dict(requests=0,accepted=[],withheld=[])
    try:
        uid=host._runtime()
        info=STATE.lstat()
        require(STATE.resolve()==STATE and stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode)==0o700
                and info.st_uid==uid and os.environ.get(ENV)==DEPLOYMENT
                and os.environ.get("RUIYI_FOCUS_OPENAPI")=="relay"
                and os.environ.get("RUIYI_W5_NOTIFY")=="1","invalid_worker")
        focus.require_private_roster()
        focus.enable(independent=True)
        with connect(OWNER) as db:
            run(db,report)
        status="partial" if report["withheld"] else "complete"
    except RateLimitError:
        status="rate_limited"
    except (TransientRequestError,GrantRejected):
        status="source_unavailable"
    except InvalidEvidence as exc:
        safe={"collector_busy","projection_capacity","parent_receipt_incomplete","projection_pending",
              "invalid_parent_binding","invalid_worker","parent_scope_mismatch","parent_membership_mismatch"}
        status=str(exc) if str(exc) in safe else "withheld"
    except Exception:
        status="unavailable"
    print(canonical(dict(report,status=status)),flush=True)
    return 0 if status=="complete" else 1


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
