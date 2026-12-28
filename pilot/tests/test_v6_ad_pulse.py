"""Read-only scheduling, API guard, and independent PG transaction tests."""
from __future__ import annotations
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import os
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pilot_auth
import v6_ad_pulse as pulse
import v6_ad_collector as worker
from v6_metrics import PT,InvalidEvidence,bounds
from v6_store import canonical,connect,digest

AT=datetime(2026,11,1,8,15,1,tzinfo=timezone.utc)
D=AT.astimezone(PT).date()
H=timedelta(hours=1)
DAY=timedelta(days=1)
SCOPE=("GOTONOVO-US",174,"912")
R=pulse.Run(D,"hour",AT,AT+timedelta(seconds=68),AT+timedelta(seconds=73),198,5,396,3,7,None,None)
NOW=AT+timedelta(minutes=15)
S=pulse.Snapshot(NOW,NOW,None,R,R,{},frozenset())
CTX=dict(store_id=SCOPE[0],stage="preview",release_id=331,sid=SCOPE[1])
ARGS=dict(store_id=SCOPE[0],release_id=331)
STATUS="/api/v2/ads/capture-status"
REFRESH="/api/v2/ads/capture-refresh"


def observed(at,phase="hour",*,day=None,scope=SCOPE,error=None):
    """A complete synthetic campaign / budget / bid round with the real archive keys."""
    from v6_lingxing_read import CAMPAIGN,LOG,request
    day=day or at.astimezone(PT).date()
    received=at+timedelta(seconds=3)
    first=(str(at)+phase,day,phase,at,received,received+timedelta(seconds=1),1,1,2,1,3,error,None)
    records=[]
    for ordinal,(tool,total,extra) in enumerate([
            (CAMPAIGN,1,dict(ads_strategy=["TimingTactics"])),
            (LOG,2,dict(operate_type=["budget"],module_name=["TimingTactics"],campaign_id=["22"])),
            (LOG,1,dict(operate_type=["bid"]))],1):
        instant=at+timedelta(seconds=ordinal)
        stamp=instant.astimezone(timezone.utc).isoformat()
        query=request(tool,scope[2],day,day,**extra)
        filters={k:v for k,v in query.items() if k!="page"}
        sha=digest(str(ordinal))
        receipt=digest(canonical([scope[0],"lingxing-mcp",tool,sha,dict(query=query,at=stamp)]))
        key=digest(canonical([*scope,tool,filters,[[stamp,sha]]]))
        records.append((*first,ordinal,key,tool,filters,total,1,instant,instant,1,total,
                        receipt,instant,sha,stamp,True))
    return records


