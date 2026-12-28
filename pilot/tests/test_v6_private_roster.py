"""Offline deployment identity checks using a temporary synthetic roster only."""
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import v6_ad_host as host
import v6_api_ads_host as api
import v6_focus as focus
import v6_pc_start as pc


class PrivateRoster(TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source=Path(focus.__file__)
        self.near=root/"v6_focus_members.private.json"
        self.local=root/"data"/"deployment"/self.near.name
        self.local.parent.mkdir(parents=True)
        self.enterContext(patch.object(focus,"__file__",str(root/"v6_focus.py")))
        self.enterContext(patch.dict(os.environ,{}))
        for name in ("RUIYI_V6_DEPLOYMENT","RUIYI_FOCUS_OPENAPI"):
            os.environ.pop(name,None)
        # Override the digest in this test process, never the deployed roster.
        self.seed={"A000000001":["X000000001","X000000002"]}
        self.raw=json.dumps(self.seed,sort_keys=True,separators=(",",":"))
        self.enterContext(patch.object(focus,"_ROSTER_DIGEST",sha256(self.raw.encode()).hexdigest()))

    def save(self,path,body=None):
        path.write_text(self.raw if body is None else body,encoding="utf8")
        path.chmod(0o600)

    def test_unbound_examples_only_and_modes_alone_require_private_file(self):
        self.assertIs(focus._roster(),focus._EXAMPLE)
        for key,value in (("RUIYI_FOCUS_OPENAPI","relay"),("RUIYI_FOCUS_OPENAPI","direct"),
                          ("RUIYI_V6_DEPLOYMENT","bound")):
            with self.subTest(value=value),patch.dict(os.environ,{key:value}),self.assertRaisesRegex(
                    RuntimeError,"missing_pilot_membership"):
                focus._roster()

    def test_cold_openapi_import_fails_before_building_any_example_scope(self):
        # Exercise cold module initialization using only the public source and
        # a synthetic __file__ path, never the machine's deployed data directory.
        module=compile(self.source.read_bytes(),focus.__file__,"exec")
        for mode in ("direct","relay"):
            context={"__name__":"offline_focus","__file__":focus.__file__}
            with self.subTest(mode=mode),patch.dict(os.environ,RUIYI_FOCUS_OPENAPI=mode), \
                    self.assertRaisesRegex(RuntimeError,"missing_pilot_membership"):
                exec(module,context)
            self.assertNotIn("CHILDREN",context)

    def test_loader_accepts_only_reviewed_roster_in_both_locations(self):
        self.save(self.local)
        self.assertIs(focus._roster(),focus._EXAMPLE)
        expected={key:frozenset(value) for key,value in self.seed.items()}
        for mode in ("direct","relay"):
            with patch.dict(os.environ,RUIYI_FOCUS_OPENAPI=mode):
                self.assertEqual(focus._roster(),expected)
        with patch.dict(os.environ,RUIYI_V6_DEPLOYMENT="bound"):
            self.assertEqual(focus._roster(),expected)
            self.save(self.near,"{}")
            with self.assertRaisesRegex(RuntimeError,"invalid_pilot_membership"):
                focus._roster()
            self.save(self.near)
            self.assertEqual(focus._roster(),expected)

    def test_no_replacement_or_tampering_of_already_imported_members(self):
        self.save(self.near)
        with patch.object(focus,"PAIRS",focus._roster()):
            focus.require_private_roster()
            self.save(self.near,'{"A000000001":[],"A000000001":["X000000001","X000000002"]}')
            with self.assertRaisesRegex(RuntimeError,"invalid_pilot_membership"):
                focus.require_private_roster()
            self.near.unlink()
            with self.assertRaisesRegex(RuntimeError,"missing_pilot_membership"):
                focus.require_private_roster()
        self.save(self.near)
        with patch.object(focus,"PAIRS",focus._EXAMPLE),self.assertRaisesRegex(
                RuntimeError,"missing_pilot_membership"):
            focus.require_private_roster()

    def test_link_and_unsafe_mode_do_not_admit_a_valid_digest(self):
        self.save(self.local)
        with patch.dict(os.environ,RUIYI_FOCUS_OPENAPI="relay"),patch.object(Path,"is_symlink",return_value=True):
            with self.assertRaisesRegex(RuntimeError,"invalid_pilot_membership"):
                focus._roster()
        for uid,mode in ((1,0o644),(2,0o600),(1,0o660),(1,0o700)):
            stat_result=SimpleNamespace(st_mode=stat.S_IFREG|mode,st_size=len(self.raw),st_uid=uid)
            with self.subTest(uid=uid,mode=mode),patch.object(os,"name","posix"), \
                    patch.object(os,"geteuid",return_value=1,create=True), \
                    patch.object(os,"fstat",return_value=stat_result), \
                    self.assertRaisesRegex(RuntimeError,"invalid_pilot_membership"):
                focus._members_file(self.local)

    def test_pc_reconnect_rejects_an_imported_example_before_enabling(self):
        with patch.object(focus,"PAIRS",focus._EXAMPLE), \
                patch.object(focus,"enable",side_effect=AssertionError("enabled business scope")), \
                self.assertRaisesRegex(RuntimeError,"missing_pilot_membership"):
            pc._application(previous=object())

    def test_late_activation_stops_both_hosts_before_credentials_or_network(self):
        # An import made before the connector was selected must not enable
        # a synthetic candidate list on a real connection.
        with patch.object(focus,"PAIRS",focus._EXAMPLE):
            for mode in ("relay","direct"):
                for entry,connect in ((host,lambda:host.host_connection("check")),(api,api.connection)):
                    with self.subTest(mode=mode,entry=entry.__name__), \
                         patch.dict(os.environ,RUIYI_FOCUS_OPENAPI=mode), \
                         patch.object(entry,"_runtime",return_value=1), \
                         patch.object(entry,"_host",side_effect=AssertionError("reached configuration")), \
                         patch.object(entry,"connect",side_effect=AssertionError("reached database")), \
                         self.assertRaisesRegex(RuntimeError,"missing_pilot_membership"):
                        with connect():
                            self.fail("unexpected connection")
