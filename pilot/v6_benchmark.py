"""Work package 07. Isolated PostgreSQL 18 fixtures and read-only query latency checks."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import math
import os
import re
import stat
from pathlib import Path
import threading
from time import perf_counter_ns

import v6_ad_facts as facts
import v6_ad_routes as ads
import v6_context
import v6_data_routes as api
import v6_read
import v6_reconcile
import v6_release
import v6_store
from v6_metrics import ADDITIVE, PERFORMANCE, PT, InvalidEvidence
from v6_store import Page, canonical, digest

DB = "v6_benchmark_test"
STORE, SID, PROFILE = "SYNTHETIC-V6-BENCHMARK", 900000071, 900000072
PARENTS, CHILDREN, DAYS, USERS, TERMS = 500, 2000, 30, 20, 10
PAGE = 25  # static/v6/products.js
LIMITS = {"parent": 1000, "child": 1000, "group": 2000, "timeline": 2000, "term-days": 2000}
DAY = timedelta(days=1)


class Rejected(Exception):
    """Messages are local reason codes. Never print exception text from a driver or a payload."""


def require(ok, code):
    if not ok:
        raise Rejected(code)


def test_name(name):
    return bool(re.fullmatch(r"(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)", name) and len(name) <= 63)


@contextmanager
def lane(name):
    if name != DB:
        yield
        return
    settings = dict(RUIYI_STORAGE_BACKEND="v6_pg", RUIYI_V6_STAGE="preview", RUIYI_V6_STORE=STORE)
    prior = {key: os.environ.get(key) for key in settings}
    try:
        os.environ.update(settings)
        yield
    finally:
        for key, value in prior.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def private_socket(folder, port):
    """A same-user Unix socket in a private, canonical directory. No host override."""
    if os.name!="posix" or not folder.startswith("/") or not port.isdecimal() or not 1<=int(port)<=65535:
        return False
    try:
        parent=Path(folder)
        path=parent/(".s.PGSQL."+port)
        ds,ss=parent.lstat(),path.lstat()
        return (str(parent.resolve(strict=True))==folder and stat.S_ISDIR(ds.st_mode)
                and stat.S_ISSOCK(ss.st_mode) and ds.st_uid==ss.st_uid==os.geteuid()
                and ds.st_mode & 0o077==0 and ss.st_mode & 0o077==0)
    except (OSError,ValueError):
        return False


@dataclass(frozen=True)
class Target:
    name: str
    dsn: str = field(repr=False)

    @classmethod
    def parse(cls, name, *, seed=False):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        require(test_name(name) and (not seed or name == DB), "test_database_required")
        dsn = os.environ.get("RUIYI_V6_BENCHMARK_DSN", "").strip()
        require(dsn, "benchmark_dsn_required")
        cfg = conninfo_to_dict(dsn)
        require(cfg.get("dbname") == name and cfg.get("host")
                and not ({"service", "options"} & cfg.keys()) and not os.environ.get("PGSERVICE"),
                "explicit_test_host_and_database_required")
        if seed:
            loopback = {"localhost", "127.0.0.1", "::1"}
            socket_ok = ("hostaddr" not in cfg and not os.environ.get("PGHOSTADDR")
                         and private_socket(cfg["host"],cfg.get("port","")))
            require(socket_ok or (cfg["host"] in loopback and
                    cfg.get("hostaddr", os.environ.get("PGHOSTADDR") or "127.0.0.1") in loopback),
                    "local_seed_only")
        return cls(name, make_conninfo(dsn, connect_timeout=8, application_name="ruiyi_v6_benchmark"))

    @contextmanager
    def connection(self, *, seed=False):
        with v6_store.connect(self.dsn) as db:
            if not seed:
                db.execute("SET default_transaction_read_only=on")
                db.execute("SET statement_timeout='30s'")
            check_target(db, self.name, seed)
            yield db


def check_target(db, name, seed):
    require(test_name(name) and db.info.dbname == name and 180000 <= db.info.server_version < 190000,
            "wrong_server_or_database")
    actual, readonly, local = db.execute("""SELECT current_database(),
            current_setting('transaction_read_only')::boolean,
            inet_server_addr() = ANY(ARRAY['127.0.0.1','::1']::inet[]) AND
            inet_client_addr() = ANY(ARRAY['127.0.0.1','::1']::inet[])""").fetchone()
    require(actual == name and readonly is (not seed), "wrong_database_or_read_mode")
    if not seed:
        return
    if local is None:
        # inet_server_addr()/inet_client_addr() must both be NULL for a Unix socket.
        local = (private_socket(db.info.host,str(db.info.port)) and db.execute("""
             SELECT inet_server_addr() IS NULL AND inet_client_addr() IS NULL AND
                current_setting('listen_addresses')='' AND current_setting('unix_socket_directories')=%s
                AND current_setting('port')=%s""",(db.info.host,str(db.info.port))).fetchone()[0])
    require(name == DB and local is True, "local_seed_only")
    occupied, = db.execute("""
        SELECT EXISTS(SELECT FROM pg_namespace
                      WHERE nspname !~ '^pg_' AND nspname NOT IN ('public','information_schema'))
            OR EXISTS(SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)
            OR EXISTS(SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace)
            OR EXISTS(SELECT FROM pg_type WHERE typnamespace='public'::regnamespace)
            OR EXISTS(SELECT FROM pg_extension WHERE extname<>'plpgsql')
            OR EXISTS(SELECT FROM pg_stat_activity WHERE datname=current_database()
                      AND pid<>pg_backend_pid())""").fetchone()
    require(occupied is False, "empty_exclusive_database_required")


def product(i, n=1):
    # Equal totals across many keys, multi-SKU, and a provider zero-sales sentinel.
    units = 0 if i % 31 == 0 else 1 + i % 5
    child = f"SX{i:08d}"
    row = dict(currency_code="USD", sids=[SID], asins=[dict(sid=SID, asin=child)],
               parent_asins=[dict(sid=SID, parent_asin=f"PX{i//4:08d}")],
               price_list=[dict(sid=SID, seller_sku=f"{child}-{k}") for k in range(1+i % 2)],
               item_name=f"Synthetic item {i}", amount=units*40, spend=units*2 or 2,
               order_items=units, volume=units, ad_sales_amount=units*20, ads_sp_cost=units*2 or 2,
               ads_sd_cost=0, shared_ads_sb_cost=0, shared_ads_sbv_cost=0,
               acos="0.10" if units else 1, tacos="0.05" if units else 1, roas=10 if units else 0)
    for key in ADDITIVE:
        row[key] *= n
    return row


def pages(endpoint, request, rows, observed):
    total = len(rows)
    for offset in range(0, max(1, total), 500):
        items = rows[offset:offset+500]
        data = dict(total=total, list=items) if endpoint == PERFORMANCE else items
        body = canonical(dict(code=0, synthetic_fixture=True, data=data, total=total)).encode()
        meta = dict(endpoint=endpoint, request=dict(request, offset=offset, limit=500),
                    total=total, sha256=digest(body), observed=observed.isoformat())
        yield Page.parse(meta, body)


def reports(day):
    for endpoint, kind in ((facts.PRODUCT, ""), (facts.PLACEMENT, ""),
                           (facts.QUERY, "keyword"), (facts.QUERY, "target")):
        request = dict(sid=SID, profile_id=PROFILE, report_date=str(day), show_detail=1)
        if kind:
            request["target_type"] = kind
        n = 1 if kind else 2*TERMS
        metric = {k: str(20*n) if "sales" in k else n for k in facts.METRICS
                  if endpoint != facts.PLACEMENT or k not in facts.MISSING_PLACEMENT}
        metric.update(impressions=n*100, clicks=n*4, cost=str(n*2))
        rows = []
        for i in range(USERS):
            base = dict(metric, report_date=str(day), profile_id=PROFILE, campaign_id=1000+i)
            if kind:
                rows.extend(dict(base, ad_group_id=2000+i, query=f"synthetic {i} term {j}",
                                 target_id=40000+100*i+2*j+int(kind == "target"),
                                 target_text=f"fixture {j}", match_type="EXACT" if kind == "keyword" else "TARGET")
                            for j in range(TERMS))
            elif endpoint == facts.PRODUCT:
                rows.append(dict(base, ad_group_id=2000+i, ad_id=3000+i, asin=f"SX{i:08d}", sku=f"SX{i:08d}-0"))
            else:
                rows.append(dict(base, placement_type="TOP_OF_SEARCH"))
        yield endpoint, request, rows


def logs(days):
    for variant in ads.VARIANTS[facts.LOG]:
        request = dict(sid=SID, profile_id=PROFILE, start_date=str(days[0]), end_date=str(days[-1]),
                       sponsored_type="sp", operate_type=variant, log_source="all")
        rows = []
        if variant in ("campaigns", "adGroups"):
            group = variant == "adGroups"
            code = "DEFAULT_BID_AMOUNT" if group else "BUDGET_AMOUNT"
            for day in days:
                for i in range(USERS):
                    rows.append(dict(profile_id=PROFILE, campaign_id=1000+i,
                                     ad_group_id=2000+i if group else None, object_id=(2000 if group else 1000)+i,
                                     operate_type=variant, sponsored_type="SP", function_name="TimingTactics",
                                     change_type="update", operate_time=f"{day} 11:00:00",
                                     operate_before=[dict(code=code, value="1")],
                                     operate_after=[dict(code=code, value="2")]))
        yield facts.LOG, request, rows


def _seed_batch(db, observed, endpoint, request, rows):
    result = v6_store.ingest(db, STORE, SID, list(pages(endpoint, request, rows, observed)))
    expected = "checked" if endpoint == PERFORMANCE else "captured" if rows else "empty"
    require(result["state"] == expected and result["rows"] == len(rows), "fixture_ingest_failed")
    if rows and endpoint != PERFORMANCE:
        out = facts.project(db, result["batch"])
        require(out["status"] == "projected" and out["projected_rows"] == len(rows), "fixture_projection_failed")
    return result["batch"]


def seed(target, confirm):
    require(confirm is True and target.name == DB, "explicit_synthetic_confirmation_required")
    import v6_profiles
    with target.connection(seed=True) as db:
        # The transaction includes schema + facts. Compare_period needs its own top-level snapshot.
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended('v6:benchmark:seed',0))")
            check_target(db, DB, True)
            v6_store.install(db, STORE, SID)
            v6_release.install(db)
            v6_profiles.install(db)
            now = db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT)
            last = now.date() - DAY
            days = v6_release.days(last-(DAYS-1)*DAY, last)
            request = dict(sid=str(SID), currency_code="USD", summary_field="asin",
                           stat_scope="ALL", is_recently_enum=False)
            items = [product(i) for i in range(CHILDREN)]
            daily = {}
            for day in days:
                stamp = datetime.combine(day+DAY, time.min, tzinfo=PT)
                window = dict(request, start_date=str(day), end_date=str(day))
                daily[day] = _seed_batch(db, stamp, PERFORMANCE, window, items)
                for args in reports(day):
                    _seed_batch(db, stamp, *args)
            for args in logs(days):
                _seed_batch(db, now, *args)
            ref = _seed_batch(db, now, PERFORMANCE, dict(request, start_date=str(days[0]), end_date=str(last)),
                              [product(i, DAYS) for i in range(CHILDREN)])
        comparison = v6_reconcile.compare_period(db, STORE, ref)
        require(comparison["outcome"] == "matched" and comparison["effective_asins"] == CHILDREN,
                "fixture_period_mismatch")
        ctx = v6_release.append(db, STORE, v6_release.product_scope(SID), daily, stage="preview")
        for table in ("sys_batch", "ods_record", "ods_response", "dwd_product_performance_daily",
                      "sys_release_day", *facts.TABLE.values()):
            db.execute("ANALYZE v6." + table)
        return dict(status="synthetic_preview_created", release_id=ctx["release_id"],
                    start=str(days[0]), end=str(last), parents=PARENTS, children=CHILDREN,
                    daily_product_rows=CHILDREN*DAYS, daily_query_rows=USERS*TERMS*2*DAYS,
                    database_bytes=db.execute("SELECT pg_database_size(current_database())").fetchone()[0])


@dataclass(frozen=True)
class Window:
    store: str
    sid: int
    scope: str
    release: int
    stage: str
    manifest: str
    first: date
    last: date

    @classmethod
    def pinned(cls, ctx, days):
        last = ctx["closed_through"]
        require(last is not None, "closed_day_required")
        first = max(ctx["first"], last-(days-1)*DAY)
        sha = v6_release.manifest_hash(ctx["stage"], ctx["store_id"], ctx["scope_id"], ctx["batches"])
        return cls(ctx["store_id"], ctx["sid"], ctx["scope_id"], ctx["release_id"], ctx["stage"], sha, first, last)

    @property
    def days(self):
        return (self.last-self.first).days+1

    def current(self, db):
        ctx = v6_context.current(db, self.store, release_id=self.release)
        require(Window.pinned(ctx, self.days) == self, "release_changed")
        return ctx

    def facts_args(self):
        return (self.store, self.sid, self.scope, self.release, self.first, self.last)


def expected_pages(db, span):
    """Independent of the directory's grouping expression, ranking, and label joins."""
    rows = db.execute("""
        SELECT d.child_asin,d.parent_asin,sum(d.amount),count(*)
          FROM v6.dwd_product_performance_daily d
          JOIN v6.sys_release_day r USING(store_id,scope_id,batch_id,report_date)
         WHERE d.store_id=%s AND d.sid=%s AND d.scope_id=%s AND r.release_id=%s
           AND d.report_date BETWEEN %s AND %s AND d.currency_code='USD' AND d.source_scope='asin'
         GROUP BY d.child_asin,d.parent_asin""", span.facts_args())
    totals = {"parent": defaultdict(lambda: [Decimal(0), 0]), "child": defaultdict(lambda: [Decimal(0), 0])}
    for child, parent, amount, count in rows:
        require(child and child != "-" and amount is not None and count > 0, "invalid_directory_grain")
        main = "parent:"+parent if parent is not None else "unassigned:"+child
        for level, key in (("parent", main), ("child", "child:"+child)):
            totals[level][key][0] += amount
            totals[level][key][1] += count
    return {level: sorted(((k, *values) for k, values in data.items()), key=lambda x: (-x[1], x[0].encode()))
            for level, data in totals.items()}


