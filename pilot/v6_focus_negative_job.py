"""Test host only. Acquire today's SP negatives by authorized campaign, never by account."""
from __future__ import annotations

from datetime import timedelta
import json
import re
import sys
import time
from types import SimpleNamespace

from lx_collect_routes import Job,PATHS
from lx_contract import V3_VERSION,endpoint_contract
from v6_api_ads_host import connection
from v6_deployment import DATA_RESERVE_MIB,REPORT_LIMIT_MIB
import v6_focus_api_ads as daily
from v6_focus_negative_roster import roster
import v6_focus_negative_snapshot as snapshot
from v6_metrics import InvalidEvidence,PT,bounds
import v6_primary as primary
import v6_queue as queue
from v6_release import require
import v6_schedule as live
from v6_store import canonical,digest

ROLES=("keyword","target")
_ID=re.compile("[1-9][0-9]{0,30}")


def _definition(db):
    spec=endpoint_contract(53,V3_VERSION)
    candidate=db.execute("""SELECT endpoint,definition_hash,definition FROM v6.sys_contract
            WHERE endpoint_id=53 AND version=%s""",(V3_VERSION,)).fetchall()
    require(len(candidate)==1 and candidate[0][0]==spec["path"]==PATHS[53]
            and candidate[0][1]==digest(canonical(spec)) and canonical(candidate[0][2])==canonical(spec),
            "ad_contract_mismatch")


def _item(ctx,profile,day,cid,role):
    require(type(cid) is str and _ID.fullmatch(cid) and role in ROLES and ctx["last"]==day,
            "invalid_campaign_scope")
    job=Job(53,ctx["sid"],str(day),profile,target_type=role,campaign_id=int(cid))
    require(job.filters==dict(sid=ctx["sid"],campaign_id=int(cid),target_type=role),
            "invalid_campaign_scope")
    slot=bounds(day)[0]+timedelta(seconds=7)
    task=queue.Task(ctx["store_id"],job.path,live._scope(job),day,"intraday",slot)
    return daily._Item(job,task,0,"due")


def _receipt(db,ctx,job,until):
    q=SimpleNamespace(profile_id=job.profile_id,campaign_id=str(job.campaign_id))
    args=(ctx["store_id"],ctx["sid"],job.path,snapshot._VERSION,q.campaign_id,
          job.profile_id,until,until)
    for row in db.execute(snapshot._HEADS,args):
        if row[0]!=job.target_type:
            continue
        ref,expected,pages=snapshot._header(row,dict(ctx,published=until),q)
        if ref.day<ctx["last"]:
            continue
        require(ref.day==ctx["last"] and expected==job and ref.state in snapshot.ads.OK
                and snapshot._complete(db,ref,job,pages),"negative_receipt_unverified")
        return ref
    return None


def _plan(db,ctx,profile,now,choice):
    live._authorize(db,ctx,profile)
    _definition(db)
    members=roster(db,ctx,profile,now)
    require(members and (choice=="active" or choice in members),"campaign_not_verified")
    selected=sorted(members) if choice=="active" else [choice]
    day=now.astimezone(PT).date()
    todo=[]
    trace=[]
    retained=0
    for cid in selected:
        for role in ROLES:
            item=_item(ctx,profile,day,cid,role)
            t=item.task
            ref=_receipt(db,ctx,item.job,now)
            prior=queue.status(db,t.store_id,t.task_key)
            if ref:
                require(not prior or prior["status"] in ("captured","checked") and
                        prior["batch_id"]==ref.batch_id,"campaign_task_conflict")
                retained+=1
            else:
                if prior:
                    require(prior["status"] in ("pending","running","retry")
                        and not prior["batch_id"] and prior["not_before"]<=now and not prior["paused"]
                        and (prior["lease_until"] is None or prior["lease_until"]<=now)
                        and (prior["gate_until"] is None or prior["gate_until"]<=now)
                        and (not prior["page"] or prior["offset"]==prior["total"]),"negative_task_held")
                todo.append(item)
            trace.append([cid,members[cid],t.task_key,ref.batch_id if ref else None,
                          [prior[k] for k in ("status","attempt","page","offset","total")] if prior else None])
    pin=digest(canonical(["focus-negatives/1",ctx["manifest_sha256"],str(day),choice,trace]))
    return todo,members,dict(status="planned",day=str(day),release_id=ctx["release_id"],eligible=len(members),
                             selected=len(selected),jobs=len(todo),retained=retained,plan_sha256=pin)


