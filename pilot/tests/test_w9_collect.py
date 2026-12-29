"""Synthetic, offline tests. Never import host connection settings or a production sample."""
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
import gzip
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from lx_collect_routes import Job
import v6_focus as focus
from v6_metrics import InvalidEvidence
from v6_store import canonical,digest,scope_of
from w9_collect import _history
from w9_ingest_catalog import build,portfolio_scope
from w9_ingest_days import normalize
from w9_source_archive import pages
from w9_source_live import CONFIG,Receipt,scoped

TODAY=date(2026,10,15)
END=TODAY-timedelta(days=1)
AT=datetime(2026,10,15,18,0,tzinfo=timezone.utc)
SCOPE=("GOTONOVO-US",253,"789")
PARENTS=sorted(focus.PARENTS)
MAPPING={str(501+i):p for i,p in enumerate(PARENTS)}
FIRST,SECOND=(min(focus.members(p)) for p in PARENTS[:2])
FOREIGN="B0F0000000"


def receipt(i,rows,day=TODAY):
    return Receipt(i,day,rows,AT,digest(str(i)),"synthetic",(digest(canonical(rows)),))


def settings():
    c=dict(portfolio_id=501,state="PAUSED")
    rows={i:[] for i in CONFIG}
    rows.update({
        47:[dict(portfolio_id=k,name="Verified "+k) for k in MAPPING],
        48:[dict(c,campaign_id=11,name="Parked",targeting_type="manual",daily_budget="21.30"),
            dict(c,campaign_id=12,name="Hidden mixed",targeting_type="auto",daily_budget=30),
            dict(campaign_id=13,portfolio_id=777,state="ENABLED",name="Other portfolio")],
        49:[dict(campaign_id=11,ad_group_id=111,state="ARCHIVED",name="Old group",default_bid="1.99"),
            dict(campaign_id=12,ad_group_id=112,state="ENABLED",name="Hidden group")],
        50:[dict(campaign_id=11,ad_group_id=111,ad_id=1,asin=FIRST),
            dict(campaign_id=12,ad_group_id=112,ad_id=2,asin=FIRST),
            dict(campaign_id=12,ad_group_id=112,ad_id=3,asin=FOREIGN)],
        54:[dict(c,campaign_id=14,name="Brand",creative_type="COLLECTION",budget_type="DAILY",budget=22),
            dict(c,campaign_id=15,name="Clip",creative_type="COLLECTION",budget_type="LIFETIME",budget=100)],
        57:[dict(campaign_id=14,ad_group_id=114,creative_type="PRODUCT_COLLECTION",asin=[FIRST,SECOND,FOREIGN]),
            dict(campaign_id=15,ad_group_id=115,creative_type="VIDEO",asin=[FIRST])],
        60:[dict(c,campaign_id=16,name="Display",budget_type="DAILY",budget=30)],
        61:[dict(campaign_id=16,ad_group_id=116,name="View",state="ENABLED",default_bid="0.11")],
        62:[dict(campaign_id=16,ad_group_id=116,ad_id=k,asin=FIRST) for k in (8,9)],
    })
    return {k:receipt(k,items) for k,items in rows.items()}


def catalog():
    return build(settings(),MAPPING,SCOPE[2],{("11","111"):{51}})


def report(cid,amount,**extra):
    return dict(profile_id=int(SCOPE[2]),campaign_id=cid,report_date=str(END),impressions=17,clicks=3,
                orders=2,sales="34.40",cost=amount,**extra)


