"""Read-only cache joins and revision-checked writes. No supplier request in the Web process."""
from datetime import timedelta
from psycopg import Error as DatabaseError
import re

from fastapi import APIRouter,HTTPException,Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from asin_profiles import Profile,ProfilePatch
import v6_focus as focus
import v6_profiles as profiles
from v6_data_routes import response
from v6_metrics import InvalidEvidence
from v6_store import connect
from w3_auth import json_body
from w3_identity import STORE,audit,category_changed
from w4_access import authorize,bind,deny,snapshot
from w4_facts import CATEGORIES
from w4_filters import check,invalid,days

router=APIRouter(prefix="/api/v2/products")
_BID="""
 SELECT DISTINCT ON(keyword) keyword,status,cpc,min_bid,max_bid,aba,weekly,difficulty,period_start,
        period_end,observed_at,observed_at<clock_timestamp()-interval '4 hours'
 FROM w4.xiyou_keyword_bid_cache
 WHERE store_id=%s AND marketplace='US' AND keyword=ANY(%s::text[])
 ORDER BY keyword,slot DESC
"""
_OBS="""
 SELECT DISTINCT ON (keyword,report_day) keyword,report_day,status,organic,advertising,observed_at
   FROM w4.xiyou_keyword_rank_cache WHERE store_id=%s AND marketplace='US'
    AND child_asin=%s AND keyword=ANY(%s::text[]) AND report_day BETWEEN %s AND %s
 ORDER BY keyword,report_day,slot DESC
"""


def bids(db,store,words):
    terms=sorted({w.strip().casefold() for w in words if w and len(w)<=160})
    if not terms or store!=STORE:
        return {}
    db.execute("SELECT set_config('w4.store',%s,true)",(store,))
    return {word:dict(status=status,cpc=value,low=low,high=high,aba=aba,weekly=weekly,difficulty=diff,
                      period_start=first,period_end=last,observed_at=at,stale=old)
            for word,status,value,low,high,aba,weekly,diff,first,last,at,old in db.execute(_BID,(store,terms))}


def history(db,ctx,asin,words):
    last=ctx["closed_through"]
    first=last-timedelta(days=29)
    data={w:{d:dict(day=d,status="unobserved",organic=None,advertising=None,observed_at=None)
             for d in days(first,last)} for w in words}
    if not words:
        return data
    db.execute("SELECT set_config('w4.store',%s,true),set_config('w4.selected_child',%s,true)",(STORE,asin))
    args=(STORE,asin,words,first,last)
    anchored=db.execute("""SELECT 1 FROM v6.sys_term_seed WHERE store_id=%s AND sid=%s
                AND sources->>'ranks' IS NOT NULL""",(STORE,ctx["sid"])).fetchone()
    for w,d,kind,rank,at in db.execute("""
        SELECT DISTINCT ON (keyword,snapshot_date,rank_type)
         keyword,snapshot_date,rank_type,total_rank,observed_at FROM v6.dwd_rank_observation
         WHERE store_id=%s AND marketplace='US' AND child_asin=%s AND keyword=ANY(%s::text[])
           AND snapshot_date BETWEEN %s AND %s
         ORDER BY keyword,snapshot_date,rank_type,observed_at DESC""",args) if anchored else []:
        if kind in ("organic","advertising") and rank:
            data[w][d].update(status="ranked",observed_at=at,**{kind:rank})
    for w,d,status,natural,ad,at in db.execute(_OBS,args):
        data[w][d]=dict(day=d,status=status,organic=natural,advertising=ad,observed_at=at)
    return data


def movement(today,yesterday,key):
    a,b=today[key],yesterday[key]
    return b-a if a is not None and b is not None else None


