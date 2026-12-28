"""V5 requests through FastAPI using the released read model's actual metric mapper."""
from contextlib import nullcontext
import csv
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import v6_overview_routes as routes
import v6_read
from v6_metrics import InvalidEvidence, PT


TODAY = date(2026, 12, 1)
YESTERDAY = TODAY-timedelta(days=1)
IDENTITY = ("fixture-US", "e"*64, 409)
PARENT, CHILD = "P000000001", "C000000001"
CLOSED = {"start_date": "2026-11-29", "end_date": "2026-11-30"}


def facts(first, last, *, child=False, missing=None, zero=False):
    n = (last-first).days+1 - int(missing is not None and first <= missing <= last)
    if not n:
        return v6_read._metrics(None, first, last, child)
    row = {**dict.fromkeys(v6_read.FIELDS, 0), "n": n, "days": n,
           "amount": Decimal("200.125") * n, "order_items": 10*n, "volume": 13*n,
           "spend": Decimal("8.5") * n, "ads_sp_cost": 8*n, "shared_ads_sbv_cost": Decimal("0.5") * n,
           "ad_sales_amount": Decimal(0 if zero else 34*n),
           "ad_order_quantity": 3*n, "ads_sales_volume_quantity": 4*n, "clicks": 20*n,
           "nature_order_items": 7*n, "acos": Decimal("0.2498"), "tacos": Decimal("0.04247"),
           "roas": Decimal("4.003")}
    if zero:
        row.update(amount=Decimal(0), acos=Decimal(1), tacos=Decimal(1), roas=Decimal(0))
    return v6_read._metrics(row, first, last, child)


