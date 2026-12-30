"""Only authorized rows participate in sorting, grouping, counts, or marker lookup."""
from datetime import date,timedelta
import re

from m1_db import guard, permit, unchanged, STORE, READ, NEEDS
from m1_store import preferences, PT

QUEUES=("pending","followup","growth","closed")
LEVELS=("P0","P1")
FIELDS="""public_id,revision,workflow,severity,category,parents,business_day,updated_at,
           body - 'groups' - 'proofs' - 'key' - 'verdict' AS content"""
QUEUED="""CASE WHEN verdict='waiting' THEN 'sync'
    WHEN workflow IN ('revoked','snoozed','resolved') THEN 'closed'
    WHEN severity='OPP' THEN 'growth' ELSE workflow END"""
ORDER="CASE severity WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END, updated_at DESC, public_id"
LABELS={"resolved":"已处理","snoozed":"7 天内不再提醒","followup":"待复查","undo":"已撤销操作",
        "due":"复查时间已到","waiting":"数据待同步","normal":"已恢复","manual":"已由人工调整",
        "hit":"已发现异常","revoked":"已自动撤销"}


def paging(q):
    n=str(q.get("page","1"))
    limit=str(q.get("page_size","20"))
    guard(re.fullmatch("[1-9][0-9]{0,5}",n) and limit in ("5","10","20","30","50"))
    return int(n),int(limit)


def public(row):
    pid,rev,status,severity,category,parents,day,at,body=row[:9]
    item={k:body.get(k,"") for k in ("object","product","rule","title","reason","actual","standard","scene")}
    return dict(item,public_id=pid,revision=rev,status=status,severity=severity,category=category,
                parents=parents,day=str(day),updated_at=at.isoformat())


def filtered(q):
    where=["store_id=%s","(admitted OR verdict='waiting')"]
    args=[STORE]
    term=q.get("q","").strip().lower()
    guard(len(term)<=200 and "\0" not in term)
    if term:
        where.append("""strpos(lower(concat_ws(' ',public_id,body->>'product',body->>'object',
           body->>'title',body->'scene'->>'child_asin',body->'scene'->>'campaign_id',
           body->'scene'->>'term',array_to_string(parents,' '))),%s)>0""")
        args.append(term)
    if q.get("parent_asin"):
        where.append("parents @> ARRAY[%s]::text[]")
        args.append(q["parent_asin"])
    if q.get("category"):
        guard(q["category"] in NEEDS)
        where.append("category=%s")
        args.append(q["category"])
    if q.get("severity"):
        guard(q["severity"] in LEVELS)
        where.append("severity=%s")
        args.append(q["severity"])
    if q.get("group_key"):
        guard(len(q["group_key"])<=160)
        where.append("body->>'group_key'=%s")
        args.append(q["group_key"])
    return " AND ".join(where),args


def stats(db,where,args):
    rows=db.execute(f"""SELECT {QUEUED} AS queue, count(*), count(*) FILTER(WHERE severity='P0'),
                 max(updated_at),sum(revision) FROM alerting.incident WHERE {where} GROUP BY 1""",args)
    counts=dict.fromkeys((*QUEUES,"urgent","sync"),0)
    rev=0
    for key,count,urgent,at,total in rows:
        counts[key]=count
        if key=="pending":
            counts["urgent"]=urgent
        rev+=int(total)
    return counts,rev


def summary(s):
    counts,rev=stats(s.db,"store_id=%s AND (admitted OR verdict='waiting')",[STORE])
    rows=s.db.execute(f"""SELECT {FIELDS} FROM alerting.incident WHERE store_id=%s
       AND workflow='pending' AND verdict='hit' AND severity<>'OPP' ORDER BY {ORDER} LIMIT 5""",(STORE,))
    return dict(enabled=True,capabilities=sorted(s.caps),revision=rev,counts=counts,
                items=[public(r) for r in rows],preferences=preferences(s),today=str(s.now.astimezone(PT).date()))


