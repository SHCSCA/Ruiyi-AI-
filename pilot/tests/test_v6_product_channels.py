"""Synthetic product-channel manifests and in-process HTTP reads. No live data."""
from contextlib import nullcontext
from datetime import date,timedelta
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import MagicMock,patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import v6_focus as focus
import v6_product_channels as channels
from v6_channel_math import FIELDS
from v6_metrics import InvalidEvidence,PT,bounds
from v6_release import days
from v6_store import digest


SHOP="GOTONOVO-US"
SID=51
VERSION=focus.MIN_RELEASE+7
DAY=timedelta(days=1)
SECOND=timedelta(seconds=1)
TODAY=date(2026,12,16)
FIRST,END=TODAY-365*DAY,TODAY-DAY
PARENT="B0QA000018"
CHILD="B0QA000014"
OTHER="B0QA000032"
PATH="/api/v2/products/channels"
QUERY=dict(store_id=SHOP,release_id=VERSION,start_date=str(END),end_date=str(END),child_asin=CHILD)
AT=bounds(TODAY)[0]+timedelta(hours=1)
CTX=dict(store_id=SHOP,sid=SID,scope_id=focus.data_scope(SID),stage="preview",release_id=VERSION,
         release_kind="focus",first=FIRST,last=TODAY,closed_through=END,intraday=True,
         published=AT+timedelta(minutes=5),product_received_at=AT,
         batches={d:digest("products/"+str(d)) for d in days(FIRST,TODAY)},
         effective_day=END-DAY,legacy_release_id=564)
DEFAULT=dict(spend=D("10.00"),ad_sales_amount=D("40.00"),ads_sp_cost=D("6.00"),ads_sp_sales=D("24.00"),
             ads_sd_cost=D("1.00"),ads_sd_sales=D("4.00"),shared_ads_sb_cost=D("2.00"),
             shared_ads_sb_sales=D("8.00"),shared_ads_sbv_cost=D("1.00"),shared_ads_sbv_sales=D("4.00"))


def fact(day=END,parent=PARENT,child=CHILD,*,batch=None,at=None,**metrics):
    stamp=AT if day==TODAY else bounds(day)[1]+SECOND
    values={**DEFAULT,**metrics}
    return (day,parent,child,batch if batch is not None else CTX["batches"][day],
            stamp if at is None else at,*(values[k] for k in FIELDS))


def family(parent=PARENT,day=END):
    return [fact(day,parent,c) for c in sorted(focus.members(parent))]


def calculate(rows,*,start=END,end=END,parent=None,child=CHILD,ctx=CTX):
    return channels.aggregate(ctx,start,end,parent,child,"ALL",rows)


