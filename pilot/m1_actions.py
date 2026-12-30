"""Compare-and-swap, request replay and actor-bound compensating events."""
from datetime import datetime, time, timedelta
import re
from uuid import UUID

from psycopg.types.json import Jsonb

from m1_db import STORE, guard, unchanged, permit
from m1_store import PT, event, preferences

LABELS={"resolved":"标记已处理","snoozed":"7 天内不再提醒","followup":"明天复查","undo":"已撤销上次操作"}


def identity(key):
    try:
        return str(UUID(str(key)))
    except (ValueError,TypeError):
        guard(False)


def _rows(db, ids):
    rows=db.execute("""SELECT public_id,revision,workflow,followup_at,snooze_until,actor,parents,
                       category,verdict,severity FROM alerting.incident
            WHERE store_id=%s AND public_id=ANY(%s) ORDER BY public_id FOR UPDATE""",(STORE,ids)).fetchall()
    permit(len(rows)==len(ids))
    return rows


def _receipt(s,key):
    return s.db.execute("""SELECT request,changes FROM alerting.action_receipt
            WHERE store_id=%s AND actor=%s AND request_id=%s""",(STORE,s.actor,key)).fetchone()


def change(s,doc,undo=False):
    req=identity(doc.get("request_id"))
    previous=_receipt(s,req)
    if previous:
        unchanged(previous[0]==doc)
        _rows(s.db,list(previous[1]))
        return dict(request_id=req,count=len(previous[1]))
    if undo:
        guard(set(doc)=={"request_id","original_id"})
        receipt=_receipt(s,identity(doc["original_id"]))
        permit(receipt and "action" in receipt[0])
        old=receipt[1]
        ids={k:v["revision"] for k,v in old.items()}
        action="undo"
    else:
        guard(set(doc)=={"request_id","items","action"})
        action=doc["action"]
        guard(action in ("resolved","snoozed","followup"))
        items=doc["items"]
        guard(isinstance(items,list) and 0<len(items)<=50 and (action!="resolved" or len(items)==1))
        ids={}
        for it in items:
            guard(isinstance(it,dict) and set(it)=={"public_id","revision"}
                  and isinstance(it["public_id"],str) and re.fullmatch("[a-f0-9]{32}",it["public_id"])
                  and type(it["revision"]) is int and it["public_id"] not in ids)
            ids[it["public_id"]]=it["revision"]
    changes={}
    scope=set()
    day=s.now.astimezone(PT).date()
    for pid,rev,status,due,until,last,parents,cat,verdict,level in _rows(s.db,sorted(ids)):
        unchanged(ids[pid]==rev and verdict=="hit" and status!="revoked" and level!="OPP")
        scope.update(parents)
        changes[pid]=dict(revision=rev+1,status=status,followup=due.isoformat() if due else None,
                          snooze=until.isoformat() if until else None)
        if undo:
            permit(last==s.actor)
            info=old[pid]
            target=info["status"]
            follow=info["followup"]
            snooze=info["snooze"]
            if (follow or snooze) and datetime.fromisoformat(follow or snooze)<=s.now:
                target,follow,snooze="pending",None,None
        else:
            unchanged((status in ("pending","followup") and status!=action) or
                      (status=="snoozed" and action=="resolved"))
            target=action
            follow=datetime.combine(day+timedelta(days=1),time.min,PT) if action=="followup" else None
            snooze=s.now+timedelta(days=7) if action=="snoozed" else None
        updated=s.db.execute("""UPDATE alerting.incident SET workflow=%s,revision=revision+1,actor=%s,
                followup_at=%s,snooze_until=%s,updated_at=%s
                WHERE store_id=%s AND public_id=%s AND revision=%s""",
                (target,s.actor,follow,snooze,s.now,STORE,pid,rev))
        unchanged(updated.rowcount==1)
        event(s.db,pid,rev+1,parents,cat,day,s.now,action,{"text":LABELS[action],"request":req},s.actor)
    s.db.execute("""INSERT INTO alerting.action_receipt(store_id,actor,request_id,parents,request,changes)
                 VALUES(%s,%s,%s,%s,%s,%s)""",(STORE,s.actor,req,sorted(scope),Jsonb(doc),Jsonb(changes)))
    return dict(request_id=req,count=len(ids))


def save_pref(s,doc):
    guard(set(doc)=={"revision","queue","parents","urgent_only","quiet_start","quiet_end"})
    guard(type(doc["revision"]) is int and doc["queue"] in ("pending","followup","closed","growth")
          and isinstance(doc["urgent_only"],bool) and isinstance(doc["parents"],list)
          and all(isinstance(p,str) and p in s.access.parents for p in doc["parents"])
          and len(set(doc["parents"]))==len(doc["parents"]))
    for k in ["quiet_start","quiet_end"]:
        guard(isinstance(doc[k],str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",doc[k]))
    unchanged(doc["revision"]==preferences(s)["revision"])
    rev=doc.pop("revision")
    saved=s.db.execute("""INSERT INTO alerting.user_pref(store_id,actor,prefs,revision)
            VALUES(%s,%s,%s,%s) ON CONFLICT(store_id,actor) DO UPDATE SET
            prefs=excluded.prefs,revision=excluded.revision
            WHERE alerting.user_pref.revision=excluded.revision-1""",(STORE,s.actor,Jsonb(doc),rev+1))
    unchanged(saved.rowcount==1)
    return preferences(s)