def listing(s,q):
    page,size=paging(q)
    queue=q.get("queue","pending")
    guard(queue in QUEUES)
    where,args=filtered(q)
    guard(q.get("watched","0") in ("0","1"))
    if q.get("watched")=="1":
        where+=" AND parents && %s::text[]"
        args.append(preferences(s)["parents"])
    counts,rev=stats(s.db,where,args)
    # Only the authorized subset enters this query. A group has no mutable identity.
    group="public_id" if q.get("group_key") else "coalesce(nullif(body->>'group_key',''),public_id)"
    base=f"""WITH matched AS (SELECT {FIELDS},{group} AS g FROM alerting.incident
           WHERE {where} AND ({QUEUED})=%s), ordered AS (
           SELECT *,count(*) OVER (PARTITION BY g) AS members,
           row_number() OVER (PARTITION BY g ORDER BY {ORDER}) AS rn FROM matched)"""
    rows=s.db.execute(base+f""" SELECT *,count(*) OVER() FROM ordered WHERE rn=1
                    ORDER BY {ORDER} LIMIT %s OFFSET %s""",(*args,queue,size,(page-1)*size)).fetchall()
    items=[]
    for row in rows:
        item=public(row)
        if row[10]>1:
            item.update(group_key=row[9],member_count=row[10])
        items.append(item)
    total=rows[0][-1] if rows else 0
    if page>1 and not rows:
        total=s.db.execute(base+" SELECT count(*) FROM ordered WHERE rn=1",(*args,queue)).fetchone()[0]
    health=s.db.execute(f"""SELECT body->>'title',body->>'reason',max(updated_at) FROM alerting.incident
        WHERE {where} AND verdict='waiting' GROUP BY 1,2 ORDER BY 3 DESC,1 LIMIT 20""",args)
    return dict(items=items,revision=rev,total=total,page=page,page_size=size,counts=counts,
                health=[dict(title=a,reason=b,at=c.isoformat()) for a,b,c in health])


def detail(s,pid):
    row=s.db.execute(f"""SELECT {FIELDS},body->'groups',verdict,series_key FROM alerting.incident
        WHERE store_id=%s AND public_id=%s AND admitted""",(STORE,pid)).fetchone()
    guard(row and row[10]!="waiting",404,"这条提醒暂不可查看。")
    item=public(row)
    today=s.now.astimezone(PT).date()
    days={}
    events=[]
    for day,at,action,actor,text,reason,level,source_id in s.db.execute("""SELECT day,created_at,action,actor,
           coalesce(data->>'title',data->>'text'),data->>'reason',data->>'severity',public_id
           FROM alerting.incident_event WHERE store_id=%s AND
            (public_id=%s OR (day>=%s AND public_id IN
                (SELECT public_id FROM alerting.incident WHERE store_id=%s AND series_key=%s)))
           ORDER BY created_at DESC, revision DESC""",(STORE,pid,today-timedelta(days=29),STORE,row[11])):
        label=LABELS.get(action,"更新")
        if source_id==pid and len(events)<60:
            events.append(dict(at=at.isoformat(),text=((actor+" · ") if actor else "")+(text or label)))
        if action in ("hit","normal","revoked","manual","waiting"):
            kind=level if action=="hit" else {"waiting":"missing","revoked":"revoked"}.get(action,"normal")
            days.setdefault(day,dict(day=str(day),kind=kind,text=text or label,result=reason or label))
    trend=[days.get(d,dict(day=str(d),kind="missing",text="当天没有可核对的记录",result="暂不判断"))
           for d in (today-timedelta(days=i) for i in range(29,-1,-1))]
    return dict(item,trend=trend,events=events,groups=row[9] or [])


