"""Offline checks for the three-day read-only PC receipt summary."""
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

import v6_focus_receipts as receipts
from v6_ad_routes import Batch
from v6_metrics import PT, InvalidEvidence


class ReceiptCalendar(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        app=FastAPI()
        app.include_router(receipts.router)
        self.client=self.stack.enter_context(TestClient(app))
        self.store="GOTONOVO-US"
        self.pub=datetime(2026,12,22,0,27,1,tzinfo=PT)
        self.last=self.pub.date()
        self.pin=receipts.focus.MIN_RELEASE+8
        self.args=dict(store_id=self.store,release_id=str(self.pin))
        self.ctx=dict(store_id=self.store,release_kind="focus",sid=7,stage="preview",
                      first=self.last-365*receipts.DAY,last=self.last,closed_through=self.last-receipts.DAY,
                      scope_id=receipts.focus.data_scope(7),intraday=True,published=self.pub,
                      release_id=self.pin,product_received_at=self.pub-timedelta(minutes=1))
        self.db=MagicMock()
        self.db.info.dbname=receipts.DATABASE
        self.db.execute.return_value.fetchone.return_value=(self.pub+90*receipts.DAY,)
        self.days=[self.last-n*receipts.DAY for n in (2,1,0)]
        self.facts=[(d,"hidden_batch",self.ctx["product_received_at"],None,
                    "lingxing_mcp" if i==0 else "lingxing_openapi","hidden_endpoint",7,"USD",
                    "checked",self.pub,d,d,True,28,28) for i,d in enumerate(self.days)]
        self.batches={}
        for day in self.days:
            for _,ep in receipts._FEEDS:
                for part in receipts.VARIANTS[ep]:
                    at=self.pub-timedelta(minutes=16)
                    self.batches[day,ep,part]=Batch(day,ep,part,state="captured",batch_id="hidden_bid",
                        scope_id="hidden_scope",source="response",first_received_at=at,received_at=at,
                        rows=4200,reason="intraday_as_of_release" if day==self.last else None)
        def mock(obj,name,value):
            return self.stack.enter_context(patch.object(obj,name,return_value=value))
        mock(receipts.focus,"active",True)
        self.enabled=mock(receipts.focus,"independent",True)
        self.connect=mock(receipts,"connect",nullcontext(self.db))
        self.current=mock(receipts,"current",self.ctx)
        self.bound=mock(receipts,"bound",(self.store,7,"87654"))
        self.verify=mock(receipts,"_verify_dates",self.facts)
        self.select=mock(receipts,"select_batches",self.batches)

    def get(self):
        return self.client.get(receipts._PATH,params=self.args)

    def test_pins_both_reports_and_never_exposes_profile_or_account_rows(self):
        prev,day,now=self.days
        for key,changes in [
            ((day,receipts.QUERY,"target"),dict(state="empty",rows=0)),
            ((prev,receipts.PRODUCT,""),dict(state="intraday_only",reason="post_close_recapture_required",
                                             first_received_at=self.pub-2*receipts.DAY)),
        ]:
            self.batches[key]=replace(self.batches[key],**changes)
        self.batches[now,receipts.PLACEMENT,""]=Batch(now,receipts.PLACEMENT,"")
        response=self.get()
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.headers["cache-control"],"no-store")
        data=response.json()
        self.assertEqual(data["release_id"],self.pin)
        self.assertEqual(data["timezone"],"America/Los_Angeles")
        self.assertEqual([d["day"] for d in data["days"]],list(map(str,reversed(self.days))))
        self.assertEqual([d["intraday"] for d in data["days"]],[True,False,False])
        self.assertEqual([d["product"]["source"] for d in data["days"]],["openapi","openapi","mcp"])
        self.assertEqual(sum(len(items) for d in data["days"] for items in d["feeds"].values()),33)
        self.assertEqual(data["days"][0]["feeds"]["placements"][0]["status"],"missing")
        self.assertEqual(data["days"][1]["feeds"]["terms"][1]["status"],"empty")
        self.assertEqual(data["days"][2]["feeds"]["promotion"][0]["status"],"needs_close")
        self.assertNotRegex(response.text,r"hidden_|87654|4200|batch_id|profile_id|scope_id|asin")
        self.current.assert_called_once_with(self.db,self.store,release_id=self.pin)
        self.verify.assert_called_once_with(self.db,self.ctx,prev,now)
        self.select.assert_called_once_with(self.db,self.ctx,prev,now,"87654",[ep for _,ep in receipts._FEEDS])
        self.assertIn("REPEATABLE READ READ ONLY",self.db.execute.call_args_list[0].args[0])

    def test_only_the_two_public_parameters_and_one_authorized_lane(self):
        def permits(params):
            return receipts.focus.permits(receipts._PATH,QueryParams(params))
        self.assertTrue(permits(self.args))
        for params in ({"store_id":self.store},dict(self.args,child_asin="x"),dict(self.args,store_id="other"),
                       dict(self.args,release_id="0"+str(self.pin)),dict(self.args,release_id="7"),
                       [*self.args.items(),("store_id",self.store)],[*self.args.items(),("release_id",str(self.pin))]):
            self.assertFalse(permits(params))
            self.assertIn(self.client.get(receipts._PATH,params=params).status_code,(403,422))
        self.enabled.return_value=False
        self.assertFalse(permits(self.args))
        self.assertEqual(self.get().status_code,403)
        self.connect.assert_not_called()

    def test_untrusted_report_does_not_relabel_or_remove_products(self):
        now=self.last
        key=now,receipts.PRODUCT,""
        ref=self.batches[key]
        for changes in (dict(day=self.days[1]),dict(source="extracted"),dict(rows=-1),dict(rows=0),
                        dict(received_at=self.pub+receipts.DAY),dict(first_received_at=self.pub-receipts.DAY),
                        dict(received_at=None),dict(state="conflict"),dict(reason=None),
                        dict(state="missing",reason="empty_profile_unproven",rows=0),
                        dict(state="intraday_only",source="extracted",reason="post_close_recapture_required")):
            self.batches[key]=replace(ref,**changes)
            self.assertEqual(receipts._status(self.batches[key],key,self.ctx)["status"],"unverified")
        self.select.side_effect=receipts.DatabaseError("hidden_sql")
        reply=self.get()
        self.assertEqual(reply.status_code,200)
        self.assertNotIn("hidden_sql",reply.text)
        for d in reply.json()["days"]:
            self.assertEqual(d["product"]["rows"],28)
            self.assertTrue(all(v["status"]=="unverified" and v["received_at"] is None
                                for group in d["feeds"].values() for v in group))

    def test_missing_day_wrong_database_or_scope_and_future_version_fail_closed(self):
        self.db.info.dbname="other"
        self.assertEqual(self.get().status_code,503)
        self.current.assert_not_called()
        self.db.info.dbname=receipts.DATABASE
        self.bound.return_value=(self.store,99,"87654")
        self.assertEqual(self.get().status_code,503)
        self.bound.return_value=(self.store,7,"87654")
        self.current.return_value=dict(self.ctx,release_id=self.pin+1)
        self.assertEqual(self.get().status_code,409)
        self.current.return_value=self.ctx
        self.db.execute.return_value.fetchone.return_value=(self.pub-receipts.DAY,)
        self.assertEqual(self.get().status_code,503)
        self.db.execute.return_value.fetchone.return_value=(self.pub,)
        self.verify.return_value=self.facts[1:]
        self.assertEqual(self.get().status_code,503)
        self.current.side_effect=InvalidEvidence("store_not_authorized")
        self.assertEqual(self.get().status_code,403)
        self.current.side_effect=InvalidEvidence("internal_secret")
        reply=self.get()
        self.assertEqual(reply.status_code,503)
        self.assertNotIn("internal_secret",reply.text)
