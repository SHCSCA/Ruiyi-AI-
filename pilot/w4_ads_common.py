"""Shared request validation and exact, non-additive SP report arithmetic."""
import csv
from datetime import date
from decimal import Decimal, localcontext
import io
import re

from fastapi import HTTPException
from fastapi.responses import Response

from v6_data_routes import public, response
from v6_operation_summary import _safe
from v6_store import canonical, digest
from w4_filters import COMMON, check, invalid, matches

ID = re.compile("[1-9][0-9]{0,30}")
BASE = ("impressions", "clicks", "spend", "orders", "sales")
DAY_STATES = ("active","before_first_seen","zero_activity","missing_report")
METRICS = (*BASE, "ctr", "cvr", "cpc", "acos", "roas")
OPTIONS = {
    "window": ("1","7","14","30"), "mode": ("group","daily","compare","compare_daily","list"),
    "placement": ("top","rest","product","other","all","ALL"),
    "status": ("ALL","ENABLED","PAUSED","ARCHIVED"),
    "ad_type": ("ALL","SP","SB","SBV","SD","BRAND"),
    "method": ("ALL","MANUAL_ASIN","MANUAL_KW","AUTO"),
    "budget_tool": ("ALL","TIMING","BID","RULE"),
    "kind": ("campaign","group"),
    "action": ("all","ALL","negative","budget","bid","placement","state","name","other"),
    "sort": ("spend","orders","sales","clicks","acos","roas","name","impressions","ctr","cpc","cvr",
             "daily_budget","base_budget","bid","suggested_bid","aba","weekly","difficulty"),
    "quick": ("all","ALL","over_target","waste","paused_timing"),
}
FIELDS = COMMON | OPTIONS.keys() | {"search","term","day","campaign_id","group_id","locate_campaign",
                                   "locate_group","store_id","match_type"}
STATE = {"ENABLED":"开启","PAUSED":"暂停","ARCHIVED":"归档","DISABLED":"停用"}
MATCH = {"exact":"精准匹配","phrase":"词组匹配","broad":"广泛匹配","auto":"自动投放",
         "manual":"手动投放","negativeexact":"精准否定","negativephrase":"词组否定",
         "asinSameAs":"指定商品","queryBroadRelMatches":"宽泛匹配","queryHighRelMatches":"紧密匹配",
         "asinSubstituteRelated":"同类商品","asinAccessoryRelated":"关联商品"}
TITLE = dict(name="广告活动",term="客户搜索词",campaign_id="活动编号",group_id="广告组编号",day="美西业务日",
             ad_type="广告类型",status="状态",method="投放方式",daily_budget="日预算",template="分时模板",
             impressions="曝光",clicks="点击",spend="花费（美元）",orders="广告订单",sales="广告销售额（美元）",
             ctr="点击率（%）",cvr="广告转化率（%）",cpc="单次点击花费",acos="ACOS（%）",roas="ROAS")
TITLE.update(observed_day="配置观测日",portfolio_name="广告组合",scope_label="统计口径")
TITLE.update(status_label="状态分类",first_seen_day="first_seen_day",intraday="盘中")
METHODS = {"MANUAL":"手动投放","AUTO":"自动投放","MANUAL_KW":"手动关键词","MANUAL_ASIN":"手动商品定向"}


def parse(request):
    path=getattr(getattr(request,"url",None),"path","")
    daily=(request.query_params.get("mode") in ("daily","compare_daily")
           and path.endswith("/terms"))
    allowed=FIELDS|{"day_status"} if daily else FIELDS
    if path.endswith("/timeline") and request.query_params.get("ad_type","SP") in ("SP","ALL"):
        allowed=allowed|{"only_conflict"}
    q = check(request, allowed,daily_terms=daily)
    if q.get("only_conflict","0") not in ("0","1"):
        invalid()
    if q.get("day_status","all") not in ("all",*DAY_STATES):
        invalid()
    for key, values in OPTIONS.items():
        if key in q and q[key] not in values:
            invalid()
    for key in ("campaign_id","group_id","locate_campaign","locate_group"):
        if key in q and not ID.fullmatch(q[key]):
            invalid()
    return q


def scope_day(q, period):
    try:
        day = date.fromisoformat(q["day"]) if q.get("day") else period[-1]
    except ValueError:
        invalid()
    if day not in period or q.get("day",str(day)) != str(day):
        invalid()
    return day


def safe(value, account, allowed):
    if not value or not isinstance(value,str):
        return None
    text = _safe(value,[str(account)] if account else [])
    if not text:
        return None
    return re.sub(r"(?<![A-Za-z0-9])[Bb][0-9][A-Za-z0-9]{8}(?![A-Za-z0-9])",
                  lambda match:match[0] if match[0].upper() in allowed else "[受限商品]",text)


def ratio(a,b,scale=1):
    if a is None or b is None or b <= 0:
        return None
    with localcontext() as precision:
        precision.prec=90
        return Decimal(a) * scale / Decimal(b)


