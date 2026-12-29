"""Stable calendar helpers, durable ad receipts and the serial ad transport."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import gzip
import hashlib
import socket
from threading import Lock
import time
from lingxing_openapi_probe import GrantRejected,RateLimitError
import lx_collect as collect
from lx_collect_routes import DAILY,SETTINGS
from v6_metrics import PERFORMANCE,PT,bounds,InvalidEvidence
import v6_queue as queue
from v6_release import require
from v6_store import canonical,digest
from v6_worker import failure_code
from w12_ad_dispatch import stage

DAY=timedelta(days=1)
LEASE_SECONDS=300


class StorageGuard(RuntimeError):
    pass


class AdAuthorizationDenied(InvalidEvidence):
    """Local account registration is absent or was withdrawn. No endpoint-wide pause."""


def historical(ctx, now, prior, policy, templates, previous):
    """Stable daily identities. Past observations of settings can never be recreated."""
    today = now.astimezone(PT).date()
    closed = prior["closed_through"]
    require(closed < today, "invalid_business_clock")
    store = ctx["store_id"]
    tasks = queue.plan(store, PERFORMANCE, ctx["scope_id"], now, history_days=policy.history_days,
                       include_today=False, first_unclosed=closed + DAY)
    result = [t for t in tasks if t.phase != "close" or t.report_date > closed]
    for scope, job in sorted(templates.items()):
        i = job.endpoint_id
        if i in SETTINGS:
            continue
        through = previous.get(scope)
        first = max(today - 60 * DAY, min(today, through + DAY)) if through else today - DAY
        plan = queue.plan(store, job.path, scope, now, include_today=False, first_unclosed=first,
                          history_days=policy.ad_history_days if i in DAILY else 1)
        for task in plan:
            if task.phase == "close":
                if not through or task.report_date > through:
                    result.append(task)
            else:
                # Spread report scopes within each rolling slot including short DST days.
                maximum = 100 if task.phase == "rolling14" else 1200
                result.append(replace(task, slot=task.slot + timedelta(seconds=int(scope[:8], 16) % maximum)))
    return result


def ad_live(ctx, now, policy, templates):
    today = now.astimezone(PT).date()
    tasks = []
    for scope, job in sorted(templates.items()):
        if job.endpoint_id in policy.hourly:
            task, = queue.plan(ctx["store_id"], job.path, scope, now, interval_seconds=3600, history_days=0)
        elif job.endpoint_id in SETTINGS:
            task = queue.Task(ctx["store_id"], job.path, scope, today, "intraday", bounds(today)[0])
        else:
            continue
        tasks.append(task)
    return tasks


def _previous(db, ctx, templates):
    if not templates:
        return {}
    return dict(db.execute("""SELECT scope_id,max(report_date) FROM v6.sys_capture_checkpoint
        WHERE store_id=%s AND phase='close' AND scope_id=ANY(%s::text[]) GROUP BY scope_id""",
        (ctx["store_id"], list(templates))).fetchall())


def _due(db, ctx, scopes, *, earliest=None, through=None):
    """Inspect only configured lanes. queue.claim rechecks the chosen row under lock."""
    if not scopes:
        return None
    guard = ""
    args = [ctx["store_id"], list(scopes)]
    if earliest is not None:
        guard = """AND q.endpoint=%s AND q.report_date BETWEEN %s AND %s
                   AND q.phase IN ('rolling14','rolling60','manual')"""
        args.extend([PERFORMANCE, earliest, through])
    row = db.execute("""
        SELECT q.task_key,q.scope_id FROM v6.sys_capture_checkpoint q
        WHERE q.store_id=%s AND q.scope_id=ANY(%s::text[]) AND q.not_before<=statement_timestamp()
          AND (q.status IN ('pending','retry') OR (q.status='running' AND q.lease_until<=statement_timestamp()))
          AND (q.phase<>'intraday' OR q.report_date=(statement_timestamp() AT TIME ZONE 'America/Los_Angeles')::date)
          AND NOT EXISTS (SELECT FROM v6.sys_capture_gate g WHERE g.store_id=q.store_id AND g.endpoint=q.endpoint
                       AND (g.paused OR g.not_before>statement_timestamp()))
          AND NOT EXISTS (SELECT FROM v6.sys_capture_fence f WHERE f.store_id=q.store_id AND f.endpoint=q.endpoint
                       AND f.scope_id=q.scope_id AND f.report_date=q.report_date AND f.slot>q.slot)
        """ + guard + """
        ORDER BY CASE q.phase WHEN 'intraday' THEN 0 WHEN 'close' THEN 1 WHEN 'manual' THEN 2
                            WHEN 'rolling14' THEN 3 ELSE 4 END, q.report_date DESC,q.slot DESC,q.task_key
        LIMIT 1""", args).fetchone()
    return row


def _key(lease):
    return lease.store_id, lease.task_key, lease.run_id


def _stage(db, lease, meta, raw):
    from v6_schedule import _authorize
    zipped = gzip.compress(raw, compresslevel=2, mtime=0)
    checksum = hashlib.sha256(zipped).digest()
    with db.transaction():
        queue.assert_owner(db, lease)
        _authorize(db, {"store_id": lease.store_id, "sid": meta["sid"]}, meta["profile_id"])
        db.execute("""INSERT INTO v6.sys_product_inflight
                 (store_id,task_key,run_id,page_no,meta,body_gzip,compressed_sha256)
                 VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s)""",
                   (*_key(lease), meta["page"], canonical(meta), zipped, checksum))
        stored = db.execute("""SELECT meta,body_gzip,compressed_sha256 FROM v6.sys_product_inflight
                      WHERE store_id=%s AND task_key=%s AND run_id=%s AND page_no=%s""",
                            (*_key(lease), meta["page"])).fetchone()
        require(stored == (meta, zipped, checksum), "ad_page_readback_mismatch")
        queue.checkpoint(db, lease, page=meta["page"], offset=meta["records_through_page"],
                         total=meta["total"], page_sha256=meta["sha256"])


def _restore(db, lease, policy):
    """Only an entire committed response may be replayed. Do not reuse a stale cursor."""
    if lease.total is None or lease.offset != lease.total:
        raise queue.PageDrift("unfinished_ad_response")
    require(lease.page <= policy.max_pages, "ad_page_limit")
    saved = db.execute("""SELECT i.page_no,i.meta,i.body_gzip,i.compressed_sha256,p.page_sha256
                     FROM v6.sys_product_inflight i JOIN v6.sys_capture_page p
                       USING(store_id,task_key,run_id,page_no)
                     WHERE i.store_id=%s AND i.task_key=%s AND i.run_id=%s ORDER BY i.page_no""",
                       _key(lease))
    seen = 0
    for n, (page, meta, zipped, checksum, raw_sha) in enumerate(saved, 1):
        if n != page or n > lease.page or hashlib.sha256(zipped).digest() != checksum:
            raise queue.PageDrift("ad_checkpoint_changed")
        raw = gzip.decompress(zipped)
        if digest(raw) != raw_sha:
            raise queue.PageDrift("ad_checkpoint_changed")
        seen = n
        yield meta, raw
    if seen != lease.page:
        raise queue.PageDrift("missing_ad_checkpoint")


def _cleanup(db, lease, batch, count, *, preserve=False):
    # A pre-existing staged response from a rolling slot is retained. Independent
    # legacy log-span workflows own separate queue domains and retirement rules.
    operation = ("SELECT i.page_no FROM v6.sys_product_inflight i," if preserve else
                 "DELETE FROM v6.sys_product_inflight i USING ")
    verified = db.execute(operation+"""v6.sys_capture_page p,v6.ods_response o
        WHERE i.store_id=%s AND i.task_key=%s AND i.run_id=%s
          AND (i.store_id,i.task_key,i.run_id,i.page_no)=(p.store_id,p.task_key,p.run_id,p.page_no)
          AND o.batch_id=%s AND o.page_no=i.page_no AND o.body_sha256=p.page_sha256
          AND p.page_sha256=i.meta->>'sha256' AND i.compressed_sha256=sha256(i.body_gzip)
          AND o.gzip_sha256=sha256(o.body_gzip)""", (*_key(lease), batch)).rowcount
    require(verified == count, "inflight_digest_mismatch")


def _failure(exc, phase):
    if isinstance(exc, StorageGuard):
        return "storage"
    if isinstance(exc, queue.GatePaused):
        return "permission"
    if isinstance(exc, collect.CaptureError):
        code = str(exc)
        if code in {"http_401", "http_403"}:
            return "auth" if code == "http_401" else "permission"
        if code in {"http_429", "provider_3001008", "provider_2001005"}:
            return "rate_limit"
        if code in {"missing_cursor", "cursor_loop", "duplicate_identity", "repeated_page",
                    "total_drift", "missing_or_extra_rows"}:
            return "pagination_drift"
        return "upstream" if code.startswith(("http_5", "provider_")) else "validation"
    return failure_code(exc, phase)


class SharedGrant:
    """One in-memory credential for both read lanes. Never renew under an active capture."""
    def __init__(self):
        self.lock = Lock()
        self._token = None
        self._users = 0
        self._refresh = self._retry = 0.0

    @contextmanager
    def __call__(self, api, *, authorize=None):
        with self.lock:
            if authorize is not None:
                authorize()
            now = time.monotonic()
            if self._token is None or (not self._users and now >= self._refresh):
                if self._users or now < self._retry:
                    raise RateLimitError("authorization_cooldown")
                self._token = None
                try:
                    with stage("network"):
                        self._token = api.authenticate()
                finally:
                    # A failed exchange cannot cause a second lane to immediately re-authenticate.
                    self._retry = time.monotonic() + 120
                # This is a local renewal policy, not an assumption about a provider expiry field.
                self._refresh = time.monotonic() + 1800
            self._users += 1
            token = self._token
        try:
            yield token
        except (collect.CaptureError, GrantRejected) as exc:
            if isinstance(exc,GrantRejected) or str(exc) in {"http_401", "provider_2001005"}:
                with self.lock:
                    self._token = None
                    self._retry = max(self._retry, time.monotonic() + 120)
                if isinstance(exc,GrantRejected):
                    raise RateLimitError("authorization_cooldown") from exc
            raise
        finally:
            with self.lock:
                self._users -= 1


class Ads:
    """A single serial ad lane. Never share a connection or auth session with the product lane."""
    def __init__(self, db, ctx, policy, connection, stop):
        self.db, self.ctx, self.policy, self.stop = db, ctx, policy, stop
        self.connection = dict(connection)
        self.grant = self.connection.pop("grant")
        self.session = self.api = self.lease = None
        self.expiry = 0.0

    def close(self):
        current = self.session
        self.session = self.api = None
        if current is not None:
            current.__exit__(None, None, None)

    def authorize(self):
        from v6_schedule import _authorize
        _authorize(self.db, self.ctx, self.policy.profile)

    def permit(self):
        # ReadTransport calls this on every actual business POST, including SDK retries.
        while True:
            if self.stop.is_set():
                raise queue.LeaseLost("stopping")
            self.authorize()
            self.policy.guard(self.db)
            queue.renew(self.db, self.lease, lease_seconds=LEASE_SECONDS)
            wait = queue.reserve(self.db, self.lease, store_limit=self.policy.ad_budget,
                                 endpoint_limit=self.policy.endpoint_budget, window_seconds=60)
            if not wait:
                # reserve() can block on the shared rate lock. Check again just before dispatch.
                self.authorize()
                return
            with stage("quota_wait"):
                self.stop.wait(min(wait, 15))

    def once(self, templates):
        from v6_schedule import ad_authorized,_due,_scope,api_session,_receive,_complete,_withdraw,_failure
        if not ad_authorized(self.db, self.ctx, self.policy.profile):
            self.close()
            return {"status": "blocked", "reason": "ad_profile_not_authorized"}
        self.policy.guard(self.db)
        due = _due(self.db, self.ctx, templates)
        if not due:
            return {"status": "idle"}
        key, scope = due
        template = templates[scope]
        if (template.sid != self.ctx["sid"] or template.profile_id != self.policy.profile
                or template.endpoint_id not in self.policy.ads or _scope(template) != scope):
            return {"status": "blocked", "reason": "unapproved_ad_template"}
        lease = queue.claim(self.db, socket.gethostname(), store_id=self.ctx["store_id"], endpoint=template.path,
                            scope_id=scope, task_key=key, lease_seconds=LEASE_SECONDS)
        if not lease:
            return {"status": "idle"}
        self.lease = lease
        phase = "connect"
        try:
            require(template.endpoint_id not in SETTINGS or lease.phase == "intraday",
                    "historical_snapshot_not_supported")
            job = replace(template, report_date=str(lease.report_date))
            self.authorize()
            if not lease.page and (self.session is None or time.monotonic() >= self.expiry):
                self.close()
                session = api_session(**self.connection, sid=self.ctx["sid"], permit=self.permit)
                self.api = session.__enter__()
                self.session = session
                self.expiry = time.monotonic() + 300
            if lease.page:
                phase = "capture"
                pages = _receive(self.db, lease, job, self.policy)
            else:
                phase = "auth"
                with self.grant(self.api, authorize=self.authorize) as token:
                    phase = "capture"
                    pages = _receive(self.db, lease, job, self.policy, self.api, token)
            phase = "write"
            self.policy.guard(self.db)
            return _complete(self.db, self.ctx, lease, job, pages)
        except queue.LeaseLost:
            return {"status": "lost_lease", "task": key}
        except AdAuthorizationDenied:
            self.close()
            return _withdraw(self.db, lease)
        except Exception as exc:
            self.close()
            reason = _failure(exc, phase)
            try:
                state = queue.fail(self.db, lease, reason, retry_after=60 if reason in ("storage", "rate_limit") else 0,
                                   max_attempts=1 if reason == "validation" else 8)
            except queue.LeaseLost:
                return {"status": "lost_lease", "task": key}
            if isinstance(exc, StorageGuard):
                raise
            return dict(status=state, task=key, endpoint_id=template.endpoint_id, attempt=lease.attempt, reason=reason)
        finally:
            self.lease = None


def _emit(data):
    print(canonical(data), flush=True)


def _report(outcome):
    # Never print provider messages, raw request parameters, account identifiers or tokens.
    keys = ("status", "task", "endpoint_id", "phase", "attempt", "day", "reason",
            "batch", "projection", "rows", "release", "state")
    safe = {k: outcome[k] for k in keys if k in outcome}
    if outcome.get('failed_at') in ('connect','auth','capture','control','write','publish'):
        safe['failed_at'] = outcome['failed_at']
    for k,low,high in (('provider_code',1,9999999999),('http_status',100,599)):
        v=outcome.get(k)
        if type(v) is int and low<=v<=high and not (k=='http_status' and 200<=v<300):
            safe[k]=v
    return safe


def _lock(db, ctx):
    # The bounded preview process and this scheduler cannot own the store concurrently.
    ok = db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                    ("v6:preview-daemon:" + ctx["store_id"],)).fetchone()[0]
    require(ok, "another_scheduler_active")
