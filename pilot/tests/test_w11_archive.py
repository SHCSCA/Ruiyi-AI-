"""The immutable file chain is independent of the live refresh transport."""
from datetime import date,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import json

from v6_metrics import InvalidEvidence,PT,bounds
from v6_store import digest
from w11_archive import index,store,restore
from w11_close import plan

SCOPE=("GOTONOVO-US",123,"456")
DAY=timedelta(days=1)


class Archive(TestCase):
    def test_roundtrip_crash_resume_idempotence_and_corruption(self):
        root=Path(self.enterContext(TemporaryDirectory())).resolve()
        day=date(2026,12,28)
        at=bounds(day)[0]+timedelta(minutes=1)
        first=b'{"one":1.0000}\r\n'
        last=b'{"two":2.500}'
        key=store(root,SCOPE,day,at,2,1,None,first)
        orphan=store(root,SCOPE,day,at+timedelta(minutes=1),3,1,key,b"uncommitted")
        stamp=at+timedelta(minutes=15)
        current=store(root,SCOPE,day,stamp,3,1,key,last)
        self.assertEqual(store(root,SCOPE,day,stamp,3,1,key,last),current)
        self.assertEqual(restore(root,SCOPE,day,key)[1],first)
        self.assertEqual(restore(root,SCOPE,day,current)[1],last)
        seal=index(root,SCOPE,day,digest("final"),current,2)
        self.assertEqual(index(root,SCOPE,day,digest("final"),current,2),seal)
        data=(root/f"{day}.index.json").read_bytes()
        self.assertEqual(seal,(digest(data),len(data)))
        self.assertEqual([e["member_sha256"] for e in json.loads(data)["entries"]],[key,current])
        self.assertEqual(restore(root,SCOPE,day,orphan)[1],b"uncommitted")
        for bad in ("../",None,"abc"):
            with self.assertRaises(InvalidEvidence):
                restore(root,SCOPE,day,bad)
        with self.assertRaises(InvalidEvidence):
            restore(root,("GOTONOVO-US",999,"456"),day,key)
        with self.assertRaises(InvalidEvidence):
            index(root,SCOPE,day,digest("final"),current,1)
        (root/str(day)/(key+".json.gz")).write_bytes(b"corrupt test fixture")
        with self.assertRaises(InvalidEvidence):
            restore(root,SCOPE,day,key)

    def test_only_cross_midnight_advances_calendar(self):
        for day,hours in ((date(2026,3,8),23),(date(2026,11,1),25)):
            lo,hi=bounds(day)
            self.assertEqual(hi-lo,timedelta(hours=hours))
            self.assertEqual((hi-timedelta(minutes=1)).astimezone(PT).strftime("%H:%M"),"23:59")
            prior=dict(last=day,closed_through=day-DAY,batches={day:"a"})
            self.assertEqual(plan(prior,day),[])
            self.assertEqual(plan(prior,day+2*DAY),[day,day+DAY,day+2*DAY])
            with self.assertRaises(InvalidEvidence):
                plan(prior,day-DAY)
            with self.assertRaises(InvalidEvidence):
                plan(prior,day+366*DAY)
