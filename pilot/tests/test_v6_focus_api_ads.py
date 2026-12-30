"""A finite, synthetic preview with no network, accounts, OS jobs or credentials."""
from contextlib import contextmanager
from datetime import date,timedelta
import os
from dataclasses import replace
from unittest import TestCase
from unittest.mock import MagicMock,patch

import v6_focus_api_ads as lane
from v6_metrics import InvalidEvidence,PT,bounds
from v6_store import canonical,digest

SHOP,SID,PROFILE="GOTONOVO-US",41,"77"
DAY=date(2026,11,1)
NOW=bounds(DAY)[0]+timedelta(hours=8,minutes=5)
CTX=dict(store_id=SHOP,sid=SID,stage="preview",release_kind="focus",
    scope_id=lane.focus.data_scope(SID),last=DAY,release_id=1000000049,published=NOW-timedelta(hours=1))
TOKEN="synthetic-authorization"
live=lane.live
queue=lane.queue


class FocusApiAds(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.autocommit=True
        self.db.info.dbname=lane.DATABASE
        self.db.info.transaction_status=lane.TransactionStatus.IDLE
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.api=MagicMock()
        self.api.authenticate.return_value=TOKEN
        self.api.clock.return_value=NOW.timestamp()
        self.api.request.side_effect=lambda send,**kw:send()
        self.api.transport.post.return_value.content=self.page()
        self.enterContext(patch.dict(lane.os.environ,{lane.ENV:lane.DEPLOYMENT}))
        self.enterContext(patch.object(lane.os.path,"ismount",return_value=True))
        self.enterContext(patch.object(lane.os,"name","posix"))
        self.enterContext(patch.object(lane.focus,"independent",return_value=True))
        self.scope=self.enterContext(patch.object(lane,"bound",return_value=(SHOP,SID,PROFILE)))
        self.ctx=self.enterContext(patch.object(lane,"current",return_value=CTX.copy()))
        self.permitted=self.enterContext(patch.object(live,"ad_authorized",return_value=True))
        self.clock=self.enterContext(patch.object(live,"_now",return_value=NOW))
        self.guard=self.enterContext(patch.object(live.Policy,"guard"))
        self.approved=self.enterContext(patch.object(live,"approved",side_effect=self.authorized))
        self.covered=self.enterContext(patch.object(lane.backfill,"_coverage",side_effect=self.coverage))
        self.state={}
        self.tasks={}
        self.status=self.enterContext(patch.object(queue,"status",return_value=None))
        self.enqueue=self.enterContext(patch.object(queue,"enqueue",side_effect=self.queued))
        self.claim=self.enterContext(patch.object(queue,"claim",side_effect=self.claimed))
        self.reserve=self.enterContext(patch.object(queue,"reserve",return_value=0))
        self.fail=self.enterContext(patch.object(queue,"fail",return_value="failed"))
        self.renew=self.enterContext(patch.object(queue,"renew"))
        self.owned=self.enterContext(patch.object(queue,"assert_owner"))
        self.finished=self.enterContext(patch.object(queue,"finish",return_value="captured"))
        self.stage=self.enterContext(patch.object(live,"_stage"))
        self.clean=self.enterContext(patch.object(live,"_cleanup"))
        self.enterContext(patch.object(live.collect,"require_ad_host"))
        self.ingest=self.enterContext(patch.object(live,"ingest",side_effect=self.stored))
        self.project=self.enterContext(patch.object(live.v6_ad_facts,"project",
            return_value=dict(status="projected",source_rows=1,projected_rows=1)))
        self.enterContext(patch.object(live,"_due",side_effect=AssertionError("broad claim")))
        self.enterContext(patch.object(live,"schedule",side_effect=AssertionError("full-store scheduling")))
        self.enterContext(patch.object(live,"api_session",side_effect=AssertionError("implicit transport")))

    def page(self,profile=77,day=DAY):
        row=dict(profile_id=profile,campaign_id=11,ad_group_id=111,ad_id=1,report_date=str(day))
        return canonical(dict(code=0,total=1,data=[row])).encode()

    def authorized(self,db,ctx,policy,day):
        i,=policy.ads
        jobs=list(lane._jobs(i,SID,PROFILE,day))
        if i==1:
            jobs.append(replace(jobs[0],sponsored_type="sd"))
        return {live._scope(job):job for job in jobs}

    def coverage(self,db,ctx,jobs,first,last,now,expected=None,fresh_since=None):
        self.assertEqual(first,last)
        self.assertIn((DAY-first).days,(1,2))
        if expected is None:
            self.assertEqual(fresh_since,lane.bounds(DAY)[0] if first==DAY-2*lane._DAY else None)
        return {(first,k):"captured" if expected else self.state.get((first,j.endpoint_id),"missing")
                for k,j in jobs.items()}

    def queued(self,db,task):
        self.tasks[task.task_key]=task
        return task.task_key

    def claimed(self,db,worker,**kwargs):
        task=self.tasks[kwargs["task_key"]]
        self.assertEqual((task.store_id,task.endpoint,task.scope_id,task.phase),
            tuple(kwargs[k] for k in ("store_id","endpoint","scope_id","phase")))
        self.assertEqual(task.task_key,kwargs["task_key"])
        return queue.Lease(task.store_id,task.endpoint,task.scope_id,task.report_date,task.phase,
            task.slot,"lease",NOW+timedelta(minutes=5),1,"run",0,0,None)

    def stored(self,db,shop,sid,pages,version):
        self.assertEqual((shop,sid,version),(SHOP,SID,live.V3_VERSION))
        task=list(self.tasks.values())[-1]
        return dict(scope=task.scope_id,state="captured",batch=digest("receipt"),rows=len(pages))

    def one(self,**kwargs):
        return lane.run(self.db,self.api,ids=(6,),ages=(0,),max_jobs=1,**kwargs)

    def test_plan_has_full_set_no_cross_channel_or_backdated_settings_and_no_mutations(self):
        data=lane.plan(self.db)
        policy=self.approved.call_args.args[2]
        self.assertEqual((policy.max_db_mib,policy.min_free_mib),(23054,4629))
        self.assertEqual(data["counts"],{"due":44})
        self.assertEqual([sum(x["age"]==i for x in data["items"]) for i in lane.AGES],[18,13,13])
        self.assertEqual({x["variant"] for x in data["items"] if x["endpoint_id"]==10},{"keyword","target"})
        self.assertEqual({x["variant"] for x in data["items"] if x["endpoint_id"]==1},live.LOG_TYPES)
        for item in data["items"]:
            self.assertEqual(item["day"],str(DAY-timedelta(days=item["age"])))
            if item["endpoint_id"] in lane.SETTINGS:self.assertEqual(item["age"],0)
        self.api.authenticate.assert_not_called()
        self.enqueue.assert_not_called()
        self.claim.assert_not_called()
        self.assertNotIn("profile",str(data))

    def test_no_unregistered_unproven_or_withdrawn_scope_is_queried(self):
        def authorized(*args):
            if args[2].ads==(4,):
                raise InvalidEvidence("unregistered_ad_contract")
            if args[2].ads==(6,):
                return {}
            jobs=self.authorized(*args)
            return {k:v for k,v in jobs.items() if v.target_type!="keyword"}
        self.approved.side_effect=authorized
        p=lane.plan(self.db,ids=[4,6,10],ages=[0])
        self.assertEqual([x["reason"] for x in p["items"]],
            ["unregistered_ad_contract","unproven_scope","unproven_scope",None])
        self.permitted.return_value=False
        self.assertEqual(self.one()["items"][0]["reason"],"ad_profile_not_authorized")
        self.claim.assert_not_called()
        self.api.transport.post.assert_not_called()

    def test_host_account_date_and_endpoint_bindings(self):
        for args in (dict(ids=[18]),dict(ids=[53]),dict(ids=[6,6]),dict(ids=[]),dict(ids=[True]),
                     dict(ages=[3]),dict(ages=[-1]),dict(ages=[1,1]),dict(ages=[False])):
            with self.assertRaises(InvalidEvidence):lane.plan(self.db,**args)
        for field,value in (("sid",999),("stage","verified"),("release_kind","other"),("scope_id",digest("all"))):
            self.ctx.return_value=dict(CTX,**{field:value})
            with self.assertRaises(InvalidEvidence):self.one()
        self.ctx.return_value=CTX
        self.db.autocommit=False
        with self.assertRaises(InvalidEvidence):self.one()
        self.api.authenticate.assert_not_called()
        self.enqueue.assert_not_called()

    def test_valid_empty_and_captured_days_skipped_and_conflict_not_replayed(self):
        self.state[DAY-lane._DAY,6]="empty"
        self.state[DAY-2*lane._DAY,6]="captured"
        self.state[DAY-lane._DAY,4]="conflict"
        self.state[DAY-2*lane._DAY,4]="intraday_only"
        plan=lane.plan(self.db,ids=[6,4],ages=[1,2])
        self.assertEqual(plan["counts"],{"retained":2,"blocked":1,"due":1})
        self.assertEqual(plan["items"][1]["reason"],"closed_evidence_unverified")
        result=lane.run(self.db,self.api,ids=[6],ages=[1,2])
        self.assertEqual(result["attempted"],0)
        self.api.authenticate.assert_not_called()
        self.claim.assert_not_called()

    def test_extra_report_window_keeps_unique_day_variant_keys_and_scope(self):
        p=lane.plan(self.db,ids=lane.REPORTS)
        items=p["items"]
        self.assertEqual(p["counts"],{"due":57})
        self.assertEqual(len({(x["day"],x["endpoint_id"],x["variant"]) for x in items}),57)
        self.assertTrue(set(lane.REPORTS).isdisjoint(lane.IDS))
        self.assertEqual({x["variant"] for x in items if x["endpoint_id"]==15},{"keyword","target"})
        brand,=lane._jobs(41,SID,PROFILE,DAY)
        self.assertEqual(lane.backfill._channel(brand),"SB")
        self.assertEqual(brand.filters,dict(profile_id=int(PROFILE),report_date=str(DAY)))
        self.assertFalse(self.enqueue.called or self.api.authenticate.called)

    def test_rolling_window_only_revises_the_second_close_once(self):
        days=(DAY-lane._DAY,DAY-2*lane._DAY)
        self.state[days[0],6]="empty"
        self.state[days[1],6]="revision_due"
        report=lane.plan(self.db,ids=lane.IDS+lane.REPORTS)
        self.assertEqual(len(report["items"]),101)
        self.assertEqual([r["status"] for r in report["items"] if r["endpoint_id"]==6],
                         ["due","retained","due"])
        self.assertEqual({r["age"] for r in report["items"]},{0,1,2})
        self.state[days[1],6]="captured"
        self.assertEqual(lane.plan(self.db,ids=(6,),ages=(1,2))["counts"],{"retained":2})
        self.assertFalse(self.enqueue.called or self.api.authenticate.called)

    def test_probe_fetches_real_read_path_checks_rate_retries_projects_and_never_returns_secrets(self):
        self.api.request.side_effect=lambda send,**kw:(send(),send())[-1]
        out=self.one(token=TOKEN)
        self.assertEqual((out["attempted"],out["items"][0]["status"]),(1,"captured"))
        self.assertEqual(self.reserve.call_count,2)
        self.assertEqual(self.api.transport.post.call_count,2)
        self.api.authenticate.assert_not_called()
        for call in self.api.transport.post.call_args_list:
            self.assertTrue(call.args[0].endswith("/spProductAdReports"))
            self.assertEqual(call.kwargs["json"],dict(sid=SID,report_date=str(DAY),show_detail=1,length=1000))
            self.assertIs(call.kwargs["follow_redirects"],False)
        for fn in [self.stage,self.ingest,self.project,self.finished,self.clean]:fn.assert_called_once()
        self.assertNotIn(TOKEN,str(out))
        self.assertNotIn(digest("receipt"),str(out))

    def test_foreign_profile_and_failed_projection_do_not_finish(self):
        self.api.transport.post.return_value.content=self.page(78)
        output=self.one()
        self.assertEqual(output["items"][0]["status"],"failed")
        self.stage.assert_not_called()
        self.ingest.assert_not_called()
        self.api.transport.post.return_value.content=self.page()
        self.project.return_value=dict(status="conflict")
        self.assertEqual(self.one()["items"][0]["status"],"failed")
        self.finished.assert_not_called()
        self.clean.assert_not_called()

    def test_closed_day_request_once_with_explicit_day_and_published_readback(self):
        prior=DAY-lane._DAY
        self.api.transport.post.return_value.content=self.page(day=prior)
        result=lane.run(self.db,self.api,ids=[6],ages=[1],max_jobs=1)
        self.assertEqual(result["items"][0]["status"],"captured")
        self.assertEqual(self.api.transport.post.call_args.kwargs["json"]["report_date"],str(prior))
        self.assertEqual(self.covered.call_args.kwargs["expected"],digest("receipt"))
        self.assertEqual(self.claim.call_args.kwargs["phase"],"manual")

    def test_no_coalesced_stale_task_or_wrong_lease_can_be_processed(self):
        self.enqueue.side_effect=lambda db,task:digest("earlier pending task")
        self.assertEqual(self.one()["items"][0]["reason"],"prior_intraday_pending")
        self.claim.assert_not_called()
        self.enqueue.side_effect=self.queued
        self.claim.side_effect=lambda *a,**kw:replace(self.claimed(*a,**kw),phase="intraday",slot=NOW)
        with self.assertRaisesRegex(InvalidEvidence,"unapproved_focus_ad_lease"):
            self.one()
        self.api.transport.post.assert_not_called()

    def test_same_hour_and_repeated_fall_hour_have_stable_distinct_keys(self):
        first=bounds(DAY)[0]+timedelta(minutes=75)
        second=first+timedelta(hours=1)
        self.assertEqual(first.astimezone(PT).hour,second.astimezone(PT).hour)
        job=next(lane._jobs(6,SID,PROFILE,DAY))
        a,b=(lane._task(SHOP,job,t,0) for t in (first,second))
        self.assertNotEqual(a.task_key,b.task_key)
        self.assertEqual(a,lane._task(SHOP,job,first+timedelta(minutes=15),0))
        prior=replace(job,report_date=str(DAY-lane._DAY))
        self.assertEqual(lane._task(SHOP,prior,first,1),lane._task(SHOP,prior,second,1))

    def test_budget_and_authorization_before_transport(self):
        self.guard.side_effect=live.StorageGuard("filesystem_reserve")
        self.assertEqual(self.one()["items"][0]["reason"],"storage")
        self.guard.side_effect=None
        self.status.return_value=dict(status="captured")
        self.assertEqual(self.one()["items"][0]["reason"],"same_slot")
        self.enqueue.assert_not_called()
        self.status.return_value=None
        def revoke(*args,**kwargs):
            self.permitted.return_value=False
            return 0
        self.reserve.side_effect=revoke
        with patch.object(queue,"_update"):
            self.assertEqual(self.one()["items"][0]["reason"],"ad_profile_not_authorized")
        self.api.transport.post.assert_not_called()

    def older(self,*,slot=None,status="retry",page=0,offset=0,total=None):
        job=next(lane._jobs(6,SID,PROFILE,DAY))
        task=lane._task(SHOP,job,NOW,0)
        old=replace(task,slot=slot or task.slot-timedelta(hours=1))
        self.tasks[old.task_key]=old
        self.status.side_effect=lambda db,store,key:None if key!=old.task_key else dict(
            status=status,phase=old.phase,slot=old.slot,report_date=old.report_date,batch_id=None)
        self.enqueue.side_effect=lambda db,t:old.task_key if self.enqueue.call_count==1 else self.queued(db,t)
        def claim(*args,**kwargs):
            lease=self.claimed(*args,**kwargs)
            if lease.task_key==old.task_key:
                return replace(lease,page=page,offset=offset,total=total)
            return lease
        self.claim.side_effect=claim
        return task,old

    def test_prior_empty_retry_claimed_under_exact_key_fresh_request_only_once(self):
        fresh,old=self.older()
        self.assertEqual(self.one()["items"][0]["status"],"captured")
        self.assertEqual([c.kwargs["task_key"] for c in self.claim.call_args_list],[old.task_key,fresh.task_key])
        self.assertEqual(self.fail.call_args.args[1].task_key,old.task_key)
        self.assertEqual(self.fail.call_args.args[2],"superseded")
        self.assertEqual(self.fail.call_args.kwargs,dict(max_attempts=1))
        self.assertEqual(self.stage.call_args.args[1].task_key,fresh.task_key)
        self.assertEqual(self.finished.call_args.args[1].task_key,fresh.task_key)
        self.api.transport.post.assert_called_once()

    def test_prior_incomplete_pages_keep_run_and_are_not_mixed_into_new_capture(self):
        fresh,old=self.older(status="running",page=1,offset=1,total=2)
        with patch.object(live,"_restore",side_effect=AssertionError("stale cursor")):
            self.assertEqual(self.one()["items"][0]["status"],"captured")
        lease=self.fail.call_args.args[1]
        self.assertEqual((lease.task_key,lease.run_id,lease.page,lease.offset,lease.total),
                         (old.task_key,"run",1,1,2))
        self.assertEqual(self.fail.call_args.args[2],"superseded")
        self.clean.assert_called_once()
        self.assertEqual(self.clean.call_args.args[1].task_key,fresh.task_key)
        self.api.transport.post.assert_called_once()

    def test_complete_staged_response_replayed_under_its_original_hour_only(self):
        fresh,old=self.older(status="running",page=1,offset=1,total=1)
        job=next(lane._jobs(6,SID,PROFILE,DAY))
        raw=self.page()
        stamp=NOW-timedelta(hours=1)
        meta=live.collect._receipt(job,job.request(1000,1,0,None),stamp.isoformat(),
                    live.collect._Progress(),live.collect._safe_body(raw),raw,1000)
        with patch.object(live,"_restore",return_value=iter([(meta,raw)])):
            self.assertEqual(self.one()["items"][0]["status"],"captured")
        for fn in (self.clean,self.finished):
            self.assertEqual([c.args[1].task_key for c in fn.call_args_list],[old.task_key,fresh.task_key])
        self.assertEqual(self.ingest.call_args_list[0].args[3][0].observed,stamp)
        self.assertEqual(self.ingest.call_args_list[1].args[3][0].observed,NOW)
        self.api.transport.post.assert_called_once()
        self.stage.assert_called_once()
        self.fail.assert_not_called()

    def test_invalid_staged_response_never_discarded(self):
        self.older(status="running",page=1,offset=0,total=0)
        with patch.object(live,"_restore",side_effect=queue.PageDrift("missing_ad_checkpoint")):
            self.assertEqual(self.one()["items"][0]["reason"],"prior_receipt_unverified")
        self.enqueue.assert_called_once()
        self.clean.assert_not_called()
        self.finished.assert_not_called()
        self.fail.assert_not_called()
        self.api.transport.post.assert_not_called()

    def test_old_legacy_slot_and_unexpired_or_gated_lease_remain_untouched(self):
        self.older(slot=lane._bucket(NOW)-timedelta(hours=1))
        self.assertEqual(self.one()["items"][0]["reason"],"prior_intraday_pending")
        self.claim.assert_not_called()
        self.enqueue.reset_mock()
        self.older(status="running")
        self.claim.side_effect=lambda *a,**kw:None
        self.assertEqual(self.one()["items"][0]["reason"],"not_due_or_locked")
        self.enqueue.assert_called_once()
        self.fail.assert_not_called()
        self.api.transport.post.assert_not_called()

    def test_handoff_rollback_if_current_slot_becomes_unclaimable(self):
        fresh,old=self.older()
        data={old.task_key:"retry"}
        @contextmanager
        def txn():
            before=data.copy()
            try:
                yield
            except BaseException:
                data.clear()
                data.update(before)
                raise
        self.db.transaction.side_effect=txn
        def claim(*args,**kwargs):
            if kwargs["task_key"]==fresh.task_key:
                self.assertEqual(data[old.task_key],"failed")
                data[fresh.task_key]="pending"
                return None
            data[old.task_key]="running"
            return self.claimed(*args,**kwargs)
        self.claim.side_effect=claim
        def fail(db,lease,*args,**kwargs):
            data[lease.task_key]="failed"
            return "failed"
        self.fail.side_effect=fail
        self.assertEqual(self.one()["items"][0]["reason"],"not_due_or_locked")
        self.assertEqual(data,{old.task_key:"retry"})
        self.assertEqual(self.claim.call_count,2)
        self.api.transport.post.assert_not_called()

    def test_lease_lost_during_failure_record_is_reported(self):
        self.api.transport.post.side_effect=TimeoutError
        self.fail.side_effect=queue.LeaseLost("day_closed")
        self.assertEqual(self.one()["items"][0]["reason"],"lost_lease")
        self.finished.assert_not_called()


class PriorSlotPostgres(TestCase):
    def test_lease_gate_failed_handoff_and_staged_bytes(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires isolated local PostgreSQL")
        from test_v6_focus_schema import _target
        from v6_store import connect,install
        import v6_worker
        import gzip
        name=_target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),(name,None))
            install(db,SHOP,SID)
            queue.install(db)
            v6_worker.install(db)
            now=live._now(db)
            day=now.astimezone(PT).date()
            if now<bounds(day)[0]+timedelta(hours=1) or now<lane._bucket(now)+timedelta(seconds=3):
                self.skipTest("no earlier D0 slot or current slot not due")
            job=next(lane._jobs(6,SID,PROFILE,day))
            task=lane._task(SHOP,job,now,0)
            old=lane._task(SHOP,job,now-timedelta(hours=1),0)
            item=lane._Item(job,task,0,"due")
            worker=lane._Lane(db,CTX,live.Policy(PROFILE,(6,),hourly=()),now,float("inf"))
            self.enterContext(patch.object(worker,"authorize"))
            queue.enqueue(db,old)
            lease=lane._claim(db,old)
            raw=b'{"code":0,"data":[{"profile_id":77}],"total":2}'
            body=gzip.compress(raw,mtime=0)
            queue.checkpoint(db,lease,page=1,offset=1,total=2,page_sha256=digest(raw))
            db.execute("""INSERT INTO v6.sys_product_inflight
                          (store_id,task_key,run_id,page_no,meta,body_gzip,compressed_sha256)
                          VALUES (%s,%s,%s,1,'{}',%s,sha256(%s::bytea))""",
                       (SHOP,old.task_key,lease.run_id,body,body))
            def blocked():
                with self.assertRaises(lane._Unavailable):
                    worker._acquire(item)
                self.assertIsNone(queue.status(db,SHOP,task.task_key))
                state=queue.status(db,SHOP,old.task_key)
                self.assertEqual((state["status"],state["attempt"],state["page"]),("running",1,1))
                self.assertEqual(db.execute("SELECT task_key FROM v6.sys_capture_fence").fetchall(),[(old.task_key,)])
            blocked()  # unexpired lease
            db.execute("""UPDATE v6.sys_capture_checkpoint SET lease_until=clock_timestamp()-interval '1 second'
                          WHERE store_id=%s AND task_key=%s""",(SHOP,old.task_key))
            with db.transaction(force_rollback=True):
                db.execute("""INSERT INTO v6.sys_capture_gate(store_id,endpoint,paused,not_before,reason)
                              VALUES (%s,%s,false,clock_timestamp()+interval '1 hour','rate_limit')""",
                           (SHOP,job.path))
                blocked()
            with db.transaction(force_rollback=True):
                db.execute("""INSERT INTO v6.sys_capture_gate(store_id,endpoint,paused,not_before,reason)
                              VALUES (%s,%s,true,clock_timestamp(),'auth')""",(SHOP,job.path))
                blocked()
            claim=queue.claim
            def lose_new(*args,**kwargs):
                if kwargs["task_key"]==task.task_key:
                    self.assertEqual(queue.status(db,SHOP,old.task_key)["reason"],"superseded")
                    self.assertEqual(queue.status(db,SHOP,task.task_key)["status"],"pending")
                    return None
                return claim(*args,**kwargs)
            with patch.object(queue,"claim",side_effect=lose_new):
                blocked()  # rollback the new row and the lease, retirement and fence for the old row
            self.assertEqual(worker._acquire(item).task_key,task.task_key)
            self.assertEqual(queue.status(db,SHOP,old.task_key)["reason"],"superseded")
            self.assertEqual(db.execute("""SELECT i.task_key,i.run_id::text,i.body_gzip,p.page_sha256,q.page_no
                          FROM v6.sys_product_inflight i JOIN v6.sys_capture_page p
                              USING(store_id,task_key,run_id,page_no)
                          JOIN v6.sys_capture_checkpoint q USING(store_id,task_key,run_id)""").fetchall(),
                          [(old.task_key,lease.run_id,body,digest(raw),1)])
            with self.assertRaises(queue.LeaseLost):
                queue.renew(db,lease)
