"""A configuration link requires a dated product witness in the selected release."""
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock, patch

import test_v6_campaigns as f
import v6_campaigns as ads
from v6_metrics import InvalidEvidence, PERFORMANCE, bounds


def dated(ep,*times):
    return replace(f.source(ep),pages=len(times),rows=len(times),received_at=max(times),page_times=times)


class CampaignPeriod(TestCase):
    def test_later_product_configuration_does_not_create_a_historical_campaign_or_group(self):
        for ep,channel in ads.ADS.items():
            for level in ("campaigns","groups"):
                with self.subTest(ep=ep,level=level):
                    entity=(f.P,channel,ep,f.C,"11",dict(asin=f.CHILD),1,1)
                    sources={(f.P,ep,""):dated(ep,f.STAMP)}
                    opts=ads.Options(child_asin=f.CHILD,profile_id=f.P,ad_type=channel)
                    parents={(f.A,f.CHILD):f.PARENT,(f.B,f.CHILD):f.OTHER}
                    result=f.directory(level,ad_type=channel,child_asin=f.CHILD,parents=parents,
                        sources=sources,entities=[entity],sales=[],events=[],counts=[],reports=[])
                    self.assertEqual(result["total"],0)
                    self.assertEqual(ads._linked_campaigns(opts,f.A,f.B,sources,[entity],[],parents),set())

    def test_real_report_keeps_campaign_reference_but_no_undated_product_link_or_extra_amount(self):
        for level in ("campaigns","groups"):
            result=f.directory(level,child_asin=f.CHILD)
            item,=result["items"]
            self.assertEqual(item["metrics"]["spend"],Decimal("4.33"))
            self.assertEqual(item["metrics"]["source_rows"],2)
            self.assertEqual({r["source"] for r in item["links"]},{"report"})
            self.assertEqual(item["linked_group_count"],1)
            self.assertEqual(item["snapshot"]["relative_to_period"],"after")
            self.assertIn("snapshot_outside_report_period",item["gaps"])
        # A store-level directory can still show the current roster.
        item,=f.directory(sales=[],events=[],counts=[])["items"]
        self.assertTrue(item["links"])
        self.assertTrue(all(r["parent_asin"] is None for r in item["links"]))

    def test_cross_day_membership_uses_each_product_page_before_parent_or_category_filtering(self):
        a,b=f.STAMP-2*ads.DAY,f.STAMP-ads.DAY
        sources={(f.P,50,""):dated(50,a,b,f.STAMP)}
        entities=[(f.P,"SP",50,f.C,"11",dict(asin=f.CHILD,sku="X"),i,1) for i in range(1,4)]
        opts=dict(child_asin=f.CHILD,sources=sources,entities=entities,events=[],counts=[],sales=[])
        parents={(f.A,f.CHILD):f.PARENT,(f.B,f.CHILD):f.OTHER}
        self.assertEqual(f.directory(**opts)["total"],0)
        for parent,expected in ((f.PARENT,f.A),(f.OTHER,f.B)):
            item,=f.directory(parents=parents,parent_asin=parent,**opts)["items"]
            self.assertEqual(item["links"][0]["observed_days"],[str(expected)])
            self.assertIsNone(item["metrics"])
            self.assertEqual(item["parent_asins"],[parent])
        # Only the child's observed null assignment qualifies as unassigned.
        orphan={(f.B,f.CHILD):None}
        item,=f.directory(parents=orphan,unassigned=True,category="unclassified",**opts)["items"]
        self.assertEqual(item["links"][0]["observed_days"],[str(f.B)])
        self.assertEqual(f.directory(parents=parents,unassigned=True,**opts)["total"],0)
        both,=f.directory(parents=parents,**opts)["items"]
        self.assertEqual(len(both["links"]),2)

    def test_setting_days_are_real_distinct_pt_dates_or_unknown(self):
        day=date(2026,11,1)
        lo,hi=bounds(day)
        source=dated(50,lo+timedelta(minutes=70),lo+timedelta(minutes=130),hi)
        expected=[str(day),str(day+ads.DAY)]
        self.assertEqual(source.evidence()["observed_days"],expected)
        for status in ("missing","empty","conflict","incomplete","unverified"):
            self.assertEqual(replace(source,state=status).evidence()["observed_days"],[])
        self.assertEqual(replace(source,page_times=()).evidence()["observed_days"],[])
        self.assertEqual(replace(source,page_times=(lo,hi)).evidence()["observed_days"],[])
        info=ads.coverage([f.P],ads.Options(),{(f.P,50,""):source},[],{})
        self.assertTrue(all("observed_days" in s for s in info["settings"]))
        self.assertEqual([s["endpoint_id"] for s in info["settings"] if s["observed_days"]],[50])
        ref=ads._as_ref(None,53,"keyword",f.source(53,variant="keyword"))
        self.assertEqual(ads._negative_evidence({(f.P,None,"keyword"):ref},f.P,None,"keyword")
                         ["observed_days"],[])

    def test_query_contract_only_a_pinned_day_can_join_child_sales_or_configuration(self):
        ctx=dict(store_id="scope-fixture",scope_id="scope",release_id=77,sid=1,published=f.STAMP)
        opts=ads.Options(profile_id=f.P,child_asin=f.CHILD)
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[]
        with patch.object(ads,"select_batches",return_value={
                (f.A,ads.PRODUCT,""):f.Batch(f.A,ads.PRODUCT,"","captured","batch","scope")}):
            ads._report_rows(db,ctx,[f.P],opts,f.A,f.B)
            ads._report_rows(db,ctx,[f.P],ads.Options(),f.A,f.B)
        src=dated(50,f.STAMP-ads.DAY)
        ads._parents(db,ctx,{(f.P,50,""):src},f.A,f.B,opts)
        sales,store,parents=(c.args for c in db.execute.call_args_list)
        self.assertNotIn("LEFT JOIN v6.dwd_product_performance_daily",sales[0])
        self.assertIn("LEFT JOIN v6.dwd_product_performance_daily",store[0])
        for (sql,args),alias in ((sales,"p"),(parents,"d")):
            self.assertEqual(sql.count("%s"),len(args))
            self.assertIn("r.release_id=%s",sql)
            self.assertIn("pb.batch_id=r.batch_id",sql)
            self.assertIn("pb.first_day=r.report_date AND pb.last_day=r.report_date",sql)
            self.assertIn(f"pb.received_at={alias}.captured_at",sql)
            self.assertIn("pb.verified_at<=%s",sql)
            self.assertIn(f"pb.endpoint='{PERFORMANCE}'",sql)
            self.assertNotIn("query_product_performance_asin_lists",sql)
            for value in (ctx["release_id"],ctx["published"],f.CHILD):
                self.assertIn(value,args)
        self.assertIn("p.child_asin=d.child_asin",sales[0])
        self.assertIn("p.report_date=r.report_date",sales[0])

    def test_parent_mapping_rejects_duplicates_even_when_equal_and_outside_days(self):
        source={(f.P,50,""):dated(50,f.STAMP-ads.DAY)}
        ctx=dict(store_id="test",scope_id="scope",sid=1,release_id=72,published=f.STAMP)
        db=MagicMock()
        for rows in ([(f.B,f.CHILD,None)]*2,[(f.A,f.CHILD,None)],[(f.B,f.OTHER,None)]):
            db.execute.return_value.fetchall.return_value=rows
            with self.assertRaisesRegex(InvalidEvidence,"invalid_daily_product_membership"):
                ads._parents(db,ctx,source,f.A,f.B,ads.Options(child_asin=f.CHILD))
