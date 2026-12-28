"""SP evidence API. All receipts, dimensions and metrics are synthetic."""
from contextlib import nullcontext
from dataclasses import astuple, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import v6_ad_routes as ads
from v6_metrics import InvalidEvidence
from v6_store import canonical, digest, scope_of

DAY = date(2026, 11, 2)
NEXT = DAY + timedelta(days=1)
STAMP = datetime(2026, 11, 6, 14, tzinfo=timezone.utc)
CTX = dict(store_id="fixture", release_id=9, first=DAY, last=NEXT, sid=87,
           published=STAMP, stage="preview")
PARAMS = dict(start_date=str(DAY), end_date=str(DAY), profile_id="7",
              campaign_id="9007199254740993", ad_group_id="91", release_id="9")


def candidate(endpoint=ads.PRODUCT, variant=""):
    if endpoint == ads.LOG:
        req = dict(sid=87, start_date=str(DAY), end_date=str(NEXT), sponsored_type="sp",
                   operate_type=variant, log_source="all", offset=0)
    else:
        req = dict(sid=87, report_date=str(DAY), show_detail=1, offset=0)
        if endpoint == ads.QUERY:
            req["target_type"] = variant
    scope = scope_of(endpoint, req)
    b = ads.Candidate(digest(endpoint + variant), endpoint, digest(canonical(scope)), scope, 87, "USD",
                      "product-1+ads/1.0", STAMP, "extracted", "captured", True, 2, 2, 1, False)
    return b, req


def metric_row(**attrs):
    return {**dict.fromkeys(ads.COLUMNS, Decimal(1)), "cost": Decimal("2.05"),
            "sales_1d": None, "sales_7d": Decimal("8.20"), "sales_14d": Decimal(0),
            "sales_30d": Decimal("20.50"), "clicks": Decimal(2), **attrs}


def ref(endpoint, variant="", state="captured", day=DAY):
    return ads.Batch(day, endpoint, variant, state, digest(endpoint + variant + str(day)),
                     digest(variant), STAMP, "fixture", "response", rows=2)


class RemovalEvidence(unittest.TestCase):
    def test_only_unambiguous_pre_removal_log_can_supply_type(self):
        entry = {"action_type":"NEGATIVE_REMOVE","negative_details":{"text":"x"}}
        first = [{"code":"NEGATIVE_MATCH_TYPE","value":"negativePhrase"}]
        conflicting = first + [{"code":"MATCH_TYPE","value":"negativeExact"}]
        updated = ads.attach_removal_evidence(entry,first,[])
        self.assertEqual(updated["negative_match_type"],"negativePhrase")
        self.assertEqual(updated["negative_details"],{"text":"x","match_type":"negativePhrase",
                                                       "match_source":"operate_before"})
        for before,after in ((conflicting,[]),(first,conflicting),([],[])):
            self.assertIs(ads.attach_removal_evidence(entry,before,after),entry)
        add = dict(entry,action_type="NEGATIVE_ADD")
        self.assertIs(ads.attach_removal_evidence(add,first,[]),add)
        self.assertNotIn("match_type",entry["negative_details"])


