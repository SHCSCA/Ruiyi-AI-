"""Register explicit SP expectations without treating an operation as a template."""
from datetime import timedelta

from m1_db import STORE, guard, permit
from m1_rule import PT, fingerprint
from m1_admin import numeric


def candidates(day,heads,actions,linked,prior):
    """History is a hint only. Never derive interval, direction, or original budget from it."""
    result={}
    for cid,head in heads.items():
        if head.get("ad_type")!="SP" or head.get("state")=="ARCHIVED" or not head.get("parents"):
            continue
        parents=sorted(head["parents"])
        key="activity-"+fingerprint(STORE,cid,"budget",parents)
        saved=prior.get(key)
        if (cid in linked or head.get("template")) and not saved:
            continue
        evidence=actions.get(cid)
        if not evidence and not saved and head.get("state")!="ENABLED":
            continue
        name=head.get("name") or "广告活动 "+cid
        binding=dict(campaign_id=cid,campaign_name=name,parents=parents,observed_day=str(day),
                     baseline=(saved or {}).get("baseline"),manual=True)
        result[key]=dict(plan_key=key,name=name,field="budget",manual=True,
                         last_action=evidence,observed_day=str(day),bindings=[binding],
                         revision=0,intervals=[],start_date=str(day),end_date=None)
    return result


def discovery(s,directory,latest):
    head=s.db.execute("""SELECT day,payload FROM alerting.source_proof
       WHERE kind='directory' AND object_key='ads' AND store_id=%s
       ORDER BY day DESC,observed_at DESC LIMIT 1""",(STORE,)).fetchone()
    if not head or head[1].get("_scope")!=s.access.scope_version:
        return {}
    day,blob=head
    heads={c:h for c,h in blob.get("heads",{}).items()
           if h.get("parents") and set(h["parents"])<=s.access.parents}
    linked={b["campaign_id"] for t in directory.values() if t["field"]=="budget"
            for b in t["bindings"] if b["observed_day"]==str(day)}
    actions={}
    for d,payload in s.db.execute("""SELECT DISTINCT ON(day) day,payload FROM alerting.source_proof
        WHERE store_id=%s AND kind='operation' AND object_key='SP' AND day BETWEEN %s AND %s
        ORDER BY day,observed_at DESC,source_digest DESC""",(STORE,day-timedelta(days=6),day)):
        if payload.get("_scope")!=s.access.scope_version:
            continue
        for cid,entries in payload.get("actions",{}).items():
            if cid in heads and any(e[0]=="budget" and e[2]=="schedule" and
                                   sorted(e[6])==heads[cid]["parents"] for e in entries):
                actions[cid]=str(d)
    manual=[k for k in latest if k.startswith("activity-")]
    saved={}
    if manual:
        for key,binding in s.db.execute("""SELECT b.plan_key,b.binding FROM alerting.plan_binding b
            JOIN unnest(%s::text[],%s::bigint[]) x(plan_key,revision) USING(plan_key,revision)
            WHERE b.store_id=%s""",(manual,[latest[k]["revision"] for k in manual],STORE)):
            if binding.get("manual"):
                saved[key]=binding
    return candidates(day,heads,actions,linked,saved)


def confirm_activity(t,doc,*,preview):
    """User-entered base is part of this immutable revision, never written to supplier proof."""
    guard(set(doc)=={"baseline","confirmed"} and type(doc["confirmed"]) is bool)
    guard(preview or doc["confirmed"],422,"请先对照领星确认活动、基础预算和生效时段。")
    value=doc["baseline"]
    if not (value is None and preview):
        value=numeric(value,0.01,1000000)
    binding,=t["bindings"]
    permit(t["plan_key"]=="activity-"+fingerprint(STORE,binding["campaign_id"],"budget",binding["parents"]))
    checked=dict(binding,baseline=value,manual=True,confirmed=doc["confirmed"],
                 start_date=t["start_date"],end_date=t["end_date"],
                 proof=fingerprint("admin-confirmed",t["plan_key"],t["revision"]+1,value,
                                   t["start_date"],t["end_date"],t["intervals"]))
    return dict(t,bindings=[checked])
