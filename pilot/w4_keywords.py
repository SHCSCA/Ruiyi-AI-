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
from w5_rank_read import bids,history
from w5_directory import profiles as published_profiles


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
        profile,rev=published_profiles(db,STORE,[asin]).get(asin,(Profile(),0))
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


def approved_write(db):
    row=db.execute("""SELECT release_id,sid,scope_version FROM w5.publish_manifest
            WHERE store_id=%s AND head""",(STORE,)).fetchone()
    if not row:
        raise HTTPException(409,"请先刷新商品版本。")
    return dict(release_id=row[0],sid=row[1],scope_version=row[2])


def _impact(db,old,new):
    previous=old or "unclassified"
    result=dict(add=[],remove=[])
    if previous==new:
        return result
    for username,keys in db.execute("""SELECT username,scope_keys FROM w3.rbac_user_safe
           WHERE store_id=%s AND active AND scope_mode='CATEGORY' ORDER BY username""",(STORE,)):
        if (previous in keys)!=(new in keys):
            result["add" if new in keys else "remove"].append(username)
    return result


def _category_guard(db,access,asin,category):
    if asin not in access.parents:
        deny("category:write")
    if access.mode=="CATEGORY" and not db.execute("""
         SELECT 1 FROM w3.sys_scope_item WHERE store_id=%s AND username=%s AND scope_key=%s""",
         (STORE,access.principal.username,category)).fetchone():
        deny("category:write")


@router.get("/parents/{parent_asin}/category-impact")
def impact(request:Request,parent_asin:str):
    check(request,{"category","release_id"})
    target=request.query_params.get("category")
    if target not in CATEGORIES:
        invalid()
    from w5_runtime import pool
    with pool("auth").connection() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        access=authorize(db,request,"category:write")
        _category_guard(db,access,parent_asin,target)
        prior,rev=profiles._categories(db,STORE).get(parent_asin,(None,0))
        affected=_impact(db,prior,target)
        show=access.allows("rbac:manage",admin=True)
        return response(dict(revision=rev,add_count=len(affected["add"]),remove_count=len(affected["remove"]),
                             add=affected["add"] if show else [],remove=affected["remove"] if show else []))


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
        ctx=approved_write(db)
        actor=access.principal.username
        if ctx["release_id"]!=data["release_id"]:
            raise HTTPException(409,"商品数据已更新，请先刷新后重试。")
        parent=kind=="category"
        if not (asin in access.parents if parent else access.permits_product(child=asin)):
            deny(permission)
        if parent:
            _category_guard(db,access,asin,raw)
        col="parent_asin" if parent else "child_asin"
        if not db.execute(f"""SELECT 1 FROM w5.sys_scope_rule WHERE store_id=%s AND sid=%s
              AND scope_version=%s AND active AND {col}=%s LIMIT 1""",
              (STORE,ctx["sid"],ctx["scope_version"],asin)).fetchone():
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
            from w5_runtime import changed
            changed(db,STORE)
            rev+=1
            if parent:
                affected=_impact(db,original,value)
                category_changed(db,STORE,affected["add"]+affected["remove"])
                audit(db,actor,"product.category",200,permission,target=asin,
                      before=dict(category=original or "unclassified"),after=dict(category=value,**affected))
            else:
                audit(db,actor,"product."+kind,200,permission,target=asin)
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
