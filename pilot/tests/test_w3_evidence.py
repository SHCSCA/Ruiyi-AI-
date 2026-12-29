"""W3 administrator evidence tests. Synthetic merchant records only, no external calls."""
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from test_v6_merchant_file import product, workbook
import v6_focus as focus
import w3_evidence as audit
import w3_evidence_excel as excel
import w3_evidence_reports as reports


ROOT = "/api/v2/admin/audit/evidence"
DAY = date(2026, 11, 30)
AT = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
RELEASE = focus.MIN_RELEASE + 10
PARENT = min(focus.PARENTS)
CHILD = min(focus.members(PARENT))
CTX = dict(first=DAY, last=DAY, closed_through=DAY, store_id="GOTONOVO-US", sid=1,
           scope_id="scope", batches={DAY:"published"}, release_id=RELEASE, published=AT)


def sheet(**overrides):
    return workbook(product(**{"ASIN":CHILD, "父ASIN":PARENT, **overrides}))


def side(status, amount=None):
    values = None if amount is None else dict.fromkeys(reports.MEASURES, Decimal(amount))
    return dict(values=values, received_at=AT, status=status, rows=int(amount is not None))


class AuditEndpoints(TestCase):
    def setUp(self):
        self.role = "admin"
        app = FastAPI()

        @app.middleware("http")
        async def identity(request, call_next):
            request.state.principal = SimpleNamespace(role=self.role)
            request.state.access = SimpleNamespace(allows=lambda code, admin: admin and code=="audit:read")
            return await call_next(request)

        app.include_router(audit.router)
        self.client = self.enterContext(TestClient(app))
        self.db = Mock()

        @contextmanager
        def selected(_, *, products=False):
            yield self.db, CTX, ("GOTONOVO-US", 1, "11")
        self.enterContext(patch.object(audit, "_snapshot", selected))

    def test_denied_roles_cannot_read_any_of_the_tools_or_check_files(self):
        for role in ("viewer", "operator"):
            self.role = role
            for path in ("", "/groups", "/reports", "/snapshots", "/excel"):
                response = self.client.request("POST" if path == "/excel" else "GET", ROOT + path)
                self.assertEqual(response.status_code, 403)
                self.assertIn("audit:read", response.json()["detail"])
        self.db.execute.assert_not_called()

    def test_duplicate_and_extra_scope_are_rejected(self):
        for query in ("store_id=another", "release_id=1000000001&release_id=1000000002"):
            self.assertEqual(self.client.get(ROOT + "?" + query).status_code, 422)

    def test_attachments_collapse_pages_and_expose_only_safe_evidence(self):
        self.db.transaction.return_value = nullcontext()
        self.db.execute.return_value = [
            (DAY, "brand", "independent_daily_totals_differ", AT, "ad_campaign_report", AT, "a"*64),
            (DAY, "brand", "independent_daily_totals_differ", AT, "ad_campaign_group_report", AT, "b"*64),
            (DAY - timedelta(days=1), "sp", "incomplete_recovery_summary", AT, None, None, None),
        ]
        result = self.client.get(ROOT)
        self.assertEqual(result.status_code, 200)
        one, two = result.json()["archive"]
        self.assertEqual((one["issue"], len(one["files"])), ("conflict", 2))
        self.assertEqual((two["issue"], two["in_release"], two["files"]), ("incomplete", False, []))
        self.assertEqual(result.headers["cache-control"], "no-store")

    def test_invalid_window_and_parent_fail_before_read(self):
        params = dict(day=str(DAY), release_id=RELEASE, parent_asin=PARENT,
                      campaign_id="15", group_id="19", window=9)
        self.assertEqual(self.client.get(ROOT + "/reports", params=params).status_code, 422)
        params.update(window=7, parent_asin="Z000000000")
        self.assertEqual(self.client.get(ROOT + "/reports", params=params).status_code, 403)
        self.db.execute.assert_not_called()

    def upload(self, body, mime=excel.CONTENT_TYPE):
        return self.client.post(ROOT + "/excel", params={"release_id": RELEASE},
                                content=body, headers={"Content-Type": mime})

    def test_invalid_and_cross_scope_workbooks_never_query_database(self):
        self.assertEqual(self.upload(b"incorrect", "text/plain").status_code, 415)
        self.assertEqual(self.upload(b"incorrect").status_code, 422)
        self.assertEqual(self.upload(sheet(店铺="wrong")).status_code, 403)
        self.assertEqual(self.upload(sheet(ASIN="Z000000000")).status_code, 403)
        self.assertEqual(self.upload(sheet(日期="2026-11-29")).status_code, 409)
        self.db.execute.assert_not_called()

    def test_decimal_delta_and_missing_values_survive_json(self):
        body = sheet(广告花费=Decimal("1.125"))
        values = excel.parse(body)["rows"][0]["values"]
        values["spend"] = Decimal("1.025")
        self.db.execute.return_value = [
            (DAY, CHILD, PARENT, "published", 2, 5, *(values[k] for k in excel.FIELDS))
        ]
        result = self.upload(body)
        self.assertEqual(result.status_code, 200)
        data = result.json()
        self.assertEqual(data["different"], 1)
        self.assertGreater(data["unavailable"], 0)
        self.assertEqual(data["unavailable"] + data["matched"] + 1, len(excel.FIELDS))
        self.assertEqual([item["delta"] for item in data["items"] if item["field"] == "广告花费"], ["0.100"])
        self.assertNotIn("MSKU", result.text)
        self.assertEqual(self.db.execute.call_args.args[1]["batches"], ["published"])

    def test_alternate_or_duplicate_batch_fails_closed(self):
        record = (DAY, CHILD, PARENT, "other", 2, 5, *[None for _ in excel.FIELDS])
        self.db.execute.return_value = [record]
        with self.assertRaises(ValueError):
            excel.compare(self.db, CTX, excel.parse(sheet()), 1, 50)
        record = (DAY, CHILD, PARENT, "published", 2, 5, *[None for _ in excel.FIELDS])
        self.db.execute.return_value = [record, record]
        with self.assertRaises(ValueError):
            excel.compare(self.db, CTX, excel.parse(sheet()), 1, 50)