def targets(db, span, published, mode, clients):
    # Discovery only. Actual selection and page/coverage validation run through the same
    # pinned read model as the API. Never use a term or event observed after publication.
    endpoint = {"group": facts.PRODUCT, "timeline": facts.LOG, "term-days": facts.QUERY}[mode]
    day = "event_date_pst" if endpoint == facts.LOG else "report_date"
    term = "d.query_raw" if endpoint == facts.QUERY else "NULL::text"
    return db.execute(f"""
        WITH ranked AS (
          SELECT d.profile_id,d.campaign_id,d.ad_group_id,{term} AS term,
                 count(DISTINCT d.{day}) AS n,count(*) AS hits
            FROM v6.{facts.TABLE[endpoint]} d
            JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
           WHERE d.store_id=%s AND d.sid=%s AND d.ad_type='SP' AND d.{day} BETWEEN %s AND %s
             AND b.endpoint=%s AND b.received_at<=%s AND b.verified_at<=%s AND b.state='captured'
             AND d.profile_id ~ '^[1-9][0-9]{{0,30}}$' AND d.campaign_id ~ '^[1-9][0-9]{{0,30}}$'
             AND d.ad_group_id ~ '^[1-9][0-9]{{0,30}}$' GROUP BY 1,2,3,4
        ), selected AS (
          SELECT DISTINCT ON (profile_id,campaign_id,ad_group_id) * FROM ranked
           ORDER BY profile_id,campaign_id,ad_group_id,n DESC,hits DESC,term COLLATE "C"
        )
        SELECT profile_id,campaign_id,ad_group_id,term FROM selected
          ORDER BY n DESC,hits DESC,profile_id,campaign_id,ad_group_id LIMIT %s""",
        (span.store, span.sid, span.first, span.last, endpoint, published, published, clients)).fetchall()


