"""Offline contracts for the two fixed historical report days. No supplier clients."""
from datetime import datetime,timezone
from unittest import TestCase
from unittest.mock import Mock,patch
import copy
import w4_rank_repair as repair
import w4_rank_approval as approval
from w4_cache_job import slot
from w4_rank_attempt import CATCH_UP_DAYS

TARGET="centerset bathroom faucet"
EXTRA="waterfall bathroom faucet"
WORDS=[TARGET,EXTRA]
D1,D2=repair.DATES
NOW=datetime(2026,12,31,1,tzinfo=timezone.utc)
CHILD="B0QA000014"


def answer(asin,words,day,*,cost=1):
    items=[]
    for word in words:
        def place(kind,total,page,position):
            return dict(rankTime=str(day)+"T02:03:40-08:00",position=kind,totalRank=total,page=page,pageRank=position)
        natural=place("or",68,2,20) if day==D1 else place("or",55,2,7)
        if day==D1:
            natural["rankTime"]=str(day)+"T03:46:41-08:00"
        items.append(dict(country="US",searchTerm=word,
                          ranks=[natural] if day==D1 else [natural,place("sp",5,3,5)]))
    return dict(status=200,cost_credits=cost,data=dict(asin=asin,country="US",
                queryPeriod=dict(startDate=str(day),endDate=str(day)),total=len(items),list=items))


class Contracts(TestCase):
    def validate(self,doc,d=D1):
        repair.validate(doc,CHILD,WORDS,d,NOW,(CHILD,TARGET))

    def test_exact_both_report_days(self):
        self.assertEqual(CATCH_UP_DAYS,{D1,D2})
        self.assertEqual([str(d) for d in (D1,D2)],["2026-12-28","2026-12-29"])
        self.assertEqual(repair.LIMIT,{"verify":2,"expand":10})
        for day in (D1,D2):
            for cost in (0,1):
                self.validate(answer(CHILD,WORDS,day,cost=cost),day)

    def test_mismatched_or_truncated_never_approved(self):
        sample=answer(CHILD,WORDS,D1)
        for bad in (dict(total=3),dict(asin="B0QA000016"),dict(country="CA"),
                    dict(list=sample["data"]["list"][:1],total=1)):
            doc=copy.deepcopy(sample)
            doc["data"].update(bad)
            with self.assertRaises(repair.Held):
                self.validate(doc)

    def test_no_substitution_or_recomputed_page(self):
        for channel,field,wrong in ((0,"pageRank",6),(0,"page",3),(1,"totalRank",101),
                                    (1,"page",1),(1,"position","unknown")):
            doc=answer(CHILD,WORDS,D2)
            doc["data"]["list"][0]["ranks"][channel][field]=wrong
            with self.assertRaises(repair.Held):
                self.validate(doc,D2)
        doc=answer(CHILD,WORDS,D2)
        doc["data"]["list"][0]["asin"]="B0QA000019"
        with self.assertRaises(repair.Held):
            self.validate(doc,D2)

    def test_invalid_approval_is_offline(self):
        with self.assertRaises(repair.Held):
            approval.approve(None,"other")
        with self.assertRaises(repair.Held):
            repair.pinned({CHILD:WORDS},{CHILD:"B0QA000018"})

    def test_no_receipt_no_second_call(self):
        class DB:
            autocommit=True
            info=type("Info",(),dict(transaction_status=0))
            def transaction(self):
                from contextlib import nullcontext
                return nullcontext()
            def execute(self,*_):
                return None
        for result,expected in ((answer(CHILD,WORDS,D1,cost=2),"pricing_changed"),
                                (dict(status=200),"source_error"),(None,"source_error")):
            channel=Mock()
            channel.ranks.return_value=result
            with patch.object(repair,"plan",return_value=((CHILD,TARGET),[(CHILD,D1),(CHILD,D2)])), \
                 patch.object(repair,"remaining",return_value=(0,10)), \
                 patch.object(repair,"reserve_repair",return_value=True), \
                 patch("w4_cache_job.write") as save:
                self.assertEqual(repair.execute(DB(),channel,slot(NOW),D2,{CHILD:WORDS},10,lambda:NOW),expected)
            self.assertEqual(channel.ranks.call_count,1)
            self.assertEqual(save.call_count,1)
            channel.trends.assert_not_called()
            channel.bids.assert_not_called()
            channel.quota.assert_not_called()
