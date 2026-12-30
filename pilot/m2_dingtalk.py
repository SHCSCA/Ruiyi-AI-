"""Fixed DingTalk transport. No raw HTTP errors, payloads or credentials cross this boundary."""
import asyncio
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import threading
from time import monotonic

import httpx

from m2_common import MODES,digest

BASE="https://api.dingtalk.com/v1.0/"
TOKEN="oauth2/accessToken"
SINGLE="robot/oToMessages/batchSend"
GROUP="robot/groupMessages/send"
LINK="https://ruiyi.shcai.top/workbench-next#alerts"
TARGET=re.compile(r"[A-Za-z0-9_+.$=@:-]{1,180}")


@dataclass(frozen=True)
class Result:
    status:str
    reason:str
    receipt:str|None=None


def text(value,limit=36):
    safe=re.sub(r"(?i)(?:https?://|www\.|[a-z]+:|@)\S*"," ",str(value or ""))
    safe="".join(c if c.isprintable() else " " for c in safe)
    return re.sub(r"[^\w .·%$，、。/-]","",re.sub(r"\s+"," ",safe)).strip()[:limit]


def message(mode,kind,detail,fact):
    link=LINK
    title="锐一工作台"
    if kind=="test":
        if mode!="SELF":
            raise ValueError("test recipient")
        return "通知测试","本人单聊已连通，请在工作台核对这条消息。",link
    if mode!="SELF" or detail!="summary":
        return title,{"brief":"今日预警摘要已更新，请登录查看。","digest":"免打扰期间有紧急事项，请登录查看。",
                      "p0":"有一项紧急异常待处理，请登录查看。"}[kind],link
    if kind=="p0":
        if not re.fullmatch("[0-9a-f]{32}",fact["id"]):
            raise ValueError("invalid internal reference")
        title={"spend":"已达到日预算","pause":"主力活动已暂停","zero":"活动持续没有曝光"}.get(fact["rule"],"紧急提醒")
        content=" · ".join(text(fact.get(k)) for k in ("product","object","actual","standard") if fact.get(k))
        return title,content or "请查看这项紧急异常。",link+"/"+fact["id"]
    if kind=="digest":
        return "夜间紧急提醒",f"目前仍有 {int(fact['count'])} 项紧急异常待处理。",link
    if not fact["complete"]:
        return "锐一早报","部分数据仍在更新，暂缓判断，请登录查看最新进度。",link
    msg=(f"紧急 {int(fact['p0'])} 项，一般 {int(fact['p1'])} 项，起量好词 {int(fact['growth'])} 项，"
         f"数据待同步 {int(fact['sync'])} 项。")
    if fact["sync"]:
        msg+="相关判断已暂缓。"
    return "锐一早报",msg,link


def checked(ok):
    if not ok:
        raise ValueError("invalid protected settings")


class Host:
    """Transport endpoints exist exclusively in process memory, never in plan/ledger rows."""
    def __init__(self,mode,data):
        checked(mode in MODES)
        self.mode=mode
        self.targets={}
        self._addresses={}
        self.actor=""
        self._secrets={}
        self.trial=False
        self.trial_id=""
        if mode=="OFF":
            self.version=digest(["OFF"])
            return
        required={"appKey","appSecret","robotCode","corpId"}
        self._secrets={k:data.get(k) for k in required}
        checked(all(isinstance(v,str) and 0<len(v)<=512 and v.isprintable() and not v.isspace()
                    for v in self._secrets.values()))
        if mode=="SELF":
            checked(set(data)<=required|{"selfUserId","selfActor","trialRequest"})
            self.actor=data.get("selfActor")
            self.trial_id=data.get("trialRequest","")
            checked(self.trial_id=="" or bool(re.fullmatch(r"[0-9a-f-]{36}",self.trial_id)))
            self.trial=bool(self.trial_id)
            entries=[dict(actors=[self.actor],address=data.get("selfUserId"),label="本人")]
        else:
            checked(set(data)==required|{"routes"})
            entries=data["routes"]
            checked(isinstance(entries,list) and 1<=len(entries)<=1000)
        for obj in entries:
            checked(isinstance(obj,dict) and set(obj)=={"actors","address","label"})
            actors=obj["actors"]
            checked(isinstance(actors,list) and 1<=len(actors)<=200 and all(
                    isinstance(v,str) and re.fullmatch("[a-zA-Z0-9_.-]{1,64}",v) for v in actors))
            checked(len(set(actors))==len(actors) and (mode=="GROUP" or len(actors)==1))
            addr=obj["address"]
            checked(isinstance(addr,str) and TARGET.fullmatch(addr))
            label=text(obj["label"],40)
            checked(label and not any(v in label or any(v in a for a in actors)
                      for v in (addr,*self._secrets.values())))
            # Stable across personal/team modes, host revisions and credential rotation.
            key=digest([data["corpId"],"group" if mode=="GROUP" else "person",addr])
            checked(key not in self.targets)
            self.targets[key]=dict(kind=mode,actors=sorted(actors),label=label)
            self._addresses[key]=addr
        # Fingerprint non-secret routing information only. No hashes of app secrets.
        self.version=digest([mode,self.targets,self.trial,self.trial_id])

    def allows(self,mode,key,kind,request=""):
        if self.mode=="OFF" or self.mode!=mode or key not in self.targets:
            return False
        if kind not in ("test","p0","digest","brief"):
            return False
        if self.trial and (kind!="test" or self.trial_id!=request):
            return False
        if kind=="test" and mode!="SELF":
            return False
        return mode!="SELF" or (len(self.targets)==1 and self.targets[key]["actors"]==[self.actor])

    @classmethod
    def load(cls):
        mode=os.environ.get("RUIYI_ALERT_MAX_MODE","OFF")
        if mode=="OFF":
            return cls(mode,{})
        folder=Path(os.environ["CREDENTIALS_DIRECTORY"])
        path=folder/"dingtalk.json"
        checked(folder.is_absolute() and path.resolve(strict=True)==path and path.stat().st_size<=524288)
        return cls(mode,json.loads(path.read_bytes()))

    def payload(self,mode,key,kind,detail,fact,request):
        checked(self.allows(mode,key,kind,request))
        title,body,url=message(mode,kind,detail,fact)
        doc=dict(robotCode=self._secrets["robotCode"],msgKey="sampleMarkdown",
                 msgParam=json.dumps({"title":title,"text":f"**{title}**  \n{body}  \n[打开工作台]({url})"},
                                     ensure_ascii=False))
        if mode=="GROUP":
            doc["openConversationId"]=self._addresses[key]
            return GROUP,doc
        doc["userIds"]=[self._addresses[key]]
        return SINGLE,doc


