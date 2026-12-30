"""Editable expectations are always tied to a verified, store-specific source identity."""
from collections import defaultdict
from datetime import timedelta
from psycopg.types.json import Jsonb

from m1_db import guard, permit, unchanged, STORE
from m1_admin import exact_date, numeric
from m1_read import paging
from m1_store import PT


def _directory(db):
    # Latest observed bindings are references only. An old observation is never rolled forward.
    templates={}
    for cid,day,parents,proof,b in db.execute("""SELECT DISTINCT ON (object_key,payload->>'field')
            object_key,day,parents,source_digest,payload FROM alerting.source_proof
            WHERE store_id=%s AND kind='binding' ORDER BY object_key,payload->>'field',day DESC,observed_at DESC""",
            (STORE,)):
        if not b.get("plan_key") or b.get("field") not in ("budget","state","bid"):
            continue
        t=templates.setdefault(b["plan_key"],dict(plan_key=b["plan_key"],name=b["name"],field=b["field"],
             observed_day=str(day),bindings=[],revision=0,intervals=[],start_date=str(day),end_date=None))
        t["observed_day"]=max(str(day),t["observed_day"])
        t["bindings"].append(dict(campaign_id=cid,campaign_name=b.get("campaign_name") or cid,
             parents=parents,baseline=b.get("baseline"),proof=proof,observed_day=str(day),
             start_date=(b.get("start_date") or str(day))[:10],end_date=(b.get("end_date") or "")[:10] or None))
    return templates


def _latest(db):
    return {k:dict(plan_key=k,name=name,field=field,revision=v,start_date=str(start),
                   end_date=str(end) if end else None,created_at=at.isoformat(),intervals=[],bindings=[])
            for k,name,field,v,start,end,at in db.execute("""SELECT DISTINCT ON(plan_key)
                plan_key,name,field,revision,start_date,end_date,created_at
             FROM alerting.plan_revision WHERE store_id=%s ORDER BY plan_key,revision DESC""",(STORE,))}


def _ranges(db,head):
    if not head:
        return
    for k,mask,day,start,end,action,value,cap in db.execute("""SELECT i.plan_key,mask,exception_date,
             start_min,end_min,action,value,cap FROM alerting.plan_interval i JOIN
             unnest(%s::text[],%s::bigint[]) h(plan_key,revision) USING(plan_key,revision)
             WHERE store_id=%s ORDER BY plan_key,ordinal""",(list(head),[r["revision"] for r in head.values()],STORE)):
        row=dict(mask=mask,start=start,end=end,action=action)
        if day:
            row["date"]=str(day)
        if value is not None:
            row["value"]=float(value)
        if cap is not None:
            row["cap"]=float(cap)
        head[k]["intervals"].append(row)


