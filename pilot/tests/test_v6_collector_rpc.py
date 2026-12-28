"""The host check is read-only and lives inside the existing receipt transaction."""
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock,patch

from psycopg.pq import TransactionStatus as State
import v6_ad_host as host
import v6_lingxing_read as lx
from v6_store import connect


class Preflight(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("v6_mcp_cooldown.check",return_value=None))
        self.db=MagicMock(closed=False)
        self.db.info=SimpleNamespace(transaction_status=State.INTRANS,backend_pid=12)
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.client=object.__new__(lx.Reader)
        self.client._headers={}
        self.client._client=MagicMock()
        self.client._seq=0

    def invoke(self):
        return self.client._rpc("notifications/initialized",{},True)

    def test_scope_resets_even_after_failure(self):
        self.invoke()
        with lx.checked_requests(lambda:host._check_request(self.db,"reports")):
            self.invoke()
            with self.assertRaisesRegex(RuntimeError,"db gone"):
                with lx.checked_requests(lambda:(_ for _ in ()).throw(RuntimeError("db gone"))):
                    self.invoke()
            self.invoke()
        self.invoke()
        self.assertEqual(self.client._client.open.call_count,4)
        self.assertEqual(self.db.execute.call_count,2)
        for call in self.db.execute.call_args_list:
            sql,args=call.args
            self.assertTrue(sql.strip().startswith('SELECT'))
            self.assertEqual(args,(12,host.DATABASE,host.LOGIN,'ruiyi-ads-reports'))
        self.db.commit.assert_not_called()
        self.db.rollback.assert_not_called()
        self.assertIsNone(lx._BEFORE_RPC.get())

    def test_unusable_connection_never_sends(self):
        with lx.checked_requests(lambda:host._check_request(self.db,"timing")):
            for state in (State.INERROR,State.ACTIVE,State.UNKNOWN):
                self.db.info.transaction_status=state
                with self.assertRaises(host._Stop):
                    self.invoke()
            self.db.closed=True
            self.db.info.transaction_status=State.IDLE
            with self.assertRaises(host._Stop):
                self.invoke()
            self.db.execute.assert_not_called()
            self.db.closed=False
            self.db.info.transaction_status=State.INTRANS
            self.db.execute.return_value.fetchone.return_value=(False,)
            with self.assertRaises(host._Stop):
                self.invoke()
            self.db.execute.side_effect=RuntimeError("database lost")
            with self.assertRaisesRegex(RuntimeError,"database lost"):
                self.invoke()
        self.client._client.open.assert_not_called()
        self.assertEqual(self.client._seq,0)

    def test_idle_does_not_start_a_transaction(self):
        self.db.info.transaction_status=State.IDLE
        with lx.checked_requests(lambda:host._check_request(self.db,"timing")):
            self.invoke()
        self.db.execute.assert_not_called()
        self.client._client.open.assert_called_once()

    def test_only_live_managed_workers(self):
        with patch.object(host,"_runtime",return_value=10),patch.object(host,"_host",return_value="test"),\
             patch.object(host,"_open",return_value=self.db),patch.object(host,"_verify"),\
             patch.object(host,"_capacity"),patch.dict(os.environ,{}):
            self.db.__enter__.return_value=self.db
            for name in ("reports","timing","history","check"):
                with host.host_connection(name):
                    self.assertEqual(callable(lx._BEFORE_RPC.get()),name in ("reports","timing"))
                self.assertIsNone(lx._BEFORE_RPC.get())


@unittest.skipUnless(os.environ.get("RUIYI_V6_INTEGRATION_DSN"),"isolated test database required")
class LiveGuard(unittest.TestCase):
    def test_short_idle_budget_survives_rpc_sequence_without_visibility(self):
        from test_v6_focus_schema import _target
        dsn=os.environ["RUIYI_V6_INTEGRATION_DSN"]
        name=_target(dsn)
        with connect(dsn) as db, connect(dsn) as reader:
            self.assertEqual(db.info.dbname,name)
            self.assertNotEqual(name,"ruiyi")
            with patch.object(host,"DATABASE",name),patch.object(host,"LOGIN",db.info.user):
                with db.transaction(force_rollback=True):
                    db.execute("SET LOCAL application_name='ruiyi-ads-reports'")
                    db.execute("SET LOCAL idle_in_transaction_session_timeout='1800ms'")
                    db.execute("CREATE TABLE public.test_ry_rpc_round (x int)")
                    for _ in range(4):
                        time.sleep(.55)
                        host._check_request(db,"reports")
                        self.assertEqual(db.info.transaction_status,State.INTRANS)
                        self.assertEqual(reader.execute("SELECT to_regclass('public.test_ry_rpc_round')").fetchone(),(None,))
                    with self.assertRaises(host._Stop):
                        host._check_request(db,"timing")
                self.assertEqual(db.execute("SELECT to_regclass('public.test_ry_rpc_round')").fetchone(),(None,))
