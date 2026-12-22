"""Operator-only read path for scoped, disjoint annual source inventories."""
from datetime import date,timedelta
from unittest import TestCase
from unittest.mock import MagicMock,patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.errors import InsufficientPrivilege,QueryCanceled
import v6_annual_coverage as routes
import v6_annual_evidence as e
from v6_metrics import InvalidEvidence,bounds
from v6_release import product_scope

END=date(2026,12,14)
D=timedelta(days=1)
START=END-364*D
CTX=dict(store_id="GOTONOVO-US",sid=27,stage="preview",first=START,last=END,release_id=557,
         closed_through=END,published=bounds(END)[1]+D,scope_id=product_scope(27))
SCOPE=(CTX["store_id"],27,"101")
NOW=CTX["published"]+D


class Supplemental(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.return_value.fetchone.return_value=(NOW,True)
        self.scope=self.enterContext(patch.object(e,"bound",return_value=SCOPE))
        self.dates=[END-i*D for i in range(365)]

    def test_only_selected_section_with_no_business_rows_or_identifiers(self):
        for section,src,n in (("reports","v6_annual_native",28),("settings","v6_annual_settings",14)):
            rows=[dict(day=d,state="missing",secret="hidden") for d in self.dates]
            feeds=[dict(key="sp_"+str(i),label="SP 日报",endpoint_id=i,channel="SP",days=rows,extra="hidden") for i in range(1,n+1)]
            with patch(src+".calendar",return_value=dict(day_count=365,feeds=feeds)) as view:
                report=e.evidence(self.db,CTX,section)
                view.assert_called_once_with(self.db,CTX,SCOPE,START,END,NOW)
                self.assertEqual(report["first"],START)
                self.assertEqual(report["last"],END)
                self.assertEqual(report["section"],section)
                self.assertEqual(len(report["feeds"]),n)
                self.assertNotIn("hidden",str(report))
                self.assertNotIn("sid",report)
                feeds[0]["days"][3]["state"]="unknown"
                with self.assertRaises(InvalidEvidence):
                    e.evidence(self.db,CTX,section)

    def test_wrong_snapshot_scope_stage_duplicate_day_or_feed_is_rejected(self):
        for ctx in (dict(CTX,stage="verified"),dict(CTX,sid=28),dict(CTX,scope_id="wrong"),
                    dict(CTX,store_id="other"),dict(CTX,published=NOW+D)):
            with self.assertRaises(InvalidEvidence):
                e.evidence(self.db,ctx,"reports")
        self.db.execute.return_value.fetchone.return_value=(NOW,False)
        with self.assertRaises(InvalidEvidence):
            e.evidence(self.db,CTX,"timing")
        good=dict(key="sp_1",channel="SP",endpoint_id=1,label="SP 日志",days=[dict(day=END,state="empty")])
        for changes in (dict(channel="SB"),dict(endpoint_id=7),dict(key="sp_1_bad"),dict(days=[]),
                        dict(days=[dict(day=END-D,state="empty")])):
            with self.assertRaises(InvalidEvidence):
                e._project([dict(good,**changes)],[END])
        with self.assertRaises(InvalidEvidence):
            e._project([good,good],[END])

    def test_missing_access_is_not_a_stockout_or_a_verified_day(self):
        dates=[END,END-D,END-2*D]
        ctx=dict(CTX,first=END-D)
        self.db.execute.return_value.fetchone.return_value=(False,)
        self.assertEqual([r["state"] for r in e._stock(self.db,ctx,dates)],["unavailable","unavailable","outside"])
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.db.execute.return_value.__iter__.return_value=[(END,4,True),(END-D,2,False)]
        self.assertEqual([r["state"] for r in e._stock(self.db,ctx,dates)],["partial","conflict","outside"])
        self.db.execute.side_effect=InsufficientPrivilege()
        self.assertEqual(e._stock(self.db,ctx,dates)[0]["state"],"unavailable")

    def test_timing_distinguishes_dst_absence_partial_and_error(self):
        dates=[date(2026,11,1),date(2026,3,8),END]
        data=[dict(day=d,expected_hours=n,verified_hours=v,missing_hours=n-v)
              for d,n,v in zip(dates,[25,23,24],[25,21,0])]
        with patch("v6_timing_calendar.calendar",return_value={"days":data}) as seen:
            entries=e._hours(self.db,CTX,SCOPE,dates,NOW)
            self.assertEqual([r['state'] for r in entries],["captured","partial","missing"])
            data[0]["expected_hours"]=24
            with self.assertRaises(InvalidEvidence):
                e._hours(self.db,CTX,SCOPE,dates,NOW)
            seen.side_effect=QueryCanceled()
            for r in e._hours(self.db,CTX,SCOPE,dates,NOW):
                self.assertEqual(r["state"],"unavailable")
                self.assertIsNone(r["verified_hours"])
                self.assertIsNone(r["missing_hours"])

    def test_route_validates_parameters_before_any_read(self):
        app=FastAPI()
        app.include_router(routes.router)
        client=TestClient(app)
        uri="/api/v2/audit/annual-evidence?store_id=GOTONOVO-US&release_id=557&section=timing"
        with patch.object(routes,"connect") as connect,patch.object(routes,"current",return_value=CTX),\
             patch.object(e,"evidence",return_value={"demo":True}):
            for bad in (uri+"&store_id=other",uri+"&profile=1",uri.replace("557","0557"),uri.replace("timing","bad")):
                self.assertEqual(client.get(bad).status_code,422)
            self.assertEqual(client.get(uri.replace("GOTONOVO-US","other")).status_code,403)
            connect.assert_not_called()
            db=connect.return_value.__enter__.return_value
            db.info.dbname=routes.DATABASE
            response=client.get(uri)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["cache-control"],"no-store")
            self.assertIn("READ ONLY",db.execute.call_args_list[0].args[0])
