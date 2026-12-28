"""On-demand or scheduled product refresh in an isolated PG lane, without business files."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import gzip
import hashlib
import json
import os
from pathlib import Path
import socket
import sys

import httpx
import v6_queue as queue
from lingxing_openapi_probe import GrantRejected, ProbeError, RateLimitError, TOKEN_PATH, TransientRequestError
from v6_context import binding
from v6_metrics import PERFORMANCE, PT, InvalidEvidence, validate_product
from v6_product_capture import stream
from v6_reconcile import compare_repeated_day
from v6_release import append, head
from v6_store import Page, canonical, connect, ingest
from v6_transport import api_session


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:v6:inflight',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf8"))


def request_refresh(db,ctx,*,interval=30):
    now=db.execute("SELECT clock_timestamp()").fetchone()[0]
    task,=queue.plan(ctx["store_id"],PERFORMANCE,ctx["scope_id"],now,
                     interval_seconds=interval,history_days=0)
    return queue.enqueue(db,task)


class EmptyProductReceipt(InvalidEvidence):
    """A complete page chain without a usable product is not a store observation."""


def _recent_pages(pages, sid):
    if os.environ.get("RUIYI_V6_RECENT_DAYS") == "3" and not any(
            validate_product(row, sid, "USD").child != "-" for page in pages for row in page.data):
        # The checkpoint is durable. A retry must start a different run, not
        # consume this same complete but empty snapshot until retries expire.
        raise EmptyProductReceipt("no_effective_products")
    return pages


def _check_recent_clock(db, lease):
    from v6_local_close import validate_lease
    now = db.execute("SELECT clock_timestamp()").fetchone()[0]
    validate_lease(lease, now.astimezone(PT).date())


def resume_or_capture(db,lease,api,token,sid):
    """Do not concatenate mutable offset responses across runs.

    A complete checkpoint can be reused exactly. If interrupted before the last
    page, start a new run rather than trusting an offset into a changing ranking.
    """
    key=(lease.store_id,lease.task_key,lease.run_id)
    if lease.page:
        if lease.total is None or lease.offset!=lease.total:
            raise queue.PageDrift("incomplete_offset_snapshot")
        saved=db.execute("""SELECT meta,body_gzip FROM v6.sys_product_inflight
            WHERE store_id=%s AND task_key=%s AND run_id=%s ORDER BY page_no""",key).fetchall()
        if len(saved)!=lease.page:
            raise queue.PageDrift("missing_staged_page")
        restored = [Page.parse(meta,gzip.decompress(blob)) for meta,blob in saved]
        return _recent_pages(restored,sid)
    pages=[]
    offset=0
    for page in stream(api,token,sid,lease.report_date,lease.report_date):
        meta=page.meta
        zipped=gzip.compress(page.body,compresslevel=2,mtime=0)
        offset+=len(page.data)
        with db.transaction():
            queue.assert_owner(db,lease)
            db.execute("""INSERT INTO v6.sys_product_inflight
               (store_id,task_key,run_id,page_no,meta,body_gzip,compressed_sha256)
               VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s)""",
               (*key,meta["page"],canonical(meta),zipped,hashlib.sha256(zipped).digest()))
            check=db.execute("""SELECT meta,body_gzip FROM v6.sys_product_inflight
                WHERE store_id=%s AND task_key=%s AND run_id=%s AND page_no=%s""",
                (*key,meta["page"])).fetchone()
            if check!=(meta,zipped):
                raise InvalidEvidence("inflight_readback_mismatch")
            queue.checkpoint(db,lease,page=meta["page"],offset=offset,total=meta["total"],
                             page_sha256=meta["sha256"])
        pages.append(page)
    return _recent_pages(pages,sid)


def failure_code(exc,phase):
    if isinstance(exc,RateLimitError):
        return "rate_limit"
    if isinstance(exc,(TransientRequestError,httpx.HTTPError,TimeoutError,OSError)):
        return "network"
    if isinstance(exc,queue.PageDrift):
        return "pagination_drift"
    if isinstance(exc,EmptyProductReceipt):
        return "incomplete"
    if isinstance(exc,InvalidEvidence):
        if str(exc) in {"recent_capture_outside_slot","recent_capture_outside_window"}:
            return "day_closed"
        if str(exc) in {"product_total_changed","duplicate_product","incomplete_results","page_drift"}:
            return "pagination_drift"
        if str(exc)=="relay_not_available":
            return "network"
        return "validation"
    if isinstance(exc,ProbeError):
        return "auth" if phase=="auth" else "upstream"
    return "storage" if phase in {"write","publish"} else "unknown"


def failure_details(exc):
    """Return only numeric diagnostics from the final upstream attempt."""
    # SharedGrant temporarily cools down a rejected token. Preserve the
    # triggering status without changing the existing queue error category.
    if isinstance(exc,RateLimitError) and isinstance(exc.__cause__,GrantRejected):
        exc=exc.__cause__
    if not isinstance(exc,ProbeError):
        return {}
    return {k:v for k,v in (("provider_code",exc.provider_code),("http_status",exc.http_status))
            if type(v) is int}


def readback(db,ctx,task):
    status=queue.status(db,ctx["store_id"],task)
    info=head(db,ctx["store_id"],ctx["scope_id"],ctx["stage"])
    receipt={"status":status["status"],"task":task,"phase":status["phase"],"reason":status["reason"],
             "stage":ctx["stage"],"attempt":status["attempt"],"new_batch":status["batch_id"],
             "release":info["release_id"] if info else None,"last_success":None}
    if info:
        last=info["batches"][info["last"]]
        received=db.execute("""SELECT received_at,source_updated_at FROM v6.sys_batch
                               WHERE batch_id=%s AND store_id=%s""",(last,ctx["store_id"])).fetchone()
        receipt.update(visible_batch=last,last_success=received[0].astimezone(PT).isoformat(timespec="seconds"),
                       source_updated_at=received[1].isoformat() if received[1] else None,
                       last_closed=str(info["closed_through"]) if info["closed_through"] else None)
    return receipt


def run_once(db,ctx,*,task=None,phase_filter=None,connector,egress,relay=None,grant=None):
    store,scope,sid=ctx["store_id"],ctx["scope_id"],ctx["sid"]
    lease=queue.claim(db,socket.gethostname(),store_id=store,endpoint=PERFORMANCE,
                      scope_id=scope,task_key=task,phase=phase_filter,lease_seconds=300)
    if lease is None:
        return dict(readback(db,ctx,task),reused=True) if task else {"status":"idle"}
    phase="connect"
    recent = os.environ.get("RUIYI_V6_RECENT_DAYS") == "3"

    def permit():
        if recent:
            _check_recent_clock(db,lease)
        queue.renew(db,lease,lease_seconds=300)
        wait=queue.reserve(db,lease,store_limit=20,endpoint_limit=10,window_seconds=60)
        if wait>0:
            raise RateLimitError("local_request_budget")
        if recent:
            # Recheck after a possible lock wait, immediately before the
            # transport dispatches this page (including provider retries).
            _check_recent_clock(db,lease)

    def check_exchange(request):
        # Token exchanges deliberately do not consume a report request permit.
        if request.url.path == TOKEN_PATH:
            _check_recent_clock(db,lease)

    try:
        if recent:
            from v6_local_close import validate_schedule
            validate_schedule(db,ctx)
            _check_recent_clock(db,lease)
        with api_session(connector,egress,sid,relay=relay,permit=permit) as api, ExitStack() as grants:
            phase="auth"
            if recent:
                # Bringing up the relay can itself cross a Pacific midnight.
                _check_recent_clock(db,lease)
            if recent and isinstance(getattr(api,"transport",None),httpx.Client):
                hooks=api.transport.event_hooks["request"]
                hooks.append(check_exchange)
                grants.callback(hooks.remove,check_exchange)
            token=api.authenticate() if grant is None else grants.enter_context(grant(api))
            phase="capture"
            pages=resume_or_capture(db,lease,api,token,sid)
            phase="write"
            if recent:
                # Checkpoint pages are private staging. Publish the raw receipt, projected
                # ASINs, revision and lease together. A failed publish leaves no visible batch.
                with db.transaction():
                    queue.assert_owner(db,lease)
                    _check_recent_clock(db,lease)
                    first=ingest(db,store,sid,pages)
                    if first["state"]!="checked" or first["scope"]!=scope:
                        raise InvalidEvidence("unverified_daily_batch")
                    phase="publish"
                    append(db,store,scope,{lease.report_date:first["batch"]},lease=lease,stage=ctx["stage"])
                    db.execute("""DELETE FROM v6.sys_product_inflight
                              WHERE store_id=%s AND task_key=%s AND run_id=%s""",
                              (store,lease.task_key,lease.run_id))
                    # append() finished the lease inside this transaction. A
                    # Pacific midnight during finish/cleanup must roll back all
                    # writes, including the manifest, checkpoint and deletion.
                    _check_recent_clock(db,lease)
                return dict(readback(db,ctx,lease.task_key),reused=False)
            first=ingest(db,store,sid,pages)
            if first["state"]!="checked" or first["scope"]!=scope:
                raise InvalidEvidence("unverified_daily_batch")
            if lease.phase!="intraday":
                # A separate same-day receipt is the publication control. Keep both on disagreement.
                phase="control"
                other=ingest(db,store,sid,list(stream(api,token,sid,lease.report_date,lease.report_date,
                                                     page_size=2000)))
                if other["state"]!="checked" or other["scope"]!=scope:
                    raise InvalidEvidence("missing_daily_control")
                comparison=compare_repeated_day(db,store,first["batch"],other["batch"])
                if comparison["outcome"]!="matched":
                    raise queue.PageDrift("same_day_values_changed")
        phase="publish"
        with db.transaction():
            append(db,store,scope,{lease.report_date:first["batch"]},lease=lease,stage=ctx["stage"])
            db.execute("""DELETE FROM v6.sys_product_inflight
                       WHERE store_id=%s AND task_key=%s AND run_id=%s""",
                       (store,lease.task_key,lease.run_id))
    except queue.LeaseLost:
        return {"status":"lost_lease","task":lease.task_key}
    except Exception as exc:
        reason=failure_code(exc,phase)
        if recent and isinstance(exc,InvalidEvidence) and str(exc)=="date_changed_before_commit":
            reason="day_closed"
        try:
            if recent and lease.phase=="manual" and reason not in queue.PAUSE | {"rate_limit","day_closed"}:
                # A timeout or empty final page can also arrive after midnight.
                # This exact slot is no longer eligible for another attempt.
                try:
                    _check_recent_clock(db,lease)
                except InvalidEvidence:
                    reason="day_closed"
            if recent and reason=="day_closed":
                queue.fail(db,lease,reason,max_attempts=1)
            elif recent and isinstance(exc,EmptyProductReceipt):
                queue.fail(db,lease,reason,restart_pages=True)
            else:
                queue.fail(db,lease,reason)
        except queue.LeaseLost:
            return {"status":"lost_lease","task":lease.task_key}
        return dict(readback(db,ctx,lease.task_key),failed_at=phase,error_class=type(exc).__name__,
                    **failure_details(exc))
    return dict(readback(db,ctx,lease.task_key),reused=False)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=("init","refresh","work","enqueue","status"))
    p.add_argument("--connector",choices=("direct","relay"))
    p.add_argument("--task")
    p.add_argument("--relay-stdin",action="store_true")
    p.add_argument("--days",type=int,default=60)
    args=p.parse_args()
    with connect() as db:
        ctx=binding(db)
        if args.action=="init":
            install(db)
            return 0
        if args.action=="status":
            if not args.task:
                return 2
            print(canonical(readback(db,ctx,args.task)))
            return 0
        if args.action=="enqueue":
            first=head(db,ctx["store_id"],ctx["scope_id"],ctx["stage"])
            through=first and first["closed_through"]
            tasks=queue.plan(ctx["store_id"],PERFORMANCE,ctx["scope_id"],
                 db.execute("SELECT clock_timestamp()").fetchone()[0],history_days=args.days,
                 first_unclosed=date_next(through))
            # A replay can already have closed yesterday without a queue entry.
            tasks=[t for t in tasks if t.phase!="close" or through is None or t.report_date>through]
            print(canonical({"planned":len(queue.enqueue_many(db,tasks))}))
            return 0
        relay=None
        if args.connector=="relay":
            if args.relay_stdin:
                relay=json.load(sys.stdin)
            else:
                relay=json.loads((Path(os.environ["CREDENTIALS_DIRECTORY"])/"lx-relay").read_bytes())
        if not args.connector:
            raise InvalidEvidence("choose_connector")
        task=request_refresh(db,ctx) if args.action=="refresh" else args.task
        report=run_once(db,ctx,task=task,connector=args.connector,
                        egress=os.environ["RUIYI_LX_EGRESS"],relay=relay)
        print(canonical(report))
        return 0 if report["status"] in ("checked","captured","idle") else 2


def date_next(day):
    from datetime import timedelta
    return day+timedelta(days=1) if day else None


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(canonical({"status":"unavailable","error_class":type(exc).__name__}))
        raise SystemExit(2)
