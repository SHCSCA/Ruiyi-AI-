"""Synthetic #4 rows, default-vs-window separation and campaign/day isolation."""
import csv
import io
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
import os
from unittest import TestCase, skipIf
from unittest.mock import patch

from fastapi import HTTPException

import test_v6_budget_performance_ui as budget_ui
import test_v6_sp_campaign_reference as campaign
from test_v6_focus_schema import _target
from test_v6_native_terms import SHOP, SID, PROFILE, CID, GID, PRIOR, TODAY, NOW
import v6_ad_routes as ads
import v6_sp_placement_reference as placements
import w5_ads_placement_proof as proof
from v6_data_routes import public
from v6_metrics import InvalidEvidence
from v6_store import canonical, connect, digest


TOP = "TOP OF SEARCH ON-AMAZON"
OTHER = "OTHER ON-AMAZON"
OFF = "OFF AMAZON"


def place(code=TOP, day=PRIOR, **overrides):
    row = campaign.item(day, placement_type=code)
    del row["orders_1d"], row["sales_1d"]
    return dict(row, **overrides)


class PlacementReference(TestCase):
    def setUp(self):
        self.case = campaign.CampaignReference()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.info = self.case.info
        self.ctx = self.case.ctx
        self.q = self.case.q
        self.span = ads.Scope(PRIOR, TODAY, PROFILE, CID, GID, SHOP, self.q.release_id)
        self.receipts, self.pages, self.facts, self.calls = {}, [], [], []

    def add(self, *rows, day=PRIOR):
        src = self.case.source
        bid = src.add(4, list(rows), day=day)
        b, _ = src.headers[-1]
        ref = ads.Batch(day, ads.PLACEMENT, "", b.state, bid, b.scope_id, NOW, b.version,
                        "response", "intraday_as_of_release" if day==TODAY else None, len(rows), NOW)
        self.receipts[day, ads.PLACEMENT, ""] = ref
        picked = []
        for i, raw in enumerate(rows, 1):
            if CID not in (str(raw["campaign_id"]), str(raw.get("campaignId"))):
                continue
            text = canonical(raw)
            picked.append([i, text])
            self.facts.append([bid, b.scope_id, day, str(raw["campaign_id"]), raw["placement_type"],
                               raw["placement_type"], NOW, text, raw.copy()])
        self.pages.append([*src.pages[bid][0], picked or None])
        return ref

    def execute(self, sql, args):
        self.calls.append(sql)
        self.assertEqual((args["profile"], args["campaign"]), (PROFILE, CID))
        self.assertNotIn("ad_group_id", sql)
        # Only offline receipt replay uses the proof module's original-page SQL.
        if sql == proof._PAGES:
            return [p for p in self.pages if p[0] in args["bids"]]
        self.assertIn("v6.dwd_ad_placement_daily", sql)
        columns, = [proof._columns(w) for w in ads.WINDOWS if f"d.sales_{w}d" in sql]
        def typed(value):
            return D(value) if isinstance(value, str) else value
        return [(*r[:-1], *(typed(r[-1].get(k)) for k in columns))
                for r in reversed(self.facts) if r[0] in args["bids"]]

    def read(self, day=PRIOR, **changes):
        key = day, ads.PLACEMENT, ""
        picked = {key:self.receipts.get(key, ads.Batch(*key))}
        with patch.object(ads, "select_batches", return_value=picked) as select:
            result = placements.read(self, self.ctx, replace(self.q, start_date=day, end_date=day, **changes))
            select.assert_called_once_with(self, self.ctx, day, day, PROFILE, [ads.PLACEMENT])
            return result

    def test_distinct_placements_exact_metrics_and_ratios_of_sums(self):
        ref = self.add(place(clicks=1, cost="2", sales_7d="4"), place(OFF, clicks=2, cost="3", sales_7d="0"),
                       place(OTHER, clicks=0, cost="5", sales_7d="16"), place(campaign_id=417))
        result = self.read()
        self.assertEqual((result["source"], result["status"], result["rows"], result["received_at"]),
                         ("openapi", "ready", 3, NOW))
        self.assertEqual([r["placement"] for r in result["items"]], sorted((TOP, OFF, OTHER)))
        by_name = {r["placement"]:r for r in result["items"]}
        self.assertEqual(by_name[TOP]["display"], dict(cpc="2.00", acos="50.00", roas="2.00"))
        self.assertEqual(by_name[OFF]["display"], dict(cpc="1.50", acos=None, roas="0.00"))
        self.assertIsNone(by_name[OTHER]["display"]["cpc"])
        self.assertEqual(result["total"]["values"], dict(impressions=33, clicks=3, cost=D(10),
                                                        units=24, orders=21, sales=D(20)))
        self.assertEqual(result["total"]["display"], dict(cpc="3.33", acos="50.00", roas="2.00"))
        for value in (ref.batch_id, ref.scope_id, PROFILE, "raw_payload", "bidding_strategy", "bid_adjustment_pct"):
            self.assertNotIn(value, str(result))

    def test_one_day_missing_orders_and_sales_never_use_default_or_other_windows(self):
        self.add(place(), place(OTHER, sales_1d="0", orders_1d=0))
        for w in (1, 7, 14, 30):
            with self.subTest(window=w):
                out = self.read(window=w)
                first, last = out["items"]
                total = out["total"]
                self.assertEqual(total["values"]["units"], 2*(w+1))
                self.assertEqual(total["display"]["cpc"], "1.78")
                if w == 1:
                    self.assertEqual((first["values"]["sales"], first["values"]["orders"]), (0, 0))
                    for side in (last, total):
                        self.assertIsNone(side["values"]["orders"])
                        self.assertIsNone(side["values"]["sales"])
                        self.assertIsNone(side["display"]["acos"])
                        self.assertIsNone(side["display"]["roas"])
                else:
                    self.assertEqual(total["values"]["sales"], 2*D("152.99" if w==7 else f"{w}.0001"))
                    self.assertEqual(total["values"]["orders"], 2*w)

    def test_empty_unmatched_missing_conflict_and_intraday_are_not_zero(self):
        self.assertEqual(self.read(), placements._blank("missing"))
        for day in (TODAY, PRIOR):
            self.add(day=day)
            self.assertEqual(self.read(day), dict(source="openapi", status="empty", received_at=NOW,
                                                  rows=0, items=[], total=None))
            self.add(place(day=day, campaign_id=111), day=day)
            self.assertEqual(self.read(day)["status"], "no_record")
        ref = self.add(place(day=TODAY, cost="0.00", sales_7d="0.00"), day=TODAY)
        self.assertEqual(self.read(TODAY)["status"], "intraday")
        self.assertEqual(self.read(TODAY)["total"]["display"], dict(cpc="0.00", acos=None, roas=None))
        for bad in (dict(reason=None), dict(state="conflict"), dict(source="extracted"), dict(contract_version="old"),
                    dict(scope_id=digest("other")), dict(received_at=NOW+timedelta(seconds=1))):
            self.receipts[TODAY, ads.PLACEMENT, ""] = replace(ref, **bad)
            self.assertEqual(self.read(TODAY), placements._blank("unavailable"))

    def test_batch_replay_strict_per_day_pins_and_no_daily_sql(self):
        ref = self.add(place())
        self.add(place(OTHER, TODAY, cost="0.000000000000000001"), day=TODAY)
        refs = [ads.Batch(TODAY, ads.PRODUCT, ""), *self.receipts.values()]
        result = placements.read_many(self, self.ctx, self.span, refs)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(result, {d:self.read(d) for d in (PRIOR, TODAY)})
        self.assertEqual(result[TODAY]["total"]["values"]["cost"], D("0.000000000000000001"))
        self.facts[0][-1]["sales_7d"] = "152.98"
        result = placements.read_many(self, self.ctx, self.span, refs)
        self.assertEqual(result[PRIOR], placements._blank("unavailable"))
        self.assertEqual(result[TODAY]["status"], "intraday")
        with self.assertRaises(InvalidEvidence):
            placements.read_many(self, self.ctx, self.span, [ref, ref])

    def test_group_keeps_product_day_separate_when_one_placement_receipt_fails(self):
        self.add(place())
        self.add(place(OTHER, TODAY), day=TODAY)
        self.facts[0][-1]["clicks"] += 1
        product = [dict(day=str(PRIOR), metrics={"cost": D("4.30")})]
        with patch.object(self, "transaction", create=True, side_effect=nullcontext), \
                patch.object(ads, "_daily", return_value=product):
            result = ads._group(self, self.ctx, self.span, list(self.receipts.values()))
        self.assertEqual(result["items"], product)
        self.assertEqual(result["placement_scope"], "campaign_only")
        self.assertEqual([r["status"] for r in result["placement_days"]], ["unavailable", "intraday"])
        row, = result["campaign_placements"]
        self.assertEqual((row["day"], row["placement_code"], row["metrics"]["cost"]), (TODAY, OTHER, D("17.75")))
        self.assertEqual(len(self.calls), 2)

    def test_duplicate_or_shifted_positions_and_projection_values_withhold_the_day(self):
        self.add(place(), place(OTHER))
        self.assertEqual(self.read()["status"], "ready")
        blank = placements._blank("unavailable")
        for row, key, bad in ((self.pages[0], 6, 1), (self.pages[0], 7, 3), (self.pages[0], 8, False),
                              (self.pages[0][-1][1], 0, 1), (self.facts[0], 3, GID), (self.facts[0], 5, OTHER),
                              (self.facts[0], 6, NOW-timedelta(seconds=1)), (self.facts[0], 7, "{}")):
            old = row[key]
            row[key] = bad
            self.assertEqual(self.read(), blank)
            row[key] = old
        self.facts.pop()
        self.assertEqual(self.read(), blank)
        self.add(place(), place())
        self.assertEqual(self.read(), blank)
        for raw in (place(profileId=88), place(currency="CAD"), place(placementType=OTHER), place(ad_group_id=1),
                    place("=unsafe"), place("https://example.invalid"), place("ad "+PROFILE), place(clicks=True)):
            self.add(raw)
            self.assertEqual(self.read(), blank)

    def test_local_pg_verify_multi_day_projections_and_immutable_ods_identity(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty disposable local test_* PostgreSQL database")
        name = _target(dsn)
        for d in (PRIOR, TODAY):
            self.add(place(TOP, d), place(OFF, d, sales_7d="2.13"),
                     place(OTHER, d, campaign_id=717, sales_7d="999.99"), day=d)
        expected = {d:self.read(d) for d in (PRIOR,TODAY)}
        one_day = self.read(window=1)
        with connect(dsn) as db, db.transaction(force_rollback=True), patch.object(proof.settings, "DATABASE", name):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(), (name, None))
            db.execute("""CREATE SCHEMA v6;
                CREATE TABLE v6.sys_batch(batch_id text,endpoint text,scope_id text,scope jsonb,sid bigint,
                  currency text,contract_version text,received_at timestamptz,source_kind text,state text,
                  verified_at timestamptz,expected_rows bigint,received_rows bigint,page_count integer,
                  issues jsonb,first_day date,last_day date,store_id text);
                CREATE TABLE v6.ods_response(batch_id text,page_no int,request jsonb,total bigint,
                  row_count bigint,observed_at timestamptz);
                CREATE TABLE v6.ods_record(batch_id text,page_no int,row_no int,raw_payload jsonb);
                CREATE TABLE v6.dwd_ad_placement_daily(
                  batch_id text,scope_id text,store_id text,sid bigint,report_date date,ad_type text,
                  profile_id text,campaign_id text,placement_code text,placement_raw text,
                  captured_at timestamptz,raw_payload jsonb,impressions bigint,clicks bigint,cost numeric,
                  orders_7d bigint,units_7d bigint,sales_7d numeric,
                  orders_1d bigint,units_1d bigint,sales_1d numeric)""")
            for b, day in self.case.source.headers:
                db.execute("""INSERT INTO v6.sys_batch VALUES(%s,%s,%s,%s::jsonb,%s,'USD',%s,%s,
                    'response','captured',%s,3,3,2,'{"blocking":[]}',%s,%s,%s)""",
                    (b.batch_id,b.endpoint,b.scope_id,canonical(b.scope),SID,b.version,NOW,NOW,day,day,SHOP))
                request = self.case.source.pages[b.batch_id][0][2]
                for page, count in ((1, 1), (2, 2)):
                    req = dict(request, length=2)
                    if page == 2:
                        req.update(cursor_sha256=digest("second page"))
                    db.execute("INSERT INTO v6.ods_response VALUES (%s,%s,%s::jsonb,3,%s,%s)",
                               (b.batch_id,page,canonical(req),count,NOW-timedelta(seconds=2-page)))
                for bid, _, i, raw in self.case.source.records[b.batch_id]:
                    page, ordinal = (1, 1) if i == 1 else (2, i-1)
                    db.execute("INSERT INTO v6.ods_record VALUES (%s,%s,%s,%s::jsonb)",
                               (bid,page,ordinal,canonical(raw)))
                    code = raw["placement_type"]
                    db.execute("""INSERT INTO v6.dwd_ad_placement_daily VALUES(
                        %s,%s,%s,%s,%s,'SP',%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,NULL,%s,NULL)""",
                        (bid,b.scope_id,SHOP,SID,day,PROFILE,str(raw["campaign_id"]),code,code,
                         NOW-timedelta(seconds=2-page),canonical(raw),
                         *(raw[k] for k in proof._columns(7)),raw["units_1d"]))

            def read():
                refs = ads.select_batches(db,self.ctx,PRIOR,TODAY,PROFILE,[ads.PLACEMENT])
                return placements.read_many(db,self.ctx,self.span,list(refs.values()))

            before = read()
            self.assertEqual(before, expected)
            self.assertEqual(placements.read(db, self.ctx, self.q), before[PRIOR])
            self.assertEqual(placements.read(db, self.ctx, replace(self.q, window=1)), one_day)
            bid = self.receipts[PRIOR, ads.PLACEMENT, ""].batch_id
            for sql in (
                "UPDATE v6.dwd_ad_placement_daily SET sales_7d=1",
                "UPDATE v6.dwd_ad_placement_daily SET campaign_id='55'",
                "UPDATE v6.dwd_ad_placement_daily SET captured_at=captured_at-interval '1 second'",
                "UPDATE v6.dwd_ad_placement_daily SET raw_payload=raw_payload||'{\"sales_7d\":0}'",
                "UPDATE v6.ods_record SET raw_payload=raw_payload||'{\"profile_id\":49}'",
                "UPDATE v6.ods_response SET total=9",
                "DELETE FROM v6.ods_record",
                "DELETE FROM v6.dwd_ad_placement_daily",
            ):
                with self.subTest(sql=sql), db.transaction(force_rollback=True):
                    self.assertGreater(db.execute(sql+" WHERE batch_id=%s", (bid,)).rowcount, 0)
                    out = read()
                    self.assertEqual(out[PRIOR], placements._blank("unavailable"))
                    self.assertEqual(out[TODAY], before[TODAY])
            self.assertEqual(read(), before)

    def test_invalid_requests_rejected_before_lookup(self):
        for change in (dict(window=9), dict(window=True), dict(ad_group_id=GID), dict(campaign_id=PROFILE),
                       dict(child_asin="B0ZZZZZZZZ"), dict(end_date=TODAY), dict(ad_type="SB")):
            with self.assertRaises((HTTPException, InvalidEvidence)):
                placements.read(self, self.ctx, replace(self.q, **change))
        for change in (dict(ad_type="SD"), dict(window=2), dict(release_id=self.q.release_id+1),
                       dict(ad_group_id=None), dict(store_id="other"), dict(start=TODAY, end=PRIOR)):
            with self.assertRaises(InvalidEvidence):
                placements.read_many(self, self.ctx, replace(self.span, **change), [])
        self.assertFalse(self.calls)