class Coverage(unittest.TestCase):
    def coverage(self,now,*runs):
        from v6_data_routes import public
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[r for run in runs for r in run]
        result=public(pulse._hour_coverage(db,SCOPE,now))
        day=now.astimezone(PT).date()
        db.execute.assert_called_once_with(pulse._HOUR_PAGES,(*SCOPE,day-2*DAY,day,
                                           bounds(day-2*DAY)[0],pulse._hour(now),now))
        self.assertEqual([r["day"] for r in result],[str(day-n*DAY) for n in range(3)])
        for row in result:
            missing=sum((datetime.fromisoformat(r["end"])-datetime.fromisoformat(r["start"]))//H
                        for r in row["missing"])
            self.assertEqual(row["expected"],row["covered"]+missing)
        return result

    def test_online_after_pause_does_not_backfill_missing_hours(self):
        start=datetime(2026,12,15,8,tzinfo=timezone.utc)
        now=start+16*H+timedelta(minutes=57)
        runs=[observed(start),observed(start+H,"refresh"),observed(start+H+timedelta(minutes=22)),
              observed(start+2*H+timedelta(minutes=10)),observed(start+16*H+timedelta(minutes=55))]
        first,prev,oldest=self.coverage(now,*runs)
        gap=[dict(start="2026-12-15T03:00:00-08:00",end="2026-12-15T16:00:00-08:00")]
        self.assertEqual(first,dict(day="2026-12-15",expected=16,covered=3,missing=gap))
        self.assertEqual(self.coverage(start+17*H,*runs)[0],
                         dict(day="2026-12-15",expected=17,covered=4,missing=gap))
        self.assertEqual((prev["expected"],prev["covered"],oldest["expected"]),(24,0,24))

    def test_finished_utc_hours_on_both_pacific_dst_transitions(self):
        for day,expected,start,end in (
                ("2026-03-08",23,"01:00:00-08:00","03:00:00-07:00"),
                ("2026-11-01",25,"01:00:00-07:00","01:00:00-08:00")):
            lo,hi=bounds(datetime.fromisoformat(day).date())
            runs=[observed(lo+i*H) for i in range(expected) if i!=1]
            today,prior,_=self.coverage(hi,*runs)
            self.assertEqual((today["expected"],today["covered"],today["missing"]),(0,0,[]))
            self.assertEqual(prior,dict(day=day,expected=expected,covered=expected-1,
                                         missing=[dict(start=day+"T"+start,end=day+"T"+end)]))
            self.assertEqual(self.coverage(hi,*runs,observed(lo+H))[1]["covered"],expected)
        now=AT+H
        folded=self.coverage(now,observed(AT),observed(AT+H))[0]
        self.assertEqual((folded["expected"],folded["covered"]),(2,1))

    def test_close_failed_late_wrong_scope_and_broken_receipts_leave_gaps(self):
        lo=datetime(2026,12,15,8,tzinfo=timezone.utc)
        rows=[observed(lo,"close"),observed(lo+H,error="network"),observed(lo+2*H,day=lo.date()-DAY),
              observed(lo+3*H,scope=(SCOPE[0],SCOPE[1],"777")),
              observed(lo+4*H)[:-1],observed(lo+5*H,"refresh")]
        for hour,(column,value) in enumerate(((-1,False),(-3,"0"*64),(-5,"1"*64),
                                               (-2,"wrong"),(14,"2"*64),(21,2)),6):
            lines=observed(lo+hour*H)
            changed=list(lines[1])
            changed[column]=value
            lines[1]=tuple(changed)
            rows.append(lines)
        rows.append(observed(lo+13*H-timedelta(seconds=1)))  # not yet committed
        row=self.coverage(lo+13*H,*rows)[0]
        self.assertEqual(row["covered"],1)
        self.assertEqual(row["missing"],[
            dict(start="2026-12-15T00:00:00-08:00",end="2026-12-15T05:00:00-08:00"),
            dict(start="2026-12-15T06:00:00-08:00",end="2026-12-15T13:00:00-08:00")])


