"""Independent product controls against one exact publication. Never publish from this lane."""
from contextlib import nullcontext
from datetime import timedelta
import socket

import v6_queue as queue
from v6_metrics import PERFORMANCE, PT, bounds
from v6_product_capture import stream
from v6_reconcile import compare_period, compare_repeated_day
from v6_release import head, require
from v6_store import canonical, digest, ingest
from v6_transport import api_session
from v6_worker import failure_code

# Elapsed minutes after local midnight. Rolling 14 ends at 26 min, day 30 at 480.
SLOTS = {1: 35, 7: 40, 30: 520}
DAY = timedelta(days=1)


def domain(ctx, length):
    require(type(length) is int and length in SLOTS, "invalid_control_length")
    require(ctx["stage"] in ("preview", "verified"), "invalid_stage")
    return digest(canonical(["published_product_control_v1", ctx["stage"], ctx["scope_id"], length]))


def _selected(ctx, release, last, length):
    first = last - (length-1)*DAY
    require(release and release.get("stage",ctx["stage"]) == ctx["stage"]
            and release["closed_through"] and release["first"] <= first <= last <= release["closed_through"],
            "missing_control_dates")
    batches = release.get("batches")
    require(isinstance(batches, dict), "invalid_control_manifest")
    selected = {str(first+i*DAY): batches.get(first+i*DAY) for i in range(length)}
    require(all(isinstance(bid,str) and queue.HASH.fullmatch(bid) for bid in selected.values())
            and len(set(selected.values())) == length, "invalid_control_manifest")
    return selected


def task(ctx, last, length, *, release=None):
    """Without a manifest only reconstruct the original manual identity for legacy audit."""
    scope = domain(ctx, length)
    phase = "manual"
    if length > 1 and release is not None:
        # The unique index includes scope and slot, but not phase. Keep the full
        # SHA-256 and the PT deadline, even for two revisions in the same second.
        selected = _selected(ctx, release, last, length)
        scope = digest(canonical(["published_product_control_v2", scope, selected]))
        phase = f"period{length}_{ctx['stage']}"
    return queue.Task(ctx["store_id"], PERFORMANCE, scope, last, phase,
                      bounds(last)[1] + timedelta(minutes=SLOTS[length]))


def planned(ctx, release, now):
    """One acquisition per closed window and daily selection, independent of live releases."""
    closed = now.astimezone(PT).date() - DAY
    if release["closed_through"] != closed:
        return []
    return [task(ctx, closed, n, release=release)
            for n in SLOTS if release["first"] <= closed - (n-1)*DAY]


def control_length(ctx, request):
    """Check the queue lane and nominal slot before testing its manifest against head()."""
    if request.store_id != ctx["store_id"] or request.endpoint != PERFORMANCE:
        return None
    for length in SLOTS:
        original = task(ctx,request.report_date,length)
        if request.slot != original.slot:
            continue
        if request.phase == "manual" and request.scope_id == original.scope_id:
            return length
        if length > 1 and request.phase == f"period{length}_{ctx['stage']}":
            return length
    return None


def aligned(ctx, request, length, release):
    """A stale control cannot borrow its successor's daily rows or its credentials."""
    if control_length(ctx,request) != length or not release or not release["closed_through"]:
        return False
    last = request.report_date
    if not release["first"] <= last - (length-1)*DAY <= last <= release["closed_through"]:
        return False
    expected = task(ctx,last,length,release=release)
    return request.phase == expected.phase and request.task_key == expected.task_key


def due(db, ctx):
    # Bound scopes vary across revisions. Claim only this store and stage. Drain
    # old manual controls through run() for a fenced, auditable superseded state.
    lanes = [(1, "manual", domain(ctx,1))]
    lanes += [(n, f"period{n}_{ctx['stage']}", None) for n in (7,30)]
    lanes += [(n, "manual", domain(ctx,n)) for n in (7,30)]
    for length, phase, scope in lanes:
        lease = queue.claim(db, socket.gethostname(), store_id=ctx["store_id"],
                            endpoint=PERFORMANCE, scope_id=scope, phase=phase, lease_seconds=300)
        if lease is not None:
            return lease, length
    return None


