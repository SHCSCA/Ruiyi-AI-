"""The first nonempty #21 observation cannot broaden how other sources are parsed."""
from datetime import timedelta
from decimal import Decimal as D
from unittest import TestCase
import lx_contract as contracts
from lx_collect_routes import Job
from v6_sd_original import valid_row,valid,MARK
from v6_store import Page,digest,canonical,inspect_batch,scope_of
from test_v6_focus_channels_ads import DAY,AT,PROFILE,SID,sd_row


class Review(TestCase):
    def page(self,rows):
        job=Job(21,SID,str(DAY),PROFILE)
        raw=canonical(dict(code=0,data=rows,total=len(rows))).encode()
        return Page.parse(dict(**job.scope,request=job.request(1000,1,0,None),sha256=digest(raw),
            page=1,total=len(rows),observed=AT,records=len(rows),capture_state="complete"),raw)

    def check(self,rows):
        p=self.page(rows)
        scope,lo,hi,n,state,issues=inspect_batch([p],SID,version=contracts.V3_VERSION)
        self.assertEqual((lo,hi,n),(DAY,DAY,len(rows)))
        return state,issues

    def test_empty_v3_and_independently_verified_complete_rows_are_different(self):
        empty,issues=self.check([])
        self.assertEqual(empty,"empty")
        self.assertNotIn("sd_schema",issues)
        state,issues=self.check([sd_row(),sd_row(n=3,tactic="T00030",clicks=0)])
        self.assertEqual((state,issues["sd_schema"],issues["blocking"]),("captured",MARK,[]))
        self.assertEqual(contracts.endpoint_contract(21,contracts.V3_VERSION)["status"],"empty")

    def test_unrecognized_measure_or_cross_profile_does_not_get_the_review_marker(self):
        for edit in (dict(orders=True),dict(orders=D("1.2")),dict(view_impressions=-1),
                     dict(profile_id=99),dict(asin="unknown"),dict(sku=" "),dict(tactic="T09999"),
                     dict(cost=None),dict(cost="0.50"),dict(report_date=str(DAY+timedelta(days=1))),
                     dict(ad_group_id=None),dict(new_field="extra")):
            with self.subTest(fields=list(edit)):
                row=sd_row(**edit)
                self.assertFalse(valid_row(row,PROFILE,DAY))
                state,issues=self.check([row])
                self.assertNotEqual(state,"captured")
                self.assertNotIn("sd_schema",issues)
        state,issues=self.check([sd_row(),sd_row(sales=17)])
        self.assertNotEqual(state,"captured")
        self.assertNotIn("sd_schema",issues)

    def test_identity_and_query_scope_are_part_of_the_whole_batch(self):
        page=self.page([sd_row()])
        scope=dict(scope_of(page.meta["endpoint"],page.meta["request"]),profile_id=PROFILE)
        self.assertTrue(valid([page],scope,SID,DAY,DAY))
        self.assertFalse(valid([page],scope,SID,DAY,DAY+timedelta(days=1)))
        self.assertFalse(valid([page],dict(scope,profile_id="999"),SID,DAY,DAY))
        page.meta["request"]["show_detail"]=False
        self.assertFalse(valid([page],scope,SID,DAY,DAY))