class ProductChannelFacts(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(focus,"independent",return_value=True))

    def test_daily_channel_totals_weight_by_amount_not_daily_rates(self):
        first=END-DAY
        # SP changes from 6/24 to 2/1. The two percentages cannot be averaged.
        record=fact(END,spend=D("6.00"),ad_sales_amount=D("17.00"),
                    ads_sp_cost=D("2.00"),ads_sp_sales=D("1.00"))
        data=calculate([fact(first),record],start=first)
        self.assertEqual(len(data["days"]),2)
        summary=data["summary"]
        self.assertEqual((summary["cost"],summary["sales"]),(D(16),D(57)))
        self.assertEqual((summary["cost_check"]["status"],summary["sales_check"]["status"]),("matched","matched"))
        self.assertEqual(set(summary["channels"]),{"SP","SD","SB","SBV"})
        self.assertEqual(summary["channels"]["SP"],dict(cost=D(8),sales=D(25),acos=D("32.00"),roas=D("3.13")))
        self.assertEqual((summary["channels"]["SB"]["cost"],summary["channels"]["SBV"]["cost"]),(D(4),D(2)))
        self.assertTrue(all(d["child_count"]==1 and not d["intraday"] for d in data["days"]))

    def test_all_four_parent_sizes_and_complete_child_scope(self):
        for parent,count in ((PARENT,8),(OTHER,10),("B0QA000031",3),("B0QA000029",7)):
            rows=family(parent)
            result=calculate(rows,parent=parent,child=None)
            card,=result["days"]
            self.assertEqual((card["child_count"],card["cost"],card["sales"]),(count,D(10*count),D(40*count)))
            self.assertEqual(card["channels"]["SP"]["cost"],D(6*count))
            child=rows[0][2]
            self.assertEqual(calculate(rows[:1],parent=parent,child=child)["summary"]["cost"],D(10))
            with self.assertRaises(InvalidEvidence):
                calculate(rows[:-1],parent=parent,child=None)

    def test_daily_assignment_not_union_of_the_window(self):
        rows=family(day=END-DAY)+family(day=END)
        options=dict(start=END-DAY,parent=PARENT,child=None)
        result=calculate(rows,**options)
        self.assertEqual(result["summary"]["cost"],D(160))
        for broken in (rows[1:],rows[:-1],rows[1:]+[rows[-1]],rows+rows[:1],
                       [*rows[:-1],(*rows[-1][:1],OTHER,*rows[-1][2:])]):
            with self.assertRaises(InvalidEvidence):
                calculate(broken,**options)
        with self.assertRaises(InvalidEvidence):
            calculate([fact(END)],start=END-DAY)

    def test_mismatched_child_parent_batch_or_time_cannot_pass(self):
        wrong=sorted(focus.members(OTHER))[0]
        for row in (fact(child=wrong),fact(parent=OTHER),fact(parent=None),fact(child="B0ZZZZZZZZ"),
                    fact(batch=CTX["batches"][END-DAY]),fact(batch=digest("other")),fact(END-DAY),
                    fact(at=AT.replace(tzinfo=None)),fact(at=CTX["published"]+SECOND),
                    fact(at=bounds(END)[1]-SECOND)):
            with self.subTest(case=row[:5]),self.assertRaises(InvalidEvidence):
                calculate([row])
        siblings=family()
        siblings[0]=(*siblings[0][:4],siblings[0][4]+SECOND,*siblings[0][5:])
        with self.assertRaises(InvalidEvidence):
            calculate(siblings,parent=PARENT,child=None)

    def test_pacific_midnights_and_dst_actual_instants(self):
        for day,hours in ((date(2026,3,8),23),(date(2026,11,1),25)):
            lo,hi=bounds(day)
            self.assertEqual(hi-lo,timedelta(hours=hours))
            for stamp in (hi,hi.astimezone(PT)):
                result=calculate([fact(day,at=stamp)],start=day,end=day)
                card,=result["days"]
                self.assertEqual(str(card["day"]),str(day))
                self.assertFalse(card["intraday"])
                self.assertEqual(card["received_at"],stamp)
            with self.assertRaises(InvalidEvidence):
                calculate([fact(day,at=hi-SECOND)],start=day,end=day)
        data=calculate([fact(END),fact(TODAY)],start=END,end=TODAY)
        self.assertEqual({str(v["day"]):v["intraday"] for v in data["days"]},
                         {str(END):False,str(TODAY):True})
        with self.assertRaises(InvalidEvidence):
            calculate([fact(TODAY,at=bounds(TODAY)[0]-SECOND)],start=TODAY,end=TODAY)

    def test_one_year_and_no_silent_dropped_day(self):
        rows=[fact(d) for d in days(FIRST,END)]
        result=calculate(rows,start=FIRST)
        self.assertEqual(len(result["days"]),365)
        self.assertEqual(result["summary"]["cost"],D(3650))
        with self.assertRaises(InvalidEvidence):
            calculate(rows[:210]+rows[211:],start=FIRST)

    def test_offsetting_deltas_and_optional_sales_are_not_replaced_or_zeroed(self):
        first=END-DAY
        result=calculate([fact(first,ads_sp_cost=D("6.01")),fact(END,ads_sp_cost=D("5.99"),
                         shared_ads_sb_sales=None)],start=first)
        summary=result["summary"]
        self.assertEqual(summary["cost_check"],dict(status="different",different_rows=2,missing_rows=0,difference=D(0)))
        self.assertEqual(summary["sales_check"]["status"],"missing")
        self.assertIsNone(summary["sales_check"]["difference"])
        self.assertEqual(summary["sales"],D(80))
        self.assertEqual(summary["channels"]["SB"],dict(cost=D(4),sales=None,acos=None,roas=None))
        self.assertEqual(summary["channels"]["SP"]["sales"],D(48))
        self.assertEqual(summary["channels"]["SD"]["acos"],D(25))
        zero=calculate([fact(**dict.fromkeys(FIELDS,D(0)))])["summary"]
        for item in zero["channels"].values():
            self.assertEqual(item,dict(cost=D(0),sales=D(0),acos=None,roas=None))

    def test_foreign_manifest_or_malformed_numeric_input_is_unusable(self):
        for change in (dict(release_kind="archive"),dict(release_id=564),dict(stage="verified"),
                       dict(store_id="other"),dict(scope_id=digest("archive")),dict(closed_through=TODAY),
                       dict(batches={})):
            with self.subTest(key=list(change)),self.assertRaises(InvalidEvidence):
                calculate([fact()],ctx=dict(CTX,**change))
        first=END-DAY
        shared=CTX["batches"][END]
        ctx=dict(CTX,batches={first:shared,END:shared})
        with self.assertRaises(InvalidEvidence):
            calculate([fact(first,batch=shared),fact()],ctx=ctx,start=first)
        for row in (fact()[:-1],(*fact(),D(1)),fact(ads_sp_cost=D("NaN")),fact(ads_sd_sales=4.5),
                    fact(ads_sp_sales="4.5"),fact(spend=True)):
            with self.assertRaises(InvalidEvidence):
                calculate([row])
        with self.assertRaises(InvalidEvidence):
            calculate([fact()],start=FIRST,end=TODAY)
        with self.assertRaises(InvalidEvidence):
            calculate([fact()],parent=None,child=None)


