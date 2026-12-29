"""Audited, revision-locked family edits. Never create a second profile source."""
import re
from fastapi import APIRouter,Request,HTTPException
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from asin_profiles import Profile,ProfilePatch
from v6_data_routes import response
from v6_store import connect
import v6_profiles as profiles
from w3_auth import json_body
from w3_identity import audit,STORE
from w4_access import authorize,deny
from w4_filters import invalid
from w4_keywords import approved_write
from w5_runtime import changed

router=APIRouter(prefix="/api/v2/products")
KEYWORDS="keywords:write"
TARGET="profile:write"


def payload(body,kind):
    common={"children","release_id"}
    if kind=="target":
        if set(body)!=common|{"target_acos","overwrite"} or type(body["overwrite"])!=bool:
            invalid()
        value=body["target_acos"]
        if type(value) not in (int,str) and not hasattr(value,"as_tuple"):
            invalid()
        if not re.fullmatch(r"\d{1,4}(?:\.\d{1,2})?",str(value)):
            invalid()
        patch=dict(target_acos=value)
    else:
        if set(body)!=common|{"keywords"} or not isinstance(body["keywords"],list) or not body["keywords"]:
            invalid()
        patch=dict(rank_keywords=body["keywords"])
    try:
        return ProfilePatch.model_validate(patch)
    except ValidationError:
        invalid()


def validate_children(children):
    if not isinstance(children,list) or not 0<len(children)<=1000:
        invalid()
    result={}
    for entry in children:
        if not isinstance(entry,dict) or set(entry)!={"child_asin","revision"}:
            invalid()
        child=entry["child_asin"]
        rev=entry["revision"]
        if not isinstance(child,str) or not re.fullmatch("[A-Z0-9]{10}",child) or child in result:
            invalid()
        if type(rev) is not int or not 0<=rev<2**63-1:
            invalid()
        result[child]=rev
    return result


def update(original,rev,expected,patch,overwrite):
    if rev!=expected:
        return original,"conflict"
    values=original.model_dump()
    if patch.target_acos is not None:
        if not overwrite and original.target_acos is not None:
            return original,"unchanged"
        values["target_acos"]=patch.target_acos
    else:
        words=list(dict.fromkeys([*(original.rank_keywords or []),*patch.rank_keywords]))
        if len(words)>5:
            return original,"full"
        values["rank_keywords"]=words
    merged=Profile.model_validate(values)
    return merged,"unchanged" if original==merged else "saved"


def apply(request,body,parent,kind):
    permission=TARGET if kind=="target" else KEYWORDS
    if request.query_params or type(body.get("release_id"))!=int:
        invalid()
    patch=payload(body,kind)
    versions=validate_children(body["children"])
    with connect() as db,db.transaction():
        access=authorize(db,request,permission,lock=True)
        ctx=approved_write(db)
        if ctx["release_id"]!=body["release_id"] or ctx["scope_version"]!=access.scope_version:
            raise HTTPException(409,"商品版本已更新，请刷新后再提交。")
        if parent and parent not in access.parents:
            deny(permission)
        visible={c for p,c in access.roster if p in access.parents and (not parent or p==parent)}
        if not versions.keys()<=visible:
            deny(permission)
        actual={r[0] for r in db.execute("""SELECT child_asin FROM w5.sys_scope_rule
                  WHERE store_id=%s AND sid=%s AND scope_version=%s AND active AND marketplace='US'
                  AND child_asin=ANY(%s::text[]) AND (%s::text IS NULL OR parent_asin=%s)""",
                  (STORE,ctx["sid"],ctx["scope_version"],list(versions),parent,parent))}
        if set(versions)!=actual:
            deny(permission)
        actor=access.principal.username
        prior=profiles._profiles(db,STORE,sorted(actual))
        items=[]
        for child,expected in versions.items():
            original,rev=prior.get(child,(Profile(),0))
            new,status=update(original,rev,expected,patch,body.get("overwrite",False))
            if status=="saved":
                profiles._put(db,STORE,"child",child,new,rev+1,actor)
                rev+=1
            items.append(dict(child_asin=child,status=status,revision=rev))
            audit(db,actor,"product."+kind,200 if status in ("saved","unchanged") else 409,permission,
                  target=child,before=dict(revision=prior.get(child,(None,0))[1]),
                  after=dict(revision=rev,status=status,keyword_count=len(new.rank_keywords or []),
                             target_acos=str(new.target_acos) if new.target_acos is not None else None))
        if any(row["status"]=="saved" for row in items):
            changed(db,STORE)
        if kind=="monitor":
            return response(dict(release_id=ctx["release_id"],**items[0]))
        return response(dict(release_id=ctx["release_id"],items=items))


@router.post("/parents/{parent_asin}/core-keywords/distribute")
async def distribute(request:Request,parent_asin:str):
    return await run_in_threadpool(apply,request,await json_body(request,100000),parent_asin,"distribute")


@router.post("/parents/{parent_asin}/target-acos")
async def default_target(request:Request,parent_asin:str):
    return await run_in_threadpool(apply,request,await json_body(request,100000),parent_asin,"target")


@router.post("/{asin}/core-keywords/monitor")
async def monitor(request:Request,asin:str):
    doc=await json_body(request)
    if set(doc)!={"release_id","revision","term"}:
        invalid()
    batch=dict(release_id=doc["release_id"],keywords=[doc["term"]],
               children=[dict(child_asin=asin,revision=doc["revision"])])
    return await run_in_threadpool(apply,request,batch,None,"monitor")