@router.get("/{asin}/core-keywords")
def keywords(request:Request,asin:str):
    check(request,{"release_id","hot"})
    hot=request.query_params.get("hot","0")
    if hot not in ("0","1"):
        invalid()
    with snapshot(request,"matrix:read") as (db,ctx,access):
        if not access.permits_product(child=asin):
            deny("matrix:read")
        profile,rev=profiles._profiles(db,STORE,[asin]).get(asin,(Profile(),0))
        words=profile.rank_keywords or []
        ranks=history(db,ctx,asin,words)
        quotes=bids(db,STORE,words)
        source=[]
        state="not_requested"
        if hot=="1":
            if not access.allows("terms:read"):
                deny("terms:read")
            import w4_ads
            try:
                with db.transaction():
                    source=w4_ads.hot_terms(db,ctx,access,asin)
                    state="ready"
            except (InvalidEvidence,HTTPException,DatabaseError) as exc:
                if isinstance(exc,HTTPException) and exc.status_code==403:
                    raise
                state="unavailable"
        totals={v["term"].casefold():v for v in source}
        values=[]
        for w in words:
            trail=list(ranks[w].values())
            newest=next((r for r in reversed(trail) if r["status"]!="unobserved"),trail[-1])
            delta={key:movement(trail[-1],trail[-2],key) for key in ("organic","advertising")}
            values.append(dict(term=w,history=trail,latest=newest,delta=delta,
                               quote=quotes.get(w.casefold()),seven=totals.get(w.casefold())))
        return response(dict(asin=asin,release_id=ctx["release_id"],revision=rev,items=values,
                             source_state=state,through=ctx["closed_through"],
                             hot=[v for v in source if (v.get("orders") or 0)>0][:20]))


def edit(request,kind,asin,data):
    permission={"target_acos":"profile:write","category":"category:write","keywords":"keywords:write"}[kind]
    if (set(data)!={"release_id","revision",kind} or type(data["revision"]) is not int or
        not 0<=data["revision"]<2**63-1 or type(data["release_id"]) is not int or
        not focus.MIN_RELEASE<=data["release_id"]<=focus.MAX_RELEASE or request.query_params):
        invalid()
    raw=data[kind]
    if kind=="category":
        if not isinstance(raw,str) or raw not in CATEGORIES:
            invalid()
    else:
        try:
            if kind=="target_acos" and (type(raw) is bool or isinstance(raw,str) and
                    not re.fullmatch(r"\d{1,4}(?:\.\d{1,2})?",raw)):
                invalid()
            patch=ProfilePatch.model_validate({"rank_keywords" if kind=="keywords" else kind:raw})
        except ValidationError:
            invalid()
    with connect() as db,db.transaction():
        access=authorize(db,request,permission,lock=True)
        ctx=bind(db)
        actor=access.principal.username
        if ctx["release_id"]!=data["release_id"]:
            raise HTTPException(409,"商品数据已更新，请先刷新后重试。")
        parent=kind=="category"
        if not (asin in access.parents if parent else access.permits_product(child=asin)):
            deny(permission)
        if parent and access.mode=="CATEGORY" and raw not in {
                r[0] for r in db.execute("SELECT scope_key FROM w3.sys_scope_item WHERE store_id=%s AND username=%s",
                                         (STORE,actor))}:
            deny(permission)
        col="parent_asin" if parent else "child_asin"
        if not db.execute(f"""SELECT 1 FROM v6.focus_product_daily WHERE store_id=%s AND sid=%s
              AND scope_id=%s AND batch_id=%s AND report_date=%s AND {col}=%s
              AND source_scope='asin' AND currency_code='USD' LIMIT 1""",
              (STORE,ctx["sid"],ctx["scope_id"],ctx["batches"][ctx["last"]],ctx["last"],asin)).fetchone():
            raise HTTPException(409,"当前商品归属待核实。")
        if parent:
            original,rev=profiles._categories(db,STORE).get(asin,(None,0))
            value=raw
        else:
            original,rev=profiles._profiles(db,STORE,[asin]).get(asin,(Profile(),0))
            value=Profile.model_validate({**original.model_dump(),**patch.model_dump(exclude_unset=True)})
        if rev!=data["revision"]:
            raise HTTPException(409,"其他人已更新此商品，请刷新后再编辑。")
        if value!=original:
            profiles._put(db,STORE,"parent" if parent else "child",asin,value,rev+1,actor)
            rev+=1
            if parent:
                category_changed(db,STORE)
            audit(db,actor,"product."+kind,200,permission)
        return response(dict(asin=asin,revision=rev,release_id=ctx["release_id"],status="saved"))


@router.put("/{asin}/core-keywords")
async def save_words(request:Request,asin:str):
    return await run_in_threadpool(edit,request,"keywords",asin,await json_body(request))


@router.put("/{asin}/target-acos")
async def target(request:Request,asin:str):
    return await run_in_threadpool(edit,request,"target_acos",asin,await json_body(request))


@router.put("/parents/{parent_asin}/category")
async def category(request:Request,parent_asin:str):
    return await run_in_threadpool(edit,request,"category",parent_asin,await json_body(request))
