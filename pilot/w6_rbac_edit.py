"""Strict RBAC mutation payloads. Database routines own locking, revocation and audit writes."""
import re

from fastapi import APIRouter,HTTPException,Request
from psycopg import Error as DatabaseError
from psycopg.types.json import Jsonb
from starlette.concurrency import run_in_threadpool

import pilot_auth
import w3_identity as identity
from w3_auth import json_body
from w3_policy import MANAGE
from w4_access import deny
from w5_directory import CATEGORIES
from w5_runtime import pool

router=APIRouter()
ROLE=re.compile(r"[a-z][a-z0-9_]{1,31}")
SCOPE={"scope_mode","scope_keys"}
USER=SCOPE|{"role","display_name","active"}
ERRORS={
    "invalid_scope":(422,"请选择有效的范围与父体，超级管理员须使用全部试点。"),
    "invalid_role":(422,"角色或角色名称无效。"),
    "invalid_permissions":(422,"权限组合无效。"),
    "invalid_user":(422,"请检查账号信息与所选角色。"),
    "user_taken":(409,"账号已占用或曾被使用。"),
    "role_taken":(409,"角色代码已占用或曾被使用。"),
    "missing_user":(404,"账号不存在或已删除。"),
    "missing_role":(404,"角色不存在或已删除。"),
    "role_in_use":(409,"仍有账号使用此角色，请先调整账号所属角色。"),
    "version_conflict":(409,"其他人已修改，请刷新后重新核对。"),
    "last_admin":(409,"必须保留至少一名已启用的超级管理员。"),
    "reserved_role":(403,"系统角色受保护。"),
    "rbac_denied":(403,"当前权限或登录状态已变更。"),
}


def _invalid(message="提交内容无效，请核对后重试。"):
    raise HTTPException(422,message)


def _string(value):
    if not isinstance(value,str) or "\x00" in value:
        _invalid()
    try:
        value.encode("utf-8")
    except UnicodeError:
        _invalid()
    return value


def _version(value):
    if type(value) is not int or not 1<=value<2**63-1:
        _invalid("请刷新数据后重试。")


def _label(value):
    value=_string(value).strip()
    if not 1<=len(value)<=64 or not value.isprintable():
        _invalid("名称须为 1–64 个可显示字符。")
    return value


def check_scope(data):
    mode=_string(data.get("scope_mode"))
    keys=data.get("scope_keys")
    if (not isinstance(keys,list) or any(not isinstance(k,str) for k in keys)
            or len(keys)!=len(set(keys))):
        _invalid()
    if (mode=="ALL_PILOT" and not keys
        or mode=="CATEGORY" and keys and set(keys)<=CATEGORIES.keys()
        or mode=="CUSTOM_ASIN" and keys and all(re.fullmatch("[A-Z0-9]{10}",k) for k in keys)):
        return
    _invalid("请核对所选范围及清单。")


def _user(verb,name,data):
    if not pilot_auth.USER_NAME.fullmatch(_string(name)):
        _invalid("用户名为 3–64 个字母、数字或 . _ -，首字符须为字母或数字。")
    if verb=="create":
        if set(data)!=USER|{"password"}:
            _invalid()
    else:
        _version(data.get("auth_version"))
        changed=set(data)-{"auth_version"}
        if verb=="update":
            if not changed or not changed<=USER:
                _invalid()
        elif changed!={"reset":{"password"},"scope":SCOPE,"retire":set()}[verb]:
            _invalid()
    if "display_name" in data:
        data["display_name"]=_label(data["display_name"])
    if "active" in data and type(data["active"]) is not bool:
        _invalid()
    if "role" in data and not ROLE.fullmatch(_string(data["role"])):
        _invalid()
    if SCOPE.intersection(data):
        check_scope(data)
    if "password" in data:
        secret=_string(data.pop("password"))
        if not 12<=len(secret)<=128 or secret.strip().lower() in {"",name}:
            _invalid("密码须为 12–128 个字符，不能是空白或与用户名相同。")
        data["verifier"]=identity.encode(secret)


