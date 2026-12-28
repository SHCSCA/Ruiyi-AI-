"""Operator request is ledger-only. The existing worker owns the ad writes."""
from datetime import timedelta
from decimal import Decimal
from unittest import TestCase,skipUnless
from unittest.mock import patch

import v6_sp_paging_review as op
from v6_metrics import InvalidEvidence
from v6_store import connect
import test_v6_history_worker as fx

SCOPE=fx.FIXTURE_SCOPE

@skipUnless(fx.DSN,"requires an isolated PostgreSQL cluster")
class Review(TestCase):
    def setUp(self):
        env=fx.RecoveryState()
        self.addCleanup(env.doCleanups)
        env.setUp()
        self.env=env
        self.db,self.day=env.db,env.day
        self.enterContext(patch.object(op.gaps,"_scope",return_value=SCOPE))
        self.ctx=fx.worker.current(self.db)
        self.enterContext(patch.object(op,"current",return_value=self.ctx))
        self.enterContext(patch.object(op.gaps,"_control",return_value=Decimal('2583.49')))
        self.present=self.enterContext(patch.object(op.gaps,'ad_days',return_value={self.day:{'state':'missing'}}))
        self.enterContext(patch.object(op.gaps,'_capacity'))
        self.enterContext(patch.object(fx.worker,"Reader",side_effect=AssertionError('no provider')))
        self.runner=self.enterContext(connect(fx.DSN))
        self.runner.execute("set application_name='ruiyi-ads-history'")
        self.runner.execute("set statement_timeout='2s'")
        self.db.execute("SET LOCAL statement_timeout='3s'")
        fx.worker.lock(self.runner)

    def record(self,reason):
        op.events.record(self.db,SCOPE,self.day,'sp','started' if reason=='collecting' else 'held',reason)

    def fail_page(self,reason='product_page_drift'):
        self.record('collecting')
        self.record(reason)

    def test_worker_exclusive_and_operator_day_lock(self):
        self.fail_page()
        name=f"ruiyi:ad-recovery:{SCOPE[0]}:{SCOPE[2]}:sp:{self.day}"
        self.runner.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))",(name,))
        with self.assertRaisesRegex(InvalidEvidence,"review_busy"):
            op._request(self.db,self.day,True)
        self.runner.close()
        with self.assertRaisesRegex(InvalidEvidence,"history_worker_not_running"):
            op._request(self.db,self.day,True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM lx_source.report_recovery_attempt").fetchone(),(2,))

    def test_only_eligible_day_and_only_one_submission(self):
        self.fail_page()
        self.assertEqual(op._request(self.db,self.day,False)["status"],"eligible")
        self.assertEqual(op._request(self.db,self.day,True)["status"],"requested")
        self.assertEqual(op._request(self.db,self.day,True)["status"],"not_eligible")
        p=fx.worker.plan(self.db,self.day,self.day,('sp',))
        self.assertFalse(p["blocked"] or p["unknown"] or p["pending"])
        self.assertEqual(len(p["delayed"]),1)
        with patch.object(op.gaps,"_stamp",return_value=p["now"]+timedelta(seconds=8)) as clock:
            if clock.return_value.date()==p["now"].date():
                self.assertEqual(fx.worker.plan(self.db,self.day,self.day,('sp',))["pending"],[(self.day,'sp')])
        self.fail_page()
        self.assertEqual(op._request(self.db,self.day,True)["status"],"not_eligible")
        self.assertEqual(self.db.execute("""select count(*) from lx_source.report_recovery_attempt
                    where state='retry' and reason='sp_pagination_review'""").fetchone(),(1,))
        self.assertEqual(self.db.execute("select count(*) from lx_source.product_day_batch").fetchone(),(0,))

    def test_no_restart_on_an_ambiguous_or_unrelated_failure(self):
        for reasons in ((),("collecting",),("collecting","permission"),("collecting","incomplete_recovery_summary"),
                        ("collecting","product_page_drift","collecting"),("product_page_drift",),
                        ("collecting","collecting","product_page_drift")):
            with self.db.transaction(force_rollback=True):
                for reason in reasons:
                    self.record(reason)
                self.assertEqual(op._request(self.db,self.day,True)["status"],"not_eligible")
        self.fail_page()
        for state in ('ready','empty','pending','unavailable','invalid','partial'):
            self.present.return_value={self.day:{'state':state}}
            self.assertEqual(op._request(self.db,self.day,True)["status"],"preserved")
        self.present.return_value={self.day:{'state':'missing'}}
        with patch.object(op.gaps,"_absent",return_value=False):
            self.assertEqual(op._request(self.db,self.day,True)["status"],"preserved")
        with patch.object(op.events,"latest",side_effect=InvalidEvidence("readback")):
            with self.assertRaisesRegex(InvalidEvidence,"readback"):
                op._request(self.db,self.day,True)
        self.assertEqual(self.db.execute("select count(*) from lx_source.report_recovery_attempt").fetchone(),(2,))
