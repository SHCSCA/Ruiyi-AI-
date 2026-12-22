"""Inspect or schedule a finite list of pinned SP history windows on the test host.

The operator supplies a UTC run date and already verified scope hashes. No
task receives a profile, SID, arbitrary endpoint, or secret on its command line.
"""
from datetime import date,datetime,time,timedelta,timezone
from pathlib import Path
import json
import re
import subprocess
import sys


ROOT=Path("/data/ruiyi-ads-history-sp-v1/pilot")
DAY=timedelta(days=1)


def check(ok):
    if not ok:
        raise ValueError("invalid_operation_schedule")


def slots(run_day):
    # One-time schedule for the four-family history pilot. The other
    # historical reports use :27/:43 up to UTC 09:43. PT midnight skips :13.
    for h in range(6,14):
        base=datetime.combine(run_day,time(h),tzinfo=timezone.utc)
        if h not in (6,8):  # 06:13 is the separate oldest-week test
            yield base+timedelta(minutes=13,seconds=30),290,20
        if h<10:
            yield base+timedelta(minutes=37,seconds=30),182,42
            yield base+timedelta(minutes=53,seconds=30),238,59
        else:
            for i in range(9):
                yield base+timedelta(minutes=26,seconds=10+215*i),152,59


def windows(first,last,run_day):
    """Newest first. Split into real inclusive provider ranges with no one-day tail."""
    check(first<=last and 1<=(last-first).days<350)
    for at,secs,stop in slots(run_day):
        lower=max(first,last-6*DAY)
        if lower==first+DAY:
            lower+=DAY
        check(1<=(last-lower).days<=6)
        yield lower,last,at,secs,stop
        last=lower-DAY
        if last<first:
            return
    check(last<first)


def prepare(data,now):
    check(data.get("status")=="plan" and data.get("publication") is False)
    first=date.fromisoformat(data["first"])
    last=date.fromisoformat(data["last"])
    run_day=date.fromisoformat(data["run_day"])
    check(run_day==now.date() and now.utcoffset()==timedelta(0))
    expected=list(windows(first,last,run_day))
    check(len(data["windows"])==len(expected))
    jobs=[]
    for planned,(start,end,tick,seconds,stop) in zip(data["windows"],expected,strict=True):
        check(planned["status"]=="planned" and planned["tasks"]==planned["roles"]==7
              and planned["publication"] is False and planned["date_count"]==(end-start).days+1
              and planned["first"]==str(start) and planned["last"]==str(end)
              and planned["seconds"]==seconds and planned["cutoff"]==stop
              and planned["utc"]==tick.isoformat() and tick>now+timedelta(minutes=1)
              and re.fullmatch("[a-f0-9]{64}",planned["plan_sha256"]))
        unit="ruiyi-sp-history-"+start.strftime("%Y%m%d")
        command=["systemd-run","--quiet","--collect","--unit="+unit,
            "--on-calendar="+tick.strftime("%Y-%m-%d %H:%M:%S UTC"),"--timer-property=AccuracySec=1s",
            "--service-type=oneshot","--uid=ruiyi-pilot","--gid=ruiyi-pilot","--working-directory="+str(ROOT),
            "--property=TimeoutStartSec="+str(seconds+42)+"s","--property=TimeoutStopSec=10s",
            "--property=UMask=0077","--property=Restart=no","--property=EnvironmentFile=/etc/ruiyi-pilot/ads-host.env",
            "--property=EnvironmentFile=/etc/ruiyi-pilot/lingxing-openapi.env","--setenv=RUIYI_FOCUS_OPENAPI=relay",
            "--property=LoadCredentialEncrypted=pg_api_password:/etc/ruiyi-pilot/ads-credentials/pg_api_password",
            "--property=LoadCredentialEncrypted=lx-relay:/etc/ruiyi-pilot/ads-credentials/lx-relay",
            "--property=ProtectSystem=strict","--property=ProtectHome=yes","--property=PrivateTmp=yes",
            "--property=PrivateDevices=yes","--property=NoNewPrivileges=yes","--property=LimitCORE=0",
            "--property=ReadOnlyPaths=/data /var/tmp -/dev/shm","--property=CapabilityBoundingSet=",
            "--property=RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
            "/opt/ruiyi-pilot/.venv/bin/python","-B","-u","v6_log_span_worker.py","--fill",
            str(start),str(end),str(seconds),str(stop),planned["plan_sha256"]]
        jobs.append((unit,tick,command))
    return jobs


def main():
    check(len(sys.argv)==2 and sys.argv[1] in ("inspect","schedule"))
    jobs=prepare(json.load(sys.stdin),datetime.now(timezone.utc))
    if sys.argv[1]=="schedule":
        check(ROOT.resolve()==ROOT and (ROOT/"v6_log_span_worker.py").is_file()
              and all(p.stat().st_uid==0 and not p.stat().st_mode&0o022 for p in
                      [ROOT,ROOT/"v6_log_span_worker.py"]))
        for name,_,_ in jobs:
            for suffix in (".timer",".service"):
                check(subprocess.check_output(["systemctl","show",name+suffix,"-p","LoadState","--value"],
                                              text=True).strip()=="not-found")
        for name,_,cmd in jobs:
            subprocess.run(cmd,check=True)
            subprocess.run(["systemctl","is-active","--quiet",name+".timer"],check=True)
    print(json.dumps(dict(action=sys.argv[1],jobs=[dict(unit=n,utc=t.isoformat()) for n,t,_ in jobs])))


if __name__=="__main__":
    main()
