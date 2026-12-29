"""Offline checks of the #27 exception boundary and the serial collection queue."""
from datetime import date,timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

import v6_focus_api_ads as worker
import v6_schedule as live
import v6_queue as queue
from v6_metrics import bounds,InvalidEvidence
from w12_ad_dispatch import measured,ordered
from w12_hours import verify_batch

DAY=date(2026,12,27)
JOB=worker.Job(27,42,str(DAY),"3",campaign_ids=(4,))


def sample(g,h,**changes):
    row=dict(profile_id=3,campaign_id=4,group_id=g,hour=h,report_date=str(DAY),
             clicks=0,impressions=0,cost=Decimal("0.00"),orders=0,units=0,sales=Decimal("0.00"),
             same_orders=0,same_units=0,same_sales=Decimal("0.00"))
    row.update(changes)
    return row


def verify(rows):
    db=MagicMock()
    db.execute.return_value=list(enumerate(rows,1))
    return verify_batch(db,JOB,"fixture","captured",len(rows))


class Isolation(TestCase):
    def test_whole_group_quarantined_but_native_zero_survives(self):
        rows=[sample(8,0),sample(9,0),sample(8,5,impressions=-2),sample(9,5)]
        good,bad=verify(rows)
        self.assertEqual(good,[(2,rows[1]),(4,rows[-1])])
        self.assertEqual(bad,{("4","8"):(2,[[3,5,-2]])})
        self.assertEqual(rows[2]["impressions"],-2)

    def test_two_bad_groups_and_two_negative_hours_in_one_group(self):
        rows=[sample(8,1,impressions=-1),sample(8,2,impressions=-2),sample(10,1,impressions=-4)]
        good,bad=verify(rows)
        self.assertEqual(good,[])
        self.assertEqual(bad,{("4","8"):(2,[[1,1,-1],[2,2,-2]]),("4","10"):(1,[[3,1,-4]])})

    def test_a_negative_impression_never_masks_other_faults(self):
        for update in (dict(orders=-1),dict(orders=Decimal("0.2")),dict(profile_id=2),
                       dict(cost=-1),dict(clicks=-1),dict(sales=-1),dict(campaign_id=5),
                       dict(report_date="2026-12-28"),dict(hour=24),dict(impressions=-2**54),
                       dict(impressions=Decimal("-1.2")),dict(same_sales=None),dict(group_id="8")):
            with self.subTest(update=update),self.assertRaises(InvalidEvidence):
                row=sample(8,1,impressions=-2)
                row.update(update)
                verify([sample(9,1),row])
        with self.assertRaises(InvalidEvidence):
            verify([sample(8,1,impressions=-1),sample(8,1)])

    def test_recovered_pages_must_be_verified_and_kept(self):
        db=MagicMock()
        lease=SimpleNamespace(store_id="demo",task_key="key",run_id="run",page=1)
        db.execute.return_value.rowcount=1
        live._cleanup(db,lease,"batch",1,preserve=True)
        sql=db.execute.call_args.args[0]
        self.assertIn("o.body_sha256=p.page_sha256",sql)
        self.assertNotIn("DELETE",sql)
        db.execute.return_value.rowcount=0
        with self.assertRaises(InvalidEvidence):
            live._cleanup(db,lease,"batch",1,preserve=True)
        db.execute.return_value.rowcount=1
        live._cleanup(db,lease,"batch",1)
        self.assertIn("DELETE FROM v6.sys_product_inflight",db.execute.call_args.args[0])


class Dispatch(TestCase):
    def test_ready_staging_then_current_core_then_expiring_days_and_usable_endpoints(self):
        def item(n,age,why=None):
            job=next(worker._jobs(n,42,"3",DAY-timedelta(days=age)))
            task=worker._task("demo",job,bounds(DAY)[0],age)
            return worker._Item(job,task,age,"due",why)
        items=[item(1,2),item(6,0),item(9,2),item(5,2,"resume_staged_timeout"),item(3,1)]
        with patch.object(queue,"busy_endpoints",return_value={items[0].job.path}), \
             patch.object(queue,"reserve") as grant, measured() as metrics:
            order=[idx for idx,_ in ordered(MagicMock(),live.Policy(),items)]
        grant.assert_not_called()
        self.assertEqual(order,[3,1,2,4,0])
        self.assertEqual(metrics["rotations"],2)
        for name in ("network","database","quota_wait","preflight","validation"):
            self.assertIn(name,metrics)

    def test_manual_checkpoint_and_cooldown_are_not_reopened_by_dispatch(self):
        db=MagicMock()
        db.execute.return_value=[("/one",)]
        self.assertEqual(queue.busy_endpoints(db,"demo",6),{"/one"})
        sql,args=db.execute.call_args.args
        self.assertEqual(args,("demo",6,"demo"))
        self.assertIn("60 seconds",sql)
        self.assertNotIn("UPDATE",sql)
        with self.assertRaises(ValueError):
            queue.busy_endpoints(db,"demo",7)