class Schedule(unittest.TestCase):
    def test_fold_and_gap(self):
        self.assertIsNone(S.next_job())
        self.assertEqual((AT+H).astimezone(PT).hour,AT.astimezone(PT).hour)
        self.assertEqual(replace(S,now=NOW+H).next_job(),(D,"hour"))
        spring=datetime(2026,3,8,9,15,tzinfo=timezone.utc)
        self.assertEqual((spring+H).astimezone(PT).hour,3)
        r=replace(R,day=spring.astimezone(PT).date(),started=spring,received=spring,finished=spring)
        self.assertEqual(replace(S,success=r,now=spring+H).next_job(),(r.day,"hour"))

    def test_interactive_coalesces_and_does_not_run_when_stale(self):
        self.assertEqual(S.submission(),"queued")
        self.assertFalse(S.public(False)["may_refresh"])
        self.assertTrue(S.public(True)["may_refresh"])
        p=replace(S,requested=S.now)
        self.assertEqual(p.submission(),"coalesced")
        self.assertEqual(p.next_job(),(D,"refresh"))
        self.assertEqual(p.public(True)["status"],"pending")
        done=replace(S,requested=R.started)
        self.assertFalse(done.pending)
        off=replace(S,heartbeat=NOW-H)
        self.assertEqual(off.public(True)["status"],"stale")
        self.assertEqual(off.submission(),"cooldown")
        self.assertEqual(replace(S,now=R.finished,heartbeat=R.finished).submission(),"cooldown")

    def test_rollover_and_catchup_respect_evidence(self):
        self.assertEqual(S.public(False)["yesterday"]["status"],"no_roster")
        roster=frozenset([D-DAY,D-2*DAY,D-3*DAY,D-7*DAY,D-8*DAY])
        s=replace(S,roster=roster)
        self.assertEqual(s.next_job(),(D-DAY,'close'))
        s=replace(s,closed={D-DAY:replace(R,day=D-DAY,phase="close")})
        self.assertEqual(s.next_job(),(D-2*DAY,'close'))
        self.assertEqual(s.public(True)["yesterday"]["status"],"checked")
        s=replace(s,closed={**s.closed,D-2*DAY:replace(R,day=D-2*DAY,phase="close")})
        self.assertIsNone(s.next_job())
        s=replace(s,now=NOW+DAY,heartbeat=NOW+DAY,requested=NOW)
        self.assertFalse(s.pending)
        self.assertEqual(s.next_job(),(D+DAY,'hour'))

    def test_failure_cooldown_and_missing_ack_do_not_erase_success(self):
        error=replace(R,received=None,error="network",retry=NOW+H)
        s=replace(S,last=error,requested=NOW,roster=frozenset({D-DAY}))
        self.assertIsNone(s.next_job())
        obj=s.public(True)
        self.assertEqual(obj['status'],'failed')
        self.assertEqual(obj['last_success'],R.public())
        self.assertEqual(obj['last_error']['reason'],'network')
        self.assertEqual(replace(s,now=NOW+H).next_job(),(D,'hour'))
        for value,code in [('mcp_query_rejected','provider'),('mcp_rate_limited','provider'),('invalid_report_date','clock'),
                           ('report_total_changed','changed'),('missing_timing_roster','no_roster'),
                           ('private backend error','verification')]:
            self.assertEqual(worker.category(InvalidEvidence(value)),code)
        self.assertNotIn("sensitive",worker.category(RuntimeError("sensitive")))
        reason=worker.category(InvalidEvidence("mcp_rate_limited"))
        self.assertEqual(worker.delay(reason),H)
        self.assertIsNone(replace(s,last=replace(error,error=reason)).next_job())

    def test_invalid_batch_cannot_report_ready(self):
        fake=MagicMock()
        fake.execute.return_value.fetchone.side_effect=[(NOW,),(NOW,None,[])]
        fake.execute.return_value.fetchall.return_value=[
            (D,'hour',AT,AT,NOW,198,5,396,3,7,None,None,6,7,AT,True)]
        with self.assertRaisesRegex(InvalidEvidence,'unverified_timing_members'):
            pulse.snapshot(fake,SCOPE)


