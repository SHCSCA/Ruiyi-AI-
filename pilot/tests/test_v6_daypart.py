"""Offline tests built from the same projection that emits SP timeline field IDs."""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import v6_ad_facts as facts
import v6_daypart as dp
from v6_metrics import InvalidEvidence

DAY = date(2026, 12, 6)
VARIANTS = tuple(k for k in facts.LEVELS if k != "portfolios")
CTX = dict(first=date(2026, 10, 1), last=date(2026, 12, 31), release_id=20, store_id="demo")


def query(day=DAY, end=None, **changes):
    return SimpleNamespace(**{**dict(start=day, end=end or day, store_id="demo", release_id=20,
                    ad_type="SP", profile_id="1001", campaign_id="101", ad_group_id="102"), **changes})


def sources(day=DAY, *, captured=("campaigns",), missing=()):
    return [SimpleNamespace(day=day, variant=variant, endpoint=facts.LOG, scope_id="scope-"+variant,
                            batch_id="b-"+variant,
                            state="missing" if variant in missing else "captured" if variant in captured else "empty")
            for variant in VARIANTS]


def projected(n, fields, *, variant="campaigns", at="2026-12-06 00:00:00",
              source="TimingTactics", action="update", campaign=False, duplicate=False, page=1):
    before = [dict(code=key, value=old) for key, old, _ in fields if old is not None]
    after = [dict(code=key, value=new) for key, _, new in fields if new is not None]
    batch = "b-"+variant
    level = "campaign" if variant == "campaigns" or campaign else "group"
    raw = dict(profile_id="1001", campaign_id="101", ad_group_id=None if level == "campaign" else "102",
               object_id="103", object_name="synthetic", operate_type=variant, sponsored_type="sp",
               operate_time=at, function_name=source, change_type=action, operate_before=before,
               operate_after=after, user_name="omit-operator")
    result = []
    for day, item in facts._events(raw, {}, batch, page, n):
        if item["context_note"] != "unchanged":
            when = datetime.fromisoformat(item["occurred_at"]).astimezone(timezone.utc)
            result.append({**item, "batch_id": batch, "level": level, "function_name": source,
                           "day": day, "occurred_at": when, "possible_duplicate": duplicate})
    return result


def fold(rows, refs=None, q=None):
    return dp._summarize(q or query(), refs if refs is not None else sources(), VARIANTS, iter(rows))


