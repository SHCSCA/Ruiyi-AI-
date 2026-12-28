"""Reconcile SP campaign totals across four independently captured daily reports."""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, localcontext
import re

from v6_ad_facts import PLACEMENT, PRODUCT, QUERY, TABLE
from v6_metrics import InvalidEvidence, PT, bounds, decimal
from v6_reconcile import record
from v6_store import canonical, connect, digest, scope_of

KIND = "sp_campaign_reports_v1"
ROUTES = {"placement": PLACEMENT, "product": PRODUCT, "keyword": QUERY, "target": QUERY}
WINDOWS = (1, 7, 14, 30)
FIELDS = ("clicks", "cost", "orders", "units", "sales")
PAIRS = (("placement", "product"), ("placement", "search"), ("product", "search"))


@dataclass(frozen=True)
class Batch:
    batch_id: str
    endpoint: str
    scope_id: str
    scope: dict
    sid: int
    currency: str
    version: str
    received_at: datetime
    source: str
    state: str
    verified: bool
    expected: int | None
    received: int
    pages: int
    blocking: bool

    @property
    def filters(self):
        return self.scope["filters"]

    @property
    def profile(self):
        value = self.scope.get("profile_id", self.filters.get("profile_id"))
        return str(value) if value is not None else None

    def rank(self):
        # Recapture time wins; a replay of the same receipt uses the newest ad dictionary.
        return self.received_at, tuple(tuple(int(n) for n in re.findall(r"[0-9]{1,12}", s))
                                       for s in reversed(self.version.split("+")))


def select_batches(rows, profile):
    """Do not silently revert to a historical success if the newest input is blocked."""
    choices = defaultdict(list)
    for b in rows:
        if profile and b.profile and profile != b.profile:
            continue
        for role, endpoint in ROUTES.items():
            if b.endpoint == endpoint and (endpoint != QUERY or b.filters.get("target_type") == role):
                choices[role].append(b)
    result, issues = {}, {}
    for role in ROUTES:
        if not choices[role]:
            issues[role] = "missing_batch"
            continue
        ranked = sorted(choices[role], key=Batch.rank, reverse=True)
        if len(ranked) > 1 and ranked[0].rank() == ranked[1].rank():
            issues[role] = "ambiguous_latest_batch"
            continue
        result[role] = ranked[0]
    return result, issues


def check_batch(b, role, sid, currency):
    q = b.filters
    allowed = {"sid", "show_detail", "profile_id", "sponsored_type"}
    if b.endpoint == QUERY:
        allowed.add("target_type")
    if (b.endpoint != ROUTES[role] or b.scope.get("endpoint") != b.endpoint
            or b.scope.get("zone") != PT.key or b.scope_id != digest(canonical(b.scope))
            or q.keys() - allowed or str(q.get("show_detail")) != "1"
            or str(q.get("sponsored_type", "sp")).lower() != "sp"
            or b.endpoint == QUERY and q.get("target_type") != role
            or "profile_id" in q and str(q["profile_id"]) != b.profile
            or b.sid != sid or str(q.get("sid")) != str(sid) or b.currency != currency):
        raise InvalidEvidence("scope_or_currency_mismatch")
    if b.source not in {"response", "extracted"}:
        raise InvalidEvidence("unverified_source")
    if b.state not in {"captured", "checked"}:
        raise InvalidEvidence("batch_" + b.state)
    if not b.verified or b.blocking or b.expected != b.received or b.received <= 0 or b.pages <= 0:
        raise InvalidEvidence("unverified_or_incomplete_batch")


def check_pages(b, day, pages):
    if len(pages) != b.pages:
        raise InvalidEvidence("missing_pages")
    through, cursors = 0, set()
    closed_at = bounds(day)[1]
    for n, (number, request, total, declared, actual, last, observed) in enumerate(pages, 1):
        # Use every receipt time. A last page fetched after Pacific midnight
        # does not turn earlier intraday pages into a full-day report.
        if observed < closed_at:
            raise InvalidEvidence("post_close_recapture_required")
        if observed > b.received_at:
            raise InvalidEvidence("page_receipt_time_mismatch")
        if (number != n or declared <= 0 or total != b.expected or not declared == actual == last
                or request.get("report_date") != day.isoformat()
                or scope_of(b.endpoint, request)["filters"] != b.filters):
            raise InvalidEvidence("page_count_or_scope_mismatch")
        cursor = request.get("cursor_sha256")
        if "offset" in request:
            if request["offset"] != through or cursor:
                raise InvalidEvidence("offset_gap")
        elif n > 1:
            if not cursor or cursor in cursors:
                raise InvalidEvidence("cursor_gap")
            cursors.add(cursor)
        elif cursor:
            raise InvalidEvidence("missing_first_page")
        through += actual
    if through != b.received:
        raise InvalidEvidence("incomplete_ods")
    if max(page[-1] for page in pages) != b.received_at:
        raise InvalidEvidence("page_receipt_time_mismatch")


