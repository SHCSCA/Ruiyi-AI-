"""In-process PC settings -> target-day drill-down. No provider, network or PG."""
from contextlib import nullcontext
from dataclasses import astuple, replace
from datetime import timedelta
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from lx_collect_routes import Job
from lx_contract import V3_VERSION, strict_loads
import v6_ad_routes as ads
import v6_focus_target_days as target
from v6_metrics import VERSION
from v6_release import days, manifest_hash
from v6_store import canonical, digest, scope_of

# Reuse the actual settings route and roster fixture, not a fabricated pin.
if __package__:
    from . import test_v6_focus_settings as fixture
else:
    import test_v6_focus_settings as fixture


SCOPE = SHOP, SID, PROFILE = fixture.SCOPE
CID, GID, CHILD = fixture.CID, fixture.GID, fixture.CHILD
DAY, YESTERDAY, AT = fixture.DAY, fixture.PRIOR, fixture.STAMP
ONE = timedelta(days=1)
PATH = "/api/v2/ads/focus-target-days"


def record(day=YESTERDAY, ep=7, **changes):
    details = (dict(keyword_id=1234, keyword_text="private keyword", match_type="broad")
               if ep == 7 else dict(target_id=991, targeting_expression="asinSameAs = "+fixture.FOREIGN,
                                    targeting_type="manual"))
    return dict(dict(profile_id=int(PROFILE), campaign_id=int(CID), ad_group_id=int(GID),
                     report_date=str(day), impressions=101, clicks=3, cost=D("1.005"), orders=1, sales=4,
                     units=2, sales_7d=900, orders_7d=90, units_7d=100, same_sales=700, **details), **changes)


