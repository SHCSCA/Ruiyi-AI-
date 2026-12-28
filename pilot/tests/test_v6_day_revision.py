"""Synthetic late-attribution checks. No network requests."""
from contextlib import nullcontext
from datetime import date,timedelta
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,patch

import v6_day_revision as rev
from v6_metrics import InvalidEvidence, PT, bounds
from v6_reconcile import differences
from v6_store import digest, canonical


DAY=date(2026,11,1)
NOW=bounds(DAY)[1]+timedelta(hours=10)
LEFT,RIGHT=digest('daily'),digest('independent-control')
SCOPE={'filters':{'summary_field':'asin'}}
CTX=dict(store_id='GOTONOVO-US',sid=15,stage='preview',scope_id=digest(canonical(SCOPE)))
HEAD=dict(CTX,closed_through=DAY,batches={DAY:LEFT},release_id=19)
CONTROL=rev.control_task(CTX,DAY,1)
TASK=rev.queue.Task(CTX['store_id'],rev.PERFORMANCE,CTX['scope_id'],DAY,'manual',CONTROL.slot)


class Revision(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,{rev.ENV:rev.DEPLOYMENT}))
        self.db=MagicMock()
        self.db.info.dbname=rev.DATABASE
        self.db.execute.side_effect=self.execute
        self.now=NOW
        self.ready=(RIGHT,NOW-timedelta(seconds=5))
        self.selected=self.enterContext(patch.object(rev,'current',return_value=HEAD))
        self.guard=self.enterContext(patch.object(rev.queue,'guard_writes'))
        self.queue=self.enterContext(patch.object(rev.queue,'enqueue',return_value=TASK.task_key))
        self.inputs={'left':LEFT,'right':RIGHT}
        self.check=digest(canonical([CTX['store_id'],CTX['scope_id'],'daily_recheck_v1',
                                    str(DAY),str(DAY),self.inputs,rev.DAILY_COMPARISON]))
        self.left={'A':dict.fromkeys(rev.DAILY_FIELDS,1)}
        self.right={'A':dict(self.left['A'],order_items=2)}
        self.results=dict(rows=1,fields=list(rev.DAILY_FIELDS),independent_responses=True,
                          comparison_version=rev.DAILY_COMPARISON,difference_count=1,
                          differences=list(differences(self.left,self.right)),placeholder_rows={'left':0,'right':0})
        self.sources=self.enterContext(patch.object(rev,'_daily_sources',
            return_value=(CTX['scope_id'],DAY,True,{LEFT:([],1),RIGHT:([],1)})))
        self.enterContext(patch.object(rev,'daily_rows',side_effect=lambda *a:self.left if a[-1]==LEFT else self.right))

    def execute(self,sql,params=()):
        if sql.startswith("SELECT clock_timestamp()"):
            row=(self.now,)
        elif sql.startswith("SHOW transaction_isolation"):
            row=('read committed',)
        elif 'pg_try_advisory_xact_lock' in sql:
            row=(True,)
        elif 'SELECT c.last_batch,c.completed_at' in sql:
            self.assertEqual(params[3:6],(CONTROL.scope_id,CONTROL.task_key,CONTROL.slot))
            self.assertEqual(params[-2:],(CTX['scope_id'],CTX['scope_id']))
            for token in ('g.paused','g.not_before>statement_timestamp()', "q.phase='manual'",
                          "q.status='running'", "'pending','retry','failed'","f.slot>=c.slot"):
                self.assertIn(token,sql)
            row=self.ready
        elif 'WITH latest AS' in sql:
            self.assertIn("c.kind='daily_recheck_v1'",sql)
            self.assertIn("c.outcome='different'",sql)
            self.assertIn("p.stage='preview'",sql)
            self.assertIn("min(r.published_at)",sql)
            self.assertIn("c.checked_at DESC,c.check_id DESC LIMIT 1",sql)
            row=(self.check,self.inputs,self.results,SCOPE,SCOPE)
        elif 'SELECT phase,status,slot' in sql:
            row=('manual','pending',TASK.slot,TASK.slot,0,None,None)
        else:
            self.fail('unexpected query')
        return SimpleNamespace(fetchone=lambda:row)

    def test_only_enqueue_one_fresh_product_pair_at_deterministic_pt_slot(self):
        result=rev.enqueue_if_due(self.db,CTX)
        self.assertEqual(result,dict(status='enqueued',phase='manual',task=TASK.task_key,
                         day=str(DAY),release=19,published=False))
        self.assertNotEqual(CONTROL.task_key,TASK.task_key)
        self.assertNotEqual(TASK.slot,bounds(DAY)[1])
        self.assertEqual(TASK.slot.astimezone(PT).date(),DAY+timedelta(days=1))
        self.ready=None
        self.assertIsNone(rev.enqueue_if_due(self.db,CTX))
        self.guard.assert_called_once()
        self.queue.assert_called_once_with(self.db,TASK)

    def test_no_foreign_deployment_or_store(self):
        for ctx in (dict(CTX,stage='verified'),dict(CTX,store_id='other')):
            self.assertIsNone(rev.enqueue_if_due(self.db,ctx))
        with patch.dict(os.environ,{rev.ENV:''}):
            self.assertIsNone(rev.enqueue_if_due(self.db,CTX))
        self.db.info.dbname='other'
        self.assertIsNone(rev.enqueue_if_due(self.db,CTX))
        self.db.execute.assert_not_called()

    def test_queue_changes_during_preflight_cannot_submit(self):
        with patch.object(rev,'_ready',side_effect=[self.ready,None]):
            self.assertIsNone(rev.enqueue_if_due(self.db,CTX))
        self.guard.side_effect=InvalidEvidence('queue_changed')
        self.assertIsNone(rev.enqueue_if_due(self.db,CTX))
        self.queue.assert_not_called()

    def test_new_release_or_wrong_original_disqualifies_the_proof(self):
        for head in (dict(HEAD,batches={DAY:digest('changed')}),dict(HEAD,sid=18),
                     dict(HEAD,closed_through=DAY-timedelta(days=1))):
            self.selected.return_value=head
            self.assertIsNone(rev.enqueue_if_due(self.db,CTX))
        self.selected.return_value=HEAD
        self.ready=(LEFT,NOW)
        self.assertIsNone(rev.enqueue_if_due(self.db,CTX))
        self.queue.assert_not_called()

    def test_missing_or_forged_evidence_never_enqueues(self):
        for edit in (dict(fields=list(rev.DAILY_FIELDS)[:-1]),dict(difference_count=0),
                     dict(independent_responses=False),dict(comparison_version='legacy'),
                     dict(differences=[]),dict(rows=2)):
            with patch.dict(self.results,edit):
                self.assertIsNone(rev.enqueue_if_due(self.db,CTX))
        self.right['A']['order_items']=1
        self.assertIsNone(rev.enqueue_if_due(self.db,CTX))
        self.queue.assert_not_called()

    def test_midnight_aborts_insert(self):
        self.queue.side_effect=self.cross_midnight
        with self.assertRaisesRegex(InvalidEvidence,'business_day_changed'):
            rev.enqueue_if_due(self.db,CTX)
        self.assertIs(self.db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)

    def cross_midnight(self,db,task):
        self.now=bounds(NOW.astimezone(PT).date())[1]
        return task.task_key


