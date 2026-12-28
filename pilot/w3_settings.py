"""Scoped business-rule updates and encrypted provider settings. No prompt or business payload."""
from pathlib import Path
from urllib.parse import urlsplit
import json
import os
import re
import secrets
import stat

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from business_rules import SearchTermRules
from v6_data_routes import response
import v6_profiles as profiles
from v6_store import connect
from w3_auth import json_body
from w3_identity import STORE, audit

router = APIRouter(prefix="/api/v2/admin/audit")
DEFAULTS = {"deepseek":"https://api.deepseek.com/v1", "openai":"https://api.openai.com/v1"}
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,126}")
TIMEOUT = 8


def allowed():
    # Extra OpenAI-compatible upstreams are provisioned on the trusted server, not by form input.
    result = {k:[v] for k,v in DEFAULTS.items()}
    result["deepseek"].append("https://api.deepseek.com")
    for value in os.getenv("RUIYI_W3_COMPATIBLE_BASES","").split(","):
        base = value.strip().rstrip("/")
        if re.fullmatch(r"https://[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+(?::443)?(?:/[a-zA-Z0-9_-]+)*",base):
            if not urlsplit(base).hostname.endswith((".local",".internal",".localhost")):
                result["openai"].append(base)
    return result


def _master():
    # A durable, independently provisioned key. Never use the launcher's ephemeral signing secret.
    try:
        configured = os.getenv("RUIYI_W3_MODEL_KEY_FILE")
        if configured:
            path = Path(configured)
            if (not path.is_absolute() or path.resolve(strict=True)!=path or not path.is_file()
                    or os.name!="nt" and stat.S_IMODE(path.stat().st_mode)&0o077):
                raise ValueError
            key = path.read_bytes()
        elif os.name=="nt":
            from v6_pc_direct import private_dir, windows_blob
            key = windows_blob((private_dir()/"w3-model.dpapi").read_bytes(),encode=False)
        else:
            raise ValueError
        if len(key)!=32:
            raise ValueError
        return AESGCM(key)
    except (OSError,ValueError,RuntimeError):
        raise HTTPException(503,"请先在运行主机配置受保护的模型加密密钥。") from None


def _aad(provider,base):
    return ("w3-model/"+STORE+"/"+provider+"/"+base).encode()


def seal(provider,base,key):
    iv = secrets.token_bytes(12)
    return iv+_master().encrypt(iv,key.encode("ascii"),_aad(provider,base))


def unseal(provider,base,ciphertext):
    try:
        return _master().decrypt(ciphertext[:12],ciphertext[12:],_aad(provider,base)).decode("ascii")
    except (InvalidTag,ValueError,TypeError):
        raise HTTPException(503,"模型密钥无法在此主机解密，请核对密钥配置。") from None


def _state(db, store):
    rows = db.execute("""SELECT provider,base_url,model,sealed_key IS NOT NULL,revision,changed_at
                         FROM w3.model_config WHERE store_id=%s""",(store,)).fetchall()
    configs = {k:dict(provider=k,base_url=url,model=model,configured=present,
                      revision=rev,updated_at=stamp) for k,url,model,present,rev,stamp in rows}
    values = profiles._rules(db,store)
    terms = values.values.search_term_rules
    try:
        _master()
        available = True
    except HTTPException:
        available = False
    return dict(providers=[configs.get(k,dict(provider=k,base_url=url,model="",configured=False,
                                               revision=0,updated_at=None)) for k,url in DEFAULTS.items()],
                approved=allowed(),key_storage_ready=available,revision=values.revision,
                active=values.values.ai_model_config.provider,
                thresholds=terms.model_dump(exclude={"negative_roots"}))


def _revision(doc,key="revision"):
    if type(doc.get(key)) is not int or not 0<=doc[key]<2**63-1:
        raise HTTPException(422,"请重新载入配置版本。")
    return doc[key]


def _provider(doc):
    provider = doc.get("provider")
    if not isinstance(provider,str) or provider not in DEFAULTS:
        raise HTTPException(422,"请选择支持的模型供应方。")
    return provider


