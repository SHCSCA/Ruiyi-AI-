"""Synthetic SP receipts and a read-only SQL double. Never contacts a warehouse."""
from __future__ import annotations

import gzip
import io
from contextlib import redirect_stdout
from dataclasses import astuple
from datetime import date, datetime, timezone
from decimal import Decimal as D
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import v6_sp_gap_audit as audit
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical, digest, scope_of

DAY = date(2026, 12, 12)
AT = datetime(2026, 12, 13, 18, tzinfo=timezone.utc)
PROFILE = "972539123456789"
STORE = "private-demo"
ROLES = audit.ROLES


def values(cost, clicks=1, orders=0, sales="0"):
    return dict(cost=D(cost), clicks=clicks, orders=orders, sales=D(sales), units=orders)


def manifest(data, window=7, day=DAY):
    grain = dict(ad_type="SP", profile_id=PROFILE, currency="USD", zone=PT.key,
                 window_days=window, fields=list(audit.FIELDS))
    selected = {role: dict(batch_id=digest(role), source="extracted" if role == "placement" else "response",
                           state="captured", pages=1, received=len(data[role]), expected=len(data[role]),
                           version="private-version", received_pt=AT.astimezone(PT).isoformat())
                for role in ROLES}
    inputs = dict(batches={r: x["batch_id"] for r, x in selected.items()}, issues={}, window_days=window)
    check = digest(canonical([STORE, digest(canonical(grain)), audit.reports.KIND, str(day), str(day), inputs]))
    outcome, computed = audit.reports.compare(data)
    return dict(check_id=check, first=str(day), last=str(day), grain=grain, kind=audit.reports.KIND,
                selected=selected, issues={}, extracted=["placement"], scope_only=True,
                full_coverage=False, outcome=outcome, **computed)


def historical(day):
    # Control totals only. All campaign distributions here are synthetic.
    early = day.day == 6
    gaps = ["1.80", "1.30", "1.20", "0.03"] if early else ["2.40", "1.89", "1.85", "1.45", "1.14", "0.80", "0.03"]
    common, absent = (145, 5) if early else (141, 14)
    search = {f"private-{n}": values("0", 0) for n in range(common)}
    search["private-0"] = values("2229.77", 1488, 85, "8274.89") if early else values("1814.20", 1172, 66, "7106.08")
    placement = {**search, **{f"absent-{n}": values("0", 0) for n in range(absent)}}
    for i, cost in enumerate(gaps, 1):
        placement[f"private-{i}"] = values(cost)
    if not early:
        placement["private-8"] = values("0", 0, 2, "200")
        placement["private-9"] = values("0", 0, 2, "274.95")
    product = dict(placement)
    if not early:
        product["private-10"] = values("0", 0, 1, "40")
        product["private-11"] = values("0", 0, 1, "40.48")
    return manifest(dict(placement=placement, product=product,
                         keyword={"private-0": search.pop("private-0")}, target=search), day=day)


def fake_database():
    # One campaign with opposing group differences that disappear at campaign grain.
    raw_values = {"placement": [(None, "3", 2)], "product": [("private-A", "2", 1), ("private-B", "1", 1)],
                  "keyword": [("private-A", "1", 1)], "target": [("private-B", "2", 1)]}
    cid = "private-campaign"
    data = {r: {cid: audit.reports.total(values(n, clicks) for _, n, clicks in amounts)}
            for r, amounts in raw_values.items()}
    doc = manifest(data)
    stored = {k: v for k, v in doc.items() if k not in ("check_id", "first", "last", "kind", "outcome")}
    doc = {k: v for k, v in doc.items() if k != "differences"}
    batches, replies = [], []
    for role in ROLES:
        endpoint = audit.reports.ROUTES[role]
        req = dict(report_date=str(DAY), sid=123, show_detail=1, offset=0)
        if role in ("keyword", "target"):
            req["target_type"] = role
        scope = scope_of(endpoint, req)
        lines = []
        for group, cost, clicks in raw_values[role]:
            row = {k: 0 for k in audit.facts.METRICS}
            row.update(campaign_id=cid, profile_id=PROFILE, report_date=str(DAY), cost=D(cost), clicks=clicks)
            if role == "placement":
                row["placement_type"] = "private-location"
            elif role == "product":
                row.update(ad_group_id=group, ad_id="private-ad", asin="private-product", sku="private-sku")
            else:
                row.update(ad_group_id=group, query="private-query", match_type="EXACT",
                           target_text="private-target", target_id="private-key")
            lines.append(row)
        n = len(lines)
        e = doc["selected"][role]
        e.update(received=n, expected=n)
        batch = audit.reports.Batch(digest(role), endpoint, digest(canonical(scope)), scope, 123, "USD",
                                    e["version"], AT, e["source"], "captured", True, n, n, 1, False)
        batches.append(astuple(batch))
        body = canonical(lines if batch.source == "extracted" else dict(code=0, total=n, data=lines)).encode()
        zipped = gzip.compress(body)
        sums = [data[role][cid][k] for k in audit.FIELDS]
        replies += [MagicMock(**{"fetchall.return_value": [(1, req, n, n, n, n, AT)]}),
                    MagicMock(**{"fetchall.return_value": [(PROFILE, cid, n, *sums)]}),
                    [(1, req, digest(canonical(req)), AT, n, n, True, digest(body), zipped)],
                    MagicMock(**{"fetchall.return_value": [(1, req, digest(body), zipped, n)]}),
                    MagicMock(**{"fetchone.return_value": (n, 0)}),
                    MagicMock(**{"fetchone.return_value": None})]
    responses = [MagicMock(), MagicMock(**{"fetchone.return_value": (stored, AT, 123)}),
                 MagicMock(**{"fetchall.return_value": batches}), *replies]
    db = MagicMock()
    db.execute.side_effect = responses
    return doc, db, responses