class Counts(unittest.TestCase):
    def test_source_rows_and_changed_fields_differ(self):
        rows = projected(1, [("BUDGET_AMOUNT","10","7"), ("PLACEMENT_TOP","40","0"),
                             ("BUDGET_AMOUNT","7","3"), ("STATUS",None,"ENABLED")])
        rows += projected(2, [("BUDGET_AMOUNT","3","6")], source="WebPage")
        rows += projected(3, [("BUDGET_AMOUNT","6","9")], source="OtherAPI", page=2)
        result = fold(rows)
        self.assertIsNone(result["schedule"])
        self.assertIsNone(result["daily_budget"])
        self.assertNotIn("omit-operator", json.dumps(result))
        item = result["items"][0]
        c = item["campaign"]
        self.assertEqual((c["observed_events"], c["events"], c["fields"]), (3,3,5))
        self.assertEqual((c["daypart_events"], c["daypart_fields"], c["other_events"], c["other_fields"]),
                         (1,3,2,2))
        self.assertEqual((c["unpaired_events"], c["unpaired_fields"], c["enabled"]), (1,1,0))
        budget = c["categories"]["budget"]
        self.assertEqual((budget["events"], budget["fields"]), (3,4))
        self.assertEqual(budget["first"]["before_value"], "10")
        self.assertEqual(budget["last"]["after_value"], "9")
        self.assertEqual((budget["last"]["page_no"], budget["last"]["row_no"], budget["last"]["field_no"]),
                         (2,3,1))
        self.assertEqual(budget["first"]["occurred_at"], "2026-12-06T00:00:00-08:00")
        self.assertIsNone(c["categories"]["placement"]["last"])
        self.assertEqual(item["group"]["status"], "empty")
        self.assertEqual(item["group"]["events"], 0)

    def test_similar_records_from_different_sources_are_not_deduplicated(self):
        rows = []
        for n,source in enumerate(("WebPage","OtherAPI"), 1):
            rows.extend(projected(n, [("BID_AMOUNT","1.20","0.70")], variant="keywords",
                                  duplicate=True, source=source))
        group = fold(rows, sources(captured=("keywords",)))["items"][0]["group"]
        self.assertEqual((group["events"],group["possible_duplicate_events"]), (2,2))
        bid = group["categories"]["bid"]
        self.assertEqual((bid["first"]["execution_source"],bid["last"]["execution_source"]),
                         ("MANUAL","API_LOG"))
        self.assertNotEqual(bid["first"]["event_id"],bid["last"]["event_id"])

    def test_incomplete_and_presentation_only_values_are_not_changes(self):
        rows = projected(1, [("BUDGET_AMOUNT","1.00","1"), ("STATUS",None,"ENABLED"),
                             ("BID_AMOUNT","", "1"), ("PLACEMENT_TOP","50%","50.0%"),
                             ("BID_AMOUNT","null","0.60"),
                             ("BUDGET_AMOUNT","old","5")])
        rows += projected(2, [("BUDGET_AMOUNT","35",None)])
        rows += projected(3, [("BUDGET_AMOUNT","10","10")])  # timeline excludes unchanged
        stats = fold(rows)["items"][0]["campaign"]
        self.assertEqual((stats["observed_events"],stats["events"],stats["fields"]), (2,0,0))
        self.assertEqual((stats["unpaired_events"],stats["unpaired_fields"]), (2,6))
        self.assertIsNone(stats["categories"]["budget"]["first"])
        self.assertEqual(stats["enabled"], 0)

    def test_state_actions_are_explicit_transitions(self):
        rows = []
        for n, (old,new) in enumerate((("PAUSED","ENABLED"),("ENABLED","PAUSED"),
                                      ("PAUSED","ARCHIVED"),("enabled","ENABLED"),(None,"ENABLED")),1):
            rows += projected(n,[("STATUS",old,new)], variant="adGroups")
        group = fold(rows,sources(captured=("adGroups",)))["items"][0]["group"]
        self.assertEqual((group["events"],group["enabled"],group["paused"],group["archived"]), (3,1,1,1))
        self.assertEqual(group["categories"]["state"]["unpaired_events"], 2)

    def test_explicit_negative_actions_without_field_pairs_and_campaign_negatives(self):
        rows = projected(1,[("MATCH_TYPE",None,"negativeExact")],variant="negativeKeywords",action="create")
        rows += projected(2,[],variant="negativeKeywords",action="delete")
        rows += projected(3,[("STATUS","ENABLED","ARCHIVED")],variant="negativeKeywords")
        rows += projected(4,[("STATUS",None,"ARCHIVED")],variant="negativeKeywords")
        rows += projected(5,[],variant="negativeKeywords",action="create",campaign=True)
        day = fold(rows,sources(captured=("negativeKeywords",)))["items"][0]
        neg = day["group"]["categories"]["negative"]
        self.assertEqual((neg["negative_adds"],neg["negative_removals"],neg["events"]), (1,2,1))
        self.assertEqual(neg["action_first"]["negative_match_type"], "negativeExact")
        self.assertEqual(neg["action_last"]["action_type"], "NEGATIVE_REMOVE")
        self.assertEqual(neg["first"]["after_value"], "ARCHIVED")
        self.assertIsNone(neg["last"])
        c = day["campaign"]
        self.assertEqual((c["negative_adds"],c["events"],c["unpaired_fields"]), (1,0,0))
        self.assertIsNone(c["categories"]["negative"]["action_first"]["negative_match_type"])

    def test_fallback_order_is_by_real_instant_not_wall_clock(self):
        day = date(2026,11,1)
        a = projected(1,[("BUDGET_AMOUNT","2","3")], at="2026-11-01T01:55:04-07:00")
        b = projected(2,[("BUDGET_AMOUNT","3","5")], at="2026-11-01T01:05:04-08:00")
        budget = fold(a+b,sources(day),query(day))["items"][0]["campaign"]["categories"]["budget"]
        self.assertEqual(budget["first"]["occurred_at"], "2026-11-01T01:55:04-07:00")
        self.assertEqual(budget["last"]["occurred_at"], "2026-11-01T01:05:04-08:00")
        with self.assertRaisesRegex(InvalidEvidence,"source_order"):
            fold(b+a,sources(day),query(day))

    def test_multiday_selection_replacement_missing_and_unavailable_are_separate(self):
        nxt = DAY+timedelta(days=1)
        final = nxt+timedelta(days=1)
        refs = sources(missing=("negativeTargets",)) + sources(nxt)
        refs[-len(VARIANTS)].batch_id = "replacement"
        rows = projected(1,[("BUDGET_AMOUNT","45","50")], at="2026-12-07T07:59:59Z")
        items = fold(rows,refs,query(DAY, final))["items"]
        self.assertEqual([d["status"] for d in items], ["partial","no_record","unavailable"])
        self.assertEqual(items[0]["campaign"]["events"], 1)
        self.assertIsNone(items[0]["group"]["events"])
        self.assertEqual(items[1]["campaign"]["events"], 0)
        self.assertIsNone(items[2]["campaign"]["events"])
        self.assertEqual(items[2]["missing_variants"], list(VARIANTS))
        wrong = projected(2,[("BUDGET_AMOUNT","3","4")],at="2026-12-07T08:00:00Z")
        with self.assertRaisesRegex(InvalidEvidence,"unexpected_daypart"):
            fold(rows+wrong,refs,query(DAY,final))

    def test_bad_projection_position_source_or_scope_fails_closed(self):
        original = projected(1,[("BUDGET_AMOUNT","20","3")])[0]
        for field,value in (("batch_id","wrong"),("event_id","b-campaigns:1:1:2"),
                            ("day",date(2026,12,7)),("function_name","Other"),
                            ("object_type","AD_GROUP"),("event_id","b-campaigns:1:1:0")):
            with self.subTest(field=field), self.assertRaises(InvalidEvidence):
                fold([{**original,field:value}])
        with self.assertRaisesRegex(InvalidEvidence,"selection"):
            fold([],sources()+sources())