@unittest.skipUnless(os.environ.get('RUIYI_V6_INTEGRATION_DSN'),'isolated PG required')
class PgQueue(unittest.TestCase):
    def test_real_checkpoint_and_proof_cannot_be_reused(self):
        from test_v6_store import DSN, SID, item, page
        import v6_store, v6_periods, v6_release
        from v6_reconcile import compare_repeated_day
        store='GOTONOVO-US'
        with v6_store.connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith('test_') or db.info.dbname.endswith('_test'))
            db.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            v6_store.install(db,store,SID)
            rev.queue.install(db)
            v6_release.install(db)
            clock=lambda:db.execute('SELECT clock_timestamp()').fetchone()[0]
            now=clock()
            day=now.astimezone(PT).date()-timedelta(days=1)
            ctx=dict(CTX,sid=SID,scope_id=v6_release.product_scope(SID))
            late=rev.control_task(ctx,day,1)
            if now<late.slot:
                self.skipTest('before first control slot in PT')
            def capture(age,amount):
                return page([dict(item('B012345678'),amount=amount)],day=str(day),
                            at=(clock()-timedelta(seconds=age)).isoformat())
            pair=[v6_store.ingest(db,store,SID,[capture(age,'10')])['batch'] for age in (120,60)]
            self.assertEqual(compare_repeated_day(db,store,*pair)['outcome'],'matched')
            release=v6_release.append(db,store,ctx['scope_id'],{day:pair[0]})
            rev.queue.enqueue(db,late)
            lease,n=v6_periods.due(db,ctx)
            with patch.object(v6_periods,'stream',return_value=[capture(0,'20')]), \
                    patch.object(v6_periods,'api_session',return_value=nullcontext(MagicMock())):
                res=v6_periods.run(db,ctx,lease,n,connector='relay',egress='unused')
            self.assertEqual(res['status'],'captured')
            # The isolated fixture substitutes only the deployment identity.
            handle=SimpleNamespace(execute=db.execute,transaction=db.transaction,
                                   info=SimpleNamespace(dbname=rev.DATABASE))
            with patch.dict(os.environ,{rev.ENV:rev.DEPLOYMENT}), \
                    patch.object(rev,'current',return_value={**ctx,**release}):
                receipt=rev.enqueue_if_due(handle,ctx)
                self.assertEqual(receipt['status'],'enqueued')
                for state in ('pending','failed','checked'):
                    db.execute("UPDATE v6.sys_capture_checkpoint SET status=%s WHERE task_key=%s",
                               (state,receipt['task']))
                    self.assertIsNone(rev.enqueue_if_due(handle,ctx))
            self.assertEqual(v6_release.head(db,store,ctx['scope_id']),release)