def total(rows):
    """Missing columns are absorbing. An empty set is not a free campaign."""
    rows = list(rows)
    data = {}
    with localcontext() as precision:
        precision.prec = 90
        for name in BASE:
            values = [r.get(name) for r in rows]
            data[name] = sum(values) if values and None not in values else None
        s,o,a,c,i = (data[k] for k in ("spend","orders","sales","clicks","impressions"))
        return dict(data,acos=ratio(s,a,100), roas=ratio(a,s), cpc=ratio(s,c),
                    ctr=ratio(c,i,100), cvr=ratio(o,c,100))


def values(row):
    if not row:
        return total([])
    return total([dict(impressions=row.get("impressions"),clicks=row.get("clicks"),
                       spend=row.get("cost"),sales=row.get("sales"),orders=row.get("orders"))])


def accepted(q,row):
    if not matches(q,row):
        return False
    quick=q.get("quick") or q.get("alert")
    if quick=="waste":
        return row.get("spend") is not None and row["spend"]>0 and row.get("orders")==0
    if quick=="over_target":
        return row.get("over_target") is True
    if quick=="paused_timing":
        return row.get("status")=="PAUSED" and row.get("budget_tool")=="TIMING"
    return True


def sorted_rows(q,rows,default="spend"):
    key = q.get("sort",q.get("sort_by",default))
    if key not in OPTIONS["sort"]:
        invalid()
    def fixed(r):
        return tuple(str(r.get(k,"")) for k in ("campaign_id","group_id","id","term","text"))
    def score(r):
        return r.get("name",r.get("term",r.get("text"))) if key=="name" else r.get(key)
    stable=sorted(rows,key=fixed)
    scored=[r for r in stable if score(r) is not None]
    scored.sort(key=score,reverse=q.get("order","desc")=="desc")
    return scored+[r for r in stable if score(r) is None]


def contains(q,*strings):
    words=[w.strip().casefold() for w in re.split(r"[,，;；\n]+",q.get("search") or q.get("q","")) if w.strip()]
    if len(words)>100:
        invalid()
    return not words or any(w in (s or "").casefold() for w in words for s in strings)


def csv_value(value,key):
    if value is None:
        return ""
    if key=="method":
        value=METHODS.get(value,"")
    if key=="intraday":
        return "是" if value else "否"
    if key=="status":
        value=STATE.get(value,{"ready":"已收到","empty":"空表","missing":"无数据","no_record":"无记录"}.get(value,""))
    if isinstance(value,str) and (key.endswith("_id") or value.lstrip().startswith(("=","+","-","@"))):
        return "'"+value
    return value


def result(session,rows,*,note=None,export=None,page=None,total_rows=None,**extra):
    q=session.q
    page=page or int(q.get("page","1"))
    access=session.access
    # The frontier includes derived amounts, names, selected IDs, target
    # flags and bid snapshots, so changes invalidate paging across a release.
    # Locate requests change only the displayed page, never the row set.
    filters=sorted((k,v) for k,v in q.items() if k not in {
        "release_id","page","page_size","export","query_id","locate_campaign","locate_group"})
    daily="calendar" in extra and q.get("mode") in ("daily","compare_daily")
    # Daily exports intentionally omit display-only names and shortcut metadata.
    # Bind the same ordered values, classification and selected status on both reads.
    evidence=([session.ctx["data_version"],session.ctx.get("preference_version")]
              if "data_version" in session.ctx else None)
    if daily:
        fields=(*export,*METRICS)
        evidence=[evidence,digest(canonical(public([[r.get(k) for k in fields] for r in rows])))]
    pin=digest(canonical(["ads/1",session.path,session.ctx["release_id"],session.ctx["manifest_sha256"],
                          access.principal.username,access.auth_version,sorted(access.parents),filters,
                          sorted(getattr(access,"permissions",())),getattr(access,"scope_version",None),
                          evidence if evidence is not None else digest(canonical(public(rows)))]))
    if ("query_id" in q or int(q.get("page","1"))>1 or "export" in q) and q.get("query_id")!=pin:
        raise HTTPException(409,"筛选、授权或数据已变化，请重新查询后翻页或导出。")
    if q.get("export"):
        if not export:
            invalid()
        fields=(*export,*METRICS)
        output=io.StringIO(newline="")
        writer=csv.writer(output)
        writer.writerow(["开始美西日","结束美西日","归因窗（天）",*(TITLE[k] for k in fields)])
        for row in rows:
            brand=row.get("ad_type") in ("SB","SBV")
            label="品牌整活动 · 不拆单品" if brand else "推广商品"
            writer.writerow([session.dates[0],session.dates[-1],14 if brand else session.window,
                             *(csv_value(label if k=="scope_label" else row.get(k),k) for k in fields)])
        return Response(output.getvalue().encode("utf-8-sig"),media_type="text/csv",
                        headers={"Content-Disposition":'attachment; filename="ads.csv"'})
    size=20 if q.get("kind") else int(q.get("page_size","366" if daily else "20"))
    start=(page-1)*size if total_rows is None else 0
    return response(dict(release_id=session.ctx["release_id"],query_id=pin,items=rows[start:start+size],total=len(rows) if total_rows is None else total_rows,
                         page=page,page_size=size,note=note,**extra))
