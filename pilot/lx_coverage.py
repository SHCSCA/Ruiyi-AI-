"""Read-only, redacted advertising evidence matrix. No source API calls or raw body reads."""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re

from lx_collect_routes import (ATTRIBUTION, AUDIENCES, CURSOR, HOURS, Job, OPERATIONS, PATHS,
                               SETTINGS, TARGETED)
import lx_contract
from lx_contract import VERSION, load_contract, strict_loads
from v6_store import (CONTRACT, PT, canonical, connect, digest, instant, query_filters, scope_of)

BY_PATH = {path: i for i, path in PATHS.items()}
OBJECT_FIELDS = {**dict.fromkeys((*HOURS, *AUDIENCES), "campaign_ids"),
                 39: "dsp_advertiser_id", 40: "sku", 41: "profile_id",
                 44: "country", 45: "asin", 46: "asin", 66: "country"}
CONFIG = SETTINGS | {38}
MISSING = {"catalog_only", "department_scope_required", "dsp_advertiser_required",
           "msku_required", "asin_required", "country_required", "profile_required",
           "missing_sp_campaign_scope", "missing_sb_campaign_scope", "missing_sd_campaign_scope"}
SUPPORTED = (VERSION, lx_contract.V2_VERSION, lx_contract.V3_VERSION)
READ_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError, OverflowError)


def variants(i):
    if i == 1:
        return tuple(f"{channel}/{op}" for channel in ("sp", "sb", "sd")
                     for op in OPERATIONS if op != "portfolios" or channel == "sp")
    if i in TARGETED:
        return ("keyword", "target")
    if i == 40:
        return ("hourly", "weekly")
    return ("default",)


def variant(i, q):
    if i == 1:
        value = f"{q.get('sponsored_type')}/{q.get('operate_type')}"
        return value if q.get("log_source") == "all" and value in variants(i) else None
    if i in TARGETED or i == 40:
        value = q.get("group_type" if i == 40 else "target_type")
        return value if value in variants(i) else None
    if i == 14 and (q.get("sponsored_type"), q.get("target_type")) != ("ALL", "ALL"):
        return None
    if i == 56 and (q.get("ads_type"), q.get("targeting_type")) != ("ALL", "ALL"):
        return None
    if i == 29 and q.get("agg_dimension") != "all_ad_target_placement":
        return None
    if i == 44 and q.get("report_period") != "DAY":
        return None
    return "default"


def classify(reason):
    # Keep only public numeric codes and fixed categories, never upstream messages.
    code = str(reason)
    if code in {"http_401", "http_403", "permission_denied", "unauthorized"}:
        return "auth_or_permission"
    if code in {"http_400", "http_422", "invalid_parameter", "ValueError"}:
        return "request_or_parameter"
    if code in {"http_429", "rate_limit", "provider_3001008"}:
        return "rate_limit"
    if code in {"transient_request", "throttled_or_interrupted"}:
        return "interrupted"
    if code in {"unexpected_credentials", "invalid_cursor", "missing_identity", "duplicate_identity",
                "missing_cursor", "repeated_page", "total_drift", "rule_date_unverified",
                "profile_mismatch", "operation_scope_mismatch", "missing_or_extra_rows"}:
        return code
    if re.fullmatch(r"provider_-?[0-9]{1,8}|http_[0-9]{3}", code):
        return "rejected_" + code
    return "unclassified_failure"


def timestamp(value):
    return instant(value).astimezone(timezone.utc) if value else None


def day(value):
    return date.fromisoformat(str(value)) if value else None


def as_pt(stamp):
    return stamp.astimezone(PT).isoformat(timespec="seconds") if stamp else None


def age(stamp, now, hours):
    if stamp is None:
        return {"time_pt": None, "age_seconds": None, "freshness": "unknown"}
    seconds = (now - stamp).total_seconds()
    state = "future" if seconds < 0 else "stale" if seconds > hours * 3600 else "within_limit"
    return {"time_pt": as_pt(stamp), "age_seconds": math.floor(seconds), "freshness": state}


def interval(i, scope, q, observed):
    if i in CONFIG:
        d = observed.astimezone(PT).date() if observed else None
        return d, d
    start = q.get("start_date") or q.get("startDate") or q.get("report_date") or q.get("data_start_time")
    start = day(start or scope.get("report_date"))
    end = day(q.get("end_date") or q.get("endDate")) or start
    if start and (start > end or scope.get("report_date") and start != day(scope["report_date"])):
        raise ValueError("date_scope")
    return start, end


