"""One-shot scheduling for inspected non-overlapping PT report gaps; no system calls."""
from copy import deepcopy
from datetime import date,datetime,timedelta,timezone
import importlib.util
from pathlib import Path
from unittest import TestCase


loader=importlib.util.spec_from_file_location("queue_history",Path(__file__).resolve().parents[1]/
                                             "ops"/"v6-ads-host"/"queue_history.py")
queue=importlib.util.module_from_spec(loader)
loader.loader.exec_module(queue)


class WindowPlans(TestCase):
    def setUp(self):
        self.first=date(2025,12,22)
        self.start=datetime(2026,12,21,5,27,tzinfo=timezone.utc)
        self.now=self.start-timedelta(minutes=30)
        self.data={"status":"plan","windows":[dict(first=str(self.first+timedelta(days=i*32)),
                   last=str(self.first+timedelta(days=i*32+31)),states={"missing":96},
                   storage="ready",total_scopes=96,jobs_this_run=96,eligible=96,
                   unavailable_ids=[],unapproved_variants={},recovery_count=0,plan_sha256=str(i)*64)
                   for i in range(10)]}

    def test_closed_windows_stop_and_share_no_auth_data(self):
        jobs=queue.prepare(self.data,self.start,self.now)
        self.assertEqual(len(set(n for n,t,args in jobs)),10)
        self.assertEqual(jobs[-1][1],self.start+timedelta(hours=4,minutes=16))
        for i,(name,tick,args) in enumerate(jobs):
            self.assertIn(tick.minute,(27,43))
            self.assertEqual(args[-4:],["--fill",self.data["windows"][i]["first"],
                             self.data["windows"][i]["last"],str(i)*64])
            self.assertIn("--property=PrivateTmp=yes",args)
            self.assertIn("--property=TimeoutStartSec=845s",args)
            self.assertTrue(all("X-Mcp-Key" not in arg and "postgresql://" not in arg for arg in args))
            if i:
                self.assertGreater(tick-jobs[i-1][1],timedelta(seconds=880))

    def test_invalid_ranges_storage_and_digest_do_not_start_any_timer(self):
        for k,v in (("storage","blocked"),("states",{"missing":95,"empty":1}),
                    ("unavailable_ids",[41]),("unapproved_variants",{"10":["keyword"]}),
                    ("recovery_count",1),("plan_sha256","-0010"),("jobs_this_run",99),
                    ("first","2025-12-22"),("last","2026-01-30")):
            data=deepcopy(self.data)
            data["windows"][1][k]=v
            with self.subTest(field=k),self.assertRaises(ValueError):
                queue.prepare(data,self.start,self.now)
        for start in (self.start-timedelta(hours=1),self.start.replace(minute=6),
                      self.start.replace(minute=22),self.start.replace(second=1)):
            with self.assertRaises(ValueError):queue.prepare(self.data,start,self.now)
