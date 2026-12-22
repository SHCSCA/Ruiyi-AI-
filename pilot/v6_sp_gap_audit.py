"""Redacted SP discrepancy audit. Offline receipt arithmetic, optionally pinned read-only PG replay."""
from __future__ import annotations

import argparse
import gzip
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, localcontext
from pathlib import Path

from lx_contract import strict_loads
import v6_ad_compare as reports
import v6_ad_facts as facts
from v6_metrics import PT, decimal, instant
from v6_store import Page, canonical, connect, digest, verify_pages

ROLES = tuple(reports.ROUTES)
FIELDS = reports.FIELDS
REPORTS = ("placement", "product", "search")


class AuditError(ValueError):
    """Only constant reason codes may leave the audit process."""


def _require(condition, code):
    if not condition:
        raise AuditError(code)


def _count(n):
    _require(type(n) is int and n >= 0, "invalid_count")
    return n


def _metric(value, field):
    v = decimal(value, field, optional=True)
    if field in ("clicks", "orders", "units") and v is not None:
        _require(v == v.to_integral_value(), "invalid_count")
    return v


def _values(row):
    return {k: _metric(row[k], k) for k in FIELDS}


def _summary(pair, left, right):
    """Verify what can be proved from a saved summary without reconstructing a missing side."""
    counts = {k: _count(pair[k]) for k in ("common_campaigns", "not_returned_left", "not_returned_right",
               "changed_campaigns", "unknown_campaigns", "cost_difference_campaigns")}
    n = counts["common_campaigns"]
    _require(counts["cost_difference_campaigns"] <= counts["changed_campaigns"] <= n
             and counts["unknown_campaigns"] <= n, "invalid_intersection")
    observed = _values(pair["reported_delta"])
    common = _values(pair["common_delta"])
    _require(observed == reports.delta(left, right), "totals_disagree")
    if not n:
        _require(all(v is None for v in common.values()), "absent_as_zero")
    if not counts["not_returned_left"] and not counts["not_returned_right"]:
        _require(common == observed, "intersection_disagrees")
    pieces = pair["cost_differences"]
    costs = [{"cost": decimal(p["cost_delta"], "cost"), "clicks": _metric(p["clicks_delta"], "clicks")}
             for p in pieces]
    _require(len({p["campaign_id"] for p in pieces}) == len(costs) == counts["cost_difference_campaigns"]
             and all(p["cost"] != 0 for p in costs), "invalid_cost_components")
    if common["cost"] is not None:
        _require(sum(p["cost"] for p in costs) == common["cost"], "cost_components_disagree")
    zero = pair["cost_gap_explained_by_common_campaigns"]
    _require(type(zero) is bool and (not zero or common["cost"] is not None
             and common["cost"] == observed["cost"]), "invalid_zero_claim")
    return {**counts, "reported_delta": observed, "common_delta": common,
            "one_sided_net": reports.delta(observed, common),
            "only_zero_cost_on_reported_sides": True if zero and
                (counts["not_returned_left"] or counts["not_returned_right"]) else None,
            "common_cost_deltas": sorted(costs, key=lambda p: p["cost"], reverse=True)}


