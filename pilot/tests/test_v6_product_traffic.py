"""Public child-traffic contract. No provider access or warehouse required."""
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import MagicMock,patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

import test_v6_calendar_routes as sample
import v6_focus as focus
import v6_product_traffic as api
from v6_metrics import InvalidEvidence
from v6_release import manifest_hash
from v6_store import digest

URL="/api/v2/sync/product-traffic"
END=sample.END
START=END-timedelta(days=1)
CHILD=next(iter(sorted(focus.CHILDREN)))
PIN=dict(sample.ARGS,child_asin=CHILD,start_date=str(START),end_date=str(END))


def source(day,**override):
    m=dict(sessions=20,sessions_mobile=12,sessions_total=32,page_views=24,page_views_mobile=20,page_views_total=44,
           order_items=1,volume=2,ad_order_quantity=3,clicks=7,
           cvr=D("0.0312"),volume_cvr=D("0.0625"),ad_cvr=D("0.4286"))
    return dict(day=day,source="openapi" if day==END else "mcp",
                values=dict(m,**override),received_at=sample.PUB-timedelta(seconds=5))


class TrafficAPI(TestCase):
    def setUp(self):
        self.steps={START:digest("a"),END:digest("b")}
        key=focus.data_scope(sample.SID)
        self.ctx=dict(store_id=sample.SHOP,sid=sample.SID,scope_id=key,stage="preview",
                      release_id=sample.VERSION,release_kind="focus",first=START,last=END,batches=self.steps,
                      published=sample.PUB,manifest_sha256=manifest_hash("preview",sample.SHOP,key,self.steps))
        self.db=MagicMock()
        self.db.info.dbname="ruiyi"
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enabled=self.enterContext(patch.object(focus,"independent",return_value=True))
        self.conn=self.enterContext(patch.object(api,"connect",return_value=nullcontext(self.db)))
        self.head=self.enterContext(patch.object(api,"current",return_value=self.ctx))
        self.bound=self.enterContext(patch.object(api,"bound",return_value=(sample.SHOP,sample.SID,"21")))
        self.read=self.enterContext(patch("v6_product_traffic_source.read",return_value=[source(START),source(END)]))
        app=FastAPI()
        app.include_router(api.router)
        self.client=self.enterContext(TestClient(app))

    def test_exact_query_and_single_child_before_connection(self):
        self.assertTrue(focus.permits(URL,QueryParams(PIN)))
        for bad in (dict(PIN,child_asin="B0ZZZZZZZZ"),dict(PIN,child_asin=next(iter(focus.PARENTS))),
                    dict(PIN,parent_asin="ALL"),dict(PIN,report_date=PIN["end_date"]),
                    dict(PIN,store_id="other"),dict(PIN,release_id="01"),dict(PIN,child_asin="ALL"),
                    [*PIN.items(),("release_id",PIN["release_id"])],[*PIN.items(),("start_date",str(END))]):
            self.assertFalse(focus.permits(URL,QueryParams(bad)))
            self.assertIn(self.client.get(URL,params=bad).status_code,(403,422))
        for bad in (dict(start_date="20261221"),dict(end_date="2026-02-31"),
                    dict(start_date=str(END-timedelta(days=366))),dict(end_date=str(START-sample.DAY))):
            self.assertEqual(self.client.get(URL,params=dict(PIN,**bad)).status_code,422)
        self.assertEqual(self.client.post(URL,params=PIN).status_code,405)
        self.enabled.return_value=False
        self.assertEqual(self.client.get(URL,params=PIN).status_code,403)
        self.read.assert_not_called()
        self.conn.assert_not_called()

    def test_raw_daily_percent_honors_tie_zero_and_unknown(self):
        self.read.return_value=[source(START,clicks=0,ad_cvr=None,volume_cvr=D("1.2504"))]
        reply=self.client.get(URL,params=dict(PIN,end_date=str(START)))
        self.assertEqual(reply.status_code,200,reply.text)
        self.assertEqual(reply.headers["cache-control"],"no-store")
        self.assertIn("REPEATABLE READ READ ONLY",self.db.execute.call_args.args[0])
        self.read.assert_called_once_with(self.db,self.ctx,START,START,CHILD)
        body=reply.json()
        self.assertEqual(body["basis"],"source")
        self.assertEqual(body["days"][0]["values"],body["summary"])
        self.assertEqual(body["days"][0]["source"],"mcp")
        self.assertEqual(body["summary"]["cvr"],"3.1200")
        self.assertEqual(body["summary"]["volume_cvr"],"125.0400")
        self.assertIsNone(body["summary"]["ad_cvr"])
        self.assertNotIn("unit_session_percentage",reply.text)
        self.assertNotRegex(reply.text,"batch_id|private|raw_payload|request_id|profile_id")

    def test_totals_not_average_or_partial_and_exact_large_counts(self):
        count=2**54
        self.read.return_value=[source(START,ad_cvr=None,page_views=None,sessions=count,sessions_mobile=1,
                                     sessions_total=count+1),source(END,ad_order_quantity=1,clicks=1,
                                                                  order_items=0,ad_cvr=D(1))]
        response=self.client.get(URL,params=PIN)
        self.assertEqual(response.status_code,200,response.text)
        body=response.json()
        self.assertEqual(body["basis"],"ratio_of_sums")
        self.assertEqual(body["summary"]["sessions_total"],str(count+33))
        self.assertIsNone(body["summary"]["page_views"])
        self.assertEqual(body["summary"]["page_views_total"],"88")
        self.assertEqual(body["summary"]["ad_cvr"],"50.00")
        self.assertEqual(body["summary"]["cvr"],"0.00")
        a,b=source(START),source(END,order_items=1,ad_cvr=None,clicks=0)
        a["values"]["clicks"]=0
        self.read.return_value=[a,b]
        totals=self.client.get(URL,params=PIN).json()["summary"]
        self.assertIsNone(totals["ad_cvr"])
        self.assertEqual(totals["cvr"],"3.13")
        self.read.return_value=[source(START,order_items=None),source(END)]
        self.assertIsNone(self.client.get(URL,params=PIN).json()["summary"]["cvr"])

    def test_broken_day_field_or_clock_never_leaks_partial_summary(self):
        for bad in (source(END),dict(source(START),source="other"),
                    dict(source(START),received_at=sample.PUB+timedelta(microseconds=1)),
                    dict(source(START),received_at=sample.PUB-sample.DAY),
                    source(START,clicks=-1),source(START,order_items=1.0),source(START,sessions=True),
                    source(START,volume=D("1.2")),source(START,clicks=2**63),source(START,cvr=D("NaN")),
                    source(START,sessions=0),source(START,page_views_total=1),source(START,private="private")):
            self.read.return_value=[bad,source(END)]
            result=self.client.get(URL,params=PIN)
            self.assertEqual(result.status_code,503)
            self.assertNotRegex(result.text,"private|summary")
        self.read.return_value=[source(START)]
        self.assertEqual(self.client.get(URL,params=PIN).status_code,503)
        self.read.side_effect=InvalidEvidence("wrong_batch")
        self.assertEqual(self.client.get(URL,params=PIN).status_code,503)

    def test_pinned_release_and_bad_store(self):
        self.assertEqual(self.client.get(URL,params=dict(PIN,end_date=str(END+sample.DAY))).status_code,409)
        self.bound.return_value=(sample.SHOP,sample.SID+1,"21")
        self.assertEqual(self.client.get(URL,params=PIN).status_code,503)
        self.head.side_effect=InvalidEvidence("focus_release_unavailable")
        self.assertEqual(self.client.get(URL,params=PIN).status_code,409)
        self.head.side_effect=InvalidEvidence("store_not_authorized")
        self.assertEqual(self.client.get(URL,params=PIN).status_code,403)
        self.read.assert_not_called()
