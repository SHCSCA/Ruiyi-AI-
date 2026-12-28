"""Validate the settlement probe against representative provider responses."""
import base64
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lingxing_openapi_probe as api
import lingxing_profit_audit as audit

APP_ID = "0123456789abcdef"
TOKEN = "fixture-profit-token"
CONFIG = dict(zip(api.OPENAPI_ENV_KEYS, (APP_ID, "fixture-profit-secret", "42")))
PARENTS = {f"B0PARENT0{i}": [f"B0CHILD0{2 * i - 1:02}", f"B0CHILD0{2 * i:02}"] for i in range(1, 4)}
MSKUS = {f"M-{i}": child for i, child in enumerate((c for cs in PARENTS.values() for c in cs), 1)}
SCOPE = {"store_id": "US-FIXTURE", "lingxing_sid": 42, "end_date": "2026-11-29",
         "inventory_date": "2026-11-30", "parents": PARENTS,
         "parent_categories": dict(zip(PARENTS, ("花洒", "水龙头", "浴缸龙头")))}


def source(rows, **extra):
    return {"status": "records_returned" if rows else "empty_source",
            "records": rows, "source_rows": len(rows), **extra}


def profit_row(msku, day):
    return {"msku": msku, "asin": MSKUS[msku], "sid": "42", "countryCode": "US", "currencyCode": "USD",
            "postedDateLocale": day, "fbaSalesQuantity": 10, "fbmSalesQuantity": 0,
            "mcFbaFulfillmentFeesQuantity": 0, "fbaReturnsSaleableQuantity": 1, "fbaReturnsUnsaleableQuantity": 0,
            "refundsQuantity": 2, "totalSalesRefunds": "-23.4500", "grossProfit": "17.1001",
            "grossProfitIncome": "150", "grossRate": "0.1140", "platformFee": "-12.34",
            "fbaDeliveryFee": "-17.10", "cgUnitPrice": "3.0001", "cgTransportUnitCosts": "1.1000",
            "hasCgPriceDetail": 1, "hasCgTransportCostsDetail": 1, "order_number": "private fixture value"}


class ProfitAuditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.scope_path, self.listing_path, self.output = (self.folder / name for name in (
            "scope.json", "capture.json", "profit.json"))
        self.scope_path.write_text(json.dumps(SCOPE), encoding="utf-8")
        parent_by_child = {child: parent for parent, children in PARENTS.items() for child in children}
        listing = [{"child_asin": child, "parent_asin": parent_by_child[child], "seller_sku": msku}
                   for msku, child in MSKUS.items()]
        stock = [{"child_asin": child, "seller_sku": msku, "scope": "selected_store", "afn_fulfillable_quantity": 0}
                 for msku, child in MSKUS.items() if msku != "M-4"]
        self.listing_path.write_text(json.dumps({
            "purpose": "source_probe", "marketplace": "US", "currency": "USD", "timezone": "America/Los_Angeles",
            "sid": 42, "sources": {"listing": source(listing), "fba_inventory": source(
                stock, stock_time_basis="current_query_interval", collected_from="2026-11-30T11:00:00-08:00",
                collected_to="2026-11-30T11:00:03-08:00")}}), encoding="utf-8")
        self.calls = []
        self.modify = lambda rows: rows

    def handler(self, req):
        self.calls.append(req)
        if req.url.path == api.TOKEN_PATH:
            return httpx.Response(200, json={"code": 200, "data": {"access_token": TOKEN}})
        self.assertEqual(req.url.path, api.PROFIT_MSKU_PATH)
        body = json.loads(req.content)
        self.assertEqual(body["sids"], [42])
        self.assertEqual(body["searchField"], "seller_sku")
        self.assertEqual(body["searchValue"], sorted(MSKUS))
        self.assertIs(body["monthlyQuery"], False)
        self.assertIs(body["summaryEnabled"], False)
        self.assertEqual(body["orderStatus"], "Disbursed")
        self.assertEqual(req.headers["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn("access_token", req.url.params)

        timestamp = req.url.params["timestamp"]
        raw = (f'access_token={TOKEN}&app_key={APP_ID}&currencyCode=USD'
               f'&endDate={body["endDate"]}&length=100&monthlyQuery=false&offset={body["offset"]}'
               f'&orderStatus=Disbursed&searchField=seller_sku&searchValue=["M-1","M-2","M-3","M-4","M-5","M-6"]'
               f'&sids=[42]&startDate={body["startDate"]}&summaryEnabled=false&timestamp={timestamp}')
        decryptor = Cipher(algorithms.AES(APP_ID.encode()), modes.ECB()).decryptor()
        signed = decryptor.update(base64.b64decode(req.url.params["sign"])) + decryptor.finalize()
        self.assertEqual(signed[:32], hashlib.md5(raw.encode(), usedforsecurity=False).hexdigest().upper().encode())

        rows = [profit_row(sku, body["startDate"]) for sku in MSKUS if sku != "M-6"]
        rows[0].update(fbaSalesQuantity=4, fbmSalesQuantity=6, mcFbaFulfillmentFeesQuantity=20,
                       fbaReturnsUnsaleableQuantity=2, mcFbaDeliveryFee="-3", totalSalesAmount="170.0000",
                       platformIncome="150.0000", platformExpense="-72.0000", totalCost="-62.0000",
                       grossProfitTax="0.0000", cgPriceTotal="-34.0000", cgTransportCostsTotal="-11.0000",
                       cgOtherCostsTotal="-17.0000", totalAdsCost="-14.0000", totalFeeRefunds="2.5000")
        if body["startDate"] == "2026-10-01":
            del rows[0]["totalAdsCost"]
        rows[2].update(cgUnitPrice="0", hasCgPriceDetail=0)
        rows = self.modify(rows)
        page = {0: rows[:2], 2: rows[2:]}[body["offset"]]
        return httpx.Response(200, json={"code": 0, "data": {"total": len(rows), "records": page}})

    def cli(self, config=None):
        args = ["--scope", str(self.scope_path), "--listing-capture", str(self.listing_path),
                "--output", str(self.output)]
        client = httpx.Client(transport=httpx.MockTransport(self.handler))
        self.addCleanup(client.close)
        with (patch.dict(os.environ, CONFIG if config is None else config, clear=True),
              patch.object(audit.httpx, "Client", return_value=client),
              redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr):
            code = audit.main(args)
        return code, json.loads(stdout.getvalue() or stderr.getvalue())

    def test_90_day_report_uses_native_filters_nested_pages_and_weighted_return_rate(self):
        code, summary = self.cli()
        self.assertEqual((code, summary["windows"], summary["report_rows"], summary["profit_ready_children"]),
                         (0, 3, 15, 3))
        self.assertEqual(sum(req.url.path == api.TOKEN_PATH for req in self.calls), 1)
        self.assertEqual(len(self.calls), 7)
        report = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(report["store_id"], SCOPE["store_id"])
        source_hash = hashlib.sha256(self.listing_path.read_bytes()).hexdigest()
        self.assertEqual(report["source_sha256"], {"listing": source_hash, "stock": source_hash})
        windows = [tuple(date.fromisoformat(w[key]) for key in ("start_date", "end_date")) for w in report["windows"]]
        self.assertEqual(str(windows[0][0]), "2026-09-01")
        self.assertTrue(all((end - start).days == 29 for start, end in windows))
        self.assertEqual(str(windows[-1][-1]), SCOPE["end_date"])
        faucet = report["category_results"]["花洒"]
        self.assertEqual((faucet["sold_units"], faucet["returned_units"], faucet["return_rate_percent"]),
                         (120, 12, "10.0000"))
        self.assertEqual(faucet["totalSalesRefunds"], "-140.7000")
        self.assertEqual(report["source_rows"][0]["grossRate"], "0.1140")
        self.assertEqual(report["children"][MSKUS["M-1"]]["fba_available"], "0")
        breakdown = report["children"][MSKUS["M-1"]]["settlement_components"]
        self.assertEqual((breakdown["platform_income"], breakdown["platform_expense"], breakdown["purchase_cost"]),
                         ("450.0000", "-216.0000", "-102.0000"))
        self.assertEqual((breakdown["tax"], breakdown["fee_refunds"], breakdown["settlement_ads_cost"]),
                         ("0.0000", "7.5000", None))
        self.assertTrue(all(value is None for value in report["children"][MSKUS["M-6"]]["settlement_components"].values()))
        self.assertIn("nonpositive_cgUnitPrice", report["children"][MSKUS["M-3"]]["profit_blockers"])
        self.assertIn("unverified_fba_inventory", report["children"][MSKUS["M-4"]]["profit_blockers"])
        self.assertIsNone(report["category_results"]["浴缸龙头"]["return_rate_percent"])
        self.assertEqual(report["category_results"]["浴缸龙头"]["missing_mskus"], ["M-6"])
        self.assertNotIn("private fixture value", self.output.read_text(encoding="utf-8"))
        self.assertNotIn("sid", summary)

    def test_scope_and_duplicates_fail_without_a_profit_result(self):
        self.modify = lambda rows: [dict(rows[0], currencyCode="EUR"), *rows[1:]]
        code, summary = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("美元", summary["reason"])
        self.assertFalse(self.output.exists())
        self.modify = lambda rows: [rows[0], rows[0], *rows[2:]]
        code, summary = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("重复", summary["reason"])
        self.assertFalse(self.output.exists())

    def test_missing_configuration_does_not_fetch_or_create_evidence(self):
        code, summary = self.cli(config={})
        self.assertEqual((code, summary["status"]), (2, "pending_configuration"))
        self.assertFalse(self.calls)
        self.assertFalse(self.output.exists())
