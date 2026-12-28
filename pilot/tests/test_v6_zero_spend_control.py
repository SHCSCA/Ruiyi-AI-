"""Synthetic SP and brand reports with an explicitly zero frozen product cost."""
from datetime import timedelta
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import MagicMock, patch

from test_v6_mcp_brand import payload, sample
from test_v6_mcp_product import make, reader, row
from test_v6_report_gaps import AT, CTX, DAY, SCOPE
import v6_report_gaps as gaps
from v6_metrics import InvalidEvidence


ZERO=dict(ads_sp_cost=Decimal("0.00"),shared_ads_sb_cost=Decimal("0"),shared_ads_sbv_cost=Decimal("0.00"))


def detail(key,spend=None):
    raw,_=make([row()]) if key=="sp" else payload([sample()])
    doc=json.loads(raw)
    if spend is not None:
        for record in doc["data"]["data"]:
            record["spends"]=spend
    return json.dumps(doc).encode(),doc["data"]


def control(key,**changes):
    raw,_=detail(key)
    doc=json.loads(raw)
    summary,item=doc["data"]["data"]
    summary.update(changes)
    item.update(ad_group_id="802",sponsored_type="sp" if key=="sp" else "sbv")
    return json.dumps(doc).encode(),doc["data"]


class ZeroControl(TestCase):
    def setUp(self):
        self.db=MagicMock(autocommit=True)
        self.db.execute.return_value.fetchone.return_value=(True,)
        def mock(name,value,obj=gaps):
            return self.enterContext(patch.object(obj,name,return_value=value))
        mock("_scope",SCOPE)
        mock("current",CTX)
        self.clock=mock("_stamp",AT)
        self.state=mock("ad_days",{DAY:dict(state="missing")})
        self.products=mock("_products",(AT,ZERO))
        self.absent=mock("_absent",True)
        mock("_capacity",None)
        self.save=mock("_write",dict(rows=1,pages=1,active=1,last_seen=AT.isoformat()),gaps.sp)
        mock("_verify",dict(capture_id="a"*64))
        self.receipt=mock("receipt",None)

    def test_default_refuses_zero_and_opt_in_plan_only_describes_evidence(self):
        api=reader()
        for key in ("sp","brand"):
            for write in (False,True):
                with self.assertRaisesRegex(InvalidEvidence,"no_positive_cost_control"):
                    gaps.recover(self.db,DAY,key,api,write=write)
            plan=gaps.recover(self.db,DAY,key,api,cross_check=True)
            self.assertEqual((plan["status"],Decimal(plan["expected_spend"])),("missing",0))
            self.assertIs(plan["requires_positive_control"],True)
            with self.assertRaises(InvalidEvidence):
                gaps.recover(self.db,DAY,key,api,write=True,cross_check=1)
        self.absent.assert_not_called()
        api.fetch.assert_not_called()
        self.save.assert_not_called()

    def test_positive_independent_detail_and_other_grouping_preserve_both_amounts_and_raw_bytes(self):
        for key,tool,amount in (("sp",gaps.CAMPAIGN,"1.23"),("brand",gaps.GROUP,"2.50")):
            first,proof=detail(key),control(key)
            api=reader(first,proof)
            result=gaps.recover(self.db,DAY,key,api,write=True,cross_check=True)
            self.assertEqual((result["status"],result["control"],Decimal(result["spend"])),
                             ("committed",tool,Decimal(amount)))
            self.assertEqual(Decimal(result["product_spend"]),0)
            self.assertEqual(Decimal(result["spend_delta"]),-Decimal(amount))
            self.assertEqual(api.fetch.call_count,2)
            self.assertEqual(api.fetch.call_args_list[-1].args[0],tool)
            self.assertNotEqual(api.fetch.call_args_list[0].args[0],tool)
            self.assertTrue(self.save.call_args.kwargs["recovered"])
            self.assertEqual(self.save.call_args.args[3][0][2],first[0])
            raw,metadata=self.receipt.call_args.args[-2:]
            self.assertEqual(raw,proof[0])
            self.assertEqual(metadata["compared_fields"],["impressions","clicks","spends","sales","orders","ad_units"])
            self.assertEqual((metadata["product_batch"],Decimal(metadata["report_spend"])),
                             (CTX["batches"][DAY],Decimal(amount)))
            self.assertEqual(Decimal(metadata["product_spend"]),0)

    def test_never_demote_unknown_incomplete_or_invalid_product_costs_to_zero(self):
        api=reader()
        for field in ZERO:
            key="sp" if field=="ads_sp_cost" else "brand"
            for value in (None,False,"0",0.0,Decimal("-1"),Decimal("NaN"),Decimal("Infinity")):
                self.products.return_value=(AT,{**ZERO,field:value})
                with self.subTest(field=field,value=value),self.assertRaisesRegex(InvalidEvidence,"missing_product_cost"):
                    gaps.recover(self.db,DAY,key,api,write=True,cross_check=True)
        api.fetch.assert_not_called()
        self.save.assert_not_called()

    def test_zero_negative_and_empty_ad_reports_are_never_proof(self):
        for key in ("sp","brand"):
            empty=make([]) if key=="sp" else payload([])
            for reply in (empty,detail(key,"0.00"),detail(key,"-0.01")):
                api=reader(reply,control(key))
                with self.assertRaisesRegex(InvalidEvidence,"no_positive_ad_evidence"):
                    gaps.recover(self.db,DAY,key,api,write=True,cross_check=True)
                self.assertEqual(api.fetch.call_count,1)
        self.save.assert_not_called()
        self.receipt.assert_not_called()

    def test_conflicting_control_cannot_be_bypassed_and_lost_receipt_rolls_back(self):
        for key in ("sp","brand"):
            for field in ("spends","orders","sales","clicks","impressions","ad_units"):
                api=reader(detail(key),control(key,**{field:99}))
                with self.assertRaisesRegex(InvalidEvidence,"independent_daily_totals_differ"):
                    gaps.recover(self.db,DAY,key,api,write=True,cross_check=True)
        self.save.assert_not_called()
        self.receipt.assert_not_called()
        self.receipt.side_effect=RuntimeError("failed archive")
        with self.assertRaises(RuntimeError):
            gaps.recover(self.db,DAY,"sp",reader(detail("sp"),control("sp")),write=True,cross_check=True)
        self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],RuntimeError)

    def test_existing_or_ineligible_dates_are_not_probed(self):
        api=reader()
        for status in ("empty","intraday","partial","pending","invalid","ready","unavailable"):
            self.state.return_value={DAY:dict(state=status)}
            result=gaps.recover(self.db,DAY,"sp",api,write=True,cross_check=True)
            self.assertEqual(result["status"],"preserved")
        self.products.assert_not_called()
        self.state.return_value={DAY:dict(state="missing")}
        self.absent.return_value=False
        with self.assertRaisesRegex(InvalidEvidence,"existing_daily_report"):
            gaps.recover(self.db,DAY,"brand",api,write=True,cross_check=True)
        self.clock.return_value=AT-timedelta(seconds=1)
        with self.assertRaisesRegex(InvalidEvidence,"outside_missing_day_window"):
            gaps.recover(self.db,DAY,"brand",api,write=True,cross_check=True)
        api.fetch.assert_not_called()
