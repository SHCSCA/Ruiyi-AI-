"""Offline tests of the root dispatcher. No host, credentials, or systemd calls."""
from contextlib import redirect_stdout, redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


HERE=Path(__file__).resolve().parents[1]/"ops/v6-ads-host"
spec=importlib.util.spec_from_file_location("ads_host_dispatch",HERE/"dispatch.py")
d=importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)
ARGS=["--first","2026-11-25","--last","2026-12-01","--feeds","sp","brand","terms"]
MARKER="ruiyi-ads-history-"+"e"*32
ID="a"*32
SENSITIVE="do-not-print-any-input"


class Dispatcher(unittest.TestCase):
    def test_bounded_calendar_is_explicit_and_does_not_default_to_writes(self):
        args=["--calendar","--first","2025-12-15","--last","2026-12-14","--feeds","terms"]
        self.assertEqual(self.invoke(args)["mode"],"plan")
        call=self.guard.run.call_args_list[0].args
        self.assertIn("v6_history_worker.py",call)
        self.assertIn("--property=RuntimeMaxSec=36h",call)
        self.assertNotIn("--write-missing",call)
        self.assertNotIn("--calendar",call)
        self.invoke([*args[:4],"2026-12-15",*args[5:]],2)
        self.invoke(args[1:],2)
        self.guard.reset_mock()
        self.assertEqual(self.invoke([*args,"--write-missing"])["mode"],"write-missing")
        self.assertEqual(self.guard.run.call_args_list[0].args[-2:],("--write-missing","--cross-check"))

    def setUp(self):
        self.guard=Mock()
        self.preflight=self.enterContext(patch.object(d,"_guard",return_value=self.guard))
        self.enterContext(patch.object(d,"uuid4",return_value=SimpleNamespace(hex="e"*32)))
        self.enterContext(patch.object(d.time,"sleep"))
        self.guard.run.return_value=f"InvocationID={ID}\nSyslogIdentifier={MARKER}\n"

    def invoke(self,args,expected=0):
        out,err=io.StringIO(),io.StringIO()
        with redirect_stdout(out),redirect_stderr(err):
            code=d.main(args)
        self.assertEqual(code,expected)
        self.assertEqual(err.getvalue(),"")
        self.assertNotIn(SENSITIVE,out.getvalue())
        return json.loads(out.getvalue())

    def test_async_plan_is_the_only_default_and_uses_host_credentials(self):
        report=self.invoke(ARGS)
        self.assertEqual(report,dict(status="submitted",unit="ruiyi-ads-history.service",
                                     mode="plan",invocation_id=ID))
        self.preflight.assert_called_once_with()
        calls=self.guard.run.call_args_list
        self.assertEqual(len(calls),2)
        command=calls[0].args
        self.assertEqual(command[0],"/usr/bin/systemd-run")
        self.assertFalse({"--wait","--pipe","--scope","--user","--pty","--write-missing","--cross-check"}
                         &set(command))
        for option in ("--uid=ruiyi-pilot","--gid=ruiyi-pilot","--no-block","--collect",
                       "--unit=ruiyi-ads-history.service","--service-type=exec",
                       "--working-directory=/data/ruiyi-ads-host-v1/pilot","--property=RuntimeMaxSec=1h",
                       "--property=Restart=no","--property=StandardOutput=journal",
                       "--property=ProtectSystem=strict","--property=NoNewPrivileges=yes"):
            self.assertIn(option,command)
        template=(HERE/"ruiyi-ads-reports.service").read_text(encoding="utf8")
        expected={"--property="+line for line in template.splitlines()
                  if line.startswith(("EnvironmentFile=","LoadCredentialEncrypted="))}
        self.assertEqual(len(expected),3)
        self.assertEqual({part for part in command if "Credential" in part or "Environment" in part},expected)
        self.assertEqual(command[command.index("--")+1:],
                         ("/opt/ruiyi-pilot/.venv/bin/python","-B","-u","v6_report_gaps.py",*ARGS))
        self.assertEqual(calls[1].args[:3],("/usr/bin/systemctl","show",d.UNIT))

    def test_explicit_write_always_requires_control_for_any_subset(self):
        for job in ("sp","brand","terms"):
            self.guard.reset_mock()
            args=[*ARGS[:5],job,"--write-missing"]
            result=self.invoke(args)
            self.assertEqual(result["mode"],"write-missing")
            self.assertEqual(self.guard.run.call_args_list[0].args[-4:],
                             ("--feeds",job,"--write-missing","--cross-check"))

    def test_refuses_bad_calendar_options_overrides_and_injection_without_echo(self):
        for bad in ([],ARGS[:5],[*ARGS,"sp"],[*ARGS,"--local"],[*ARGS,"--overwrite"],
                    [*ARGS,"--write"],[*ARGS,"--cross-check"],[*ARGS,"--write-missing","--write-missing"],
                    [*ARGS,"--first","2026-11-29"],[*ARGS[:5],"sp;"+SENSITIVE],
                    [*ARGS,"--setenv="+SENSITIVE],["--first","20261125",*ARGS[2:]],
                    ["--first","2026-11-24",*ARGS[2:]],["--first","2026-12-02",*ARGS[2:]],
                    ["--first","2026-11-31",*ARGS[2:]]):
            with self.subTest(bad=bad):
                self.assertEqual(self.invoke(bad,2)["status"],"refused_or_busy")
        self.preflight.assert_not_called()
        self.guard.run.assert_not_called()

    def test_unit_collision_and_timeout_never_replace_or_resubmit(self):
        for error,code in ((subprocess.CalledProcessError(1,[SENSITIVE]),2),
                           (subprocess.TimeoutExpired([SENSITIVE],30),3)):
            self.guard.reset_mock()
            self.guard.run.side_effect=error
            self.invoke(ARGS,code)
            self.assertEqual(self.guard.run.call_count,1)
            self.assertEqual(self.guard.run.call_args.args[0],"/usr/bin/systemd-run")

    def test_quick_collected_run_uses_only_its_own_journal_id(self):
        def service(*args,read=False):
            if args[0]=="/usr/bin/systemd-run":
                return
            self.assertTrue(read)
            if args[0]=="/usr/bin/systemctl":
                return "SyslogIdentifier=other\nInvocationID="+"b"*32
            self.assertEqual(args[0],"/usr/bin/journalctl")
            self.assertIn("_SYSTEMD_UNIT="+d.UNIT,args)
            self.assertIn("SYSLOG_IDENTIFIER="+MARKER,args)
            self.assertIn("--output-fields=_SYSTEMD_INVOCATION_ID",args)
            return json.dumps({"_SYSTEMD_INVOCATION_ID":ID})
        self.guard.run.side_effect=service
        self.assertEqual(self.invoke(ARGS)["invocation_id"],ID)

    def test_unconfirmed_id_never_reports_success_or_launches_twice(self):
        self.guard.run.return_value=f"SyslogIdentifier={MARKER}\nInvocationID={SENSITIVE}"
        report=self.invoke(ARGS,3)
        self.assertEqual(report["status"],"submitted_unconfirmed")
        self.assertIsNone(report["invocation_id"])
        self.assertEqual(report["log_identifier"],MARKER)
        self.assertEqual(sum(c.args[0]=="/usr/bin/systemd-run" for c in self.guard.run.call_args_list),1)


