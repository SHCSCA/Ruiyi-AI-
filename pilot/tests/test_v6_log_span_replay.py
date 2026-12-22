"""Only synthetic receipts or a rollback-only empty local test database."""
from contextlib import contextmanager,nullcontext,redirect_stdout
from dataclasses import replace
from datetime import date,timedelta
import gzip
import hashlib
from io import StringIO
from types import SimpleNamespace
import os
from unittest import TestCase
from unittest.mock import MagicMock,patch

import v6_log_span_replay as replay
from v6_metrics import InvalidEvidence,PT,bounds
from v6_store import canonical,digest


span,queue,live,gaps=replay.span,replay.queue,replay.live,replay.gaps
STORE,SID,PROFILE=SCOPE=("GOTONOVO-US",42,"7654321")
FIRST,LAST=date(2026,11,23),date(2026,11,29)
D=timedelta(days=1)
TODAY=LAST+21*D
NOW=bounds(TODAY)[0]+timedelta(minutes=3)
CTX=dict(store_id=STORE,sid=SID,stage="preview",scope_id=digest("focus"),release_id=123,
         first=TODAY-365*D,last=TODAY,closed_through=TODAY-D,published=NOW-timedelta(minutes=2))
REQ=gaps.request(CTX,PROFILE,NOW,FIRST,LAST)
JOB=replay._job(CTX,PROFILE,FIRST,LAST,"campaigns")
TASK=span.task(CTX,JOB)
RUN="11111111-1111-1111-1111-111111111111"
SHA=digest("expected")
SEC=timedelta(seconds=1)


def row(job,i,*,valid=True):
    item=dict(profile_id=int(PROFILE),campaign_id=70000+i,ad_group_id=None,object_id=70000+i,
              sponsored_type="sp",operate_type="campaigns",operate_time=str(job.first+i%7*D)+" 08:15:00",
              function_name="WebPage",change_type="update",operate_before=[dict(code="BUDGET_AMOUNT",value="15")],
              operate_after=[dict(code="BUDGET_AMOUNT",value="10")])
    if i==0:
        item.update(function_name="history",change_type=None,operate_before=[])
        if valid:
            item.update(operate_after=[])
    return item


def make(job=JOB,*,n=2,stamp=NOW-60*SEC,valid=True):
    rows=[]
    progress=span._Progress()
    for offset in range(0,n,1000):
        i=len(rows)+1
        at=stamp+i*3*SEC
        payload=dict(code=0,total=n,data=[row(job,j,valid=valid) for j in range(offset,min(offset+1000,n))])
        raw=canonical(payload).encode()
        body=gzip.compress(raw,mtime=0)
        meta=span.collect._receipt(job,job.request(1000,i,offset,None),at.isoformat(),progress,payload,raw,1000)
        rows.append((i,progress.count,n,digest(raw),at+SEC,meta,body,hashlib.sha256(body).digest()))
    return rows