@dataclass
class Evidence:
    endpoint: int
    first: date | None
    last: date | None
    filters: dict
    profile: str | None
    observed: datetime | None
    updated: datetime | None
    pages: int
    records: int
    state: str
    batch: str | None
    issues: set[str]
    candidate_ids: dict[str, str] | None = None
    version: str | None = None

    def objects(self):
        key = OBJECT_FIELDS.get(self.endpoint)
        if not key:
            return set()
        value = self.filters.get(key)
        values = value if isinstance(value, list) else [value]
        return {(self.profile, str(v)) for v in values if type(v) in (int, str) and str(v).strip()}


def batch_id(store, endpoint, pages, version=CONTRACT):
    # Reproduce v6_store.ingest's identity without opening the underlying body.
    p = pages[0]
    scope = scope_of(endpoint, p["request"])
    if p.get("profile_id") is not None:
        scope["profile_id"] = str(p["profile_id"])
    keys = [[x["request"], instant(x["observed"]).isoformat(), x["sha256"], x.get("total"),
             x.get("capture_state")] for x in pages]
    return digest(canonical([store, endpoint, digest(canonical(scope)), version, keys]))


def validate_pages(i, pages, manifest, q, issues):
    count = 0
    expected = pages[-1].get("total") if pages else None
    cursors = set()
    for number, p in enumerate(pages, 1):
        request = p.get("request", {})
        n = p.get("records", p.get("sample"))
        if type(n) is not int or n < 0:
            raise ValueError("row_count")
        if (p.get("page") != number or p.get("index", number - 1) != number - 1
                or request.get("page", number) != number
                or request.get("offset", number - 1 if i == 38 else count) != (number - 1 if i == 38 else count)):
            issues.add("page_gap")
        if i in CURSOR or i == 2:
            cursor = request.get("cursor_sha256")
            if bool(cursor) != (number > 1) or cursor and cursor in cursors:
                issues.add("cursor_gap")
            cursors.add(cursor)
        count += n
        if p.get("records_through_page", count) != count:
            issues.add("row_count")
        if i == 2:
            if p.get("page_total") != n:
                issues.add("page_total")
        elif expected != p.get("total"):
            issues.add("total_drift")
        if (query_filters(request) != q or p.get("endpoint") != PATHS[i]
                or p.get("scope_key") != pages[0].get("scope_key")
                or p.get("scope") != pages[0].get("scope")
                or p.get("endpoint_id", i) != i):
            issues.add("mixed_scope")
        if p.get("contract_version") not in SUPPORTED:
            issues.add("contract_unverified")
        if not p.get("observed") or not re.fullmatch("[a-f0-9]{64}", str(p.get("sha256"))):
            issues.add("missing_evidence")
        if (number < len(pages) and (p.get("pagination_complete") is not False or p.get("status") != "partial")):
            issues.add("page_after_end")
    if type(expected) is not int or count != expected:
        issues.add("row_count")
    state = "empty" if not count else "evidence_only" if i == 66 else "complete"
    if (not pages or pages[-1].get("pagination_complete") is not True or pages[-1].get("status") != state
            or any(x.get("capture_state", state) != state for x in pages)):
        issues.add("unfinished")
    if manifest and (manifest.get("pages") != len(pages) or manifest.get("records") != count
                     or manifest.get("total") != expected or manifest.get("pagination_complete") is not True
                     or manifest.get("status") != state):
        issues.add("manifest_mismatch")
    return count, "partial" if issues else state


