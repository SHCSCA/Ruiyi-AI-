"""Synthetic PG rows exercise the production selectors. No connection or collector."""
from dataclasses import astuple, replace
from datetime import date, timedelta
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import patch

from lx_collect_routes import Job, PATHS
from lx_contract import V3_VERSION, strict_loads
import v6_ad_routes as ads
import v6_focus as focus
import v6_focus_channels_ads as subject
from v6_data_routes import public
from v6_metrics import InvalidEvidence, VERSION, bounds
from v6_product_channels import aggregate
from v6_release import manifest_hash
from v6_store import Page, canonical, digest, inspect_batch, scope_of


SHOP, SID, PROFILE = SCOPE = ("GOTONOVO-US", 37, "1234567891234567891")
DAY = date(2026, 12, 19)
TODAY = DAY + timedelta(days=1)
AT = bounds(TODAY)[0] + timedelta(hours=5)
PARENT = "B0QA000031"
A, B, C = sorted(focus.members(PARENT))
VERSION3 = VERSION + "+" + V3_VERSION
FOREIGN = "B0ZZZZZZZZ"


def allocation(asin=A, n=1, **changes):
    return dict(dict(profile_id=int(PROFILE), report_date=str(DAY), campaign_id=1001, ad_group_id=2002,
                     asin=asin, sku="private-"+str(n), divide_asin_md5=f"{n:032x}", percent=D("0.25"),
                     spends=D("2.123456"), sales=D("8.987654"), orders=D("0.123456"),
                     same_orders=0, same_sales=0, same_units_sold=0, transaction_uuid=None,
                     department_id=101, impressions=D("12.023"), clicks=D("0.45"), units_sold=D("0.123456")),
                **changes)


def sd_row(asin=A, n=1, **changes):
    row = {f"{field}_{window}d":None for window in (1, 7, 14, 30)
           for field in ("orders", "units", "sales", "same_orders", "same_sales")}
    row.update(profile_id=int(PROFILE), report_date=str(DAY), campaign_id=1001, ad_group_id=2002,
               ad_id=8000+n, asin=asin, sku="sd-private", tactic="T00020", cost=D("1.20"), sales=7,
               orders=1, units=2, clicks=3, impressions=20, view_impressions=18,
               orders_7d=99, sales_7d=999, same_sales=2, same_orders=1,
               attributed_orders_new_to_brand_14d=1, attributed_sales_new_to_brand_14d=7,
               attributed_units_ordered_new_to_brand_14d=2)
    return {**row, **changes}