class Summary(unittest.TestCase):
    def test_controls_and_no_private_fields(self):
        for d, gap, missing, count, sales in [(6, "4.33", 5, 4, "0"), (12, "9.56", 14, 7, "474.95")]:
            doc = historical(DAY.replace(day=d))
            result = audit.audit(doc)
            self.assertEqual(result["level"], "saved_summary")
            self.assertFalse(result["full_coverage"])
            self.assertNotIn("cases", result)
            gap_report = result["pairs"]["placement_minus_search"]
            self.assertEqual(gap_report["reported_delta"]["cost"], D(gap))
            self.assertEqual(gap_report["common_delta"]["sales"], D(sales))
            self.assertEqual(gap_report["not_returned_right"], missing)
            self.assertEqual(gap_report["cost_difference_campaigns"], count)
            self.assertTrue(gap_report["only_zero_cost_on_reported_sides"])
            self.assertEqual(sum(x["clicks"] for x in gap_report["common_cost_deltas"]), count)
            self.assertEqual(result["pairs"]["placement_minus_product"]["reported_delta"]["sales"],
                             0 if d == 6 else D("-80.48"))
            for secret in ("private-", "absent-", PROFILE, digest("target"), doc["check_id"], "campaign_id"):
                self.assertNotIn(secret, canonical(result))

    def test_tampered_summary_never_accepted(self):
        for key in ("clicks", "cost"):
            doc = historical(DAY)
            doc["totals"]["search"][key] += 1
            with self.assertRaisesRegex(audit.AuditError, "search_sum"):
                audit.audit(doc)
        doc = historical(DAY)
        doc["comparisons"]["placement_minus_search"]["cost_differences"][0]["cost_delta"] += 1
        with self.assertRaisesRegex(audit.AuditError, "cost_components"):
            audit.audit(doc)

    def test_disjoint_changes_do_not_attribute_all_order_gaps_to_clicks(self):
        left = dict(a=values("2", 2), b=values("2", 2, 2, "10"), c=values("1", 1, 1, "3"),
                    d=values("1"), e=values("0", 0), f={**values("1"), "sales": None})
        right = {k: values("1") for k in left if k != "e"}
        groups = audit._movements(left, right)
        self.assertTrue(all(v["count"] == 1 for v in groups.values()))
        self.assertEqual(groups["traffic_only"]["net"]["orders"], 0)
        self.assertEqual(groups["both"]["net"]["sales"], 10)
        self.assertEqual(groups["attribution_only"]["net"]["sales"], 3)
        self.assertIsNone(groups["unknown"]["net"]["sales"])

    def test_empty_intersection_and_paid_single_side(self):
        ledger = audit.Ledger()
        for role, cid, n in (("placement", "A", "2"), ("product", "A", "2"),
                             ("keyword", "B", "1"), ("target", "B", "1")):
            ledger.add(role, cid, None if role == "placement" else "G", (1, 1), values(n))
        result = audit.audit(manifest(ledger.campaign))
        audit._detail(ledger, result)
        x = result["pairs"]["placement_minus_search"]
        self.assertEqual(x["reported_delta"]["cost"], 0)
        self.assertIsNone(x["common_delta"]["cost"])
        self.assertIsNone(x["one_sided_net"]["cost"])
        self.assertEqual(x["buckets"]["left_only"]["nonzero_cost"], 1)
        self.assertEqual(x["buckets"]["right_only"]["totals"]["cost"], 2)
        self.assertIsNone(result["cases"][0]["values"]["search"])
        self.assertIsNone(result["cases"][1]["values"]["placement"])
        self.assertEqual(result["outcome"], "different")

    def test_no_window_fallback_or_missing_side_imputation(self):
        ledger = audit.Ledger()
        for role in ROLES:
            ledger.add(role, "A", None if role == "placement" else "G", (1, 1),
                       values("2" if role in ("placement", "product") else "1"))
        ledger.campaign["placement"]["A"]["sales"] = None
        ledger.add("placement", "F", None, (1, 2), values("0", 0))
        out = audit.audit(manifest(ledger.campaign, window=1))
        audit._detail(ledger, out)
        p = out["pairs"]["placement_minus_search"]
        self.assertEqual(p["buckets"]["left_only"]["zero_cost"], 1)
        self.assertIsNone(p["buckets"]["right_only"]["totals"]["cost"])
        self.assertIsNone(p["common_delta"]["sales"])
        self.assertTrue(out["incomplete_metrics"])

    def test_cli_does_not_echo_bad_input(self):
        out = io.StringIO()
        with redirect_stdout(out), patch.object(audit, "connect") as connect, \
                patch.object(Path, "read_text", return_value='{"private-query":1, "private-query":2}'):
            self.assertEqual(audit.main(["--receipt", "private-path"]), 2)
        connect.assert_not_called()
        self.assertNotIn("private-", out.getvalue())