def local_batch(store, sid, manifest, notices, final, markers, versions):
    issues = set(markers)
    pages = final or notices
    head = pages[0] if pages else {}
    scope = manifest.get("scope") or head.get("scope") or head
    path = scope.get("endpoint")
    i = BY_PATH.get(path)
    if i is None:
        return None
    q = scope.get("filters", query_filters(head.get("request", {})))
    if str(scope.get("sid", q.get("sid"))) != str(sid):
        return None
    if str(q.get("sid", sid)) != str(sid) or scope.get("endpoint_id", i) != i:
        issues.add("scope_mismatch")
    key = manifest.get("scope_key", head.get("scope_key"))
    if key and (digest(canonical(scope)) != key or pages and head.get("scope_key") != key):
        issues.add("scope_key_mismatch")
    if final and notices and [{k: v for k, v in p.items() if k != "capture_state"} for p in final] != notices:
        issues.add("receipt_mismatch")
    if not final:
        issues.add("no_final_receipt")
    if manifest.get("failure"):
        issues.add(classify(manifest["failure"]))
    observed = max((timestamp(p.get("observed")) for p in pages if p.get("observed")), default=None)
    updates = [timestamp(p.get("source_updated_at")) for p in pages]
    updated = min(updates) if updates and all(updates) else None
    start, end = interval(i, scope, q, observed)
    count, state = validate_pages(i, pages, manifest, q, issues)
    candidates = {v: batch_id(store, path, pages, v) for v in versions | {CONTRACT}} if not issues else {}
    batch = candidates.get(CONTRACT)
    return Evidence(i, start, end, q, scope.get("profile_id"), observed, updated,
                    len(pages), count, state, batch, issues, candidates)


def read_json(path):
    if path.is_symlink():
        raise ValueError("symlink")
    return strict_loads(path.read_bytes())


def scan_ledger(path, notes, warnings):
    if path.is_symlink():
        raise ValueError("symlink")
    with path.open("rb") as fp:
        for line in fp:
            try:
                entry = strict_loads(line)
                for key, reason in entry.get("missing", {}).items():
                    i = int(key)
                    if 1 <= i <= 66:
                        notes[i][reason if reason in MISSING else "unclassified_skip"] += 1
                i = entry.get("id")
                if type(i) is int and 1 <= i <= 66:
                    failure = entry.get("failed") or entry.get("stopped")
                    status = entry.get("status")
                    if failure:
                        notes[i][classify(failure)] += 1
                    elif status in {"complete", "partial", "empty", "evidence_only"}:
                        notes[i]["reported_" + status] += 1
                    else:
                        notes[i]["unknown_status"] += 1
            except READ_ERRORS:
                warnings["unreadable_ledger_line"] += 1


def read_folder(folder, names, store, sid, warnings, versions):
    manifest = read_json(folder / "manifest.json") if "manifest.json" in names else {}
    final = read_json(folder / "receipt.json") if "receipt.json" in names else []
    if isinstance(manifest, list):  # Legacy lists can mix several queries in one directory.
        final, manifest = final or manifest, {}
    if isinstance(final, dict):
        final = [final]
    notices = [read_json(folder / f) for f in sorted(names) if f.endswith(".receipt.json")]
    markers = set()
    if "pending.json" in names:
        markers.add("pending")
    if "invalid.json" in names:
        markers.add(classify(read_json(folder / "invalid.json").get("reason")))
        if not (manifest or final or notices):
            warnings["unbound_invalid_marker"] += 1
    if not manifest.get("scope") and not notices:
        groups = defaultdict(list)
        for p in final:
            if p.get("endpoint") in BY_PATH:
                groups[canonical([p["endpoint"], p.get("scope_key"), query_filters(p["request"])])].append(p)
        for group in groups.values():
            yield local_batch(store, sid, manifest, [], group, markers, versions)
    else:
        yield local_batch(store, sid, manifest, notices, final, markers, versions)


def scan(roots, store, sid, versions=frozenset()):
    warnings, notes, seen, evidence = Counter(), defaultdict(Counter), set(), []
    for root in roots:
        root = Path(root)
        if not root.is_dir() or root.is_symlink():
            raise ValueError("invalid_archive_root")
        for directory, dirs, files in os.walk(root.resolve(), onerror=lambda _: warnings.update(["unreadable_dir"])):
            folder = Path(directory)
            dirs[:] = sorted(d for d in dirs if not (folder / d).is_symlink()
                             and (folder / d).resolve().parent == folder)
            if folder in seen:
                dirs.clear()
                continue
            seen.add(folder)
            names = set(files)
            if "ledger.jsonl" in names:
                try:
                    scan_ledger(folder / "ledger.jsonl", notes, warnings)
                except READ_ERRORS:
                    warnings["unreadable_ledger"] += 1
            if not names.intersection({"manifest.json", "receipt.json", "invalid.json"}) and not any(
                    f.endswith(".receipt.json") for f in names):
                continue
            try:
                evidence.extend(e for e in read_folder(folder, names, store, sid, warnings, versions) if e)
            except READ_ERRORS:
                warnings["unreadable_metadata"] += 1
    return evidence, notes, warnings