def load_rows(db, b, role, store, day, window, profile):
    pages = db.execute("""
        SELECT p.page_no,p.request,p.total,p.row_count,count(o.row_no),max(o.row_no),p.observed_at
        FROM v6.ods_response p LEFT JOIN v6.ods_record o USING(batch_id,page_no)
        WHERE p.batch_id=%s GROUP BY p.batch_id,p.page_no ORDER BY p.page_no""", (b.batch_id,)).fetchall()
    check_pages(b, day, pages)
    if window not in WINDOWS:
        raise InvalidEvidence("unsupported_window")
    # A null value makes that entire campaign metric unknown. SUM alone would skip it.
    cols = ["clicks", "cost", *(f"{f}_{window}d" for f in FIELDS[2:])]
    sums = ",".join(f"CASE WHEN count({c})=count(*) THEN sum({c}) END" for c in cols)
    where = ""
    args = [store, b.scope_id, b.batch_id, day, b.sid]
    if b.endpoint == PRODUCT:
        where = " AND source_report='SP_PRODUCT_AD'"
    elif b.endpoint == QUERY:
        where = " AND source_report='SP_QUERY_WORD' AND target_type=%s"
        args.append(role)
    # Only fixed table names, fields and approved windows are interpolated.
    rows = db.execute(f"""
        SELECT profile_id,campaign_id,count(*),{sums} FROM v6.{TABLE[b.endpoint]}
        WHERE store_id=%s AND scope_id=%s AND batch_id=%s AND report_date=%s AND sid=%s
          AND ad_type='SP' {where}
        GROUP BY profile_id,campaign_id ORDER BY profile_id,campaign_id""", tuple(args)).fetchall()
    if sum(row[2] for row in rows) != b.received:
        raise InvalidEvidence("missing_or_incomplete_projection")
    profiles = {r[0] for r in rows}
    if not all(profiles) or b.profile and profiles != {b.profile}:
        raise InvalidEvidence("profile_scope_mismatch")
    if profile is None:
        if len(profiles) != 1:
            raise InvalidEvidence("explicit_profile_required")
        profile = next(iter(profiles))
    if profile not in profiles:
        raise InvalidEvidence("profile_missing")
    return profile, {campaign: {k: decimal(v, k, optional=True) for k, v in zip(FIELDS, values)}
                     for account, campaign, _, *values in rows if account == profile}


def total(rows):
    items = list(rows)
    return {k: sum((row[k] for row in items), Decimal(0))
            if items and all(row[k] is not None for row in items) else None for k in FIELDS}


def delta(a, b):
    return {k: a[k] - b[k] if a[k] is not None and b[k] is not None else None for k in FIELDS}


def pair(left, right):
    """Separate differences on common campaigns from the difference of reported totals."""
    common = sorted(left.keys() & right.keys())
    absent_left = sorted(right.keys() - left.keys())
    absent_right = sorted(left.keys() - right.keys())
    changed, unavailable, cost_gaps = [], [], []
    for cid in common:
        difference = delta(left[cid], right[cid])
        missing = [k for k in FIELDS if difference[k] is None]
        if missing:
            unavailable.append({"campaign_id": cid, "fields": missing})
        if any(value is not None and value != 0 for value in difference.values()):
            changed.append({"campaign_id": cid, "left": left[cid], "right": right[cid], "delta": difference})
        if difference["cost"] not in (None, 0):
            cost_gaps.append({"campaign_id": cid, "cost_delta": difference["cost"],
                              "clicks_delta": difference["clicks"]})
    observed_delta = delta(total(left.values()), total(right.values()))
    common_delta = delta(total(left[c] for c in common), total(right[c] for c in common))
    summary = {
        "common_campaigns": len(common), "not_returned_left": len(absent_left),
        "not_returned_right": len(absent_right), "changed_campaigns": len(changed),
        "unknown_campaigns": len(unavailable), "reported_delta": observed_delta,
        "common_delta": common_delta, "cost_difference_campaigns": len(cost_gaps),
        "cost_differences": cost_gaps,
        "cost_gap_explained_by_common_campaigns": (
            common_delta["cost"] is not None and common_delta["cost"] == observed_delta["cost"]
            and all(right[c]["cost"] == 0 for c in absent_left)
            and all(left[c]["cost"] == 0 for c in absent_right)),
    }
    detail = {"changed": changed, "unknown": unavailable,
              "not_returned_left": {c: right[c] for c in absent_left},
              "not_returned_right": {c: left[c] for c in absent_right}}
    return summary, detail


