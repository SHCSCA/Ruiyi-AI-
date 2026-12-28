"""Turn one verified MCP operation into a bounded public observation.

The collector's multi-option request does not describe an individual event.
Categories say which subjects were observed, not which actions succeeded.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
import re
import unicodedata

from v6_execution_routes import _object_id, _wall_time
from v6_operation_display import placement_delta
from v6_metrics import InvalidEvidence
from v6_release import require
from v6_store import canonical, digest
from v6_timing_routes import _text


_OBJECTS = frozenset(("campaign","profile","portfolio","ad_group","product_ad","keyword",
                      "product_target","auto_target","audience","negative_keyword","negative_target"))
_IDS = {"campaign":"campaignId","ad_group":"adGroupId","product_ad":"adId",
        "keyword":"keywordId","negative_keyword":"keywordId","auto_target":"targetId",
        "product_target":"targetId","negative_target":"targetId","portfolio":"portfolioId",
        "audience":"audienceId"}
_CHANNELS = {"sp":"SP","hsa":"SB","sb":"SB","sbv":"SB","sd":"SD"}
_MATCH = frozenset(("精准匹配","精确匹配","词组匹配","广泛匹配","否定精准","否定精确","否定词组",
                    "否定精准匹配","否定精确匹配","否定词组匹配"))
_WORDS = ("关键词","否定关键词","否定词")
_MATCH_LABELS = ("匹配方式","匹配类型")
_PLACEMENTS = ("搜索结果顶部（首页）","搜索结果的其余位置","商品页面","亚马逊企业购","SPV视频")
_SUBJECT = {**dict.fromkeys(_PLACEMENTS,"placement"),**dict.fromkeys(("竞价","出价","默认竞价"),"bid"),
            **dict.fromkeys(("每日预算","预算"),"budget"),"状态":"state",
            "否定关键词":"negative","否定词":"negative"}
_LABELS = frozenset((*_SUBJECT,*_MATCH_LABELS,"名称","广告组合","关键词","MSKU","竞价策略",
                     "开始日期","结束日期","允许自动拼接视频","在亚马逊站外投放广告"))
_NUMBER = re.compile(r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))(%?)")
_UNSAFE = re.compile(
    r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.|(?:javascript|data|file|mailto):|[<>@]|"
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b|"
    r"(?:操作人|操作员|员工|备注|用户名|密码|姓名|人员|url|user(?:_?name)?|operator|remark|token|密钥)\s*[:：=])"
)
_LIMIT=64


def _check(ok):
    require(ok,"invalid_operation_summary")


def _private(raw,profile):
    private=[profile]
    for key in ("user_name","operator_name","operator","employee_name","user_email","operator_email","remark"):
        if isinstance(raw.get(key),str) and raw[key].strip():
            private.append(raw[key].strip())
    return private


def _safe(value,private):
    text=_text(value,private)
    if text is None:
        return None
    normalized=unicodedata.normalize("NFKC",text)
    if (_UNSAFE.search(normalized) or normalized.lstrip().startswith(("{","[")) or
            any(unicodedata.category(c) in ("Cf","Cc","Cs") for c in text)):
        return None
    return text


def _parts(line):
    parts=re.split(r"[:：]",line,maxsplit=1) if isinstance(line,str) else []
    if len(parts)==2 and parts[0].strip() in _LABELS:
        return tuple(p.strip() for p in parts)


def _facts(raw):
    """Private overlap checks. Never include names, personnel or raw values in an API item."""
    facts={}
    for key in ("operate_object","from_source","sponsored_type","code","type","entity_type",
                "expression","targeting_text","exp_type","exp_value","typeid",*_IDS.values()):
        value=raw.get(key)
        if value is not None:
            if key=="typeid" or key.endswith("Id"):
                value=str(value)
            facts[key]=digest(canonical(value))
    for side in ("old_logs","new_logs"):
        lines=raw.get(side)
        if not isinstance(lines,list):
            continue
        for line in lines:
            parts=_parts(line)
            if not parts:
                continue
            label,value=parts
            if not value or value.lower() in ("null","-","--","—","–"):
                continue
            # Compare each side independently. A repeated label is a set of
            # observations, never an invitation to guess a before/after pair.
            number=_NUMBER.fullmatch(value) if _SUBJECT.get(label) in ("bid","budget","placement") else None
            if number:
                value=(Decimal(number[1]),number[2])
            else:
                value=digest(value)
            common={"匹配类型":"匹配方式","每日预算":"预算","出价":"竞价"}.get(label,label)
            facts.setdefault((side,common),set()).add(value)
    return facts


def _changed(label,a,b,success):
    if success is not True or a is None or b is None:
        return None
    kind=_SUBJECT.get(label)
    if kind in ("bid","budget","placement"):
        left,right=_NUMBER.fullmatch(a),_NUMBER.fullmatch(b)
        if not left or not right or left[2]!=right[2] or kind!="placement" and left[2]:
            return None
        return Decimal(left[1])!=Decimal(right[1])
    return a!=b


def _fields(raw,private,success):
    sides=defaultdict(lambda:([],[]))
    omitted=0
    for side,key in enumerate(("old_logs","new_logs")):
        lines=raw.get(key)
        if not isinstance(lines,list):
            omitted+=int(lines is not None)
            continue
        for line in lines:
            parts=_parts(line)
            if not parts:
                omitted+=1
                continue
            label,value=parts
            value=_safe(value,private)
            if not value or value.lower() in ("null","-","--","—","–"):
                # Still reserve its position. A second value under the same
                # label must not attach to a hidden or absent counterpart.
                omitted+=1
                value=None
            sides[label][side].append(value)

    # Different spellings of one amount are still competing values. A
    # placeholder in one spelling must not validate its numeric sibling.
    ambiguous={kind for kind in ("bid","budget") for side in (0,1)
               if sum(len(pair[side]) for name,pair in sides.items() if _SUBJECT.get(name)==kind)>1}
    fields=[]
    for label,(prior,later) in sides.items():
        if _SUBJECT.get(label) not in ambiguous and len(prior)<=1 and len(later)<=1:
            pairs=[(next(iter(prior),None),next(iter(later),None))]
        else:
            pairs=[(v,None) for v in prior]+[(None,v) for v in later]
        for before,after in pairs:
            if before is None and after is None:
                continue
            if len(fields)>=_LIMIT:
                omitted+=1
                continue
            field=dict(label=label,before=before,after=after,changed=_changed(label,before,after,success))
            if label in _PLACEMENTS:
                field["delta"]=placement_delta(before,after)
            fields.append(field)
    return fields,omitted


def _one(fields,labels):
    values={f[k] for f in fields if f["label"] in labels for k in ("before","after") if f[k] is not None}
    return next(iter(values)) if len(values)==1 else None


def _project(event,profile):
    raw=event["raw"]
    day,at,when=event["day"],event["at"],raw["local_time"]
    _check(isinstance(profile,str) and re.fullmatch("[1-9][0-9]{0,30}",profile)
           and (raw.get("profile_id") is None or str(raw["profile_id"])==profile)
           and type(day) is date and isinstance(at,datetime) and at.utcoffset() is not None
           and isinstance(when,str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}",when)
           and when[:10]==day.isoformat() and event["ambiguous"] is _wall_time(when,at)
           and isinstance(event["event_id"],str) and re.fullmatch("[a-f0-9]{64}",event["event_id"])
           and all(type(event[k]) is int and 1<=event[k]<=100 for k in ("page","row")))
    obj=raw.get("operate_object")
    if obj not in _OBJECTS:
        obj="other"
    def identifier(value):
        if str(value)==profile:
            return None
        return _object_id(value,profile)
    campaign,group=identifier(event["campaign_id"]),identifier(event["group_id"])
    for name,expected in (("campaignId",campaign),("adGroupId",group)):
        if name in raw:
            _check(identifier(raw[name])==expected)
    object_id=None
    if obj in _IDS:
        typed=identifier(raw.get("typeid"))
        explicit=identifier(raw.get(_IDS[obj]))
        _check(not typed or not explicit or typed==explicit)
        object_id=explicit or typed

    code=raw.get("code")
    success=True if code=="SUCCESS" else False if code=="FAIL" else None
    private=_private(raw,profile)
    fields,omitted=_fields(raw,private,success)
    def safe(key):
        return _safe(raw.get(key),private)
    campaign_name=safe("campaigns_name") if campaign else None
    group_name=safe("ad_groups_name") if group else None
    target=match=None
    if obj in ("keyword","negative_keyword"):
        target=safe("expression") or _one(fields,_WORDS)
    elif obj in ("auto_target","product_target","negative_target","audience"):
        target=safe("targeting_text") or safe("expression")
    elif obj=="product_ad":
        target=safe("expression") or _one(fields,("MSKU",))
    elif obj in ("campaign","ad_group","portfolio"):
        target=safe("expression") or _one(fields,("名称",))
        if not target:
            target=campaign_name if obj=="campaign" else group_name if obj=="ad_group" else None
    if obj in ("keyword","negative_keyword","negative_target","product_target"):
        modes={f[k] for f in fields if f["label"] in _MATCH_LABELS
               for k in ("before","after") if f[k] in _MATCH}
        mode=safe("entity_type")
        if mode in _MATCH:
            modes.add(mode)
        if len(modes)==1:
            match=modes.pop()

    categories=set()
    if obj in ("negative_keyword","negative_target") or match and match.startswith("否定"):
        categories.add("negative")
    for f in fields:
        if f["label"] in _SUBJECT:
            categories.add(_SUBJECT[f["label"]])
    if (obj=="campaign" and not omitted and len(fields)==1 and fields[0]["label"]=="名称"
            and fields[0]["changed"] is True):
        categories.add("name")
    source=raw.get("from_source")
    return dict(event_id=event["event_id"],day=day.isoformat(),local_time=when,time_ambiguous=event["ambiguous"],
                received_at=at,page=event["page"],row=event["row"],ad_type=_CHANNELS.get(raw.get("sponsored_type"),"UNKNOWN"),
                campaign_id=campaign,group_id=group,campaign_name=campaign_name,group_name=group_name,
                object_type=obj,object_id=object_id,target_label=target,match_type=match,success=success,
                source=source if source in ("网页操作","分时策略") else "其他来源",
                categories=sorted(categories) or ["other"],fields=fields,omitted_fields=omitted,
                **({"dst_ambiguous":True} if event["ambiguous"] else {}))


def project(event,profile):
    """Present only validated business fields. Never return a private raw event."""
    try:
        return _project(event,profile)
    except (InvalidEvidence,TypeError,KeyError,IndexError,ValueError,AttributeError):
        raise InvalidEvidence("invalid_operation_summary") from None