def directory(db, span, level, page):
    span.current(db)
    return v6_read.products(db, span.store, span.scope, span.release, span.first, span.last,
                            stage=span.stage, level=level, page=page, page_size=PAGE, category="ALL")


def advertising(db, span, mode, identity, page, evidence=None):
    profile, campaign, group, term = identity
    query = ads._scope(span.first, span.last, profile, campaign, group, span.store, span.release,
                       evidence_id=evidence)
    options = {"group": {}, "term-days": dict(query=term, detail_date=None, target_type=None, target_id=None),
               "timeline": dict(action_type=None, object_type=None, include_campaign=True)}
    if mode == "term-days":
        require(term and term.strip() and len(term) <= 2048, "invalid_term")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return ads._read(db, span.current(db), mode, query, page, 50 if mode == "group" else PAGE,
                         **options[mode])


def check_directory(span, level, page, result, expected=None):
    meta = result["meta"]
    require((meta["store"], meta["scope_id"], meta["release_id"], meta["stage"], meta["manifest_sha256"],
             meta["start"], meta["end"]) == (span.store, span.scope, span.release, span.stage, span.manifest,
                                           str(span.first), str(span.last)), "directory_scope_changed")
    offset, total = PAGE*(page-1), result["total"]
    rows = [(i["group_key"], i["values"]["amount"], i["row_count"]) for i in result["items"]]
    require((result["level"], result["page"], result["page_size"]) == (level, page, PAGE)
            and total > 0 and len(rows) == max(0, min(PAGE, total-offset))
            and len({r[0] for r in rows}) == len(rows), "directory_page_mismatch")
    if expected is not None:
        require(total == len(expected) and rows == expected[offset:offset+PAGE], "directory_key_or_amount_mismatch")
    else:
        require(rows, "empty_directory_sample")


