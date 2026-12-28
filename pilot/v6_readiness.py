"""Read-only PG cutover assessment. No upstream requests, deployment actions or credential output."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal, localcontext
import gzip
import hashlib
import re
import shutil

import v6_context
import v6_legacy
import v6_read
from v6_metrics import ADDITIVE, PERFORMANCE, PT, RATIOS, InvalidEvidence, bounds, display
from v6_reconcile import DAILY_FIELDS, daily_result_fields_valid
from v6_release import days
from v6_store import PRODUCT_FIELDS, Page, canonical, connect, digest, scope_of, product_payload_matches

DAY = timedelta(days=1)
MIB = 2**20
EXTERNAL = (
    "seller_export_same_filters_and_version", "ui_report_export_chat_parity",
    "edge_cases_14_18_43_multi_sku_reparented_unassigned_zero",
    "ad_scope_history_permissions_and_unexplained_differences",
    "relay_or_direct_egress_authorization", "real_midnight_dst_failure_and_restart_drill",
    "legacy_writes_frozen_final_delta_and_zero_legacy_io",
    "account_roles_session_revocation_and_secret_rotation",
    "backup_restore_and_replay_drill", "storage_wal_growth_and_concurrency_benchmark",
    "release_window_rollback_owner_and_approval",
)
SAFE_ERRORS = {"store_not_authorized", "release_unavailable", "invalid_manifest", "release_date_gap",
               "release_day_gap", "invalid_release_batch", "pg_backend_not_enabled", "invalid_read_stage",
               "missing_legacy_batch", "legacy_batch_mismatch", "ambiguous_legacy_batch", "unregistered_scope"}


def gate(name, ok, **summary):
    return dict(check=name, status="pass" if ok else "blocked", **summary)


def pending(name, reason):
    return dict(check=name, status="pending", reason=reason)


def _safe_error(exc):
    if isinstance(exc, InvalidEvidence) and str(exc) in SAFE_ERRORS:
        return str(exc)
    return {"42501": "insufficient_privilege", "42P01": "relation_missing",
            "42703": "column_missing", "57014": "query_deadline",
            "55P03": "lock_timeout"}.get(getattr(exc, "sqlstate", None), "check_unavailable")


def _inspect(db, name, operation):
    """Every optional component has its own savepoint. Never print a database error string."""
    try:
        with db.transaction():
            return operation()
    except Exception as exc:
        reason = _safe_error(exc)
        if name in ("account_seed", "legacy_digests") and reason == "insufficient_privilege":
            # These probes read protected authentication material. Never grant it to an
            # ordinary audit login or treat a permissions error as successful verification.
            return [gate(name, False, reason=reason, verified=False, separate_restricted_review=True)]
        return [gate(name, False, reason=reason)]


def _calendar(ctx, now, legacy_range=None):
    today = now.astimezone(PT).date()
    first, last, closed = ctx["first"], ctx["last"], ctx["closed_through"]
    actual = set(ctx["batches"])
    required = set(days(first, last))
    closed_count = (closed - first).days + 1 if closed and first <= closed else 0
    checks = [gate("closed_calendar", closed == today - DAY and actual == required
                   and len(set(ctx["batches"].values())) == len(actual)
                   and closed == last - (DAY if ctx["intraday"] else timedelta(0)),
                   first=str(first), last=str(last), through=str(closed) if closed else None,
                   expected_through=str(today - DAY), closed_days=closed_count,
                   missing_days=len(required - actual), unexpected_days=len(actual - required)),
              gate("rolling_history", closed_count >= 60, available_days=closed_count,
                   missing_days=max(0, 60 - closed_count))]
    if legacy_range:
        lo, hi = legacy_range
        expected = set(days(lo, hi))
        checks.append(gate("annual_history", expected <= actual, first=str(lo), last=str(hi),
                           expected_days=len(expected), missing_days=len(expected - actual)))
    else:
        checks.append(pending("annual_history", "legacy_calendar_not_proven"))
    return checks


def _quality(db, ctx, now, max_age):
    rows = db.execute("""SELECT r.report_date,b.received_at,b.source_kind,b.verified_at,
                    b.scope,b.source_updated_at,b.received_rows,b.page_count
        FROM v6.sys_release_day r JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
        WHERE r.store_id=%s AND r.scope_id=%s AND r.release_id=%s ORDER BY r.report_date""",
                      (ctx["store_id"], ctx["scope_id"], ctx["release_id"])).fetchall()
    bad = missing_updates = extracted = records = pages = 0
    by_day = {}
    for d, received, source, verified, scope, updated, n, count in rows:
        by_day[d] = received
        records += n
        pages += count
        missing_updates += int(updated is None)
        extracted += int(source != "response")
        live = ctx["intraday"] and d == ctx["last"]
        captured = received.astimezone(PT).date()
        if (not verified or not received <= verified <= ctx["published"] <= now
                or digest(canonical(scope)) != ctx["scope_id"]
                or not (captured == d if live else captured > d)):
            bad += 1
    today = now.astimezone(PT).date()
    age = int((now - by_day[today]).total_seconds()) if today in by_day else None
    checks = [gate("source_receipts", bad == extracted == 0 and len(rows) == len(ctx["batches"]),
                   batches=len(rows), pages=pages, records=records, extracted_or_legacy=extracted,
                   invalid_timing_or_scope=bad, missing_source_update_time=missing_updates),
              gate("today_observed", ctx["intraday"] and age is not None and 0 <= age <= max_age,
                   capture_age_seconds=age, max_age_seconds=max_age)]
    return checks


def _pages(db, ctx, deep):
    manifest = ctx["batches"]
    expected = {bid: day for day, bid in manifest.items()}
    seen = defaultdict(int)
    offsets = defaultdict(int)
    failures = invalid_bytes = pages = 0
    extra = ",p.body_gzip,p.body_sha256" if deep else ""
    with db.cursor(name="ready_pages") as cursor:
        cursor.itersize = 2 if deep else 128
        cursor.execute(f"""
            SELECT p.batch_id,p.page_no,p.request,p.request_sha256,p.row_count,p.total,p.observed_at,
                   p.gzip_sha256=sha256(p.body_gzip),b.page_count,b.received_rows,b.received_at,
                   s.n,s.last_no{extra}
            FROM v6.sys_release_day r JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
            JOIN v6.ods_response p USING(batch_id)
            CROSS JOIN LATERAL (SELECT count(*) AS n,coalesce(max(row_no),0) AS last_no
                FROM v6.ods_record o WHERE o.batch_id=p.batch_id AND o.page_no=p.page_no) s
            WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s
            ORDER BY p.batch_id,p.page_no""", (ctx["release_id"], ctx["store_id"], ctx["scope_id"]))
        for bid, no, req, sha, n, total, stamp, zipped_ok, count, received, latest, actual, last, *payload in cursor:
            pages += 1
            seen[bid] += 1
            day = str(expected[bid])
            if (seen[bid] != no or not zipped_ok or n != actual or actual != last or total != received
                    or n <= 0 or stamp > latest or no > count or digest(canonical(req)) != sha
                    or digest(canonical(scope_of(PERFORMANCE, req))) != ctx["scope_id"]
                    or req.get("start_date") != day or req.get("end_date") != day
                    or req.get("offset", 0) != offsets[bid]):
                failures += 1
            offsets[bid] += n
            if no == count and offsets[bid] != received:
                failures += 1
            if deep:
                raw = gzip.decompress(payload[0])
                if hashlib.sha256(raw).hexdigest() != payload[1]:
                    invalid_bytes += 1
                    continue
                page = Page.parse(dict(request=req, observed=stamp.isoformat(), records=n, sha256=payload[1]), raw)
                if not page.extracted and page.envelope.get("data", {}).get("total") != total:
                    invalid_bytes += 1
                    continue
                mismatch = db.execute("""WITH source AS (SELECT %s::jsonb #> %s::text[] AS rows),
                    original AS (
                       SELECT value,ordinality FROM source,LATERAL jsonb_array_elements(
                           CASE WHEN jsonb_typeof(rows)='object' THEN jsonb_build_array(rows) ELSE rows END
                       ) WITH ORDINALITY),
                    saved AS (SELECT row_no,raw_payload FROM v6.ods_record WHERE batch_id=%s AND page_no=%s)
                    SELECT count(*) FROM original FULL JOIN saved ON ordinality=row_no
                    WHERE value IS DISTINCT FROM raw_payload""",
                    (raw.decode("utf8"), list(page.path), bid, no)).fetchone()[0]
                if mismatch:
                    invalid_bytes += 1
    declared = db.execute("""SELECT sum(b.page_count) FROM v6.sys_release_day r
                       JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
                       WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s""",
                          (ctx["release_id"], ctx["store_id"], ctx["scope_id"])).fetchone()[0]
    checks = [gate("pages", set(seen) == set(expected) and pages == declared and failures == 0,
                   observed=pages, declared=int(declared or 0), invalid=failures, absent_batches=len(set(expected)-set(seen)))]
    checks.append(gate("original_sha256", invalid_bytes == 0 and pages == declared and bool(pages),
                       inspected=pages, mismatches=invalid_bytes) if deep else pending("original_sha256", "requires_deep"))
    return checks


def _typed(db, ctx, deep):
    through = ctx["closed_through"]
    if not through:
        return [gate("raw_to_typed", False, reason="no_closed_day")]
    start = ctx["first"] if deep else through
    # Provider ratios at original child/day grain may contain sentinels. Test exact preservation,
    # including NULL. No recomputation at this grain, and no rounding tolerance.
    required = (*ADDITIVE, *RATIOS)
    # Optional fields may be absent. A typed value without a source value is a mismatch.
    measures = PRODUCT_FIELDS if deep else {k:PRODUCT_FIELDS[k] for k in DAILY_FIELDS}
    spec = ",".join(f"{field} text" for field in measures)
    diff = " OR ".join(f"d.{column} IS DISTINCT FROM nullif(v.{key},'')::numeric"
                       for key,column in measures.items())
    missing = " OR ".join(f"NOT (o.raw_payload ? '{k}')" for k in required)
    identity = """
          OR d.source_scope IS DISTINCT FROM 'asin'
          OR o.raw_payload->>'currency_code' IS DISTINCT FROM d.currency_code
          OR jsonb_array_length(o.raw_payload->'sids') IS DISTINCT FROM 1
          OR o.raw_payload#>>'{sids,0}' IS DISTINCT FROM d.sid::text
          OR jsonb_array_length(o.raw_payload->'asins') IS DISTINCT FROM 1
          OR o.raw_payload#>>'{asins,0,sid}' IS DISTINCT FROM d.sid::text
          OR d.parent_asin IS DISTINCT FROM (
              SELECT CASE WHEN count(DISTINCT p->>'parent_asin')=1 THEN min(p->>'parent_asin') END
              FROM jsonb_array_elements(nullif(o.raw_payload->'parent_asins','null'::jsonb)) p
              WHERE p->>'parent_asin' NOT IN ('','-'))
          OR EXISTS (SELECT FROM jsonb_array_elements(nullif(o.raw_payload->'parent_asins','null'::jsonb)) p
                     WHERE p->>'sid' IS DISTINCT FROM d.sid::text)
          OR d.seller_skus IS DISTINCT FROM ARRAY(
              SELECT DISTINCT s->>'seller_sku'
              FROM jsonb_array_elements(nullif(o.raw_payload->'price_list','null'::jsonb)) s
              WHERE coalesce(s->>'seller_sku','')<>'' ORDER BY 1)
          OR EXISTS (SELECT FROM jsonb_array_elements(nullif(o.raw_payload->'price_list','null'::jsonb)) s
                     WHERE s ? 'sid' AND s->>'sid' IS DISTINCT FROM d.sid::text)
        """ if deep else ""
    zero = " OR ".join(f"nullif(v.{k},'')::numeric IS DISTINCT FROM 0" for k in ADDITIVE)
    row = db.execute(f"""
        WITH expected AS (
            SELECT r.batch_id,r.report_date,o.row_no,o.page_no,
                   o.raw_payload#>>'{{asins,0,asin}}' AS child,o.raw_payload
            FROM v6.sys_release_day r JOIN v6.ods_record o USING(batch_id)
            WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s AND r.report_date BETWEEN %s AND %s),
        typed AS (
            SELECT d.* FROM v6.sys_release_day r JOIN v6.dwd_product_performance_daily d
            USING(store_id,scope_id,batch_id,report_date)
            WHERE r.release_id=%s AND r.store_id=%s AND r.scope_id=%s AND r.report_date BETWEEN %s AND %s)
        SELECT count(*) FILTER (WHERE o.child<>'-'),count(*) FILTER (WHERE o.child='-'),
               count(*) FILTER (WHERE d.child_asin IS NOT NULL),count(DISTINCT (d.report_date,d.child_asin))
                        FILTER (WHERE d.child_asin IS NOT NULL),
               count(*) FILTER (WHERE o.child IS NULL OR ({missing}) OR
                    (o.child='-' AND (d.child_asin IS NOT NULL OR {zero})) OR
                    (o.child<>'-' AND (d.child_asin IS DISTINCT FROM o.child OR d.sid<>%s OR
                        NOT {product_payload_matches()} OR d.currency_code<>'USD' OR {diff} {identity}))),
               count(*) FILTER (WHERE d.parent_asin IS NULL AND d.child_asin IS NOT NULL),
               count(*) FILTER (WHERE cardinality(d.seller_skus)>1)
        FROM expected o FULL JOIN typed d USING(batch_id,report_date,page_no,row_no)
        LEFT JOIN LATERAL jsonb_to_record(o.raw_payload) AS v({spec}) ON true""",
        (ctx["release_id"], ctx["store_id"], ctx["scope_id"], start, ctx["last"]) * 2 + (ctx["sid"],)).fetchone()
    expected, placeholders, actual, unique, invalid, unresolved, multi = row
    return [gate("raw_to_typed", expected == actual == unique and actual > 0 and not invalid,
                 first=str(start), last=str(ctx["last"]), effective=expected, typed=actual,
                 distinct_child_days=unique, invalid=invalid, placeholders=placeholders,
                 unassigned=unresolved, multi_sku=multi, measures=len(measures), full_history=deep,
                 identity_checked=deep, required_measures=len(required))]


def _totals_ok(values):
    if not isinstance(values, dict) or not set((*ADDITIVE, *RATIOS)) <= values.keys():
        return False
    try:
        with localcontext() as prec:
            prec.prec = 60
            for key, (a, b) in RATIOS.items():
                x, y = Decimal(values[a]), Decimal(values[b])
                if values[key] != display(key, x / y if y > 0 else None):
                    return False
        return all(Decimal(values[k]).is_finite() for k in ADDITIVE)
    except (TypeError, ValueError, ArithmeticError):
        return False


def _proof_matches(ctx, first, last, kind, inputs, result):
    if (result.get("difference_count") != 0 or result.get("differences") != []
            or result.get("rows", 0) < 1 or not _totals_ok(result.get("control_totals"))):
        return False
    fields = set(result.get("fields", []))
    if kind == "period_v1":
        selected = {str(d): ctx["batches"].get(d) for d in days(first, last)}
        return (inputs.get("stage") in (None, ctx["stage"])
                and first < last and set(ADDITIVE) <= fields and None not in selected.values()
                and result.get("days") == len(selected) and inputs.get("daily") == selected
                and result.get("daily_totals") == result["control_totals"]
                and inputs.get("reference") not in set(selected.values()) | {None})
    if kind == "daily_recheck_v1":
        pair = {inputs.get("left"), inputs.get("right")}
        return (first == last and daily_result_fields_valid(result,allow_legacy=True,require_original=True)
                and len(pair) == 2
                and None not in pair and ctx["batches"].get(first) in pair)
    return False


def _proofs(db, ctx):
    closed = ctx["closed_through"]
    if not closed:
        return [gate("exact_controls", False, reason="no_closed_day")]
    records = db.execute("""
        SELECT c.first_day,c.last_day,c.kind,c.inputs,c.outcome,c.results,
               (SELECT CASE WHEN min(b.received_rows)=max(b.received_rows) THEN count(*) ELSE 0 END
                FROM v6.sys_batch b WHERE
                   b.batch_id=ANY(CASE WHEN c.kind='period_v1' THEN ARRAY[c.inputs->>'reference']
                              ELSE ARRAY[c.inputs->>'left',c.inputs->>'right'] END)
                   AND b.store_id=c.store_id AND b.scope_id=c.scope_id AND b.sid=%s AND b.endpoint=%s
                   AND b.first_day=c.first_day AND b.last_day=c.last_day AND b.currency='USD'
                   AND b.state='checked' AND b.source_kind='response' AND b.issues->'blocking'='[]'::jsonb
                   AND b.received_rows>0 AND b.received_rows=b.expected_rows
                   AND b.page_count>0 AND b.received_at<=b.verified_at AND b.verified_at<=c.checked_at
                   AND b.received_at>=((c.last_day+1)::timestamp AT TIME ZONE 'America/Los_Angeles')
                   AND (c.kind='period_v1' OR NOT (c.results ? 'comparison_version')
                        OR (c.results->'rows'=to_jsonb(b.received_rows) AND c.results->'placeholder_rows'='{"left":0,"right":0}'::jsonb)
                        OR (b.received_rows>1 AND c.results->'rows'=to_jsonb(b.received_rows-1)
                            AND c.results->'placeholder_rows'='{"left":1,"right":1}'::jsonb)))
        FROM v6.sys_reconciliation c
        WHERE c.store_id=%s AND c.scope_id=%s AND c.kind IN ('daily_recheck_v1','period_v1')
          AND (c.kind<>'period_v1' OR c.inputs->>'stage' IS NULL OR c.inputs->>'stage'=%s)
          AND c.checked_at<=%s AND c.first_day>=%s AND c.last_day<=%s
        ORDER BY c.checked_at DESC,c.check_id DESC""",
        (ctx["sid"], PERFORMANCE, ctx["store_id"], ctx["scope_id"], ctx["stage"], ctx["published"], ctx["first"], closed))
    decisions = {}
    for first, last, kind, inputs, outcome, result, count in records:
        if not ctx["first"] <= first <= last <= closed:
            continue
        if kind == "period_v1":
            # Skip foreign controls before selecting the latest outcome. They
            # must neither certify this stage nor mask a same-stage failure.
            if inputs.get("stage") not in (None, ctx["stage"]):
                continue
            if inputs.get("daily") != {str(d): ctx["batches"][d] for d in days(first, last)}:
                continue
        elif ctx["batches"][first] not in (inputs.get("left"), inputs.get("right")):
            continue
        # An unrelated old check or later revision is not a proof for this release.
        key = (first, last, kind)
        if key not in decisions:
            decisions[key] = (outcome == "matched" and count == (1 if kind == "period_v1" else 2)
                              and _proof_matches(ctx, first, last, kind, inputs, result))
    # A 7/30-day reference validates sums only, never the individual daily ratios.
    covered = {a for (a, b, kind), valid in decisions.items() if valid and kind=="daily_recheck_v1" and a==b}
    checks = [gate("closed_day_controls", covered == set(days(ctx["first"], closed)) and all(decisions.values()),
                   matched_days=len(covered), uncovered_days=len(set(days(ctx["first"], closed)) - covered),
                   failed_scopes=sum(not ok for ok in decisions.values()))]
    for n in (1, 7, 30):
        first = closed - (n - 1) * DAY
        key = (first, closed, "period_v1" if n > 1 else "daily_recheck_v1")
        checks.append(gate("daily_original_ratios" if n == 1 else f"period_{n}d",
                           decisions.get(key) is True, first=str(first), last=str(closed),
                           exact_inputs_found=key in decisions))
    return checks


def _activity(day, rows):
    start, end = bounds(day)
    expected = int((end - start).total_seconds() / 3600)
    slots, closes, eligible = set(), 0, defaultdict(set)
    captures = []
    for phase, report, slot, observed, published in rows:
        if not slot <= observed <= published:
            continue
        if phase == "intraday" and report == day and start <= observed < end and published < end:
            slots.add(int((observed - start).total_seconds() // 3600))
            captures.append(observed)
        elif phase == "close" and report == day and slot == end:
            closes += 1
        elif phase in ("rolling14", "rolling60") and start <= slot < end and published < end:
            eligible[phase].add((day - report).days)
    stamps = [start, *sorted(captures), end]
    gap = max((b - a).total_seconds() for a, b in zip(stamps, stamps[1:]))
    checks = [gate("observed_pacific_day", len(slots) == expected and closes == 1,
                   day=str(day), expected_hours=expected, observed_hours=len(slots), first_closes=closes,
                   observations=len(captures), longest_gap_seconds=int(gap))]
    for name, ages in (("rolling14", range(2, 15)), ("rolling60", range(15, 61))):
        missing = set(ages) - eligible[name]
        checks.append(gate(name, not missing, service_day=str(day), expected=len(ages), missing=len(missing)))
    return checks


def _observations(db, ctx, now):
    day = now.astimezone(PT).date() - DAY
    first, last = bounds(day)
    rows = db.execute("""
        SELECT q.phase,q.report_date,q.slot,b.received_at,r.published_at
        FROM v6.sys_capture_checkpoint q
        JOIN v6.sys_release_proof p ON p.task_key=q.task_key AND p.reason=q.phase
        JOIN v6.sys_release r ON r.release_id=p.release_id AND r.store_id=q.store_id AND r.scope_id=q.scope_id
        JOIN v6.sys_release_day d ON d.release_id=r.release_id AND d.report_date=q.report_date
                                 AND d.batch_id=q.last_batch
        JOIN v6.sys_batch b ON b.batch_id=q.last_batch AND b.store_id=q.store_id AND b.scope_id=q.scope_id
        WHERE q.store_id=%s AND q.scope_id=%s AND q.endpoint=%s AND q.status='checked'
          AND b.state='checked' AND b.source_kind='response' AND p.stage=%s
          AND r.release_id<=%s AND q.slot BETWEEN %s AND %s AND b.verified_at<=r.published_at""",
        (ctx["store_id"], ctx["scope_id"], PERFORMANCE, ctx["stage"], ctx["release_id"], first, last))
    return _activity(day, rows)


def _ad_rolls(db, ctx, now):
    day = now.astimezone(PT).date() - DAY
    start, end = bounds(day)
    # Same date, variant, and profile. Empty means the job completed, not that fields were observed.
    expected = {("spProductAdReports", ""), ("campaignPlacementReports", ""),
                ("queryWordReports", "keyword"), ("queryWordReports", "target"), ("sdAdGroupReports", "")}
    paths = ["/pb/openapi/newad/" + k for k in sorted({k for k, _ in expected})]
    rows = db.execute("""SELECT b.endpoint,coalesce(b.scope#>>'{filters,target_type}',''),
               b.scope->>'profile_id',q.report_date,b.state,q.phase
        FROM v6.sys_capture_checkpoint q JOIN v6.sys_batch b ON b.batch_id=q.last_batch
          AND b.store_id=q.store_id AND b.scope_id=q.scope_id AND b.endpoint=q.endpoint
          AND b.first_day=q.report_date AND b.last_day=q.report_date
        WHERE q.store_id=%s AND b.sid=%s AND q.endpoint=ANY(%s::text[])
          AND q.phase IN ('rolling14','rolling60') AND q.status='captured'
          AND q.slot>=%s AND q.slot<%s AND q.completed_at<%s
          AND b.received_at>=q.slot AND b.verified_at<=q.completed_at AND b.state IN ('captured','empty')
          AND b.source_kind='response' AND b.issues->'blocking'='[]'::jsonb
          AND b.expected_rows=b.received_rows""", (ctx["store_id"], ctx["sid"], paths, start, end, end))
    profiles = set(db.execute("SELECT profile_ids FROM v6.dim_stores WHERE store_id=%s",
                              (ctx["store_id"],)).fetchone()[0])
    actual, nonempty = set(), set()
    for path, variant, profile, requested, state, phase in rows:
        age = (day - requested).days
        if profile and ((phase == "rolling14" and 2 <= age <= 14) or (phase == "rolling60" and 15 <= age <= 60)):
            key = (profile, path.rsplit("/", 1)[-1], variant, age)
            actual.add(key)
            if state == "captured":
                nonempty.add(key)
    targets = {(profile, path, variant, age) for profile in profiles for path, variant in expected
               for age in range(2, 61)}
    return [gate("advertising_rechecks", bool(targets) and targets <= actual,
                 registered_profiles=len(profiles), expected=len(targets), matched=len(actual & targets),
                 nonempty_scopes=len(nonempty & targets), empty_only_scopes=len((actual - nonempty) & targets),
                 unregistered_or_unexpected=len(actual - targets))]


def _queue(db, ctx):
    store = ctx["store_id"]
    active, due, stale, failed, retry = db.execute("""
        SELECT count(*) FILTER(WHERE status='running' AND lease_until>transaction_timestamp()),
               count(*) FILTER(WHERE status='pending' AND not_before<=transaction_timestamp()),
               count(*) FILTER(WHERE status='running' AND (lease_until IS NULL OR lease_until<=transaction_timestamp())),
               count(*) FILTER(WHERE status='failed' AND coalesce(last_error,'') NOT IN ('superseded','day_closed')),
               count(*) FILTER(WHERE status='retry')
        FROM v6.sys_capture_checkpoint WHERE store_id=%s AND scope_id IS NOT NULL""", (store,)).fetchone()
    paused, cooling = db.execute("""SELECT count(*) FILTER(WHERE paused),
                  count(*) FILTER(WHERE not_before>transaction_timestamp())
                FROM v6.sys_capture_gate WHERE store_id=%s""", (store,)).fetchone()
    pages = db.execute("SELECT count(*) FROM v6.sys_product_inflight WHERE store_id=%s", (store,)).fetchone()[0]
    return [gate("queue_quiescent", not any((active, due, stale, retry, paused, cooling)),
                 running=active, due=due, expired_leases=stale, retries=retry, failed_records=failed,
                 paused_endpoints=paused, cooling_endpoints=cooling, staged_pages=pages),
            gate("queue_exceptions", not (failed or pages), historical_failures=failed, staged_pages=pages)]


def _advertising(db, ctx):
    # UI and readiness use exactly the same receipt gate, including rejected versions,
    # page headers, store binding and both timestamps. Bulk projections stay separate.
    from v6_interface_coverage import inventory
    from v6_ad_field_census import attach
    data=inventory(db,ctx)
    attach(db,ctx,data)
    items=data["items"]
    observed={r["id"] for r in items if r["status"]=="observed"}
    empty={r["id"] for r in items if r["status"]=="empty"}
    rejected={r["id"] for r in items if r["partial"] or r["quarantined"] or r["invalid"] or r["extracted"]}
    missing=set(range(1,67))-observed
    catalogue={r["id"] for r in items if r["catalog_only"]}
    checks=[gate("ad_contract",data["contract_complete"] and len(items)==66,expected=66,
                 verified=data["contract_verified_count"]),
            gate("ad_receipt_evidence", not missing, direct_nonempty=len(observed),
                 empty_only=len(empty), missing_or_unproven=len(missing-empty),
                 incomplete_or_extracted_sources=len(rejected), unproven_ids=sorted(missing),
                 catalog_only_ids=sorted(catalogue), empty_only_ids=sorted(empty),
                 separate_bulk_required=True)]
    if not data["field_inventory_available"]:
        return checks+[pending("ad_field_readback","field_inventory_not_installed")]
    direct=[r["field_evidence"] for r in items if r["observed"]]
    sealed=[r["shard_evidence"] for r in items if r.get("shard_evidence",{}).get("batches")]
    samples=direct+sealed
    checks.append(gate("ad_field_readback",bool(direct) and all(p["state"]=="checked" for p in samples),
                  reviewed_native_rows=sum(p["reviewed_rows"] for p in direct),
                  reviewed_sealed_rows=sum(p["reviewed_rows"] for p in sealed),
                  pending_batches=sum(p["batches"]-p["reviewed_batches"] for p in samples)))
    unknown=sum(p["extra_paths"] for p in samples)
    drift=sum(p["counts"]["type_review"] for p in samples)
    checks.append(gate("ad_field_review",bool(samples) and not (unknown or drift),
                  unexpected_paths=unknown,type_reviews=drift))
    return checks


def _bulk(db, ctx):
    if not db.execute("SELECT to_regclass('v6.negative_coverage') IS NOT NULL").fetchone()[0]:
        return [pending("bulk_negative", "coverage_view_missing")]
    profiles = db.execute("SELECT profile_ids FROM v6.dim_stores WHERE store_id=%s AND sid=%s",
                          (ctx["store_id"], ctx["sid"])).fetchone()[0]
    rows = db.execute("""SELECT profile_id,target_type,count(*),count(*) FILTER(WHERE state='checked'),
                      count(*) FILTER(WHERE state='checked' AND campaign_id IS NULL)
                      FROM v6.negative_coverage WHERE store_id=%s AND sid=%s AND profile_id=ANY(%s::text[])
                        AND received_at<=%s AND verified_at<=%s GROUP BY profile_id,target_type""",
                      (ctx["store_id"], ctx["sid"], list(profiles), ctx["published"], ctx["published"])).fetchall()
    full = {(profile, kind) for profile, kind, _, _, all_store in rows if all_store}
    required = {(profile, kind) for profile in profiles for kind in ("keyword", "target")}
    return [gate("bulk_negative", bool(required) and full == required, verified_batches=sum(r[3] for r in rows),
                 empty_batches=sum(r[2] - r[3] for r in rows), full_store_variants=len(full),
                 expected_variants=len(required), shard_reconciliation_required=bool(required - full))]


def _legacy_id(db, ctx, batch):
    rows = db.execute("""SELECT batch_id FROM v6.legacy_batch WHERE store_id=%s AND sid=%s
                      AND mapping_version=%s AND (%s::text IS NULL OR batch_id=%s)
                      ORDER BY verified_at DESC,batch_id LIMIT 2""",
                      (ctx["store_id"], ctx["sid"], v6_legacy.VERSION, batch, batch)).fetchall()
    if not rows:
        raise InvalidEvidence("legacy_batch_mismatch" if batch else "missing_legacy_batch")
    if not batch and len(rows) > 1:
        raise InvalidEvidence("ambiguous_legacy_batch")
    return rows[0][0]


def _legacy(db, ctx, batch):
    from w6_history import signed_exception
    rows = db.execute("""
        SELECT s.origin,s.disposition,s.row_count,s.loaded_count,s.rejected_count,s.excluded_count,
               s.first_day,s.last_day,q.errors,q.other_store,coalesce((s.descriptor->>'expected_rows')::bigint,
                                                                      s.row_count)
        FROM v6.legacy_manifest m JOIN v6.legacy_source s USING(source_id,store_id,origin)
        CROSS JOIN LATERAL (SELECT count(*) AS errors,count(*) FILTER(WHERE reason='store_mismatch') AS other_store
                            FROM v6.legacy_quarantine q WHERE q.source_id=s.source_id) q
        WHERE m.batch_id=%s AND m.store_id=%s""", (batch, ctx["store_id"])).fetchall()
    required = {f"{path}#{table}" for path, tables in v6_legacy.SQLITE.items() for table in tables}
    required.update(f"public.{table}" for table in v6_legacy.PG_WAREHOUSE)
    required.update(v6_legacy.JSON_PATHS)
    states, origins = Counter(r[1] for r in rows), {r[0] for r in rows}
    unexplained = other_rejected = input_rows = loaded = rejected = excluded = 0
    span = None
    for origin, state, n, actual, refused, skipped, start, end, errors, foreign, expected in rows:
        if origin == "annual-evidence/operations.sqlite#daily" and start and end:
            span = (start, end)
        input_rows += n
        loaded += actual
        rejected += refused
        excluded += skipped
        unexplained += int(n != actual + refused + skipped or n != expected or refused != errors
                           or skipped and state != "excluded_sessions")
        if origin != "search-terms/search-terms.sqlite3#search_term_daily":
            other_rejected += refused
        else:
            other_rejected += refused - foreign
    clean = not states["partial"] and not rejected and not excluded
    signed = states["partial"] == 1 and rejected == 7 and excluded == 1 and signed_exception(db, ctx, batch)
    checks = [
        gate("legacy_inventory", bool(rows) and required <= origins and not states["missing"]
             and not states["unsupported"], sources=len(rows), required_absent=len(required - origins),
             missing=states["missing"], unsupported=states["unsupported"], uninitialized=states["uninitialized"]),
        gate("legacy_accounting", bool(rows) and not unexplained and not other_rejected and (clean or signed),
             reported=input_rows, loaded=loaded, quarantined=rejected, excluded=excluded,
             unbalanced_sources=unexplained, partial_sources=states["partial"],
             foreign_search_rows=rejected - other_rejected, other_rejections=other_rejected, signed_m1=signed)]
    return checks, span


def _legacy_deep(db, ctx, batch):
    result = v6_legacy.verify(db, batch, ctx["store_id"], ctx["sid"])
    archive = v6_legacy.archive_links(db, batch, ctx["store_id"])
    return [gate("legacy_digests", bool(result["source_count"]), sources=result["source_count"]),
            gate("legacy_archives", archive["expected"] == archive["matched"] > 0,
                 expected=archive["expected"], verified=archive["matched"])]


_ROLE_RISKS = (
    "privileged_attributes", "powerful_membership", "owns_business_objects",
    "can_create", "can_modify_business_data", "can_read_credentials", "can_delegate",
)
_ROLE_QUERY = """
    WITH backend AS (
        SELECT usesysid FROM pg_stat_activity WHERE pid=pg_backend_pid()
    ), principals AS (
        SELECT oid FROM pg_roles WHERE rolname IN (session_user,current_user)
           OR oid=(SELECT usesysid FROM backend)
    ), selectable AS MATERIALIZED (
        -- A LOGIN with NOINHERIT can still switch to a role granted WITH SET.
        SELECT r.oid FROM pg_roles r WHERE EXISTS (
            SELECT FROM principals p WHERE r.oid=p.oid OR pg_has_role(p.oid,r.oid,'SET'))
    ), effective AS MATERIALIZED (
        -- A selectable role can in turn inherit privileges from another role.
        SELECT r.* FROM pg_roles r WHERE EXISTS (
            SELECT FROM selectable s WHERE r.oid=s.oid OR pg_has_role(s.oid,r.oid,'USAGE'))
    ), business AS MATERIALIZED (
        SELECT c.oid,c.relname,c.relowner,c.relkind FROM pg_class c
        WHERE c.relnamespace='v6'::regnamespace
    )
    SELECT
        session_user=current_user AND EXISTS (
            SELECT FROM pg_roles r JOIN backend b ON b.usesysid=r.oid
            WHERE r.rolname=session_user AND r.rolcanlogin),
        has_schema_privilege(current_user,'v6','USAGE'),
        has_database_privilege(current_database(),'TEMPORARY'),
        EXISTS (SELECT FROM effective WHERE rolsuper OR rolbypassrls OR rolcreaterole
                OR rolcreatedb OR rolreplication),
        EXISTS (SELECT FROM effective WHERE rolname IN
            ('pg_read_all_data','pg_write_all_data','pg_execute_server_program',
             'pg_read_server_files','pg_write_server_files','pg_signal_backend','pg_maintain',
             'pg_checkpoint','pg_create_subscription','pg_read_all_stats')),
        EXISTS (SELECT FROM pg_database d JOIN effective r ON d.datdba=r.oid
                WHERE d.datname=current_database())
          OR EXISTS (SELECT FROM pg_namespace n JOIN effective r ON n.nspowner=r.oid
                     WHERE n.nspname IN ('v6','public'))
          OR EXISTS (SELECT FROM business b JOIN effective r ON b.relowner=r.oid)
          OR EXISTS (SELECT FROM pg_proc p JOIN effective r ON r.oid=p.proowner
                     WHERE p.pronamespace='v6'::regnamespace)
          OR EXISTS (SELECT FROM pg_type t JOIN effective r ON r.oid=t.typowner
                     WHERE t.typnamespace='v6'::regnamespace),
        EXISTS (SELECT FROM selectable s WHERE
            has_database_privilege(s.oid,current_database(),'CREATE')
            OR EXISTS (SELECT FROM pg_namespace n WHERE n.nspname IN ('v6','public')
                       AND has_schema_privilege(s.oid,n.oid,'CREATE'))),
        EXISTS (SELECT FROM selectable s CROSS JOIN business b
            WHERE CASE WHEN b.relkind='S' THEN has_sequence_privilege(s.oid,b.oid,'USAGE,UPDATE')
                  WHEN b.relkind IN ('r','p','v','m','f') THEN
                     has_table_privilege(s.oid,b.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                     OR has_any_column_privilege(s.oid,b.oid,'INSERT,UPDATE,REFERENCES')
                  ELSE false END)
          OR EXISTS (SELECT FROM selectable s CROSS JOIN pg_proc p
                     WHERE p.pronamespace='v6'::regnamespace AND p.prosecdef
                       AND has_function_privilege(s.oid,p.oid,'EXECUTE')),
        EXISTS (SELECT FROM selectable s CROSS JOIN business b
            WHERE b.relname IN ('sys_accounts','sys_account_sessions','legacy_account','sys_model_keys')
              AND has_any_column_privilege(s.oid,b.oid,'SELECT')),
        EXISTS (SELECT FROM effective r JOIN pg_auth_members m ON m.member=r.oid WHERE m.admin_option)
          OR EXISTS (SELECT FROM selectable s CROSS JOIN business b
            WHERE CASE WHEN b.relkind IN ('r','p','v','m','f')
                  THEN has_any_column_privilege(s.oid,b.oid,'SELECT WITH GRANT OPTION')
                  ELSE false END)
"""


def _database_role(db):
    """Summarize only booleans. Never print login, role, object or member identities."""
    row = db.execute(_ROLE_QUERY).fetchone()
    if not row or len(row) != 3 + len(_ROLE_RISKS) or any(type(v) is not bool for v in row):
        return gate("database_role", False, reason="role_evidence_unavailable")
    direct, usage, temp, *risk = row
    elevated = any(risk)
    return gate("database_role", direct and usage and not elevated,
                direct_login=direct, schema_usage=usage, temporary=temp,
                elevated=elevated, **dict(zip(_ROLE_RISKS, risk)))


def _identity(db, ctx):
    market, active, authorized, profiles = db.execute("""
        SELECT marketplace='US' AND country_code='US',status=1,advertising_authorized,profile_ids
        FROM v6.dim_stores WHERE store_id=%s AND sid=%s""", (ctx["store_id"], ctx["sid"])).fetchone()
    valid_profiles = {p for p in profiles if p and re.fullmatch("[1-9][0-9]{0,30}", p)}
    return [gate("store_identity", active and market, active=active, marketplace_us=market),
            gate("advertising_authorization", authorized is True and 0 < len(valid_profiles) == len(profiles),
                 explicitly_authorized=authorized is True, registered_profiles=len(profiles),
                 invalid_or_duplicate_profiles=len(profiles) - len(valid_profiles))]


def _accounts(db, ctx, batch):
    accounts, active, admins, malformed = db.execute("""
        SELECT count(*),count(*) FILTER(WHERE active),
          count(*) FILTER(WHERE active AND role='admin' AND locked_until<=extract(epoch FROM transaction_timestamp())),
          count(*) FILTER(WHERE octet_length(salt)<>16 OR octet_length(password_hash)<>32
                         OR role NOT IN ('viewer','operator','admin'))
        FROM v6.sys_accounts""").fetchone()
    stale = db.execute("""SELECT count(*) FROM v6.sys_account_sessions s
                 LEFT JOIN v6.sys_accounts a USING(username)
                 WHERE s.expires_epoch>extract(epoch FROM transaction_timestamp()) AND a.active IS NOT TRUE""").fetchone()[0]
    seeds = db.execute("""
        SELECT count(*) FROM v6.sys_account_seed a JOIN v6.legacy_manifest m USING(batch_id,store_id,source_id)
        JOIN v6.legacy_source s USING(source_id,store_id,origin)
        WHERE a.store_id=%s AND a.batch_id=%s AND a.singleton AND s.origin='auth/accounts.sqlite3#pilot_user'
          AND s.disposition='loaded' AND s.loaded_count=a.input_count
          AND a.input_count=(SELECT count(*) FROM v6.legacy_account WHERE source_id=a.source_id)""",
        (ctx["store_id"], batch)).fetchone()[0]
    return [gate("account_seed", seeds == 1 and admins > 0 and not malformed and not stale,
                 accounts=accounts, active=active, usable_admins=admins, malformed=malformed,
                 sessions_for_disabled=stale, pinned_seed=seeds == 1)]


def _business_seeds(db, ctx, batch):
    count, term, preferences, inspections = db.execute("""
        SELECT (SELECT count(*) FROM v6.sys_profile_history WHERE store_id=%s AND source_batch=%s),
               (SELECT count(*) FROM v6.sys_term_seed WHERE store_id=%s AND legacy_batch=%s AND sid=%s),
               (SELECT count(*) FROM v6.sys_preference_revision WHERE store_id=%s AND source_batch=%s),
               (SELECT count(*) FROM v6.legacy_pilot_inspection WHERE store_id=%s AND batch_id=%s)""",
        (ctx["store_id"], batch) * 2 + (ctx["sid"],) + (ctx["store_id"], batch) * 2).fetchone()
    profile, pref, inspect = db.execute("""
        SELECT coalesce(sum(s.loaded_count) FILTER (WHERE s.origin=ANY(%s::text[])),0),
               coalesce(sum(s.loaded_count) FILTER (WHERE s.origin='public.sys_user_preferences'),0),
               coalesce(sum(s.loaded_count) FILTER (WHERE s.origin='public.sys_pilot_inspection'),0)
        FROM v6.legacy_manifest m JOIN v6.legacy_source s USING(source_id,store_id,origin)
        WHERE m.store_id=%s AND m.batch_id=%s""",
        (["asin-profiles/profiles.sqlite3#" + t for t in ("asin_profiles", "parent_categories", "cfg_business_rules")],
         ctx["store_id"], batch)).fetchone()
    return [gate("business_seeds", count == profile and term == 1 and preferences == pref and inspections == inspect,
                 profile_history=count, profile_expected=int(profile), term_receipt=term,
                 personal_preferences=preferences, preferences_expected=int(pref),
                 inspections=inspections, inspections_expected=int(inspect))]


def _capacity(db, args):
    used = db.execute("SELECT pg_database_size(current_database())").fetchone()[0]
    free = shutil.disk_usage(args.storage_path).free // MIB if args.storage_path else None
    return [gate("capacity", free is not None and free >= args.min_free_mib
                 and (not args.max_db_mib or used < args.max_db_mib * MIB),
                 database_mib=(used + MIB - 1) // MIB, max_database_mib=args.max_db_mib,
                 free_mib=free, minimum_free_mib=args.min_free_mib)]


def _output(checks, now, ctx):
    statuses = Counter(c["status"] for c in checks)
    manual = [pending(item, "external_signoff_required") for item in EXTERNAL]
    return dict(decision="hold", technical="blocked" if statuses["blocked"] else
                "incomplete" if statuses["pending"] else "passed",
                stage=ctx["stage"], release_id=ctx.get("release_id"),
                checked_at=now.astimezone(PT).isoformat(timespec="seconds"),
                technical_counts=dict(statuses), checks=checks, external=manual)


def inspect(db, args):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute(f"SET LOCAL statement_timeout = '{int(args.timeout)}s'")
        now, locked = db.execute("SELECT transaction_timestamp(),current_setting('transaction_read_only')").fetchone()
        if locked != "on":
            raise InvalidEvidence("read_only_required")
        ctx = v6_context.binding(db)
        checks = []
        span = batch = None
        try:
            with db.transaction():
                batch = _legacy_id(db, ctx, args.legacy_batch)
                inventory, span = _legacy(db, ctx, batch)
                checks.extend(inventory)
        except Exception as exc:
            checks.append(gate("legacy_inventory", False, reason=_safe_error(exc)))
        probes = [
            ("store_identity", lambda: _identity(db, ctx)),
            ("database_role", lambda: [_database_role(db)]),
            ("database_capacity", lambda: _capacity(db, args)),
            ("queue", lambda: _queue(db, ctx)),
            ("advertising_rechecks", lambda: _ad_rolls(db, ctx, now)),
            ("account_seed", lambda: _accounts(db, ctx, batch)),
            ("business_seeds", lambda: _business_seeds(db, ctx, batch)),
        ]
        if batch and args.deep:
            probes.append(("legacy_digests", lambda: _legacy_deep(db, ctx, batch)))
        else:
            checks.append(pending("legacy_digests", "requires_deep_and_pinned_batch"))
        try:
            with db.transaction():
                ctx = v6_context.current(db)
                v6_read._release(db, ctx["store_id"], ctx["scope_id"], ctx["release_id"],
                                 ctx["first"], ctx["last"], ctx["stage"])
                checks.append(gate("published_manifest", True, days=len(ctx["batches"])))
                checks.extend(_calendar(ctx, now, span))
                probes.extend([
                    ("source_receipts", lambda: _quality(db, ctx, now, args.max_age_seconds)),
                    ("pages", lambda: _pages(db, ctx, args.deep)),
                    ("raw_to_typed", lambda: _typed(db, ctx, args.deep)),
                    ("exact_controls", lambda: _proofs(db, ctx)),
                    ("observations", lambda: _observations(db, ctx, now)),
                    ("ad_contract", lambda: _advertising(db, ctx)),
                    ("bulk_negative", lambda: _bulk(db, ctx)),
                ])
        except Exception as exc:
            checks.append(gate("published_manifest", False, reason=_safe_error(exc)))
            for key in ("closed_calendar", "exact_controls", "pages", "raw_to_typed", "observations", "advertising"):
                checks.append(pending(key, "no_valid_release"))
        for name, op in probes:
            checks.extend(_inspect(db, name, op))
    return _output(checks, now, ctx)


class _SafeArguments(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes the offending input. CLI mistakes can include private parameters.
        raise ValueError("invalid_readiness_options")


def main(argv=None):
    parser = _SafeArguments(description=__doc__, allow_abbrev=False)
    parser.add_argument("--legacy-batch")
    parser.add_argument("--storage-path")
    parser.add_argument("--min-free-mib", type=int, default=2800)
    parser.add_argument("--max-db-mib", type=int)
    parser.add_argument("--max-age-seconds", type=int, default=3600)
    parser.add_argument("--deep", action="store_true")
    parser.add_argument("--timeout", type=int, default=120)
    try:
        args = parser.parse_args(argv)
    except ValueError:
        print(canonical({"decision": "hold", "reason": "invalid_readiness_options"}))
        return 1
    if ((args.legacy_batch is not None and not re.fullmatch("[a-f0-9]{64}", args.legacy_batch))
            or not 1 <= args.timeout <= 3600 or not 1 <= args.max_age_seconds <= 86400
            or args.min_free_mib < 1 or args.max_db_mib is not None and args.max_db_mib < 1):
        print(canonical({"decision": "hold", "reason": "invalid_readiness_options"}))
        return 1
    try:
        with connect() as db:
            report = inspect(db, args)
        print(canonical(report))
        return 2
    except Exception as exc:
        print(canonical({"decision": "hold", "reason": _safe_error(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
