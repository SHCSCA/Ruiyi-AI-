"""Synthetic evidence only. Integration uses the same read lane as all V6 routes."""
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import v6_campaigns as ads
from v6_ad_routes import Batch, _day_evidence

A = date(2026, 12, 6)
B = date(2026, 12, 7)
STAMP = datetime(2026, 12, 8, 1, 30, 3, tzinfo=ads.PT)
P = "77000000000000000001"
C = "88000000000000000001"
CHILD = "B123456789"
PARENT = "A123456789"
OTHER = "C123456789"


def source(i, account=P, variant=""):
    scope = ads.scope_of(ads.PATHS[i], {"sid": 1, **({"target_type": variant} if variant else {})})
    return ads.Snapshot(i, variant, account, f"b{i}-{account}-{variant}", scope, STAMP, "lx-ads/3.0.0",
                        "response", "captured", 1, 1)


def entry(*, stamp=STAMP, version="lx-ads/3.0.0", sid=1, state="captured", bid="b48",
          source_kind="response", i=48, filters=None, claimed=P, detected=None, pages=1, rows=1):
    path = ads.PATHS[i]
    scope = ads.scope_of(path, dict(sid=sid, **(filters or {})))
    if claimed is not None:
        scope["profile_id"] = claimed
    return (path, bid, scope, ads.digest(ads.canonical(scope)), detected, stamp, version, source_kind,
            state, pages, rows, rows, True)


SETTINGS = [
    (P, "portfolio", 47, None, "", {"name": "组合", "portfolio_id": 234,
                                    "budget": '{"currencyCode":"USD","policy":"dateRange"}'}),
    (P, "SP", 48, C, "", {"name": "卫浴", "daily_budget": "12.10", "portfolio_id": 234,
                           "state": "paused", "bidding": '{"adjustments":[{"predicate":"top","percentage":25}]}'}),
    (P, "SP", 49, C, "11", {"name": "精准", "default_bid": "0.44"}),
    (P, "SP", 49, C, "12", {"name": "广泛", "default_bid": "0"}),
    (P, "SP", 50, C, "11", {"asin": CHILD, "sku": "A", "state": "enabled"}),
    (P, "SP", 50, C, "11", {"asin": CHILD, "sku": "B", "state": "paused"}),
    (P, "SB", 54, C, "", {"name": "展示", "budget": "400", "budget_type": "lifetime"}),
    (P, "SB", 55, C, "11", {"name": "展示组"}),
    (P, "SB", 57, C, "11", {"asin": [CHILD, OTHER]}),
    ("2", "SD", 60, C, "", {"name": "SD", "budget": 0, "budget_type": "daily"}),
    ("2", "SP", 48, C, "", {"name": "同 ID 另一个账号", "daily_budget": "3.00"}),
]
SOURCES = {(p, i, ""): source(i, p) for p, _, i, *_ in SETTINGS}
SOURCES[P, 53, "keyword"] = source(53, P, "keyword")
COUNTS = [(P, "SP", 53, "keyword", C, "11", 133, False)]
SALES = [
    (P, C, "11", CHILD, "A", PARENT, [A], 1, 100, 2, Decimal("1.21"), 1, 1, 10),
    (P, C, "11", CHILD, "A", OTHER, [B], 1, 200, 4, Decimal("3.12"), 1, 2, 30),
    (P, C, "12", OTHER, "X", OTHER, [A], 1, 30, 2, Decimal("0.40"), 0, 0, 0),
]
EVENTS = [(P, C, "", "DAYPART_BUDGET", 3, STAMP), (P, C, "11", "DAYPART_BID", 1, STAMP)]


def receipt(day, state="captured", profile=P, endpoint=ads.PRODUCT):
    return dict(profile_id=profile, **Batch(day, endpoint, "", state, str(day), "scope").evidence())


def intraday_receipt(*, empty=False, profile=P):
    seen = STAMP - ads.DAY
    report = Batch(B, ads.PRODUCT, "", "empty" if empty else "captured", "a"*64, "b"*64,
                   seen, "lx-ads/3.0.0", "response", rows=0 if empty else 1)
    return dict(profile_id=profile, **_day_evidence(report, seen, seen).evidence())


def directory(level="campaigns", *, sources=SOURCES, entities=SETTINGS, sales=SALES, events=EVENTS,
              counts=COUNTS, reports=None, negative_refs=None, parents=None, **kwargs):
    opt = ads.Options(**{"ad_type": "SP", "profile_id": P, **kwargs})
    if reports is None:
        reports = [receipt(A), receipt(B)]
    if negative_refs is None:
        negative_refs = {(p, None, v): ads._as_ref(None, i, v, s)
                         for (p, i, v), s in sources.items() if i == 53}
    return ads.build_directory(level, opt, A, B, sources, entities, counts, sales, events, parents or {},
                               reports, negative_refs)