def pg_snapshot(db, store, sid, start, end):
    """Return metadata only, from one database snapshot. No calls to install or ingest."""
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        contracts = db.execute("""
            SELECT version,endpoint_id,endpoint,definition_hash,definition
            FROM v6.sys_contract WHERE version=ANY(%s::text[])""", (list(SUPPORTED),)).fetchall()
        rows = db.execute("""
            SELECT endpoint,scope,first_day,last_day,received_at,source_updated_at,page_count,
                   expected_rows,received_rows,state,verified_at,source_kind,contract_version,batch_id,
                   jsonb_array_length(coalesce(issues->'blocking','[]'::jsonb))
            FROM v6.sys_batch
            WHERE store_id=%s AND sid=%s AND endpoint=ANY(%s::text[]) AND
                first_day<=%s AND (last_day>=%s OR (endpoint=%s AND last_day>=%s))
            ORDER BY endpoint,first_day,received_at,batch_id""",
            (store, sid, list(PATHS.values()), end, start, PATHS[66], sunday(start))).fetchall()
    return {(v, i): (path, sha, entry) for v, i, path, sha, entry in contracts}, rows


def pg_batch(row):
    (path, scope, first, last, received, updated, pages, expected, count, state, verified,
     kind, version, batch, blocking) = row
    issues = set()
    i = BY_PATH[path]
    if scope.get("endpoint") != path or scope.get("zone") != PT.key:
        issues.add("scope_mismatch")
    if not verified:
        issues.add("unverified_batch")
    if kind != "response":
        issues.add("non_response")
    if version.rsplit("+", 1)[-1] not in SUPPORTED:
        issues.add("batch_contract_mismatch")
    if blocking:
        issues.add("blocking_issues")
    if state not in {"captured", "checked", "empty", "partial", "quarantine"}:
        state = "unknown"
    if state in {"partial", "quarantine", "unknown"}:
        issues.add(state)
    if pages < 1 or count != expected or (state == "empty") != (count == 0):
        issues.add("row_count")
    observed = timestamp(received)
    if i in CONFIG and (first != last or not observed or first != observed.astimezone(PT).date()):
        issues.add("snapshot_day_mismatch")
    return Evidence(i, first, last, scope.get("filters", {}), scope.get("profile_id"),
                    observed, timestamp(updated), pages, count, state, batch, issues, version=version)


def version_rank(version):
    # Prefer the latest ads contract, then the latest product revision.
    parts = version.split("+")
    return tuple(tuple(int(n) for n in re.findall(r"[0-9]{1,12}", p)) for p in reversed(parts))


def preferred_batches(local_rows, pg_rows):
    """Revisions of the same receipt must never add rows or hide a newer rejection."""
    staged = {(r.version, r.batch) for r in pg_rows}
    previous, selected = set(), set()
    for e in local_rows:
        matches = staged.intersection(e.candidate_ids.items())
        if matches:
            version, batch = max(matches, key=lambda pair: version_rank(pair[0]))
            selected.add(batch)
            previous.update(b for v, b in matches if v != version)
    return [e for e in pg_rows if e.batch not in previous], selected, len(previous)


def sunday(d):
    return d - timedelta(days=(d.weekday() + 1) % 7)


def dates(start, end, i):
    if i == 66:
        start, end = sunday(start), sunday(end)
    return [start + timedelta(days=n) for n in range(0, (end - start).days + 1, 7 if i == 66 else 1)]


def spans(days, i):
    """Collapse adjacent gaps, preserving individual weekly anchors."""
    result = []
    for d in sorted(days):
        if result and d - result[-1][1] == timedelta(days=7 if i == 66 else 1):
            result[-1][1] = d
        else:
            result.append([d, d])
    return [str(a) if a == b else f"{a}..{b}" for a, b in result]