class API(unittest.TestCase):
    def setUp(self):
        api=FastAPI()
        api.include_router(pulse.router)
        self.role="viewer"
        @api.middleware("http")
        async def account(request,handler):
            request.state.principal=SimpleNamespace(role=self.role)
            return await handler(request)
        self.client=TestClient(api)
        self.conn=self.enterContext(patch.object(pulse,'connect'))
        self.enterContext(patch.object(pulse,'current',return_value=CTX))
        self.enterContext(patch.object(pulse,'installed',return_value=True))
        self.enterContext(patch.object(pulse,'bound',return_value=SCOPE))
        self.read=self.enterContext(patch.object(pulse,'snapshot',return_value=S))
        self.send=self.enterContext(patch.object(pulse,'submit',return_value=(replace(S,requested=NOW),'queued')))

    def test_get_only_and_manual_role(self):
        r=self.client.get(STATUS,params=ARGS)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers['cache-control'],'no-store')
        self.assertFalse(r.json()['may_refresh'])
        self.assertEqual(r.json()['last_success']['timing_budget_events'],396)
        self.assertNotIn("profile_id",r.text)
        self.send.assert_not_called()
        queries=self.conn.return_value.__enter__.return_value.execute.call_args_list
        self.assertEqual(len(queries),2)
        self.assertEqual(queries[0].args,("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY",))
        self.assertEqual(queries[1].args[1][:3],SCOPE)
        self.assertEqual(queries[1].args[1][-1],NOW)
        self.assertEqual(r.json()["hour_coverage"][0],dict(day=str(D),expected=1,covered=0,missing=[
            dict(start="2026-11-01T00:00:00-07:00",end="2026-11-01T01:00:00-07:00")]))
        self.assertNotIn("receipt_id",r.text)
        for role in ("viewer","operator"):
            self.role=role
            self.assertFalse(pilot_auth.permitted("POST",REFRESH,role))
            self.assertEqual(self.client.post(REFRESH,params=ARGS).status_code,403)
        self.send.assert_not_called()
        self.role="admin"
        with patch.object(pilot_auth.v6_auth,"requested",return_value=True):
            self.assertTrue(pilot_auth.permitted("POST",REFRESH,"admin"))
        r=self.client.post(REFRESH,params=ARGS)
        self.assertEqual(r.status_code,202)
        self.assertTrue(r.json()['pending'])
        self.assertFalse(r.json()['may_refresh'])
        self.assertNotIn("hour_coverage",r.json())
        self.assertEqual(len(queries),2)
        self.send.assert_called_once()

    def test_claims_and_payload_rejected(self):
        self.role="admin"
        for q in [dict(ARGS,profile_id="12"),dict(ARGS,force=1),dict(ARGS,release_id=["1","2"]),
                  dict(ARGS,release_id="0331")]:
            self.assertEqual(self.client.post(REFRESH,params=q).status_code,422)
        self.assertEqual(self.client.post(REFRESH,params=ARGS,json=dict(auth="ignored")).status_code,422)
        self.assertEqual(self.client.post(REFRESH,params=dict(ARGS,store_id="OT")).status_code,403)
        self.conn.assert_not_called()
        self.send.assert_not_called()


