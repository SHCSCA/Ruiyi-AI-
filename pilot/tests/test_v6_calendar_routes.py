"""Offline publication and read-only endpoint boundaries for the focus calendar."""
from contextlib import nullcontext
from datetime import datetime,timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock,patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

import v6_focus_calendar as calendar
import v6_focus as focus
from v6_metrics import PT,InvalidEvidence
from v6_release import manifest_hash
from v6_store import digest


PATH="/api/v2/sync/reviews"
PUB=datetime(2026,12,22,18,34,59,tzinfo=PT)
END=PUB.date()
DAY=timedelta(days=1)
SID=7
SHOP="GOTONOVO-US"
VERSION=focus.MIN_RELEASE+9
ARGS=dict(store_id=SHOP,release_id=str(VERSION))


class CalendarAPI(TestCase):
    def setUp(self):
        app=FastAPI()
        app.include_router(calendar.router)
        self.client=self.enterContext(TestClient(app))
        self.db=MagicMock()
        self.db.info.dbname="ruiyi"
        self.db.execute.return_value.fetchall.return_value=[]
        steps={END-DAY*n:digest(str(n)) for n in range(371)}
        scope=focus.data_scope(SID)
        self.ctx=dict(store_id=SHOP,sid=SID,scope_id=scope,stage="preview",release_id=VERSION,
                      release_kind="focus",first=min(steps),last=END,batches=steps,published=PUB,
                      manifest_sha256=manifest_hash("preview",SHOP,scope,steps))
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enabled=self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(calendar,"bound",return_value=(SHOP,SID,"77")))
        self.head=self.enterContext(patch.object(calendar,"current",return_value=self.ctx))
        self.conn=self.enterContext(patch.object(calendar,"connect",return_value=nullcontext(self.db)))

    def test_only_the_canonical_pin_and_review_day_reach_the_read_transaction(self):
        for params in ([*ARGS.items(),("store_id",SHOP)],dict(ARGS,child_asin=next(iter(focus.CHILDREN))),
                       dict(ARGS,release_id="02"),dict(ARGS,store_id="other"),
                       [*ARGS.items(),("run_day",str(END)),("run_day",str(END))]):
            self.assertFalse(focus.permits(PATH,QueryParams(params)))
            self.assertIn(self.client.get(PATH,params=params).status_code,(403,422))
        self.assertEqual(self.client.post(PATH,params=ARGS).status_code,405)
        self.enabled.return_value=False
        self.assertFalse(focus.permits(PATH,QueryParams(ARGS)))
        self.assertEqual(self.client.get(PATH,params=ARGS).status_code,403)
        self.conn.assert_not_called()

    def test_five_dates_are_relative_to_publication_not_client_or_server_wall_time(self):
        self.assertTrue(focus.permits(PATH,QueryParams(ARGS)))
        response=self.client.get(PATH,params=ARGS)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers["cache-control"],"no-store")
        result=response.json()
        self.assertEqual([r["day"] for r in result["items"]],["2026-12-19","2026-12-14","2026-12-07","2026-11-22","2026-10-23"])
        self.assertEqual([r["status"] for r in result["items"]],["scheduled"]*5)
        self.assertEqual(result["run_days"],[])
        self.assertTrue(all(r["net"] is None and r["checked_at"] is None for r in result["items"]))
        self.head.assert_called_once_with(self.db,SHOP,release_id=VERSION)
        self.assertIn("REPEATABLE READ READ ONLY",self.db.execute.call_args_list[0].args[0])
        self.ctx["published"]=PUB+timedelta(seconds=1)
        now=self.client.get(PATH,params=ARGS).json()
        self.assertEqual([r["status"] for r in now["items"]],["pending"]*5)
        for bad in (END+DAY,END-365*DAY):
            self.assertEqual(self.client.get(PATH,params=dict(ARGS,run_day=str(bad))).status_code,422)

    def test_bad_evidence_and_unauthorized_versions_never_return_internal_fields(self):
        for code,expected in (("store_not_authorized",403),("focus_release_unavailable",409),("internal_query",503)):
            self.head.side_effect=InvalidEvidence(code)
            reply=self.client.get(PATH,params=ARGS)
            self.assertEqual(reply.status_code,expected)
            self.assertNotIn(code,reply.text)
        self.head.side_effect=None
        self.ctx["manifest_sha256"]=digest("wrong")
        self.assertEqual(self.client.get(PATH,params=ARGS).status_code,503)

    def test_decimal_percent_and_sku_count_are_projected_without_extra_ids(self):
        for key,old,new,before,after,unit in [
            ("acos",Decimal("0.3797"),Decimal("0.3642"),"37.9700","36.4200","%"),
            ("ad_cpc",Decimal("1.001"),Decimal("1.002"),"1.001","1.002","USD"),
            ("seller_skus",["private-a"],["private-b"],"1","1","msku"),
            ("roas",None,Decimal("1.20"),None,"1.20","number")]:
            result=calendar._field(key,old,new)
            self.assertEqual((result["before"],result["after"],result["unit"]),(before,after,unit))
            self.assertNotIn("private",str(result))