class Offline(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.side_effect=self.query
        self.rows=make()
        self.calls=None
        self.index=0
        self.claimed=False
        self.checkpoint=True
        self.available=True
        self.enterContext(patch.object(span,"bound",return_value=SCOPE))
        self.enterContext(patch.object(live,"_authorize"))
        self.enterContext(patch.object(live,"_now",return_value=NOW))
        self.enterContext(patch.object(live.Policy,"guard"))
        self.enterContext(patch.object(replay.fill.v6_context,"current",return_value=CTX))
        self.enterContext(patch.object(live,"api_session",side_effect=AssertionError("network")))
        self.enterContext(patch.object(span.collect,"_fetch",side_effect=AssertionError("network")))
        self.enterContext(patch.object(gaps,"connection_options",side_effect=AssertionError("network")))
        self.db.transaction.side_effect=self.tx

    @contextmanager
    def tx(self):
        previous=self.claimed
        try:
            yield
        except BaseException:
            self.claimed=previous
            raise

    def query(self,q,args=()):
        result=MagicMock()
        if q.startswith(replay._CHECKPOINT):
            n=self.rows[-1][2]
            result.fetchall.return_value=[(RUN,1,len(self.rows),n,n,NOW-SEC)] if self.checkpoint else []
        elif "SELECT EXISTS" in q:
            result.fetchone.return_value=(self.existing if hasattr(self,"existing") else False,)
        elif "FROM v6.sys_capture_request" in q:
            return [(r[4]-2*SEC,) for r in self.rows] if self.calls is None else self.calls
        elif q==replay._PAGES:
            return self.rows
        elif "pg_try_advisory_xact_lock" in q:
            result.fetchone.return_value=(self.available,)
        elif q==replay._REOPEN:
            self.assertEqual(args[:4],(STORE,TASK.task_key,RUN,1))
            self.assertIn("SET status='retry'",q)
            self.assertNotIn("run_id=",q.split("WHERE")[0])
            self.claimed=True
            result.rowcount=1
        elif "SELECT count(*) FROM v6.sys_product_inflight" in q:
            result.fetchone.return_value=(0,)
        elif not (q.startswith("SET LOCAL") or q.startswith("SET TRANSACTION") or "set_config" in q):
            self.fail("unexpected mutation or query")
        return result

    def proof(self):
        return replay._proof(self.db,CTX,JOB,REQ)

    def test_all_nine_pages_and_8209_rows_reconstructed_without_upstream(self):
        self.rows=make(n=8209)
        result=self.proof()
        self.assertEqual((result.count,result.total,result.notes,result.run),(9,8209,1,RUN))
        self.assertEqual(result.pages[-1].meta["request"]["offset"],8000)
        self.assertEqual(result.pages[-1].meta["records"],209)
        self.assertRegex(result.pin,"^[0-9a-f]{64}$")
        self.assertFalse(self.claimed)

    def test_validate_every_receipt_ordinal_offset_and_both_digests(self):
        good=make(n=1001)
        for col,value in [(0,3),(1,900),(2,1002),(3,SHA),(4,NOW+D),(5,{}),(6,b"bad"),(7,b"bad")]:
            self.rows=[(*good[0][:col],value,*good[0][col+1:]),good[1]]
            with self.subTest(col=col),self.assertRaises(InvalidEvidence):
                self.proof()
        self.rows=good
        self.calls=[(good[0][4]-2*SEC,)]*2
        with self.assertRaisesRegex(InvalidEvidence,"invalid_request_history"):
            self.proof()
        self.assertFalse(self.claimed)

    def test_non_note_blocker_still_rejected_without_echoing_source(self):
        self.rows=make(valid=False)
        with self.assertRaisesRegex(InvalidEvidence,"required_null:change_type"):
            self.proof()
        self.assertEqual(replay._reason(InvalidEvidence("required_null:change_type")),"required_null:change_type")
        self.assertEqual(replay._reason(InvalidEvidence("type_drift:secret-text")),"unavailable")
        self.assertEqual(replay._reason(RuntimeError("response secret")),"unavailable")

    def test_reopen_restricted_to_original_failed_validation_run_and_unpublished_role(self):
        self.checkpoint=False
        with self.assertRaisesRegex(InvalidEvidence,"unavailable_replay_task"):
            self.proof()
        self.checkpoint=True
        self.existing=True
        with self.assertRaisesRegex(InvalidEvidence,"already_observed"):
            self.proof()
        for part in ("sys_capture_fence","status='failed'","last_error='validation'",
                     "last_batch IS NULL","lease_id IS NULL","q.phase='manual'","sys_capture_gate"):
            self.assertIn(part,replay._CHECKPOINT)
        self.assertFalse(self.claimed)

    def test_old_prefix_runs_must_never_reach_generic_replay(self):
        self.assertIn("p.run_id<>q.run_id",replay._CHECKPOINT)
        self.assertIn("i.run_id<>q.run_id",replay._CHECKPOINT)
        self.assertIn("NOT EXISTS(SELECT FROM v6.sys_product_inflight",replay._CHECKPOINT)
        for prior in ((6,6000,7719),(0,0,None),(5,5000,5001)):
            n,offset,total=prior
            db=MagicMock()
            db.execute.return_value.fetchall.return_value=[(RUN,1,n,offset,total,NOW-SEC)]
            with self.assertRaisesRegex(InvalidEvidence,"incomplete_replay_task"):
                replay._checkpoint(db,TASK,lock=True)

    def test_both_locks_and_pin_must_precede_any_mutation(self):
        self.available=False
        with self.assertRaisesRegex(InvalidEvidence,"replay_busy"):
            replay._restore(self.db,CTX,JOB,REQ,SHA)
        self.available=True
        with self.assertRaisesRegex(InvalidEvidence,"replan_required"):
            replay._restore(self.db,CTX,JOB,REQ,SHA)
        self.assertFalse(self.claimed)

    def test_projection_failure_or_lease_changed_rolls_back_then_replay_same_run(self):
        proof=self.proof()
        lease=queue.Lease(STORE,TASK.endpoint,TASK.scope_id,FIRST,"manual",TASK.slot,"id",
                          NOW+300*SEC,2,RUN,1,2,2)
        with patch.object(queue,"claim",return_value=replace(lease,run_id="another")) as claim, \
             patch.object(span,"complete",side_effect=InvalidEvidence("invalid_span_projection")) as complete, \
             patch.object(queue,"status",return_value=dict(status="captured",batch_id=SHA,reason=None)):
            with self.assertRaisesRegex(InvalidEvidence,"replay_lease_changed"):
                replay._restore(self.db,CTX,JOB,REQ,proof.pin)
            self.assertFalse(self.claimed)
            claim.return_value=lease
            with self.assertRaisesRegex(InvalidEvidence,"invalid_span_projection"):
                replay._restore(self.db,CTX,JOB,REQ,proof.pin)
            self.assertFalse(self.claimed)
            complete.side_effect=None
            complete.return_value=dict(status="captured",rows=2)
            completed,_=replay._restore(self.db,CTX,JOB,REQ,proof.pin)
            self.assertTrue(self.claimed)
            self.assertEqual(completed.pin,proof.pin)
            self.assertEqual(complete.call_args.args[2],lease)
            self.assertEqual(complete.call_args.args[4],proof.pages)

    def test_timer_guard_and_cli_will_not_dispatch_arbitrary_roles_or_print_secrets(self):
        for when in ((5,25),(6,1),(13,30),(22,0),(26,10),(43,0),(53,15)):
            with self.assertRaisesRegex(InvalidEvidence,"upcoming_collection"):
                replay._room(NOW.replace(minute=when[0],second=when[1]))
        stream=StringIO()
        args=["--plan",str(FIRST),str(LAST),"campaigns"]
        with redirect_stdout(stream),patch.object(replay,"execute",side_effect=RuntimeError("very-private")) as run:
            self.assertEqual(replay.main(args[:-1]+["portfolios"]),2)
            self.assertEqual(replay.main(args+[SHA]),2)
            self.assertEqual(replay.main(["--restore",*args[1:]]),2)
            run.assert_not_called()
            self.assertEqual(replay.main(args),3)
            self.assertNotIn("very-private",stream.getvalue())

    def test_plan_only_reads_and_reports_counts_and_one_digest(self):
        daily=[SimpleNamespace(operate_type="campaigns") for _ in range(7)]
        items=[SimpleNamespace(job=j,state="missing") for j in daily]
        report=dict(storage="ready",unavailable_ids=[],unapproved_variants={})
        with patch.object(gaps,"connection",return_value=nullcontext((self.db,SCOPE))), \
             patch.object(gaps,"_session",return_value=(CTX,PROFILE)), \
             patch.object(replay.fill,"plan",return_value=(CTX,items,report)):
            out=replay.execute(FIRST,LAST,"campaigns")
            self.assertEqual((out["status"],out["requests"],out["history_notes"]),("planned",0,1))
            self.assertRegex(out["plan_sha256"],"^[0-9a-f]{64}$")
            self.assertNotIn(RUN,canonical(out))
            self.assertFalse(self.claimed)


class ReplayPG(TestCase):
    def test_original_retry_claim_failure_is_atomic_in_local_disposable_database(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires isolated local PostgreSQL")
        from test_v6_focus_schema import _target
        from v6_store import connect,install
        import v6_ad_field_census as census
        import v6_worker
        name=_target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),(name,None))
            install(db,STORE,SID)
            queue.install(db)
            v6_worker.install(db)
            census.install(db)
            now=live._now(db)
            today=now.astimezone(PT).date()
            ctx=dict(CTX,first=today-365*D,last=today,closed_through=today-D,published=now-SEC)
            job=replay._job(ctx,PROFILE,today-9*D,today-3*D,"campaigns")
            task=span.task(ctx,job)
            req=gaps.request(ctx,PROFILE,now,job.first,job.last)
            queue.enqueue(db,task)
            lease=queue.claim(db,"test",store_id=STORE,task_key=task.task_key)
            with patch.object(span,"bound",return_value=SCOPE),patch.object(live,"_authorize"), \
                 patch.object(live.Policy,"guard"),patch.object(replay,"_room"), \
                 patch.object(replay.fill.v6_context,"current",return_value=ctx), \
                 patch.object(span.collect,"_fetch",side_effect=AssertionError("network")):
                self.assertEqual(queue.reserve(db,lease,store_limit=12,endpoint_limit=6),0)
                receipt=make(job,stamp=live._now(db)-3*SEC)[0]
                live._stage(db,lease,receipt[5],gzip.decompress(receipt[6]))
                queue.fail(db,lease,"validation",max_attempts=1)
                db.execute("""UPDATE v6.sys_capture_checkpoint SET not_before=clock_timestamp()-interval '1 second'
                              WHERE task_key=%s""",(task.task_key,))
                proof=replay._proof(db,ctx,job,req)
                with patch.object(span,"_readback",side_effect=InvalidEvidence("invalid_span_projection")):
                    with self.assertRaisesRegex(InvalidEvidence,"invalid_span_projection"):
                        replay._restore(db,ctx,job,req,proof.pin)
                self.assertEqual(queue.status(db,STORE,task.task_key)["status"],"failed")
                self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_product_inflight").fetchone(),(1,))
                self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_batch").fetchone(),(0,))
                replay._restore(db,ctx,job,req,proof.pin)
                self.assertEqual(queue.status(db,STORE,task.task_key)["status"],"captured")
                self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_product_inflight").fetchone(),(0,))
                self.assertEqual(db.execute("SELECT count(*) FROM v6.ods_response").fetchone(),(1,))
                self.assertEqual(db.execute("SELECT count(*) FROM v6.sys_capture_request").fetchone(),(1,))