class CompatibleViews(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"RUIYI_STORAGE_BACKEND": "v6_pg"}))
        sqlite = self.enterContext(patch("sqlite3.connect", side_effect=AssertionError("unexpected SQLite")))
        self.addCleanup(sqlite.assert_not_called)
        self.db = MagicMock()
        self.members = [(PARENT, CHILD, "shower", 2, True)]
        self.db.execute.side_effect = self.read_metadata
        self.connect = self.enterContext(patch.object(routes.v6_store, "connect",
                                                       return_value=nullcontext(self.db)))
        self.context = dict(store_id=IDENTITY[0], scope_id=IDENTITY[1], release_id=IDENTITY[2],
                            first=date(2026, 11, 23), last=TODAY, stage="preview", sid=80,
                            closed_through=YESTERDAY, intraday=True,
                            batches={TODAY-i*timedelta(days=1): str(i) for i in range(60)})
        self.current = self.enterContext(patch.object(routes.v6_context, "current", return_value=self.context))
        self.clock = datetime.fromisoformat("2026-12-01T09:02:24+00:00")
        self.receipt_times = {}
        self.missing, self.zero = None, False
        self.overview = self.enterContext(patch.object(routes.v6_read, "overview", side_effect=self.report))
        self.products = self.enterContext(patch.object(routes.v6_read, "products", side_effect=self.page))
        app = FastAPI()
        app.include_router(routes.router)
        self.client = self.enterContext(TestClient(app))

    def read_metadata(self, sql, params=()):
        cursor = MagicMock()
        if sql.startswith("SET TRANSACTION"):
            return cursor
        if sql == "SELECT clock_timestamp()":
            cursor.fetchone.return_value = (self.clock,)
            return cursor
        if "b.received_at" in sql:
            self.assertEqual(params[:3], IDENTITY)
            default = datetime.fromisoformat("2026-12-01T01:02:03-08:00"), None
            cursor.fetchall.return_value = [(day, str((TODAY-day).days), *self.receipt_times.get(day,default))
                for day, _ in v6_read._spans(params[-2], params[-1], "day")]
        else:
            self.assertIn("range_agg", sql)
            self.assertIn("d.batch_id=r.batch_id", sql)
            first, last = params[0], params[-2]
            days = [[first,last]]
            if self.missing and first <= self.missing <= last:
                days = [[a,b] for a,b in ((first,self.missing-timedelta(days=1)),
                                           (self.missing+timedelta(days=1),last)) if a <= b]
            cursor.fetchall.return_value = [(p,c,k,v,days if s is True else s or [])
                                            for p,c,k,v,s in self.members]
        return cursor

    def report(self, db, store, scope, release, start, end, *, grain, **filters):
        self.assertIs(db, self.db)
        self.assertEqual((store, scope, release), IDENTITY)
        self.assertEqual(filters["stage"], "preview")

        def row(first, last):
            data = facts(first, last, child=bool(filters.get("child_asin")), missing=self.missing, zero=self.zero)
            if any(isinstance(s, list) for *_,s in self.members):
                allowed = filters.get("parent_asin")
                days = []
                for p, c, _, _, spans in self.members:
                    if not spans or (allowed and p not in allowed and
                                     not (p is None and filters.get("include_unassigned"))):
                        continue
                    for a,b in ([[first,last]] if spans is True else spans):
                        days.extend(d for d,_ in v6_read._spans(first,last,"day") if a<=d<=b)
                if not days:
                    return v6_read._metrics(None, first, last, False)
                data.update(row_count=len(days), observed_days=len(set(days)))
            return data

        return {"grain": grain, "total": row(start, end),
                "series": [{"start": str(a), "end": str(b), **row(a,b)}
                           for a,b in v6_read._spans(start, end, grain)],
                "meta": {"stage": "preview", "release_id": release, "timezone": PT.key,
                         "is_intraday": self.context["intraday"] and end == self.context["last"], "days": (end-start).days+1,
                         "source_updated_at": None, "captured_at": "2026-12-01T01:02:03-08:00"}}

    def page(self, db, store, scope, release, start, end, *, level, page, page_size, **filters):
        self.assertEqual((store, scope, release, filters["stage"]), (*IDENTITY, "preview"))
        item = {**facts(start, end, child=level == "child"),
                "title": "fixture", "group_key": "parent:" + PARENT, "parent_asin": PARENT,
                "child_asin": CHILD if level == "child" else None,
                "assignment": "assigned", "child_count": 1, "small_image_url": None}
        return {"items": [item] if page == 1 else [], "total": 1}

    def get(self, path, **params):
        response = self.client.get("/api/v1/" + path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        return response.json()

    def test_card_projection_removes_only_unused_parent_index(self):
        for path in ("overview/summary-cards","overview/category-contribution"):
            request=dict(CLOSED,store_id=IDENTITY[0],release_id=409,paired=True)
            full=self.get(path,**request)
            compact=self.get(path,**request,include_parent_index=False)
            self.assertTrue(full["parents"])
            self.assertIn("category_revisions",full)
            self.assertEqual(compact,{k:v for k,v in full.items() if k not in ("parents","category_revisions")})
            self.assertTrue(compact["membership"]["sha256"])
            self.assertEqual(full,self.get(path,**request,include_parent_index=True))

    def test_v5_paired_cards_and_trend_match_same_pinned_release(self):
        data = self.get("overview/summary-cards", **CLOSED, store_id=IDENTITY[0], release_id=409, paired=True)
        self.current.assert_called_once_with(self.db, IDENTITY[0], release_id=409)
        self.assertEqual(data["labels"], list(CLOSED.values()))
        self.assertEqual((data["sales_scope"], data["ad_scope"]), ("lingxing_asin", "lingxing_asin"))
        self.assertEqual((data["child_count"], data["parent_count"], data["release_id"]), (1, 1, 409))
        self.assertFalse(data["settlement_available"])
        self.assertEqual(data["ad_costs"]["ads_sp_cost"], "16")
        self.assertEqual(data["ad_costs"]["shared_ads_sbv_cost"], "1.0")
        self.assertEqual([r["day"] for r in data["receipts"]], list(CLOSED.values()))
        self.assertEqual(data["receipts"][-1]["captured_at"], "2026-12-01T01:02:03-08:00")
        self.assertIsNone(data["receipts"][-1]["source_updated_at"])
        cards = {v["metric"]: v for v in data["cards"]}
        self.assertNotIn("volume", cards)
        self.assertEqual((cards["orders"]["value"], cards["units"]["value"]), (20, 26))
        self.assertEqual((cards["acos"]["value"], cards["tacos"]["value"], cards["roas"]["value"]),
                         ("25.00", "4.25", "4.00"))
        self.assertEqual(cards["tacos"]["evidence"]["denominator"], "400.250")
        self.assertEqual(cards["acos"]["source"], "ratio_of_sums")
        self.assertEqual(cards["profit"]["observed_days"], 0)
        self.assertIsNone(cards["profit"]["value"])
        trend = self.get("overview/trend", **CLOSED, metrics="acos,roas,tacos,sales")
        for key in ("acos", "roas", "tacos", "sales"):
            self.assertEqual(data["series"][key], trend["series"][key])
        self.assertEqual(data["previous_labels"], ["2026-11-27", "2026-11-28"])
        self.assertEqual([r["day"] for r in data["previous_receipts"]], data["previous_labels"])
        self.assertEqual(data["previous_receipts"],trend["previous_receipts"])
        self.assertEqual(data["previous_ratio_evidence"],trend["previous_ratio_evidence"])
        self.assertTrue(all(r["membership_change"] is None for r in data["previous_receipts"]))

    def test_single_day_provenance_uses_only_the_prior_day_and_one_pinned_receipt_query(self):
        prior = YESTERDAY-timedelta(days=1)
        self.receipt_times[prior] = (datetime.fromisoformat("2026-11-30T17:55:06+00:00"),
                                     datetime.fromisoformat("2026-11-30T17:01:09+00:00"))
        with patch(__name__+".facts", self.variable_facts):
            result=self.get("overview/summary-cards",release_id=409,date_preset="yesterday",
                            parent_asin=PARENT,child_asin=CHILD,category="shower",paired=True)
        self.current.assert_called_once_with(self.db,None,release_id=409)
        sql = [c.args for c in self.db.execute.call_args_list if "b.received_at" in c.args[0]]
        self.assertEqual(len(sql),1)
        self.assertEqual(sql[0][1],(*IDENTITY,prior,YESTERDAY))
        self.assertEqual(sum(c.args[0]=="SELECT clock_timestamp()" for c in self.db.execute.call_args_list),1)
        previous,=result["previous_receipts"]
        current,=result["receipts"]
        self.assertEqual(previous["day"],"2026-11-29")
        self.assertEqual(previous["batch_id"],"2")
        self.assertEqual(previous["captured_at"],"2026-11-30T09:55:06-08:00")
        self.assertEqual(previous["source_updated_at"],"2026-11-30T09:01:09-08:00")
        self.assertEqual(previous["sources"]["acos"],"lingxing")
        self.assertEqual(current["batch_id"],"1")
        self.assertIsNone(current["source_updated_at"])
        self.assertEqual((result["previous_status"],result["previous_covered_days"]),("ready",1))
        self.assertEqual(result["previous_sources"],previous["sources"])
        self.assertEqual(result["ratio_evidence"]["acos"]["raw"],"0.23347")
        self.assertEqual(result["previous_ratio_evidence"]["acos"]["raw"],"0.197188")
        self.assertEqual(result["previous_ratio_evidence"]["acos"]["denominator"],"1097")
        self.assertEqual(result["previous_basis"],"lingxing_day")
        self.assertEqual(result["series"]["acos"],dict(current=["23.35"],previous=["19.72"]))
        self.assertNotIn("is_rolling",previous)

    def test_clipped_or_missing_previous_dates_do_not_borrow_a_receipt(self):
        first = str(self.context["first"])
        initial = self.get("overview/summary-cards",start_date=first,end_date=first,paired=True)
        self.assertEqual(initial["previous_labels"],["2026-11-22"])
        self.assertEqual(initial["previous_status"],"outside_release")
        self.assertEqual(initial["previous_covered_days"],0)
        self.assertEqual(initial["previous_receipts"],[])
        self.assertEqual(initial["series"]["sales"]["previous"],[None])
        self.assertFalse(initial["comparison_available"])
        self.assertTrue(all(c["previous"] is None and c["change_pct"] is None for c in initial["cards"]))
        self.assertEqual(initial["previous_ratio_evidence"]["acos"]["reason"],"incomplete_period")
        clipped=self.get("overview/summary-cards",start_date="2026-11-24",end_date="2026-11-25")
        self.assertEqual((clipped["previous_status"],clipped["previous_covered_days"]),("partial",1))
        self.assertEqual(clipped["previous_labels"],["2026-11-22","2026-11-23"])
        self.assertEqual([r["day"] for r in clipped["previous_receipts"]],["2026-11-23"])
        self.assertTrue(all(c["previous"] is None for c in clipped["cards"]))
        self.missing = YESTERDAY-timedelta(days=2)
        gap=self.get("overview/summary-cards",**CLOSED)
        self.assertEqual((gap["previous_status"],gap["previous_covered_days"]),("partial",1))
        self.assertEqual([r["day"] for r in gap["previous_receipts"]],["2026-11-27"])
        self.assertEqual(gap["series"]["sales"]["previous"],["200.125",None])
        def read(*args,**kwargs):
            if args[5] < YESTERDAY:
                raise InvalidEvidence("no_matching_rows")
            return self.report(*args,**kwargs)
        self.overview.side_effect=read
        absent=self.get("overview/summary-cards",date_preset="yesterday")
        self.assertEqual(absent["status"],"ready")
        self.assertEqual(absent["previous_status"],"scope_empty")
        self.assertEqual(absent["previous_receipts"],[])
        self.assertTrue(all(c["change_pct"] is None for c in absent["cards"]))

    def test_previous_zero_denominator_and_missing_comparison_are_different(self):
        original = facts
        def provider(first,last,**options):
            return original(first,last,**{**options,"zero":last<YESTERDAY})
        with patch(__name__+".facts",provider):
            child=self.get("overview/summary-cards",date_preset="yesterday",child_asin=CHILD)
            store=self.get("overview/summary-cards",date_preset="yesterday")
        self.assertEqual(child["previous_status"],"ready")
        self.assertEqual(child["series"]["acos"]["previous"],["100.00"])
        self.assertTrue(child["previous_ratio_evidence"]["acos"]["direct_zero_denominator"])
        self.assertFalse(child["ratio_evidence"]["acos"]["direct_zero_denominator"])
        self.assertEqual(store["series"]["acos"]["previous"],[None])
        self.assertEqual(store["previous_ratio_evidence"]["acos"]["reason"],"zero_denominator")
        self.assertEqual(store["series"]["roas"]["previous"],["0.00"])
        for result in (child,store):
            acos=next(c for c in result["cards"] if c["metric"]=="acos")
            self.assertIsNone(acos["change_pct"])
            self.assertIsNone(acos["change_points"])

    def test_history_labels_are_fixed_at_release_not_at_browsing_time(self):
        before = YESTERDAY-timedelta(days=1)
        self.context.update(published=self.clock,local_closed_days=(before,YESTERDAY))
        self.receipt_times[YESTERDAY]=(datetime.fromisoformat("2026-11-30T23:46:00-08:00"),None)
        live=self.get("overview/today")
        cur,=live["receipts"]
        prev,=live["previous_receipts"]
        self.assertTrue(cur["is_intraday"])
        self.assertFalse(cur["is_rolling"] or cur["is_single_receipt"] or cur["is_carried"])
        self.assertTrue(prev["is_rolling"] and prev["is_carried"] and prev["is_single_receipt"])
        self.assertFalse(prev["is_intraday"] or live["comparison_available"])
        self.assertIsNotNone(next(c for c in live["cards"] if c["metric"]=="sales")["previous"])
        self.assertTrue(all(c["change_pct"] is None for c in live["cards"]))
        self.clock+=timedelta(days=5)
        history=self.get("overview/summary-cards",**CLOSED,release_id=409)
        self.assertTrue(all(r["is_rolling"] for r in history["receipts"]))
        self.assertFalse(history["receipts"][0]["is_carried"])
        self.assertTrue(history["receipts"][0]["is_single_receipt"])
        self.assertFalse(any(r["is_rolling"] for r in history["previous_receipts"]))
        self.assertEqual(history["receipts"][1],{**prev,"membership_change":{"entered":0,"left":0,"changed_parent":0}})

    def test_rolling_status_matches_period_receipts_exports_and_pinned_child_file(self):
        self.context.update(published=self.clock,local_closed_days=())
        self.clock+=timedelta(days=4)
        span=dict(start_date="2026-11-28",end_date=str(TODAY),release_id=409)
        live,rolling="本行盘中暂定日（美西）","本行可回补的已结束日（美西）"
        def parse(path,**params):
            response=self.client.get("/api/v1/"+path,params=params)
            self.assertEqual(response.status_code,200,response.text)
            return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
        for grain in ("day","week","month"):
            data=self.get("daily/period-logs",**span,granularity=grain)
            files=parse("daily/period-logs",**span,granularity=grain,export="csv")
            self.assertEqual([r["day"] for r in data["receipts"] if r["is_rolling"]],
                             ["2026-11-29","2026-11-30"])
            for row,csv_row in zip(data["items"],files,strict=True):
                expected=[d for d in ("2026-11-29","2026-11-30") if row["start_date"]<=d<=row["end_date"]]
                self.assertEqual(row["rolling_dates"],expected)
                self.assertEqual(csv_row[rolling]," | ".join(expected))
                self.assertEqual(csv_row[live],str(TODAY) if row["end_date"]==str(TODAY) else "")
                self.assertEqual(csv_row["盘中暂定"],"是" if csv_row[live] else "否")
        for d in ("2026-11-28","2026-11-29","2026-11-30"):
            data=self.get("daily/snapshot",report_date=d,release_id=409)
            rows=parse("daily/export",report_date=d,release_id=409,revision=data["export_revision"])
            self.assertEqual(data["rolling_dates"],[] if d=="2026-11-28" else [d])
            self.assertEqual((rows[0][live],rows[0][rolling]),("","" if d=="2026-11-28" else d))

    def test_missing_closed_day_not_marked_as_observed_rolling_in_csv(self):
        self.context.update(published=self.clock,local_closed_days=())
        self.missing=YESTERDAY
        ledger=self.get("daily/period-logs",**CLOSED)
        self.assertEqual(ledger["items"][0]["rolling_dates"],[])
        self.assertEqual(ledger["items"][1]["rolling_dates"],["2026-11-29"])
        reply=self.client.get("/api/v1/daily/period-logs",params={**CLOSED,"export":"csv"})
        rows=list(csv.DictReader(io.StringIO(reply.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0]["本行可回补的已结束日（美西）"],"")
        self.assertEqual(rows[0]["广告花费"],"")

    def test_previous_receipt_batch_or_invalid_clock_blocks_publication(self):
        day=YESTERDAY-timedelta(days=1)
        self.context["batches"][day]="unrelated-batch"
        route="/api/v1/overview/summary-cards?date_preset=yesterday"
        response=self.client.get(route)
        self.assertEqual(response.status_code,503)
        self.assertEqual(response.json()["series"],{})
        self.context["batches"][day]="2"
        self.clock=datetime(2026,12,1)
        self.assertEqual(self.client.get(route).status_code,503)

    def test_pacific_prior_is_a_natural_date_across_both_dst_boundaries(self):
        from v6_metrics import bounds
        for previous,expected_hours in ((date(2026,3,8),23),(date(2026,11,1),25)):
            start,end=bounds(previous)
            self.assertEqual(end-start,timedelta(hours=expected_hours))
            selected=previous+timedelta(days=1)
            self.clock=end+timedelta(seconds=1)
            self.context.update(first=previous,last=selected,closed_through=previous,intraday=True,
                                batches={d:str((TODAY-d).days) for d in (previous,selected)})
            self.receipt_times={previous:(start,None),selected:(end,None)}
            data=self.get("overview/summary-cards",date_preset="today")
            self.assertEqual((data["previous_labels"],data["labels"]),([str(previous)],[str(selected)]))
            self.assertEqual(data["previous_receipts"][0]["captured_at"],start.astimezone(PT).isoformat())
            self.assertEqual(data["receipts"][0]["captured_at"],end.astimezone(PT).isoformat())
            self.assertFalse(data["comparison_available"])

    def test_single_child_preserves_direct_values_and_zero_is_distinct_from_missing(self):
        data = self.get("overview/summary-cards", child_asin=CHILD, parent_asin=PARENT,
                        date_preset="yesterday", paired=True)
        self.assertEqual(data["series"]["acos"]["current"], ["24.98"])
        self.assertEqual(data["ratio_evidence"]["acos"]["raw"], "0.2498")
        self.assertEqual(data["sources"]["acos"], "lingxing")
        self.assertTrue(all(c.kwargs["parent_asin"] == PARENT and c.kwargs["child_asin"] == CHILD
                            for c in self.overview.call_args_list))
        self.zero = True
        data = self.get("overview/summary-cards", child_asin=CHILD, date_preset="yesterday")
        for key, value in (("acos", "100.00"), ("tacos", "100.00"), ("roas", "0.00")):
            self.assertEqual(data["series"][key]["current"], [value])
            self.assertEqual(data["ratio_evidence"][key]["source"], "lingxing")
            self.assertIsNone(data["ratio_evidence"][key]["reason"])
            self.assertEqual(data["ratio_evidence"][key]["direct_zero_denominator"], key != "roas")
        group = self.get("overview/summary-cards", date_preset="yesterday")
        self.assertIsNone(group["series"]["acos"]["current"][0])
        self.assertIsNone(group["series"]["tacos"]["current"][0])
        self.assertEqual(group["ratio_evidence"]["acos"]["reason"], "zero_denominator")
        self.assertEqual(group["series"]["roas"]["current"], ["0.00"])

    def test_missing_day_and_unavailable_baseline_are_not_subtotals(self):
        self.missing = YESTERDAY
        data = self.get("overview/summary-cards", **CLOSED, child_asin=CHILD)
        sales = next(c for c in data["cards"] if c["metric"] == "sales")
        self.assertIsNone(sales["value"])
        self.assertEqual(sales["observed_days"], 1)
        self.assertEqual(data["series"]["sales"]["current"], ["200.125", None])
        ledger = self.get("daily/period-logs", **CLOSED, compare_base="t2", paired=True)
        self.assertEqual(ledger["items"][0]["observed_days"], 0)
        self.assertIsNone(ledger["selected_period"]["export_revision"])
        self.products.assert_not_called()
        data = self.get("overview/summary-cards", start_date="2026-11-24", end_date="2026-11-25")
        self.assertEqual(data["series"]["sales"]["previous"], [None, "200.125"])
        self.assertFalse(data["comparison_available"])

    @staticmethod
    def variable_facts(first, last, *, child=False, missing=None, zero=False):
        """Day fixtures make subtracting displayed numbers differ from actual changes."""
        n = (last-first).days+1
        if last == YESTERDAY:
            amounts = (2223, 300, 1194, 52, 16, 347, 31)
            direct = ("0.23347", "0.030482", "4.2168")
        else:
            amounts = (2117, 200, 1097, 61, 23, 321, 38)
            direct = ("0.197188", "0.079284", "6.8576")
        keys = ("amount","spend","ad_sales_amount","order_items","nature_order_items","clicks",
                "ad_order_quantity")
        row = dict.fromkeys(v6_read.FIELDS, 0)
        row.update({key: Decimal(value*n) for key, value in zip(keys,amounts)})
        row.update(n=n, days=n, ads_sp_cost=row["spend"], **dict(zip(("acos","tacos","roas"),map(Decimal,direct))))
        return v6_read._metrics(row, first, last, child)

    def test_summary_changes_use_raw_ratios_and_respect_direct_child_rates(self):
        with patch(__name__+".facts", self.variable_facts):
            def cards(**params):
                data = self.get("overview/summary-cards", date_preset="yesterday", **params)
                return {c["metric"]: c for c in data["cards"]}
            store = cards()
            self.assertEqual([store["acos"][k] for k in ("value","previous","change_pct","change_points")],
                             ["25.13","18.23","37.81","6.89"])
            self.assertEqual(store["tacos"]["change_pct"],"42.85")
            self.assertEqual(store["roas"]["change_pct"],"-27.44")
            direct = cards(child_asin=CHILD)
            self.assertEqual(direct["acos"]["source"],"lingxing")
            self.assertEqual([direct["acos"][k] for k in ("value","previous","change_pct","change_points")],
                             ["23.35","19.72","18.40","3.63"])
            self.assertEqual(direct["tacos"]["change_pct"],"-61.55")
            self.assertEqual(direct["roas"]["change_pct"],"-38.51")

    def test_daily_changes_use_unrounded_rates_for_day_and_seven_day_baseline(self):
        with patch(__name__+".facts", self.variable_facts):
            for compare in ("t2","avg7"):
                with self.subTest(compare=compare):
                    ledger = self.get("daily/snapshot", compare_base=compare)
                    values = {m["metric"]:m for m in ledger["metrics"]}
                    self.assertEqual([values["cpc"][k] for k in ("value","baseline","change_pct")],
                                     ["0.86","0.62","38.76"])
                    self.assertEqual([values["cvr"][k] for k in ("value","baseline","change_pct","change_points")],
                                     ["8.93","11.84","-24.53","-2.90"])
                    self.assertEqual([values["natural_order_share"][k] for k in ("change_pct","change_points")],
                                     ["-18.39","-6.94"])

    def test_noncomparable_values_never_manufacture_changes(self):
        self.zero = True
        direct = self.get("overview/summary-cards", child_asin=CHILD, date_preset="yesterday")
        self.assertEqual(direct["series"]["acos"]["current"],["100.00"])
        for card in direct["cards"]:
            if card["metric"] in ("acos","tacos","roas"):
                self.assertIsNone(card["change_pct"])
                self.assertIsNone(card["change_points"])
        self.zero = False
        self.missing = YESTERDAY
        missing = self.get("overview/summary-cards",**CLOSED)
        self.assertTrue(all(c["change_pct"] is None and c["change_points"] is None for c in missing["cards"]))
        self.assertEqual(tuple(map(str,routes._change(Decimal("1.999999"),Decimal(2)))),("0.00","0.00"))
        self.assertEqual(routes._change(Decimal(1),Decimal(0)),(None,Decimal("1.00")))
        self.assertIsNone(routes._comparison_value({"cpc":None},"cpc"))

    def test_pinned_rolling_presets_match_chat_even_after_a_new_pacific_day(self):
        import v6_chat
        closed = YESTERDAY - timedelta(days=2)
        self.context.update(first=TODAY-timedelta(days=59),closed_through=closed,last=closed+timedelta(days=1))
        for n in (7,30):
            selected = v6_chat.interval("近"+str(n)+"天销售额", TODAY, None, closed_through=closed)
            for path in ("overview/summary-cards", "overview/trend", "overview/category-contribution"):
                report = self.get(path,release_id=409,date_preset=f"{n}d")
                self.assertEqual((report["start_date"],report["end_date"]),tuple(map(str,selected)))
                self.assertEqual(report["release_id"],409)
        self.assertEqual(self.get("overview/summary-cards",date_preset="yesterday")["status"],"range_unavailable")
        self.assertEqual(self.get("overview/summary-cards",date_preset="today")["status"],"awaiting_realtime")

    def test_pinned_chat_link_and_summary_use_the_same_filtered_ledger(self):
        import v6_chat
        app = FastAPI()
        app.include_router(v6_chat.router)
        app.include_router(routes.router)
        closed = YESTERDAY - timedelta(days=2)
        self.context.update(first=TODAY-timedelta(days=59),closed_through=closed,last=closed+timedelta(days=1))
        body = dict(store_id=IDENTITY[0],release_id=409,query="近7天销售额和三率",
                    context={"category":"shower","parent_asin":PARENT,"date_start":str(YESTERDAY),
                             "date_end":str(TODAY)})
        with patch.object(v6_chat,"connect",return_value=nullcontext(self.db)), \
                patch.object(v6_chat,"current",self.current),patch.object(v6_chat,"datetime") as clock, \
                TestClient(app) as client:
            clock.now.return_value = datetime.combine(TODAY, datetime.min.time(), PT)
            answer = client.post("/api/v1/ai/mcp-chat",json=body).json()["data"]
            self.assertEqual(answer["status"],"ready")
            from_link = client.get(answer["evidence_url"]).json()
            summary = self.get("overview/summary-cards",store_id=IDENTITY[0],release_id=409,
                               category="shower",parent_asin=PARENT,date_preset="7d",paired=True)
            self.assertEqual(from_link,summary)
            self.assertEqual(from_link["end_date"],str(closed))
            self.assertEqual(answer["membership"],summary["membership"])
            values = {c["metric"]:c["value"] for c in summary["cards"]}
            self.assertEqual(answer["metrics"],{k:values[k] for k in answer["metrics"]})
            self.members = [(PARENT,CHILD,"shower",3,True)]
            self.assertEqual(client.get(answer["evidence_url"]).status_code,409)

    def test_calendar_buckets_and_scaled_prior_week_use_observed_evidence(self):
        ledger = self.get("daily/period-logs", start_date="2026-11-28", end_date="2026-12-01",
                          granularity="month", paired=True, compare_base="avg7")
        self.assertEqual([(x["start_date"],x["end_date"]) for x in ledger["items"]],
                         [("2026-12-01","2026-12-01"), ("2026-11-28","2026-11-30")])
        self.assertTrue(ledger["items"][0]["provisional"])
        self.assertFalse(ledger["items"][1]["provisional"])
        self.assertEqual(ledger["items"][1]["covered_days"]["orders"], 3)
        self.assertEqual(ledger["items"][1]["natural_order_share"], "70.00")
        self.assertEqual(ledger["items"][1]["cvr"], "15.00")
        self.assertIsNone(ledger["selected_period"]["export_revision"])
        ledger = self.get("daily/period-logs", **CLOSED, granularity="week")
        self.assertEqual(ledger["items"][0]["calendar_start_date"], "2026-11-30")
        self.assertEqual(ledger["items"][1]["calendar_end_date"], "2026-11-29")
        selected = self.get("daily/period-logs", **CLOSED, granularity="month",
                            compare_base="avg7", paired=True)["selected_period"]
        self.assertEqual(selected["baseline_days"], 7)
        self.assertEqual(selected["metrics"][0]["baseline_covered_days"], 6)
        self.assertIsNone(selected["metrics"][0]["baseline"])
        self.context.update(first=date(2026,11,1))
        selected = self.get("daily/period-logs", **CLOSED, granularity="month",
                            compare_base="avg7", paired=True)["selected_period"]
        self.assertEqual(selected["metrics"][0]["baseline"], "400.25")

    def test_no_configured_categories_uses_scoped_parent_leaders(self):
        self.members = [(PARENT, CHILD, None, None, True)]
        data = self.get("overview/category-contribution", **CLOSED)
        self.assertEqual(data["categories"], [])
        self.assertEqual(data["unclassified"]["child_count"], 1)
        self.assertEqual(data["parent_leaders"][0]["parent_asin"], PARENT)
        self.assertEqual(data["parent_leaders"][0]["sales_share_pct"], "100.00")
        self.assertEqual(self.products.call_args.kwargs["page_size"], 3)

    def test_categories_include_unassigned_without_cartesian_or_stale_owner(self):
        first, last = map(date.fromisoformat, CLOSED.values())
        self.members = [
            (PARENT, CHILD, "shower", 2, [[first,first]]), ("P000000002", CHILD, None, None, [[last,last]]),
            (None, "C000000002", None, None, True), ("P000000003", CHILD, "tub", 1, False)]
        summary = self.get("overview/summary-cards", **CLOSED, paired=True)
        self.assertEqual((summary["parent_count"],summary["child_count"]), (2, 2))
        self.assertEqual(summary["unassigned_child_count"], 1)
        members = summary["membership"]
        self.assertEqual(members["child_days"], 4)
        self.assertEqual(members["changed_parent_children"], 1)
        self.assertEqual(members["cross_category_children"], 1)
        self.assertEqual(summary["receipts"][1]["membership_change"],
                         {"entered": 0, "left": 0, "changed_parent": 1})
        scoped = self.get("overview/summary-cards", **CLOSED, category="shower")
        self.assertEqual(scoped["membership"]["filtered_child_days"], 1)
        self.assertEqual(scoped["membership"]["missing_child_days"], 0)
        self.assertEqual(scoped["receipts"][-1]["membership_change"]["left"], 1)
        self.assertEqual([r["included"] for r in scoped["membership"]["examples"][0]["assignment_history"]],
                         [True, False])
        categories = self.get("overview/category-contribution", **CLOSED)
        self.assertEqual([r["category"] for r in categories["categories"]], ["shower"])
        self.assertEqual(categories["unclassified"]["child_count"], 2)
        self.assertTrue(self.overview.call_args.kwargs["include_unassigned"])
        self.assertEqual(self.overview.call_args.kwargs["parent_asin"], ["P000000002"])
        self.assertEqual(self.get("overview/summary-cards", category="tub", **CLOSED)["status"], "scope_empty")
        parents = self.get("overview/parent-contribution", **CLOSED, page_size=25)
        self.assertEqual(parents["items"][0]["parent_asin"], PARENT)
        self.assertEqual(parents["items"][0]["sales_share_pct"], "100.00")
        self.assertEqual(self.products.call_args.kwargs["page_size"], 25)

    def test_evidence_link_rejects_reclassification_with_same_release_and_data(self):
        first = self.get("overview/summary-cards", **CLOSED, release_id=409, category="shower")
        params = dict(CLOSED, release_id=409, category="shower", membership_hash=first["membership"]["sha256"])
        self.assertEqual(self.get("overview/summary-cards", **params)["status"], "ready")
        url = "/api/v1/overview/summary-cards"
        for code in ("shower", "faucet"):
            self.members = [(PARENT, CHILD, code, 3, True)]
            response = self.client.get(url, params=params)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["status"], "membership_changed")
            self.assertFalse(response.json()["cards"])
        self.assertEqual(self.client.get(url, params={**params, "membership_hash":"bad"}).status_code, 422)

    def test_missing_day_distinct_from_a_move_and_overlapping_ownership_fails_closed(self):
        self.missing = YESTERDAY
        data = self.get("overview/summary-cards", **CLOSED, child_asin=CHILD)
        self.assertEqual(data["membership"]["missing_child_days"], 1)
        self.assertEqual(data["membership"]["filtered_child_days"], 0)
        self.assertEqual(data["membership"]["changed_parent_children"], 0)
        self.missing = None
        self.members.append((None, CHILD, None, None, True))
        response = self.client.get("/api/v1/overview/summary-cards", params=CLOSED)
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.json()["cards"])

    def test_child_day_disagreement_blocks_totals_even_when_calendar_appears_complete(self):
        self.members.append((PARENT, "C000000002", "shower", 2, True))
        response = self.client.get("/api/v1/overview/summary-cards", params=CLOSED)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "data_unavailable")
        self.assertFalse(response.json()["cards"])

    def test_today_no_hourly_interpolation_no_closed_day_substitution(self):
        data = self.get("overview/today")
        self.assertTrue(data["is_intraday"])
        self.assertEqual(data["collected_at"], "2026-12-01T01:02:03-08:00")
        self.assertIsNone(data["source_updated_at"])
        self.assertEqual(data["sales"]["total_units"], 13)
        self.assertEqual(data["ad_totals"]["spend"], "8.5")
        self.assertFalse(data["is_realtime"])
        self.assertFalse(data["hourly_available"])
        self.assertEqual(data["hours"], [])
        self.assertFalse(data["sp"]["has_scope_rows"])
        self.context.update(last=YESTERDAY, intraday=False)
        self.assertEqual(self.get("overview/today")["status"], "awaiting_realtime")
        self.assertEqual(self.get("overview/summary-cards", date_preset="this_month")["status"],
                         "awaiting_realtime")
        self.assertEqual(self.get("overview/trend", date_preset="this_year")["status"], "range_unavailable")

    def test_snapshot_etag_csv_and_changed_release_rejected(self):
        data = self.get("daily/snapshot", paired=True)
        self.assertEqual(data["report_date"], str(YESTERDAY))
        self.assertEqual(data["lag_days"], 0)
        self.assertEqual(len(data["metrics"]), 7)
        params = {"report_date": data["report_date"], "revision": data["export_revision"]}
        endpoint = "/api/v1/daily/export"
        response = self.client.get(endpoint, params=params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(hashlib.sha256(response.content).hexdigest(), data["export_revision"])
        self.assertEqual(response.headers["ETag"], '"' + data["export_revision"] + '"')
        self.assertIn(CHILD, response.text)
        self.assertEqual(self.client.get(endpoint, params={**params,"revision":"a"*64}).status_code,409)
        self.assertEqual(self.client.get(endpoint, params={"report_date":str(TODAY)}).status_code,404)
        summary = self.client.get("/api/v1/daily/period-logs", params={**CLOSED, "export":"csv"})
        rows = list(csv.DictReader(io.StringIO(summary.content.decode("utf-8-sig"))))
        self.assertEqual([row["开始美西日"] for row in rows], ["2026-11-30", "2026-11-29"])
        self.assertEqual(rows[0]["发布版本"], "409")
        self.assertEqual(rows[0]["ROAS"], "4.00")

    def test_ambiguous_queries_wrong_store_and_read_failures_never_fallback(self):
        for path in ("overview/summary-cards?start_date=2026-11-30", "overview/trend?date_preset=custom",
                     "overview/today?report_date=2026-11-30", "daily/snapshot?parent_asin=broken",
                     "overview/trend?stage=preview", "overview/trend?release_id=1&release_id=2",
                     "overview/trend?metrics=unknown", "daily/snapshot?release_id=0"):
            self.assertEqual(self.client.get("/api/v1/" + path).status_code,422, path)
        self.current.side_effect = InvalidEvidence("store_not_authorized")
        self.assertEqual(self.client.get("/api/v1/overview/trend?store_id=other").status_code,403)
        self.current.side_effect = RuntimeError("private-failure")
        response = self.client.get("/api/v1/daily/snapshot")
        self.assertEqual(response.status_code,503)
        self.assertNotIn("private-failure", response.text)
        self.connect.reset_mock()
        with patch.dict(os.environ, {"RUIYI_STORAGE_BACKEND": ""}):
            self.assertEqual(self.client.get("/api/v1/overview/today").status_code,503)
        self.connect.assert_not_called()

    def test_absent_rules_not_success_or_zero_findings(self):
        for path in ("daily/anomalies", "overview/action-center"):
            result = self.get(path)
            self.assertEqual(result["status"], "awaiting_rule_evidence")
            self.assertIsNone(result["coverage"])
            self.assertEqual(result["items"], [])

    def test_different_acquisition_batch_cannot_label_this_release(self):
        self.context["batches"][YESTERDAY] = "other"
        path = "/api/v1/overview/summary-cards?date_preset=yesterday"
        self.assertEqual(self.client.get(path).status_code, 503)

    @unittest.skipUnless(shutil.which("node"), "Node.js required for the PG workbench adapter")
    def test_pg_adapter_keeps_receipt_values_intraday_and_links_daily_row(self):
        here = Path(__file__).resolve().parents[1]
        template = (here.parent / "prototype" / "index.html").read_text("utf-8")
        adapter = (here / "static" / "v5-workbench.js").read_text("utf-8").split("PilotV5.start();")[0]
        adapter = adapter.replace("return {start, openProducts,", "return {prepareReleasedShell, metricBasis, releasedChart, evidenceLink, openProducts,")
        today = self.get("overview/summary-cards", date_preset="today", child_asin=CHILD, paired=True)
        ledger = self.get("daily/period-logs", **CLOSED, paired=True, compare_base="t2")
        self.zero = True
        direct = self.get("overview/summary-cards", date_preset="today", child_asin=CHILD, paired=True)
        js = """
        const assert = require('node:assert/strict');
        const location = {origin:'https://fixture.example'}, window = {};
        const nodes = {pilotBasisTitle:{}, pilotBasisBody:{},
          pilotMetricBasis:{showModal(){this.open=true},querySelector(){return {}},addEventListener(){}}};
        const document = {getElementById:id=>nodes[id]??(nodes[id]={}),documentElement:{dataset:{v6Pg:''}}};
        const MATRIX_COLS = [], pilotMode = true, state = {chartCompareMode:'metric',selectedMetrics:['acos']};
        """
        for start, end in [("const LX_METRICS =", "const MATRIX_COLS ="),
                           ("function fmtMoney(", "let trendChartInstance")]:
            js += template[template.index(start):template.index(end, template.index(start))] + "\n"
        js += adapter + "\nconst today=" + json.dumps(today) + ",ledger=" + json.dumps(ledger) + ";\n"
        js += "const direct=" + json.dumps(direct) + ";\n"
        js += """
        PilotV5.prepareReleasedShell();
        assert.equal(nodes.dailyTacosLabel.textContent,'TACOS');
        const basis=PilotV5.metricBasis(today);
        assert.equal(basis.values.acos,24.98);
        assert.equal(basis.values.spend,8.5);
        assert.equal(basis.notes.acos,'盘中 · 领星直返');
        assert.equal(basis.warning,'');
        const tooltip=PilotV5.releasedChart(today).pgTooltip;
        assert.match(tooltip.footer([{dataIndex:0}]).join(' '),/领星直返/);
        PilotV5.openMetricBasis('acos',basis);
        const body=nodes.pilotBasisBody.innerHTML;
        assert.match(body,/2026-12-01 01:02:03/);
        assert.match(body,/SBV 分摊/);
        assert.match(body,/24.98%/);
        assert.match(body,/原值 0\\.2498/);
        assert.ok(!body.includes('试点'));
        today.ratio_evidence.acos.numerator='1';
        assert.equal(PilotV5.metricBasis(today).values.acos,null);
        const row=PilotV5.metricBasis(ledger,true);
        assert.equal(row.values.acos,25);
        assert.deepEqual(row.receipts.map(r=>r.day),['2026-11-30']);
        ledger.source_endpoint='period_a + period_b';
        row.period.source_endpoint='day_a';
        PilotV5.openMetricBasis('acos',row);
        assert.match(nodes.pilotBasisBody.innerHTML,/day_a/);
        assert.doesNotMatch(nodes.pilotBasisBody.innerHTML,/period_b/);
        const zero=PilotV5.metricBasis(direct);
        assert.equal(zero.values.acos,100);
        assert.equal(zero.values.tacos,100);
        assert.equal(zero.values.roas,0);
        assert.match(zero.notes.acos,/领星直返/);
        PilotV5.openMetricBasis('tacos',zero);
        assert.match(nodes.pilotBasisBody.innerHTML,/分母为零，保留原值/);
        assert.match(nodes.pilotBasisBody.innerHTML,/100\\.00%/);
        assert.ok(nodes.pilotBasisBody.innerHTML.includes('<td>0.00</td>'));
        const url=PilotV5.evidenceLink('/api/v2/metrics?release_id=409',today);
        assert.equal(new URL(url).searchParams.get('store_id'),'fixture-US');
        for (const bad of ['//other.invalid/api/v2/metrics','/api/v1/auth/me',
            '/api/v2/metrics?release_id=1','/api/v2/metrics?store_id=elsewhere',
            '/api/v2/metrics?release_id=409&release_id=408','javascript:void(0)'])
          assert.equal(PilotV5.evidenceLink(bad,today),null);
        """
        result = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
