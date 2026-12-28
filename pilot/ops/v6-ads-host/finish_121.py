from v6_focus_negative_job import execute
import json
from datetime import datetime,timezone
from v6_metrics import InvalidEvidence
from v6_release import require
def room():
    now=datetime.now(timezone.utc)
    require(datetime(2026,12,21,9,55,25,tzinfo=timezone.utc)<=now<datetime(2026,12,21,9,56,15,tzinfo=timezone.utc),"outside_negative_slot")
try:
    room()
    p=execute('active',10,129)
    require(p.get('status')=='planned' and p.get('release_id')==1000000114 and p.get('day')=='2026-12-21'
            and p['selected']==p['eligible'] and 0<=p['jobs']<=2*p['eligible'] and p['retained']>=20 and
            p['retained']+p['jobs']==2*p['selected'],'campaign_not_verified')
    room()
    print(json.dumps(execute('active',10,129,pin=p["plan_sha256"]),sort_keys=True))
except Exception as exc:
    print(json.dumps(dict(status="held",reason=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in
        ("outside_negative_slot","campaign_not_verified","another_scheduler_active","replan_required") else "blocked")))
    raise SystemExit(3)