@unittest.skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"private integration cluster only")
class Ledger(unittest.TestCase):
    def test_previous_day_uses_the_actual_roster_once(self):
        from test_v6_pc_capture import Source, SCOPE as synthetic
        import v6_lingxing_read as wire
        import v6_pc_capture as pc
        from v6_lingxing_read import CAMPAIGN
        with connect(os.environ['RUIYI_V6_INTEGRATION_DSN']) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r'^(test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$')
            self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
            db.execute(Path(pulse.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
            db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",synthetic)
            pulse.install(db)
            yesterday=pulse.clock(db).astimezone(PT).date()-DAY
            source=Source()
            source.day=yesterday
            def fetch(tool,params,profile):
                body=source.fetch(tool,params,profile)[1]
                return canonical(dict(code=1,success=True,data=body)).encode(),body
            stub=SimpleNamespace(fetch=fetch)
            with patch.object(pc,'_scope',return_value=synthetic),patch.object(worker,'_scope',return_value=synthetic),patch.object(
                    pc,'Reader',return_value=stub),patch.object(wire,'bound',return_value=synthetic):
                # Two real saved campaign pages, with the second snapshot losing 51 IDs.
                for hour,size in ((1,81),(15,30)):
                    source.campaigns=size
                    stamp=pc.bounds(yesterday)[0]+timedelta(hours=hour)
                    with patch.object(wire,'datetime') as mocked:
                        mocked.now.return_value=stamp
                        wire.capture(db,stub,CAMPAIGN,yesterday,yesterday,ads_strategy=['TimingTactics'])
                source.calls=[]
                start=pulse.clock(db)
                run=worker._acquire(db,synthetic,yesterday,'close',start)
                self.assertTrue(all(t==wire.LOG for t,_ in source.calls))
                self.assertEqual(run['timing_campaigns'],81)
                self.assertEqual(run['timing_budget_events'],81)
                state=pulse.snapshot(db,synthetic)
                self.assertIsNone(state.success)
                self.assertEqual(state.public(True)['yesterday']['status'],'checked')
                self.assertEqual(state.public(True)['yesterday']['bid_events'],1)
                self.assertEqual(state.public(False)['status'],'unavailable')
                self.assertEqual(pulse._hour_coverage(db,synthetic,state.now)[1]["covered"],0)
                self.assertEqual(db.execute("select count(*) from lx_source.timing_member").fetchone(),(4,))
                # Even a caller that ignores the planner cannot double-close a PT day.
                import psycopg
                with self.assertRaises(psycopg.errors.UniqueViolation),db.transaction():
                    worker._acquire(db,synthetic,yesterday,'close',pulse.clock(db))
                self.assertEqual(db.execute("select count(*) from lx_source.ad_capture").fetchone(),(6,))

    def test_commit_and_failure_rollback(self):
        from test_v6_pc_capture import Source, SCOPE as synthetic
        import v6_lingxing_read as wire
        import v6_pc_capture as pc
        from v6_lingxing_read import CAMPAIGN
        with connect(os.environ['RUIYI_V6_INTEGRATION_DSN']) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r'^(test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$')
            self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
            db.execute(Path(pulse.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
            db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",synthetic)
            pulse.install(db)
            pulse.install(db)
            source=Source()
            source.day=pulse.clock(db).astimezone(PT).date()
            if source.day!=pulse.clock(db).astimezone(PT).date():
                self.skipTest("day changed")
            # Only replace the external response and machine-specific identity.
            def fetch(tool,params,profile):
                body=source.fetch(tool,params,profile)[1]
                return canonical(dict(code=1,success=True,data=body)).encode(),body
            with patch.object(pc,'_scope',return_value=synthetic),patch.object(worker,'_scope',return_value=synthetic),patch.object(
                    pc,'Reader',return_value=SimpleNamespace(fetch=fetch)),patch.object(wire,'bound',return_value=synthetic),patch.object(
                    worker,'installed',return_value=True):
                worker.beat(db,synthetic[0])
                self.assertEqual(pulse.submit(db,synthetic)[1],'queued')
                self.assertEqual(pulse.submit(db,synthetic)[1],'coalesced')
                job=worker.tick(db)
                if pulse.clock(db).astimezone(PT).strftime("%H:%M")>='23:58':
                    self.assertEqual(job['status'],'deferred')
                    return
                self.assertEqual(job['status'],'committed')
                state=pulse.snapshot(db,synthetic)
                self.assertEqual(state.success.campaigns,81)
                self.assertEqual(state.success.pages,5)
                self.assertFalse(state.pending)
                # Simulate the next elapsed hour. The same query must notice a
                # corrupted receipt link, without using a later ad log as cover.
                as_of=state.now+H
                def coverage():
                    return sum(r["covered"] for r in pulse._hour_coverage(db,synthetic,as_of))
                self.assertEqual(coverage(),1)
                with db.transaction(force_rollback=True):
                    db.execute("UPDATE lx_source.ad_page SET row_count=row_count+1 WHERE page_no=1")
                    self.assertEqual(coverage(),0)
                self.assertEqual(coverage(),1)
                self.assertEqual(pulse.submit(db,synthetic)[1],"cooldown")
                self.assertEqual(worker.tick(db)['status'],'idle')
                self.assertEqual(len(pc._historical_roster(db,synthetic,source.day)),81)
                self.assertEqual(db.execute("SELECT count(*) FROM lx_source.timing_member").fetchone(),(5,))
                before=db.execute("SELECT count(*) FROM lx_source.ad_capture").fetchone()
                # Simulate a pending second run. The last API call must roll back all preceding pages.
                source.bad_bid=True
                with patch.object(worker,'snapshot',return_value=replace(state,requested=state.now)):
                    self.assertEqual(worker.tick(db)['status'],'deferred')
                after=pulse.snapshot(db,synthetic)
                self.assertEqual(after.success,state.success)
                self.assertEqual(after.public(True)['status'],'failed')
                self.assertEqual(db.execute("SELECT count(*) FROM lx_source.ad_capture").fetchone(),before)
                self.assertEqual(db.execute("SELECT count(*) FROM lx_source.timing_run").fetchone(),(2,))
