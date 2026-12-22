"""Synthetic clocks and two simulated PG sessions. No real Reader or database."""
from datetime import date,timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

from psycopg.pq import TransactionStatus

import v6_focus_sp as child
import v6_group_roster as roster
import v6_group_words as terms
import v6_history_gate as gate
from v6_metrics import InvalidEvidence,bounds


PROFILE="35011"
SCOPE=("GOTONOVO-US",13,PROFILE)
TODAY=date(2026,12,16)
NOW=bounds(TODAY)[0]+timedelta(hours=8,minutes=36)
DAY=TODAY-timedelta(days=7)
ASIN="B0QA000014"


def action(tool=gate.AD_PRODUCT,*,mode="child",day=DAY,profile=PROFILE):
    query=(child.parameters(profile,day,1,ASIN) if mode=="child" else
           (terms if tool==gate.TERM else roster).parameters(profile,day,1,"50","70"))
    return dict(toolId=tool,params=query)


class Session:
    """One shared exclusive key and independent simulated transaction states."""
    def __init__(self,pool):
        self.pool=pool
        self.autocommit=True
        self.closed=False
        self.info=SimpleNamespace(transaction_status=TransactionStatus.IDLE,dbname="ruiyi")
        self.locks=0
        self.unlocks=0
        self.tries=0
        self.lost=False

    def execute(self,sql,params=None):
        def result(value):
            return SimpleNamespace(fetchone=lambda:(value,))
        if "clock_timestamp()" in sql:
            return result(self.pool.now)
        if "lx_source.binding" in sql:
            return SimpleNamespace(fetchall=lambda:[self.pool.scope])
        if params!=(gate.LOCK,):
            raise AssertionError("a live collector key was touched")
        if sql==gate._TRY:
            self.tries+=1
            if self.pool.owner is self:
                return result(None)
            if self.pool.owner is not None:
                return result(False)
            self.locks+=1
            self.pool.owner=self
            return result(True)
        if sql==gate._RELEASE:
            if self.pool.owner is not self:
                raise AssertionError("attempt to release another session")
            self.unlocks+=1
            self.pool.owner=None
            return result(not self.lost)
        raise AssertionError("unexpected SQL")