def interpret(code,data):
    if code==429:
        return Result("retry_wait","rate")
    if code>=500 or code in (408,425) or code<200 or 300<=code<400:
        return Result("unknown","uncertain")
    if code>=400:
        return Result("failed","rejected")
    if not isinstance(data,dict):
        return Result("unknown","uncertain")
    invalid=data.get("invalidStaffIdList",[])
    limited=data.get("flowControlledStaffIdList",[])
    key=data.get("processQueryKey")
    if not isinstance(invalid,list) or not isinstance(limited,list) or (invalid and limited):
        return Result("unknown","uncertain")
    if data.get("code") not in (None,0,"0","OK") or data.get("success") is False:
        return Result("unknown","uncertain")
    if invalid:
        return Result("failed","invalid")
    if limited:
        return Result("retry_wait","rate")
    if code==200 and isinstance(key,str) and key.strip() and len(key)<=1024:
        return Result("accepted","accepted",hashlib.sha256(key.encode()).hexdigest())
    return Result("unknown","uncertain")


class DingTalk:
    def __init__(self,host,*,mock=None):
        if mock is not None and not isinstance(mock,httpx.MockTransport):
            raise ValueError("isolated transport required")
        self.host,self._mock=host,mock
        self._token,self._until="",0
        self._lock=threading.Lock()

    async def _post(self,path,body,token=""):
        checked(path in (SINGLE,TOKEN,GROUP))
        transport=self._mock or httpx.AsyncHTTPTransport(retries=0,verify=True,trust_env=False)
        headers={"x-acs-dingtalk-access-token":token} if token else {}
        async with httpx.AsyncClient(transport=transport,follow_redirects=False,trust_env=False,
                                    timeout=httpx.Timeout(10,connect=3)) as client:
            async with client.stream("POST",BASE+path,headers=headers,json=body) as response:
                if response.status_code>=300:
                    return response.status_code,{}
                buf=bytearray()
                async for chunk in response.aiter_bytes():
                    if len(buf)+len(chunk)>65536:
                        return 0,{}
                    buf.extend(chunk)
                return response.status_code,json.loads(buf)

    def _call(self,path,body,token="",remaining=10):
        return asyncio.run(asyncio.wait_for(self._post(path,body,token),timeout=min(10,remaining)))

    def token(self):
        with self._lock:
            if monotonic()>=self._until:
                start=monotonic()
                code,data=self._call(TOKEN,{k:self.host._secrets[k] for k in ("appKey","appSecret")})
                checked(code==200 and isinstance(data,dict))
                secret=data.get("accessToken")
                expiry=data.get("expireIn")
                checked(isinstance(secret,str) and secret.isascii() and secret.isprintable() and secret.strip()
                        and type(expiry) is int and expiry>0)
                self._token=secret
                self._until=start+expiry-min(90,expiry/3)
            return self._token

    def deliver(self,mode,key,kind,detail,fact,request=""):
        try:
            path,body=self.host.payload(mode,key,kind,detail,fact,request)
        except Exception:
            return Result("failed","config")
        due=monotonic()+10
        try:
            token=self.token()
        except Exception:
            return Result("retry_wait","token")
        left=due-monotonic()
        if left<=0:
            return Result("retry_wait","token")
        try:
            code,data=self._call(path,body,token,left)
            if path==SINGLE and isinstance(data,dict):
                for group in ("invalidStaffIdList","flowControlledStaffIdList"):
                    if data.get(group) and data[group]!=body["userIds"]:
                        return Result("unknown","uncertain")
            if code==401:
                self._until=0
            return interpret(code,data)
        except (httpx.ConnectError,httpx.ConnectTimeout):
            return Result("retry_wait","connect")
        except (httpx.TimeoutException,TimeoutError):
            return Result("unknown","timeout")
        except Exception:
            return Result("unknown","uncertain")