class HostGuard(unittest.TestCase):
    def test_must_be_root_isolated_linux_and_check_guard_before_use(self):
        for platform,uid,isolated,no_bytecode in (("win32",0,1,1),("linux",1,1,1),
                                                 ("linux",0,0,1),("linux",0,1,0)):
            flags=SimpleNamespace(isolated=isolated,dont_write_bytecode=no_bytecode)
            with patch.object(d,"sys",SimpleNamespace(platform=platform,flags=flags)), \
                    patch.object(d.os,"geteuid",return_value=uid,create=True),self.assertRaises(RuntimeError):
                d._guard()
        flags=SimpleNamespace(isolated=True,dont_write_bytecode=True)
        mock=Mock()
        with patch.object(d,"sys",SimpleNamespace(platform="linux",flags=flags)), \
                patch.object(d.os,"geteuid",return_value=0,create=True), \
                patch.object(Path,"lstat") as check, \
                patch.object(d.importlib.util,"spec_from_file_location") as spec, \
                patch.object(d.importlib.util,"module_from_spec",return_value=mock):
            check.return_value=SimpleNamespace(st_uid=0,st_mode=stat.S_IFDIR|0o777)
            with self.assertRaises(RuntimeError):
                d._guard()
            spec.assert_not_called()
            check.side_effect=[SimpleNamespace(st_uid=0,st_mode=stat.S_IFDIR|0o750),
                               SimpleNamespace(st_uid=0,st_mode=stat.S_IFREG|0o640)]
            self.assertIs(d._guard(),mock)
            mock.preflight.assert_called_once_with()
            mock.owned.assert_called_once_with(Path(d.APP)/"v6_report_gaps.py")
