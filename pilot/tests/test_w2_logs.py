"""W2 release-pinned operation presentation and scoped DST evidence."""
from datetime import datetime
from decimal import Decimal
import os
from unittest import TestCase, skipUnless
from unittest.mock import patch

import test_v6_bid_comparisons as replay
import test_v6_fold_selection as clock
import test_v6_native_operations as fixture
from test_v6_focus_schema import _target
import v6_ad_routes as ads
import v6_fold_selection as fold
import v6_native_bid_evidence as bids
import v6_native_operations as native
from v6_metrics import InvalidEvidence
from v6_operation_display import field_row, placement_delta, STATE_FILTER
from v6_store import connect


class OperationPresentation(TestCase):
    def test_intervening_status_on_same_object_blocks_a_bid_pair(self):
        status = replay.bid(at="13:02:02",code="STATUS",old="ENABLED",new="PAUSED")
        data = replay.read(replay.bid(), status, replay.bid("history",at="13:02:03"))
        self.assertEqual(data["bid_folds"], [])
        self.assertEqual(data["display_event_count"],3)

    def test_repeated_hour_is_only_visible_in_the_granted_campaign_receipt(self):
        db=clock.Warehouse()
        execute=db.execute
        def read_sql(sql,args=()):
            if sql==fold._UNORDERED:
                self.assertEqual(args,(db.campaign.batch_id,clock.LAST,clock.HELD))
                return [(p,i,t) for p,i,d,c,t,*_ in db.rows if c==clock.HELD]
            return execute(sql,args)
        db.execute=read_sql
        with patch.object(native.focus,"independent",return_value=True), \
             patch.object(native,"bound",return_value=fixture.SCOPE),patch("v6_sp_log_rejection.attach"):
            coverage,held=[],[]
            data=native.read(db,fixture.CTX,fixture.SCOPE,clock.LAST,clock.LAST,clock.HELD,
                             fixture.GROUP,campaign_access=True,withheld_days=held,receipt_days=coverage)
            self.assertIsNone(data)
            self.assertEqual(held,[str(clock.LAST)])
            receipt=next(r for r in coverage[0]["parts"] if r["part"]=="campaigns")
            self.assertIs(receipt["dst_ambiguous"],True)
            event,=receipt["unsequenced"]
            self.assertIsNone(event["occurred_at"])
            self.assertEqual(event["local_time"],"2026-11-01 01:05:23.123456")
            self.assertEqual(db.vetoes,[clock.HELD])

    def test_only_one_display_event_per_isolated_pair_and_both_receipts_retained(self):
        rows = []
        for i in range(25):
            opts = dict(role="keywords" if i < 9 else "targets", object_id=str(1000+i))
            gap = 2 if i == 0 else 1
            rows.extend([replay.bid(**opts, old="" if i < 9 else "0.5", new="1.70"),
                         replay.bid("history", **opts, at=f"13:02:0{1+gap}", old="null" if i < 9 else "0.50",
                                    new="1.7")])
        data = replay.read(*rows)
        self.assertEqual((data["unique_events"], data["total"], data["display_event_count"]), (50, 50, 25))
        self.assertEqual(len(data["bid_comparisons"]), 25)
        evidence = {e["event_id"]:e for e in data["items"]}
        covered = set()
        for pair in data["bid_folds"]:
            self.assertTrue(pair["is_dedup_folded"])
            self.assertEqual(pair["label"], "含 2 条领星原始日志")
            self.assertEqual((pair["raw_log_count"], pair["release_id"]), (2, data["release_id"]))
            left, right = (evidence[pair[k]] for k in ("web_id", "history_id"))
            self.assertEqual((left["source"], right["source"]), ("网页操作", "历史记录"))
            self.assertEqual(left["object_id"], right["object_id"])
            self.assertEqual((left["after"], right["after"]), ("1.70", "1.7"))
            covered.update([pair["web_id"], pair["history_id"]])
        self.assertEqual(covered, evidence.keys())
        self.assertEqual(len(covered), 50)

    def test_fold_is_a_presentation_rule_not_a_claim_that_old_values_agreed(self):
        data = replay.read(replay.bid(), replay.bid("history",old="0.57"))
        self.assertEqual(data["bid_comparisons"], [])
        self.assertEqual(data["bid_folds"][0]["before_state"], "different")
        self.assertEqual([e["before"] for e in data["items"]], ["0.57","0.50"])

    def test_interfering_changes_or_out_of_scope_rows_do_not_vanish(self):
        web, hist = replay.bid(), replay.bid("history")
        multi = replay.bid("history")
        for side in ("operate_before", "operate_after"):
            multi[side].append(fixture.field("STATUS", "PAUSED"))
        for records in ((web, multi), (web, hist, replay.bid("history", at="13:02:04")),
                        (web, hist, replay.bid("TimingTactics", at="13:02:00")),
                        (web, replay.bid("history",at="13:02:00")), (web, replay.bid("history",new="0.751")),
                        (web, replay.bid("history",object_id="84")), (web, replay.bid("history",role="targets")),
                        (web, replay.bid("history",at="13:02:01")), (web, replay.bid("history",at="13:02:04")),
                        (web, replay.bid("history",at=f"{fixture.NEXT} 00:00:00"))):
            with self.subTest(records=len(records)):
                data = replay.read(*records)
                self.assertEqual(data["bid_folds"], [])
                self.assertEqual(data["display_event_count"], len(records))
        with patch.object(native,"_LIMIT",1):
            self.assertEqual(replay.read(web, hist)["bid_folds"], [])

    def test_missing_id_or_inconsistent_version_cannot_pair(self):
        for obj,release in ((None,1),("",1),("0",1),("83",2)):
            observations={}
            for i,(source,version) in enumerate((("WebPage",1),("history",release)),1):
                raw=replay.bid(source)
                changes=[x for _,x in native.facts._events(raw,{"operate_type":"keywords"},"a"*64,1,i)]
                when=datetime.fromisoformat(changes[0]["occurred_at"])
                row=(fixture.DAY,"keywords",when,fixture.STAMP,"83",1,i,str(i),raw,changes)
                amount,detail=native._event(fixture.SCOPE,fixture.CAMPAIGN,fixture.GROUP,True,row)
                amount.update(object_id=obj,release_id=version)
                bids.observe(observations,(*row[:4],obj,*row[5:]),(amount,detail))
            self.assertEqual(bids.candidates(observations),[])

    def test_campaign_name_without_other_edits_is_independent_of_budget_or_status(self):
        field = fixture.field
        raw = fixture.operation(function_name="WebPage",
            operate_before=[field("NAME","old title"), field("STATUS","ENABLED")],
            operate_after=[field("NAME","new title"), field("STATUS","ENABLED")])
        result = replay.read(raw)
        self.assertEqual(result["items"], [])
        event, = result["operations"]["items"]
        self.assertEqual((event["categories"],event["action_label"]), (["name"], "名称修改"))
        raw["operate_after"][1]["value"]="PAUSED"
        event, = replay.read(raw)["operations"]["items"]
        self.assertEqual(event["categories"], ["state"])
        self.assertNotIn("action_label", event)

    def test_absent_placement_before_is_not_zero_and_status_is_not_inferred(self):
        field = fixture.field
        placement = fixture.operation(operate_before=[],operate_after=[field("PLACEMENT_TOP","15%")])
        detail, = replay.read(placement)["operations"]["items"]
        self.assertNotIn("placement",detail["categories"])
        item, = detail["fields"]
        self.assertEqual((item["before"], item["after"], item["delta"]), (None,"15%",None))
        self.assertEqual(placement_delta("2.1%","2.00%"),Decimal("-0.10"))
        self.assertIsNone(placement_delta("0","10%"))
        row = field_row(dict(field_changed="PLACEMENT_TOP",before_value=None,after_value="30"))
        self.assertEqual((row["after_value"],row["delta"],row["action_label"]),("30",None,"广告位记录"))
        for value in ("",None,"ENABLED","enabled","UNKNOWN"):
            raw = fixture.operation("adGroups",function_name="WebPage",
                operate_before=[field("DEFAULT_BID_AMOUNT","1.20"),field("STATUS","ENABLED")],
                operate_after=[field("DEFAULT_BID_AMOUNT","1.40"),field("STATUS",value)])
            amount, = replay.read(raw)["items"]
            self.assertEqual(amount["kind"],"bid")
            self.assertNotIn("STATE_TOGGLE",amount["action_types"])


