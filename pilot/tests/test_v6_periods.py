"""Independent closed-day and period controls on isolated PostgreSQL fixtures."""
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch, MagicMock
import unittest

from test_v6_store import DSN, STORE, SID, item, page
from v6_metrics import InvalidEvidence, PT, bounds
import v6_periods as controls
import v6_queue as queue
from v6_reconcile import compare_repeated_day
from v6_release import append, head, install as install_release, product_scope
from v6_store import connect, install, ingest

CTX = dict(store_id=STORE, scope_id=product_scope(SID), stage="preview", sid=SID)
DAY = timedelta(days=1)


class Plan(unittest.TestCase):
    def test_local_midnight_dst_and_restart(self):
        for current in (date(2026,3,8), date(2026,11,1)):
            start,end = bounds(current)
            release = dict(closed_through=current-DAY,first=current-30*DAY,
                           batches={current-i*DAY: f"{i:064x}" for i in range(1,31)})
            jobs = controls.planned(CTX,release,start)
            self.assertEqual(controls.planned(CTX,release,end-timedelta(seconds=1)),jobs)
            self.assertEqual(len({j.scope_id for j in jobs}),3)
            self.assertTrue(all(start<j.slot<end and j.report_date==current-DAY for j in jobs))
            self.assertEqual(controls.planned(CTX,release,end),[])
            self.assertEqual(controls.planned(CTX,dict(release,first=current-7*DAY),start),jobs[:2])
            self.assertNotEqual(controls.domain(CTX,7), controls.domain(dict(CTX,stage="verified"),7))
        for bad in (True,0,8,31):
            with self.assertRaises(InvalidEvidence):
                controls.domain(CTX,bad)


@unittest.skipUnless(DSN,"isolated PG required")
class Recheck(unittest.TestCase):
    def setUp(self):
        self.db = db = connect(DSN)
        self.addCleanup(db.close)
        self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
        self.enterContext(db.transaction(force_rollback=True))
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        install(db,STORE,SID)
        queue.install(db)
        install_release(db)
        self.now = db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT)
        self.last = self.now.date()-2*DAY
        batches = {}
        for i in range(7):
            day = self.last - i*DAY
            pair = [ingest(db,STORE,SID,[page([item("B012345678")],day=str(day),
                        at=(self.now-timedelta(seconds=age)).isoformat())])["batch"] for age in (120,60)]
            self.assertEqual(compare_repeated_day(db,STORE,*pair)["outcome"],"matched")
            batches[day] = pair[0]  # the newer control must never replace the published daily row
        self.release = append(db,STORE,CTX["scope_id"],batches)

    def execute_case(self,n,amount="0",stale=False):
        db = self.db
        requested = controls.task(CTX,self.last,n,release=self.release)
        queue.enqueue(db,requested)
        lease, length = controls.due(db,CTX)
        self.assertEqual(length,n)
        observed = (self.now if stale else db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(PT))
        value = str(Decimal("2.015")*n)
        row = dict(item("B012345678"),spend=value,ads_sp_cost=value,amount=amount)
        sample = page([row],day=str(self.last-(n-1)*DAY),end_date=str(self.last),at=observed.isoformat())
        with patch.object(controls,"stream",return_value=[sample]), \
             patch.object(controls,"api_session",return_value=nullcontext(MagicMock())):
            result = controls.run(db,CTX,lease,n,connector="relay",egress="unused")
        self.assertEqual(head(db,STORE,CTX["scope_id"]),self.release)
        self.assertEqual(queue.status(db,STORE,requested.task_key)["status"],result["status"])
        self.assertIsNone(controls.due(db,CTX))
        return result

    def test_mismatch_kept_separate(self):
        result = self.execute_case(1,"10")
        self.assertEqual((result["status"],result["state"]),("captured","different"))

    def test_exact_day_control(self):
        result = self.execute_case(1)
        self.assertEqual((result["status"],result["state"]),("checked","matched"))

    def test_exact_manifest_control(self):
        result = self.execute_case(7)
        self.assertEqual(result.get("state"),"matched",result)

    def revise_day(self):
        day = self.last - 3*DAY
        pair = [ingest(self.db,STORE,SID,[page([item("B012345678")],day=str(day),
                    at=(self.now-timedelta(seconds=age)).isoformat())])["batch"] for age in (45,30)]
        self.assertEqual(compare_repeated_day(self.db,STORE,*pair)["outcome"],"matched")
        self.release = append(self.db,STORE,CTX["scope_id"],{day:pair[0]})

    def test_revision_can_complete_again_in_same_slot_without_touching_previous_proof(self):
        before = self.release
        first = self.execute_case(7)
        self.revise_day()
        second = self.execute_case(7)
        self.assertEqual((first["status"],second["status"]),("checked","checked"))
        self.assertNotEqual(first["task"],second["task"])
        self.assertNotEqual(first["batch"],second["batch"])
        self.assertEqual(head(self.db,STORE,CTX["scope_id"],release_id=first["release"]),before)
        for result in (first,second):
            self.assertEqual(queue.status(self.db,STORE,result["task"])["batch_id"],result["batch"])
            inputs, = self.db.execute("""SELECT inputs FROM v6.sys_reconciliation
                 WHERE store_id=%s AND kind='period_v1' AND inputs->>'reference'=%s""",
                 (STORE,result["batch"])).fetchone()
            self.assertEqual(inputs["release_id"],result["release"])

    def test_unbound_and_superseded_pending_tasks_retire_without_network(self):
        old = controls.task(CTX,self.last,7,release=self.release)
        manual = controls.task(CTX,self.last,7)
        queue.enqueue_many(self.db,[old,manual])
        self.revise_day()
        with patch.object(controls,"api_session") as api:
            for expected in (old,manual):
                lease,length = controls.due(self.db,CTX)
                self.assertEqual(lease.task_key,expected.task_key)
                controls.run(self.db,CTX,lease,length,connector=None,egress=None)
                status = queue.status(self.db,STORE,expected.task_key)
                self.assertEqual((status["status"],status["reason"],status["batch_id"]),
                                 ("failed","superseded",None))
            api.assert_not_called()
        self.assertEqual(self.execute_case(7)["status"],"checked")

    def test_old_observation_cannot_attest_release(self):
        result = self.execute_case(7,stale=True)
        self.assertEqual((result["status"],result["reason"]),("retry","validation"))
