"""A disputed review is only evidence; it never adds an official report."""
from contextlib import nullcontext
from decimal import Decimal
import json
from unittest import TestCase,skipUnless
from unittest.mock import patch

import v6_brand_dispute as review
import v6_report_gaps as gaps
import v6_history_worker
from v6_metrics import InvalidEvidence
import test_v6_report_gaps as fx
from test_v6_zero_spend_control import detail,control
from test_v6_mcp_product import reader

SCOPE,DAY=fx.SCOPE,fx.DAY


class HeaderTests(TestCase):
    def test_wrong_currency_channel_or_country_is_not_accepted(self):
        for key in ("sp","brand"):
            for group in (True,False):
                raw,_=(control if group else detail)(key)
                for field,value in [("sponsored_type","sp" if key=="brand" else "sb"),
                                    ("store_country","CA"),("currency_code","EUR")]:
                    for idx in range(3):
                        envelope=json.loads(raw)
                        data=envelope["data"]
                        (envelope,data,data["data"][0])[idx][field]=value
                        content=json.dumps(envelope).encode()
                        with self.subTest(key=key,group=group,field=field,idx=idx),self.assertRaises(InvalidEvidence):
                            if group:
                                gaps._control_header(SCOPE,DAY,key,reader((content,None)))
                            elif key=="brand":
                                gaps.brand._parse(SCOPE,DAY,1,content,_recovery=True)
                            else:
                                gaps.sp._parse(SCOPE,DAY,content,1,_recovery=True)

    def test_fields_are_not_interchangeable(self):
        totals=dict.fromkeys(gaps.brand.ADDITIVE,Decimal("2.50"))
        result=review.compare(Decimal("2.49"),totals,dict(totals,orders=None,sales=Decimal("2.51"),ad_units=None))
        self.assertFalse(result["independent_match"])
        self.assertEqual(result["product_minus_campaign"],Decimal("-0.01"))
        self.assertEqual(result["metrics"]["spends"]["status"],"matched")
        self.assertEqual(result["metrics"]["sales"]["difference"],Decimal("-0.01"))
        self.assertEqual(result["metrics"]["orders"]["status"],"missing")
        self.assertEqual(result["metrics"]["ad_units"]["status"],"optional_unavailable")
        self.assertTrue(review.compare(Decimal(0),totals,dict(totals,ad_units=None))["independent_match"])
        totals["spends"]=Decimal(0)
        self.assertFalse(review.compare(Decimal(0),totals,totals)["independent_match"])


