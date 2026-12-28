"""Submit one bounded ad history job to the test host's system manager."""
import argparse
from datetime import date
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
from uuid import uuid4


UNIT = "ruiyi-ads-history.service"
APP = "/data/ruiyi-ads-host-v1/pilot"
PYTHON = "/opt/ruiyi-pilot/.venv/bin/python"
_PROPERTIES = (
    "EnvironmentFile=/etc/ruiyi-pilot/ads-host.env",
    "LoadCredentialEncrypted=pg_password:/etc/ruiyi-pilot/ads-credentials/pg_password",
    "LoadCredentialEncrypted=lingxing_mcp_key:/etc/ruiyi-pilot/ads-credentials/lingxing_mcp_key",
    "RuntimeMaxSec=1h", "TimeoutStopSec=100s", "Restart=no", "KillMode=control-group",
    "UMask=0077", "NoNewPrivileges=yes", "CapabilityBoundingSet=", "ProtectSystem=strict",
    "ProtectHome=yes", "ReadOnlyPaths=/data /tmp /var/tmp -/dev/shm", "PrivateDevices=yes",
    "ProtectControlGroups=yes", "ProtectKernelModules=yes", "ProtectKernelTunables=yes",
    "ProtectKernelLogs=yes", "RestrictSUIDSGID=yes", "LockPersonality=yes",
    "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6", "LimitCORE=0",
    "StandardOutput=journal", "StandardError=journal",
    "LogRateLimitIntervalSec=60s", "LogRateLimitBurst=64",
)


def _guard():
    if not (sys.platform=="linux" and os.geteuid()==0 and sys.flags.isolated and sys.flags.dont_write_bytecode):
        raise RuntimeError
    # Isolated Python omits the script directory from sys.path. Load only
    # the root-controlled sibling and never import from the caller's cwd.
    path=Path(__file__).resolve().with_name("guard.py")
    for entry,check in ((path.parent,stat.S_ISDIR),(path,stat.S_ISREG)):
        info=entry.lstat()
        if info.st_uid or info.st_mode & 0o022 or not check(info.st_mode):
            raise RuntimeError
    spec=importlib.util.spec_from_file_location("ads_host_guard",path)
    guard=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    guard.preflight()
    guard.owned(Path(APP)/"v6_report_gaps.py")
    return guard


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default errors echo arbitrary, possibly secret input.
        raise ValueError("invalid_history_request")


def _arguments(args):
    flags=[arg for arg in args if arg.startswith("-")]
    if len(flags)!=len(set(flags)) or set(flags)-{"--first","--last","--feeds","--write-missing","--calendar"}:
        raise ValueError
    parser=_Parser(add_help=False,allow_abbrev=False)
    parser.add_argument("--first",required=True)
    parser.add_argument("--last",required=True)
    parser.add_argument("--feeds",required=True,nargs="+",choices=("sp","brand","terms"))
    parser.add_argument("--write-missing",action="store_true")
    parser.add_argument("--calendar",action="store_true")
    opts=parser.parse_args(args)
    first,last=date.fromisoformat(opts.first),date.fromisoformat(opts.last)
    if (str(first)!=opts.first or str(last)!=opts.last or not 0<=(last-first).days<(365 if opts.calendar else 7)
            or len(opts.feeds)!=len(set(opts.feeds))):
        raise ValueError
    return opts


def _command(opts, marker):
    settings=[("RuntimeMaxSec=36h" if opts.calendar and p=="RuntimeMaxSec=1h" else p)
              for p in _PROPERTIES]
    entry="v6_history_worker.py" if opts.calendar else "v6_report_gaps.py"
    command=["/usr/bin/systemd-run","--quiet","--no-block","--collect",f"--unit={UNIT}",
             "--service-type=exec","--uid=ruiyi-pilot","--gid=ruiyi-pilot",f"--working-directory={APP}",
             "--property=SyslogIdentifier="+marker,*("--property="+p for p in settings),
             "--",PYTHON,"-B","-u",entry,"--first",opts.first,"--last",opts.last,
             "--feeds",*opts.feeds]
    if opts.write_missing:
        command.extend(("--write-missing","--cross-check"))
    return command


def _invocation(guard, marker):
    # --collect may release the unit before a fast plan can be inspected.
    # Never attribute a later invocation of this fixed unit to our request.
    for attempt in range(12):
        try:
            if attempt<8:
                raw=guard.run("/usr/bin/systemctl","show",UNIT,"--all",
                              "--property=InvocationID,SyslogIdentifier",read=True)
                props=dict(line.split("=",1) for line in raw.splitlines())
                key=props.get("InvocationID") if props.get("SyslogIdentifier")==marker else None
            else:
                raw=guard.run("/usr/bin/journalctl","-b","--quiet","--no-pager","-n","1",
                              "--output=json","--output-fields=_SYSTEMD_INVOCATION_ID",
                              "_SYSTEMD_UNIT="+UNIT,"SYSLOG_IDENTIFIER="+marker,read=True)
                key=json.loads(raw).get("_SYSTEMD_INVOCATION_ID") if raw.strip() else None
            if isinstance(key,str) and re.fullmatch("[0-9a-f]{32}",key) and key!="0"*32:
                return key
        except (ValueError,AttributeError,subprocess.CalledProcessError):
            pass
        time.sleep(0.1)
    return None


def main(args):
    try:
        opts=_arguments(args)
        guard=_guard()
        if opts.calendar:
            guard.owned(Path(APP)/"v6_history_worker.py")
            guard.owned(Path(APP)/"v6_gap_attempts.py")
        marker="ruiyi-ads-history-"+uuid4().hex
        # The fixed unit name is reserved atomically by StartTransientUnit.
        # Do not stop, reset, or retry a busy or ambiguously submitted job.
        guard.run(*_command(opts,marker))
    except subprocess.TimeoutExpired:
        print(json.dumps(dict(status="dispatch_timeout",unit=UNIT)))
        return 3
    except Exception:
        print(json.dumps(dict(status="refused_or_busy",unit=UNIT)))
        return 2
    try:
        key=_invocation(guard,marker)
    except Exception:
        key=None
    report=dict(unit=UNIT,mode="write-missing" if opts.write_missing else "plan",
                status="submitted" if key else "submitted_unconfirmed",invocation_id=key)
    if not key:
        report["log_identifier"]=marker
    print(json.dumps(report))
    return 0 if key else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
