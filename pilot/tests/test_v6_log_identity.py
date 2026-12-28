"""Replay operation identities across two synthetic receipts, without a DB or a provider."""
from contextlib import nullcontext
from datetime import timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

from lx_contract import strict_loads
from test_v6_log_supplement import D, T, SCOPE, event, inspect, packet
import v6_log_supplement as ops
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical


def negative():
    return event(81,sponsored_type="sp",adGroupId="501",operate_object="negative_keyword",
                 type="negativeKeywords",typeid=90071992547409939,keywordId="90071992547409939",
                 expression="shower head",entity_type="否定精准",
                 old_logs=[],new_logs=["状态 : 启用","关键词 : shower head","匹配方式 : 否定精准"])


class OperationIdentity(TestCase):
    def test_business_identity_is_independent_of_row_order_and_display_labels(self):
        known=negative()
        prior=inspect([packet([known,event(82)])])
        renamed=dict(known,campaigns_name="renamed",ad_groups_name="new display name",
                     user_name="new operator",remark="corrected note",id="81")
        later=inspect([packet([event(83),event(82),renamed],stamp=T+timedelta(hours=1))])
        ops._extends(prior,later)

    def test_same_event_id_does_not_allow_replacing_the_target_or_its_meaning(self):
        keyword=negative()
        target=event(82,sponsored_type="sp",adGroupId="501",operate_object="negative_target",
                     type="negativeTargets",targetId="502",targeting_text='asin="B000000001"',
                     exp_type="asinSameAs",exp_value="B000000001")
        for original,edits in (
            (keyword,dict(expression="another phrase",entity_type="否定词组",keywordId="999",
                          typeid=111,adGroupId="502",campaignId="231",new_logs=[])),
            (target,dict(targeting_text='asin="B000000002"',exp_type="asinCategorySameAs",
                         exp_value="B000000002",targetId="503")),
            (event(83,operate_object="audience",audienceId="11"),dict(audienceId="12")),
            (event(84,operate_object="portfolio",portfolioId="21"),dict(portfolioId="22")),
            (event(85,operate_object="product_ad",adId="31"),dict(adId="32")),
            (event(86,operate_type="state"),dict(operate_type="archived")),
        ):
            prior=inspect([packet([original])])
            for key,value in edits.items():
                with self.subTest(field=key):
                    replacement=dict(original,**{key:value})
                    later=inspect([packet([replacement],stamp=T+timedelta(hours=1))])
                    with self.assertRaisesRegex(InvalidEvidence,"^changed_prior_operation$"):
                        ops._extends(prior,later)

    def setUp(self):
        self.db=Mock()
        self.db.transaction.return_value=nullcontext()
        self.prior=dict(inspect([packet([negative()])]),first=T,last=T,capture="prior")
        self.archive={True:self.prior}
        self.enterContext(patch.object(ops,"snapshot",return_value=nullcontext()))
        self.enterContext(patch.object(ops,"Reader",side_effect=AssertionError("offline only")))
        self.fetch=self.enterContext(patch.object(ops,"_Bounded")).return_value.fetch
        self.enterContext(patch.object(ops,"_stored",side_effect=self._read))
        self.save=self.enterContext(patch.object(ops,"store_pages",side_effect=self._save))

    def _read(self,db,scope,day,*,intraday=False):
        self.assertEqual((db,scope,day),(self.db,SCOPE,D))
        return self.archive.get(intraday)

    def _save(self,db,scope,tool,day,end,values,*,include_capture_id):
        self.assertEqual((db,scope,tool,day,end,include_capture_id),(self.db,SCOPE,ops.LOG,D,D,True))
        packets=[(at,query,raw) for raw,at,query,_ in values[1]]
        stamp=packets[0][0]
        self.archive[stamp.astimezone(PT).date()==D]=dict(inspect(packets),first=stamp,last=stamp,capture="new")
        return dict(capture_id="new")

    def _review(self,rows,*,intraday):
        at=T+timedelta(hours=1 if intraday else 24)
        raw=packet(rows,stamp=at)[2]
        self.fetch.return_value=raw,strict_loads(raw)["data"]
        with patch.object(ops,"_stamp",return_value=at), \
                patch.object(ops,"_guard",return_value=(at.astimezone(PT).date(),"fixed")):
            return ops._review(self.db,SCOPE,D,True,intraday=intraday)

    def test_conflict_never_reuses_or_replaces_prior_or_discloses_values(self):
        previous=canonical(self.prior["events"][0]["raw"])
        for intraday in (True,False):
            for rows in ([dict(negative(),expression="private replacement")],
                         [dict(negative(),expression=None)],
                         [dict(negative(),entity_type="否定词组"),event(82)]):
                with self.subTest(intraday=intraday,count=len(rows)):
                    with self.assertRaisesRegex(InvalidEvidence,"^changed_prior_operation$"):
                        self._review(rows,intraday=intraday)
                    self.db.transaction.assert_not_called()
                    self.save.assert_not_called()
                    self.assertEqual(set(self.archive),{True})
                    self.assertEqual(canonical(self.archive[True]["events"][0]["raw"]),previous)

    def test_same_identity_reuses_intraday_but_requires_a_distinct_close(self):
        renamed=dict(negative(),campaigns_name="renamed",ad_groups_name="new name")
        same=self._review([renamed],intraday=True)
        self.assertEqual((same["source"],same["last"]),("unchanged",T))
        self.save.assert_not_called()
        closed=self._review([renamed],intraday=False)
        self.assertEqual((closed["source"],closed["rows"],closed["capture"]),("new",1,"new"))
        self.assertIs(self.archive[True],self.prior)
        self.assertEqual(self._review([renamed],intraday=False)["source"],"archive")
        self.assertEqual(self.fetch.call_count,2)
        self.save.assert_called_once()

    def test_real_addition_inside_the_day_is_still_accepted(self):
        result=self._review([event(82),negative()],intraday=True)
        self.assertEqual((result["source"],result["rows"]),("new",2))
        self.save.assert_called_once()