def check_ad(span, mode, identity, result):
    require((result["store_id"], result["release_id"], result["stage"], result["profile_id"],
             result["campaign_id"], result["ad_group_id"], result["start_date"], result["end_date"]) ==
            (span.store, span.release, span.stage, *identity[:3], str(span.first), str(span.last)),
            "ad_scope_changed")
    observed = [str(d) for d in v6_release.days(span.first, span.last)]
    require(result["status"] == "ready" and result["evidence_id"]
            and [r["day"] for r in result["coverage"]] == observed
            and all(r["available"] == r["required"] > 0 for r in result["coverage"]), "missing_ad_coverage")
    if mode == "timeline":
        require(result["total"] > 0, "no_operations")
    else:
        require([r["day"] for r in result["items"]] == observed
                and any(r.get("metrics") is not None for r in result["items"]), "no_daily_metrics")
        if mode == "term-days":
            require(result["query"] == identity[-1] and result["total"] > 0, "term_scope_changed")


def verify_directory(db, span, level, expected):
    page_count = math.ceil(len(expected)/PAGE)
    require(page_count, "directory_empty")
    seen = {}
    for order in (range(1, page_count+2), range(page_count+1, 0, -1)):
        for page in order:
            data = directory(db, span, level, page)
            check_directory(span, level, page, data, expected)
            sha = digest(api.response(data).body)
            require(seen.setdefault(page, sha) == sha, "directory_replay_changed")
    return dict(pages=page_count, traversals=2, keys=len(expected), past_end_empty=True,
                ordered_sha256=digest(canonical([seen[p] for p in sorted(seen)])))