def expected_filters(e, sid):
    """Scoped extra filters (e.g. only enabled campaigns) cannot stand for a whole day."""
    q, i = e.filters, e.endpoint
    try:
        filters = Job(
            i, sid, e.first.isoformat(), profile_id=e.profile,
            sponsored_type=q.get("sponsored_type", ""), operate_type=q.get("operate_type", ""),
            target_type=q.get("target_type", ""), campaign_ids=tuple(q.get("campaign_ids", [])),
            items=tuple(q.get("sku", q.get("asin", []))), country=q.get("country", ""),
            advertiser_id=q.get("dsp_advertiser_id"), department_scope=i == 38,
            group_type=q.get("group_type", ""),
        ).filters
    except (ValueError, TypeError):
        return False
    if e.version:
        filters = scope_of(PATHS[i], filters)["filters"]
    return filters == q


def bucket(e, sid, now):
    i, q = e.endpoint, e.filters
    if e.first is None or e.last != e.first:
        e.issues.add("undated_or_multiday")
    if i == 66 and e.first and e.first.weekday() != 6:
        e.issues.add("not_sunday")
    if not e.observed or e.observed > now:
        e.issues.add("unverified_observation_time")
    if e.updated and e.observed and e.updated > e.observed:
        e.issues.add("source_clock_skew")
    if str(q.get("sid", sid)) != str(sid) or i in ATTRIBUTION and str(q.get("show_detail")) != "1":
        e.issues.add("scope_mismatch")
    if e.first and not expected_filters(e, sid):
        e.issues.add("restricted_or_invalid_filters")
    if i in OBJECT_FIELDS and not e.objects() or (i in HOURS or i in AUDIENCES) and not e.profile:
        e.issues.add("object_scope_missing")
    v = variant(i, q)
    if not v:
        e.issues.add("unrecognized_variant")
    return v, e.first


def summarize(i, data, days, sid, now, hours, universe):
    closed, nonempty, empty, seen_objects = set(), set(), set(), defaultdict(set)
    problems, statuses, receipts = Counter(), Counter(), []
    for e in data:
        key = bucket(e, sid, now)
        statuses[e.state] += 1
        problems.update(e.issues)
        if not e.issues:
            closed.add(key)
            if not e.records:
                empty.add(key)
            elif i != 66:
                nonempty.add(key)
            seen_objects[key].update(e.objects())
        receipts.append({
            "variant": key[0], "first": str(e.first) if e.first else None,
            "last": str(e.last) if e.last else None,
            "state": e.state, "issues": sorted(e.issues), "pages": e.pages,
            "records": e.records, "objects_requested": len(e.objects()),
            "received_pt": as_pt(e.observed), "source_updated_pt": as_pt(e.updated)})
    variants_report = []
    for v in variants(i):
        missing = [d for d in days if (v, d) not in closed]
        blank = [d for d in days if (v, d) in empty]
        counts = {str(d): len(universe - seen_objects[(v, d)]) for d in days} if universe else {}
        variants_report.append({
            "variant": v, "missing_or_blocked": spans(missing, i), "empty": spans(blank, i),
            "nonempty_periods": sum((v, d) in nonempty for d in days),
            "known_objects_not_checked": {d: n for d, n in counts.items() if n}})
    observed = max((e.observed for e in data if e.observed), default=None)
    updated = max((e.updated for e in data if e.updated), default=None)
    return {
        "batches": len(data), "states": dict(statuses), "issues": dict(sorted(problems.items())),
        "pages": sum(e.pages for e in data), "records": sum(e.records for e in data),
        "closed_scope_periods": len(closed), "nonempty_scope_periods": len(nonempty),
        "empty_scope_periods": len(empty), "missing_scope_periods": len(days) * len(variants(i)) - len(closed),
        "observed": age(observed, now, hours), "source_updated": age(updated, now, hours),
        "unknown_source_batches": sum(e.updated is None for e in data),
        "variants": variants_report, "receipts": receipts}