def published(db):
    book=_latest(db)
    _ranges(db,book)
    if not book:
        return []
    # Only campaign IDs explicitly reviewed at that revision, with per-day re-confirmation.
    for k,cid,parents,proof,day,b in db.execute("""WITH approved AS (
       SELECT a.plan_key,a.campaign_id,a.parents,r.field FROM alerting.plan_binding a
       JOIN alerting.plan_revision r USING(store_id,plan_key,revision)
       JOIN unnest(%s::text[],%s::bigint[]) h(plan_key,revision) USING(plan_key,revision)
       WHERE a.store_id=%s)
       SELECT DISTINCT ON(a.plan_key,a.campaign_id,p.day) a.plan_key,a.campaign_id,p.parents,
               p.source_digest,p.day,p.payload FROM approved a JOIN alerting.source_proof p
           ON p.store_id=%s AND p.kind='binding' AND p.object_key=a.campaign_id
             AND p.payload->>'plan_key'=a.plan_key AND p.payload->>'field'=a.field AND p.parents=a.parents
       WHERE p.day >= (transaction_timestamp() AT TIME ZONE 'America/Los_Angeles')::date - 48
       ORDER BY a.plan_key,a.campaign_id,p.day,p.observed_at DESC""",
       (list(book),[p["revision"] for p in book.values()],STORE,STORE)):
        book[k]["bindings"].append(dict(campaign_id=cid,parents=parents,baseline=b.get("baseline"),
            start_date=(b.get("start_date") or str(day))[:10],end_date=(b.get("end_date") or "")[:10] or None,
            proof=proof,observed_day=str(day),campaign_name=b.get("campaign_name",cid)))
    # Retain the last reviewed identity if subsequent observations disappear.
    seen={(k,b["campaign_id"]) for k,p in book.items() for b in p["bindings"]}
    for k,cid,b in db.execute("""SELECT a.plan_key,a.campaign_id,a.binding FROM alerting.plan_binding a
       JOIN unnest(%s::text[],%s::bigint[]) h(plan_key,revision) USING(plan_key,revision)
       WHERE a.store_id=%s""",(list(book),[p["revision"] for p in book.values()],STORE)):
        if (k,cid) not in seen:
            book[k]["bindings"].append(b)
    return [p for p in book.values() if p["intervals"]]


def _view(t):
    info={k:t[k] for k in ("plan_key","name","field","revision","observed_day")}
    n=len(t["intervals"])
    return dict(info,bound=len(t["bindings"]),summary=f"已设 {n} 段" if n else "未设时段",
                manual=t.get("manual",False),last_action=t.get("last_action"))


def _all(s):
    directory=_directory(s.db)
    head=_latest(s.db)
    from m1_activity import discovery
    directory.update(discovery(s,directory,head))
    _ranges(s.db,head)
    for k,t in directory.items():
        if k in head:
            guard(t["field"]==head[k]["field"],409,"模板类型已变化，请重新核对。")
            for name in ("revision","intervals","start_date","end_date"):
                t[name]=head[k][name]
        else:
            t["start_date"]=str(s.now.astimezone(PT).date())
        permit(all(set(b["parents"])<=s.access.parents for b in t["bindings"]))
    return directory


def listing(s,q):
    page,size=paging(q)
    needle=q.get("q","").strip().casefold()
    status=q.get("status","all")
    guard(len(needle)<=150 and status in ("all","configured","empty"))
    items=[]
    for t in _all(s).values():
        if status!="all" and (status=="configured")!=bool(t["intervals"]):
            continue
        if needle and needle not in t["name"].casefold() and not any(
           needle in (b["campaign_name"]+" "+b["campaign_id"]+" "+" ".join(b["parents"])).casefold()
           for b in t["bindings"]):
            continue
        items.append(_view(t))
    items.sort(key=lambda r:(r["manual"] and not r["last_action"],-r["bound"],r["name"],r["plan_key"]))
    return dict(items=items[(page-1)*size:page*size],total=len(items))


def _one(s,key):
    t=_all(s).get(key)
    guard(t,404,"尚未找到可核对的模板。")
    return t


def detail(s,key):
    t=_one(s,key)
    ids=[x["campaign_id"] for x in t["bindings"]]
    history=s.db.execute("""SELECT payload FROM alerting.source_proof WHERE store_id=%s AND kind='history'
              AND payload->>'campaign_id'=ANY(%s) AND parents<@%s::text[]
              ORDER BY observed_at DESC LIMIT 100""",(STORE,ids,sorted(s.access.parents)))
    return dict(_view(t),intervals=t["intervals"],start_date=t["start_date"],end_date=t["end_date"],
        bindings=[{k:b[k] for k in ("campaign_id","campaign_name","baseline","observed_day")} for b in t["bindings"]],
        history=[dict(at=h["at"],text=h["text"]) for h, in history if h.get("at") and h.get("text")])


