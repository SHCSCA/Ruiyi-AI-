"""Authenticated store administration. Only host-provisioned destination handles are legal."""
from datetime import time
from uuid import UUID
import re
from psycopg.types.json import Jsonb

from m1_db import guard,permit,unchanged,READ
from m2_common import (STORE,DAY,M,S,MODES,channel,day,digest,live,active,
                       capacity_state,one,rows,enqueue,quiet_until,STATUS)
from m2_shutdown import cancel

OPTIONS={"mode","daily_limit","quiet_start","quiet_end","brief_enabled","brief_time",
         "send_empty","p0_enabled","detail"}
META={"request_id","revision"}


def mutation(s,doc,action):
    guard(META<=doc.keys() and type(doc["revision"]) is int and isinstance(doc["request_id"],str))
    try:
        guard(str(UUID(doc["request_id"]))==doc["request_id"])
    except ValueError:
        guard(False)
    ch=channel(s.db,True)
    key="notification/"+doc["request_id"]
    previous=one(s.db,"""SELECT data FROM alerting.change_log WHERE store_id=%s AND subject=%s""",(STORE,key))
    fingerprint=digest([s.actor,action,doc])
    if previous:
        unchanged(previous["data"]["fingerprint"]==fingerprint)
        return ch,previous["data"]
    unchanged(doc["revision"]==ch["revision"])
    return ch,None


def receipt(s,doc,action,job=None):
    evidence=dict(fingerprint=digest([s.actor,action,doc]),action=action)
    if job:
        evidence["id"]=str(job)
    s.db.execute("""INSERT INTO alerting.change_log(store_id,actor,subject,revision,data)
        VALUES(%s,%s,%s,%s,%s)""",(STORE,s.actor,"notification/"+doc["request_id"],doc["revision"],Jsonb(evidence)))


def check_live(s,ch):
    guard(live(ch,s.now),409,"发送服务未就绪，请稍后再试。")
    guard(capacity_state(s.db)<2,503,"可用空间不足，已暂停发送。")


def options(s,ch):
    """Destination IDs never enter the web process. Only labels and opaque stable handles."""
    return [dict(key=key,label=v["label"],kind=v["kind"],account="、".join(v["actors"]))
            for key,v in sorted(ch["host_targets"].items()) if v["kind"]==ch["host_mode"]!="SELF"]


def self_key(ch):
    t=ch["host_targets"]
    if ch["host_mode"]=="SELF" and len(t)==1:
        k,v=next(iter(t.items()))
        if v["kind"]=="SELF" and v["actors"]==[ch["self_actor"]]:
            return k
    return None


def test_state(s,ch):
    from m1_store import preferences
    k=self_key(ch)
    t=s.now
    usage=one(s.db,"""SELECT sum(used) AS used,max(tests) AS tests FROM alerting.notify_day
        WHERE store_id=%s AND bj_day=%s AND (target=%s OR %s::text IS NULL)""",(STORE,day(t),k,k))
    used=int(usage["used"] or 0)
    if not k or not active(ch,t) or ch["self_actor"]!=s.actor or READ not in s.caps:
        return used,0,False
    prev=one(s.db,"""SELECT max(greatest(created_at,updated_at)) AS last,
         count(*) FILTER(WHERE created_at>=%s AND status NOT IN ('cancelled','failed','suppressed')) AS pending
         FROM alerting.notify_job WHERE store_id=%s AND target=%s AND kind='test'""",
         (t-10*M,STORE,k))
    wait=max(0,int((prev["last"]+10*M-t).total_seconds()+.99)) if prev["last"] else 0
    pref=preferences(s)
    quiet=quiet_until(t,[(ch["quiet_start"],ch["quiet_end"]),(pref["quiet_start"],pref["quiet_end"])])
    booked=one(s.db,"""SELECT status FROM alerting.notify_brief
         WHERE store_id=%s AND target=%s AND bj_day=%s""",(STORE,k,day(t)))
    from m2_queue import spare
    ok=not wait and not prev["pending"] and (usage["tests"] or 0)<2 and quiet<=t
    return used,wait,ok and used<spare(t,ch,booked,"test")


def view(s):
    ch=channel(s.db)
    used,wait,test=test_state(s,ch)
    state=ch["capacity_state"]
    warning=("可用空间不足，已暂停发送" if state>=2 else "发送记录空间即将用完" if state else "")
    key=self_key(ch)
    return dict(revision=ch["revision"],mode=ch["mode"],max_mode=ch["host_mode"],ready=live(ch,s.now),
                warning=warning,used=used,self_label=ch["host_targets"][key]["label"] if key else "本人",
                can_test=test,test_wait=wait,targets=options(s,ch),
                **{k:ch[k].strftime("%H:%M") if isinstance(ch[k],time) else ch[k] for k in OPTIONS-{"mode"}})


def install_route(db,ch,k,parents,enabled):
    host=ch["host_targets"][k]
    db.execute("""INSERT INTO alerting.notify_route(store_id,epoch,target,kind,actors,label,parents,enabled)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(store_id,epoch,target) DO UPDATE SET actors=excluded.actors,label=excluded.label,
          parents=excluded.parents,enabled=excluded.enabled,kind=excluded.kind""",
        (STORE,ch["epoch"],k,host["kind"],host["actors"],host["label"],parents,enabled))


