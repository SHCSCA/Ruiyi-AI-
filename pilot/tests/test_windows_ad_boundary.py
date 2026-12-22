"""No Windows advertising request, including pre-PG scripts and legacy probes."""
from contextlib import redirect_stdout,redirect_stderr
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

import lingxing_local_sync as local
import lingxing_openapi_probe as probe
import lx_collect


class ClientBoundary(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(probe,"WINDOWS_CLIENT",True))
        self.client=Mock()
        self.api=probe.OpenApi(self.client,None,None)
        self.api.authenticate=Mock(side_effect=AssertionError("unexpected login"))
        self.api.signed_query=Mock(return_value={})
        self.api.request=Mock(side_effect=AssertionError("unexpected request"))

    def test_each_legacy_ad_route_refuses_before_auth_or_transmission(self):
        ad=probe.AD_REPORT_PATHS|probe.AD_SETTINGS_PATHS|{probe.SB_CREATIVE_REPORT_PATH,probe.SP_TARGET_HOUR_PATH}
        for path in ad:
            with self.subTest(path=path),self.assertRaisesRegex(probe.ProbeError,"ad_collection_server_only"):
                self.api.report_page(None,path,{})
        with self.assertRaisesRegex(probe.ProbeError,"ad_collection_server_only"):
            self.api.product_rows(1,"2026-12-01")
        with self.assertRaisesRegex(probe.ProbeError,"ad_collection_server_only"):
            lx_collect._fetch(self.api,None,None,None,0)
        self.api.authenticate.assert_not_called()
        self.api.request.assert_not_called()
        self.api.signed_query.assert_not_called()
        self.client.post.assert_not_called()

    def test_product_and_inventory_reports_still_use_their_normal_path(self):
        self.api.request.side_effect=None
        for path in [probe.PRODUCT_PERFORMANCE_PATH,probe.ASIN_HOUR_PATH,probe.FBA_PATH]:
            self.api.request.reset_mock()
            self.api.report_page("test",path,{})
            self.api.request.assert_called_once()

    def test_old_daily_and_collect_cli_do_not_try_ssh_or_claim_jobs(self):
        args=["--target","example","--identity-file","missing","--known-hosts","missing",
              "--egress-ip","192.0.2.3"]
        with patch.object(local,"os",SimpleNamespace(name="nt")),patch.object(local,"run_local_job") as job,\
                patch.object(local,"remote_config") as remote,patch.object(local,"invoke_ssh") as ssh:
            for action,flag in (("daily","--spool"),("collect","--bundle")):
                error=StringIO()
                with redirect_stderr(error),redirect_stdout(StringIO()):
                    self.assertEqual(local.main([action,*args,flag,"unused"]),2)
                self.assertIn("ad_collection_server_only",error.getvalue())
            job.assert_not_called()
            remote.assert_not_called()
            ssh.assert_not_called()