def _role(request,verb,code,data):
    if not ROLE.fullmatch(_string(code)):
        _invalid("角色代码为 2–32 个小写字母、数字或下划线，以字母开头。")
    if code in pilot_auth.ROLE:
        request.state.failure_reason="受保护的系统角色不可修改"
        deny(MANAGE)
    changes={"permissions","name"}
    if verb=="create":
        if set(data)!=changes:
            _invalid()
    else:
        _version(data.get("revision"))
        given=set(data)-{"revision"}
        if (verb=="update" and (not given or not given<=changes)) or (verb=="retire" and given):
            _invalid()
    if "name" in data:
        data["name"]=_label(data["name"])
    if "permissions" in data:
        codes=data["permissions"]
        if (not isinstance(codes,list) or any(not isinstance(k,str) for k in codes)
                or len(codes)!=len(set(codes)) or not set(codes)<=identity.PERMISSIONS):
            _invalid()
        if identity.ADMIN_ONLY.intersection(codes):
            request.state.failure_reason="自定义角色不可授予管理域权限"
            deny(MANAGE)
        if not identity.OP_READ.intersection(codes):
            _invalid("请至少选择一项运营读取权限。")


def _save(request,kind,verb,subject,patch):
    access=request.state.access
    if not access.allows(MANAGE,admin=True):
        deny(MANAGE)
    actor=access.principal
    if kind=="user":
        _user(verb,subject,patch)
        sql="SELECT w3.rbac_user_edit(%s,%s,%s,%s,%s,%s,%s,%s)"
    else:
        _role(request,verb,subject,patch)
        sql="SELECT w3.rbac_role_edit(%s,%s,%s,%s,%s,%s,%s,%s)"
    args=(actor.username,actor.session_id,access.auth_version,identity.STORE,
          identity.request_id.get(),verb,subject,Jsonb(patch))
    try:
        with pool("auth").connection() as db,db.transaction():
            result=db.execute(sql,args).fetchone()[0]
            if kind=="user" and verb!="retire":
                from w6_rbac import describe_user
                result["last_login"]=db.execute("""SELECT max(issued_at) FROM w3.sys_session
                        WHERE store_id=%s AND username=%s""",(identity.STORE,subject)).fetchone()[0]
                describe_user(db,result)
            return result
    except DatabaseError as error:
        status,message=ERRORS.get(error.diag.message_primary,(503,"暂时无法保存，请稍后重试。"))
        request.state.failure_reason=message
        raise HTTPException(status,message) from None


async def _submit(request,kind,verb,subject=None):
    query=request.query_params
    if verb=="retire":
        key="auth_version" if kind=="user" else "revision"
        if (set(query)!={key} or len(query.multi_items())!=1 or
                not re.fullmatch("[1-9][0-9]{0,18}",query[key])):
            _invalid()
        data={key:int(query[key])}
    else:
        if query:
            _invalid()
        data=await json_body(request,65536)
        key="username" if kind=="user" else "code"
        if subject is None:
            if verb=="update" and "id" in data:
                subject=data.pop("id")
            else:
                subject=data.pop(key,None)
        if key in data and data.pop(key)!=subject:
            _invalid()
    if kind=="user" and verb=="create":
        subject=_string(subject).lower()
    return await run_in_threadpool(_save,request,kind,verb,subject,data)


@router.post("/users")
async def add_user(request:Request):
    return await _submit(request,"user","create")


@router.put("/users")
@router.put("/users/{username}")
async def edit_user(request:Request):
    return await _submit(request,"user","update",request.path_params.get("username"))


@router.put("/users/{username}/scope")
async def edit_scope(request:Request,username:str):
    return await _submit(request,"user","scope",username)


@router.post("/users/{username}/reset-password")
async def reset(request:Request,username:str):
    return await _submit(request,"user","reset",username)


@router.delete("/users/{username}")
async def retire_user(request:Request,username:str):
    return await _submit(request,"user","retire",username)


@router.post("/roles")
async def add_role(request:Request):
    return await _submit(request,"role","create")


@router.put("/roles")
@router.put("/roles/{code}")
async def edit_role(request:Request):
    return await _submit(request,"role","update",request.path_params.get("code"))


@router.delete("/roles/{code}")
async def retire_role(request:Request,code:str):
    return await _submit(request,"role","retire",code)
