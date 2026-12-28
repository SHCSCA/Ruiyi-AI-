"""Offline W2 bindings, sparse log days and the SP collection date contract."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

import test_v6_focus_settings as settings_fixture
import test_v6_roster_paused as roster_fixture
import test_v6_sp_log_rejection as rejection
import v6_campaigns as campaigns
import v6_focus as focus
import v6_focus_api_ads as collector
import v6_focus_settings as settings
import v6_focus_timing as timing
import v6_sp_log_rejection as reasons
import v6_timing_budget_log as service
import v6_timing_strategy as strategy
from v6_metrics import PT, InvalidEvidence
from v6_release import manifest_hash
from v6_store import digest


PATH = "/api/v2/ads/timing-strategy"
STEP = timedelta(days=1)
DAY, CID, SCOPE = roster_fixture.DAY, roster_fixture.CID, roster_fixture.SCOPE


class Strategy(TestCase):
    def setUp(self):
        case = self.case = roster_fixture.PausedRoster()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.fields = case.add()
        self.fields.update(daily_budget=None, budget="1.00")
        self.ctx = case.ctx
        self.dates = [DAY - i*STEP for i in range(16)]
        totals = {d: digest(str(d)) for d in self.dates}
        self.ctx.update(first=min(totals), batches=totals,
                        manifest_sha256=manifest_hash("preview", SCOPE[0], self.ctx["scope_id"], totals))
        self.enterContext(patch.object(service, "bound", return_value=SCOPE))
        self.enterContext(patch.object(service, "current", return_value=self.ctx))
        self.conn = self.enterContext(patch.object(service, "connect", return_value=nullcontext(case.db)))
        self.events = self.enterContext(patch.object(service.ledger, "read", side_effect=self.logs))
        self.active = self.enterContext(patch.object(strategy.directory, "_active", side_effect=self.proof))
        self.candidates = self.enterContext(patch.object(strategy, "_candidate_days", return_value=self.dates))
        self.key = case.case.bindings()[CID]["template_key"]
        original = case.db.execute.side_effect
        case.db.execute.side_effect = lambda sql, args=None: (
            None if sql.startswith("SET TRANSACTION") else original(sql,args))
        self.params = dict(store_id=SCOPE[0], release_id=str(self.ctx["release_id"]), observed_day=str(DAY),
                           template_key=self.key, campaign_id=CID)
        app = FastAPI()
        app.include_router(service.router)
        self.client = self.enterContext(TestClient(app))

    def proof(self, db, ctx, q, ids):
        self.assertEqual(ids,{CID})
        self.assertIn(q.parent_asin,focus.PARENTS)
        return {CID:{d for d in self.dates if q.start_date<=d<=q.end_date and d!=self.dates[2]}}

    def logs(self, db, ctx, scope, cid, dates, *, include_states):
        self.assertEqual((cid, scope), (CID,SCOPE))
        self.assertNotIn(self.dates[2], dates)
        self.assertLessEqual(len(dates), 7)
        values = {}
        for d in dates:
            pos = self.dates.index(d)
            if pos == 3:
                values[d] = service.ledger._blank("ambiguous")
                continue
            origin = "manual" if pos == 1 else "schedule"
            change = pos != 4
            events = [dict(origin=origin,at=f"{d}T06:0{4+pos%2}:16-08:00",before="1.00",
                           after="20" if change else "1",changed=change)]
            received = f"{d+STEP}T01:30:00-08:00" if pos else f"{d}T07:00:00-08:00"
            values[d] = dict(status="received", received_at=received, events=events)
        return values

    def test_single_binding_and_latest_seven_verified_log_days(self):
        self.assertTrue(focus.permits(PATH,QueryParams(self.params)))
        reply = self.client.get(PATH,params=self.params)
        self.assertEqual(reply.status_code,200,reply.text)
        d = reply.json()
        self.assertEqual((d["campaign_status"], d["daily_budget"]), ("PAUSED","1.00"))
        self.assertEqual(set(d["applied_template"]), set(timing.TEMPLATE_FIELDS))
        self.assertEqual(d["applied_template"]["base_budget"], "5.00")
        self.assertEqual([r["day"] for r in d["days"]],[str(self.dates[i]) for i in (0,5,6,7,8,9,10)])
        self.assertEqual(d["patterns"],[dict(earliest="06:04",latest="06:05",before="1.00",after="20",
                                            days=7,count=7)])
        for key in ("uuid", "profile_id", "callback", "limits", "schedule", "periods", "raw_payload"):
            self.assertNotIn(key,reply.text)
        self.assertEqual(self.events.call_count,2)

    def test_no_change_does_not_create_schedule_or_substitute_template_budget(self):
        self.fields.update(daily_budget="",budget=None)
        self.candidates.return_value=[]
        d=self.client.get(PATH,params=self.params).json()
        self.assertIsNone(d["daily_budget"])
        self.assertEqual((d["status"],d["patterns"],d["days"]),("no_verified_changes",[],[]))
        self.fields["templates"][0]["base_budget"]=None
        self.assertEqual(self.client.get(PATH,params=self.params).status_code,403)
        self.active.assert_not_called()

    def test_invalid_or_conflicting_binding_never_reads_any_log(self):
        self.assertEqual(self.client.get(PATH,params=[*self.params.items(),("campaign_id",CID)]).status_code,422)
        self.assertEqual(self.client.get(PATH,params=dict(self.params,store_id="other")).status_code,403)
        self.assertEqual(self.client.get(PATH,params=dict(self.params,observed_day="20261215")).status_code,422)
        self.conn.assert_not_called()
        for change in (dict(template_key=digest("unrelated")),dict(campaign_id="99")):
            self.assertEqual(self.client.get(PATH,params=dict(self.params,**change)).status_code,403)
        self.candidates.assert_not_called()
        self.events.assert_not_called()

    def test_explicit_openapi_daily_budget_and_same_row_fallback(self):
        row = settings_fixture.row(bidding={}, timing_base_value="900", base_budget="900")
        for value, backup, expected in ((None,"4.00","4.00"),("",0,"0"),("0.00","6","0.00"),(None,None,None)):
            data = dict(row,daily_budget=value,budget=backup)
            self.assertEqual(settings._project(48,data,settings_fixture.STAMP,SCOPE[2])["daily_budget"],expected)
            result=campaigns._budget(48,data)
            self.assertEqual(result["daily_amount"],None if expected is None else Decimal(expected))


class LogClock(TestCase):
    def test_seven_request_types_on_both_sides_of_pacific_midnight_and_each_early_hour(self):
        store,sid,profile = SCOPE
        seen=set()
        for hour in (23,*range(9)):
            day = DAY-STEP if hour==23 else DAY
            pt = datetime(day.year,day.month,day.day,hour,6,45,tzinfo=PT)
            now = pt.astimezone(timezone.utc)
            jobs = list(collector._jobs(1,sid,profile,day))
            self.assertEqual({j.operate_type for j in jobs},collector.live.LOG_TYPES)
            self.assertEqual(len(jobs), 7)
            for job in jobs:
                self.assertEqual(job.request(1000,1,0,None),dict(sid=sid,operate_type=job.operate_type,
                    log_source="all",sponsored_type="sp",offset=0,length=1000,start_date=str(day),end_date=str(day)))
                task=collector._task(store,job,now,0)
                self.assertEqual(task.slot.astimezone(PT).date(),day)
                self.assertNotIn(task.task_key,seen)
                seen.add(task.task_key)
        with self.assertRaises(InvalidEvidence):
            collector._task(store,jobs[0],now.replace(tzinfo=None),0)
        with self.assertRaises(InvalidEvidence):
            collector._task(store,jobs[0],now+STEP,0)

    def test_all_shards_separate_empty_rejected_and_recovered_receipts(self):
        now = rejection.CLOCK
        parts = {}
        rows = []
        for i, job in enumerate(collector._jobs(1,rejection.SID,rejection.PROFILE,rejection.DAY)):
            task=collector._task(rejection.SHOP,job,now,0)
            key=(rejection.DAY,job.operate_type)
            parts[key]=dict(status="empty",received_at=now+timedelta(minutes=1))
            if i<6:
                rows.append((*key,task.scope_id,task.task_key,task.slot,now,now,1,102,"parameter","message"))
            if i in (0,1):
                parts[key].update(status="missing",received_at=None)
            if i==2:
                parts[key].update(status="captured")
            if i==3:
                parts[key].update(received_at=now-timedelta(minutes=1))
        db=MagicMock()
        db.info.dbname="ruiyi"
        db.execute.return_value.fetchone.return_value=(True,)
        db.execute.return_value.fetchall.return_value=rows
        reasons.attach(db,rejection.Q,rejection.PROFILE,parts,include_recovery=True)
        reasons.describe(parts)
        self.assertEqual([v["receipt_state"] for v in parts.values()],[
            "temporary_rejection","temporary_rejection","recovered_after_rejection","normal_empty",
            "recovered_after_rejection","recovered_after_rejection","normal_empty"])
        self.assertEqual(list(parts.values())[3]["refresh_state"],"temporary_rejection")
        reasons.attach(db,rejection.Q,"99",parts,include_recovery=True)
        reasons.describe(parts)
        self.assertNotIn("receipt_state",list(parts.values())[0])
        self.assertNotIn("refresh_state",list(parts.values())[3])