class Catalog(TestCase):
    def test_exact_paused_snapshot_group_and_archived_bids(self):
        data=catalog().campaigns
        self.assertEqual(set(data),{"11","14","15","16"})
        item=data["11"]
        self.assertEqual((item["name"],item["method"],item["status"],item["daily_budget"],item["observed_day"]),
                         ("Parked","MANUAL_KW","PAUSED",Decimal("21.30"),str(TODAY)))
        group,=item["groups"]
        self.assertEqual((group["name"],group["status"],group["default_bid"]),
                         ("Old group","ARCHIVED",Decimal("1.99")))
        self.assertNotIn(FOREIGN,canonical(data))
        self.assertNotIn("Hidden",canonical(data))

    def test_brand_portfolio_limit_never_airdrops_to_child(self):
        data=catalog().campaigns
        brand=data["14"]
        self.assertEqual(brand["parents"],PARENTS[:2])
        self.assertEqual((brand["ad_type"],brand["asins"],brand["groups"]),("SB",[],[]))
        self.assertEqual(brand["portfolio_name"],"Verified 501")
        self.assertEqual(data["15"]["ad_type"],"SBV")
        self.assertIsNone(data["15"]["daily_budget"])
        mixed=settings()
        mixed[57].rows.append(dict(campaign_id=14,ad_group_id=114,creative_type="VIDEO",asin=[FIRST]))
        self.assertEqual(build(mixed,MAPPING,SCOPE[2]).campaigns["14"]["ad_type"],"SB")
        daily=receipt(11,[report(14,"3.40"),report(15,"1.23")],END)
        rows,sp,ok=normalize(daily,catalog(),MAPPING)
        self.assertTrue(ok)
        self.assertFalse(sp)
        self.assertEqual({r["ad_type"] for r in rows},{"SB","SBV"})
        self.assertEqual(sum(r["spend"] for r in rows),Decimal("4.63"))
        for r in rows:
            self.assertEqual((r["group_id"],r["child_asin"]),(None,None))
            self.assertEqual(r["sales"],[None,None,Decimal("34.40"),None])
            self.assertEqual(r["orders"],[None,None,2,None])

    def test_mixed_sp_in_portfolio_total_only(self):
        daily=receipt(3,[report(11,"0.10"),report(12,"0.20"),report(13,"30.00")],END)
        rows,totals,ok=normalize(daily,catalog(),MAPPING)
        self.assertTrue(ok)
        self.assertEqual([r["campaign_id"] for r in rows],["11"])
        self.assertEqual({r["portfolio_id"] for r in totals},set(MAPPING))
        self.assertEqual(sum(r["spend"] for r in totals),Decimal("0.30"))
        self.assertTrue(all(set(r)=={"day","portfolio_id","spend"} for r in totals))
        daily.rows.append(daily.rows[0])
        with self.assertRaisesRegex(InvalidEvidence,"duplicate_ad_metric"):
            normalize(daily,catalog(),MAPPING)

    def test_display_owns_exact_product_and_missing_window_propagates(self):
        daily=receipt(21,[report(16,"0.30",ad_id=k,ad_group_id=116,asin=FIRST,
                         orders_7d=1,sales_7d="2.11",sales_30d=None if k==8 else 1) for k in (8,9)],END)
        rows,_,ok=normalize(daily,catalog(),MAPPING)
        self.assertTrue(ok)
        row,=rows
        self.assertEqual((row["child_asin"],row["group_id"],row["spend"]),(FIRST,"116",Decimal("0.60")))
        self.assertEqual(row["sales"],[None,Decimal("4.22"),None,None])
        with self.assertRaisesRegex(InvalidEvidence,"sd_control_difference"):
            normalize(daily,catalog(),MAPPING,receipt(19,[report(16,"1.50")],END))
        daily.rows[0]["asin"]=FOREIGN
        self.assertFalse(normalize(daily,catalog(),MAPPING)[2])

    def test_unapproved_scope_or_mixed_age_is_held(self):
        with self.assertRaises(InvalidEvidence):
            portfolio_scope(dict(MAPPING,foreign=FOREIGN))
        data=settings()
        data[49]=receipt(49,[],END)
        with self.assertRaisesRegex(InvalidEvidence,"mixed_ad_snapshot_dates"):
            build(data,MAPPING,SCOPE[2])
        for row in (dict(profile_id=999),dict(profile_id=789,sid=2),dict(profile_id=789,currency_code="CAD")):
            with self.assertRaises(InvalidEvidence):
                scoped(SCOPE,[row])

    def test_empty_and_missing_have_different_coverage_no_duplicate_call(self):
        lane=Mock()
        lane.fetch.side_effect=lambda ep,d:receipt(ep,[],d)
        evidence={"receipts":[]}
        rows,sp,coverage=_history(lane,END,catalog(),MAPPING,{},False,{},evidence)
        self.assertFalse(rows)
        self.assertEqual((len(coverage),lane.fetch.call_count,len(sp)),(124,9,12))
        self.assertEqual(sum(r["status"]=="complete" for r in coverage),12)
        prior=dict(days=rows,portfolio_sp=sp,coverage=coverage,evidence=evidence)
        second=_history(lane,END,catalog(),MAPPING,{},False,prior,{"receipts":[]})
        self.assertEqual((rows,sp,coverage),second)
        self.assertEqual(lane.fetch.call_count,9)
        prior["through"]=str(END)
        refreshed=_history(lane,TODAY,catalog(),MAPPING,{},False,prior,{"receipts":[]})
        self.assertEqual(lane.fetch.call_count,15)
        self.assertEqual({x["day"] for x in refreshed[2] if x["status"]=="complete"},
                         {str(TODAY-age*timedelta(days=1)) for age in range(4)})


class Archived(TestCase):
    def test_immutable_single_batch_and_page_digest(self):
        db=Mock()
        job=Job(11,SCOPE[1],str(END),SCOPE[2])
        params=job.request(1000,1,0,None)
        row=report(14,"0.32")
        raw=canonical(dict(code=0,data=[row],total=1)).encode()
        zipped=gzip.compress(raw)
        batch=SimpleNamespace(endpoint=job.path,batch_id="a"*64,pages=1,received=1,expected=1,
                              filters=scope_of(job.path,params)["filters"],state="captured",received_at=AT)
        page=(1,params,digest(canonical(params)),1,1,AT,digest(raw),zipped,bytes.fromhex(digest(zipped)))
        db.execute.return_value=[page]
        item=pages(db,SCOPE,11,END,batch)
        self.assertEqual(item.rows,[row])
        self.assertEqual(item.bodies,(digest(raw),))
        self.assertEqual(db.execute.call_args.args[1],(batch.batch_id,))
        db.execute.return_value=[(*page[:5],AT-timedelta(days=1),*page[6:])]
        self.assertIsNone(pages(db,SCOPE,11,END,batch))
        db.execute.return_value=[(*page[:6],"0"*64,*page[7:])]
        with self.assertRaisesRegex(InvalidEvidence,"invalid_ad_page_digest"):
            pages(db,SCOPE,11,END,batch)