@skipUnless(fx.DSN,"Requires isolated PG")
class Archive(TestCase):
    def setUp(self):
        case=fx.OneDay()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.db,self.day=case.db,case.day
        self.enterContext(patch.object(review,"current",gaps.current))
        self.enterContext(patch.object(review,"snapshot",return_value=nullcontext()))
        self.state=dict(state="held",reason="independent_daily_totals_differ")
        self.enterContext(patch.object(review,"latest",return_value={(self.day,"brand"):self.state}))
        self.api=reader(detail("brand"),control("brand",orders=375))
        self.build=self.enterContext(patch.object(v6_history_worker,"CheckedReader",return_value=self.api))

    def counts(self):
        return self.db.execute("""SELECT (SELECT count(*) FROM lx_source.receipt),
                 (SELECT count(*) FROM lx_source.brand_day_batch),
                 (SELECT count(*) FROM lx_source.brand_day_item)""").fetchone()

    def test_mismatch_both_originals_replay_and_no_business_batch(self):
        self.assertEqual(review._review(self.db,self.day,False)["source"],"missing")
        self.build.assert_not_called()
        first=review._review(self.db,self.day,True)
        self.assertEqual(first["source"],"new")
        self.assertEqual(first["metrics"]["orders"]["status"],"different")
        self.assertEqual(first["metrics"]["spends"]["status"],"matched")
        self.assertFalse(first["independent_match"])
        self.assertEqual(self.counts(),(2,0,0))
        for live in (False,True):
            self.assertEqual(review._review(self.db,self.day,live),dict(first,source="archive"))
        self.assertEqual(self.api.fetch.call_count,2)
        self.assertEqual(self.counts(),(2,0,0))
        self.db.execute("delete from lx_source.receipt where attrs->>'ordinal'='2'")
        with self.assertRaises(InvalidEvidence):
            review._review(self.db,self.day,True)
        self.assertEqual(self.api.fetch.call_count,2)

    def test_control_write_failure_rolls_back_the_whole_set(self):
        save=review.receipt
        def broken(*args):
            if args[3]==review.GROUP:
                raise RuntimeError("abort")
            return save(*args)
        with patch.object(review,"receipt",side_effect=broken),self.assertRaisesRegex(RuntimeError,"abort"):
            review._review(self.db,self.day,True)
        self.assertEqual(self.counts(),(0,0,0))

    def test_unrelated_holds_and_ambiguous_starts_never_fetch(self):
        for change in [dict(reason="invalid_report_scope"),dict(state="started"),dict(state="retry")]:
            with patch.dict(self.state,change),self.assertRaisesRegex(InvalidEvidence,"review_not_required"):
                review._review(self.db,self.day,True)
        self.build.assert_not_called()
        self.assertEqual(self.counts(),(0,0,0))

    def test_failed_review_cannot_change_even_a_valid_previous_day(self):
        with patch.object(review,"_result",side_effect=InvalidEvidence("broken")),self.assertRaises(InvalidEvidence):
            review._review(self.db,self.day,True)
        self.assertEqual(self.counts(),(0,0,0))

    def test_full_group_pages_reuse_control_header_and_keep_original_hold(self):
        import v6_brand_group_review as trace
        self.enterContext(patch.object(trace,"snapshot",return_value=nullcontext()))
        raw,_=control("brand",orders=375)
        doc=json.loads(raw)
        doc["data"]["data"][1]["orders"]=375
        doc["data"]["data"][1]["ad_group_id"]="802"
        def packet(d):
            return json.dumps(d).encode(),d["data"]
        self.build.return_value=reader(detail("brand"),packet(doc))
        review._review(self.db,self.day,True)
        self.assertEqual(trace._explain(self.db,self.day,False)["source"],"missing")
        for obj,field,val in ((doc,"report_date","2020-09-01"),(doc["data"]["data"][0],"clicks",51),
                              (doc["data"]["data"][1],"ad_group_id","999"),
                              (doc["data"]["data"][1],"clicks",-1),
                              (doc["data"]["data"][1],"clicks",98)):
            with patch.dict(obj,{field:val}):
                self.build.return_value=reader(packet(doc))
                with self.assertRaises(InvalidEvidence):
                    trace._explain(self.db,self.day,True)
                self.assertEqual(self.counts(),(2,0,0))
        self.build.return_value=reader(packet(doc))
        fresh=trace._explain(self.db,self.day,True)
        self.assertEqual(fresh["group_count"],1)
        self.assertEqual(fresh["different"][0]["group_ids"],["802"])
        self.assertEqual(fresh["different"][0]["differences"]["orders"],
                         int(json.loads(detail("brand")[0])["data"]["data"][1]["orders"])-375)
        self.assertEqual(trace._explain(self.db,self.day,True),dict(fresh,source="archive"))
        self.assertEqual(self.counts(),(3,0,0))
        self.build.return_value.fetch.assert_called_once()
        from v6_brand_routes import _held_reviews
        import v6_gap_attempts as events
        product=dict(batch="old",members={"B0QA000014"},
                     store=dict(shared_ads_sb_cost=Decimal("0"),shared_ads_sbv_cost=Decimal("2.50")))
        def read():
            return _held_reviews(self.db,SCOPE,{self.day:product},{self.day})
        # Optional archive tables and evidence for a different batch must
        # never be presented as current, even if the business date matches.
        self.assertEqual(read(),{})
        events.install(self.db)
        events.record(self.db,SCOPE,self.day,"brand","held",review.CAUSE)
        import v6_annual_coverage as annual
        feed=dict(key="brand",days=[dict(day=self.day,**annual._cell("missing"))])
        annual._apply_holds(self.db,SCOPE,[self.day],[feed],gaps._stamp(self.db))
        self.assertEqual(feed["days"][0],dict(day=self.day,**annual._cell("held_conflict")))
        with patch.dict(product,batch="unrelated"):
            self.assertEqual(read(),{})
        card=read()[self.day]
        self.assertEqual(card["different_count"],1)
        self.assertTrue(card["items"][0]["linked"])
        self.assertEqual(card["items"][0]["group_ids"],["802"])
        self.assertEqual(card["metrics"]["orders"],dict(campaign=1,group=375))
        with patch.dict(product,members={"B000000003"}):
            self.assertFalse(read()[self.day]["items"][0]["linked"])
        events.record(self.db,SCOPE,self.day,"brand","held","invalid_report_scope")
        self.assertEqual(read(),{})
        self.assertEqual(self.counts(),(3,0,0))