def build_report(roots, store, sid, start, end, *, pg=None, as_of=None, max_age_hours=24):
    now = timestamp(as_of or datetime.now(timezone.utc))
    if not store.strip() or sid <= 0 or start > end or max_age_hours <= 0 or not math.isfinite(max_age_hours):
        raise ValueError("invalid_arguments")
    definitions, batches = pg if pg is not None else ({}, [])
    registered = {v for v, _ in definitions}
    catalogs = {v: load_contract(v) if v != VERSION else load_contract()
                for v in SUPPORTED if v == VERSION or v in registered}
    selected = next((v for v in reversed(SUPPORTED) if v in registered), VERSION)
    catalog = catalogs[selected]
    local, ledger, warnings = scan(roots, store, sid, {row[12] for row in batches})
    by_source = defaultdict(list)
    for source, rows in (("local", local), ("pg", map(pg_batch, batches))):
        seen = set()
        for event in rows:
            if event.batch:
                if event.batch in seen:
                    continue
                seen.add(event.batch)
            lower = sunday(start) if event.endpoint == 66 else start
            if event.first and (event.first > end or event.last < lower):
                continue
            by_source[source, event.endpoint].append(event)
    endpoints = []
    for entry in catalog["endpoints"]:
        i = entry["id"]
        expected = dates(start, end, i)
        local_rows, pg_rows = by_source["local", i], by_source["pg", i]
        universe = set()
        for event in local_rows + pg_rows:
            universe.update(event.objects())
        contracts = {}
        if pg is not None:
            for v, dictionary in catalogs.items():
                definition = dictionary["endpoints"][i - 1]
                expected_version = definition["path"], digest(canonical(definition)), definition
                current = definitions.get((v, i))
                contracts[v] = "missing" if current is None else "matched" if current == expected_version else "mismatch"
        contract = contracts.get(selected, "not_checked")
        pg_rows, matched, superseded = preferred_batches(local_rows, pg_rows)
        for row in pg_rows:
            if contracts.get(row.version.rsplit("+", 1)[-1]) != "matched":
                row.issues.add("unverified_pg_contract")
        files = summarize(i, local_rows, expected, sid, now, max_age_hours, universe)
        db = summarize(i, pg_rows, expected, sid, now, max_age_hours, universe) if pg is not None else None
        ids = {e.batch for e in local_rows if e.batch}
        gaps = []
        if i not in PATHS or PATHS[i] != entry["path"]:
            gaps.append("no_verified_route")
        if entry["status"] != "observed":
            gaps.append("contract_" + entry["status"])
        if i in OBJECT_FIELDS or i == 38:
            gaps.append("object_inventory_unverified")
        if i == 66:
            gaps.append("descriptor_only")
        if i in CONFIG:
            gaps.append("snapshot_only")
        if any(not k.startswith("reported_") for k in ledger[i]):
            gaps.append("review_ledger")
        if contract != "matched":
            gaps.append("pg_contract_" + contract)
        if db is not None and len(ids) > len(matched):
            gaps.append("missing_pg_batch")
        for name, summary in (("local", files), ("pg", db)):
            if summary is None:
                continue
            if summary["missing_scope_periods"]:
                gaps.append(name + "_scope_gaps")
            if summary["empty_scope_periods"]:
                gaps.append(name + "_empty")
            if summary["issues"]:
                gaps.append(name + "_issues")
            if any(v["known_objects_not_checked"] for v in summary["variants"]):
                gaps.append(name + "_missing_objects")
            if summary["unknown_source_batches"]:
                gaps.append(name + "_unknown_source_time")
            if summary["observed"]["freshness"] in {"stale", "future"}:
                gaps.append(name + "_observation_" + summary["observed"]["freshness"])
        endpoints.append({
            "id": i, "name": entry["name"], "group": entry["group"], "path": entry["path"],
            "contract": entry["status"], "pg_contract": contract,
            "period": "snapshot" if i in CONFIG else "weekly" if i == 66 else "daily",
            "expected_scope_periods": len(expected) * len(variants(i)),
            "object_field": OBJECT_FIELDS.get(i), "known_objects": len(universe),
            "ledger_unscoped": dict(sorted(ledger[i].items())),
            "local": files, "pg": db,
            "pg_contract_versions": contracts,
            "pg_superseded_batches": superseded if db is not None else None,
            "pg_matched_batches": len(matched) if db is not None else None,
            "pg_unmatched_batches": len(ids) - len(matched) if db is not None else None,
            "pg_blocked_matches": len(matched & {e.batch for e in pg_rows if e.issues}) if db is not None else None,
            "gaps": gaps, "full_coverage": False})
    return {
        "version": catalog["version"], "as_of_pt": as_pt(now), "timezone": PT.key,
        "start": str(start), "end": str(end), "max_age_hours": max_age_hours,
        "pg_checked": pg is not None, "scan_warnings": dict(warnings),
        "summary": {
            "endpoints": len(endpoints),
            "local_with_rows": sum(bool(e["local"]["nonempty_scope_periods"]) for e in endpoints),
            "local_with_empty": sum(bool(e["local"]["empty_scope_periods"]) for e in endpoints),
            "local_with_scope_gaps": sum(bool(e["local"]["missing_scope_periods"]) for e in endpoints),
            "pg_with_rows": sum(bool(e["pg"]["nonempty_scope_periods"]) for e in endpoints) if pg is not None else None,
            "pg_contract_matched": sum(e["pg_contract"] == "matched" for e in endpoints) if pg is not None else None},
        "endpoints": endpoints}


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def csv_row(entry):
    row = {"编号": entry["id"], "接口": entry["name"], "路径": entry["path"], "周期": entry["period"],
           "合同样本": entry["contract"], "PG合同": entry["pg_contract"],
           "应核范围期数": entry["expected_scope_periods"], "已见请求对象数": entry["known_objects"],
           "未绑定日期的运行日志": compact(entry["ledger_unscoped"]), "PG匹配批次": entry["pg_matched_batches"],
           "PG未匹配批次": entry["pg_unmatched_batches"], "PG匹配但阻断": entry["pg_blocked_matches"],
           "PG旧版重复批次": entry["pg_superseded_batches"]}
    for name, data in (("本地", entry["local"]), ("PG", entry["pg"])):
        for label, key in (("批次", "batches"), ("页", "pages"), ("回执行数", "records"),
                           ("分页闭合期数", "closed_scope_periods"), ("非空样本期数", "nonempty_scope_periods"),
                           ("空期数", "empty_scope_periods"), ("缺口期数", "missing_scope_periods"),
                           ("来源时间未知批次", "unknown_source_batches")):
            row[name + label] = data[key] if data else None
        row[name + "最近采集美西"] = data["observed"]["time_pt"] if data else None
        row[name + "采集距今秒"] = data["observed"]["age_seconds"] if data else None
        row[name + "最近来源更新美西"] = data["source_updated"]["time_pt"] if data else None
        row[name + "来源距今秒"] = data["source_updated"]["age_seconds"] if data else None
        row[name + "异常"] = compact(data["issues"]) if data else None
        row[name + "明细"] = compact(data["variants"]) if data else None
    row["核验缺口"] = " | ".join(entry["gaps"])
    row["全量验收"] = "未判定"
    return row