class Selection(unittest.TestCase):
    def test_latest_tie_blocked_and_out_of_cutoff(self):
        old, _ = candidate()
        new = replace(old, batch_id="2", version="product-1+ads/2.0", state="partial")
        future = replace(old, batch_id="3", received_at=STAMP + timedelta(seconds=1))
        for options, reason in (([old, new, future], "incomplete_or_blocked_batch"),
                                ([old, replace(old, batch_id="4")], "ambiguous_latest_batch")):
            picked, selected = ads._pick([(o, DAY, DAY) for o in options], CTX, DAY, DAY, "7", [ads.PRODUCT])
            self.assertEqual(picked[DAY, ads.PRODUCT, ""].reason, reason)
            self.assertFalse(selected)
        picked, _ = ads._pick([(old, DAY, DAY), (future, DAY, DAY)], CTX, DAY, DAY, "7", [ads.PRODUCT])
        self.assertEqual(picked[DAY, ads.PRODUCT, ""].batch_id, old.batch_id)

    def test_empty_unproven_and_foreign_profiles(self):
        b, _ = candidate(ads.QUERY, "keyword")
        b = replace(b, state="empty", expected=0, received=0)
        for profile, expected in ((None, "missing"), ("7", "empty"), ("8", "missing")):
            scope = b.scope if profile is None else {**b.scope, "profile_id": profile}
            test = replace(b, scope=scope, scope_id=digest(canonical(scope)))
            slots, _ = ads._pick([(test, DAY, DAY)], CTX, DAY, DAY, "7", [ads.QUERY])
            self.assertEqual(slots[DAY, ads.QUERY, "keyword"].state, expected)
            self.assertEqual(slots[DAY, ads.QUERY, "target"].state, "missing")

    def test_multi_day_log_overlap_chooses_once_per_day(self):
        b, req = candidate(ads.LOG, "campaigns")
        self.assertTrue(ads._pages_ok(b, DAY, NEXT, [(1, req, 2, 2, STAMP)]))
        self.assertFalse(ads._pages_ok(b, DAY, DAY, [(1, req, 2, 2, STAMP)]))
        newer = replace(b, batch_id="2", version="product-1+ads/2.0")
        slots, _ = ads._pick([(b, DAY, NEXT), (newer, NEXT, NEXT)], CTX, DAY, NEXT, "7", [ads.LOG])
        self.assertEqual(slots[DAY, ads.LOG, "campaigns"].batch_id, b.batch_id)
        self.assertEqual(slots[NEXT, ads.LOG, "campaigns"].batch_id, "2")

    def test_complete_pages_and_projection_counts_before_read(self):
        b, req = candidate()
        for params, count, valid, state in ((req, 2, True, "captured"), (req, 1, True, "unprojected"),
                                            (req, 2, False, "conflict"), ({**req, "offset": 1}, 2, True, "conflict")):
            db = MagicMock()
            db.execute.side_effect = [[(*astuple(b), DAY, DAY)],
                                      [(b.batch_id, 1, params, 2, 2, STAMP)], [(b.batch_id, count, valid)]]
            selected = ads.select_batches(db, CTX, DAY, DAY, "7", [ads.PRODUCT])
            self.assertEqual(selected[DAY, ads.PRODUCT, ""].state, state)
            sql, args = db.execute.call_args_list[0].args
            self.assertIn("received_at<=%s AND verified_at<=%s", sql)
            self.assertEqual(args[-2:], (STAMP, STAMP))
            self.assertIn("d.profile_id=%s", db.execute.call_args.args[0])

    def test_log_validation_uses_the_event_page_and_source_ordinal(self):
        b,_=candidate(ads.LOG,"campaigns")
        db=MagicMock()
        db.execute.return_value=[(b.batch_id,2,True)]
        ads._projection_counts(db,CTX,"7",ads.LOG,{b.batch_id:(b,DAY,NEXT)})
        sql=db.execute.call_args.args[0]
        for check in ("LEFT JOIN v6.ods_response o", "LEFT JOIN v6.ods_record r",
                      "d.occurred_at<=o.observed_at", "d.captured_at=o.observed_at",
                      "r.row_no<=o.row_count", "d.raw_payload=r.raw_payload",
                      "split_part(d.event_id,':',2)", "split_part(d.event_id,':',3)"):
            self.assertIn(check,sql)

    def test_query_receipts_still_validate_every_projected_row(self):
        keyword, kw_req = candidate(ads.QUERY, "keyword")
        target, tg_req = candidate(ads.QUERY, "target")
        for invalid, reason in (([], "projection_count_mismatch"),
                                ([(target.batch_id, 1, True)], "projection_count_mismatch"),
                                ([(target.batch_id, 2, False)], "projection_scope_mismatch")):
            db = MagicMock()
            db.execute.side_effect = [
                [(*astuple(b), DAY, DAY) for b in (keyword, target)],
                [(keyword.batch_id, 1, kw_req, 2, 2, STAMP), (target.batch_id, 1, tg_req, 2, 2, STAMP)],
                [(keyword.batch_id, 2, True), *invalid]]
            refs = ads.select_batches(db, CTX, DAY, DAY, "7", [ads.QUERY])
            self.assertEqual(refs[DAY, ads.QUERY, "keyword"].state, "captured")
            self.assertEqual(refs[DAY, ads.QUERY, "target"].reason, reason)
            sql, args = db.execute.call_args.args
            self.assertEqual(args[1:], (87, "7", "fixture", DAY, DAY))
            self.assertEqual({p["variant"] for p in json.loads(args[0])}, {"keyword", "target"})
            for condition in ("CROSS JOIN LATERAL", "d.sid=%s", "d.ad_type='SP'", "d.profile_id=%s",
                              "d.captured_at<=p.received", "d.source_report='SP_QUERY_WORD'",
                              "d.target_type=p.variant", "d.query_raw=d.query_term", "d.store_id=%s",
                              "d.scope_id=p.scope", "d.batch_id=p.bid", "d.report_date=p.lo", "a.n>0"):
                self.assertIn(condition, sql)
            for excluded in ("d.campaign_id", "d.ad_group_id", "d.target_id", "d.query_term=%s"):
                self.assertNotIn(excluded, sql)

    def test_query_projection_retains_range_guard_outside_daily_fast_path(self):
        batch, _ = candidate(ads.QUERY, "keyword")
        db = MagicMock()
        db.execute.return_value = [(batch.batch_id, 2, True)]
        result = ads._projection_counts(db, CTX, "7", ads.QUERY, {batch.batch_id: (batch, DAY, NEXT)})
        self.assertEqual(result[batch.batch_id], (2, True))
        sql, args = db.execute.call_args.args
        self.assertIn("d.report_date BETWEEN p.lo AND p.hi", sql)
        self.assertNotIn("CROSS JOIN LATERAL", sql)
        self.assertEqual(args[-2:], (DAY, NEXT))

    def test_ratios_windows_and_undefined_sources(self):
        result = ads._metrics(metric_row(), 7)
        self.assertEqual(result["display"], {"acos": Decimal("25.00"), "roas": Decimal("4.00")})
        self.assertEqual(result["acos"], Decimal("0.25"))
        self.assertEqual(result["cpc"], Decimal("1.025"))
        self.assertIsInstance(result["clicks"], int)
        self.assertIsNone(result["tacos"])
        self.assertIsNone(result["windows"]["1"]["roas"])
        self.assertIsNone(result["windows"]["14"]["acos"])
        self.assertEqual(result["windows"]["14"]["roas"], 0)
        self.assertEqual(result["windows"]["30"]["roas"], 10)
        zero = ads._metrics(metric_row(cost=Decimal(0), clicks=0), 7)
        self.assertEqual(zero["acos"], 0)
        self.assertIsNone(zero["roas"])
        self.assertIsNone(zero["cpc"])


