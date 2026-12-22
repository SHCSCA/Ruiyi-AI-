"""Two real local PG sessions, two fake provider calls. No ad endpoints."""
import os
import threading
from datetime import timedelta
from unittest import TestCase,skipUnless
from unittest.mock import patch

from test_v6_focus_schema import _target
from v6_store import connect
from v6_metrics import PT
import v6_history_gate as gate
from v6_focus_sp import parameters as product
from v6_group_words import parameters as words


@skipUnless(os.environ.get("RUIYI_V6_INTEGRATION_DSN"),"isolated test database required")
class Trigger(TestCase):
    def test_advisory_slot_orders_two_feeds_and_releases_after_exception(self):
        dsn=os.environ["RUIYI_V6_INTEGRATION_DSN"]
        name=_target(dsn)
        profile="2345678"
        with connect(dsn) as left,connect(dsn) as right:
            self.assertEqual(left.info.dbname,name)
            self.assertEqual(right.info.dbname,name)
            self.assertNotEqual(left.info.backend_pid,right.info.backend_pid)
            day=gate._clock(left).astimezone(PT).date()-timedelta(days=4)
            start=threading.Event()
            again=threading.Event()
            done=threading.Event()
            trace=[]
            errors=[]
            class Fake:
                def _tool(self,verb,body):
                    if body["toolId"]==gate.AD_PRODUCT:
                        trace.append("product")
                        start.set()
                        if not again.wait(8):
                            raise AssertionError("missing waiter")
                        trace.append("failed")
                        raise OSError("synthetic")
                    trace.append("words")
                    return b'safe',{}
            def delay(seconds):
                if seconds==0.5:
                    again.set()
                    done.wait(.1)
            def first():
                try:
                    a._tool("action",dict(toolId=gate.AD_PRODUCT,params=product(profile,day,1,"B0QA000014")))
                except OSError:
                    pass
                except Exception as exc:
                    errors.append(type(exc).__name__)
                finally:
                    done.set()
            with patch.object(gate,"bound",return_value=("GOTONOVO-US",42,profile)):
                a,b=[gate.SerialReader(db,Fake,pause=delay) for db in (left,right)]
                a._reader=Fake()
                b._reader=Fake()
                t=threading.Thread(target=first)
                t.start()
                try:
                    self.assertTrue(start.wait(8))
                    self.assertEqual(b._tool("action",dict(toolId=gate.TERM,params=words(profile,day,1,"55","66"))),(b"safe",{}))
                finally:
                    t.join(timeout=10)
                self.assertFalse(t.is_alive())
                self.assertFalse(errors)
                self.assertEqual(trace,["product","failed","words"])
            self.assertEqual(right.execute("""SELECT count(*) FROM pg_locks WHERE pid=ANY(%s::int[])
                AND locktype='advisory'""",([left.info.backend_pid,right.info.backend_pid],)).fetchone(),(0,))