def write_report(report, json_path, csv_path):
    if json_path.resolve() == csv_path.resolve():
        raise ValueError("conflicting_output_paths")
    for path in (json_path, csv_path):
        path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fp:
        rows = [csv_row(e) for e in report["endpoints"]]
        writer = csv.DictWriter(fp, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description="核对领星广告 66 项只读采集、存档与 PostgreSQL 批次元数据")
    parser.add_argument("--root", required=True, action="append", type=Path)
    parser.add_argument("--store", required=True)
    parser.add_argument("--sid", required=True, type=int)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--json", required=True, type=Path)
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--pg", action="store_true", help="通过 RUIYI_V6_DSN 开只读事务")
    parser.add_argument("--as-of", help="带时区的 ISO 时间")
    parser.add_argument("--max-age-hours", type=float, default=24)
    args = parser.parse_args(argv)
    try:
        for out in (args.json, args.csv):
            if out.is_symlink() or out.name.lower() in {"manifest.json", "receipt.json", "ledger.jsonl",
                                                       "pending.json", "invalid.json"} or (
                    out.name.lower().endswith((".receipt.json", ".gz"))):
                raise ValueError("unsafe_output")
        snapshot = None
        if args.pg:
            with connect() as db:
                snapshot = pg_snapshot(db, args.store, args.sid, args.start, args.end)
        report = build_report(args.root, args.store, args.sid, args.start, args.end,
                              pg=snapshot, as_of=args.as_of, max_age_hours=args.max_age_hours)
        write_report(report, args.json, args.csv)
    except Exception:
        # Never echo private paths, credentials, response contents or database exceptions.
        parser.exit(2, "核验失败，请检查目录、日期、输出文件和只读连接配置。\n")
    print(compact({"summary": report["summary"], "scan_warnings": report["scan_warnings"]}))


if __name__ == "__main__":
    main()
