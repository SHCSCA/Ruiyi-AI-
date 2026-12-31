"""Two scoped, read-only term review routes. No query may select its own grant."""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, localcontext
from functools import wraps
import re
from threading import BoundedSemaphore

from fastapi import APIRouter, HTTPException, Request

from m3_review_rollup import norm, DAY, ZERO
from m3_review_rules import LABELS, ORDER, cautions, classify, series, source_text
from v6_data_routes import response
from v6_metrics import PT
from v6_store import digest
from w4_access import snapshot
from w4_ads_common import safe

router=APIRouter(prefix="/api/v2/terms")
_READERS=BoundedSemaphore(4)
_KEY=re.compile("[a-f0-9]{64}")
_SIZE=20


def admitted(endpoint):
    # Queue before acquiring a connection. Leave two of the six Web slots for legacy reads.
    @wraps(endpoint)
    def bounded(*args,**kwargs):
        if not _READERS.acquire(timeout=2.8):
            raise HTTPException(503,"审查数据正在加载，请稍后重试。")
        try:
            return endpoint(*args,**kwargs)
        finally:
            _READERS.release()
    return bounded


def _check(ok):
    if not ok:
        raise HTTPException(422,"请核对审查范围或搜索条件。")


def _query(q,detail):
    allowed={"release_id","queue","parent_asin","q"} | (set() if detail else {"cursor","focus"})
    _check(not (set(q)-allowed) and q.get("queue","todo") in ("todo","blocked"))
    for n in ("focus","cursor"):
        if n in q:
            _check(_KEY.fullmatch(q[n]) and not detail)
    _check("cursor" not in q or ("release_id" in q and "focus" not in q))
    if detail:
        _check(_KEY.fullmatch(detail))
    token=q.get("q","")
    _check(len(token)<=800 and re.fullmatch("[a-zA-Z0-9_-]*",token))
    try:
        raw=urlsafe_b64decode(token+"="*(-len(token)%4))
        value=raw.decode()
    except (ValueError,UnicodeError) as exc:
        raise HTTPException(422,"请核对搜索内容。") from exc
    _check(len(value)<=160 and '\x00' not in value and urlsafe_b64encode(raw).decode().rstrip("=")==token)
    return norm(value)


def _product(db,ctx,access,children):
    if not children or not access.allows("matrix:read"):
        return {},{}
    args={"s":ctx["store_id"],"r":ctx.get("base_id",ctx["release_id"]),
          "d":ctx["closed_through"],"children":list(children)}
    watch={child:tuple(norm(t) for t in words or [] if norm(t)) for child,words in db.execute("""
        SELECT child_asin,rank_keywords FROM w5.profiles WHERE store_id=%(s)s
        AND child_asin=ANY(%(children)s::text[])""",args)}
    titles=dict(db.execute("""SELECT child_asin,title FROM w5.publish_day p
        JOIN w5.dm_child_daily a USING(store_id,sid,marketplace,pacific_date,batch_id)
        WHERE p.store_id=%(s)s AND p.release_id=%(r)s AND p.domain='product'
        AND p.pacific_date=%(d)s AND a.child_asin=ANY(%(children)s::text[])""",args))
    return watch,titles


def _daily(db,ctx,c,g,words):
    args=dict(s=ctx["store_id"],r=ctx.get("base_id",ctx["release_id"]),c=c,g=g,
              d=ctx["closed_through"],terms=[t["term"] for t in words])
    by_word=defaultdict(dict)
    for term,d,amount,clicks,ok in db.execute("""SELECT t.term,p.pacific_date,sum(t.spend),sum(t.clicks),
            bool_and(t.spend IS NOT NULL AND t.clicks IS NOT NULL AND t.spend>=0 AND t.clicks>=0)
        FROM w5.publish_day p JOIN w5.dm_search_term_daily t
             USING(store_id,sid,marketplace,pacific_date,batch_id)
        WHERE p.store_id=%(s)s AND p.release_id=%(r)s AND p.domain='ads'
          AND p.pacific_date BETWEEN %(d)s::date-29 AND %(d)s AND t.campaign_id=%(c)s AND t.group_id=%(g)s
          AND t.term=ANY(%(terms)s::text[]) AND t.target_kind<>'masked_product' GROUP BY 1,2""",args):
        if not ok:
            raise HTTPException(409,"部分搜索词明细仍待核实。")
        by_word[term][d]=amount,int(clicks)
    # Only groups with 30 proofs and a validated complete report pair per date can reach here.
    for row in words:
        extra,spend,clicks=series(args["d"],by_word[row["term"]])
        if (spend,clicks)!=(row["spend"],row["clicks"]):
            raise HTTPException(409,"明细已变化，请重新打开审查单。")
        row.update(extra)