def _receipt(doc):
    grain = doc["grain"]
    day = date.fromisoformat(doc["first"])
    window = grain["window_days"]
    _require(doc["kind"] == reports.KIND and doc["first"] == str(day) == doc["last"]
             and doc["issues"] == {} and doc["outcome"] in ("matched", "different", "insufficient")
             and doc["full_coverage"] is False and doc["scope_only"] is True
             and grain["ad_type"] == "SP" and grain["currency"] == "USD" and grain["zone"] == PT.key
             and type(window) is int and window in reports.WINDOWS and grain["fields"] == list(FIELDS)
             and re.fullmatch(r"[1-9][0-9]{0,30}", grain["profile_id"])
             and re.fullmatch(r"[a-f0-9]{64}", doc["check_id"]), "unsupported_receipt")
    sources = {}
    selected = doc["selected"]
    _require(set(selected) == set(ROLES) and len({s["batch_id"] for s in selected.values()}) == 4,
             "incomplete_inputs")
    for role in ROLES:
        s = selected[role]
        _require(re.fullmatch(r"[a-f0-9]{64}", s["batch_id"]) and s["source"] in ("response", "extracted")
                 and s["state"] in ("captured", "checked") and _count(s["pages"]) > 0
                 and _count(s["received"]) == _count(s["expected"]) > 0, "unverified_batch")
        sources[role] = dict(source=s["source"], pages=s["pages"], rows=s["received"],
                             received_pt=instant(s["received_pt"]).astimezone(PT).isoformat())
    _require(sorted(doc["extracted"]) == sorted(k for k in ROLES if sources[k]["source"] == "extracted"),
             "inconsistent_source")
    totals = {r: _values(doc["totals"][r]) for r in (*ROLES, "search")}
    _require(reports.total([totals["keyword"], totals["target"]]) == totals["search"], "search_sum_disagrees")
    counts, pairs = {}, {}
    for a, b in reports.PAIRS:
        name = a + "_minus_" + b
        p = pairs[name] = _summary(doc["comparisons"][name], totals[a], totals[b])
        for report, absent in ((a, "not_returned_right"), (b, "not_returned_left")):
            n = p["common_campaigns"] + p[absent]
            _require(counts.setdefault(report, n) == n > 0, "campaign_counts_disagree")
    differs = any(p["changed_campaigns"] or p["not_returned_left"] or p["not_returned_right"]
                  for p in pairs.values())
    unknown = any(p["unknown_campaigns"] or not p["common_campaigns"] for p in pairs.values())
    expected = "different" if differs else "insufficient" if unknown else "matched"
    _require(doc["outcome"] == expected and doc["incomplete_metrics"] is unknown, "invalid_outcome")
    return dict(level="saved_summary", day=str(day), window_days=window, currency="USD", ad_type="SP",
                outcome_scope="campaign", group_outcome=None,
                outcome=expected, incomplete_metrics=unknown, full_coverage=False, cause="not_established",
                sources=sources, campaign_counts=counts, totals=totals, pairs=pairs)


def _snapshot(db, store, day, doc):
    """Never replace a pinned receipt with the latest batch, even for identical totals."""
    selected = doc["selected"]
    inputs = dict(batches={role: selected[role]["batch_id"] for role in ROLES}, issues={},
                  window_days=doc["grain"]["window_days"])
    scope = digest(canonical(doc["grain"]))
    key = digest(canonical([store, scope, reports.KIND, str(day), str(day), inputs]))
    _require(key == doc["check_id"], "snapshot_key_mismatch")
    row = db.execute("""SELECT c.results,c.checked_at,s.sid FROM v6.sys_reconciliation c
        JOIN v6.dim_stores s USING(store_id)
        WHERE c.store_id=%s AND c.check_id=%s AND c.scope_id=%s AND c.first_day=%s AND c.last_day=%s
          AND c.kind=%s AND c.outcome=%s AND c.inputs=%s::jsonb AND s.currency_code='USD'
          AND s.timezone='America/Los_Angeles'""",
        (store, key, scope, day, day, reports.KIND, doc["outcome"], canonical(inputs))).fetchone()
    _require(row is not None, "snapshot_not_found")
    saved, checked, sid = row
    _require(all(doc.get(k) == v for k, v in saved.items() if k != "differences"), "saved_summary_mismatch")
    rows = db.execute("""SELECT batch_id,endpoint,scope_id,scope,sid,currency,contract_version,received_at,
            source_kind,state,verified_at BETWEEN received_at AND %s,expected_rows,received_rows,page_count,
            (issues->'blocking') IS DISTINCT FROM '[]'::jsonb
        FROM v6.sys_batch WHERE store_id=%s AND first_day=%s AND last_day=%s AND batch_id=ANY(%s::text[])""",
        (checked, store, day, day, list(inputs["batches"].values()))).fetchall()
    batches = {r[0]: reports.Batch(*r) for r in rows}
    _require(set(batches) == set(inputs["batches"].values()), "missing_pinned_batch")
    chosen = {}
    for role, entry in selected.items():
        b = chosen[role] = batches[entry["batch_id"]]
        reports.check_batch(b, role, sid, "USD")
        _require((b.received_at, b.version, b.source, b.state, b.pages, b.expected, b.received) ==
                 (instant(entry["received_pt"]), entry["version"], entry["source"], entry["state"],
                  entry["pages"], entry["expected"], entry["received"]), "batch_evidence_mismatch")
    return saved, chosen, checked


