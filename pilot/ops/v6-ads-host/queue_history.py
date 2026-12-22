"""Install only single-run timers for a previously verified set of missing report windows.

Run on the test host. Input is a checked, non-sensitive JSON plan on stdin.
All process arguments are fixed or validated dates, numbers and plan digests.
"""
from datetime import date,datetime,timedelta,timezone
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path("/data/ruiyi-ads-history-v1/pilot")
PREFIX="ruiyi-openapi-gap-"


def check(ok):
    if not ok:
        raise ValueError("invalid_history_plan")


def prepare(data,start,now):
    check(data.get("status")=="plan" and isinstance(data.get("windows"),list)
          and 1<=len(data["windows"])<=12 and start>now+timedelta(minutes=2)
          and start.utcoffset()==timedelta(0) and start.minute==27 and not start.second and not start.microsecond)
    jobs=[]
    previous=None
    for i,w in enumerate(data["windows"]):
        first,last=(date.fromisoformat(w[k]) for k in ("first","last"))
        n=(last-first).days+1
        check(1<=n<=32 and (previous is None or first==previous+timedelta(days=1))
              and w["storage"]=="ready" and w["states"]=={"missing":n*3}
              and w["total_scopes"]==w["jobs_this_run"]==w["eligible"]==n*3
              and w["recovery_count"]==0 and w["unavailable_ids"]==[] and w["unapproved_variants"]=={}
              and re.fullmatch("[a-f0-9]{64}",w["plan_sha256"]))
        previous=last
        tick=start+timedelta(hours=i//2,minutes=(i%2)*16)
        check(tick<now+timedelta(hours=8))
        name=PREFIX+first.strftime("%Y%m%d")
        args=["systemd-run","--quiet","--collect","--unit="+name,
              "--on-calendar="+tick.strftime("%Y-%m-%d %H:%M:%S UTC"),"--timer-property=AccuracySec=1s",
              "--service-type=oneshot","--uid=ruiyi-pilot","--gid=ruiyi-pilot","--working-directory="+str(ROOT),
              "--property=TimeoutStartSec=845s","--property=TimeoutStopSec=35s","--property=UMask=0077",
              "--property=EnvironmentFile=/etc/ruiyi-pilot/ads-host.env",
              "--property=EnvironmentFile=/etc/ruiyi-pilot/lingxing-openapi.env","--setenv=RUIYI_FOCUS_OPENAPI=relay",
              "--property=LoadCredentialEncrypted=pg_api_password:/etc/ruiyi-pilot/ads-credentials/pg_api_password",
              "--property=LoadCredentialEncrypted=lx-relay:/etc/ruiyi-pilot/ads-credentials/lx-relay",
              "--property=ProtectSystem=strict","--property=ProtectHome=yes","--property=PrivateTmp=yes",
              "--property=NoNewPrivileges=yes","--property=LimitCORE=0","--property=PrivateDevices=yes",
              "--property=ReadOnlyPaths=/data /var/tmp -/dev/shm","--property=CapabilityBoundingSet=",
              "--property=RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
              "/opt/ruiyi-pilot/.venv/bin/python","-B","-u","v6_focus_ad_gaps.py","--fill",
              str(first),str(last),w["plan_sha256"]]
        jobs.append((name,tick,args))
    return jobs


def main():
    check(len(sys.argv)==3 and sys.argv[1] in ("inspect","schedule"))
    now=datetime.now(timezone.utc)
    jobs=prepare(json.load(sys.stdin),datetime.fromisoformat(sys.argv[2]),now)
    if sys.argv[1]=="schedule":
        check(ROOT.resolve()==ROOT and (ROOT/"v6_focus_ad_gaps.py").is_file()
              and all(x.stat().st_uid==0 and not x.stat().st_mode&0o022
                      for x in [ROOT,ROOT/"v6_focus_ad_gaps.py"]))
        for name,_,_ in jobs:
            for suffix in (".timer",".service"):
                state=subprocess.check_output(["systemctl","show",name+suffix,"-p","LoadState","--value"],text=True)
                check(state.strip()=="not-found")
        for name,_,cmd in jobs:
            subprocess.run(cmd,check=True)
            subprocess.run(["systemctl","is-active","--quiet",name+".timer"],check=True)
    print(json.dumps(dict(action=sys.argv[1],jobs=[dict(unit=n,utc=t.isoformat()) for n,t,_ in jobs])))


if __name__=="__main__":
    main()
