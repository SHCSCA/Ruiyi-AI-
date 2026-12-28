"""After cutover the PC may request a refresh, but cannot impersonate the collector."""
import os
import stat
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import v6_ad_collector
import v6_ad_host
import v6_lingxing_read as wire
from v6_metrics import InvalidEvidence


class Credentials(TestCase):
    @patch("v6_mcp_cooldown.check",return_value=None)
    def test_nontransient_http_errors_do_not_enter_recovery_retries(self,_reserved):
        from urllib.error import HTTPError
        from unittest.mock import Mock
        reader=wire.Reader.__new__(wire.Reader)
        reader._headers={}
        reader._seq=0
        reader._client=Mock()
        for code in (401,403,404,429,500,502,503,504):
            reader._client.open.side_effect=HTTPError(wire.URL,code,"private",{},None)
            reason="mcp_rate_limited" if code==429 else "mcp_connection_failed" if code>=500 else "mcp_http_rejected"
            with self.assertRaisesRegex(InvalidEvidence,"^"+reason+"$"):
                reader._rpc("tools/list",{})

    def test_no_desktop_fallback_or_network_call(self):
        with patch.dict(os.environ,{},clear=True),patch.object(wire.Reader,"_rpc") as rpc:
            self.assertFalse(wire.credential_ready())
            with self.assertRaisesRegex(InvalidEvidence,"invalid_service_credential"):
                wire.Reader()
            rpc.assert_not_called()

    def test_desktop_cannot_register_a_false_heartbeat(self):
        db=SimpleNamespace(info=SimpleNamespace(dbname="ruiyi"))
        with patch.dict(os.environ,{},clear=True),patch.object(v6_ad_collector,"beat") as beat:
            with self.assertRaisesRegex(InvalidEvidence,"host_only"):
                v6_ad_collector.tick(db)
            beat.assert_not_called()

    def test_systemd_credentials_have_no_ordinary_group_or_world_access(self):
        for user,group,mode,allowed in [(0,0,0o440,True),(123,123,0o400,True),
                                      (123,123,0o440,False),(0,123,0o440,False),
                                      (0,0,0o444,False),(0,0,0o640,False)]:
            info=SimpleNamespace(st_mode=stat.S_IFREG|mode,st_uid=user,st_gid=group,st_size=64)
            self.assertIs(v6_ad_host._file_ok(info,123),allowed)
