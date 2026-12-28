"""Read-only non-SP evidence and configuration coverage. No real PG or HTTP calls."""
from dataclasses import astuple, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from itertools import permutations
import json
import os
import unittest
from unittest.mock import MagicMock, patch

import v6_ad_archive as archive
import v6_ad_routes as ads
from lx_collect_routes import Job, PATHS
from v6_metrics import InvalidEvidence
from v6_store import canonical, digest, scope_of

DAY = date(2026, 12, 7)
STAMP = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
CTX = dict(store_id="test", sid=99, published=STAMP, release_id=3, stage="preview", first=DAY, last=DAY)
SB = ads.Scope(DAY, DAY, "8", "90", "12", ad_type="SB")
SP = replace(SB, ad_type="SP")
SD = replace(SB, ad_type="SD")


def captured(i, variant=""):
    return ads.Batch(DAY, PATHS[i], variant, "captured", digest(str(i)), digest(variant), STAMP,
                     "fixture", "response", rows=1)


def raw_batch(i, variant="", channel="SB"):
    job = Job(i, CTX["sid"], str(DAY), "8", sponsored_type=channel.lower() if i == 1 else "",
              operate_type=variant if i == 1 else "", target_type=variant if i == 15 else "")
    req = job.request(100, 1, 0, None)
    scope = {**scope_of(job.path, req), "profile_id": "8"}
    b = ads.Candidate(digest(job.path), job.path, digest(canonical(scope)), scope, 99, "USD",
                      "product-1+ads/3", STAMP, "response", "captured", True, 1, 1, 1, False)
    return b, req


def provider_row(**attrs):
    return {**dict.fromkeys(ads.COLUMNS), "cost": Decimal("12.00"), "impressions": 12, "clicks": 4,
            "sales": Decimal("40"), "orders": 1, **attrs}