def _number(value):
    # Decimal until the final presentation boundary. Never round source money per day.
    if isinstance(value,Decimal):
        return float(value)
    if isinstance(value,dict):
        return {k:_number(v) for k,v in value.items()}
    if isinstance(value,list):
        return [_number(v) for v in value]
    return value


def _read(db,ctx,access):
    end=ctx["closed_through"]
    state=db.execute("SELECT first_day,end_day,complete FROM w5.review_ready").fetchone()
    if not state or state!=(end-29*DAY,end,True):
        raise HTTPException(503,"近 30 天的搜索词报告仍待核对，请稍后再看。")
    names=access.parents | {child for p,child in access.roster if p in access.parents}
    groups={}
    won=defaultdict(set)
    children=set()
    for c,g,parents,data in db.execute("SELECT campaign_id,group_id,parents,data FROM w5.review_groups"):
        if not parents or not set(parents)<=access.parents:
            continue
        k=c,g
        for word,_,orders,_ in data["wins"]:
            if orders>0:
                won[norm(word)].add(k)
        if data["terms"]:
            members=set(data["active"])
            for row in data["terms"]:
                members.update(row["children"])
            if not members or not members<=names:
                continue
            children.update(members)
            groups[k]=data
    watch,titles=_product(db,ctx,access,children)
    return groups,won,watch,titles,names


def _card(k,data,rows,access,titles,names,scoped):
    c,g=k
    show=access.allows("matrix:read")
    active=data["active"]
    owner={scoped[a] for a in active if a in scoped}
    child=active[0] if len(active)==1 and show else None
    title=(safe(titles.get(child),"",names) if child else None)
    name=title or (f"共同投放 · {len(active)} 款商品" if show and len(active)>1 else "广告组")
    status,reason=rows[0]["status"],rows[0]["reason"]
    if len({r["status"] for r in rows})>1:
        reason=f"共 {len(rows)} 个搜索词，按词查看各自的核查依据。"
    return dict(group_key=digest(f"SP/{c}/{g}"),campaign_id=c,group_id=g,
        parent_asin=next(iter(owner)) if show and len(owner)==1 else None,
        asin=child,product=name,campaign=safe(data["campaign"],"",names) or "广告活动",
        group=safe(data["group"],"",names) or "广告组",
        status=status,label=LABELS[status],reason=reason,
        spend=sum(x["spend"] for x in rows),term_count=len(rows),
        clicks=sum(x["clicks"] for x in rows),recent_spend=sum(x["recent_spend"] for x in rows))


def _detail(db,ctx,card,data,terms,titles,access,names):
    _daily(db,ctx,card["campaign_id"],card["group_id"],terms)
    active={a:safe(titles.get(a),"",names) for a in data["active"] if a in titles}
    wins=[t for t in data["wins"] if safe(t[0],"",names)==t[0]]
    examples,citations=cautions(terms,wins,active)
    changed=data["changed"] if access.allows("ads:read") else None
    when=datetime.fromisoformat(changed).astimezone(PT) if changed else None
    summary=""
    if not data["fresh"] and access.allows("ads:read") and "清单" not in card["reason"]:
        summary="否定词清单尚未更新至最新操作。" if data["behind"] else "否定词清单尚未核实到最新状态。"
    return dict(**card,summary=summary,terms=terms,examples=examples,citations=citations,
        has_changes=bool(when),changes_yesterday=bool(when and when.date()==ctx["last"]-DAY and when.hour>=17))