def _pages(db, batch):
    pages = []
    rows = db.execute("""SELECT page_no,request,request_sha256,observed_at,row_count,total,
               gzip_sha256=sha256(body_gzip),body_sha256,body_gzip
        FROM v6.ods_response WHERE batch_id=%s ORDER BY page_no""", (batch.batch_id,))
    for i, req, req_hash, at, n, total, zipped_ok, body_hash, blob in rows:
        _require(i == len(pages)+1 and zipped_ok and digest(canonical(req)) == req_hash
                 and total == batch.received, "page_integrity_mismatch")
        page = Page.parse(dict(request=req, observed=at.isoformat(), records=n, sha256=body_hash),
                          gzip.decompress(blob))
        _require(page.extracted == (batch.source == "extracted")
                 and str(page.envelope.get("total", total)) == str(total), "page_metadata_mismatch")
        pages.append(page)
    _require(len(pages) == batch.pages and max(p.observed for p in pages) == batch.received_at,
             "page_range_mismatch")
    verify_pages(db, batch.batch_id, pages)
    return pages


class Ledger:
    """Source coordinates are internal. Output only ordinals and the first page/row in each bucket."""
    def __init__(self):
        self.campaign = {r: {} for r in ROLES}
        self.groups = {r: {} for r in ROLES if r != "placement"}
        self.locations = defaultdict(dict)

    def add(self, role, cid, group, location, values):
        buckets = [(cid, self.campaign)]
        if group is not None:
            buckets.append(((cid, group), self.groups))
        for key, mapping in buckets:
            prior = mapping[role].get(key)
            mapping[role][key] = reports.total([prior, values]) if prior else values
            entry = self.locations[key].setdefault(role, dict(page=location[0], row=location[1], rows=0))
            entry["rows"] += 1


def _replay(db, batch, role, store, day, profile, window, ledger):
    # Existing reader checks page continuity, complete projection and profile scope.
    _, projected = reports.load_rows(db, batch, role, store, day, window, profile)
    seen = set()
    for number, page in enumerate(_pages(db, batch), 1):
        chunk = []
        for ordinal, row in enumerate(page.data, 1):
            account, cid = map(str, (row["profile_id"], row["campaign_id"]))
            when, fact = facts._report(row, batch.endpoint, batch.filters)
            signature = (account, cid, *(fact[k] for k in facts.KEY[batch.endpoint]))
            _require(when == day and signature not in seen and str(row.get("sid", batch.sid)) == str(batch.sid)
                     and str(row.get("sponsored_type", "SP")).upper() == "SP"
                     and row.get("currency_code", "USD") == "USD", "invalid_report_row")
            seen.add(signature)
            fact.update(batch_id=batch.batch_id, store_id=store, scope_id=batch.scope_id, sid=batch.sid,
                        ad_type="SP", campaign_id=cid, profile_id=account, captured_at=page.observed.isoformat())
            chunk.append(dict(page_no=number, row_no=ordinal, fact=fact))
            if account == profile:
                values = {k: _metric(row.get(k if k in ("cost", "clicks") else f"{k}_{window}d"), k)
                          for k in FIELDS}
                ledger.add(role, cid, fact.get("ad_group_id"), (number, ordinal), values)
            if len(chunk) == facts.CHUNK or ordinal == len(page.data):
                # Only the SELECT readback branch, protected again by the read-only transaction.
                facts._chunk(db, batch.batch_id, batch.endpoint, chunk, replay=True)
                chunk.clear()
    _require(len(seen) == batch.received and projected == ledger.campaign[role], "projection_totals_disagree")


def _merge(data):
    a, b = data["keyword"], data["target"]
    return {**data, "search": {k: reports.total(source[k] for source in (a, b) if k in source)
                                for k in a.keys() | b.keys()}}


def _bucket(rows):
    values = list(rows)
    costs = [x["cost"] for x in values]
    return dict(count=len(values), totals=reports.total(values),
                zero_cost=costs.count(0), unknown_cost=costs.count(None),
                nonzero_cost=sum(v not in (0, None) for v in costs))


def _split(left, right):
    shared = left.keys() & right.keys()
    return dict(common_left=_bucket(left[k] for k in shared),
                common_right=_bucket(right[k] for k in shared),
                left_only=_bucket(left[k] for k in left.keys() - shared),
                right_only=_bucket(right[k] for k in right.keys() - shared))


def _movements(left, right):
    """Partition common keys, so a click difference cannot implicitly explain a sale."""
    buckets = {k: [] for k in ("traffic_only", "attribution_only", "both", "unknown", "equal")}
    for key in sorted(left.keys() & right.keys()):
        delta = reports.delta(left[key], right[key])
        if None in delta.values():
            category = "unknown"
        else:
            traffic = bool(delta["clicks"] or delta["cost"])
            attributed = bool(delta["orders"] or delta["units"] or delta["sales"])
            category = {(True, False): "traffic_only", (False, True): "attribution_only",
                        (True, True): "both", (False, False): "equal"}[traffic, attributed]
        buckets[category].append(delta)
    return {k: dict(count=len(rows), net=reports.total(rows)) for k, rows in buckets.items()}