def verify_ad_pages(db, span, mode, identity):
    # Repeat the busiest selected SP group, including an out-of-range page.
    hashes, evidence, total = {}, None, None
    for _ in range(2):
        seen, page = set(), 1
        while True:
            data = advertising(db, span, mode, identity, page, evidence)
            check_ad(span, mode, identity, data)
            if total is None:
                total, evidence = data["total"], data["evidence_id"]
                require(total <= 10000, "ad_pagination_budget_exceeded")
            items = data["items" if mode == "timeline" else "targets"]
            remaining = max(0, total - (page-1)*PAGE)
            require((data["total"], data["evidence_id"], data["page"], data["page_size"]) ==
                    (total, evidence, page, PAGE) and len(items) == min(PAGE, remaining)
                    and data["has_more"] == (remaining > PAGE), "ad_page_mismatch")
            for r in items:
                key = r["event_id"] if mode == "timeline" else (
                    r["day"], r["batch_id"], r["target_type"], r["target_id"], r["match_type"])
                require(key not in seen, "duplicate_ad_key")
                seen.add(key)
            sha = digest(api.response(data).body)
            require(hashes.setdefault(page, sha) == sha, "ad_replay_changed")
            if not remaining:
                break
            page += 1
        require(len(seen) == total, "missing_ad_key")
    return dict(pages=len(hashes)-1, traversals=2, keys=total, past_end_empty=True)