class TargetDays(TestCase):
    def setUp(self):
        self.db = fixture.Settings()
        self.db.setUp()
        self.addCleanup(self.db.doCleanups)
        self.ctx = self.db.ctx
        self.other = self.db.execute
        self.enterContext(patch.object(self.db, "execute", side_effect=self.execute))
        self.enterContext(patch.object(target, "current", return_value=self.ctx))
        self.enterContext(patch.object(target, "connect", return_value=nullcontext(self.db)))
        self.db.links.side_effect = self.links
        self.recheck = self.enterContext(patch.object(target, "focus_links", side_effect=self.links))
        self.data, self.headers, self.requests, self.queries = {}, [], {}, []
        self.verified = True
        self.calendar(YESTERDAY, YESTERDAY)
        app = FastAPI()
        app.include_router(target.router)
        self.client = self.enterContext(TestClient(app))

    def calendar(self, first, last, forbidden=()):
        self.first, self.last = first, last
        batches = {d:digest("product/"+str(d)) for d in days(first, DAY)}
        self.ctx.update(first=first, batches=batches,
                        manifest_sha256=manifest_hash("preview", SHOP, self.ctx["scope_id"], batches))
        self.db.link = {(d, CID, GID):([CHILD], [CHILD]) for d in days(first, last) if d not in forbidden}
        self.db.refs = {d:ads.Batch(d, ads.PRODUCT, "", "captured", digest("ad/"+str(d)),
                                   digest("scope"), AT, source="response", first_received_at=AT, rows=1)
                        for d in days(first, last)}

    def links(self, db, ctx, profile, dates, q, *, campaign_wide):
        self.assertEqual((db, ctx, profile, q.profile_id), (self.db, self.ctx, PROFILE, PROFILE))
        self.assertEqual(dates, days(self.first, self.last))
        return self.db.link, self.db.refs, self.db.extra

    def add(self, day=YESTERDAY, ep=7, rows=None, at=AT, **kwargs):
        job = Job(ep, SID, str(day), PROFILE)
        bounds = dict(scope_of(job.path, job.filters), profile_id=PROFILE)
        bid = digest(job.path+str(day)+str(len(self.data)))
        if rows is None:
            rows = [record(day, ep)]
        self.data[bid] = rows
        batch = ads.Candidate(bid, job.path, digest(canonical(bounds)), bounds, SID, "USD", VERSION+"+"+V3_VERSION,
                              at, "response", "captured" if rows else "empty", True, len(rows), len(rows), 1, False)
        self.headers.append((replace(batch, **kwargs), day))
        self.requests[bid] = (bid, 1, job.request(1000, 1, 0, None), len(rows), len(rows), at, len(rows), len(rows))
        return bid

    def execute(self, sql, args=None):
        if "FROM v6.sys_batch WHERE store_id=" in sql:
            store, sid, paths, first, last, received, verified = args
            self.assertEqual((store, sid, received, verified), (SHOP, SID, self.ctx["published"], self.ctx["published"]))
            self.assertEqual(len(paths), 1)
            self.assertIn(paths[0], ("/pb/openapi/newad/spKeywordReports", "/pb/openapi/newad/spTargetReports"))
            return [(*astuple(b), day) for b, day in self.headers
                    if first <= day <= last and b.endpoint in paths and b.received_at <= received]
        if "FROM v6.ods_response p CROSS JOIN LATERAL" in sql:
            self.assertIn("WHERE p.batch_id=ANY(%s::text[])",sql)
            self.assertIn("o.batch_id=p.batch_id AND o.page_no=p.page_no",sql)
            self.assertIn("count(o.row_no)",sql)
            self.assertIn("max(o.row_no)",sql)
            return [self.requests[k] for k in args[0]]
        if "FROM origin p GROUP BY p.bid" in sql:
            self.assertEqual(args[1], PROFILE)
            return [(row["bid"], len(self.data[row["bid"]]), self.verified, True) for row in strict_loads(args[0])]
        if "o.batch_id=ANY" in sql and "o.raw_payload::text" in sql:
            bids, cid, gid, selected = args
            self.queries.append(bids)
            self.assertEqual((cid, gid), (CID, GID))
            field = "keyword_id" if "->>'keyword_id'" in sql else "target_id"
            self.assertEqual(sql, target._ROWS.format(field=field))
            return [(bid, 1, i, len(self.data[bid]), self.requests[bid][5], canonical(row))
                    for bid in bids for i, row in enumerate(self.data[bid], 1)
                    if str(row.get(field)) == selected and str(row["campaign_id"]) == cid and str(row["ad_group_id"]) == gid]
        return self.other(sql, args)

    def query(self, kind="keyword", page=1, size=25):
        dates = dict(start_date=str(self.first), end_date=str(self.last))
        pin = self.db.payload(**dates, page_size=size)["evidence_id"]
        return {**fixture.Q, **dates, "kind":kind, "target_id":"1234" if kind=="keyword" else "991",
                "settings_evidence_id":pin, "settings_page":page, "settings_page_size":size}

    def payload(self, **options):
        result = self.client.get(PATH, params=self.query(**options))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers["cache-control"], "no-store")
        return result.json()

    def test_keyword_default_window_preserves_precision_does_not_return_labels_or_account(self):
        self.add()
        output = self.payload()
        self.assertEqual((output["source"], output["endpoint_id"], output["kind"], output["target_id"]),
                         ("lingxing-openapi", 7, "keyword", "1234"))
        self.assertEqual((output["attribution"], output["status"], output["linked_days"]),
                         ("provider_default", "ready", 1))
        expected = dict(impressions=101, clicks=3, orders=1, units=2, cost="1.005", sales="4",
                        cpc="0.34", acos="25.13", roas="3.98")
        self.assertEqual(output["summary"], expected)
        self.assertEqual(output["days"][0]["metrics"], expected)
        self.assertEqual(output, self.payload())
        self.assertRegex(output["evidence_id"], r"^[a-f0-9]{64}$")
        for marker in (PROFILE, "private keyword", "keyword_text", "profile_id", "batch_id", "default_bid",
                       "same_sales", "sales_7d", "query"):
            self.assertNotIn(marker, str(output))

    def test_target_and_keyword_ids_are_separate_and_must_appear_on_the_settings_page(self):
        self.add(ep=8)
        self.add(ep=7, rows=[record(keyword_id=991, cost=30)])
        out = self.payload(kind="target", page=2, size=2)
        self.assertEqual((out["endpoint_id"], out["summary"]["cost"]), (8, "1.005"))
        self.assertNotIn(fixture.FOREIGN, str(out))
        self.assertEqual(out["settings_page"], 2)
        count = len(self.queries)
        for changes in (dict(settings_page=1), dict(kind="keyword"), dict(target_id="9876")):
            request = {**self.query(kind="target", page=2, size=2), **changes}
            self.assertEqual(self.client.get(PATH, params=request).status_code, 403)
        self.assertEqual(len(self.queries), count)

    def test_the_group_can_be_visible_even_when_the_campaign_is_shared(self):
        self.add()
        self.db.data[50][1].update(asin=fixture.FOREIGN, ad_group_id=9911)
        settings = self.db.payload()
        self.assertFalse(settings["campaign_access"])
        self.assertTrue(settings["group_access"])
        self.assertEqual(self.payload()["summary"]["clicks"], 3)
        count = len(self.queries)
        # An archived foreign sibling inside this group now vetoes all targets.
        self.db.data[50][1].update(ad_group_id=int(GID), state="archived")
        self.assertEqual(self.client.get(PATH, params=self.query()).status_code, 403)
        self.assertEqual(len(self.queries), count)

    def test_unlinked_days_never_read_target_details_and_totals_use_ratios_of_sums(self):
        first = DAY - 2*ONE
        self.calendar(first, DAY, forbidden={YESTERDAY})
        left = self.add(first, rows=[record(first, clicks=1, cost=3, sales=10)])
        blocked = self.add(YESTERDAY, rows=[record(cost=3000)])
        right = self.add(DAY, rows=[record(DAY, clicks=9, cost=2, sales=0)])
        out = self.payload()
        self.assertEqual([r["status"] for r in out["days"]], ["ready", "unlinked", "intraday"])
        self.assertEqual(out["days"][1], dict(day=str(YESTERDAY), status="unlinked", received_at=None,
                                               intraday=False, metrics=None))
        self.assertEqual(set(self.queries[0]), {left, right})
        self.assertNotIn(blocked, self.queries[0])
        self.assertEqual((out["status"], out["expected_days"], out["linked_days"], out["observed_days"],
                          out["intraday_days"]), ("partial", 3, 2, 2, 1))
        self.assertEqual(out["summary"], dict(impressions=202, clicks=10, cost="5", orders=2, sales="10", units=4,
                                               cpc="0.50", acos="50.00", roas="2.00"))
        self.assertIsNone(out["days"][2]["metrics"]["acos"])
        self.assertEqual(self.recheck.call_args.kwargs, {"campaign_wide":False})

    def test_distinguish_empty_no_match_missing_bad_and_zero(self):
        self.calendar(DAY-5*ONE, DAY)
        self.add(DAY-5*ONE, rows=[])
        self.add(DAY-4*ONE, rows=[record(DAY-4*ONE, keyword_id=77)])
        self.add(DAY-2*ONE, source="extracted")
        self.add(YESTERDAY, rows=[record(clicks=0, orders=0, sales=0, cost=0, units=0)])
        self.add(DAY, rows=[])
        out = self.payload()
        self.assertEqual([x["status"] for x in out["days"]],
                         ["empty", "no_match", "missing", "unverified", "ready", "empty"])
        self.assertEqual((out["observed_days"], out["intraday_days"]), (1, 0))
        self.assertTrue(out["days"][-1]["intraday"])
        self.assertEqual(out["summary"]["cost"], "0")
        for k in ("cpc", "acos", "roas"):
            self.assertIsNone(out["summary"][k])
        for r in out["days"]:
            if r["status"] != "ready":
                self.assertIsNone(r["metrics"])

    def test_day_revalidation_does_not_trust_current_snapshot_or_targeted_supplement(self):
        self.calendar(YESTERDAY, DAY)
        self.add()
        self.add(DAY)
        refs = dict(self.db.refs)
        refs[DAY] = ads.Batch(DAY, ads.PRODUCT, "")
        supplement = dict(capture_id=digest("mcp"), manifest_sha256=digest("proof"),
                          first_seen=AT, last_seen=AT, row_count=100)
        self.recheck.side_effect = lambda *a, **k:(self.db.link, refs, {DAY:supplement})
        self.assertEqual(self.payload()["linked_days"], 2)
        for change in (dict(targeted_children=1), dict(targeted_children=0), dict(partial=True), dict(pending=True),
                       dict(last_seen=AT+timedelta(hours=3))):
            self.recheck.side_effect = lambda *a, **k:(self.db.link, refs, {DAY:{**supplement, **change}})
            response = self.payload()
            self.assertEqual((response["linked_days"], response["days"][-1]["status"]), (1, "unlinked"))
        self.recheck.side_effect = lambda *a, **k:({}, self.db.refs, {})
        self.assertEqual(self.client.get(PATH, params=self.query()).status_code, 403)

    def test_bad_values_and_duplicate_day_are_never_backfilled_from_seven_day_metrics(self):
        bid = self.add()
        for patch_row in (dict(orders=None), dict(cost="1"), dict(clicks=D("1.25")), dict(orders=True),
                          dict(cost=-1), dict(profile_id=99), dict(report_date=str(DAY)), dict(currency="CAD"),
                          dict(sid=8), dict(keyword_text=None), dict(match_type=[]), dict(sales=None)):
            with self.subTest(patch_row=patch_row):
                self.data[bid] = [record(**patch_row)]
                out = self.payload()
                self.assertEqual((out["status"], out["summary"], out["days"][0]["status"]),
                                 ("unavailable", None, "unverified"))
        self.add(rows=[record(), record(sales=10)], at=AT+timedelta(seconds=1))
        self.assertEqual(self.payload()["days"][0]["status"], "unverified")

    def test_stale_or_incomplete_batches_and_wrong_page_coordinates_block_the_day(self):
        for change in (dict(scope_id="bad"), dict(version="old"), dict(expected=2), dict(blocking=True),
                       dict(at=AT-ONE), dict(source="extracted")):
            self.headers.clear()
            self.add(**change)
            self.assertEqual(self.payload()["days"][0]["status"], "unverified")
        self.headers.clear()
        self.add()
        self.verified = False
        self.assertEqual(self.payload()["days"][0]["status"], "unverified")
        self.assertFalse(self.queries)

    def test_a_damaged_target_row_cannot_replace_a_valid_page_link(self):
        self.add()
        run = self.execute
        def changed(sql, args=None):
            records = run(sql, args)
            if sql == target._ROWS.format(field="keyword_id"):
                records = [(bid, page, count+1, count, stamp, row)
                           for bid, page, _, count, stamp, row in records]
            return records
        self.db.execute.side_effect = changed
        out = self.payload()
        self.assertEqual(out["days"][0]["status"], "unverified")
        self.assertIsNone(out["summary"])

    def test_malformed_query_stale_pin_and_wrong_binding_never_get_target_rows(self):
        q = self.query()
        for changes, status in ((dict(target_id="0"), 422), (dict(profile_id="111"), 403),
                                (dict(child_asin=fixture.FOREIGN), 403), (dict(ad_type="SD"), 422),
                                (dict(kind="keyword2"), 422), (dict(window=7), 422),
                                (dict(settings_evidence_id="0"*64), 409),
                                (dict(settings_page_size=1), 409), (dict(ad_group_id=""), 422),
                                (dict(start_date=str(YESTERDAY-365*ONE)), 422)):
            result = self.client.get(PATH, params={**q, **changes})
            self.assertEqual(result.status_code, status, result.text)
        dup = self.client.get(PATH, params=[*q.items(), ("target_id", "1234")])
        self.assertEqual(dup.status_code, 422)
        self.assertFalse(self.queries)
        self.db.data[51][0]["bid"] = 5
        self.assertEqual(self.client.get(PATH, params=q).status_code, 409)
        self.assertFalse(self.queries)

    def test_full_365_day_calendar_stays_bounded_and_empty_results_are_unknown(self):
        self.calendar(DAY-364*ONE, DAY)
        out = self.payload()
        self.assertEqual((out["expected_days"], out["observed_days"], out["linked_days"]), (365, 0, 365))
        self.assertTrue(all(x["status"] == "missing" for x in out["days"]))
        self.assertEqual((out["status"], out["summary"]), ("unavailable", None))
        self.assertFalse(self.queries)