class CampaignBudget(unittest.TestCase):
    def series(self, rows, refs=None, q=None):
        day = fold(rows, refs, q)["items"][0]
        self.assertNotIn("budget_series", day["group"])
        return day["campaign"]["budget_series"]

    def test_independent_of_other_variants_and_zero_is_a_real_observation(self):
        rows = projected(1, [("BUDGET_AMOUNT","0","5"), ("BUDGET_AMOUNT","5","0")])
        rows += projected(2,[("BUDGET_AMOUNT","0","2.20")], source="WebPage", duplicate=True)
        rows[-1]["cross_source_candidate"] = dict(event_id="another",seconds=2)
        series = self.series(rows, sources(missing=("negativeKeywords",)))
        self.assertEqual((series["status"],series["scope"],series["basis"]),
                         ("ready","campaign","paired_budget_changes"))
        self.assertEqual((series["seconds"],series["total"],series["truncated"],series["peak_after"]),
                         (86400,3,False,"5"))
        self.assertEqual([p["after_value"] for p in series["points"]],["5","0","2.20"])
        self.assertEqual([p["field_no"] for p in series["points"]],[1,2,1])
        self.assertEqual([p["elapsed_seconds"] for p in series["points"]],[0,0,0])
        self.assertTrue(series["points"][2]["possible_duplicate"])
        self.assertEqual(series["points"][2]["cross_source_candidate"]["seconds"],2)
        self.assertEqual(series["points"][2]["execution_source"],"MANUAL")
        self.assertNotIn("omit-operator",json.dumps(series))

    def test_no_budget_from_missing_empty_or_unrelated_groups(self):
        for refs,status,count in ((sources(missing=("campaigns",)),"unavailable",None),
                                  (sources(captured=()),"empty",0),(sources(),"no_record",0)):
            s=self.series([],refs)
            self.assertEqual((s["status"],s["total"],s["peak_after"],s["points"]),(status,count,None,[]))
        rows=projected(1,[("BUDGET_AMOUNT","1","2")],variant="adGroups")
        s=self.series(rows,sources(captured=("adGroups","campaigns")))
        self.assertEqual((s["status"],s["total"]),("no_record",0))

    def test_invalid_money_unpaired_and_creation_are_not_points(self):
        rows=projected(1,[("BUDGET_AMOUNT",a,b) for a,b in (
            ("1.0","1"),("NULL","8"),("1","null"),("20%","30%"),("1","-5"),
            ("-1","4"),("4","5 USD"),("1","1e5"),("","7"))])
        rows+=projected(2,[("BUDGET_AMOUNT",None,"9")])
        rows+=projected(3,[("BUDGET_AMOUNT",None,"30")],action="create")
        rows+=projected(4,[("BID_AMOUNT","0.3","0.4"),("PLACEMENT_TOP","10%","30%")])
        s=self.series(rows)
        self.assertEqual((s["total"],s["points"],s["peak_after"]),(0,[],None))
        stats=fold(rows)["items"][0]["campaign"]
        self.assertEqual(stats["categories"]["budget"]["events"],0)
        self.assertEqual(stats["categories"]["placement"]["events"],1)
        self.assertEqual(stats["categories"]["bid"]["events"],1)

    def test_null_text_is_not_an_activation_archive_or_strategy_change(self):
        data=projected(1,[("STATUS"," null ","ARCHIVED"),("STATUS","NULL","ENABLED"),
                          ("STATUS","PAUSED","NuLl"),("STRATEGY","null","auto")])
        stats=fold(data)["items"][0]["campaign"]
        self.assertEqual((stats["events"],stats["unpaired_fields"],stats["archived"],
                          stats["enabled"],stats["paused"],stats["daypart_events"]),(0,4,0,0,0,0))

    def test_both_clock_transitions_preserve_real_instants(self):
        for day,early,late,hours,delays in (
            (date(2026,3,8),"01:30:00-08:00","03:30:00-07:00",23,[5400,9000]),
            (date(2026,11,1),"01:30:00-07:00","01:30:00-08:00",25,[5400,9000])):
            rows=projected(1,[("BUDGET_AMOUNT","8","9")],at=f"{day}T{early}")
            rows+=projected(2,[("BUDGET_AMOUNT","9","12")],at=f"{day}T{late}")
            s=self.series(rows,sources(day),query(day))
            self.assertEqual(s["seconds"],hours*3600)
            self.assertEqual(s["start_at"],f"{day}T00:00:00"+early[-6:])
            self.assertEqual(s["end_at"],f"{day+timedelta(days=1)}T00:00:00"+late[-6:])
            self.assertEqual([p["elapsed_seconds"] for p in s["points"]],delays)
            self.assertEqual([p["occurred_at"] for p in s["points"]],[f"{day}T{early}",f"{day}T{late}"])

    def test_overview_limit_does_not_truncate_totals_or_the_true_peak(self):
        rows=[]
        for n in range(1,258):
            rows.extend(projected(n,[("BUDGET_AMOUNT","0",str(n))]))
        next_day=DAY+timedelta(days=1)
        refs=sources()+sources(next_day,captured=())
        many=self.series(rows,refs,query(DAY,next_day))
        self.assertEqual((many["limit"],len(many["points"]),many["total"],many["truncated"],
                          many["peak_after"]),(256,256,257,True,"257"))
        one=self.series(rows)
        self.assertEqual((len(one["points"]),one["limit"],one["truncated"]),(257,4096,False))
        with patch.object(dp,"_SINGLE_DAY_POINTS",7):
            capped=self.series(rows)
            self.assertEqual((capped["peak_after"],capped["total"],len(capped["points"]),
                              capped["truncated"]),("257",257,7,True))

    def test_high_precision_last_point_of_day_is_not_next_midnight(self):
        value="99999999999999999999.00000000000012"
        rows=projected(1,[("BUDGET_AMOUNT","99999999999999999999.00000000000011",value)],
                       at="2026-12-07T07:59:59.999999Z")
        s=self.series(rows)
        self.assertEqual(s["points"][0]["elapsed_seconds"],86399.999999)
        self.assertEqual(s["peak_after"],value)