def page(db,ctx,access,q,detail=None):
    needle=_query(q,detail)
    if not access.allows("terms:read"):
        raise HTTPException(403,"当前账号无权查看搜索词。")
    parent=q.get("parent_asin")
    if parent and parent not in access.parents:
        raise HTTPException(403,"当前账号无权查看该产品。")
    which=q.get("queue","todo")
    focus=q.get("focus")
    result=dict(release_id=ctx["release_id"],start_date=ctx["closed_through"]-29*DAY,end_date=ctx["closed_through"])
    groups,won,watch,titles,names=_read(db,ctx,access)
    scoped={a:p for p,a in access.roster if p in access.parents}
    restricted=not access.allows("ads:read") or not access.allows("matrix:read")
    queues={"todo":[],"blocked":[]}
    for k,data in groups.items():
        active=set(data["active"])
        if parent and all(scoped.get(a)!=parent for a in active):
            continue
        if (focus or detail) and digest("SP/"+"/".join(k))!=(focus or detail):
            continue
        match=not needle or any(needle in norm(v or "") for v in [data["campaign"],data["group"],
                              *(titles.get(a) for a in active)])
        found=defaultdict(list)
        for row in data["terms"]:
            word=row["term"]
            if not (match or needle in norm(word)):
                continue
            roots={t for a in active.union(row["children"]) for t in watch.get(a,())}
            matches=won.get(norm(word),())
            other=len(matches)>int(k in matches)
            status,reason=classify(row,data,other,roots,restricted)
            queue="todo" if status in ("observe","negate") else "blocked"
            entry=dict(term=word,status=status,reason=reason,spend=Decimal(row["spend"]),
                       clicks=row["clicks"],recent_spend=Decimal(row["recent_spend"]))
            if detail:
                entry.update(reviewed_spend=Decimal(row["reviewed_spend"]),source=source_text(row,restricted))
            found[queue].append(entry)
        for category,values in found.items():
            values.sort(key=lambda v:(ORDER.index(v["status"]),-v["recent_spend"],-v["spend"],v["term"]))
            if detail and category==which:
                card=_card(k,data,values,access,titles,names,scoped)
                return {**result,"queue":category,**_detail(db,ctx,card,data,values,titles,access,names)}
            # Stable group ordering uses every scoped word. Resolve display labels only on this page.
            order=(ORDER.index(values[0]["status"]),-sum(v["recent_spend"] for v in values),
                   -sum(v["spend"] for v in values),digest("SP/"+"/".join(k)))
            queues[category].append((order,k,values))
    if detail:
        raise HTTPException(404,"当前范围没有这份审查记录。")
    if focus and not queues[which]:
        which="blocked" if which=="todo" else "todo"
    rows=queues[which]
    rows.sort(key=lambda r:r[0])
    def cursor_key():
        from v6_store import canonical
        return digest(canonical([ctx["release_id"],ctx.get("preference_version"),which,access.auth_version,
            access.principal.username,sorted(access.parents),parent,needle]))
    start=0
    if q.get("cursor"):
        seed=cursor_key()
        start=next((i+1 for i,(order,_,_) in enumerate(rows) if digest(seed+order[-1])==q["cursor"]),None)
        if start is None:
            raise HTTPException(409,"数据已更新，请从第一页重新查看。")
    items=[_card(k,groups[k],values,access,titles,names,scoped) for _,k,values in rows[start:start+_SIZE]]
    return dict(**result,items=items,total=len(rows),queue=which,
                counts={k:len(v) for k,v in queues.items()},
                next_cursor=digest(cursor_key()+items[-1]["group_key"]) if start+len(items)<len(rows) else None)


def _serve(request,key=None):
    with snapshot(request,"terms:read") as (db,ctx,access),localcontext() as money:
        money.prec=90
        return response(_number(page(db,ctx,access,request.query_params,key)))


@router.get("/review")
def listing(request:Request):
    return _serve(request)


@router.get("/review/{group_key}")
def details(request:Request,group_key:str):
    return _serve(request,group_key)