def _save(db,store,actor,data):
    profiles._lock(db,store,actor)
    state = profiles._rules(db,store)
    if _revision(data)!=state.revision:
        raise HTTPException(409,"规则已变更，请刷新后核对。")
    original = state.values
    body = original.model_dump()
    if data.keys()=={"revision","thresholds"}:
        thresholds = data["thresholds"]
        if not isinstance(thresholds,dict) or set(thresholds)!={
                "click_waste","aba_protect","accidental_orders_lt","scale_acos_max"}:
            raise HTTPException(422,"请核对业务阈值。")
        try:
            body["search_term_rules"] = SearchTermRules.model_validate(dict(
                thresholds,negative_roots=original.search_term_rules.negative_roots))
        except (ValueError,ArithmeticError):
            raise HTTPException(422,"次数及排名须为正整数，ACOS 须是有效百分数。") from None
    elif set(data)=={"revision","provider","base_url","model","secret","model_revision"}:
        provider = _provider(data)
        base, model, secret = data["base_url"], data["model"], data["secret"]
        if (base not in allowed()[provider] or not isinstance(model,str) or not MODEL.fullmatch(model)
                or not isinstance(secret,str) or secret and not re.fullmatch("[!-~]{8,512}",secret)):
            raise HTTPException(422,"请核对已批准的地址、模型名及密钥格式。")
        row = db.execute("""SELECT base_url,sealed_key,revision FROM w3.model_config
                             WHERE store_id=%s AND provider=%s FOR UPDATE""",(store,provider)).fetchone()
        if _revision(data,"model_revision")!=(row[2] if row else 0):
            raise HTTPException(409,"供应方配置已变更，请刷新。")
        if secret:
            encrypted = seal(provider,base,secret)
        elif row and row[0]==base and row[1]:
            encrypted = row[1]
        else:
            raise HTTPException(422,"首次配置或更换地址必须重新输入密钥。")
        db.execute("""INSERT INTO w3.model_config
                      (store_id,provider,base_url,model,sealed_key,revision,changed_by)
                      VALUES (%s,%s,%s,%s,%s,1,%s)
                      ON CONFLICT (store_id,provider) DO UPDATE SET
                        base_url=excluded.base_url,model=excluded.model,sealed_key=excluded.sealed_key,
                        revision=w3.model_config.revision+1,changed_by=excluded.changed_by,
                        changed_at=clock_timestamp(),checked_at=NULL""",
                   (store,provider,base,model,encrypted,actor))
        body["ai_model_config"] = {"provider":provider}
    else:
        raise HTTPException(422,"请分别提交业务阈值或模型配置。")
    new = type(original).model_validate(body)
    profiles._put(db,store,"rules","US",new,state.revision+1,actor)
    if os.environ.get("RUIYI_W5_ACTIVE")=="1":
        from w5_runtime import changed
        changed(db,store)
    audit(db,actor,"settings.revision",200,"model:config")
    return _state(db,store)


def _configure(actor,data):
    with connect() as db,db.transaction():
        return response(_save(db,profiles._account(db,STORE),actor,data))


@router.get("/settings")
def settings():
    with connect() as db,db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return response(_state(db,profiles._account(db,STORE)))


@router.put("/settings")
async def update_settings(request:Request):
    return await run_in_threadpool(_configure,request.state.principal.username,await json_body(request))


def probe(base,key,model):
    # Fixed GET, no prompts, no user data, no redirect or ambient proxy credentials.
    try:
        with httpx.Client(timeout=TIMEOUT,trust_env=False,follow_redirects=False) as client:
            with client.stream("GET",base+"/models",headers={
                    "Authorization":"Bearer "+key,"Accept":"application/json","Accept-Encoding":"identity"}) as reply:
                if reply.status_code!=200:
                    return dict(status="denied" if reply.status_code in (401,403) else "unavailable",
                                http_status=reply.status_code)
                data = bytearray()
                for chunk in reply.iter_raw():
                    data.extend(chunk)
                    if len(data)>512_000:
                        return dict(status="unexpected_response")
                doc = json.loads(data)
                if not isinstance(doc,dict) or not isinstance(doc.get("data"),list):
                    return dict(status="unexpected_response")
                exists = any(isinstance(m,dict) and m.get("id")==model for m in doc["data"])
                return dict(status="available" if exists else "model_not_listed")
    except (OSError,httpx.HTTPError,ValueError,RecursionError):
        return dict(status="unavailable")


def _check(doc):
    if set(doc)!={"provider","revision"}:
        raise HTTPException(422,"只允许检查已保存的供应方。")
    provider = _provider(doc)
    with connect() as db,db.transaction():
        store = profiles._account(db,STORE)
        row = db.execute("""SELECT base_url,model,sealed_key,revision FROM w3.model_config
                             WHERE store_id=%s AND provider=%s FOR UPDATE""",(store,provider)).fetchone()
        if not row or row[3]!=_revision(doc) or row[0] not in allowed()[provider] or not row[2]:
            raise HTTPException(409,"请核对已保存的模型及授权地址。")
        key = unseal(provider,row[0],row[2])
        reserved = db.execute("""UPDATE w3.model_config SET checked_at=clock_timestamp()
            WHERE store_id=%s AND provider=%s
              AND (checked_at IS NULL OR checked_at<=clock_timestamp()-interval '60 seconds')
            RETURNING 1""",(store,provider)).fetchone()
        if not reserved:
            raise HTTPException(429,"请在一分钟后再检查。")
    return probe(row[0],key,row[1])


@router.post("/settings/check")
async def check_connection(request:Request):
    return await run_in_threadpool(_check,await json_body(request))