class ChannelRequests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enabled=self.enterContext(patch.object(focus,"independent",return_value=True))
        self.db=MagicMock()
        self.connect=self.enterContext(patch.object(channels,"connect",return_value=nullcontext(self.db)))
        self.current=self.enterContext(patch.object(channels,"current",return_value=CTX))
        from v6_read import Release
        self.release=self.enterContext(patch.object(channels,"_release",return_value=Release(
            SHOP,CTX["scope_id"],VERSION,END,END,SID,{END:CTX["batches"][END]},
            dict(currency="USD",release_kind="focus",stage="preview"))))
        self.db.execute.return_value.fetchall.return_value=[fact()]
        app=FastAPI()
        app.include_router(channels.router)
        self.client=self.enterContext(TestClient(app))

    def get(self,**opts):
        return self.client.get(PATH,params={k:v for k,v in {**QUERY,**opts}.items() if v is not None})

    def test_unsupported_or_unpinned_queries_fail_before_any_db_connection(self):
        for key in ("store_id","release_id","start_date","end_date"):
            self.assertEqual(self.get(**{key:None}).status_code,422)
        for extra in (dict(sku="irrelevant"),dict(window=7),dict(ad_type="SP"),dict(unassigned=True),
                      dict(child_asin=[CHILD,CHILD]),dict(release_id=[VERSION,VERSION]),
                      dict(release_id="0"+str(VERSION)),dict(category="invalid"),
                      dict(start_date=str(TODAY)),dict(start_date=str(FIRST-DAY)),dict(parent_asin="")):
            with self.subTest(keys=list(extra)):
                self.assertEqual(self.get(**extra).status_code,422)
        for denied in (dict(store_id="other"),dict(child_asin=None),dict(parent_asin=OTHER),
                       dict(child_asin="B0ZZZZZZZZ"),dict(parent_asin=CHILD),dict(release_id=564),
                       dict(release_id=focus.MAX_RELEASE+1)):
            with self.subTest(keys=list(denied)):
                self.assertEqual(self.get(**denied).status_code,403)
        self.enabled.return_value=False
        self.assertEqual(self.get().status_code,403)
        self.connect.assert_not_called()
        self.current.assert_not_called()

    def test_http_read_uses_pinned_product_facts_only_and_exact_json_decimals(self):
        reply=self.get(parent_asin=PARENT,category="faucet")
        self.assertEqual(reply.status_code,200)
        self.assertEqual(reply.headers["cache-control"],"no-store")
        data=reply.json()
        self.assertEqual((data["release_id"],data["release_kind"],data["source"],data["category"]),
                         (VERSION,"focus","lingxing_product_asin","faucet"))
        self.assertEqual((data["parent_asin"],data["child_asin"],data["currency"],data["timezone"]),
                         (PARENT,CHILD,"USD",PT.key))
        self.assertEqual((data["child_count"],data["expected_days"]),(1,1))
        self.assertEqual(data["days"][0]["received_at"],bounds(END)[1].astimezone(PT).replace(second=1).isoformat())
        self.assertEqual(data["summary"]["channels"]["SP"],
                         dict(cost="6.00",sales="24.00",acos="25.00",roas="4.00"))
        self.current.assert_called_once_with(self.db,SHOP,release_id=VERSION)
        self.release.assert_called_once_with(self.db,SHOP,CTX["scope_id"],VERSION,END,END,"preview")
        self.assertIn("REPEATABLE READ, READ ONLY",self.db.execute.call_args_list[0].args[0])
        sql,args=self.db.execute.call_args.args
        for field in FIELDS:
            self.assertIn("d."+field,sql)
        for expected in ("v6.focus_release_day","v6.focus_product_daily","d.batch_id=r.batch_id",
                         "d.report_date=r.report_date",focus.SQL_FOCUS("d"),"v6.dim_parent_categories"):
            self.assertIn(expected,sql)
        self.assertIn([PARENT],args)
        self.assertIn([CHILD],args)
        self.assertIn("faucet",args)
        self.assertNotIn("lx_source",sql)
        for private in ("raw_payload",CTX["batches"][END],CTX["scope_id"],"profile_id","receipt_id"):
            self.assertNotIn(private,reply.text)

    def test_no_matching_category_is_distinct_from_a_partial_or_wrong_family(self):
        self.db.execute.return_value.fetchall.return_value=[]
        self.assertEqual(self.get(category="shower").status_code,404)
        self.db.execute.return_value.fetchall.return_value=family()[:-1]
        self.assertEqual(self.get(parent_asin=PARENT,child_asin=None).status_code,503)
        self.db.execute.return_value.fetchall.return_value=family()
        reply=self.get(parent_asin=PARENT,child_asin=None)
        self.assertEqual(reply.status_code,200)
        self.assertEqual(reply.json()["child_count"],8)
        self.assertEqual(reply.json()["summary"]["cost"],"80.00")
        self.assertEqual(self.get().status_code,503)
        self.db.execute.return_value.fetchall.return_value=[fact(batch=digest("alien"))]
        bad=self.get()
        self.assertEqual(bad.status_code,503)
        self.assertNotIn(digest("alien"),bad.text)

    def test_unpublished_date_or_foreign_release_never_query_product_rows(self):
        self.assertEqual(self.get(start_date=str(FIRST-DAY),end_date=str(FIRST)).status_code,422)
        self.assertEqual(self.get(end_date=str(TODAY+DAY)).status_code,422)
        for wrong in (dict(release_id=VERSION+1),dict(stage="verified"),dict(release_kind="archive"),dict(store_id="other")):
            self.current.return_value=dict(CTX,**wrong)
            self.assertEqual(self.get().status_code,403)
        self.release.assert_not_called()

    def test_scope_middleware_also_rejects_unscoped_queries(self):
        from starlette.datastructures import QueryParams
        self.assertTrue(focus.permits(PATH,QueryParams(QUERY)))
        self.assertFalse(focus.permits(PATH,QueryParams(dict(QUERY,parent_asin=OTHER))))
        self.assertFalse(focus.permits(PATH,QueryParams(dict(QUERY,child_asin=""))))
        self.enabled.return_value=False
        self.assertFalse(focus.permits(PATH,QueryParams(QUERY)))