class ChannelReports(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus, "active", return_value=True))
        self.enterContext(patch.object(focus, "independent", return_value=True))
        self.enterContext(patch.object(subject, "bound", return_value=SCOPE))
        self.ctx = dict(store_id=SHOP, sid=SID, stage="preview", release_kind="focus",
                        release_id=focus.MIN_RELEASE+22, scope_id=focus.data_scope(SID),
                        first=DAY, last=TODAY, closed_through=DAY, published=AT+timedelta(minutes=5),
                        batches={d:digest("product"+str(d)) for d in (DAY, TODAY)})
        self.ctx["manifest_sha256"] = manifest_hash("preview", SHOP, self.ctx["scope_id"], self.ctx["batches"])
        self.batches, self.pages, self.records, self.sql = [], {}, {}, []
        self.sd_schema = {}
        self.verified = True
        self.prices = {k:(D("1"), D("1.12"), D("3"), D("6"), D("1.2"), D("7")) for k in (A, B, C)}
        self.product_rows = []

    def receipt(self, ep, rows=(), day=DAY, at=AT, sd_schema=None, **changes):
        job = Job(ep, SID, str(day), PROFILE)
        query = job.request(1000, 1, 0, None)
        scope = dict(scope_of(job.path, query), profile_id=PROFILE)
        bid = digest(job.path+str(day)+str(len(self.batches)))
        b = ads.Candidate(bid, job.path, digest(canonical(scope)), scope, SID, "USD", VERSION3, at,
                          "response", "captured" if rows else "empty", True, len(rows), len(rows), 1, False)
        b = replace(b, **changes)
        self.batches.append((b, day))
        self.pages[b.batch_id] = (b.batch_id, 1, query, len(rows), len(rows), at, len(rows), len(rows))
        self.records[b.batch_id] = rows
        self.sd_schema[b.batch_id] = sd_schema
        return b.batch_id

    def execute(self, sql, args):
        self.sql.append(sql)
        self.assertNotIn("body_gzip", sql)
        if "FROM v6.sys_batch" in sql:
            store, sid, endpoints, first, last, cutoff, sealed = args
            self.assertEqual((store, sid, cutoff), (SHOP, SID, sealed))
            self.assertTrue(set(endpoints) <= {PATHS[41], PATHS[21]})
            rows = []
            for b, d in self.batches:
                if b.endpoint not in endpoints or not first <= d <= last or b.received_at > cutoff:
                    continue
                if b.endpoint == PATHS[21] and b.state == "captured":
                    # Model the SQL review guard, including its absence on
                    # historical batches. It must not exclude the newest
                    # record before ranking, which would revive an older one.
                    self.assertIn("sd_schema", sql)
                    self.assertIn("sd-product/1", sql)
                    b = replace(b, blocking=b.blocking or self.sd_schema[b.batch_id] != "sd-product/1")
                rows.append((*astuple(b), d))
            return rows
        if "FROM v6.ods_response p CROSS JOIN LATERAL" in sql:
            self.assertIn("WHERE p.batch_id=ANY(%s::text[])",sql)
            self.assertIn("o.batch_id=p.batch_id AND o.page_no=p.page_no",sql)
            self.assertIn("count(o.row_no)",sql)
            self.assertIn("max(o.row_no)",sql)
            return [self.pages[bid] for bid in args[0]]
        if "FROM origin p GROUP BY p.bid" in sql:
            self.assertEqual(args[1], PROFILE)
            return [(r["bid"], len(self.records[r["bid"]]), self.verified, True) for r in strict_loads(args[0])]
        if "FROM v6.focus_release_day" in sql:
            self.assertIn("v6.focus_product_daily", sql)
            self.assertIn("d.parent_asin=ANY", sql)
            return self.product_rows
        self.assertEqual(sql, subject._ROWS)
        self.assertIn("->>'asin'=ANY", sql)
        ids, children = args
        self.assertTrue(set(children) <= focus.members(PARENT))
        return [(bid, 1, i, len(self.records[bid]), self.pages[bid][5], canonical(item))
                for bid in ids for i, item in enumerate(self.records[bid], 1) if item["asin"] in children]

    def ledger(self, child=A, dates=(DAY,)):
        rows, self.product_rows = [], []
        for day in dates:
            for asin in ((child,) if child else (A, B, C)):
                common = (day, PARENT, asin, self.ctx["batches"][day], AT)
                sb, sbv, sb_sales, sbv_sales, sd, sd_sales = self.prices[asin]
                self.product_rows.append((*common, *self.prices[asin]))
                rows.append((*common, D("1"), D("2"), D(0), D(0), sd, sd_sales, sb, sb_sales, sbv, sbv_sales))
        return aggregate(self.ctx, dates[0], dates[-1], PARENT, child, "ALL", rows)

    def result(self, child=A, dates=(DAY,)):
        return subject.read(self, self.ctx, self.ledger(child, dates))

    def test_real_daily_selector_uses_only_authorized_v3_originals(self):
        b = self.receipt(41, [allocation()])
        self.receipt(21)
        self.assertEqual(subject.selected(self, self.ctx, SCOPE, 41, [DAY])[DAY].batch_id, b)
        self.assertEqual(subject.selected(self, self.ctx, SCOPE, 21, [DAY])[DAY].state, "empty")
        self.assertEqual(subject.selected(self, self.ctx, SCOPE, 41, [TODAY]), {})
        self.assertTrue(any("divide_asin_md5" in query for query in self.sql))
        for scope, ep, dates in ((SCOPE, 13, [DAY]), (SCOPE, 41, [DAY, DAY]), (SCOPE, 41, [DAY-timedelta(days=1)]),
                                 ((SHOP, SID, "13"), 21, [DAY])):
            with self.assertRaises(InvalidEvidence):
                subject.selected(self, self.ctx, scope, ep, dates)
        with self.assertRaises(InvalidEvidence):
            subject.selected(self, dict(self.ctx, manifest_sha256=digest("stale")), SCOPE, 41, [DAY])

    def test_contradictory_latest_receipt_never_rolls_back_to_a_previous_success(self):
        self.receipt(41, [allocation()])
        for changes in (dict(source="extracted"), dict(state="partial"), dict(batch_id="invalid"),
                        dict(version="unknown"), dict(scope_id="0"*64), dict(sid=41), dict(currency="CAD"),
                        dict(expected=5), dict(verified=False), dict(pages=2), dict(blocking=True)):
            with self.subTest(changes=changes):
                self.receipt(41, [allocation()], at=AT+timedelta(minutes=1), **changes)
                self.assertFalse(subject.selected(self, self.ctx, SCOPE, 41, [DAY]))
                self.assertEqual(self.result()["days"][0]["brand"]["status"], "unverified")
                self.batches.pop()
        self.verified = False
        self.assertFalse(subject.selected(self, self.ctx, SCOPE, 41, [DAY]))

    def test_archived_identical_contract_only_for_verified_rollup_and_empty_sd(self):
        from lx_contract import V2_VERSION
        from unittest.mock import patch
        v=VERSION+"+"+V2_VERSION
        self.receipt(41,[allocation()],version=v)
        self.receipt(21,version=v)
        self.assertEqual(subject.selected(self,self.ctx,SCOPE,41,[DAY])[DAY].state,"captured")
        self.assertEqual(subject.selected(self,self.ctx,SCOPE,21,[DAY])[DAY].state,"empty")
        with patch.object(subject,"endpoint_contract",side_effect=[{"type":"changed"},{"type":"prior"}]):
            self.assertEqual(subject.selected(self,self.ctx,SCOPE,41,[DAY]),{})

    def test_product_brand_amounts_keep_raw_fractional_values_and_do_not_multiply_percent(self):
        self.receipt(41, [allocation(), allocation(A, 2, spends=0, orders=D("0.250000"), sales=0),
                          allocation(FOREIGN, 3, spends=5000), allocation(B, 4, spends=300)])
        self.receipt(21)
        result = self.result()
        d = public(result)["days"][0]
        brand = d["brand"]
        self.assertEqual(brand["basis"], "allocation_reference")
        self.assertEqual((brand["status"], brand["rows"], brand["matched_children"]), ("different", 2, 1))
        self.assertEqual((brand["cost"], brand["sales"], brand["orders"]), ("2.123456", "8.987654", "0.373456"))
        self.assertEqual((brand["product_cost"], brand["product_sales"]), ("2.12", "9"))
        self.assertEqual((brand["cost_difference"], brand["sales_difference"]), ("-0.003456", "0.012346"))
        self.assertEqual((d["sd"]["basis"], d["sd"]["status"], d["sd"]["product_cost"]),
                         ("product_ad", "empty", "1.2"))
        self.assertIsNone(d["sd"]["cost"])
        self.assertEqual(result, self.result())
        self.assertRegex(result["evidence_id"], "^[0-9a-f]{64}$")
        for k in (FOREIGN, PROFILE, "private-", "campaign_id", "ad_group_id", "divide_asin_md5", "batch_id"):
            self.assertNotIn(k, str(result))

    def test_do_not_compare_parent_to_partial_details_or_net_out_siblings(self):
        self.receipt(41, [allocation(A, spends=D("2.00"), sales=9), allocation(B, 2, spends=D("2.24"), sales=9)])
        cell = self.result(None)["days"][0]["brand"]
        self.assertEqual((cell["status"], cell["children"], cell["matched_children"], cell["compared"],
                          cell["different"]), ("partial", 3, 2, 2, 2))
        self.assertEqual((cell["cost"], cell["product_cost"]), (D("4.24"), D("6.36")))
        self.assertIsNone(cell["cost_difference"])
        self.assertIsNone(cell["sales_difference"])
        self.receipt(41, [allocation(A, spends=D("2.00"), sales=9), allocation(B, 2, spends=D("2.24"), sales=9),
                          allocation(C, 3, spends=D("2.12"), sales=9)], at=AT+timedelta(seconds=1))
        full = self.result(None)["days"][0]["brand"]
        self.assertEqual((full["status"], full["different"], full["cost_difference"]), ("different", 2, D(0)))
        self.prices[B] = (None, *self.prices[B][1:])
        cell = self.result(None)["days"][0]["brand"]
        self.assertEqual((cell["status"], cell["matched_children"], cell["compared"]), ("partial", 3, 2))
        self.assertIsNone(cell["product_cost"])
        self.assertIsNone(cell["sales_difference"])

    def test_empty_no_match_missing_and_unverified_sd_are_distinct(self):
        self.receipt(41, [allocation(B)])
        self.receipt(21, [allocation()])
        self.receipt(41, day=TODAY)
        first, last = self.result(dates=(DAY, TODAY))["days"]
        for cell, status, count in ((first["brand"], "no_match", 0), (first["sd"], "unverified", None),
                                    (last["brand"], "empty", 0), (last["sd"], "missing", None)):
            self.assertEqual((cell["status"], cell["rows"]), (status, count))
            for field in ("cost", "sales", "orders", "cost_difference", "sales_difference"):
                self.assertIsNone(cell[field])
        self.assertTrue(last["brand"]["intraday"])
        self.assertFalse(subject.selected(self, self.ctx, SCOPE, 21, [DAY]))

    def test_intraday_period_and_zero_prices_are_explicit(self):
        self.receipt(41, [allocation(spends=D("2.12"), sales=9, orders=0)])
        self.receipt(41, [allocation(report_date=str(TODAY), spends=0, sales=0, orders=0)], day=TODAY)
        first, last = self.result(dates=(DAY, TODAY))["days"]
        self.assertEqual((first["brand"]["status"], first["brand"]["different"]), ("matched", 0))
        self.assertEqual((last["brand"]["cost"], last["brand"]["orders"]), (0, 0))
        self.assertEqual((last["brand"]["status"], last["brand"]["cost_difference"]), ("intraday", None))
        self.assertTrue(last["brand"]["intraday"])

    def test_reviewed_v3_display_ads_use_only_authorized_default_measures(self):
        self.receipt(41, [allocation()])
        bid = self.receipt(21, [sd_row(cost=D("0.60"), sales=2), sd_row(A, 2, tactic="T00030", cost=D("0.60"),
                            sales=5, orders=2), sd_row(B, 3, sales=400), sd_row(FOREIGN, 4, sales=800)],
                           sd_schema="sd-product/1")
        self.assertEqual(subject.selected(self, self.ctx, SCOPE, 21, [DAY])[DAY].batch_id, bid)
        data = public(self.result())
        cell = data["days"][0]["sd"]
        self.assertEqual((cell["basis"], cell["endpoint_id"], cell["status"]), ("product_ad", 21, "matched"))
        self.assertEqual((cell["rows"], cell["children"], cell["matched_children"]), (2, 1, 1))
        self.assertEqual((cell["cost"], cell["sales"], cell["orders"]), ("1.20", "7", "3"))
        self.assertEqual(D(cell["cost_difference"]), 0)
        self.assertEqual(D(cell["sales_difference"]), 0)
        self.assertEqual(data["days"][0]["brand"]["cost"], "2.123456")
        for text in (PROFILE, FOREIGN, "sd-private", "T00030", "ad_group_id", "ad_id", "sales_7d"):
            self.assertNotIn(text, str(data))

    def test_canonical_sd_receipt_passes_the_warehouse_review_before_display(self):
        def inspect(row):
            job = Job(21, SID, str(DAY), PROFILE)
            raw = canonical(dict(code=0, data=[row], total=1)).encode()
            page = Page.parse(dict(**job.scope, request=job.request(1000, 1, 0, None), sha256=digest(raw),
                                   total=1, page=1, observed=AT.isoformat(), status="complete",
                                   records=1, capture_state="complete"), raw)
            return inspect_batch([page], SID, version=V3_VERSION)[4:]
        row = sd_row()
        self.assertEqual(len(row), 40)
        status, issues = inspect(row)
        self.assertEqual((status, issues["blocking"], issues.get("sd_schema")), ("captured", [], "sd-product/1"))
        self.receipt(21, [row], sd_schema=issues["sd_schema"], state=status)
        self.assertEqual(self.result()["days"][0]["sd"]["status"], "matched")
        broken = sd_row(sales=None)
        status, issues = inspect(broken)
        self.assertEqual(status, "quarantine")
        self.assertNotIn("sd_schema", issues)
        self.receipt(21, [broken], at=AT+timedelta(minutes=1), state=status, blocking=True)
        self.assertEqual(self.result()["days"][0]["sd"]["status"], "unverified")

    def test_unreviewed_sd_never_revives_old_day_or_exposes_quarantine(self):
        from lx_contract import V2_VERSION
        self.receipt(21, [sd_row()], sd_schema="sd-product/1")
        for change in (dict(sd_schema=None), dict(sd_schema="sd-product/unknown"), dict(state="quarantine"),
                       dict(version=VERSION+"+"+V2_VERSION), dict(source="extracted"), dict(blocking=True),
                       dict(verified=False), dict(pages=2), dict(expected=2), dict(state="partial")):
            with self.subTest(change=change):
                patch_batch = {"sd_schema":"sd-product/1", **change}
                self.receipt(21, [sd_row()], at=AT+timedelta(seconds=1), **patch_batch)
                self.assertFalse(subject.selected(self, self.ctx, SCOPE, 21, [DAY]))
                cell = self.result()["days"][0]["sd"]
                self.assertEqual((cell["status"], cell["rows"], cell["cost"]), ("unverified", None, None))
                self.batches.pop()
        self.assertNotIn(subject._ROWS, self.sql)

    def test_sd_zero_has_a_real_row_whereas_unmatched_has_no_amount(self):
        self.receipt(21, [sd_row(cost=0, sales=0, orders=0)], sd_schema="sd-product/1")
        self.receipt(21, [sd_row(B, report_date=str(TODAY))], day=TODAY, sd_schema="sd-product/1")
        first, last = self.result(dates=(DAY, TODAY))["days"]
        zero, blank = first["sd"], last["sd"]
        self.assertEqual((zero["status"], zero["rows"], zero["cost"], zero["orders"]), ("different", 1, 0, 0))
        self.assertEqual((zero["cost_difference"], zero["sales_difference"]), (D("1.2"), D(7)))
        self.assertEqual((blank["status"], blank["rows"], blank["intraday"]), ("no_match", 0, True))
        for field in ("cost", "sales", "orders", "cost_difference", "sales_difference"):
            self.assertIsNone(blank[field])
        current = self.result(B, (TODAY,))["days"][0]["sd"]
        self.assertEqual((current["status"], current["cost"], current["cost_difference"]), ("intraday", D("1.20"), None))

    def test_sd_partial_parent_never_compares_sibling_subtotal_to_full_amount(self):
        self.receipt(21, [sd_row(), sd_row(B, 2)], sd_schema="sd-product/1")
        x = self.result(None)["days"][0]["sd"]
        self.assertEqual((x["status"], x["cost"], x["product_cost"], x["matched_children"], x["children"]),
                         ("partial", D("2.40"), D("3.6"), 2, 3))
        self.assertIsNone(x["cost_difference"])
        self.assertIsNone(x["sales_difference"])

    def test_sd_corrupt_row_or_duplicate_discards_only_the_affected_report(self):
        self.receipt(41, [allocation()])
        for attrs in (dict(ad_id=8001), dict(ad_id=0), dict(ad_id="8002"), dict(profile_id=3), dict(campaign_id=0),
                      dict(ad_group_id=0), dict(report_date=str(TODAY)), dict(sid=9), dict(currency="CAD"),
                      dict(sponsored_type="SP"), dict(sku="  "), dict(tactic=""), dict(tactic="T00099"),
                      dict(cost=-1), dict(sales="2"),
                      dict(orders=D(".5")), dict(units=None), dict(view_impressions=None), dict(clicks=False),
                      dict(impressions=D("0.01")), dict(sales=None), dict(cost=None), dict(orders=None)):
            with self.subTest(attrs=attrs):
                self.receipt(21, [sd_row(), sd_row(A, 2, **attrs)], sd_schema="sd-product/1")
                d = self.result()["days"][0]
                self.assertEqual(d["brand"]["cost"], D("2.123456"))
                self.assertEqual((d["sd"]["status"], d["sd"]["cost"], d["sd"]["rows"]), ("unverified", None, None))
                self.batches.pop()

    def test_bad_allocations_never_leak_sibling_values_or_create_partial_totals(self):
        for changes in (dict(profile_id=3), dict(sid=2), dict(report_date=str(TODAY)), dict(percent=D("1.01")),
                        dict(spends=None), dict(spends="2.0"), dict(sales=-1), dict(orders=False),
                        dict(orders=None), dict(divide_asin_md5="bad"), dict(sku="   "), dict(ad_group_id=0),
                        dict(divide_asin_md5=f"{1:032x}"), dict(sku="private-1")):
            with self.subTest(changes=changes):
                self.receipt(41, [allocation(), allocation(A, 2, **changes)])
                cell = self.result()["days"][0]["brand"]
                self.assertEqual((cell["status"], cell["rows"], cell["cost"]), ("unverified", None, None))
                self.batches.clear()

    def test_cutoff_prevents_cross_day_and_unpublished_receipts(self):
        self.receipt(41, [allocation()], at=AT-timedelta(days=1))
        self.assertEqual(self.result()["days"][0]["brand"]["status"], "unverified")
        self.receipt(41, [allocation()], at=AT+timedelta(minutes=7))
        self.assertFalse(subject.selected(self, self.ctx, SCOPE, 41, [DAY]))
        self.assertIn(DAY, subject.selected(self, self.ctx, SCOPE, 41, [DAY], through=AT+timedelta(minutes=8)))
        self.receipt(41, [allocation()], at=AT+timedelta(minutes=7))
        self.assertFalse(subject.selected(self, self.ctx, SCOPE, 41, [DAY], through=AT+timedelta(minutes=8)))

    def test_year_is_a_bounded_set_read_without_scanning_ad_rows_for_unknown_days(self):
        dates = [TODAY-timedelta(days=i) for i in reversed(range(365))]
        batches = {day:digest("product-"+str(day)) for day in dates}
        self.ctx.update(first=dates[0], batches=batches,
                        manifest_sha256=manifest_hash("preview", SHOP, self.ctx["scope_id"], batches))
        result = self.result(dates=dates)
        self.assertEqual([r["day"] for r in result["days"]], dates)
        self.assertEqual(len(self.sql), 3)  # Product, #41, #21. No day-by-day requests.
        self.assertTrue(all(r["brand"]["status"] == r["sd"]["status"] == "missing" for r in result["days"]))
        self.assertTrue(all(r["brand"]["cost"] is None for r in result["days"]))

    def test_evidence_distinguishes_acknowledged_empty_days_from_a_changed_receipt(self):
        self.receipt(21)
        initial = self.result()
        self.receipt(21, at=AT+timedelta(seconds=1))
        updated = self.result()
        self.assertNotEqual(initial["evidence_id"], updated["evidence_id"])
        self.assertEqual(updated["days"][0]["sd"]["status"], "empty")
        self.assertEqual(updated["through"], self.ctx["published"])
        self.assertNotEqual(updated["evidence_id"], self.result(B)["evidence_id"])

    def test_rejected_product_day_or_amount_stops_before_reading_ad_rows(self):
        data = self.ledger()
        data["days"][0]["channels"]["SB"]["cost"] += 1
        with self.assertRaises(InvalidEvidence):
            subject.read(self, self.ctx, data)
        data = self.ledger()
        self.product_rows += self.product_rows
        with self.assertRaises(InvalidEvidence):
            subject.read(self, self.ctx, data)
        data = self.ledger()
        data["child_asin"] = FOREIGN
        with self.assertRaises(InvalidEvidence):
            subject.read(self, self.ctx, data)
        self.assertFalse(any("sys_batch" in sql for sql in self.sql))
