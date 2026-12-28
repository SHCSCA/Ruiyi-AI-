from contextlib import ExitStack,nullcontext
from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch
import os
import v6_primary as primary
import v6_focus_job as job
from v6_metrics import InvalidEvidence
from v6_focus import CHILDREN
from lingxing_openapi_probe import GrantRejected,RateLimitError,TransientRequestError,ProbeError


class Priority(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,RUIYI_FOCUS_OPENAPI='relay'))
        self.api=Mock()
        self.api.authenticate.return_value="test-only"
        self.api.request.side_effect=lambda send,**k:send()
        self.api.transport.post.return_value=SimpleNamespace(status_code=200,content=b"original")
        self.transport=self.enterContext(patch.object(primary,"connect",return_value=nullcontext(self.api)))
        self.mcp=self.enterContext(patch.object(job,"Reader"))
        self.mcp.return_value.product_check.return_value=({},b"fallback")
        self.reader=job._Round.__new__(job._Round)
        self.reader._before_rpc=Mock()
        self.args=(42,date(2026,12,15),sorted(CHILDREN))

    def test_first_choice_preserves_original_and_reuses_session(self):
        with primary.session():
            for i in range(3):
                params,raw=self.reader._read(*self.args)
                self.assertEqual((params["search_value"],raw,self.reader.provider),(sorted(CHILDREN),b"original","openapi"))
        self.assertIsNone(primary.current_primary())
        self.assertEqual(self.api.transport.post.call_count,3)
        self.api.authenticate.assert_called_once()
        self.transport.assert_called_once()
        self.mcp.assert_not_called()

    def test_transient_failure_does_not_fall_back_or_publish(self):
        self.api.request.side_effect=TransientRequestError("temporary")
        with primary.session():
            for _ in range(2):
                with self.assertRaisesRegex(InvalidEvidence,"primary_temporarily_unavailable"):
                    self.reader._read(*self.args)
            self.assertEqual(self.reader.provider,"openapi")
        self.assertEqual(self.api.request.call_count,1)
        self.mcp.assert_not_called()
        with patch.object(job,"host_connection",return_value=nullcontext(object())), \
             patch.object(job,"run",side_effect=InvalidEvidence("primary_temporarily_unavailable")), \
             patch("v6_focus_release.publish") as publish, patch("builtins.print") as output:
            self.assertEqual(job.main(["--rolling"]),2)
            self.assertIn("primary_temporarily_unavailable",output.call_args.args[0])
            publish.assert_not_called()
        self.mcp.assert_not_called()

    def test_bound_host_refuses_missing_connection_even_without_a_configured_mode(self):
        with patch.dict(os.environ,{job.DEPLOYMENT_ENV:"bound"},clear=True),patch.object(job,"run") as run:
            with self.assertRaisesRegex(InvalidEvidence,"missing_explicit_connector"):
                job.available_cycle(object())
            with self.assertRaisesRegex(InvalidEvidence,"missing_explicit_connector"):
                self.reader._read(*self.args)
            run.assert_not_called()
        self.mcp.assert_not_called()

    def test_relay_down_is_not_an_mcp_retry(self):
        self.transport.side_effect=InvalidEvidence("relay_not_available")
        with primary.session(),self.assertRaisesRegex(InvalidEvidence,"primary_temporarily_unavailable"):
            self.reader._read(*self.args)
        self.mcp.assert_not_called()

    def test_openapi_is_independent_of_stopped_mcp_sessions_but_still_respects_locks(self):
        from datetime import datetime
        inactive=dict(connections=0,lock_holders=0,matching_holders=0,exclusive=False)
        services=dict(timing=dict(inactive),reports=dict(inactive))
        work=dict(timing="idle",terms="idle",sp="idle",brand="idle")
        point=dict(now=datetime.fromisoformat("2026-12-21T22:22:03-08:00"),scope=("fixture",1,"2"))
        with primary.session(),patch.object(job,"_services",return_value=(services,work)), \
             patch.object(job,"pulse") as pulse,patch.object(job,"_reservation") as old:
            self.assertIsNone(job._reserved(None,point))
            old.assert_not_called()
            pulse.assert_not_called()
            for minute in [0,9,54,59]:
                self.assertEqual(job._reserved(None,dict(point,now=point["now"].replace(minute=minute))),"hourly_priority")
            work["terms"]="unexpected_holder"
            self.assertEqual(job._reserved(None,point),"unexpected_holder")
            work["terms"]="held"
            self.assertEqual(job._reserved(None,point),"collector_busy")
            work["terms"]="idle"
            services["reports"]["connections"]=1
            self.assertEqual(job._reserved(None,point),"services_unavailable")
            services["reports"]=inactive
            services["timing"]=dict(exclusive=True,connections=1,matching_holders=1,lock_holders=1)
            pulse.return_value=SimpleNamespace(online=True,pending=True)
            self.assertEqual(job._reserved(None,point),"timing_priority")
            pulse.return_value=SimpleNamespace(online=True,pending=False)
            self.assertIsNone(job._reserved(None,point))
        self.mcp.assert_not_called()

    def test_no_downgrade_on_rejection_or_unverified_data(self):
        for exc in (GrantRejected("hidden"),RateLimitError("hidden"),ProbeError("hidden"),
                    InvalidEvidence("invalid_focus_response"),InvalidEvidence("invalid_relay_config")):
            self.api.request.side_effect=exc
            with primary.session(),self.assertRaises(InvalidEvidence) as failure:self.reader._read(*self.args)
            self.assertNotIn("hidden",str(failure.exception))
        self.mcp.assert_not_called()

    def test_no_network_for_subsets_or_foreign_children(self):
        with primary.session():
            for children in ([],sorted(CHILDREN)[:-1],sorted(CHILDREN)+["B000000000"]):
                with self.assertRaises(InvalidEvidence):self.reader._read(42,self.args[1],children)
        self.transport.assert_not_called()
        self.mcp.assert_not_called()