def parents(s,q):
    page,size=paging(q)
    needle=q.get("q","").casefold().strip()
    guard(len(needle)<=160)
    from w5_directory import labels
    cats=labels(s.db,s.ctx,s.access,{})
    titles={}
    for parent,title in s.db.execute("""SELECT d.parent_asin,d.title FROM w5.dm_child_daily d
       JOIN w5.publish_day h USING(store_id,sid,marketplace,pacific_date,batch_id)
       WHERE h.store_id=%s AND h.release_id=%s AND h.domain='product'
       AND d.pacific_date=%s AND d.title IS NOT NULL ORDER BY d.parent_asin,d.child_asin""",
       (STORE,s.ctx.get("base_id",s.ctx["release_id"]),s.ctx["last"])):
        titles.setdefault(parent,[]).append(title[:280])
    items=[]
    for p in sorted(s.access.parents):
        family=titles.get(p,[])
        match=next((x for x in family if needle in x.casefold()),None)
        if match or needle in p.casefold():
            items.append(dict(asin=p,name=match or next(iter(family),p),category=cats.get(p,["unclassified"])[0]))
    return dict(items=items[(page-1)*size:page*size],total=len(items))


def markers(s,doc):
    guard(set(doc)<={"view","keys","start_date","end_date","release_id","category"})
    view=doc.get("view")
    keys=doc.get("keys",[])
    guard(view in ("overview","matrix","ads","terms") and isinstance(keys,list) and len(keys)<=50)
    permit(s.access.allows(view+":read"))
    unchanged(s.ctx["release_id"]==doc.get("release_id"))
    try:
        first,last=[date.fromisoformat(doc[k]) for k in ("start_date","end_date")]
    except (ValueError,TypeError,KeyError):
        guard(False)
    guard(0<=(last-first).days<=365)
    allowed=set(s.access.parents)
    if doc.get("category"):
        from w5_directory import labels
        allowed&={p for p,(c,_) in labels(s.db,s.ctx,s.access,{}).items() if c==doc["category"]}
    if view=="overview":
        rows=s.db.execute(f"""SELECT {FIELDS} FROM alerting.incident WHERE store_id=%s
          AND workflow='pending' AND verdict='hit' AND severity='P0' AND parents<@%s
          AND business_day BETWEEN %s AND %s ORDER BY {ORDER} LIMIT 3""",(STORE,sorted(allowed),first,last))
        return dict(items=[public(r) for r in rows],markers=[])
    clauses=[]
    args=[]
    for key in keys:
        guard(isinstance(key,dict) and all(isinstance(v,str) for v in key.values()))
        if view=="matrix":
            p=key.get("parent_asin")
            child=key.get("child_asin")
            guard(p or child)
            clauses.append("(parents @> ARRAY[%s]::text[])" if not child else "(body->'scene'->>'child_asin'=%s)")
            args.append(child or p)
        else:
            fields=("campaign_id","group_id","term") if view=="terms" else ("campaign_id","ad_type")
            guard(all(key.get(k) for k in fields))
            clauses.append("("+" AND ".join("body->'scene'->>'"+k+"'=%s" for k in fields)+")")
            args.extend([key[k] for k in fields])
    hits={}
    if clauses:
        condition=" OR ".join(clauses)
        for row in s.db.execute(f"""SELECT {FIELDS} FROM alerting.incident WHERE store_id=%s
               AND workflow='pending' AND verdict='hit' AND parents<@%s AND business_day BETWEEN %s AND %s
               AND ({condition}) ORDER BY {ORDER}""",[STORE,sorted(allowed),first,last,*args]):
            item=public(row)
            scene=item["scene"]
            if view=="matrix":
                labels=[*item["parents"],scene.get("child_asin")]
            else:
                labels=[tuple(scene.get(k) for k in fields)]
            for label in labels:
                hits.setdefault(label,item)
    def selected(k):
        return (k.get("child_asin") or k.get("parent_asin")) if view=="matrix" else tuple(k.get(f) for f in fields)
    return dict(items=[],markers=[hits.get(selected(k)) for k in keys])