class ReportSources(unittest.TestCase):
    def test_ods_identity_profile_and_day_are_required(self):
        for i, variant in ((12, ""), (13, ""), (15, "keyword"), (1, "campaigns"), (20, "")):
            q = SB if i != 20 else SD
            b, req = raw_batch(i, variant)
            for valid in (True, False):
                with self.subTest(i=i, valid=valid):
                    db = MagicMock()
                    db.execute.side_effect = [[(*astuple(b), DAY)],
                                              [(b.batch_id, 1, req, 1, 1, STAMP, 1, 1)],
                                              [(b.batch_id, 1, valid, True)]]
                    refs = archive.daily(db, CTX, q, [i])
                    observed = next(r for r in refs if r.variant == variant)
                    self.assertEqual(observed.state, "captured" if valid else "conflict")
                    self.assertIn("received_at<=%s AND verified_at<=%s", db.execute.call_args_list[0].args[0])
                    self.assertIn("profile_id", db.execute.call_args.args[0])
                    if i == 15:
                        self.assertIn("count(DISTINCT", db.execute.call_args.args[0])

    @unittest.skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"isolated PG required")
    def test_pg_object_page_and_archive_time_guard(self):
        from v6_store import Page, connect, install, ingest, register_dictionary
        from lx_contract import V3_VERSION
        import v6_campaigns as directory
        with connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db, db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            install(db,"cfg-fixture",99)
            register_dictionary(db,V3_VERSION)
            first=datetime.fromisoformat("2026-12-07T23:59:55-08:00")
            last=first+timedelta(seconds=8)

            def receipt(i,value,when,no):
                raw=canonical(dict(code=0,data=[value],total=2)).encode()
                query=dict(sid=99,offset=no-1)
                # Keep the same receipt metadata on both pages. The actual local
                # object day must still come from the page and never this label.
                return Page.parse(dict(endpoint=PATHS[i],page=no,sha256=digest(raw),observed=when,
                                 report_date=str(last.date()),records=1,total=2,request=query),raw)
            campaign=dict(profile_id=8,campaign_id=90,state="enabled",daily_budget="4.25",bidding="{}")
            batch=ingest(db,"cfg-fixture",99,[receipt(48,campaign,first,1),
                receipt(48,dict(campaign,campaign_id=91),last,2)],version=V3_VERSION)
            self.assertEqual(batch["state"],"captured")
            ctx=dict(store_id="cfg-fixture",sid=99,published=db.execute("SELECT clock_timestamp()").fetchone()[0])
            options=directory.Options(profile_id="8",ad_type="SP")
            refs=directory.snapshots(db,ctx,options)
            entities=directory._entities(db,refs,options)
            listing=directory.build_directory("campaigns",options,DAY,DAY,refs,entities,[],[],[],{},[],{})
            observed={r["campaign_id"]:r["snapshot"] for r in listing["items"]}
            self.assertEqual(observed["90"]["observed_at"],first.isoformat())
            self.assertEqual(observed["91"]["observed_at"],last.isoformat())
            self.assertEqual(observed["90"],archive._strategy(db,SP,refs)["campaign"])
            db.execute("UPDATE v6.sys_batch SET verified_at=received_at-interval '1 second' WHERE batch_id=%s",
                       (batch["batch"],))
            self.assertEqual(directory.snapshots(db,ctx,options)["8",48,""].state,"unverified")

            event=dict(profile_id=8,campaign_id=90,ad_group_id=12,object_id=100,operate_type="negativeKeywords",
                       sponsored_type="sb",operate_time="2026-12-07 23:59:56",change_type="delete",
                       function_name="WebPage",operate_before=[],operate_after=[])
            logs=ingest(db,"cfg-fixture",99,[receipt(1,event,first,1),
                 receipt(1,dict(event,object_id=101),last,2)],version=V3_VERSION)
            self.assertEqual(logs["state"],"captured")
            ref=replace(captured(1,"negativeKeywords"),batch_id=logs["batch"],received_at=last)
            with self.assertRaisesRegex(InvalidEvidence,"unverified_ad_operation"):
                archive._timeline(db,SB,[ref],1,10,False)

    def test_provider_default_never_enters_7d(self):
        with patch.object(archive, "daily", return_value=[captured(13), captured(12)]), \
                patch.object(ads, "_rows", side_effect=[[provider_row(report_date=DAY)],
                             [provider_row(day=DAY, creative_type="COLLECTION", placement_code="TOP")]]):
            body = archive.read_archive(None, CTX, "group", SB, 1, 50)
        self.assertEqual(body["family"], "SB_including_SBV")
        self.assertEqual(body["source"], "hsaAdGroupReports")
        for r in (body["items"][0], body["campaign_placements"][0]):
            m = r["metrics"]
            self.assertIsNone(m["sales"])
            self.assertIsNone(m["windows"]["7"]["sales"])
            self.assertIsNone(m["provider_metrics"]["window_days"])
            self.assertEqual(m["provider_metrics"]["display"]["acos"], Decimal(30))
            self.assertEqual(m["provider_metrics"]["orders"], 1)

    def test_exact_query_and_ods_projection_scope(self):
        text = " 不归一 A% "
        sql, args = archive.report_facts(SB, [captured(15, "keyword"), captured(12)], ads.QUERY,
                                         text, "keyword", "9007199254740995")
        self.assertEqual([p["variant"] for p in json.loads(args[0])], ["keyword"])
        self.assertNotIn(text, sql)
        self.assertIn(text, args)
        self.assertIn("NULL::numeric AS sales_7d", sql)
        self.assertIn("a->>'sales'", sql)
        self.assertIn("a->>'ad_group_id'", sql)
        self.assertIn("a->>'profile_id'=%s", sql)

    def test_sd_matched_targets_are_not_queries(self):
        for mode in ("terms", "term-days"):
            db = MagicMock()
            result = archive.read_archive(db, CTX, mode, SD, 1, 50, query="x")
            self.assertEqual(result["status"], "unsupported")
            self.assertFalse(result["items"])
            db.execute.assert_not_called()
        sql, args = archive.report_facts(SD, [captured(20)], ads.PRODUCT)
        self.assertIn("a->>'sales_7d'", sql)
        self.assertIn("NULL::numeric AS same_units_7d", sql)

    def test_sb_campaign_operation_preserves_precise_source(self):
        payload = dict(operate_type="sbCampaigns", operate_time="2026-12-07 00:21:14",
                       function_name="WebPage", change_type="update", object_id="90",
                       operate_before=[dict(code="IN_BUDGET", value="yes")],
                       operate_after=[dict(code="IN_BUDGET", value="no")])
        row = dict(a=payload, bid="abc", variant="campaigns", day=DAY, page_no=1, row_no=3,
                   received_at=STAMP,observed_at=STAMP)
        event, = archive._event_rows(row, SB)
        self.assertEqual(event["occurred_at"].isoformat(), "2026-12-07T00:21:14-08:00")
        self.assertEqual(event["field_changed"], "IN_BUDGET")
        self.assertEqual(event["action_type"], "OTHER")
        self.assertEqual(event["level"], "campaign")
        self.assertEqual(event["operate_type"], "sbCampaigns")
        self.assertEqual(event["event_id"], "abc:1:3:1")
        with self.assertRaises(InvalidEvidence):
            list(archive._event_rows({**row, "day": DAY + timedelta(days=1)}, SB))
        for observed in (None,STAMP+timedelta(seconds=1),
                         datetime.fromisoformat("2026-12-07T00:21:13-08:00")):
            with self.subTest(observed=observed), self.assertRaisesRegex(InvalidEvidence,"invalid_operation_time"):
                list(archive._event_rows(dict(row,observed_at=observed), SB))

    def test_archive_rejects_future_event_on_early_page_even_when_the_last_page_is_later(self):
        source=captured(1,"negativeKeywords")
        operation=dict(operate_type="negativeKeywords", operate_time="2026-12-07 13:45:01",
                       function_name="WebPage",change_type="delete",object_id="21",ad_group_id="12",
                       operate_before=[],operate_after=[])
        early=datetime.fromisoformat("2026-12-07T13:45:00-08:00")
        db=MagicMock()
        def records(stamp):
            return [(source.batch_id,DAY,"negativeKeywords",1,2,operation,stamp)]
        db.execute.return_value=records(early)
        with self.assertRaisesRegex(InvalidEvidence,"unverified_ad_operation"):
            archive._timeline(db,SB,[source],1,10,False)
        self.assertIn("p.batch_id=o.bid AND p.page_no=o.page_no",db.execute.call_args.args[0])
        db.execute.return_value=records(early+timedelta(seconds=1))
        one,=archive._timeline(db,SB,[source],1,10,False)["items"]
        self.assertEqual(one["action_type"],"NEGATIVE_REMOVE")
        self.assertIsNone(one["negative_match_type"])

    def test_strategy_preserves_page_ordinal_and_local_period_across_midnight(self):
        from v6_campaigns import Snapshot
        first=datetime.fromisoformat("2026-12-07T23:59:55-08:00")
        last=first+timedelta(seconds=8)
        refs={("8",i,""): Snapshot(i,"","8",str(i),{},last,"v3","response","captured",2,4,
                                     page_times=(first,last)) for i in (48,49)}
        db=MagicMock()
        db.execute.return_value.fetchall.side_effect=[
            [(dict(name="one",daily_budget="5"),1,2)],[(dict(default_bid="0.30"),2,1)]]
        result=archive._strategy(db,SP,refs)
        self.assertEqual(result["campaign"]["observed_at"],first.isoformat())
        self.assertEqual(result["campaign"]["batch_received_at"],last.isoformat())
        self.assertEqual(result["campaign"]["page_no"],1)
        self.assertEqual(result["campaign"]["row_no"],2)
        self.assertEqual(result["campaign"]["relative_to_period"],"within")
        self.assertEqual(result["group"]["relative_to_period"],"after")
        self.assertFalse(result["group"]["within_report_period"])
        self.assertIn("raw_payload,page_no,row_no",db.execute.call_args.args[0])

    def test_repeated_pt_hour_is_not_a_duplicate_or_a_reversed_sequence(self):
        day=date(2026,11,1)
        ref=replace(captured(1,"negativeKeywords"),day=day)
        def log(n,offset):
            operation=dict(operate_type="negativeKeywords",operate_time=f"2026-11-01T01:30:00{offset}",
                           function_name="WebPage",change_type="delete",object_id="21",ad_group_id="12",
                           operate_before=[],operate_after=[])
            return ref.batch_id,day,"negativeKeywords",1,n,operation,STAMP
        db=MagicMock()
        db.execute.return_value=[log(1,"-07:00"),log(2,"-08:00"),log(3,"-07:00")]
        for q in (SB,SD):
            body=archive._timeline(db,replace(q,start=day,end=day),[ref],1,10,False)
            self.assertEqual([e["possible_duplicate"] for e in body["items"]],[False,True,True])
            self.assertEqual([e["occurred_at"].fold for e in body["items"]],[1,0,0])
        # 01:30 PST follows 01:59 PDT on the same wall-clock date.
        early=datetime(2026,11,1,1,59,tzinfo=archive.PT,fold=0)
        db.execute.return_value=[(*log(1,"-08:00")[:-1],early)]
        with self.assertRaisesRegex(InvalidEvidence,"unverified_ad_operation"):
            archive._timeline(db,SD,[ref],1,10,False)

    def test_rule_logs_use_cumulative_final_total(self):
        b, req = raw_batch(2)
        b = replace(b, pages=2, expected=2, received=2)
        self.assertTrue(ads._pages_ok(b, DAY, DAY, [(1, req, None, 1, STAMP),
                        (2, {**req, "cursor_sha256": digest("masked")}, 2, 1, STAMP)]))
        self.assertFalse(ads._pages_ok(b, DAY, DAY, [(1, req, 1, 1, STAMP), (2, req, 2, 1, STAMP)]))