def save(s,doc):
    ch,old=mutation(s,doc,'channel')
    if old:
        return view(s)
    guard(doc.keys()==META|OPTIONS or (doc.keys()==META|{"mode"} and doc["mode"]=="OFF"))
    mode=doc["mode"]
    guard(mode in MODES)
    closing=mode=="OFF" and ch["mode"]!="OFF"
    if not closing:
        check_live(s,ch)
    if mode!="OFF":
        permit(ch["host_mode"]==mode and ch["mode"] in (mode,"OFF"))
    if mode=="SELF":
        k=self_key(ch)
        permit(k and ch["self_actor"]==s.actor and READ in s.caps)
        install_route(s.db,ch,k,[],True)
    if mode in ("TEAM_DM","GROUP"):
        eligible=[x["key"] for x in options(s,ch)]
        permit(s.db.execute("""SELECT 1 FROM alerting.notify_route WHERE store_id=%s AND epoch=%s
          AND enabled AND kind=%s AND target=ANY(%s::text[])""",(STORE,ch["epoch"],mode,eligible)).fetchone())
    if closing:
        cancel(s.db,s.now,ch["epoch"])
    if "brief_time" in doc:
        guard(type(doc["daily_limit"]) is int and 1<=doc["daily_limit"]<=10 and
              all(type(doc[k]) is bool for k in ("brief_enabled","send_empty","p0_enabled")) and
              doc["detail"] in ("summary","minimal") and doc["brief_time"]=="08:30")
        guard(all(isinstance(doc[x],str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",doc[x])
                  for x in ("quiet_start","quiet_end")) and doc["quiet_start"]!=doc["quiet_end"])
        s.db.execute("""UPDATE alerting.notify_channel SET daily_limit=%s,quiet_start=%s,quiet_end=%s,
             brief_enabled=%s,send_empty=%s,p0_enabled=%s,detail=%s WHERE store_id=%s""",
             (doc["daily_limit"],doc["quiet_start"],doc["quiet_end"],doc["brief_enabled"],doc["send_empty"],
              doc["p0_enabled"],"minimal" if ch["host_mode"]!="SELF" else doc["detail"],STORE))
    s.db.execute("""UPDATE alerting.notify_channel SET mode=%s,epoch=epoch+%s,revision=revision+1,
          enabled_at=CASE WHEN %s THEN NULL ELSE coalesce(enabled_at,clock_timestamp()) END
          WHERE store_id=%s""",(mode,int(closing),mode=="OFF",STORE))
    receipt(s,doc,'channel')
    return view(s)


def routes(s):
    ch=channel(s.db)
    saved={r["target"]:r for r in rows(s.db,"""SELECT * FROM alerting.notify_route
        WHERE store_id=%s AND epoch=%s""",(STORE,ch["epoch"]))}
    items=[]
    for obj in options(s,ch):
        r=saved.get(obj["key"])
        items.append(dict(obj,enabled=bool(r and r["enabled"]),parents=r["parents"] if r else []))
    from m1_read import _parent_names
    parents=sorted(s.access.parents)
    titles=_parent_names(s,parents) if s.ctx else {}
    return dict(revision=ch["revision"],items=items,parents=[dict(asin=p,name=titles.get(p) or p) for p in parents])


def update_routes(s,doc):
    ch,old=mutation(s,doc,'routes')
    permit(ch["mode"]=="OFF" and ch["host_mode"] in ("TEAM_DM","GROUP"))
    if old:
        return routes(s)
    check_live(s,ch)
    guard(doc.keys()==META|{"items"} and isinstance(doc["items"],list) and 1<=len(doc["items"])<=200)
    valid={v["key"] for v in options(s,ch)}
    for item in doc["items"]:
        guard(isinstance(item,dict) and item.keys()=={"key","enabled","parents"}
            and type(item["enabled"]) is bool and isinstance(item["key"],str) and isinstance(item["parents"],list)
            and all(isinstance(v,str) for v in item["parents"]))
        permit(item["key"] in valid and set(item["parents"])<=s.access.parents)
        guard(len(set(item["parents"]))==len(item["parents"]))
        valid.remove(item["key"])
        install_route(s.db,ch,item["key"],sorted(item["parents"]),item["enabled"])
    s.db.execute("UPDATE alerting.notify_channel SET revision=revision+1 WHERE store_id=%s",(STORE,))
    receipt(s,doc,'routes')
    return routes(s)


def test_message(s,doc):
    guard(doc.keys()==META)
    ch,old=mutation(s,doc,"test")
    permit(ch["self_actor"]==s.actor and READ in s.caps)
    if old:
        return dict(id=old["id"],status="已受理",test_wait=test_state(s,ch)[1])
    check_live(s,ch)
    k=self_key(ch)
    permit(k and ch["mode"]=="SELF")
    guard(test_state(s,ch)[2],429,"请在可发送时段内核对额度和冷却时间。")
    job=enqueue(s.db,ch,k,"test",doc["request_id"],s.now,s.now,s.now+5*M)
    unchanged(job is not None)
    receipt(s,doc,'test',job["id"])
    return dict(id=str(job["id"]),status=STATUS["queued"],test_wait=600)