class DirectoryContracts(unittest.TestCase):
    def test_intraday_campaign_and_group_excluded_from_complete_amounts_and_filters(self):
        owner=next(iter(ads.focus.PARENTS))
        child=next(iter(ads.focus.members(owner)))
        live=[(P,C,"11",child,"MSKU",owner,*SALES[1][6:])]
        with patch.object(ads.focus,"active",return_value=True):
            for level in ("campaigns","groups"):
                def lookup(**filters):
                    opts=ads.Options(ad_type="SP",profile_id=P,child_asin=child,**filters)
                    return ads.build_directory(level,opts,B,B,{},[],[],live,[],{},[intraday_receipt()],{})
                item,=lookup()["items"]
                self.assertEqual(item["product_coverage"],dict(requested_days=1,available_days=1,
                                 intraday_days=1,intraday_empty_days=0,empty_days=0))
                self.assertEqual(item["coverage_status"],"PARTIAL")
                self.assertIsNone(item["metrics"])
                self.assertEqual(item["observed_metrics"]["spend"],Decimal("3.12"))
                self.assertIn("intraday_product_receipts",item["gaps"])
                self.assertNotIn("incomplete_product_receipts",item["gaps"])
                self.assertEqual(lookup(coverage_status="COMPLETE")["total"],0)
                self.assertEqual(lookup(coverage_status="PARTIAL")["total"],1)
                for where in (dict(spend_min=Decimal("3")),dict(orders_min=1),
                              dict(acos_max=Decimal("10.40")),dict(spend_state="POSITIVE")):
                    self.assertEqual(lookup(**where)["total"],0)
                    observed=lookup(metric_scope="observed",**where)
                    self.assertEqual(observed["total"],1)
                    self.assertIsNone(observed["items"][0]["metrics"])
                self.assertEqual(lookup(spend_state="UNKNOWN")["total"],1)
                self.assertEqual(lookup(metric_scope="observed",spend_state="UNKNOWN")["total"],0)

    def test_open_and_missing_are_independent_even_when_a_live_report_is_empty(self):
        for level in ("campaigns","groups"):
            for empty in (False,True):
                reports=[receipt(A),intraday_receipt(empty=empty)]
                item,=directory(level,reports=reports,sales=SALES[:1],ad_group_id="11")["items"]
                self.assertIsNone(item["metrics"])
                self.assertEqual(item["observed_metrics"]["spend"],Decimal("1.21"))
                self.assertEqual(item["product_coverage"],dict(requested_days=2,available_days=2,
                                  empty_days=int(empty),intraday_days=1,intraday_empty_days=int(empty)))
                self.assertNotIn("incomplete_product_receipts",item["gaps"])
            gaps=[receipt(A,"missing"),intraday_receipt()]
            item,=directory(level,reports=gaps,sales=SALES[1:2],ad_group_id="11")["items"]
            self.assertEqual(item["product_coverage"]["available_days"],1)
            self.assertIn("incomplete_product_receipts",item["gaps"])
            self.assertIn("intraday_product_receipts",item["gaps"])
            item,=directory(level,reports=[intraday_receipt(empty=True)],sales=[],ad_group_id="11")["items"]
            self.assertEqual(item["coverage_status"],"NO_MATCH")
            self.assertIsNone(item["metrics"])
            self.assertIsNone(item["observed_metrics"])
            self.assertEqual(item["product_coverage"]["intraday_empty_days"],1)
            clean=[receipt(A),receipt(B),intraday_receipt(profile="2")]
            item,=directory(level,reports=clean,sales=SALES[:1],ad_group_id="11")["items"]
            self.assertNotIn("intraday_days",item["product_coverage"])
            self.assertEqual(item["coverage_status"],"COMPLETE")

    def test_page_digest_binds_hidden_rows_and_actual_product_dates(self):
        base=directory("groups",page=1,page_size=1)
        self.assertGreater(base["total"],1)
        key=base["membership_digest"]
        self.assertRegex(key,r"^[a-f0-9]{64}$")
        self.assertEqual(key,directory("groups",page=2,page_size=1)["membership_digest"])
        self.assertEqual(key,directory("groups",entities=SETTINGS[::-1])["membership_digest"])
        other=next(row for row in SALES if row[2]!=base["items"][0]["ad_group_id"])
        for index,replacement in ((5,"P999999999"),(6,[B] if other[6]==[A] else [A]),(10,Decimal("0.01"))):
            new=list(other)
            new[index]=replacement
            result=directory("groups",sales=[tuple(new) if x is other else x for x in SALES])
            self.assertEqual(base["total"],result["total"])
            self.assertNotEqual(key,result["membership_digest"])

    def test_snapshot_uses_object_page_for_calendar_membership_and_display(self):
        first=STAMP-timedelta(hours=2)
        sources={(P,i,""):replace(source(i),pages=2,rows=2,page_times=(first,STAMP)) for i in (47,48,49,50)}
        entities=[(*SETTINGS[k],1,1) for k in (0,1,4)]+[(*SETTINGS[2],2,1)]
        data=directory("groups",sources=sources,entities=entities,sales=[],events=[],counts=[],
                       parents={(B,CHILD):PARENT},parent_asin=PARENT)
        item,=data["items"]
        self.assertEqual(item["snapshot"]["observed_at"],STAMP.isoformat())
        self.assertEqual(item["snapshot"]["relative_to_period"],"after")
        self.assertIn("snapshot_outside_report_period",item["gaps"])
        self.assertNotIn("campaign_snapshot_outside_report_period",item["gaps"])
        for record in (data["campaigns"][item["campaign_ref"]],data["portfolios"][item["portfolio_ref"]]):
            self.assertEqual(record["observed_at"],first.isoformat())
            self.assertEqual(record["observed_day"],str(B))
            self.assertTrue(record["within_report_period"])
            self.assertEqual(record["relative_to_period"],"within")
            self.assertEqual((record["page_no"],record["row_no"]),(1,1))
            self.assertEqual(record["batch_received_at"],STAMP.isoformat())
        self.assertEqual(item["links"][0]["observed_days"],[str(B)])
        db=MagicMock()
        ads._parents(db,dict(store_id="foo",sid=1,release_id=1,scope_id="s"),sources,A,B,ads.Options())
        self.assertEqual(db.execute.call_args.args[1][-1],[B])

    def test_multiple_pages_need_provenance_even_when_latest_time_is_known(self):
        first=STAMP-timedelta(days=4)
        s=replace(source(48),pages=2,rows=2,page_times=(first,STAMP))
        for position in ((),(0,1),(3,1),(1,None),(True,2),(1,0)):
            with self.subTest(position=position),self.assertRaises(ads.InvalidEvidence):
                ads._configuration(s,dict(name="test"),position=position)
        with self.assertRaises(ads.InvalidEvidence):
            ads._configuration(replace(s,page_times=()),dict(name="test"),position=(1,1))
        record=ads._inside(ads._configuration(s,dict(name="test"),position=(1,1)),A,B)
        self.assertEqual(record["relative_to_period"],"before")
        self.assertFalse(record["within_report_period"])

    def test_snapshot_ingests_every_page_time_and_refuses_a_late_header(self):
        db=MagicMock()
        ctx=dict(store_id="foo",sid=1,published=STAMP)
        first=STAMP-timedelta(hours=2)
        pages=[("b48",n,{"sid":1,"offset":n-1},1,2,1,1,True,when)
               for n,when in enumerate((first,STAMP),1)]
        db.execute.return_value.fetchall.side_effect=[[entry(rows=2,pages=2)],pages]
        source=ads.snapshots(db,ctx,ads.Options())[P,48,""]
        self.assertEqual(source.page_times,(first,STAMP))
        self.assertIn("b.verified_at>=b.received_at",db.execute.call_args_list[0].args[0])
        # A newer invalid receipt cannot reactivate the older one.
        bad=(*entry()[:-1],False)
        db.execute.return_value.fetchall.side_effect=[[entry(stamp=first,bid="old"),bad]]
        current=ads.snapshots(db,ctx,ads.Options())[P,48,""]
        self.assertEqual((current.batch,current.state),("b48","unverified"))

    def test_unassigned_days_exclude_a_later_parent_and_unknown_snapshots(self):
        orphan_day = (*SALES[0][:5], None, *SALES[0][6:])
        for level in ("campaigns", "groups"):
            item, = directory(level, child_asin=CHILD, unassigned=True,
                              sales=[orphan_day, SALES[1]])["items"]
            self.assertEqual(item["metrics"]["spend"], Decimal("1.21"))
            self.assertEqual(item["links"][0]["observed_days"], [str(A)])
            self.assertEqual(len(item["links"]), 1)
            self.assertEqual(directory(level, child_asin=CHILD, unassigned=True)["total"], 0)
        sources = {**SOURCES, (P, 50, ""): replace(SOURCES[P, 50, ""], received_at=STAMP - ads.DAY)}
        params = dict(child_asin=CHILD, sales=[], sources=sources, unassigned=True)
        self.assertEqual(directory(**params)["total"], 0)
        self.assertEqual(directory(parents={(B, CHILD): PARENT}, **params)["total"], 0)
        self.assertEqual(directory(parents={(B, CHILD): None}, **params)["total"], 1)

    def test_only_complete_product_receipts_publish_metrics(self):
        for state in ("missing", "conflict", "unprojected", "partial", "intraday_only"):
            for level in ("campaigns", "groups"):
                rows = directory(level, reports=[receipt(A), receipt(B, state),
                    receipt(B, profile="2"), receipt(B, endpoint=ads.LOG)], sales=SALES[:1])["items"]
                first = rows[0]
                self.assertIsNone(first["metrics"])
                self.assertEqual(first["observed_metrics"]["spend"], Decimal("1.21"))
                self.assertEqual(first["observed_metrics"]["acos"], Decimal("0.121"))
                self.assertEqual(first["product_coverage"],
                                 dict(available_days=1, requested_days=2, empty_days=0))
                self.assertIn("incomplete_product_receipts", first["gaps"])
        for reports in ([], [receipt(A)], [receipt(A), {**receipt(B), "batch_id": None}]):
            item, = directory(reports=reports, sales=SALES[:1])["items"]
            self.assertIsNone(item["metrics"])
        with self.assertRaises(ads.InvalidEvidence):
            directory(reports=[receipt(A), receipt(A)])

    def test_verified_empty_and_no_matching_product_are_not_missing_receipts(self):
        for state, empty in (("empty", 1), ("captured", 0)):
            item, = directory(reports=[receipt(A), receipt(B, state)], sales=SALES[:1])["items"]
            self.assertEqual(item["metrics"]["spend"], Decimal("1.21"))
            self.assertEqual(item["metrics"]["observed_days"], 1)
            self.assertEqual(item["product_coverage"]["empty_days"], empty)
            self.assertIsNone(item["observed_metrics"])
            self.assertNotIn("incomplete_product_receipts", item["gaps"])
        item, = directory(reports=[receipt(A, "empty"), receipt(B, "empty")], sales=[])["items"]
        self.assertIsNone(item["metrics"])
        self.assertIsNone(item["observed_metrics"])

    def test_financial_rows_never_expanded_by_keyword_sku_or_ad_group(self):
        item, = directory()["items"]
        self.assertEqual(item["metrics"]["spend"], Decimal("4.73"))
        self.assertEqual(item["metrics"]["display"], {"acos": Decimal("11.83"), "roas": Decimal("8.46")})
        self.assertEqual(item["metrics"]["source_rows"], 3)
        self.assertEqual(item["metrics"]["observed_days"], 2)
        self.assertEqual(item["settings_counts"], {"53.keyword": 133})
        self.assertEqual(item["ad_group_count"], 2)
        self.assertEqual(item["snapshot"]["placement_adjustments"][0]["percentage"], 25)
        self.assertEqual(item["snapshot"]["budget"]["daily_amount"], Decimal("12.10"))
        self.assertIsNone(item["snapshot"]["budget"]["effective_day_budget"])
        self.assertIn("snapshot_outside_report_period", item["gaps"])
        self.assertEqual(item["state"], "paused")
        self.assertEqual(item["daypart"]["executed_changes"], {"DAYPART_BUDGET": 3, "DAYPART_BID": 1})
        self.assertIsNone(item["daypart"]["rule_definition"])

    def test_ratio_denominators_are_checked_after_summing_each_scope(self):
        # The second observation can cancel a positive first one. Zero as a
        # numerator is still a real result, but a denominator must be positive.
        for level in ("campaigns", "groups"):
            for base in (Decimal("-1"), Decimal(0), None):
                for field, blocked, inverse in (("spend", "roas", "acos"), ("ad_sales", "acos", "roas")):
                    with self.subTest(level=level, field=field, base=base):
                        correction = base - 2 if base is not None else None
                        amounts = (correction, 2) if field == "spend" else (2, correction)
                        sales = [(*SALES[0][:10], 2, 1, 1, 2), (*SALES[1][:10], amounts[0], 1, 1, amounts[1])]
                        item, = directory(level, ad_group_id="11", sales=sales)["items"]
                        metrics = item["metrics"]
                        self.assertEqual(metrics[field], base)
                        self.assertIsNone(metrics[blocked])
                        self.assertIsNone(metrics["display"][blocked])
                        self.assertEqual(metrics[inverse], base / 4 if base is not None else None)

    def test_campaign_log_coverage_is_per_profile_and_independent_of_product_or_group_days(self):
        def log(day, state="captured", profile=P, variant="campaigns"):
            return dict(receipt(day, state, profile, ads.LOG), variant=variant)

        reports = [receipt(A), receipt(B), log(A), log(B, "intraday_only"),
                   log(B, profile="2"), log(B, variant="adGroups"), log(B - 2 * ads.DAY)]
        item, = directory(reports=reports)["items"]
        self.assertEqual(item["product_coverage"]["available_days"], 2)
        stats = item["daypart"]
        self.assertEqual((stats["campaign_log_days"], stats["requested_days"]), (1, 2))
        self.assertEqual(stats["count_basis"], "distinct_source_per_action")
        self.assertEqual(stats["executed_changes"], {"DAYPART_BUDGET": 3, "DAYPART_BID": 1})
        full, = directory(reports=[receipt(A), log(A), log(B, "empty")], events=[])["items"]
        self.assertIsNone(full["metrics"])
        self.assertEqual(full["daypart"]["campaign_log_days"], 2)
        self.assertIsNone(full["daypart"]["executed_changes"])

    def test_links_follow_date_and_amounts_are_only_from_selected_children(self):
        item, = directory(parent_asin=PARENT, child_asin=CHILD)["items"]
        self.assertEqual(item["metrics"]["spend"], Decimal("1.21"))
        self.assertEqual(item["metrics"]["observed_days"], 1)
        self.assertIn("unobserved_product_days", item["gaps"])
        self.assertEqual(item["links"][0]["observed_days"], [str(A)])
        self.assertEqual(item["links"][0]["source"], "report")
        self.assertEqual(directory(parent_asin=PARENT, child_asin=OTHER)["total"], 0)
        other, = directory(parent_asin=OTHER, child_asin=CHILD)["items"]
        self.assertEqual(other["metrics"]["spend"], Decimal("3.12"))
        self.assertEqual(directory(child_asin=CHILD)["items"][0]["metrics"]["spend"], Decimal("4.33"))

    def test_group_refs_do_not_duplicate_campaign_budgets_or_events(self):
        result = directory("groups")
        a, b = result["items"]
        self.assertEqual(a["campaign_ref"], b["campaign_ref"])
        self.assertEqual(len(result["campaigns"]), 1)
        self.assertEqual(len(result["portfolios"]), 1)
        self.assertIsNone(result["portfolios"][a["portfolio_ref"]]["budget"]["amount"])
        self.assertNotIn("budget", a["snapshot"])
        self.assertEqual(a["snapshot"]["default_bid"], Decimal(".44"))
        self.assertEqual(b["snapshot"]["default_bid"], 0)
        self.assertEqual(a["daypart"]["executed_changes"], {"DAYPART_BID": 1})
        self.assertIsNone(b["daypart"]["executed_changes"])
        self.assertIsNone(b["metrics"]["acos"])
        self.assertEqual(b["metrics"]["roas"], 0)
        self.assertEqual(directory(ad_group_id="12")["items"][0]["metrics"]["spend"], Decimal(".4"))
        self.assertEqual(directory(search="精准")["total"], 1)
        self.assertEqual(directory("groups", search="组合")["total"], 2)
        self.assertEqual(directory(campaign_id="5")["total"], 0)

    def test_profile_channels_and_stable_paging(self):
        all_items = directory(ad_type="ALL", profile_id=None)["items"]
        self.assertEqual(len(all_items), 4)
        for idx, expected in enumerate(all_items, 1):
            one, = directory(entities=SETTINGS[::-1], ad_type="ALL", profile_id=None,
                             page=idx, page_size=1)["items"]
            self.assertEqual(one, expected)
        sb, = directory(ad_type="SB")["items"]
        self.assertEqual(sb["child_asins"], sorted([CHILD, OTHER]))
        self.assertEqual(sb["snapshot"]["budget"]["amount"], 400)
        self.assertIsNone(sb["snapshot"]["budget"]["daily_amount"])
        self.assertIsNone(sb["metrics"])
        sd, = directory(ad_type="SD", profile_id="2")["items"]
        self.assertEqual(sd["snapshot"]["budget"]["daily_amount"], 0)
        orphan, = directory(profile_id="2")["items"]
        self.assertIsNone(orphan["metrics"])
        self.assertEqual(orphan["snapshot"]["budget"]["amount"], 3)
        ads.canonical(all_items)

    def test_rank_by_numeric_spend_then_identity_not_channel_or_input_order(self):
        def sale(campaign, amount):
            return (P, campaign, "11", CHILD, "A", PARENT, [A], 1, 1, 1, amount, 1, 1, 10)

        sales = [sale("8", "0.25"), sale("8", "9.75"), sale("5", "2.00"),
                 sale("9", "10.00"), sale("3", "0.00"), sale("6", None), sale("6", "100.00")]
        args = dict(ad_type="ALL", counts=[], events=[])
        first = directory(sales=sales, page_size=3, **args)
        self.assertEqual([x["campaign_id"] for x in first["items"]], ["8", "9", "5"])
        self.assertEqual(first["items"][0]["metrics"]["spend"], Decimal("10.00"))
        second = directory(sales=sales[::-1], page=2, page_size=3, **args)
        self.assertEqual([x["campaign_id"] for x in second["items"]], ["3", "6", C])
        self.assertEqual(second["items"][0]["metrics"]["spend"], 0)
        self.assertIsNone(second["items"][1]["metrics"]["spend"])
        self.assertIsNone(second["items"][2]["metrics"])
        selected = directory(sales=sales, child_asin=CHILD, parent_asin=PARENT, **args)
        self.assertEqual([x["campaign_id"] for x in selected["items"]], ["8", "9", "5", "3", "6"])

    def test_missing_duplicate_and_malformed_evidence(self):
        item, = directory(entities=[])["items"]
        self.assertIsNone(item["snapshot"])
        self.assertIn("campaign_snapshot_missing", item["gaps"])
        self.assertEqual(item["metrics"]["spend"], Decimal("4.73"))
        item, = directory(entities=SETTINGS + [SETTINGS[1]])["items"]
        self.assertIsNone(item["snapshot"])
        self.assertIn("campaign_conflict", item["gaps"])
        self.assertIsNone(ads._budget(48, {"daily_budget": "NaN"})["amount"])
        self.assertIsNone(ads._budget(60, {"budget": -1})["amount"])
        self.assertIsNone(ads._totals([([A], 1, (1, 2, 0, 0, None, None))], 1)["ad_sales"])
        self.assertIsNone(ads._totals([], 2))


