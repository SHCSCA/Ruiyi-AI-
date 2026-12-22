"""Offline regression checks for the product daily pair, revisions and first-close fence."""
from datetime import date, timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from test_v6_store import DSN, SID, STORE as PG_STORE, item, page
from v6_metrics import ADDITIVE, EXTRAS, PERFORMANCE, RATIOS, InvalidEvidence, bounds
import v6_reconcile as rec
import v6_release as release
from v6_store import canonical, connect, digest, ingest, install


STORE, SCOPE = "synthetic", "scope"
DAY = date(2026, 11, 1)
KEYS = (*ADDITIVE, *RATIOS, *EXTRAS)
PAIR = {"left":"a", "right":"b"}
CLOSE = bounds(DAY)[1]


def placeholder(**values):
    return {**dict.fromkeys(ADDITIVE,0),"asins":[{"asin":"-"}],**values}


def row(asin="X", *, identity=False, parent=None, skus=(), **values):
    metrics = dict.fromkeys(ADDITIVE, Decimal(0)) | values
    fields = (asin, *(metrics.get(k) for k in KEYS))
    return fields + (parent,list(skus)) if identity else fields


def read_json(data):
    return json.loads(data, parse_float=Decimal)


class Daily(unittest.TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.db.execute.side_effect = self.execute
        self.saved = {}
        self.inputs = {"a":[row()], "b":[row()]}
        self.placeholders = {"a":[],"b":[]}
        self.windows = {"a":(0,2),"b":(3,4)}
        self.kinds = {"a":"response","b":"response"}
        self.reported = {}

    def execute(self, query, args):
        self.assertEqual(query.count("%s"),len(args))
        cursor = MagicMock()
        if "FROM v6.sys_batch" in query:
            self.assertEqual(args,(["a","b"],STORE,PERFORMANCE))
            for condition in ("p.pages=b.page_count", "p.last_seen=b.received_at", "p.records=b.received_rows",
                              "p.totals_ok", "o.records=b.received_rows", "b.verified_at<=statement_timestamp()",
                              "raw_payload#>>'{asins,0,asin}'='-'"):
                self.assertIn(condition,query)
            cursor.fetchall.return_value = [
                (k,SCOPE,DAY,self.reported.get(k,len(v)+len(self.placeholders[k])),self.kinds[k],
                 *(CLOSE+timedelta(seconds=n) for n in self.windows[k]),self.placeholders[k])
                for k,v in reversed(self.inputs.items())]
        elif "FROM v6.dwd_product_performance_daily" in query:
            self.assertEqual(args[:3],(STORE,SCOPE,DAY))
            self.assertIn("natural_orders,direct_ad_sales",query)
            self.assertNotIn("nature_order_items",query)
            self.assertNotIn("ad_direct_sales_amount",query)
            cursor.__iter__.return_value = self.inputs[args[3]]
        elif "INSERT INTO v6.sys_reconciliation" in query:
            self.assertEqual(args[1:6],(STORE,SCOPE,"daily_recheck_v1",DAY,DAY))
            self.assertEqual(read_json(args[6]),PAIR)
            self.saved.setdefault(args[0],(args[7],read_json(args[8])))
        elif "FROM v6.sys_reconciliation" in query:
            cursor.fetchone.return_value = self.saved[args[0]]
        elif "INSERT INTO v6.sys_revision" in query:
            self.assertEqual(args[:4],(17,DAY,"a","b"))
            self.revision = (args[4],*map(read_json,args[5:8]),args[8])
        else:
            self.fail(query)
        return cursor

    def compare(self):
        result = rec.compare_repeated_day(self.db,STORE,"a","b")
        return self.saved[result["check_id"]]

    def test_same_inputs_do_not_replace_a_legacy_check_or_lose_idempotence(self):
        identity = [STORE,SCOPE,"daily_recheck_v1",str(DAY),str(DAY),PAIR]
        legacy = dict(fields=[*ADDITIVE,*RATIOS], difference_count=0, differences=[], rows=1)
        before = rec.record(self.db,STORE,SCOPE,"daily_recheck_v1",DAY,DAY,PAIR,"matched",legacy)
        self.assertEqual(before["check_id"],digest(canonical(identity)))
        state,proof = self.compare()
        self.assertEqual(state,"matched")
        self.assertEqual(proof["fields"],list(KEYS))
        self.assertEqual(proof["comparison_version"],"daily_product_18_v1")
        self.assertTrue(proof["independent_responses"])
        self.assertEqual(proof["placeholder_rows"],dict(left=0,right=0))
        self.assertTrue(rec.daily_result_fields_valid(proof))
        self.assertTrue(all(proof["control_totals"][key] is None for key in EXTRAS))
        self.assertEqual(self.compare(),(state,proof))
        self.assertEqual(self.saved, {before["check_id"]:("matched",legacy),
                          digest(canonical(identity+[rec.DAILY_COMPARISON])):(state,proof)})
        self.inputs["b"]=[row(clicks=0)]
        with self.assertRaisesRegex(InvalidEvidence,"non_reproducible_reconciliation"):
            self.compare()

    def test_null_is_distinct_from_zero_in_either_direction_for_every_optional_metric(self):
        self.inputs = {"a":[row(),row("Y",**dict.fromkeys((*RATIOS,*EXTRAS),0))],
                       "b":[row(**dict.fromkeys((*RATIOS,*EXTRAS),0)),row("Y")]}
        state,proof = self.compare()
        self.assertEqual(state,"different")
        keys = sorted((*RATIOS,*EXTRAS))
        self.assertEqual(proof["differences"],[
            dict(asin=asin,field=k,left=a,right=b)
            for asin,a,b in (("X",None,0),("Y",0,None)) for k in keys])
        self.assertEqual(proof["difference_count"],2*len(keys))
        self.assertIsNone(proof["control_totals"]["clicks"])

    def test_placeholder_exclusion_proves_both_zero_and_missing_optional_values(self):
        self.placeholders = {"a":[placeholder()],"b":[placeholder(**dict.fromkeys(EXTRAS,"0"))]}
        state,proof = self.compare()
        self.assertEqual((state,proof["rows"],proof["placeholder_rows"]),("matched",1,dict(left=1,right=1)))
        self.assertIsNone(proof["control_totals"]["clicks"])

    def test_one_sided_placeholder_has_a_presence_difference_in_receipt_order(self):
        for key in ("a","b"):
            self.saved.clear()
            self.placeholders = {k:[placeholder()] if k==key else [] for k in ("a","b")}
            state,proof = self.compare()
            self.assertEqual((state,proof["rows"],proof["difference_count"]),("different",1,1))
            self.assertEqual(proof["placeholder_rows"],dict(left=int(key=="a"),right=int(key=="b")))
            self.assertEqual(proof["differences"],[dict(asin="-",field="presence",left=key=="a",right=key=="b")])

    def test_invalid_placeholder_or_count_cannot_dismiss_an_untyped_row(self):
        for key in (*ADDITIVE,*EXTRAS):
            with self.subTest(key=key):
                self.placeholders["b"]=[placeholder(**{key:"1"})]
                with self.assertRaisesRegex(InvalidEvidence,"nonzero_placeholder"):
                    self.compare()
        for bad in ([placeholder(),placeholder()],[placeholder(spend=None)],[{}],[placeholder(asins=[])]):
            self.placeholders["b"]=bad
            with self.assertRaises(InvalidEvidence):
                self.compare()
        self.placeholders["b"]=[]
        self.reported["a"]=2
        with self.assertRaisesRegex(InvalidEvidence,"incomplete_daily_projection"):
            self.compare()
        self.inputs["a"]=[row("-"),row()]
        with self.assertRaisesRegex(InvalidEvidence,"invalid_typed_day"):
            self.compare()
        self.assertFalse(self.saved)

    def test_overlapping_pages_or_shared_boundary_are_not_independent(self):
        for window in ((0,2),(1,3),(2,4),(1,1)):
            self.windows["b"]=window
            with self.assertRaisesRegex(InvalidEvidence,"overlapping_daily_receipts"):
                self.compare()
        self.assertFalse(self.saved)
        self.windows = {"a":(5,6),"b":(4,4)}
        self.assertTrue(self.compare()[1]["independent_responses"])

    def test_extraction_and_intraday_remain_comparable_but_not_a_close_control(self):
        for source,window in (("extracted",(0,3)),("response",(-1,0))):
            self.saved.clear()
            self.kinds["a"]=source
            self.windows["a"]=window
            state,proof=self.compare()
            self.assertEqual(state,"matched")
            self.assertFalse(proof["independent_responses"])
            self.assertTrue(rec.daily_result_fields_valid(proof))
            self.assertFalse(rec.daily_result_fields_valid(proof,require_original=True))

    def test_click_only_difference_blocks_check_and_has_an_exact_revision(self):
        self.inputs={"a":[row(clicks=5)],"b":[row(clicks=6)]}
        state,proof=self.compare()
        self.assertEqual(state,"different")
        diff=[dict(asin="X",field="clicks",left=5,right=6)]
        self.assertEqual(proof["differences"],diff)
        self.inputs={"a":[row(identity=True,clicks=5)],"b":[row(identity=True,clicks=6)]}
        release.revision(self.db,STORE,SCOPE,17,DAY,"a","b",False)
        count,left,right,changes,cause=self.revision
        self.assertEqual((count,changes,cause),(1,diff,"upstream_change_unconfirmed"))
        self.assertEqual((left["clicks"],right["clicks"]),(5,6))
        self.assertEqual({k:left[k] for k in (*ADDITIVE,*RATIOS)},rec.totals({"X":dict.fromkeys(ADDITIVE,0)}))

    def test_revision_keeps_identity_decimal_precision_and_unknowns(self):
        amount=Decimal("3.000000000000009")
        self.inputs={"a":[row(identity=True,nature_order_items=0)],
                     "b":[row(identity=True,parent="P",skus=("A","B"),ad_direct_sales_amount=amount)]}
        release.revision(self.db,STORE,SCOPE,17,DAY,"a","b",True)
        count,left,right,changes,cause=self.revision
        self.assertEqual((count,cause),(4,"observation"))
        self.assertEqual({r["field"]:(r["left"],r["right"]) for r in changes},{
            "ad_direct_sales_amount":(None,amount),"nature_order_items":(0,None),
            "parent_asin":(None,"P"),"seller_skus":([],["A","B"])})
        self.assertIsNone(left["ad_direct_sales_amount"])
        self.assertEqual(right["ad_direct_sales_amount"],amount)
        self.inputs["b"]=self.inputs["a"]
        release.revision(self.db,STORE,SCOPE,17,DAY,"a","b",False)
        self.assertEqual(self.revision[3:],([],"unchanged"))

    def test_child_set_is_compared_even_when_all_optional_values_are_null(self):
        self.inputs["b"] = [row("Y")]
        self.assertEqual(self.compare()[1]["differences"],[
            dict(asin="X",field="presence",left=True,right=False),
            dict(asin="Y",field="presence",left=False,right=True)])

    def test_required_values_and_projection_shape_cannot_be_absent_on_both_sides(self):
        for bad in ([],[row(amount=None)],[row()[:-1]],[row(),row()]):
            self.inputs = {"a":bad,"b":bad}
            with self.assertRaises(InvalidEvidence):
                self.compare()
        self.assertFalse(self.saved)


@unittest.skipUnless(DSN,"requires isolated PostgreSQL test DSN")
class DailyReceipts(unittest.TestCase):
    def test_ods_projection_and_two_page_time_windows(self):
        with connect(DSN) as db, db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            install(db,PG_STORE,SID)
            instant = db.execute("SELECT clock_timestamp()").fetchone()[0] - timedelta(minutes=10)
            day = (instant.date() - timedelta(days=3)).isoformat()
            def capture(start, end=None, **optional):
                def sample(index, when, value):
                    return page([value],day=day,total=1 if end is None else 2,
                                no=index+1,offset=index,length=1,
                                at=(instant+timedelta(seconds=when)).isoformat())
                pages = [sample(0,start,item("B012345678"))]
                if end is not None:
                    missing = {**item("-"), **dict.fromkeys(ADDITIVE,0), **optional}
                    pages.append(sample(1,end,missing))
                return ingest(db,PG_STORE,SID,pages)["batch"]
            first = capture(0,4)
            def compare(other):
                return rec.compare_repeated_day(db,PG_STORE,first,other)
            result = compare(capture(5,6,clicks=0))
            self.assertEqual((result["outcome"],result["rows"],result["placeholder_rows"]),
                             ("matched",1,dict(left=1,right=1)))
            self.assertTrue(result["independent_responses"])
            one = compare(capture(7))
            self.assertEqual((one["outcome"],one["difference_count"],one["placeholder_rows"]),
                             ("different",1,dict(left=1,right=0)))
            with self.assertRaisesRegex(InvalidEvidence,"overlapping_daily_receipts"):
                compare(capture(3,9))
            with self.assertRaisesRegex(InvalidEvidence,"nonzero_placeholder"):
                compare(capture(10,11,clicks=1))


class Publication(unittest.TestCase):
    def test_new_lease_requires_extended_pair_not_legacy_or_period(self):
        db=MagicMock()
        proof=dict(fields=list(KEYS),comparison_version=rec.DAILY_COMPARISON,
                   placeholder_rows=dict(left=1,right=1),independent_responses=True,
                   rows=1,difference_count=0,differences=[])
        legacy=dict(fields=[*ADDITIVE,*RATIOS],rows=1,difference_count=0,differences=[])
        period=("period","period_v1",{"daily":{str(DAY):"a"},"reference":"z"},
                {"fields":list(ADDITIVE),"difference_count":0},"matched")
        def daily(data):
            return ("day","daily_recheck_v1",PAIR,data,"matched")
        def publish(strict):
            return release.matched(db,STORE,SCOPE,{DAY:"a"},full_only=False,require_daily=strict)
        db.execute.return_value.fetchall.return_value=[daily(legacy)]
        self.assertEqual(publish(False),{"day"})
        for invalid in (legacy,dict(proof,fields=list(KEYS[:-1])),
                        dict(proof,placeholder_rows=dict(left=1,right=0)),
                        dict(proof,placeholder_rows=dict(left=1,right=True)),
                        dict(proof,placeholder_rows=dict(left=2,right=2)),
                        dict(proof,placeholder_rows=None),dict(proof,independent_responses=False),
                        dict(proof,comparison_version="other"),dict(proof,fields=list(KEYS[:-1])+["clicks"])):
            db.execute.return_value.fetchall.return_value=[period,daily(invalid),daily(proof)]
            with self.assertRaisesRegex(InvalidEvidence,"missing_exact_control"):
                publish(True)
        db.execute.return_value.fetchall.return_value=[period]
        with self.assertRaisesRegex(InvalidEvidence,"missing_exact_control"):
            publish(True)
        db.execute.return_value.fetchall.return_value=[period,daily(proof)]
        self.assertEqual(publish(True),{"day"})

    def test_close_only_appends_the_first_unclosed_day(self):
        # Anchor the clock to the day after the proposed close, independent of wall time.
        db=MagicMock()
        previous=DAY-timedelta(days=1)
        tomorrow=DAY+timedelta(days=1)
        db.execute.return_value.fetchone.return_value=(bounds(tomorrow)[1],)
        def attempt(prior,day,valid):
            lease=SimpleNamespace(phase="close",report_date=day,store_id=STORE,
                                  endpoint=PERFORMANCE,scope_id=SCOPE)
            with patch("v6_queue.assert_owner"),patch.object(release,"head",return_value=prior), \
                    patch.object(release,"checked",side_effect=InvalidEvidence("next_gate")) as gate:
                with self.assertRaisesRegex(InvalidEvidence,"next_gate" if valid else "unexpected_first_close"):
                    release.append(db,STORE,SCOPE,{day:"new"},lease=lease)
                self.assertEqual(gate.called,valid)
        closed=dict(first=DAY,last=DAY,intraday=False,closed_through=DAY,batches={DAY:"closed"})
        attempt(closed,DAY,False)
        attempt(closed,previous,False)
        attempt(closed,tomorrow,True)
        live=dict(first=DAY,last=DAY,intraday=True,closed_through=None,batches={DAY:"live"})
        attempt(live,tomorrow,False)
        attempt(live,DAY,True)