class Replay(unittest.TestCase):
    def test_raw_rows_and_offsetting_groups_remain_visible(self):
        doc, db, _ = fake_database()
        result = audit.audit(doc, db=db, store=STORE)
        self.assertEqual(result["level"], "pinned_pg_replay")
        self.assertEqual(result["outcome"], "matched")
        self.assertEqual(result["group_outcome"], "different")
        self.assertEqual(result["group_common_movements"]["traffic_only"]["count"], 2)
        self.assertEqual(result["group_exceptions"], 2)
        case = result["cases"][0]
        self.assertEqual(case["exceptions"], {})
        self.assertEqual([x["exceptions"]["product_minus_search"]["cost"] for x in case["group_exceptions"]], [1,-1])
        self.assertEqual(case["group_exceptions"][1]["first_rows"]["product"], dict(page=1, row=2, rows=1))
        self.assertNotIn("placement", case["group_exceptions"][0]["values"])
        self.assertEqual(result["search_branches"]["both"], 1)
        for secret in ("private-", PROFILE, "campaign_id", "batch_id", "check_id", "request", "query"):
            self.assertNotIn(secret, canonical(result))
        sql = [str(c.args[0]).strip() for c in db.execute.call_args_list]
        self.assertIn("READ ONLY", sql[0])
        self.assertTrue(all(s.startswith(("WITH", "SELECT")) for s in sql[1:]))
        self.assertEqual(sum("jsonb_populate_record" in s for s in sql), 4)

    def test_never_fall_back_on_missing_or_drifted_snapshot(self):
        doc, db, response = fake_database()
        with self.assertRaisesRegex(audit.AuditError, "snapshot_key"):
            audit.audit(doc, db=db, store="another-store")
        self.assertEqual(db.execute.call_count, 1)
        doc, db, response = fake_database()
        response[1].fetchone.return_value = None
        with self.assertRaisesRegex(audit.AuditError, "snapshot_not_found"):
            audit.audit(doc, db=db, store=STORE)

    def test_digest_ods_and_projection_mismatches_are_blocking(self):
        for point in ("hash", "body", "ods", "typed", "campaign"):
            doc, db, response = fake_database()
            if point in ("hash", "body"):
                row = list(response[5][0])
                row[6 if point == "hash" else 7] = False if point == "hash" else digest("changed")
                response[5][0] = tuple(row)
            elif point == "ods":
                response[7].fetchone.return_value = (1, 1)
            elif point == "typed":
                response[8].fetchone.return_value = (1, 1)
            else:
                response[4].fetchall.return_value = [(PROFILE, "other", 1, 2, 3, 0, 0, 0)]
            with self.subTest(point=point), self.assertRaises((audit.AuditError, InvalidEvidence)):
                audit.audit(doc, db=db, store=STORE)


if __name__ == "__main__":
    unittest.main()