class SourceContracts(unittest.TestCase):
    def setUp(self):
        self.ctx = dict(store_id="foo", sid=1, published=STAMP + timedelta(hours=1))

    def ods_negatives(self, first, last, *others, reverse=False):
        db = MagicMock()
        filters = dict(target_type="keyword")
        latest = entry(i=53, filters=filters, bid="ods", stamp=last, pages=2, rows=2)
        headers = [latest, *others]
        pages = [("ods", n, dict(sid=1, offset=n - 1, **filters), 1, 2, 1, 1, True, stamp)
                 for n, stamp in enumerate((first, last), 1)]
        db.execute.return_value.fetchall.side_effect = [headers[::-1] if reverse else headers, pages]
        return ads.snapshots(db, self.ctx, ads.Options(profile_id=P, ad_type="SP"))

    def test_ods_page_window_blocks_ambiguous_campaign_empty_in_both_views(self):
        from v6_ad_archive import _negative_query, _negative_sources
        from v6_ad_routes import Scope

        q = Scope(A, B, P, C, "11")
        options = ads.Options(profile_id=P, campaign_id=C, ad_type="SP")
        sources = self.ods_negatives(STAMP, STAMP + timedelta(minutes=20))
        self.assertEqual(sources[P, 53, "keyword"].first_received_at, STAMP)
        for minute, expected in ((-1, "captured"), (0, "conflict"), (15, "conflict"),
                                 (20, "conflict"), (21, "empty")):
            with self.subTest(minute=minute):
                when = STAMP + timedelta(minutes=minute)
                candidate = ("keyword", "campaign", "scope", "empty", 0, when, when, C)
                db = MagicMock()
                installed = MagicMock()
                installed.fetchone.return_value = (True,)
                db.execute.side_effect = [installed, [(P, *candidate)], installed, [candidate]]
                refs = ads._negative_refs(db, self.ctx, sources, options)
                selected = ads._negative_ref(refs, P, C, "keyword")
                detail, _ = _negative_sources(db, self.ctx, q, sources)
                self.assertEqual(selected, detail)
                self.assertEqual(selected.state, expected)
                self.assertEqual(ads._negative_ref(refs, P, "2", "keyword").state, "captured")
                if minute == 15:
                    evidence = ads._negative_evidence(refs, P, C, "keyword")
                    self.assertEqual(evidence["first_received_at"], STAMP.isoformat())
                    self.assertEqual(evidence["reason"], "ambiguous_negative_snapshot")
                if expected != "captured":
                    self.assertEqual(_negative_query(self.ctx, q, [detail], True, ""), (None, []))
                    with patch.object(ads, "_target_counts", return_value=COUNTS):
                        self.assertEqual(ads._combined_counts(db, self.ctx, sources, options, refs), [])

    def test_overlapping_ods_batches_respect_variant_version_and_new_capture(self):
        def previous(minute, **kwargs):
            return entry(i=53, filters=dict(target_type=kwargs.pop("variant", "keyword")),
                         stamp=STAMP + timedelta(minutes=minute), **kwargs)

        end = STAMP + timedelta(minutes=20)
        older = previous(-1, bid="old")
        overlap = previous(15, bid="overlap", state="empty", rows=0)
        replay = previous(20, bid="replay", version="lx-ads/2.0.0")
        other = previous(17, bid="other", variant="target")
        for reverse in (False, True):
            for minute, expected in ((0, "conflict"), (15, "conflict"), (16, "captured")):
                with self.subTest(minute=minute, reverse=reverse):
                    start = STAMP + timedelta(minutes=minute)
                    sources = self.ods_negatives(start, end, older, overlap, replay, other, reverse=reverse)
                    source = sources[P, 53, "keyword"]
                    self.assertEqual((source.batch, source.state), ("ods", expected))
                    self.assertEqual(source.first_received_at, start)
                    self.assertEqual(bool(ads._selectors(sources, {53})), expected == "captured")

    def test_newer_campaign_can_resolve_ods_conflict_only_for_its_own_scope(self):
        end = STAMP + timedelta(minutes=20)
        overlap = entry(i=53, filters=dict(target_type="keyword"), bid="earlier",
                        stamp=STAMP + timedelta(minutes=5))
        sources = self.ods_negatives(STAMP, end, overlap)
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True,)
        db.execute.return_value.__iter__.return_value = [
            (P, "keyword", "new", "sc", "checked", 2, end + timedelta(minutes=2), end + timedelta(minutes=1), C),
            (P, "keyword", "overlap", "sc", "checked", 2, end, STAMP, C)]
        refs = ads._negative_refs(db, self.ctx, sources, ads.Options())
        selected = ads._negative_ref(refs, P, C, "keyword")
        self.assertEqual((selected.state, selected.batch_id), ("captured", "new"))
        self.assertEqual(ads._negative_ref(refs, P, "2", "keyword").state, "conflict")

    def test_unassigned_and_category_restrict_actual_release_rows_only(self):
        db = MagicMock()
        ctx = dict(self.ctx, release_id=7, scope_id="store-scope")
        options = ads.Options(profile_id=P, child_asin=CHILD, unassigned=True, category="unclassified")
        refs = {(A, ads.PRODUCT, ""): Batch(A, ads.PRODUCT, "", "captured", "daily", "a")}
        with patch.object(ads, "select_batches", return_value=refs):
            ads._report_rows(db, ctx, [P], options, A, B)
        sql, args = db.execute.call_args.args
        self.assertIn("p.batch_id IS NOT NULL AND p.parent_asin IS NULL", sql)
        self.assertIn("p.report_date=r.report_date", sql)
        self.assertIn("c.parent_asin=p.parent_asin", sql)
        self.assertEqual(args[-2:], (CHILD, "unclassified"))
        ads._parents(db, ctx, SOURCES, A, STAMP.date(), options)
        sql, args = db.execute.call_args.args
        self.assertIn("d.parent_asin IS NULL", sql)
        self.assertIn("c.parent_asin=d.parent_asin", sql)
        self.assertEqual(args[-1], "unclassified")
        request = MagicMock(query_params={})
        with self.assertRaises(ads.HTTPException):
            ads.selection(request, parent_asin=PARENT, unassigned=True, search="")

    def test_newer_empty_campaign_suppresses_ods_count_and_search(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True,)
        db.execute.return_value.__iter__.return_value = [
            (P, "keyword", "bulk", "sc", "empty", 0, STAMP + timedelta(seconds=1), C)]
        options = ads.Options(profile_id=P, campaign_id=C, search="obsolete")
        refs = ads._negative_refs(db, self.ctx, SOURCES, options)
        sql, args = db.execute.call_args.args
        self.assertIn("verified_at<=%s", sql)
        self.assertEqual(args[:4], ("foo", 1, self.ctx["published"], self.ctx["published"]))
        self.assertEqual(ads._negative_ref(refs, P, C, "keyword").state, "empty")
        self.assertEqual(ads._negative_ref(refs, P, "2", "keyword").source, "response")
        old = (P, "SP", 53, "keyword", C, "11", 133, True)
        with patch.object(ads, "_target_counts", return_value=[old]):
            counts = ads._combined_counts(db, self.ctx, SOURCES, options, refs)
        self.assertEqual(counts, [])
        self.assertEqual(directory(search="obsolete", counts=counts, negative_refs=refs)["total"], 0)
        item = directory("groups", counts=counts, negative_refs=refs)["items"][0]
        self.assertNotIn("53.keyword", item["settings_counts"])
        self.assertEqual(item["negative_evidence"][0]["batch_id"], "bulk")
        self.assertEqual(item["negative_evidence"][0]["state"], "empty")

    def test_bulk_count_and_search_use_same_snapshot_scope_and_account(self):
        options = ads.Options(profile_id=P, ad_type="SP", campaign_id=C, ad_group_id="11")
        sources = {k: v for k, v in SOURCES.items() if k[1] != 53}
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True,)
        db.execute.return_value.__iter__.return_value = [
            (P, "keyword", "store", "s", "checked", 50, STAMP, None),
            (P, "keyword", "fresh", "sc", "checked", 2, STAMP + timedelta(minutes=1), C)]
        refs = ads._negative_refs(db, self.ctx, sources, options)
        self.assertEqual(ads._negative_ref(refs, P, "99", "keyword").batch_id, "store")
        self.assertEqual(ads._negative_ref(refs, P, C, "keyword").batch_id, "fresh")
        db.execute.return_value.__iter__.return_value = [
            (P, "keyword", C, "11", "store", "s", 50, True),
            (P, "keyword", C, "11", "fresh", "other", 100, True),
            ("2", "keyword", C, "11", "fresh", "sc", 3, True),
            (P, "keyword", C, "11", "fresh", "sc", 2, True)]
        counts = ads._combined_counts(db, self.ctx, sources, options, refs)
        sql, params = db.execute.call_args.args
        self.assertIn("jsonb_array_length(n.entries)", sql)
        self.assertNotIn("negative_snapshot", sql)
        self.assertEqual(params[-2:], [C, "11"])
        self.assertEqual(counts, [(P, "SP", 53, "keyword", C, "11", 2, True)])
        search = "a%_b"
        found = ads._combined_counts(db, self.ctx, sources, replace(options, search=search), refs)
        sql, params = db.execute.call_args.args
        self.assertIn("negative_snapshot", sql)
        self.assertNotIn(search, sql)
        self.assertEqual(params[0], search)
        self.assertEqual(found, counts)
        group, = directory("groups", sources=sources, search=search, counts=found,
                           negative_refs=refs)["items"]
        self.assertEqual(group["settings_counts"], {"53.keyword": 2})
        self.assertEqual(group["negative_evidence"][0]["batch_id"], "fresh")

    def test_tied_negative_snapshots_block_older_matches(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (True,)
        db.execute.return_value.__iter__.return_value = [
            (P, "keyword", "tied", "scope", "checked", 10, STAMP, C)]
        refs = ads._negative_refs(db, self.ctx, SOURCES, ads.Options())
        self.assertEqual(ads._negative_ref(refs, P, C, "keyword").state, "conflict")
        with patch.object(ads, "_target_counts", return_value=COUNTS):
            self.assertEqual(ads._combined_counts(db, self.ctx, SOURCES, ads.Options(), refs), [])

    def test_newer_partial_and_tied_batch_block_fallback(self):
        key = P, 48, ""
        one = entry(version="v1", bid="old")
        two = entry(version="v2", bid="new", source_kind="extracted")
        self.assertEqual(ads._latest([one, two], 1, P)[key].source, "extracted")
        self.assertEqual(ads._latest([one, two, entry(version="v2")], 1, P)[key].state, "conflict")
        bad = entry(stamp=STAMP + timedelta(seconds=2), state="partial")
        selected = ads._latest([one, two, bad], 1, P)
        self.assertEqual(selected[key].state, "partial")
        self.assertEqual(ads._selectors(selected, ads.CAMPAIGNS), [])
        self.assertEqual(ads._latest([entry(sid=2), entry(claimed="2"), entry(claimed=None),
                                      entry(i=53, filters={"target_type": "keyword", "campaign_id": C})], 1, P), {})
        self.assertIn(key, ads._latest([entry(claimed=None, detected=P)], 1, P))

    def test_page_identity_and_cutoff(self):
        item = replace(source(48), rows=2, pages=2)
        page = (1, {"sid": 1, "offset": 0}, 1, 2, 1, 1, True, STAMP)
        nxt = (2, {"sid": 1, "offset": 1}, *page[2:])
        self.assertTrue(ads._validate_pages(item, [page, nxt]))
        self.assertFalse(ads._validate_pages(item, [page]))
        for bad in ((2, page[1], *nxt[2:]), (*nxt[:-2], False, STAMP),
                    (*nxt[:-1], STAMP + timedelta(seconds=1)), (2, nxt[1], 1, 2, 0, 0, True, STAMP)):
            self.assertFalse(ads._validate_pages(item, [page, bad]))
        result = ads.coverage([P], ads.Options(ad_type="SP"), SOURCES, [{"state": "empty"}])
        self.assertFalse(result["full_coverage"])
        self.assertEqual(result["report_states"], {"empty": 1})
        missing, = [s for s in result["settings"] if s["endpoint_id"] == 53 and s["variant"] == "target"]
        self.assertEqual(missing["state"], "missing")

    def test_config_predicates_do_not_trim_validation_or_parent_references(self):
        db = MagicMock()
        ctx = dict(store_id="foo", sid=1, published=STAMP)
        options = ads.Options(profile_id=P, campaign_id=C, ad_group_id="11", child_asin=CHILD)
        db.execute.return_value.fetchall.side_effect = [
            [entry()],
            [("b48", 1, {"sid": 1, "offset": 0}, 1, 1, 1, 1, False, STAMP)]]
        source = ads.snapshots(db, ctx, options)[P, 48, ""]
        self.assertEqual(source.state, "incomplete")
        (header_sql, header_params), (page_sql, page_params) = (c.args for c in db.execute.call_args_list)
        self.assertEqual(header_params[-2:], (P, P))
        self.assertIn("b.verified_at<=%s", header_sql)
        self.assertIn("o.batch_id=p.batch_id AND o.page_no=p.page_no", page_sql)
        self.assertIn("o.raw_payload->>'profile_id'", page_sql)
        self.assertNotIn("campaign_id", page_sql)
        self.assertNotIn("ad_group_id", page_sql)
        self.assertEqual(page_params[1], ["b48"])

        db = MagicMock()
        sources = {k: v for k, v in SOURCES.items() if k[0] == P}
        ads._entities(db, sources, options)
        sql, params = db.execute.call_args.args
        self.assertIn("selected_rows AS MATERIALIZED", sql)
        self.assertIn("WHERE batch_id=ANY(%s::text[])", sql)
        self.assertNotIn(C, sql)
        self.assertEqual(params[2:], [C, "11"])
        self.assertIn("c.endpoint=47 OR", sql)
        self.assertIn("c.endpoint IN (47,48,54,60)", sql)
        self.assertEqual(set(params[1]), {s.batch for s in sources.values() if s.endpoint != 53})
        self.assertNotIn("negative_text", sql)
        ads._target_counts(db, sources, options)
        sql, params = db.execute.call_args.args
        self.assertNotIn("keyword_text", sql)
        self.assertEqual(params[1], [sources[P, 53, "keyword"].batch])
        keyword = "10%_off"
        ads._target_counts(db, sources, replace(options, search=keyword))
        sql, params = db.execute.call_args.args
        self.assertIn("keyword_text", sql)
        self.assertNotIn(keyword, sql)
        self.assertEqual(params[-1], keyword)

    def test_report_ids_are_pushed_down_but_daypart_scope_never_allocated_by_asin(self):
        db = MagicMock()
        args = dict(profile_id=P, campaign_id=C, ad_group_id="11", child_asin=CHILD, parent_asin=PARENT)
        options = ads.Options(**args)
        ctx = dict(store_id="foo", sid=1, release_id=2, scope_id="s", published=STAMP)
        refs = {(A, e, v): Batch(A, e, v, "captured", f"batch-{v}", f"scope-{v}")
                for e, v in [(ads.PRODUCT, ""), (ads.LOG, "adGroups")]}
        with patch.object(ads, "select_batches", return_value=refs) as select:
            ads._report_rows(db, ctx, [P], options, A, B)
        select.assert_called_once_with(db, ctx, A, B, P, [ads.PRODUCT, ads.LOG])
        (sql, params), (log_sql, log_params) = (c.args for c in db.execute.call_args_list)
        self.assertIn("d.campaign_id=%s", sql)
        self.assertIn("d.ad_group_id=%s", sql)
        self.assertIn("p.parent_asin=%s", sql)
        self.assertIn("d.child_asin=%s", sql)
        self.assertEqual(params[-4:], (C, "11", CHILD, PARENT))
        self.assertEqual(log_params[-2:], (C, "11"))
        self.assertIn("d.ad_group_id='' AND d.object_type='AD_GROUP'", log_sql)
        self.assertIn("THEN d.object_id ELSE d.ad_group_id END=%s", log_sql)
        self.assertIn("d.context_note IS DISTINCT FROM 'unchanged'", log_sql)
        self.assertNotIn("child_asin", log_sql)

    def test_daypart_counts_only_paired_changes_by_batch_page_and_original_row_per_action(self):
        db = MagicMock()
        ctx = dict(store_id="fixture", sid=1, release_id=2, scope_id="s", published=STAMP)
        refs = {(A, ads.LOG, "campaigns"): Batch(A, ads.LOG, "campaigns", "captured", "good", "s"),
                (B, ads.LOG, "campaigns"): Batch(B, ads.LOG, "campaigns", "intraday_only", "stale", "s")}
        with patch.object(ads, "select_batches", return_value=refs):
            _, _, evidence = ads._report_rows(db, ctx, [P], ads.Options(), A, B)
        db.execute.assert_called_once()
        sql, params = db.execute.call_args.args
        self.assertEqual({r["state"] for r in evidence}, {"captured", "intraday_only"})
        self.assertEqual(json.loads(params[0]), [dict(batch="good", day=str(A), scope="s", profile=P)])
        # A source is batch:page:row; its fourth component is a projected field.
        compact = "".join(sql.split())
        self.assertIn("count(DISTINCT(d.batch_id,split_part(d.event_id,':',2),split_part(d.event_id,':',3)))",
                      compact)
        self.assertNotIn("split_part(d.event_id,':',4)", compact)
        self.assertIn("d.action_type,count(DISTINCT", compact)
        self.assertIn("GROUPBY1,2,3,4", compact)
        self.assertIn("d.context_note='changed'", sql)
        self.assertIn("d.execution_source='DAYPARTING'", sql)
        self.assertIn("d.raw_payload->>'function_name'='TimingTactics'", sql)
        self.assertIn("btrim(d.before_value)<>btrim(d.after_value)", compact)
        for side in ("before","after"):
            self.assertIn(f"lower(btrim(d.{side}_value))<>'null'",compact)
            self.assertIn(f"rtrim(btrim(d.{side}_value),'%%')::numeric>=0",compact)
        self.assertIn("upper(btrim(d.before_value))<>upper(btrim(d.after_value))", compact)
        # Preserve the same units in comparisons. Escape literal '%' when
        # psycopg processes placeholders, including the validation regex.
        self.assertNotIn("%", sql.replace("%%", "").replace("%s", ""))
        self.assertIn("(right(btrim(d.before_value),1)='%%')=(right(btrim(d.after_value),1)='%%')", compact)
        self.assertIn("rtrim(btrim(d.before_value),'%%')::numeric<>rtrim(btrim(d.after_value),'%%')::numeric",
                      compact)

    def test_period_and_release_scope(self):
        with self.assertRaises(ads.InvalidEvidence):
            ads.period({"first": A, "last": B}, ads.Options(start_date=B, end_date=A))
        ctx = dict(first=A, last=B, published=STAMP, scope_id="s", store_id="foo", sid=1, release_id=2)
        db = MagicMock()
        refs = {(A, ads.PRODUCT, ""): Batch(A, ads.PRODUCT, "", "captured", "daily", "a"),
                (A, ads.LOG, "campaigns"): Batch(A, ads.LOG, "campaigns", "captured", "log", "b"),
                (B, ads.LOG, "campaigns"): Batch(B, ads.LOG, "campaigns", "captured", "log", "b"),
                (B, ads.PRODUCT, ""): Batch(B, ads.PRODUCT, "", "unprojected", "skip", "c")}
        with patch.object(ads, "select_batches", return_value=refs):
            _, _, evidence = ads._report_rows(db, ctx, [P], ads.Options(window=14), A, B)
        self.assertEqual(len(evidence), 4)
        (sql, params), (log_sql, log_params) = (c.args for c in db.execute.call_args_list)
        self.assertIn("sales_14d", sql)
        self.assertIn("r.release_id=%s", sql)
        self.assertIn("p.report_date=r.report_date", sql)
        self.assertNotIn("skip", params[0])
        self.assertEqual(params[1:5], (2, "s", "foo", 1))
        self.assertIn("d.event_date_pst=x.day", log_sql)
        self.assertIn("d.profile_id=x.profile", log_sql)
        self.assertEqual(log_params[0].count('"batch":"log"'), 2)


if __name__ == "__main__":
    unittest.main()