class AdApi(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.connect = self.enterContext(patch.object(ads, "connect", return_value=nullcontext(self.db)))
        self.current = self.enterContext(patch.object(ads.v6_context, "current", return_value=CTX))
        self.select = self.enterContext(patch.object(ads, "select_batches"))
        self.rows = self.enterContext(patch.object(ads, "_rows"))
        sqlite = self.enterContext(patch("sqlite3.connect", side_effect=AssertionError("unexpected fallback")))
        self.addCleanup(sqlite.assert_not_called)
        app = FastAPI()
        app.include_router(ads.router)
        self.client = self.enterContext(TestClient(app))

    def get(self, route, **params):
        return self.client.get("/api/v2/ads/" + route,
                               params={k: v for k, v in {**PARAMS, **params}.items() if v is not None})

    def use(self, *refs):
        self.select.return_value = {(b.day, b.endpoint, b.variant): b for b in refs}

    def test_group_separates_placements_and_never_zero_fills(self):
        self.use(ref(ads.PRODUCT), ref(ads.PLACEMENT), ref(ads.PRODUCT, day=NEXT),
                 ref(ads.PLACEMENT, state="missing", day=NEXT))
        self.rows.side_effect = [[metric_row(report_date=DAY, source_rows=2, ad_count=2)],
                                 [metric_row(day=DAY, cost=Decimal("11.50"), placement_code="TOP")]]
        result = self.get("group", end_date=str(NEXT))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.current.assert_called_once_with(self.db, None, release_id=9)
        self.assertIn("REPEATABLE READ, READ ONLY", self.db.execute.call_args.args[0])
        body = result.json()
        self.assertEqual(body["status"], "partial")
        self.assertEqual(body["items"][0]["metrics"]["cost"], "2.05")
        self.assertEqual(body["items"][1]["status"], "no_record")
        self.assertIsNone(body["items"][1]["metrics"])
        self.assertEqual(body["campaign_placements"][0]["metrics"]["cost"], "11.50")
        self.assertIn("d.ad_group_id=%s", self.rows.call_args_list[0].args[1])
        self.assertNotIn("ad_group_id", self.rows.call_args_list[1].args[1])

    def test_group_never_divides_by_nonpositive_cost_sales_or_clicks(self):
        self.use(ref(ads.PRODUCT), ref(ads.PLACEMENT, state="empty"))
        for base in (Decimal("-2"), Decimal(0)):
            with self.subTest(base=base):
                self.rows.side_effect = [[metric_row(report_date=DAY, source_rows=1, ad_count=1,
                                                     cost=base, sales_7d=base, clicks=base)], []]
                result = self.get("group")
                self.assertEqual(result.status_code, 200)
                metrics = result.json()["items"][0]["metrics"]
                for key in ("acos", "roas", "cpc"):
                    self.assertIsNone(metrics[key])
                self.assertEqual(metrics["display"], {"acos": None, "roas": None})
                self.assertEqual((metrics["cost"], metrics["sales"]), (str(base), str(base)))

    def test_cross_group_terms_literal_search_and_pagination(self):
        self.use(ref(ads.QUERY, "keyword"), ref(ads.QUERY, "target"))
        text = " A%_ "
        self.rows.return_value = [metric_row(n=2, present=True, campaign_id="8", ad_group_id=str(i), query=text)
                                  for i in (11, 12)]
        result = self.get("terms", campaign_id=None, ad_group_id=None, search=text)
        data = result.json()
        self.assertEqual([r["query"] for r in data["items"]], [text, text])
        self.assertNotEqual(*[r["term_id"] for r in data["items"]])
        _, sql, args = self.rows.call_args.args
        self.assertIn("strpos(lower(d.query_raw)", sql)
        self.assertNotIn(text, sql)
        self.assertIn(text, args)
        self.assertIn('campaign_id,ad_group_id,query COLLATE "C"', sql)
        self.rows.return_value = [{"n": 2, "present": None}]
        next_page = self.get("terms", campaign_id=None, ad_group_id=None, search=text,
                             evidence_id=data["evidence_id"], page=2)
        self.assertEqual(next_page.json()["items"], [])
        self.assertEqual(next_page.json()["total"], 2)
        self.assertEqual(self.get("terms", evidence_id=data["evidence_id"]).status_code, 409)

    def test_exact_query_and_partial_target_daily_detail(self):
        self.use(ref(ads.QUERY, "keyword"), ref(ads.QUERY, "target", "unprojected"))
        self.rows.return_value = [
            metric_row(n=None, report_date=DAY, source_rows=1, target_count=1),
            metric_row(n=1, source_rows=None, target_count=None, report_date=DAY, target_id="123", match_type="")]
        text = " 原词 A "
        body = self.get("term-days", query=text, detail_date=str(DAY)).json()
        self.assertEqual(body["items"][0]["status"], "partial")
        self.assertIsNone(body["items"][0]["metrics"])
        self.assertEqual(body["items"][0]["observed_metrics"]["cost"], "2.05")
        self.assertEqual(body["targets"][0]["target_id"], "123")
        self.rows.assert_called_once()
        _, sql, args = self.rows.call_args.args
        self.assertIn('d.query_raw COLLATE "C"=%s', sql)
        self.assertIn("d.query_term=%s", sql)
        self.assertEqual(args.count(text), 2)
        self.assertEqual(len(json.loads(args[0])), 1)
        self.assertIn("WHERE report_date=%s", sql)
        self.assertEqual(sql.count("v6.dwd_ad_search_term_daily"), 1)
        self.assertIn("term_rows AS MATERIALIZED", sql)
        self.assertIn("FROM term_rows GROUP BY report_date", sql)

    def test_term_detail_page_does_not_shorten_daily_series_or_change_evidence(self):
        self.use(*(ref(ads.QUERY, kind, day=day) for day in (DAY, NEXT) for kind in ("keyword", "target")))
        cost = Decimal("1.000000000000000123")

        def daily():
            return [metric_row(n=None, report_date=day, source_rows=2, target_count=2, cost=cost,
                               batch_id=None, target_type=None, target_id=None, target_text=None, match_type=None)
                    for day in (NEXT, DAY)]

        self.rows.side_effect = [
            [*daily(), metric_row(n=2, source_rows=None, target_count=None, report_date=DAY, target_id="22",
                                  batch_id="picked", target_type="keyword", target_text="x", match_type="EXACT")],
            [dict(n=2, report_date=None), *daily()]]
        args = dict(query="literal %_", end_date=str(NEXT), detail_date=str(DAY), page_size=1,
                    target_id="22", target_type="keyword")
        data = self.get("term-days", **args).json()
        self.assertEqual((data["page"], data["total"], data["has_more"]), (1, 2, True))
        self.assertEqual([x["day"] for x in data["items"]], [str(DAY), str(NEXT)])
        self.assertEqual(data["items"][1]["metrics"]["cost"], str(cost))
        self.assertEqual(data["items"][1]["target_count"], 2)
        self.assertNotIn("batch_id", data["items"][1])
        target, = data["targets"]
        self.assertEqual(set(target), {"day", "batch_id", "target_type", "target_id", "target_text",
                                      "match_type", "metrics"})
        self.assertEqual(target["day"], str(DAY))
        self.assertEqual(target["metrics"]["cost"], "2.05")
        page = self.get("term-days", **args, evidence_id=data["evidence_id"], page=3).json()
        self.assertEqual(page["items"], data["items"])
        self.assertEqual(page["history"], data["history"])
        self.assertEqual(data["history"]["comparable_days"], 1)
        self.assertTrue(data["history"]["items"][1]["comparable"])
        self.assertEqual((page["total"], page["has_more"], page["targets"]), (2, False, []))
        _, sql, params = self.rows.call_args.args
        self.assertIn('d.target_type COLLATE "C"=%s', sql)
        self.assertIn('d.target_id COLLATE "C"=%s', sql)
        self.assertEqual(params[-3:], [DAY, 1, 2])
        self.assertEqual([d["variant"] for d in data["evidence"]], ["keyword"] * 2)
        changed = {**args, "detail_date": str(NEXT)}
        self.assertEqual(self.get("term-days", **changed, evidence_id=data["evidence_id"]).status_code, 409)
        self.assertEqual(self.rows.call_count, 2)

    def test_live_query_receipts_keep_observed_amounts_out_of_the_full_period(self):
        stamp = datetime(2026,11,4,7,59,59,tzinfo=timezone.utc)
        self.current.return_value=dict(CTX,published=stamp,intraday=True,closed_through=DAY)
        def current(kind):
            return ads._day_evidence(replace(ref(ads.QUERY,kind,day=NEXT),received_at=stamp),stamp,stamp)
        self.use(*(replace(ref(ads.QUERY,k),received_at=stamp) for k in ("keyword","target")),
                 current("keyword"),current("target"))
        self.rows.return_value=[metric_row(n=2,present=True,campaign_id="8",ad_group_id="11",
                                           last_observed=d,query=str(d)) for d in (NEXT,DAY)]
        data=self.get("terms",end_date=str(NEXT)).json()
        self.assertEqual((data["status"],data["intraday_days"],data["intraday_empty_days"]),("partial",1,0))
        self.assertEqual([c["status"] for c in data["coverage"]],["ready","partial"])
        self.assertEqual(data["coverage"][1]["receipt_status"],"ready")
        self.assertEqual([r["intraday"] for r in data["items"]],[True,False])
        self.assertTrue(all(r["metrics"] is None and r["observed_metrics"]["cost"]=="2.05"
                            for r in data["items"]))

    def test_intraday_empty_is_not_a_missing_variant_or_a_filter_miss(self):
        stamp = datetime(2026,11,4,7,59,59,tzinfo=timezone.utc)
        self.current.return_value=dict(CTX,published=stamp,intraday=True,closed_through=DAY)
        def live(k,state):
            if state=="missing":
                return ads.Batch(NEXT,ads.QUERY,k)
            return ads._day_evidence(replace(ref(ads.QUERY,k,state,day=NEXT),received_at=stamp,
                                             rows=0 if state=="empty" else 1),stamp,stamp)
        for role,selector,receipt,n,required in [
            ("empty",None,"empty",2,2),("missing",None,"partial",1,2),
            ("captured",None,"ready",2,2),("missing","keyword","empty",1,1)]:
            with self.subTest(role=role,selector=selector):
                self.use(live("keyword","empty"),live("target",role))
                self.rows.return_value=[dict(n=0,present=None)]
                data=self.get("terms",start_date=str(NEXT),end_date=str(NEXT),target_type=selector).json()
                self.assertEqual((data["status"],data["intraday_days"],data["intraday_empty_days"]),
                                 ("partial",1,int(receipt=="empty")))
                self.assertEqual(data["coverage"],[dict(day=str(NEXT),status="partial",intraday=True,
                    receipt_status=receipt,available=n,required=required)])
                self.assertEqual((data["items"],data["total"]),([],0))
        self.use(live("keyword","missing"),live("target","missing"))
        self.rows.return_value=[dict(n=0,present=None)]
        absent=self.get("terms",start_date=str(NEXT),end_date=str(NEXT)).json()
        self.assertEqual(absent["status"],"unavailable")
        self.assertNotIn("intraday_days",absent)

    def test_term_history_keeps_live_metrics_without_comparing_against_a_closed_day(self):
        # UTC has already moved to Nov 4. The pinned PT release is still on Nov 3.
        stamp = datetime(2026, 11, 4, 7, 59, 59, tzinfo=timezone.utc)
        self.current.return_value = dict(CTX, published=stamp, intraday=True, closed_through=DAY)
        self.use(*(replace(ref(ads.QUERY, kind, day=day), received_at=stamp,
                           reason="intraday_as_of_release" if day == NEXT else None)
                   for day in (DAY, NEXT) for kind in ("keyword", "target")))
        self.rows.return_value = [
            metric_row(n=None, report_date=NEXT, source_rows=1, target_count=1, cost=Decimal("0.81")),
            metric_row(n=None, report_date=DAY, source_rows=2, target_count=2),
            dict(n=0, report_date=None)]
        result = self.get("term-days", query=" PT day ", end_date=str(NEXT))
        self.assertEqual(result.status_code, 200)
        data = result.json()
        old, live = data["items"]
        self.assertEqual((data["status"],data["intraday_days"]),("partial",1))
        self.assertEqual(live["status"],"ready")
        self.assertFalse(old["intraday"])
        self.assertTrue(live["intraday"])
        self.assertEqual(live["metrics"]["cost"], "0.81")
        history = data["history"]
        self.assertEqual((history["status"], history["observed_days"], history["comparable_days"]),
                         ("partial", 2, 0))
        delta = history["items"][1]
        self.assertEqual((delta["day"], delta["previous_day"]), (str(NEXT), str(DAY)))
        self.assertEqual(delta["reason"], "current_intraday")
        self.assertFalse(delta["comparable"])
        self.assertIn("acos_pp", delta["deltas"])
        self.assertIn("roas", delta["deltas"])
        self.assertTrue(all(v is None for v in delta["deltas"].values()))
        self.assertEqual(set(delta["unavailable"].values()), {"current_intraday"})

    def test_term_no_match_does_not_manufacture_daily_metrics(self):
        self.use(ref(ads.QUERY, "keyword"), ref(ads.QUERY, "target"),
                 ref(ads.QUERY, "keyword", "missing", NEXT), ref(ads.QUERY, "target", "missing", NEXT))
        self.rows.return_value = [dict(n=0, report_date=None)]
        data = self.get("term-days", query="missing", end_date=str(NEXT)).json()
        self.assertEqual((data["total"], data["targets"], data["has_more"]), (0, [], False))
        self.assertEqual([r["status"] for r in data["items"]], ["no_record", "unavailable"])
        self.assertTrue(all(r["metrics"] is None and r["observed_metrics"] is None for r in data["items"]))

    def test_sb_term_days_keep_provider_window_and_use_archive_only(self):
        import v6_ad_archive as archive
        amount = {**dict.fromkeys(ads.COLUMNS), "cost": Decimal("8.25"), "sales": Decimal("33.00")}
        self.rows.return_value = [
            dict(amount, report_date=DAY, n=None, source_rows=1, target_count=1),
            dict(amount, report_date=DAY, n=1, source_rows=None, target_count=None,
                 target_type="keyword", target_id="88", match_type="EXACT")]
        receipts = [ref(archive.PATHS[15], "keyword")]
        with patch.object(archive, "daily", return_value=receipts):
            result = self.get("term-days", ad_type="SB", target_type="keyword", query="original").json()
        self.select.assert_not_called()
        _, sql, args = self.rows.call_args.args
        self.assertIn("v6.ods_record", sql)
        self.assertNotIn("d.query_term", sql)
        self.assertIn("original", args)
        for entry in (result["items"][0], result["targets"][0]):
            self.assertIsNone(entry["metrics"]["windows"]["7"]["sales"])
            self.assertEqual(entry["metrics"]["provider_metrics"]["sales"], "33.00")

    def test_events_keep_source_identity_and_null_match(self):
        self.use(ref(ads.LOG, "negativeKeywords"))
        self.rows.return_value = [dict(n=2, present=True, event_id=f"x:1:{i}:1", occurred_at=STAMP,
                                       negative_match_type=None, possible_duplicate=True) for i in (1, 2)]
        data = self.get("timeline", object_type="NEGATIVE_KEYWORD", include_campaign="false").json()
        self.assertEqual(len(data["items"]), 2)
        self.assertIsNone(data["items"][0]["negative_match_type"])
        self.assertTrue(data["items"][0]["occurred_at"].endswith("-08:00"))
        _, sql, args = self.rows.call_args.args
        self.assertIn("d.event_date_pst=p.day", sql)
        self.assertIn("occurred_at DESC,event_id", sql)
        self.assertIn(False, args)
        self.assertNotIn("operator_name", sql)

    def test_placement_before_selector_is_pinned_and_scoped(self):
        self.use(ref(ads.LOG,"campaigns"))
        self.rows.side_effect=lambda *args:[dict(n=0,present=None)]
        r=self.get("timeline",placement_before=True)
        self.assertEqual(r.status_code,200)
        data=r.json()
        self.assertTrue(data["placement_before"] and data["include_campaign"])
        self.assertEqual(data["record_kind"],"placement_before")
        self.assertEqual(self.get("timeline",evidence_id=data["evidence_id"]).status_code,409)
        self.assertEqual(self.get("timeline",placement_before=True,include_campaign=False,
                         evidence_id=data["evidence_id"]).status_code,409)
        for kw in (dict(action_type="PLACEMENT_ADJUST"),dict(ad_type="SB"),dict(object_type="CAMPAIGN"),
                   dict(include_configuration=True),dict(ad_group_id=None)):
            self.assertEqual(self.get("timeline",placement_before=True,**kw).status_code,422)
        self.assertEqual(self.get("timeline",placement_before=["true","false"]).status_code,422)

    def test_timeline_configuration_is_pinned_separately_without_raising_log_coverage(self):
        from v6_ad_archive import PATHS
        self.use(ref(ads.LOG, "negativeKeywords"))
        config = ref(PATHS[53], "keyword", day=NEXT)
        self.rows.return_value = [dict(n=1, present=True, event_id="x:1:1:1", occurred_at=STAMP,
                                       object_type="NEGATIVE_KEYWORD", negative_match_type=None)]
        with patch("v6_negative_history.select_snapshot",return_value=config) as pick, \
             patch("v6_negative_history.annotate") as enrich:
            base = self.get("timeline").json()
            pick.assert_not_called()
            self.assertNotIn("keyword_configuration", base)
            self.assertEqual(self.get("timeline",include_configuration=True,ad_type="SB").status_code,422)
            self.rows.return_value = [dict(n=1,present=True,event_id="x:1:1:1",occurred_at=STAMP,
                                           object_type="NEGATIVE_KEYWORD",negative_match_type=None)]
            data = self.get("timeline",include_configuration=True).json()
            self.assertEqual(data["coverage"],base["coverage"])
            self.assertEqual(data["evidence"],base["evidence"])
            self.assertNotEqual(data["evidence_id"],base["evidence_id"])
            self.assertEqual(data["keyword_configuration"]["batch_id"],config.batch_id)
            enrich.assert_called_once()
            self.assertIsNone(data["items"][0]["negative_match_type"])
            pick.return_value = replace(config,batch_id=digest("later"))
            r = self.get("timeline",page=2,include_configuration=True,evidence_id=data["evidence_id"])
            self.assertEqual(r.status_code,409)
            enrich.assert_called_once()

    def test_daypart_reads_all_log_roles_and_counts_source_rows_separately_from_fields(self):
        campaign = ref(ads.LOG, "campaigns")
        self.use(campaign, *(ref(ads.LOG, kind, "missing" if kind == "keywords" else "empty")
                             for kind in ads.VARIANTS[ads.LOG] if kind != "campaigns"))
        change = dict(day=DAY, batch_id=campaign.batch_id, object_type="CAMPAIGN", level="campaign",
                      object_id=PARAMS["campaign_id"], action_type="DAYPART_BUDGET",
                      field_changed="BUDGET_AMOUNT", execution_source="DAYPARTING",
                      function_name="TimingTactics", possible_duplicate=False,
                      occurred_at=datetime(2026, 11, 2, 10, 15, tzinfo=timezone.utc))
        rows = [dict(change, event_id=f"{campaign.batch_id}:1:{row}:{field}", before_value=old,
                     after_value=new, context_note="changed" if old is not None else "after_only")
                for row, field, old, new in ((1, 1, "10", "9"), (1, 2, "9", "8"), (2, 1, None, "7"))]
        cursor = self.db.cursor.return_value.__enter__.return_value
        cursor.description = [SimpleNamespace(name=k) for k in rows[0]]
        cursor.__iter__.return_value = [tuple(r.values()) for r in rows]
        result = self.get("daypart")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.select.assert_called_once_with(self.db, CTX, DAY, DAY, "7", (ads.LOG,))
        self.rows.assert_not_called()
        sql, args = cursor.execute.call_args.args
        self.assertIn("d.event_date_pst=p.day", sql)
        self.assertIn(PARAMS["campaign_id"], args)
        self.assertIn(PARAMS["ad_group_id"], args)
        self.assertNotIn(" LIMIT ", sql.upper())
        self.assertEqual([p["bid"] for p in json.loads(args[0])], [campaign.batch_id])
        body = result.json()
        self.assertIsNone(body["schedule"])
        self.assertIsNone(body["daily_budget"])
        self.assertEqual(body["status"], "partial")
        item, = body["items"]
        self.assertEqual(item["missing_variants"], ["keywords"])
        self.assertIsNone(item["group"]["events"])
        stats = item["campaign"]
        self.assertEqual((stats["observed_events"], stats["daypart_events"], stats["daypart_fields"],
                          stats["unpaired_events"]), (2, 1, 2, 1))
        budget = stats["categories"]["budget"]
        self.assertEqual(budget["first"]["before_value"], "10")
        self.assertEqual(budget["last"]["after_value"], "8")
        self.assertEqual(self.get("daypart", ad_group_id="92", evidence_id=body["evidence_id"]).status_code, 409)
        cursor.execute.assert_called_once()

    def test_daypart_refuses_partial_filters_duplicate_ids_and_non_sp_channels(self):
        for name, value in (("action_type", "DAYPART_BID"), ("object_type", "AD_GROUP"),
                            ("include_campaign", False), ("parent_asin", "A"), ("target_type", "keyword"),
                            ("page_size", 1), ("page", 2), ("search", "x"), ("unknown", "yes")):
            with self.subTest(name=name):
                result = self.get("daypart", **{name: value})
                self.assertEqual(result.status_code, 422)
                self.assertEqual(result.json()["detail"], "unsupported_daypart_filter")
        duplicate = self.client.get("/api/v2/ads/daypart", params=[*PARAMS.items(), ("profile_id", "8")])
        self.assertEqual(duplicate.status_code, 422)
        self.assertEqual(duplicate.json()["detail"], "ambiguous_ad_filter")
        self.assertEqual(self.get("daypart", ad_group_id=None).status_code, 422)
        self.assertEqual(self.get("daypart", campaign_id=None).status_code, 422)
        self.connect.assert_not_called()
        for channel in ("SB", "SD"):
            result = self.get("daypart", ad_type=channel)
            self.assertEqual(result.status_code, 422)
            self.assertEqual(result.json()["detail"], "sp_event_summary_only")
        self.assertEqual(self.get("daypart", end_date=str(NEXT + timedelta(days=1))).status_code, 409)
        self.select.assert_not_called()
        self.db.cursor.assert_not_called()

    def test_never_silently_ignore_a_filter_or_attribution_window(self):
        for route, extra in (("terms",{"window_days":14}),("terms",{"match_type":"exact"}),
                             ("terms",{"target_ids":"44"}),("terms",{"detail_date":str(DAY)}),
                             ("term-days",{"query":"b","search":"b"}),("timeline",{"target_id":"4"}),
                             ("group",{"query":"q"}),("archive-plan",{"page":1}),
                             ("negatives",{"object_id":"9"})):
            with self.subTest(route=route,extra=extra):
                response=self.get(route,**extra)
                self.assertEqual(response.status_code,422)
                self.assertEqual(response.json()["detail"],"unsupported_ad_filter")
        for route in ads._MODE_KEYS:
            response=self.client.get("/api/v2/ads/"+route,params=[*PARAMS.items(),("window","1"),("window","30")])
            self.assertEqual(response.status_code,422)
            self.assertEqual(response.json()["detail"],"ambiguous_ad_filter")
        self.connect.assert_not_called()
        self.rows.assert_not_called()

    def test_invalid_scope_api_and_absent_release(self):
        for route, kwargs in (("group", {"ad_group_id": None}), ("terms", {"ad_type": "OTHER"}),
                              ("terms", {"parent_asin": "A"}), ("terms", {"page_size": 101}),
                              ("terms", {"unassigned": True}), ("group", {"category": "unclassified"}),
                              ("term-days", {"query": "   "}), ("term-days", {"query": "q", "detail_date": str(NEXT)}),
                              ("timeline", {"object_type": "PORTFOLIO"}), ("terms", {"window": 2})):
            self.assertEqual(self.get(route, **kwargs).status_code, 422)
        self.connect.assert_not_called()
        self.assertEqual(self.get("terms", end_date=str(NEXT + timedelta(days=1))).status_code, 409)
        self.current.side_effect = InvalidEvidence("store_not_authorized")
        self.assertEqual(self.get("group", store_id="outside").status_code, 403)
        self.current.side_effect = InvalidEvidence("release_unavailable")
        self.assertEqual(self.get("terms", release_id=None).status_code, 503)
        self.assertEqual(self.get("terms").status_code, 409)
        self.select.assert_not_called()
        self.rows.assert_not_called()


@unittest.skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"isolated PostgreSQL required")
class LogPagePostgres(unittest.TestCase):
    def test_two_page_receipt_detects_late_event_or_wrong_origin(self):
        from test_v6_ad_facts import DAY as source_day, LARGE, STORE, SID, operation
        from v6_ad_facts import project
        from v6_store import Page,connect,ingest,install
        with connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db,db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            install(db,STORE,SID)
            day=date.fromisoformat(source_day)
            pages=[]
            for n,origin in enumerate(("TimingTactics","history"),1):
                req=dict(sid=SID,offset=n-1,length=1,start_date=source_day,end_date=source_day,
                         log_source="all",sponsored_type="sp",operate_type="campaigns")
                raw=canonical(dict(code=0,total=2,data=[dict(operation(),function_name=origin)])).encode()
                stamp=f"{source_day}T00:23:{36+n}-08:00"
                pages.append(Page.parse(dict(request=req,page=n,total=2,records=1,sha256=digest(raw),
                                             endpoint=ads.LOG,observed=stamp),raw))
            result=ingest(db,STORE,SID,pages)
            bid=result["batch"]
            self.assertEqual(result["state"],"captured")
            self.assertEqual(project(db,bid)["status"],"projected")
            batch=replace(candidate(ads.LOG,"campaigns")[0],batch_id=bid,scope_id=result["scope"],
                          received_at=pages[-1].observed,sid=SID)
            def check():
                return ads._projection_counts(db,dict(store_id=STORE,sid=SID),str(LARGE),ads.LOG,
                                              {bid:(batch,day,day)})[bid]
            self.assertEqual(check(),(2,True))
            for sql,args in (
                ("occurred_at=occurred_at+interval '1 second'",()),
                ("captured_at=captured_at+interval '1 second'",()),
                ("event_id=%s",(bid+":2:2:1",)),
                ("event_id=%s",(bid+":4:1:1",)),
                ("event_id=%s",(bid+":99999999999999:1:1",)),
                ("event_id=%s",(bid+":1:1:1:9",)),
                ("raw_payload='{}'::jsonb",()),
            ):
                with self.subTest(sql=sql,args=args),db.transaction(force_rollback=True):
                    changed=db.execute(f"UPDATE v6.dwd_ad_operation_timeline SET {sql} WHERE event_id=%s",
                                       (*args,bid+":1:1:1"))
                    self.assertEqual(changed.rowcount,1)
                    self.assertEqual(check(),(2,False))
            self.assertEqual(check(),(2,True))