def compare(rows):
    """Each input is a nonempty, independently verified profile/day grouped by campaign."""
    if any(not rows.get(role) for role in ROUTES):
        raise InvalidEvidence("missing_input_reports")
    with localcontext() as ctx:
        ctx.prec = 80
        # A campaign may only appear on one branch. Use the observed rows and preserve provenance.
        kw, target = rows["keyword"], rows["target"]
        search = {cid: total(src[cid] for src in (kw, target) if cid in src)
                  for cid in sorted(kw.keys() | target.keys())}
        reports = {**rows, "search": search}
        totals = {name: total(data.values()) for name, data in reports.items()}
        comparisons, details = {}, {}
        for a, b in PAIRS:
            comparisons[f"{a}_minus_{b}"], details[f"{a}_minus_{b}"] = pair(reports[a], reports[b])
        details["search_branches"] = {"keyword_only": sorted(kw.keys() - target.keys()),
                                      "target_only": sorted(target.keys() - kw.keys())}
        mismatch = any(p["changed_campaigns"] or p["not_returned_left"] or p["not_returned_right"]
                       for p in comparisons.values())
        unknown = any(p["unknown_campaigns"] or not p["common_campaigns"] for p in comparisons.values())
        outcome = "different" if mismatch else "insufficient" if unknown else "matched"
        return outcome, {"totals": totals, "comparisons": comparisons, "differences": details,
                         "incomplete_metrics": unknown}


def reconcile(db, store, day, *, window=7, profile=None, details=False, persist=True):
    if type(window) is not int or window not in WINDOWS:
        raise InvalidEvidence("unsupported_window")
    if profile is not None:
        profile = str(profile)
        if not re.fullmatch("[1-9][0-9]{0,30}", profile):
            raise InvalidEvidence("invalid_profile")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" + ("" if persist else ", READ ONLY"))
        registered = db.execute("""SELECT sid,currency_code,timezone FROM v6.dim_stores
                                   WHERE store_id=%s""", (store,)).fetchone()
        if not registered or registered[1:] != ("USD", PT.key):
            raise InvalidEvidence("invalid_store")
        sid, currency, zone = registered
        candidates = db.execute("""
            SELECT batch_id,endpoint,scope_id,scope,sid,currency,contract_version,received_at,
                   source_kind,state,(verified_at>=received_at AND verified_at<=statement_timestamp()),
                   expected_rows,received_rows,page_count,issues->'blocking' IS DISTINCT FROM '[]'::jsonb
            FROM v6.sys_batch WHERE store_id=%s AND first_day=%s AND last_day=%s
             AND endpoint=ANY(%s::text[]) ORDER BY batch_id""",
            (store, day, day, [PLACEMENT, PRODUCT, QUERY])).fetchall()
        chosen, issues = select_batches((Batch(*row) for row in candidates), profile)
        reports, profiles, evidence = {}, {}, {}
        for role, b in chosen.items():
            evidence[role] = {"batch_id": b.batch_id, "source": b.source, "version": b.version,
                              "state": b.state, "pages": b.pages, "received": b.received,
                              "expected": b.expected, "received_pt": b.received_at.astimezone(PT).isoformat()}
            try:
                check_batch(b, role, sid, currency)
                profiles[role], reports[role] = load_rows(db, b, role, store, day, window, profile)
            except InvalidEvidence as exc:
                issues[role] = str(exc)
        if len(set(profiles.values())) > 1:
            issues["profile"] = "inconsistent_profiles"
        effective = profile or (next(iter(profiles.values())) if len(set(profiles.values())) == 1 else None)
        grain = {"ad_type": "SP", "profile_id": effective, "currency": currency, "zone": zone,
                 "window_days": window, "fields": list(FIELDS)}
        scope = digest(canonical(grain))
        result = {"grain": grain, "selected": evidence, "issues": issues, "full_coverage": False,
                  "scope_only": True, "extracted": sorted(k for k, b in chosen.items() if b.source == "extracted")}
        if issues:
            outcome = "insufficient"
        else:
            outcome, values = compare(reports)
            result.update(values)
        inputs = {"batches": {role: b.batch_id for role, b in chosen.items()},
                  "issues": issues, "window_days": window}
        if persist:
            output = record(db, store, scope, KIND, day, day, inputs, outcome, result)
        else:
            output = {"kind": KIND, "first": str(day), "last": str(day), "outcome": outcome,
                      **{k: v for k, v in result.items() if k != "differences"}}
        if details and "differences" in result:
            output["differences"] = result["differences"]
        return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True)
    parser.add_argument("--day", type=date.fromisoformat, required=True)
    parser.add_argument("--profile", help="广告账号 ID，多账号时应明确指定")
    parser.add_argument("--window", type=int, choices=WINDOWS, default=7)
    parser.add_argument("--details", action="store_true", help="同时输出未返回的活动和逐活动差额")
    parser.add_argument("--dry-run", action="store_true", help="仅使用只读事务，不保存核验记录")
    args = parser.parse_args(argv)
    try:
        with connect() as db:
            result = reconcile(db, args.store, args.day, profile=args.profile, window=args.window,
                               details=args.details, persist=not args.dry_run)
    except InvalidEvidence as exc:
        print(canonical({"outcome": "insufficient", "issue": str(exc), "full_coverage": False}))
        return 2
    except Exception:
        parser.exit(1, "核对执行失败，请检查数据库连接、表结构与访问权限。\n")
    print(canonical(result))
    return 0 if result["outcome"] == "matched" else 2


if __name__ == "__main__":
    raise SystemExit(main())
