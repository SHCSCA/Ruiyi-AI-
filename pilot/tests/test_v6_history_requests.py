"""A transient retry starts a new adapter, repeats the checks and stays on one task."""
from unittest import TestCase
from unittest.mock import Mock,patch
from v6_metrics import InvalidEvidence
from v6_history_requests import Requests


class Recover(TestCase):
    def setUp(self):
        self.gate=Mock()
        self.messages=[]
        self.pause=Mock()
        self.transport=self.enterContext(patch("v6_history_requests._transport",side_effect=lambda *_:object()))
        self.requests=Requests(None,None,None,self.pause,None,self.messages.append)

    def test_transient_only_resets_session_and_rechecks_priority(self):
        action=Mock(side_effect=[InvalidEvidence("mcp_tool_unavailable"),InvalidEvidence("mcp_connection_failed"),"ok"])
        self.assertEqual(self.requests.call(action,self.gate),"ok")
        self.assertEqual((action.call_count,self.gate.call_count,self.transport.call_count),(3,3,3))
        self.assertEqual([msg["seconds"] for msg in self.messages],[45,180])
        self.assertEqual([x.args[0] for x in self.pause.call_args_list],[45,180])
        self.assertEqual(len({id(r.args[0]) for r in action.call_args_list}),3)
        self.assertEqual(self.requests.call(lambda reader:"second",self.gate),"second")
        self.assertEqual(self.transport.call_count,3)

    def test_busy_lanes_are_bounded_and_never_cause_a_transport_reset(self):
        action=Mock(side_effect=InvalidEvidence("history_slot_changed"))
        with self.assertRaisesRegex(InvalidEvidence,"history_slot_changed"):
            self.requests.call(action,self.gate)
        self.assertEqual(action.call_count,4)
        self.assertEqual(self.pause.call_count,3)
        self.assertEqual(self.transport.call_count,1)
        action=Mock(side_effect=[InvalidEvidence("history_gate_busy"),"done"])
        self.assertEqual(self.requests.call(action,self.gate),"done")
        self.assertEqual(self.transport.call_count,1)

    def test_identity_or_amount_error_never_becomes_a_retry(self):
        for key in ("mcp_query_rejected","mcp_http_rejected","history_near_capacity","product_total_mismatch",
                    "invalid_history_action","business_day_changed","group_roster_not_exclusive","history_profile_mismatch"):
            action=Mock(side_effect=InvalidEvidence(key))
            with self.assertRaisesRegex(InvalidEvidence,key):
                self.requests.call(action,self.gate)
            action.assert_called_once()
        self.pause.assert_not_called()
        self.assertEqual(self.messages,[])

    def test_yielded_request_cannot_overrun_midnight(self):
        self.gate.side_effect=[None,InvalidEvidence("business_day_changed")]
        action=Mock(side_effect=InvalidEvidence("mcp_tool_unavailable"))
        with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
            self.requests.call(action,self.gate)
        action.assert_called_once()