class NegativeEvidence(unittest.TestCase):
    def coverage(self, rows):
        db = MagicMock()
        installed = MagicMock()
        installed.fetchone.return_value = (True,)
        db.execute.side_effect = [installed, rows]
        return db

    def test_newer_empty_campaign_blocks_old_store_rows(self):
        db = self.coverage([("keyword", "new", "s", "empty", 0, STAMP, "90"),
                            ("keyword", "old", "s", "checked", 8, STAMP - timedelta(days=1), None)])
        refs = archive._negative_sources(db, CTX, SP, {})
        self.assertEqual(refs[0].state, "empty")
        self.assertEqual(refs[0].batch_id, "new")
        self.assertIn("verified_at<=%s", db.execute.call_args.args[0])
        self.assertEqual(archive._negative_query(CTX, SP, refs, True, ""), (None, []))

    def test_bulk_requires_complete_pre_release_projection(self):
        db = self.coverage([("target", "verified", "s", "checked", 2, STAMP, None)])
        refs = archive._negative_sources(db, CTX, SP, {})
        sql, args = archive._negative_query(CTX, SP, refs, True, "A%")
        self.assertIn("FROM v6.negative_snapshot", sql)
        self.assertIn("received_at<=%s AND verified_at<=%s", sql)
        self.assertIn("profile_id=%s AND campaign_id=%s", sql)
        self.assertIn("ad_group_id IS NULL", sql)
        self.assertNotIn("A%", sql)
        self.assertEqual(args[-1], "A%")
        self.assertEqual(args.count(STAMP), 2)

    def test_overlapping_global_and_campaign_never_use_late_final_page_as_proof(self):
        rows = [("keyword","a","s","checked",10,STAMP,STAMP-timedelta(minutes=45),None),
                ("keyword","b","s","empty",0,STAMP-timedelta(minutes=2),STAMP-timedelta(minutes=2),"90")]
        for order in (rows, list(reversed(rows))):
            ref = archive._negative_sources(self.coverage(order), CTX, SP, {})[0]
            self.assertEqual(ref.state,"conflict")
            self.assertEqual(archive._negative_query(CTX,SP,[ref],True,""),(None,[]))

    def test_equally_ranked_global_and_campaign_conflict(self):
        import v6_campaigns as directory

        rows = [("keyword", "store", "s", "checked", 2, STAMP, STAMP - timedelta(minutes=10), None),
                ("keyword", "campaign", "c", "empty", 0, STAMP, STAMP, "90")]
        refs = directory._negative_refs(self.coverage([("8", *r) for r in rows]), CTX, {},
                                        directory.Options(profile_id="8", campaign_id="90"))
        chosen = directory._negative_ref(refs, "8", "90", "keyword")
        for order in permutations(rows):
            ref = archive._negative_sources(self.coverage(order), CTX, SP, {})[0]
            self.assertEqual(ref, chosen)
            self.assertEqual(ref.state, "conflict")
            self.assertEqual(ref.reason, "ambiguous_negative_snapshot")
            self.assertEqual(archive._negative_query(CTX, SP, [ref], True, ""), (None, []))

    def test_only_a_strictly_later_capture_resolves_overlapping_snapshots_in_any_scan_order(self):
        def snapshot(bid, first, last, campaign=None, empty=False):
            return ("keyword", bid, "scope-" + bid, "empty" if empty else "checked", 0 if empty else 1,
                    STAMP - timedelta(minutes=last), STAMP - timedelta(minutes=first), campaign)

        chain = [snapshot("first", 50, 30), snapshot("middle", 35, 25, "90"),
                 snapshot("last", 26, 10)]
        for extra, state in (([], "conflict"), ([snapshot("touch", 10, 10, "90", True)], "conflict"),
                             ([snapshot("fresh", 9, 9, "90", True)], "empty"),
                             ([snapshot("fresh", 9, 2)], "captured")):
            for order in permutations(chain + extra):
                ref = None
                for row in order:
                    ref = archive._prefer_negative(ref, row)
                self.assertEqual(ref.state, state)
                if state == "conflict":
                    self.assertEqual(ref.received_at, STAMP - timedelta(minutes=10))
                else:
                    self.assertEqual(ref.batch_id, "fresh")
                    self.assertIsNone(ref.reason)

    def test_archive_plan_does_not_invent_schedule_or_auto_run(self):
        empty = replace(captured(2), state="empty", rows=0)
        with patch.object(archive, "daily", return_value=[empty, ads.Batch(DAY, PATHS[15], "target")]), \
                patch.object(archive, "_configuration", return_value={}):
            result = archive._plan(None, CTX, SB)
        self.assertTrue(result["read_only"])
        self.assertIsNone(result["rules"]["schedule"])
        self.assertEqual(result["items"][0]["action"], "verify_on_active_day")
        self.assertEqual(result["items"][1]["action"], "collect")
        self.assertEqual(result["configuration_status"], "unavailable")
        self.assertIsNone(result["strategy_snapshot"])