def reason(exc):
    if isinstance(exc, Rejected):
        return str(exc)
    if isinstance(exc, InvalidEvidence):
        return "invalid_evidence"
    if getattr(exc, "sqlstate", None) == "57014":
        return "statement_cancelled_or_timeout"
    return "request_failed"


@dataclass(frozen=True)
class Sample:
    elapsed_ns: int
    error: str | None = None
    sha: str | None = None
    total: int | None = None
    projection_hit: bool = False


def sample(gate, target, span, mode, identity, page):
    gate.wait(timeout=30)
    start = perf_counter_ns()
    try:
        with target.connection() as db:
            data = (directory(db, span, mode, page) if identity is None else
                    advertising(db, span, mode, identity, page))
            rendered = api.response(data).body
        elapsed = perf_counter_ns()-start
    except Exception as exc:
        return Sample(perf_counter_ns()-start, reason(exc))
    try:
        if identity is None:
            check_directory(span, mode, page, data)
        else:
            check_ad(span, mode, identity, data)
        return Sample(elapsed, sha=digest(rendered), total=data.get("total"),
                      projection_hit=identity is None and v6_read.product_projection_hit())
    except Exception as exc:
        return Sample(elapsed, reason(exc))


def stats(samples, limit_ms):
    durations = sorted(r.elapsed_ns for r in samples)
    require(durations, "no_samples")
    errors = Counter(r.error for r in samples if r.error)

    def nearest_rank(p):
        return durations[(len(samples)*p + 99)//100 - 1]

    return dict(requests=len(samples), errors=dict(errors), p50_ms=nearest_rank(50)/1e6,
                projection_hits=sum(r.projection_hit for r in samples),
                p95_ms=nearest_rank(95)/1e6, max_ms=durations[-1]/1e6,
                limit_ms=limit_ms, within_limit=not errors and nearest_rank(95) <= limit_ms*10**6)


def workload(target, span, mode, identities, clients, rounds):
    first, warm, previous = [], [], {}
    page_count = 1
    with ThreadPoolExecutor(max_workers=clients) as pool:
        for wave in range(rounds+1):
            gate = threading.Barrier(clients)
            jobs = []
            for index in range(clients):
                i = index % len(identities)
                page = 1 if wave == 0 else 1+((wave-1)*clients+index) % page_count
                jobs.append((i, page, pool.submit(sample, gate, target, span, mode, identities[i], page)))
            for i, page, task in jobs:
                result = task.result()
                if not result.error:
                    if mode in {"parent", "child"}:
                        page_count = max(1, math.ceil(result.total / PAGE))
                    if previous.setdefault((i, page), result.sha) != result.sha:
                        result = Sample(result.elapsed_ns, "repeated_response_changed")
                (first if wave == 0 else warm).append(result)
    return dict(first_wave=stats(first, LIMITS[mode]), warm=stats(warm, LIMITS[mode]),
                unique_requests=len(previous))


def benchmark(target, release_id=None, clients=USERS, rounds=5, days=DAYS):
    require(1 <= clients <= USERS and 1 <= rounds <= 20 and 1 <= days <= DAYS, "outside_benchmark_budget")
    with target.connection() as db:
        ctx = v6_context.current(db, release_id=release_id)
        span = Window.pinned(ctx, days)
    blockers, times, checks = [], {}, {}
    scale = {"requested_days": days, "observed_days": span.days, "clients": clients,
             "warm_rounds": rounds, "page_size": PAGE}
    if span.days < DAYS or clients < USERS or rounds*clients < 100:
        blockers.append("diagnostic_load_only")
    if span.store == STORE and (target.name != DB or span.stage != "preview"):
        raise Rejected("synthetic_lane_mismatch")
    groups = {}
    for mode in LIMITS:
        try:
            ids = [None]
            if mode not in {"parent", "child"}:
                with target.connection() as db:
                    ids = targets(db, span, ctx["published"], mode, clients)
                scale[mode+"_groups"] = len(ids)
                require(ids, "no_eligible_groups")
                groups[mode] = ids[0]
            times[mode] = workload(target, span, mode, ids, clients, rounds)
            for phase in ("first_wave", "warm"):
                if not times[mode][phase]["within_limit"]:
                    blockers.append(mode+"_"+phase)
        except Exception as exc:
            times[mode] = {"error": reason(exc)}
            blockers.append(mode+"_unavailable")

    # Exhaustive checks happen after the timed runs so they do not warm all pages in advance.
    try:
        with target.connection() as db:
            expected = expected_pages(db, span)
        scale["parents"] = sum(key.startswith("parent:") for key, *_ in expected["parent"])
        scale["unassigned"] = len(expected["parent"])-scale["parents"]
        scale["children"] = len(expected["child"])
        if scale["parents"] < PARENTS or scale["children"] < CHILDREN:
            blockers.append("insufficient_product_scale")
        for level in ("parent", "child"):
            try:
                with target.connection() as db:
                    checks[level] = verify_directory(db, span, level, expected[level])
            except Exception as exc:
                checks[level] = {"error": reason(exc)}
                blockers.append(level+"_pagination")
    except Exception as exc:
        checks["directory"] = {"error": reason(exc)}
        blockers.append("directory_reference_failed")
    for mode in ("timeline", "term-days"):
        if mode in groups:
            try:
                with target.connection() as db:
                    checks[mode] = verify_ad_pages(db, span, mode, groups[mode])
            except Exception as exc:
                checks[mode] = {"error": reason(exc)}
                blockers.append(mode+"_pagination")
    return dict(status="passed" if not blockers else "not_passed", blockers=blockers, scope="pg_read_model_json",
                source="synthetic" if span.store == STORE else "existing_test_release",
                release_id=span.release, stage=span.stage, manifest_sha256=span.manifest, timezone=PT.key,
                start=str(span.first), end=str(span.last), cold_cache_verified=False, scale=scale,
                acceleration_requested=os.environ.get("RUIYI_V6_PRODUCT_ACCELERATION") == "1",
                latency=times, pagination=checks)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    create = sub.add_parser("seed", help="Only for an empty local v6_benchmark_test")
    create.add_argument("--confirm-synthetic", action="store_true", required=True)
    run = sub.add_parser("run", help="Read-only. DSN from RUIYI_V6_BENCHMARK_DSN")
    run.add_argument("--database", required=True)
    run.add_argument("--release-id", type=int)
    run.add_argument("--clients", type=int, default=USERS)
    run.add_argument("--rounds", type=int, default=5)
    run.add_argument("--days", type=int, default=DAYS)
    args = parser.parse_args(argv)
    try:
        creating = args.action == "seed"
        target = Target.parse(DB if creating else args.database, seed=creating)
        with lane(target.name):
            result = (seed(target, args.confirm_synthetic) if creating else
                      benchmark(target, args.release_id, args.clients, args.rounds, args.days))
    except Exception as exc:
        print(canonical(dict(status="blocked", reason=reason(exc))))
        return 2
    print(canonical(result))
    return 1 if result["status"] == "not_passed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