DSN = os.getenv("RUIYI_V6_INTEGRATION_DSN")


@skipUnless(DSN,"requires isolated PostgreSQL")
class LogDisplayPostgres(TestCase):
    def setUp(self):
        name = _target(DSN)
        self.db = self.enterContext(connect(DSN))
        self.assertEqual(self.db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(), (name,None))
        self.enterContext(self.db.transaction(force_rollback=True))
        self.db.execute("CREATE SCHEMA v6")

    def test_all_six_ambiguous_clocks_remain_unordered_and_campaign_scoped(self):
        db = self.db
        db.execute("""CREATE TABLE v6.sp_log_wall_clock (
            batch_id text,report_date date,campaign_id text,page_no int,row_no int,wall_time timestamp,
            PRIMARY KEY(batch_id,page_no,row_no))""")
        refs = clock.Warehouse().select()
        ref = refs[clock.KEY]
        for i in range(6):
            wall = datetime(2026,11,1,1,45-i,30)
            db.execute("INSERT INTO v6.sp_log_wall_clock VALUES (%s,%s,%s,7,%s,%s)",
                       (ref.batch_id,clock.LAST,clock.HELD if i<5 else "87",100+i,wall))
        plan=db.execute("EXPLAIN (ANALYZE,BUFFERS) "+fold._UNORDERED,(ref.batch_id,clock.LAST,clock.HELD))
        self.assertIn("Execution Time"," ".join(x[0] for x in plan))
        all_ids=set()
        for campaign, expected in ((clock.HELD,5), ("87",1), (clock.SAFE,0)):
            proof = {}
            picked=fold.scoped(db,refs,campaign,unsequenced=proof)
            records=proof.get(clock.LAST,[])
            self.assertEqual(len(records),expected)
            self.assertEqual(picked[clock.KEY].state,"unprojected" if expected else "captured")
            for row in records:
                self.assertIs(row["dst_ambiguous"],True)
                self.assertIsNone(row["occurred_at"])
                self.assertNotIn("campaign_id",row)
                self.assertNotIn(row["event_id"],all_ids)
                all_ids.add(row["event_id"])
            if expected==5:
                self.assertEqual([v["row"] for v in records], list(range(100,105)))
                self.assertGreater(records[0]["local_time"],records[-1]["local_time"])
        self.assertEqual(len(all_ids),6)
        db.execute("UPDATE v6.sp_log_wall_clock SET wall_time=wall_time+interval '2 hours'")
        with self.assertRaises(InvalidEvidence):
            fold.scoped(db,refs,clock.HELD,unsequenced={})

    def test_state_selection_rejects_context_before_limit_and_total(self):
        sql = """SELECT d.after_value FROM (VALUES
            ('STATUS','changed','enabled','ENABLED'),('STATUS','after_only',NULL,'PAUSED'),
            ('STATUS','changed','enabled',''),('STATUS','changed','enabled','UNKNOWN'),
            ('STATUS','changed','enabled','PAUSED'),('NAME','changed','enabled','PAUSED'))
            AS d(field_changed,context_note,before_value,after_value) WHERE """+STATE_FILTER
        self.assertEqual(self.db.execute(sql).fetchall(),[("PAUSED",)])
        query,_=ads._timeline_sql(fixture.CTX,ads.Scope(fixture.DAY,fixture.DAY,fixture.SCOPE[2],
                                  fixture.CAMPAIGN,fixture.GROUP),[],action_type="STATE_TOGGLE")
        self.assertIn(STATE_FILTER,query)