class SharedTimeline(unittest.TestCase):
    def test_server_cursor_streams_all_events_and_keeps_two_samples(self):
        item = projected(1,[("BUDGET_AMOUNT","99.99","98.00")])[0]
        keys = list(item)
        def rows():
            for n in range(1, 1401):
                item["event_id"]=f"b-campaigns:1:{n}:1"
                yield tuple(item[k] for k in keys)
        db, routes = MagicMock(), MagicMock()
        cursor = db.cursor.return_value.__enter__.return_value
        cursor.description = [SimpleNamespace(name=k) for k in keys]
        cursor.__iter__.return_value = rows()
        routes.VARIANTS={facts.LOG:VARIANTS}
        routes._timeline_sql.return_value = ("WITH result AS (SELECT 1)", ["scope"])
        routes.attach_removal_evidence.side_effect = lambda x,*_:x
        refs, q = sources(), query()
        with patch.dict(sys.modules,{"v6_ad_routes":routes}):
            data = dp.summarize(db, CTX, q, refs)
        routes._timeline_sql.assert_called_once_with(CTX,q,tuple(refs),include_campaign=True)
        db.cursor.assert_called_once_with(name="sp_daypart")
        self.assertEqual(cursor.itersize, 512)
        self.assertIn("SELECT * FROM result",cursor.execute.call_args.args[0])
        self.assertEqual(cursor.execute.call_args.args[1], ["scope"])
        cursor.fetchall.assert_not_called()
        db.execute.assert_not_called()
        budget = data["items"][0]["campaign"]["categories"]["budget"]
        self.assertEqual(budget["events"],1400)
        self.assertEqual((budget["first"]["row_no"],budget["last"]["row_no"]), (1,1400))
        series = data["items"][0]["campaign"]["budget_series"]
        self.assertEqual(len(series["points"]),1400)
        self.assertEqual(series["points"][-1]["event_id"],"b-campaigns:1:1400:1")

    def test_no_queries_for_invalid_scope_or_empty_evidence(self):
        db=MagicMock()
        routes=SimpleNamespace(VARIANTS={facts.LOG:VARIANTS})
        with patch.dict(sys.modules,{"v6_ad_routes":routes}):
            data=dp.summarize(db,CTX,query(),sources(captured=()))
            self.assertEqual(data["items"][0]["status"],"empty")
            for q in (query(ad_type="SD"),query(release_id=10),query(store_id="x"),query(campaign_id=None)):
                with self.assertRaisesRegex(InvalidEvidence,"scope"):
                    dp.summarize(db,CTX,q,sources())
        db.cursor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