def _finish(db, ctx, lease, length, release, batch, result):
    # A mismatched reference is retained as evidence, never counted as a passed control.
    first = lease.report_date - DAY*(length-1)
    selected = _selected(ctx,release,lease.report_date,length)
    kind = "period_v1" if length > 1 else "daily_recheck_v1"
    expected = ({"daily":selected, "reference":batch, "release_id":release["release_id"],
                 "stage":ctx["stage"]} if length > 1 else
                {"left":selected[str(first)], "right":batch})
    require(aligned(ctx,lease,length,release), "invalid_control_lease")
    with db.transaction():
        queue.assert_owner(db, lease)
        proof = db.execute("""SELECT c.outcome FROM v6.sys_reconciliation c JOIN v6.sys_batch b
            ON b.batch_id=%s AND b.scope_id=c.scope_id AND b.store_id=c.store_id
              AND b.first_day=c.first_day AND b.last_day=c.last_day
            WHERE c.check_id=%s AND c.kind=%s AND c.first_day=%s AND c.last_day=%s
              AND c.store_id=%s AND c.scope_id=%s AND c.inputs=%s::jsonb
              AND b.endpoint=%s AND b.sid=%s AND b.state='checked' AND b.source_kind='response'
              AND b.received_at>=%s AND b.verified_at<=c.checked_at
              AND b.received_rows=b.expected_rows AND b.received_rows>0""",
            (batch,result["check_id"],kind,first,lease.report_date,ctx["store_id"],ctx["scope_id"],
             canonical(expected),PERFORMANCE,ctx["sid"],max(lease.slot,release["published"]))).fetchone()
        require(proof and proof[0] == result["outcome"], "invalid_control_proof")
        state = "checked" if proof[0] == "matched" else "captured"
        queue._update(db,lease,"""status=%s,last_batch=%s,last_error=NULL,completed_at=clock_timestamp(),
                      lease_id=NULL,lease_until=NULL""", (state,batch))
        return state


def run(db, ctx, lease, length, *, connector, egress, relay=None, grant=None):
    """A restart after partial offset results reacquires the entire control."""
    store, scope, sid = ctx["store_id"],ctx["scope_id"],ctx["sid"]
    last = lease.report_date
    phase = "control"
    result = dict(task=lease.task_key, phase=f"control_{length}d", attempt=lease.attempt, day=str(last))

    def permit():
        queue.renew(db,lease,lease_seconds=300)
        if queue.reserve(db,lease,store_limit=20,endpoint_limit=10,window_seconds=60):
            from lingxing_openapi_probe import RateLimitError
            raise RateLimitError("local_request_budget")

    try:
        require(control_length(ctx,lease) == length, "invalid_control_lease")
        first = last - DAY*(length-1)
        release = head(db,store,scope,ctx["stage"])
        require(release and release["closed_through"], "missing_control_dates")
        if not aligned(ctx,lease,length,release):
            status = queue.fail(db,lease,"superseded",max_attempts=1)
            return dict(result,status=status,reason="superseded")
        bound = list(_selected(ctx,release,last,length).values())
        native = db.execute("""SELECT count(*) FROM v6.sys_batch WHERE batch_id=ANY(%s)
            AND store_id=%s AND scope_id=%s AND state='checked' AND source_kind='response'""",
            (bound,store,scope)).fetchone()[0]
        require(native==length, "native_daily_receipts_required")
        phase = "connect"
        with api_session(connector,egress,sid,relay=relay,permit=permit) as api:
            phase = "auth"
            with (grant(api) if grant else nullcontext(api.authenticate())) as token:
                phase = "capture"
                pages = list(stream(api,token,sid,first,last,page_size=2000))
        phase = "write"
        queue.renew(db,lease,lease_seconds=300)
        info = ingest(db,store,sid,pages)
        require(info["state"]=="checked" and info["scope"]==scope and
                info["first"]==str(first) and info["last"]==str(last) and
                all(not p.extracted and p.observed >= max(release["published"], lease.slot) for p in pages),
                "invalid_control_capture")
        batch = info["batch"]
        queue.renew(db,lease,lease_seconds=300)
        check = (compare_period(db,store,batch,stage=ctx["stage"],release_id=release["release_id"])
                 if length > 1 else compare_repeated_day(db,store,release["batches"][last],batch))
        state = _finish(db,ctx,lease,length,release,batch,check)
        return dict(result,status=state,state=check["outcome"],batch=batch,release=release["release_id"])
    except queue.LeaseLost:
        return dict(result,status="lost_lease")
    except Exception as exc:
        reason = failure_code(exc,phase)
        try:
            status = queue.fail(db,lease,reason)
        except queue.LeaseLost:
            return dict(result,status="lost_lease")
        return dict(result,status=status,reason=reason,error_class=type(exc).__name__)