@skipIf(budget_ui.observations.history.cards.sync_playwright is None, "requires offline Chromium")
class PlacementPanel(TestCase):
    @classmethod
    def setUpClass(cls):
        budget_ui.BudgetPerformanceUI.setUpClass.__func__(cls)

    tearDown = budget_ui.BudgetPerformanceUI.tearDown
    idle = budget_ui.BudgetPerformanceUI.idle
    show = budget_ui.BudgetPerformanceUI.show
    expand_day = budget_ui.BudgetPerformanceUI.expand_day

    def setUp(self):
        budget_ui.BudgetPerformanceUI.setUp(self)
        self.page.add_script_tag(path=budget_ui.observations.history.cards.ROOT / "sp-placements.js")

    def test_panel_and_csv_keep_campaign_positions_and_reject_changed_totals(self):
        fixture = PlacementReference()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.add(place(clicks=5, cost="2", sales_7d="4"))
        self.page.evaluate("""receipt=>{
          window.editDay=d=>{
            d.placement_daily={...receipt,received_at:d.campaign_daily.received_at};
          };
        }""", public(fixture.read()))
        self.show()
        self.expand_day()
        panel = self.performance.locator("[data-vp=placement-panel]")
        panel.locator("summary").click()
        row = panel.locator("[data-vp=placement-table] tbody tr").first
        self.assertEqual(row.locator("td").all_text_contents(), [
            "搜索结果顶部","11","5","$2.00","$0.40","7","8","$4.00","50.00%","2.00"])
        panel.locator("[data-vp=placement-export]").click()
        text = self.page.evaluate("async()=>await files.at(-1)")
        entry, = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
        self.assertEqual((entry["统计范围"],entry["曝光"],entry["点击"],entry["ROAS"]), ("整个活动","11","5","2.00"))
        self.expand_day()
        self.page.evaluate("""()=>{
          const previous=window.editDay;
          window.editDay=d=>{previous(d);d.placement_daily.total.values.impressions=90;};
        }""")
        self.expand_day()
        self.assertIn("未通过核验", panel.inner_text())
        self.assertFalse(panel.locator("[data-vp=placement-export]").count())
        self.assertIn("$33.20", self.performance.inner_text())
