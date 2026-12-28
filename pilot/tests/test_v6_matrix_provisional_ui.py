"""Pacific rolling-day labels in the actual PC matrix and product drawer, fully offline."""
from contextlib import nullcontext
from datetime import date, datetime, timedelta
import os
import re
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl, urlencode, urlsplit

from starlette.datastructures import QueryParams

import test_v6_receipt_status_ui as receipts
import v5_workspace
import v6_focus
import v6_pc_assets


PARENT = next(iter(v6_focus.PAIRS))
CHILD = sorted(v6_focus.PAIRS[PARENT])[0]
DAY = date(2026, 12, 22)
PIN = 1000000146


@unittest.skipIf(receipts.sync_playwright is None, "requires local Playwright and Chromium")
class MatrixProvisionalUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        receipts.ReceiptStatusUI.setUpClass.__func__(cls)

    def setUp(self):
        self.page = self.browser.new_page(offline=True, timezone_id="Asia/Shanghai", locale="zh-CN",
                                          viewport={"width": 1440, "height": 900}, service_workers="block")
        self.addCleanup(self.page.close)
        self.errors, self.reads = [], []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.set_default_timeout(4000)
        self.page.route("**/*", self.route)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def visit(self, *, focus=True, pinned=False, role="viewer", **params):
        # The server clock has advanced on historical replays. The PC is in
        # China, where even the current release's 23:xx PT falls on a new day.
        ctx = dict(first=date(2025, 12, 14), last=DAY, closed_through=DAY-timedelta(days=1),
                   store_id="GOTONOVO-US", stage="preview", release_id=PIN if focus else 79)
        if focus:
            ctx.update(release_kind="focus", scope_id="a"*64, effective_day=date(2026, 12, 14),
                       legacy_release_id=79, product_received_at=datetime.fromisoformat("2026-12-22T23:01:00-08:00"),
                       published=datetime.fromisoformat("2026-12-22T23:02:00-08:00"))
        clock = datetime.fromisoformat("2026-12-22T23:05:00-08:00")+timedelta(days=5 if pinned else 0)
        store = dict(store_id=ctx["store_id"], release_id=ctx["release_id"], stage="preview", marketplace="US",
                     currency="USD", categories=["faucet"], operating_window=dict(start_date=ctx["first"], end_date=DAY))
        if focus:
            store.update(business_scope=v6_focus.public_config(ctx), release_kind="focus", scope_id=ctx["scope_id"],
                         product_provider="openapi", published_at=ctx["published"], effective_day=ctx["effective_day"],
                         legacy_release_id=ctx["legacy_release_id"], product_received_at=ctx["product_received_at"])
        scope = dict(stores=[store], status="ready", multi_store_enabled=False, timezone="America/Los_Angeles",
                     release_id=ctx["release_id"], stage="preview", closed_through=ctx["closed_through"],
                     server_time=clock, today=clock.date())
        if pinned:
            params.update(release_id=PIN)
        query = urlencode(dict(view="asin-matrix", **params))
        request = SimpleNamespace(state=SimpleNamespace(principal=SimpleNamespace(username="fixture", role=role)),
                                  scope={"query_string": query.encode()}, query_params=QueryParams(query))
        with patch.dict(os.environ, RUIYI_V6_PC_FAST="1"), patch("v6_context.enabled", return_value=True), \
                patch("v6_store.connect"), patch("v6_read.snapshot", return_value=nullcontext()), \
                patch("v6_context.current", return_value=ctx), patch("v6_data_routes.store_data", return_value=scope), \
                patch("v6_focus.active", return_value=focus), patch("v6_focus.independent", return_value=focus):
            self.html = v5_workspace.workbench(request).body
        self.focus = focus
        self.release = ctx["release_id"]
        self.page.goto(receipts.ORIGIN + "/workbench?" + query)
        self.page.locator("html[data-pilot-ready]").wait_for(state="attached")

    def route(self, route):
        url = urlsplit(route.request.url)
        path = url.path
        if route.request.method != "GET" or not route.request.url.startswith(receipts.ORIGIN+"/"):
            self.errors.append(path)
            return route.abort()
        if path == "/workbench":
            return route.fulfill(body=self.html, content_type="text/html")
        if path.startswith(v6_pc_assets.PREFIX):
            kind = "text/javascript" if path.endswith(".js") else "text/css"
            return route.fulfill(body=v6_pc_assets._ASSETS[path.removeprefix(v6_pc_assets.PREFIX)], content_type=kind)
        if path.startswith("/v5-assets/workbench-"):
            return route.fulfill(body=v5_workspace.WORKBENCH_CSS.read_bytes(), content_type="text/css")
        detail = path == f"/api/v1/asins/{CHILD}/detail"
        if path=="/api/v2/sync/product-reviews":
            q=dict(parse_qsl(url.query))
            return route.fulfill(json=dict(store_id="GOTONOVO-US",stage="preview",release_kind="focus",
                release_id=self.release,published_at="2026-12-22T23:02:00-08:00",child_asin=CHILD,
                timezone="America/Los_Angeles",currency="USD",start_date=q["start_date"],end_date=q["end_date"],
                report_date=q.get("report_date","2026-12-13"),review_dates=[],status="empty",items=[]))
        if not detail and path != "/api/v1/ads/parent-matrix":
            return route.fulfill(json={"status": "unavailable", "data": {}})
        q = dict(parse_qsl(url.query))
        first, last = q["start_date"], q["end_date"]
        self.reads.append(("detail" if detail else "matrix", first, last, q["release_id"]))
        n = (date.fromisoformat(last)-date.fromisoformat(first)).days+1
        payload = dict(status="ready", sales_start_date=first, sales_end_date=last, store_id="GOTONOVO-US",
                       release_stage="preview", release_id=self.release, scope_id="a"*64,
                       assignment_basis="release_business_day")
        ad = dict(total_sales="100.00", spend="10.00", ad_sales="40.00", ad_clicks=8,
                  observed_days=n, expected_days=n, acos_pct="25.00", tacos_pct="10.00", roas="4.00",
                  ratio_sources=dict.fromkeys(("acos", "tacos", "roas"), "ratio_of_sums"))
        item = dict(child_asin=CHILD, title="单品", parent_asins=[PARENT], seller_skus=["fixture"],
                    advertising=ad, profile_revision=1, variant_role="NORMAL", rank_keyword_count=0,
                    assignment_history=[dict(parent_asin=PARENT, start_date=first, end_date=last, category="faucet")])
        if detail:
            # Unlike the matrix response, the detail has no provisional-date array.
            return route.fulfill(json=dict(payload, advertising=ad, profile=dict(item, parent_asin=PARENT,
                                      rank_keywords=[]), profile_editable=False, xiyou_top5_ranks=dict(items=[],
                                      status="awaiting_snapshots", refresh_available=False)))
        family = dict(group_key="parent:"+PARENT, parent_asin=PARENT, title="父体", child_count=1,
                      category="faucet", category_revision=1, seller_skus=["fixture"], advertising=ad, children=[item])
        if q.get("alert_filter") == "OVER_ACOS":
            # Direct 100% with zero attributed sales is not an alert.
            hit = dict(item, effective_target_acos="20.00", target_acos_source="override", over_target_acos=True)
            family.update(children=[hit], over_target_acos=True)
            if q["view"] == "parent":
                other, no_base = sorted(v6_focus.PAIRS[PARENT]-{CHILD})[:2]
                regular = dict(item, child_asin=other, effective_target_acos="30.00",
                               target_acos_source="override", over_target_acos=False)
                zero = dict(item, child_asin=no_base, effective_target_acos="10.00",
                            target_acos_source="mature", over_target_acos=None,
                            advertising=dict(ad, spend="0.00", ad_sales="0", acos_pct="100.00",
                                             ratio_sources={"acos": "lingxing"}))
                family.update(child_count=3, children=[hit, regular, zero])
        recent = [d for d in ("2026-12-20", "2026-12-21", "2026-12-22") if first <= d <= last]
        return route.fulfill(json=dict(payload, page=1, page_size=25, view=q["view"], total=1,
                             focus_active=self.focus, summary_only=q.get("summary_only") == "true",
                             advertising_provisional_dates=recent, parents=[family]))

    def check_views(self, first, last, *dates):
        row = self.page.locator(f'#parentMatrixBody .mx-child[data-asin="{CHILD}"] .mx-title')
        row.wait_for()
        self.page.locator('#subtab-matrix[aria-busy="false"]').wait_for()
        row.click()
        self.page.locator("#waterfallList .ry-detail-ratios").wait_for()
        self.assertEqual(self.reads[-2:], [(name, first, last, str(self.release)) for name in ("matrix", "detail")])
        for place, parent in (("matrix", "#mxCount"), ("detail", "#waterfallList")):
            note = self.page.locator(f"{parent} [data-provisional={place}]")
            self.assertEqual(note.count(), int(bool(dates)))
            if dates:
                self.assertTrue(note.is_visible())
                text = note.inner_text()
                self.assertCountEqual(re.findall(r"\d{4}-\d{2}-\d{2}", text), dates)
                self.assertEqual("盘中" in text, str(DAY) in dates)
                self.assertEqual("仍可回补" in text, any(d != str(DAY) for d in dates))
                self.assertTrue(note.evaluate("n => n.scrollWidth <= n.clientWidth + 1"))
        self.page.get_by_role("button", name="关闭单品详情").click()

    def test_pinned_annual_uses_both_closed_dates_of_that_release(self):
        self.visit(pinned=True, preset="annual")
        self.check_views("2025-12-22", "2026-12-21", "2026-12-20", "2026-12-21")

    def test_historical_matrix_identifies_the_child_using_current_targets(self):
        self.visit(pinned=True, start_date="2026-12-17", end_date="2026-12-17")
        page = self.page
        page.locator("#parentMatrixBody .mx-child").wait_for()
        page.locator("#mxQuick").select_option("target")
        caption = page.locator("#mxChips")
        self.assertIn("含 ACOS 超目标子体", caption.inner_text())
        self.assertIn("当前子体目标", caption.inner_text())
        self.assertEqual(page.locator(".mx-parent .mx-target-hit").inner_text(), "1 款超目标")
        self.assertEqual(page.locator(".mx-child .mx-target-hit").count(), 1)
        hit = page.locator(f'.mx-child[data-asin="{CHILD}"] .mx-target-hit')
        self.assertEqual(hit.inner_text(), "超标 · 目标 20.00%")
        self.assertIn("单品设置", hit.get_attribute("title"))
        self.assertIn("未判定 · 目标 10.00%", page.locator("#parentMatrixBody").inner_text())
        self.assertEqual(page.locator(".mx-child").count(), 3)
        page.locator("#mxViews [data-level=child]").click()
        page.locator(".mx-flat .mx-target-hit").wait_for()
        self.assertIn("仅显示超标子体", caption.inner_text())
        self.assertEqual(page.locator(".mx-flat").count(), 1)
        self.assertEqual(page.locator(".mx-flat .mx-target-hit").inner_text(), "超标 · 目标 20.00%")
        page.locator("#mxReset").click()
        page.locator(".mx-target-hit").first.wait_for(state="detached")
        self.assertFalse(caption.is_visible())

    def test_mixed_then_yesterday_then_today_replace_both_notes(self):
        self.visit(start_date="2026-12-19", end_date="2026-12-22")
        self.check_views("2026-12-19", "2026-12-22", "2026-12-20", "2026-12-21", "2026-12-22")
        for preset, day in (("yesterday", "2026-12-21"), ("today", "2026-12-22")):
            self.page.locator(f"#lxDatePresets [data-preset={preset}]").click()
            self.check_views(day, day, day)

    def test_only_the_day_two_days_before_publication_intersects(self):
        self.visit(pinned=True, start_date="2026-12-19", end_date="2026-12-20")
        self.check_views("2026-12-19", "2026-12-20", "2026-12-20")

    def test_older_and_non_focus_ranges_do_not_claim_rolling_status(self):
        self.visit(start_date="2026-12-18", end_date="2026-12-19")
        self.check_views("2026-12-18", "2026-12-19")
        self.visit(focus=False, start_date="2026-12-20", end_date="2026-12-22")
        self.check_views("2026-12-20", "2026-12-22")

    def test_drawer_admin_prefills_exact_date_or_opens_current_version_without_submitting(self):
        p=self.page
        for pinned in (False,True):
            self.visit(role="admin",pinned=pinned,start_date="2026-12-01",end_date="2026-12-22")
            p.locator(f'#parentMatrixBody .mx-child[data-asin="{CHILD}"] .mx-title').click()
            p.locator('[data-rs=product-trail]').click()
            pick=p.locator('[data-rs=trail-date]')
            pick.fill("2026-12-10")
            p.locator(".rs-trail-admin").filter(has_text="2026-12-10").wait_for()
            if pinned:
                self.assertFalse(p.locator('[data-rs=trail-review-day]').count())
                latest=p.locator('[data-rs=trail-review-latest]')
                self.assertEqual(dict(parse_qsl(urlsplit(latest.get_attribute("href")).query)),
                                 dict(view="overview",detail=CHILD,start_date="2026-12-10",end_date="2026-12-10"))
            else:
                p.locator('[data-rs=trail-review-day]').click()
                self.assertEqual(p.locator('[data-mr=start]').input_value(),"2026-12-10")
                self.assertEqual(p.locator('[data-mr=end]').input_value(),"2026-12-10")
                self.assertIn(CHILD,p.locator('.mr-top').inner_text())
                p.locator('[data-mr=dismiss]').click()
                self.assertEqual(pick.input_value(),"2026-12-10")
                p.locator('#drawerManualReview').click()
                self.assertEqual(p.locator('[data-mr=start]').input_value(),"2026-12-01")
                self.assertEqual(p.locator('[data-mr=end]').input_value(),"2026-12-21")
                p.locator('[data-mr=dismiss]').click()
            pick.fill("2026-12-22")
            p.locator('.rs-trail-admin').wait_for(state="detached")