def validate(doc,t,*,preview=False):
    payload=dict(doc)
    registration=payload.pop("registration",None)
    guard(isinstance(registration,dict) if t.get("manual") else "registration" not in doc)
    doc=payload
    guard(doc.keys()=={"revision","start_date","end_date","intervals"} and type(doc["revision"]) is int)
    unchanged(doc["revision"]==t["revision"])
    first=exact_date(doc["start_date"])
    last=exact_date(doc["end_date"],True)
    guard(not last or first<=last,422,"结束日期不能早于开始日期。")
    guard(isinstance(doc["intervals"],list) and len(doc["intervals"])<=512)
    intervals=[]
    segments=defaultdict(list)
    for r in doc["intervals"]:
        guard(isinstance(r,dict) and {"mask","start","end","action"}<=r.keys()
              and r.keys()<={"mask","date","start","end","action","value","cap"})
        mask,a,b,act=r["mask"],r["start"],r["end"],r["action"]
        guard(all(type(n) is int for n in (mask,a,b)) and 0<=a<b<=1440 and 0<=mask<=127)
        day=exact_date(r.get("date"),True)
        guard((not mask)==bool(day) and (not day or first<=day and (not last or last>=day)))
        for tag in ([day] if day else [i for i in range(7) if mask & (1<<i)]):
            guard(all(b<=lo or a>=hi for lo,hi in segments[tag]),422,"时段有重叠，请调整后保存。")
            segments[tag].append((a,b))
        allowed={"budget":("fixed","base"),"state":("pause","enable","base"),"bid":("base",)}
        guard(act in allowed[t["field"]] or (act=="percent" and preview and t["field"]=="bid"),
              422,"比例调价仅可试算，不能作为正式核验时段。")
        row=dict(mask=mask,start=a,end=b,action=act)
        if day:
            row["date"]=day
        if act in ("fixed","percent"):
            row["value"]=numeric(r.get("value"),0.01 if act=="fixed" else -100,1000000)
        else:
            guard(r.get("value") is None)
        if r.get("cap") is not None:
            guard(act=="percent",422,"只有比例试算可设置上限。")
            row["cap"]=numeric(r["cap"],0.01,1000000)
        intervals.append(row)
    draft=dict(t,start_date=first,end_date=last,intervals=intervals)
    if t.get("manual"):
        from m1_activity import confirm_activity
        return confirm_activity(draft,registration,preview=preview)
    return draft


def preview(s,key,doc):
    import m1_plan
    draft=validate(doc,_one(s,key),preview=True)
    today=s.now.astimezone(PT).date()
    rows=m1_plan.preview(draft,today+timedelta(days=7-today.weekday()))
    return dict(items=rows[:100],total=len(rows))


def save(s,key,doc):
    draft=validate(doc,_one(s,key))
    if draft.get("manual"):
        guard(draft["observed_day"]==str(s.now.astimezone(PT).date()),409,"请等待今天的活动信息更新后再保存。")
    rev=draft["revision"]+1
    s.db.execute("""INSERT INTO alerting.plan_revision(store_id,plan_key,revision,name,field,
              start_date,end_date,actor) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
              (STORE,key,rev,draft["name"],draft["field"],draft["start_date"],draft["end_date"],s.actor))
    with s.db.cursor() as cur:
        cur.executemany("""INSERT INTO alerting.plan_interval(store_id,plan_key,revision,ordinal,
           mask,exception_date,start_min,end_min,action,value,cap) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
           [(STORE,key,rev,i,r["mask"],r.get("date"),r["start"],r["end"],r["action"],r.get("value"),r.get("cap"))
            for i,r in enumerate(draft["intervals"])])
        cur.executemany("""INSERT INTO alerting.plan_binding(store_id,plan_key,revision,campaign_id,
           parents,observed_day,proof,binding) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
           [(STORE,key,rev,b["campaign_id"],b["parents"],b["observed_day"],b["proof"],Jsonb(b))
            for b in draft["bindings"]])
    return detail(s,key)