def _case(ledger, rows, key, label, pairs):
    values, differences = {r: source.get(key) for r, source in rows.items()}, {}
    for a, b in pairs:
        if values[a] is None or values[b] is None:
            differences[a + "_minus_" + b] = None
        else:
            d = reports.delta(values[a], values[b])
            if any(v != 0 for v in d.values()):
                differences[a + "_minus_" + b] = d
    return dict(ref=label, values=values, exceptions=differences, first_rows=ledger.locations[key])


def _detail(ledger, result):
    rows, groups = _merge(ledger.campaign), _merge(ledger.groups)
    for a, b in reports.PAIRS:
        pair = result["pairs"][a + "_minus_" + b]
        pair["buckets"] = _split(rows[a], rows[b])
        pair["common_movements"] = _movements(rows[a], rows[b])
    result["group_product_vs_search"] = _split(groups["product"], groups["search"])
    result["group_common_movements"] = _movements(groups["product"], groups["search"])
    summary, _ = reports.pair(groups["product"], groups["search"])
    different = summary["changed_campaigns"] or summary["not_returned_left"] or summary["not_returned_right"]
    result["group_outcome"] = ("different" if different else "insufficient" if summary["unknown_campaigns"]
                               else "matched")
    branches = _split(rows["keyword"], rows["target"])
    result["search_branches"] = dict(keyword_only=branches["left_only"], target_only=branches["right_only"],
                                     both=branches["common_left"]["count"])
    by_campaign = defaultdict(list)
    for key in sorted(groups["product"].keys() | groups["search"].keys()):
        by_campaign[key[0]].append(key)
    cases, membership = [], defaultdict(int)
    all_ids = sorted(set().union(*(rows[k] for k in REPORTS)))
    for i, cid in enumerate(all_ids, 1):
        membership["+".join(k for k in REPORTS if cid in rows[k])] += 1
        case = _case(ledger, rows, cid, f"C{i:04}", reports.PAIRS)
        details = [_case(ledger, groups, key, f"G{j:04}", (("product", "search"),))
                   for j, key in enumerate(by_campaign[cid], 1)]
        case["group_exceptions"] = [d for d in details if d["exceptions"]]
        if case["exceptions"] or case["group_exceptions"]:
            cases.append(case)
    result.update(cases=cases, membership=dict(membership),
                  group_exceptions=sum(len(c["group_exceptions"]) for c in cases))


def audit(doc, *, db=None, store=None):
    """Use a dedicated autocommit connection. Without one, strictly arithmetic checks only."""
    _require((db is None and store is None) or (db is not None and store), "incomplete_database_options")
    with localcontext() as ctx:
        ctx.prec = 80
        result = _receipt(doc)
        if db is None:
            return result
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            day = date.fromisoformat(result["day"])
            saved, batches, checked = _snapshot(db, store, day, doc)
            ledger = Ledger()
            for role, batch in batches.items():
                _replay(db, batch, role, store, day, doc["grain"]["profile_id"], result["window_days"], ledger)
            outcome, observed = reports.compare(ledger.campaign)
            _require(outcome == result["outcome"] and all(saved.get(k) == v for k, v in observed.items()),
                     "raw_reconciliation_disagrees")
            _detail(ledger, result)
            result.update(level="pinned_pg_replay", checked_pt=checked.astimezone(PT).isoformat())
            return result


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. Use --help for syntax.\n")


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument("--receipt", required=True, type=Path, help="Private sp_campaign_reports_v1 result JSON")
    parser.add_argument("--store", help="Enable read-only replay against the exact saved check in PostgreSQL")
    args = parser.parse_args(argv)
    try:
        doc = strict_loads(args.receipt.read_text(encoding="utf-8-sig"))
        if args.store is None:
            result = audit(doc)
        else:
            with connect() as db:
                result = audit(doc, db=db, store=args.store)
        print(canonical(result))
        return 0
    except Exception as exc:
        # Never include paths, source exceptions, SQL, identifiers, or raw text.
        print(canonical(dict(level="unverified", full_coverage=False, outcome="insufficient",
                             issue=str(exc) if isinstance(exc, AuditError) else "cannot_verify_evidence")))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
