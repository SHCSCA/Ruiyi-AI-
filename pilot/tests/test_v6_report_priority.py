"""Report workers check admission after, never inside, receipt transactions."""
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock,patch

from psycopg.pq import TransactionStatus as State
from v6_metrics import InvalidEvidence
from v6_focus_job import LOCK
import v6_report_priority as gate
import v6_recent_terms as terms
import v6_ad_host as host


class Priority(TestCase):
    def setUp(self):
        self.db=Mock(closed=False,autocommit=True)
        self.db.info.transaction_status=State.IDLE
        self.now=datetime(2026,12,18,5,24,tzinfo=timezone.utc)
        self.held=True
        self.calls=[]
        def execute(sql,args=None):
            if sql.startswith("SELECT clock_timestamp()"):
                return Mock(fetchone=lambda:(self.now,))
            self.assertEqual(sql,gate._HELD)
            self.assertEqual(args,(LOCK,))
            self.assertNotIn("pg_try",sql)
            self.assertNotIn("pg_advisory_unlock",sql)
            self.calls.append(sql)
            return Mock(fetchone=lambda:(self.held,))
        self.db.execute.side_effect=execute

    def test_release_resumes_with_no_transaction(self):
        paused=[]
        def step(n):
            self.assertEqual(self.db.info.transaction_status,State.IDLE)
            paused.append(n)
            if len(paused)==4:
                self.held=False
        self.assertTrue(gate.wait_for_product(self.db,pause=step))
        self.assertEqual(paused,[3]*4)
        self.assertEqual(len(self.calls),5)
        self.db.transaction.assert_not_called()

    def test_owner_who_never_releases_cannot_take_more_than_one_budget(self):
        paused=[]
        budget=[150]
        self.assertFalse(gate.wait_for_product(self.db,pause=paused.append,monotonic=lambda:1,budget=budget))
        self.assertEqual(len(paused),50)
        self.assertFalse(gate.wait_for_product(self.db,pause=paused.append,monotonic=lambda:1,budget=budget))
        self.assertEqual(sum(paused),150)
        self.assertEqual(budget,[0])

    def test_no_wait_during_reserved_periods_or_on_false_holder(self):
        for minute in [0,9,54,59]:
            self.now=self.now.replace(minute=minute)
            self.assertTrue(gate.wait_for_product(self.db,pause=self.fail))
        self.assertFalse(self.calls)
        self.now=self.now.replace(minute=44)
        self.held=False
        self.assertTrue(gate.wait_for_product(self.db,pause=self.fail))

    def test_mid_wait_hour_or_state_change(self):
        for stamp in [self.now.replace(hour=6),self.now.replace(minute=54)]:
            self.now=self.now.replace(hour=5,minute=24)
            self.assertFalse(gate.wait_for_product(self.db,pause=lambda n:setattr(self,'now',stamp)))
        for flag in (State.ACTIVE,State.INTRANS,State.INERROR):
            self.db.info.transaction_status=flag
            with self.assertRaises(InvalidEvidence):
                gate.wait_for_product(self.db,pause=self.fail)
        self.db.info.transaction_status=State.IDLE
        self.db.closed=True
        with self.assertRaises(InvalidEvidence):
            gate.wait_for_product(self.db,pause=self.fail)

    def test_capacity_rechecked_only_on_wait_and_preserves_limits(self):
        check=Mock(return_value='capacity')
        cb=gate.before_jobs(self.db,check)
        self.held=False
        self.assertIsNone(cb())
        check.assert_not_called()
        self.held=True
        wait=gate.wait_for_product
        def delayed(db,*,budget):
            return wait(db,budget=budget,pause=lambda _:setattr(self,'held',False))
        with patch.object(gate,'wait_for_product',side_effect=delayed):
            self.assertEqual(cb(),'capacity')
        check.assert_called_once_with(self.db)
        for field in ('data_reserve','database_limit'):
            with patch.object(host,'_capacity',side_effect=host._Stop(field)):
                self.assertEqual(host._after_product_wait(self.db),'capacity')

    def cycle(self,admit):
        self.seq=[]
        def task(name):
            def do(db,*,age):
                self.seq.append((age,name))
                return {'status':'committed' if age==0 else 'idle'}
            return do
        with patch.object(terms,'tick',task('words')),patch('v6_mcp_product.tick',task('product')),\
             patch('v6_mcp_brand.tick',task('brand')):
            self.pause=Mock()
            return terms.cycle_result(self.db,before_job=admit,pause=self.pause)

    def test_admission_before_next_job_and_before_log_supplement(self):
        for when in (0,1,4,8,9):
            permit=Mock(side_effect=[None]*when+['busy'])
            r=self.cycle(permit)
            self.assertEqual(len(self.seq),when)
            self.assertEqual(len(set(self.seq)),when)
            self.assertFalse(r.allow_operations)
            self.assertEqual(r.states[-1],'busy')
            self.assertEqual(r.delay,90)
            self.assertEqual(self.pause.call_count,min(3,when))
        permit=Mock(return_value=None)
        self.assertTrue(self.cycle(permit).allow_operations)
        self.assertEqual(permit.call_count,10)
        self.assertEqual(len(self.seq),9)
        self.assertEqual(self.pause.call_count,3)

    def test_guard_errors_do_not_advance_the_queue(self):
        with self.assertRaises(RuntimeError):
            self.cycle(Mock(side_effect=[None,RuntimeError("disconnected")]))
        self.assertEqual(self.seq,[(0,'words')])
        with self.assertRaises(InvalidEvidence):
            self.cycle(Mock(return_value="unrecognized"))
        self.assertEqual(self.seq,[])