class _Campaign(daily._Lane):
    def bind(self,cid,proof):
        self.cid,self.proof=cid,proof

    def _check_item(self,item):
        require(item==_item(self.ctx,self.policy.profile,self.ctx["last"],self.cid,item.job.target_type),
                "invalid_campaign_scope")
        self._verify()

    def _verify(self):
        self.authorize()
        current,profile=daily.current(self.db),self.policy.profile
        require(current["manifest_sha256"]==self.ctx["manifest_sha256"]
                and current["release_id"]==self.ctx["release_id"],"release_changed")
        require(roster(self.db,current,profile,live._now(self.db)).get(self.cid)==self.proof,
                "campaign_not_verified")

    def _previous(self,item,key):
        raise daily._PriorPending("prior_intraday_pending")

    def permit(self):
        super().permit()
        self._verify()
        self.authorize()

    def _commit(self,lease,job,pages):
        self._verify()
        _definition(self.db)
        require(_receipt(self.db,self.ctx,job,live._now(self.db)) is None,"duplicate_campaign_receipt")
        result=super()._commit(lease,job,pages)
        if result["status"]=="captured":
            ref=_receipt(self.db,self.ctx,job,live._now(self.db))
            require(ref and ref.batch_id==result["batch"] and ref.rows==result["rows"],
                    "negative_receipt_unverified")
        self._verify()
        return result


def execute(choice,limit,seconds,*,pin=None):
    require(choice=="active" or isinstance(choice,str) and _ID.fullmatch(choice),"invalid_campaign_scope")
    require(type(limit) is int and 1<=limit<=16 and type(seconds) is int and 10<=seconds<=400
            and (pin is None or type(pin) is str and queue.HASH.fullmatch(pin)),"invalid_campaign_budget")
    with connection() as (db,scope):
        ctx,profile=daily._session(db)
        require((ctx["store_id"],ctx["sid"],profile)==scope,"invalid_focus_ad_binding")
        policy=live.Policy(profile,ads=(),hourly=(),storage_path="/data",min_free_mib=DATA_RESERVE_MIB,
                           max_db_mib=REPORT_LIMIT_MIB,max_pages=20,max_batch_mib=18)
        if pin is not None:
            live._lock(db,ctx)
        policy.guard(db)
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            now=live._now(db)
            todo,members,info=_plan(db,ctx,profile,now,choice)
        if pin is None:
            return info
        require(pin==info["plan_sha256"],"replan_required")
        if not todo:
            return dict(info,status="complete",completed=[])
        lane=_Campaign(db,ctx,policy,now,time.monotonic()+seconds)
        done=[]
        try:
            with primary.connect(ctx["sid"]) as api:
                for item in todo[:limit]:
                    cid=str(item.job.campaign_id)
                    lane.bind(cid,members[cid])
                    result=lane.capture(item,api,None)
                    done.append(dict(result,role=item.job.target_type))
                    if result["status"] not in snapshot.ads.OK:
                        break
            ok=all(r["status"] in snapshot.ads.OK for r in done)
            return dict(info,status=("complete" if len(todo)==len(done) else "partial") if ok else "held",
                        completed=done,remaining=len(todo)-sum(r["status"] in snapshot.ads.OK for r in done))
        finally:
            lane.close()


def main(args):
    if len(args) not in (4,5) or args[0]!=("--plan" if len(args)==4 else "--fill"):
        return 2
    try:
        report=execute(args[1],int(args[2]),int(args[3]),pin=args[4] if len(args)==5 else None)
    except Exception as exc:
        reason=str(exc) if isinstance(exc,InvalidEvidence) and re.fullmatch("[a-z_]{1,48}",str(exc)) else "unavailable"
        report=dict(status="withheld",reason=reason)
    print(json.dumps(report,sort_keys=True))
    return 0 if report["status"] in ("planned","complete","partial") else 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