class OriginalAmounts(TestCase):
    def test_empty_terms_are_not_a_zero_and_impressions_are_never_compared(self):
        blank = reports._row(DAY, True, side("ready","2.00"), side("empty"), AT)
        self.assertEqual(blank["reconciliation"]["status"], "empty_terms")
        self.assertTrue(all(v is None for v in blank["difference"].values()))
        row = reports._row(DAY, False, side("ready","3.00"), side("ready","0"), AT)
        self.assertEqual(row["difference"]["sales"], Decimal("3"))
        self.assertNotIn("impressions", row["difference"])
        self.assertFalse(row["reconciliation"]["allocation_allowed"])

    def test_late_archive_is_rejected(self):
        with self.assertRaises(HTTPException) as caught:
            reports._row(DAY, True, side("ready", "1"), side("empty"), AT - timedelta(seconds=1))
        self.assertEqual(caught.exception.status_code, 409)

    def test_six_reports_share_the_same_verified_group_and_window(self):
        scope = CTX["store_id"], CTX["sid"], "11"
        proof = dict(links={(DAY, "15", "19"):([CHILD], [CHILD])}, supplemental={})
        direct = dict(source_reports=dict(product=side("ready", "0"), keyword_terms=side("empty"),
                                          target_terms=side("empty")),
                      days=[dict(shared=False, product=side("ready", "0"), terms=side("empty"))])
        extra = dict(group=side("ready", "0"), keyword=side("ready", "2"), target=side("empty"))
        for report in [*direct["source_reports"].values(), *extra.values()]:
            if report["values"]:
                report["values"]["impressions"] = 1
        with patch("v6_product_terms.prepare", return_value=proof), \
             patch("v6_native_group_window.compare", return_value=direct) as call, \
             patch("v6_sp_group_references.read", return_value=(extra,"pin")):
            result = reports.reports(None, CTX, scope, DAY, PARENT, "15", "19", 14)
            self.assertEqual(call.call_args.args[6], 14)
            self.assertEqual(len(result["sources"]), 6)
            self.assertTrue(any(i["field"]=="orders" and i["delta"]==2 for i in result["issues"]))
            proof["links"][(DAY,"15","19")] = ([CHILD, "Z000000000"],[CHILD])
            with self.assertRaises(HTTPException):
                reports.reports(None, CTX, scope, DAY, PARENT, "15", "19", 14)
            call.assert_called_once()

    def test_slot_pages_cannot_disclose_unproven_objects(self):
        slots = [dict(start=str(i), products=None, campaign=[{"id":"hidden"}]) for i in range(16)]
        source = dict(profile_id="private", slots=slots, release_id=RELEASE, evidence_id="a"*64,
                      start_date=str(DAY), status="partial")
        result = reports.page_slots(source, 4, 4)
        self.assertEqual([s["round"] for s in result["items"]], [13,14,15,16])
        self.assertNotIn("private", str(result))
        self.assertNotIn("hidden", str(result))
        with patch.object(reports, "read_observations", return_value=source), self.assertRaises(HTTPException) as err:
            reports.snapshots(None, CTX, ("s",1,"11"), DAY, PARENT, "15", "19", 2, 4, "b"*64)
        self.assertEqual(err.exception.status_code, 409)
