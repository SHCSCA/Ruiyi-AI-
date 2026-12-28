"""A complete adjacent receipt may be reused only on the same retry, day, scope and attempt."""
from datetime import date, timedelta
import gzip
import hashlib
from unittest import TestCase,skipUnless
from unittest.mock import MagicMock, patch
from contextlib import nullcontext

from test_v6_store import item,page,DSN,SID,STORE
from v6_store import connect,install,ingest
from v6_metrics import InvalidEvidence,PT,PERFORMANCE
from v6_product_history import _task
from v6_release import product_scope,append,install as release_install
from v6_reconcile import compare_repeated_day
import v6_queue as queue
import v6_worker as worker
import v6_preview_resume as resume

CTX=dict(store_id=STORE,scope_id=product_scope(SID),sid=SID,stage="preview",
         first=date(2026,5,1),last=date(2026,12,14),closed_through=date(2026,12,13),
         intraday=True,release_id=3)
CANDIDATE=CTX["first"]-timedelta(days=1)
PLAN=dict(release_id=3,candidate_day=str(CANDIDATE),blockers=["existing_task","day_fenced"],can_enqueue=False,
          missing_days=16)


class Recovery(TestCase):
    def test_ambiguous_or_expired_staged_pages_never_dispatched(self):
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[]
        with self.assertRaisesRegex(InvalidEvidence,"conflicting_task"):
            resume.inspect(db,CTX,PLAN)
        t=_task(CTX,CANDIDATE)
        valid=[t.task_key,CANDIDATE,t.scope_id,"manual",t.slot,1,"retry","upstream",True,True,
               True,1,1660,1660,"trace",True,True]
        for position,wrong in ((0,"other"),(1,CTX["first"]),(3,"rolling14"),(5,8),(6,"failed"),
                               (7,"permission"),(8,False),(9,False),(10,False),(12,999),(15,False),(16,False)):
            bad=list(valid)
            bad[position]=wrong
            db.execute.return_value.fetchall.return_value=[bad]
            with self.assertRaisesRegex(InvalidEvidence,"unproven_retry"):
                resume.inspect(db,CTX,PLAN)
        db.execute.return_value.fetchall.return_value=[valid,valid]
        with self.assertRaisesRegex(InvalidEvidence,"conflicting_task"):
            resume.inspect(db,CTX,PLAN)

    def test_only_a_missing_adjacent_day_is_eligible(self):
        for key,value in [('release_id',4),('can_enqueue',True),('missing_days',0),
                          ('blockers',['existing_task','day_fenced','storage']),('candidate_day','2026-03-10')]:
            with self.assertRaisesRegex(InvalidEvidence,"invalid_resume_plan"):
                resume.inspect(None,CTX,dict(PLAN,**{key:value}))

    def test_digest_must_match_raw_and_checkpoint(self):
        t=_task(CTX,CANDIDATE)
        p=page([item("B012345678")],day=str(CANDIDATE))
        blob=gzip.compress(p.body)
        staged=(1,p.meta,blob,hashlib.sha256(blob).digest(),1,1,p.meta["sha256"])
        def restore(value):
            return resume._restore([value],pages=1,total=1,ctx=CTX,task=t)
        self.assertEqual(restore(staged)[1][0].body,p.body)
        for position,wrong in [(0,2),(1,None),(2,blob+b'.'),(3,b"invalid"),(4,2),(5,2),(6,'0'*64)]:
            bad=list(staged)
            bad[position]=wrong
            with self.assertRaises(InvalidEvidence):
                restore(bad)

    @skipUnless(DSN,"isolated PG required")
    def test_claim_from_complete_page_to_independent_publication(self):
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith('test_') or db.info.dbname.endswith('_test'))
            install(db,STORE,SID)
            release_install(db)
            queue.install(db)
            worker.install(db)
            now=db.execute("select clock_timestamp()").fetchone()[0].astimezone(PT)
            last=now.date()
            yesterday=last-timedelta(days=1)
            def sample(day,delta):
                return page([item("B012345678")],day=str(day),at=(now-timedelta(seconds=delta)).isoformat())
            def put(day,delta):
                return ingest(db,STORE,SID,[sample(day,delta)])['batch']
            one,two=put(yesterday,3),put(yesterday,2)
            compare_repeated_day(db,STORE,one,two)
            live=put(last,0)
            before=dict(CTX,**append(db,STORE,CTX['scope_id'],{yesterday:one,last:live}))
            task=_task(CTX,yesterday-timedelta(days=1))
            key=queue.enqueue(db,task)
            lease=queue.claim(db,'fixture',store_id=STORE,scope_id=CTX['scope_id'],task_key=key)
            initial=sample(task.report_date,45)
            with patch.object(worker,"stream",return_value=[initial]):
                saved=worker.resume_or_capture(db,lease,None,None,SID)
            bid=ingest(db,STORE,SID,saved)['batch']
            queue.fail(db,lease,"upstream")
            # Only synthetic test rows, inside rollback.
            db.execute("UPDATE v6.sys_capture_checkpoint SET not_before=clock_timestamp() WHERE task_key=%s",(key,))
            plan=dict(PLAN,release_id=before['release_id'],candidate_day=str(task.report_date))
            pending=resume.inspect(db,before,plan)
            self.assertEqual(pending.batch,bid)
            with patch.object(worker,"api_session",return_value=nullcontext(MagicMock())), \
                 patch.object(worker,"stream",return_value=[sample(task.report_date,15)]) as stream:
                outcome=worker.run_once(db,CTX,task=key,connector='relay',egress='unused')
            self.assertEqual(outcome["status"],"checked")
            self.assertEqual(stream.call_count,1)
            from v6_release import head
            after=dict(CTX,**head(db,STORE,CTX["scope_id"]))
            resume.verify(db,pending,before,after,outcome)
            self.assertEqual(after['batches'],{**before['batches'],task.report_date:bid})