class SerialReader(TestCase):
    def setUp(self):
        self.pool=SimpleNamespace(now=NOW,scope=SCOPE,owner=None)
        self.db=Session(self.pool)
        self.timeline=[]
        self.pause=Mock(side_effect=self.advance)
        self.reader=Mock(spec=["schema","_tool"])
        self.reader.schema.side_effect=lambda key:self.outbound("schema",{"properties":{key:{}}})
        self.reader._tool.side_effect=lambda *args:self.outbound("action",(b"original",{"ok":True}))
        self.factory=Mock(side_effect=lambda:self.outbound("init",self.reader))
        self.check=Mock(side_effect=lambda:self.outbound("gate",True))
        self.api=gate.SerialReader(self.db,self.factory,self.pause,gate=self.check)

    def advance(self,seconds):
        self.assertEqual(self.db.info.transaction_status,TransactionStatus.IDLE)
        self.timeline.append(("pause",seconds,self.pool.owner))
        self.pool.now+=timedelta(seconds=seconds)

    def outbound(self,event,value):
        self.assertIs(self.pool.owner,self.db)
        self.timeline.append((event,self.pool.now))
        return value

    def test_lazy_handshake_contract_cache_and_pre_request_cooldown(self):
        self.factory.assert_not_called()
        self.assertEqual(self.db.tries,0)
        self.assertEqual(self.timeline,[])
        schema=self.api.schema(gate.AD_PRODUCT)
        self.assertEqual(self.db.unlocks,self.db.locks)
        self.assertIsNone(self.pool.owner)
        schema.clear()
        before=(self.db.tries,self.pause.call_count,self.check.call_count)
        self.assertTrue(self.api.schema(gate.AD_PRODUCT)["properties"])
        self.assertEqual((self.db.tries,self.pause.call_count,self.check.call_count),before)
        self.api.schema(gate.TERM)
        self.factory.assert_called_once()
        self.assertEqual(self.reader.schema.call_count,2)
        for obj in (action(),action(mode="roster"),action(gate.TERM,mode="words")):
            output=self.api._tool("action",obj)
            self.assertEqual(output,(b"original",{"ok":True}))
            self.reader._tool.assert_called_with("action",obj)
            self.assertEqual(self.timeline[-1],("action",self.pool.now))
            self.assertIsNone(self.pool.owner)
        self.assertEqual(self.db.locks,self.db.unlocks)
        self.assertEqual(self.pause.call_count,self.db.locks)
        self.assertEqual(self.check.call_count,self.db.locks)
        for i,(name,*_) in enumerate(self.timeline):
            if name in ("init","schema","action"):
                self.assertEqual(self.timeline[i-2],("pause",1.5,self.db))
                self.assertEqual(self.timeline[i-1][0],"gate")

    def test_one_shared_key_keeps_the_other_lane_out_until_release(self):
        other=Session(self.pool)
        other_reader=Mock()
        other_factory=Mock(return_value=other_reader)
        waiting=Mock()
        rival=gate.SerialReader(other,other_factory,waiting)
        def call(method,params):
            self.assertIs(self.pool.owner,self.db)
            with self.assertRaisesRegex(InvalidEvidence,"history_gate_busy"):
                rival.schema(gate.TERM)
            self.assertEqual(sum(c.args[0] for c in waiting.call_args_list),30)
            self.assertEqual(other.tries,61)
            self.assertEqual(other.unlocks,0)
            self.assertIs(self.pool.owner,self.db)
            other_factory.assert_not_called()
            return b"page",{}
        self.reader._tool.side_effect=call
        self.api._tool("action",action())
        self.assertIsNone(self.pool.owner)
        rival.schema(gate.TERM)
        other_factory.assert_called_once()
        self.assertEqual(other.locks,other.unlocks)

    def test_lock_contention_sleeps_then_rechecks_before_contact(self):
        self.pool.owner=Session(self.pool)
        def pause(seconds):
            self.advance(seconds)
            if seconds==0.5:
                self.pool.owner=None
        self.pause.side_effect=pause
        self.check.side_effect=None
        self.check.return_value=False
        with self.assertRaisesRegex(InvalidEvidence,"history_slot_changed"):
            self.api.schema(gate.TERM)
        self.assertEqual([c.args[0] for c in self.pause.call_args_list],[0.5,1.5])
        self.assertIsNone(self.pool.owner)
        self.factory.assert_not_called()
        self.assertEqual((self.db.locks,self.db.unlocks),(1,1))

    def test_any_transaction_before_or_during_wait_stops_immediately(self):
        for attr,value in (("autocommit",False),("closed",True)):
            with patch.object(self.db,attr,value),self.assertRaisesRegex(InvalidEvidence,"history_idle_required"):
                self.api.schema(gate.TERM)
        with patch.object(self.db.info,"transaction_status",TransactionStatus.INTRANS),self.assertRaises(InvalidEvidence):
            self.api.schema(gate.TERM)
        self.pause.assert_not_called()
        self.assertEqual(self.db.tries,0)
        def enter_transaction(seconds):
            self.db.info.transaction_status=TransactionStatus.INTRANS
        self.pause.side_effect=enter_transaction
        self.pool.owner=Session(self.pool)
        with self.assertRaisesRegex(InvalidEvidence,"history_idle_required"):
            self.api.schema(gate.TERM)
        self.pause.assert_called_once_with(0.5)
        self.pool.owner=None
        self.db.info.transaction_status=TransactionStatus.IDLE
        with self.assertRaisesRegex(InvalidEvidence,"history_idle_required"):
            self.api.schema(gate.TERM)
        self.assertIsNone(self.pool.owner)
        self.assertEqual(self.db.unlocks,1)
        self.factory.assert_not_called()

    def test_nested_session_is_not_a_reentrant_permit(self):
        self.pool.owner=self.db
        with self.assertRaisesRegex(InvalidEvidence,"history_gate_busy"):
            self.api.schema(gate.TERM)
        self.pause.assert_not_called()
        self.assertIs(self.pool.owner,self.db)
        self.assertEqual(self.db.unlocks,0)

    def test_no_raw_retry_and_every_exception_releases_the_lock(self):
        self.factory.side_effect=InvalidEvidence("mcp_connection_failed")
        with self.assertRaisesRegex(InvalidEvidence,"mcp_connection_failed"):
            self.api.schema(gate.TERM)
        self.factory.assert_called_once()
        self.assertIsNone(self.pool.owner)
        self.factory.side_effect=None
        self.factory.return_value=self.reader
        self.reader.schema.side_effect=RuntimeError("schema")
        with self.assertRaisesRegex(RuntimeError,"schema"):
            self.api.schema(gate.TERM)
        self.reader.schema.assert_called_once()
        self.reader._tool.side_effect=InvalidEvidence("mcp_tool_unavailable")
        with self.assertRaisesRegex(InvalidEvidence,"mcp_tool_unavailable"):
            self.api._tool("action",action(gate.TERM,mode="words"))
        self.reader._tool.assert_called_once()
        self.check.side_effect=InvalidEvidence("history_near_capacity")
        with self.assertRaisesRegex(InvalidEvidence,"history_near_capacity"):
            self.api._tool("action",action())
        self.pause.side_effect=RuntimeError("interrupted")
        with self.assertRaisesRegex(RuntimeError,"interrupted"):
            self.api.schema(gate.AD_PRODUCT)
        self.reader._tool.assert_called_once()
        self.assertIsNone(self.pool.owner)
        self.assertEqual(self.db.unlocks,self.db.locks)

    def test_input_scope_is_exact_before_a_reader_can_be_constructed(self):
        for tool in ("ad_campaign_report","ad_operation_log_standard",None):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_history_action"):
                self.api.schema(tool)
        for body in (action(),action(mode="roster"),action(gate.TERM,mode="words")):
            extra=dict(body,override=True)
            invalid=[{},extra,dict(body,toolId="unknown"),dict(body,params={})]
            for key in body["params"]:
                values=body["params"].copy()
                del values[key]
                invalid.append(dict(body,params=values))
            for update in (dict(page=True),dict(report_date="2026-12-01 - 2026-12-02"),dict(parent_asin=["extra"]),
                           dict(search_text="B0ZZZZZZZZ"),dict(with_ring=0),dict(campaign_id=[1]),
                           dict(ad_group_id=1),dict(extra=True)):
                invalid.append(dict(body,params=dict(body["params"],**update)))
            for bad in invalid:
                with self.assertRaisesRegex(InvalidEvidence,"invalid_history_action"):
                    self.api._tool("action",bad)
            with self.assertRaisesRegex(InvalidEvidence,"invalid_history_action"):
                self.api._tool("help",body)
        self.assertEqual(self.db.tries,0)
        self.factory.assert_not_called()
        self.pause.assert_not_called()

    def test_bounds_rechecked_after_wait_and_after_handshake(self):
        for age in (0,1,2,366):
            with self.assertRaisesRegex(InvalidEvidence,"outside_recovery_window"):
                self.api._tool("action",action(day=TODAY-age*timedelta(days=1)))
        self.factory.assert_not_called()
        with self.assertRaisesRegex(InvalidEvidence,"history_profile_mismatch"):
            self.api._tool("action",action(profile="22"))
        self.assertIsNone(self.pool.owner)
        self.factory.assert_not_called()
        self.pool.now=bounds(TODAY)[1]-timedelta(seconds=1)
        with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
            self.api._tool("action",action())
        self.factory.assert_not_called()
        self.pool.now=NOW
        self.check.side_effect=[True,False]
        with self.assertRaisesRegex(InvalidEvidence,"history_slot_changed"):
            self.api.schema(gate.TERM)
        self.factory.assert_called_once()
        self.reader.schema.assert_not_called()
        self.assertIsNone(self.pool.owner)

    def test_mutating_an_approved_group_while_waiting_cannot_reroute(self):
        obj=action(gate.TERM,mode="words")
        def changed():
            obj["params"]["ad_group_id"]="99"
        self.check.side_effect=changed
        with self.assertRaisesRegex(InvalidEvidence,"invalid_history_action"):
            self.api._tool("action",obj)
        self.reader._tool.assert_not_called()
        self.assertIsNone(self.pool.owner)

    def test_lock_loss_stops_without_any_automatic_replay(self):
        self.db.lost=True
        with self.assertRaisesRegex(InvalidEvidence,"history_gate_lock_lost"):
            self.api.schema(gate.TERM)
        self.factory.assert_called_once()
        self.reader.schema.assert_not_called()
        self.assertEqual(self.db.tries,1)
