"""Parse the shipped units and simulate the Linux guard without touching a host."""
from contextlib import redirect_stdout
import importlib.util
from io import StringIO
from pathlib import Path
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1] / "ops/v6-ads-host"
spec = importlib.util.spec_from_file_location("ads_host_guard", HERE / "guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class Units(unittest.TestCase):
    def test_exact_daemons_mount_protection_and_encrypted_credentials(self):
        for job in ("reports","timing"):
            body=(HERE / f"ruiyi-ads-{job}.service").read_bytes()
            self.assertNotIn(b"\r",body)
            config={}
            for line in body.decode().splitlines():
                if line and not line.startswith("["):
                    k,v=line.split("=",1)
                    config.setdefault(k,[]).append(v)
            expected={"User":"ruiyi-pilot","Group":"ruiyi-pilot","Type":"exec",
                      "WorkingDirectory":"/data/ruiyi-ads-host-v1/pilot",
                      "ExecStart":f"/opt/ruiyi-pilot/.venv/bin/python -B -u v6_ad_host.py {job}",
                      "EnvironmentFile":"/etc/ruiyi-pilot/ads-host.env",
                      "RequiresMountsFor":"/data","AssertPathIsMountPoint":"/data",
                      "AssertPathIsDirectory":"/data/PgSQL/data","ExecStartPre":"/usr/bin/mountpoint -q /data",
                      "Restart":"always","RestartSec":"45s","WantedBy":"multi-user.target",
                      "NoNewPrivileges":"yes","ProtectSystem":"strict","CapabilityBoundingSet":"",
                      "StandardOutput":"journal","StandardError":"journal","LimitCORE":"0",
                      "LogRateLimitIntervalSec":"60s","LogRateLimitBurst":"20"}
            for k,v in expected.items():
                self.assertEqual(config[k],[v])
            self.assertIn("/data",config["ReadOnlyPaths"][0].split())
            self.assertEqual(config["LoadCredentialEncrypted"],[
                f"{k}:/etc/ruiyi-pilot/ads-credentials/{k}" for k in ("pg_password","lingxing_mcp_key")])
            self.assertFalse(config.keys() & {"Environment","LoadCredential","SetCredential","ReadWritePaths",
                              "IPAddressAllow","IPAddressDeny","InaccessiblePaths","LogsDirectory","StateDirectory"})


class Guard(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(guard.os,"geteuid",return_value=0,create=True))
        self.run=self.enterContext(patch.object(guard,"run"))

    def fake_host(self):
        user=SimpleNamespace(pw_uid=111,pw_shell="/usr/sbin/nologin")
        modules={"pwd":SimpleNamespace(getpwnam=lambda _:user),
                 "grp":SimpleNamespace(getgrnam=lambda _:SimpleNamespace(gr_gid=222))}
        self.enterContext(patch.dict("sys.modules",modules))
        self.enterContext(patch.object(Path,"is_mount",return_value=True))
        self.enterContext(patch.object(Path,"is_dir",return_value=True))
        self.enterContext(patch.object(Path,"stat",return_value=SimpleNamespace(st_dev=7)))
        self.mode=0o400
        def metadata(path):
            if path.name in ("lingxing_mcp_key","pg_password"):
                mode=stat.S_IFREG | self.mode
            elif path.name in ("ads-host.env","v6_ad_host.py"):
                mode=stat.S_IFREG | 0o640
            else:
                mode=stat.S_IFDIR | (0o700 if path.name=="ads-credentials" else 0o750)
            return SimpleNamespace(st_uid=0,st_gid=222,st_mode=mode,st_size=41,st_nlink=1)
        self.enterContext(patch.object(Path,"lstat",autospec=True,side_effect=metadata))
        self.environment=b"RUIYI_DB_HOST=private-db.example\n"
        def read(path):
            self.assertEqual(path,guard.CONF/"ads-host.env")
            return self.environment
        self.enterContext(patch.object(Path,"read_bytes",autospec=True,side_effect=read))
        return user

    def test_read_only_preflight_checks_modes_without_opening_any_credential(self):
        user=self.fake_host()
        guard.main(["check"])
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[:2],("/usr/bin/systemd-analyze","verify"))
        self.mode=0o640
        with self.assertRaises(RuntimeError):
            guard.main(["check"])
        self.mode=0o600
        self.environment=b"RUIYI_DB_HOST=localhost\nOTHER=value\n"
        with self.assertRaises(RuntimeError):
            guard.main(["check"])
        self.environment=b"RUIYI_DB_HOST=127.0.0.1\n"
        user.pw_shell="/bin/sh"
        with self.assertRaises(RuntimeError):
            guard.main(["check"])
        self.run.assert_called_once()

    def test_no_recovery_on_missing_or_different_data_disk(self):
        self.fake_host()
        with patch.object(Path,"is_mount",return_value=False),self.assertRaises(RuntimeError):
            guard.main(["recover","reports"])
        with patch.object(Path,"stat",side_effect=[SimpleNamespace(st_dev=i) for i in (7,8)]), \
                self.assertRaises(RuntimeError):
            guard.main(["recover","timing"])
        self.run.assert_not_called()

    def test_only_explicit_enabled_failed_unit_can_be_started(self):
        self.enterContext(patch.object(guard,"preflight"))
        for args in ([],["install"],["recover","other"],["recover","reports","timing"]):
            with self.assertRaises(RuntimeError):
                guard.main(args)
        for flags in (("disabled","failed"),("enabled","inactive"),("enabled","activating"),("enabled","active")):
            with patch.object(guard,"state",return_value=flags),self.assertRaises(RuntimeError):
                guard.main(["recover","timing"])
        self.run.assert_not_called()
        with patch.object(guard,"state",side_effect=[("enabled","failed"),("enabled","active")]):
            guard.main(["recover","timing"])
        self.assertEqual([x.args[1:] for x in self.run.call_args_list],
                         [(op,"ruiyi-ads-timing.service") for op in ("reset-failed","start")])

    def test_modified_or_overridden_unit_must_not_be_restarted(self):
        self.enterContext(patch.object(guard,"owned"))
        name=guard.SERVICES["reports"]
        reader=self.enterContext(patch.object(Path,"read_bytes",side_effect=[b"changed",b"expected"]))
        with self.assertRaises(RuntimeError):
            guard.state(name)
        self.run.assert_not_called()
        reader.side_effect=None
        reader.return_value=b"same"
        self.run.return_value=(f"LoadState=loaded\nFragmentPath={guard.UNITS/name}\nDropInPaths=override\n"
                               "NeedDaemonReload=no\nUnitFileState=enabled\nActiveState=failed\n")
        with self.assertRaises(RuntimeError):
            guard.state(name)
