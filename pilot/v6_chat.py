"""Deterministic answers from the same pinned product ledger as the workbench."""
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re
from typing import Annotated, Literal
import unicodedata
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from v6_context import current
from v6_data_routes import response
from v6_metrics import InvalidEvidence, PT
from v6_overview_routes import Window, Selection, _measure
from v6_read import snapshot
from v6_store import connect

router = APIRouter(prefix="/api/v1/ai/mcp-chat")
DAY = timedelta(days=1)
RUNTIME = {"active_model": "经营数据复核 · 只读", "model_provider": "rules",
           "provider_note": "按领星产品表现核对销售、订单和广告指标。只读，不执行投放操作。"}
CATEGORIES = {"ALL": "全部品类", "shower": "淋浴花洒类", "faucet": "面盆水龙头类", "tub": "浴缸龙头类",
              "unclassified": "待分类"}
ALIASES = {
    "ALL": ("全店", "所有品类", "全部卫浴品类", "全部品类"),
    "shower": ("淋浴花洒", "花洒", "淋浴", "shower"),
    "faucet": ("面盆水龙头", "面盆龙头", "水龙头", "龙头", "faucet"),
    "tub": ("浴缸水龙头", "浴缸龙头", "浴缸", "tub"),
    "unclassified": ("待分类", "未分类", "未归类", "unclassified"),
}
CATEGORY_CODE = {alias: code for code, aliases in ALIASES.items() for alias in aliases}
CATEGORY = re.compile("(" + "|".join(map(re.escape, sorted(CATEGORY_CODE, key=len, reverse=True)))
                      + r")(?:品类|类目|类别|类)?(?:商品|产品)?", re.I)
DATE = re.compile(r"(?<![0-9])(?:(20\d{2})\s*[-年/.]\s*)?(\d{1,2})\s*[-月/.]\s*(\d{1,2})(?:\s*[日号])?(?!\d)")
RELATIVE = re.compile(r"(?:最近|近|过去)\s*(\d{1,3}|七|三十|十四)\s*[日天]|今[日天]|昨[日天]|前天|本月|这个月|上月|上个月|本周|上周")
REMAINING_TIME = re.compile(r"年|月|周|星期|季度|礼拜|最近|过去|明天|后天|近几天|前几天|"
                            r"[一二三四五六七八九十百零两几多]+\s*[日天号]|[0-9]")
ASIN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{10}(?![A-Za-z0-9])")
OWNERSHIP = re.compile(r"换(?:过|了)?父体|跨父体|哪些天计入|父体归属|归属(?:记录|历史|情况)?|"
                       r"(?:成员|父体)(?:有无|有|是否|发生|发生过|有没有|有哪些)?(?:变化|变动|变更|换过)")
UNSUPPORTED = re.compile(r"调价|调整|修改|暂停|开启|关闭|新增|删除|投放|否词|否定|预算|广告组|活动|"
                         r"利润|退款|库存|排名|西柚|广告位|搜索词|目标|原因|为什么|预测|建议|优化|对比|同比|"
                         r"环比|异常|趋势|最好|最差|最多|排行|top|SKU|ACoAS|毛利|逐日|每天|上升|下降|"
                         r"自然单|自然订单|自然销售|广告订单|广告单量|广告销量|点击|转化|曝光|CPC|CTR|CVR", re.I)

# A product-performance receipt cannot answer a channel, attribution-window or
# exclusion query. Recognize these before date parsing or matching a positive
# category, so an excluded item never becomes the only item in the answer.
EXCLUSION = re.compile(
    r"排除|剔除|扣除|去除|过滤掉|去掉|除去|除开|除外|以外|除.{0,80}外|"
    r"不\s*(?:含|包括|包含|算|计|考虑|统计|看|要|属于)|非(?!常)|"
    r"(?<![a-z])(?:exclud(?:e|es|ed|ing)|except|without|minus|omit(?:ting)?|other\s+than|non|not)(?![a-z])",
    re.I)
AD_CHANNEL = re.compile(
    r"(?<![a-z0-9])(?:SP|SBV?|SD|DSP)(?![a-z])|(?:SP|SBV?|SD|DSP)(?:T?ACOS|ROAS)|"
    r"sponsored[\s_-]*(?:products?|brands?|display)|(?:product|brand|display|video|search)[\s_-]*ads?\b|"
    r"广告(?:类型|渠道|形式)|渠道|(?:商品|产品|品牌|展示型?|视频|搜索|站内|站外|自动|手动)(?:推广|广告)|"
    r"品牌视频|站内|站外|再营销",
    re.I)
ATTRIBUTION_WINDOW = re.compile(
    r"归因\s*(?:窗|周期|期|时长|天数|按|为|\d|[一二三四五六七八九十两])|"
    r"(?:\d+|[一二三四五六七八九十两]+)\s*(?:日|天|d(?:ays?)?)\s*(?:内|的)?\s*归因|"
    r"(?:同品|直接|间接|跨品)(?:归因|广告销售)|attribution|look[\s-]*back",
    re.I)


def unsupported_scope(plain):
    text = unicodedata.normalize("NFKC", plain)
    if EXCLUSION.search(text):
        return "暂不支持排除条件。请直接指定要计入的一个品类、父体或子体。"
    if AD_CHANNEL.search(text):
        return "产品表现不能分广告渠道回答。请在广告复盘中选择广告类型，核对对应报表。"
    if ATTRIBUTION_WINDOW.search(RELATIVE.sub(" ", DATE.sub(" ", text))):
        return "产品表现使用领星返回的归因口径，无法改用指定的归因窗口或归因类型。"
    if re.search(r"未归属|无归属|待归属|无父体|共享广告|跨父共享", text):
        return "暂无该商品归属范围的独立汇总。请指定一个可核对的父体或子体。"
    return None


class Context(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date_start: date
    date_end: date
    intent: Literal["get_parent_attribution"] | None = None
    category: Literal["ALL", "shower", "faucet", "tub", "unclassified"] = "ALL"
    parent_asin: str | None = Field(None, pattern=r"^(?:ALL|[a-zA-Z0-9]{10})$")
    child_asin: str | None = Field(None, pattern=r"^[a-zA-Z0-9]{10}$")


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    store_id: str
    release_id: int = Field(gt=0, lt=2**63, strict=True)
    query: str = Field(min_length=1, max_length=500)
    context: Context


def envelope(**data):
    return response({"code":0, "message":"ok", "request_id":uuid4().hex, "data":{**RUNTIME, **data}})


def interval(question, today, selection, *, closed_through=None):
    question = ASIN.sub(" ", question)
    explicit, relative = list(DATE.finditer(question)), list(RELATIVE.finditer(question))
    if len(explicit)>2 or len(relative)>1 or explicit and relative:
        raise ValueError("ambiguous")
    # "12月6日和7日" must not silently become a single-day request.
    if REMAINING_TIME.search(RELATIVE.sub(" ", DATE.sub(" ", question))):
        raise ValueError("unknown_date")
    if explicit:
        values=[]
        for m in explicit:
            y, month, day = m.groups()
            anchor = getattr(selection, "date_end", today)
            year=int(y or (values[0].year if values else anchor.year))
            if (not y and not values and selection and selection.date_start.year < anchor.year
                    and int(month) > anchor.month):
                year -= 1
            if not y and values and int(month)<values[0].month:
                year+=1
            values.append(date(year,int(month),int(day)))
        if len(values)==2 and not re.fullmatch(r"\s*(?:到|至|~|～|–|—|-)\s*",
                                              question[explicit[0].end():explicit[1].start()]):
            raise ValueError("not_a_range")
        return values[0], values[-1]
    if relative:
        match = relative[0]
        text = match[0]
        if match[1]:
            n = int({"七":7,"十四":14,"三十":30}.get(match[1],match[1]))
            if not 1<=n<=366:
                raise ValueError("days")
            last = closed_through or today-DAY
            return last-(n-1)*DAY,last
        if "月" in text:
            last=today.replace(day=1)-DAY if text.startswith("上") else today
            return last.replace(day=1),last
        if "周" in text:
            monday=today-today.weekday()*DAY
            return (monday-7*DAY,monday-DAY) if text=="上周" else (monday,today)
        day=today-({"昨":1,"前":2}.get(text[0],0))*DAY
        return day,day
    if selection is None or selection.date_end < selection.date_start:
        raise ValueError("invalid_selection")
    return selection.date_start,selection.date_end


def scope(db,ctx,query,selection,first,last):
    parent=selection.parent_asin if selection.parent_asin!="ALL" else None
    child=selection.child_asin
    plain = ASIN.sub(" ", query)
    categories={CATEGORY_CODE[m[1].lower()] for m in CATEGORY.finditer(plain)}
    if len(categories)>1:
        raise ValueError("multiple_categories")
    # Remove entire names, not each substring. 浴缸龙头 belongs only to tub.
    remainder = CATEGORY.sub(" ", plain)
    remainder = re.sub(r"(?:当前|所选|选中|这个|该)(?:的)?(?:品类|分类|类目|类别)", "", remainder)
    if re.search(r"品类|分类|类目|类别|类商品|其他类|其它类", remainder):
        raise ValueError("unknown_category")
    candidates={x.upper() for x in ASIN.findall(query)}
    if len(candidates)>1:
        raise ValueError("multiple_items")
    if candidates:
        asin=candidates.pop()
        match = db.execute("""SELECT bool_or(d.parent_asin=%s),bool_or(d.child_asin=%s)
            FROM v6.dwd_product_performance_daily d
            JOIN v6.sys_release_day r USING(store_id,scope_id,batch_id,report_date)
            WHERE d.store_id=%s AND d.scope_id=%s AND r.release_id=%s AND d.sid=%s
              AND d.report_date BETWEEN %s AND %s AND d.currency_code='USD' AND d.source_scope='asin'
              AND (d.parent_asin=%s OR d.child_asin=%s)""",
            (asin,asin,ctx["store_id"],ctx["scope_id"],ctx["release_id"],ctx["sid"],first,last,asin,asin)).fetchone()
        subject = OWNERSHIP.sub(" ", query)
        as_parent = re.search(r"父(?:体|\s*ASIN)", subject, re.I)
        as_child = re.search(r"子(?:体|\s*ASIN)", subject, re.I)
        if as_parent and as_child:
            raise ValueError("ambiguous_item")
        if as_parent:
            if not match[0]: raise ValueError("unknown_parent")
            parent,child=asin,None
        elif as_child or match[1] and not match[0]:
            if not match[1]: raise ValueError("unknown_child")
            # A selected family is a real constraint, even if the child moved
            # to another family in the middle of the requested interval.
            child=asin
        elif match[0] and not match[1]:
            parent,child=asin,None
        else:
            raise ValueError("unknown_item")
    elif re.search(r"ASIN|父体|子体|产品|商品|链接", remainder.replace("产品表现", ""), re.I) and not parent and not child:
        raise ValueError("unknown_scope")
    category=next(iter(categories), selection.category)
    if "全店" in query and (parent or child):
        raise ValueError("ambiguous_scope")
    return Selection(ctx["store_id"],ctx["release_id"],category,
                     parent.upper() if parent else None,child.upper() if child else None,"orders",True)


def _fmt(value, suffix=""):
    if value is None:
        return "—"
    return format(Decimal(value).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP),",.2f")+suffix


def _membership_note(q, membership, *, detail=False):
    notes = ["归属按美西业务日，品类按本次查询的父体配置。"]
    if not q.child and (detail or membership["changed_parent_children"] or membership["partial_children"]):
        notes.append(f"区间去重后有 {membership['unique_children']} 个子体，"
                     f"{membership['changed_parent_children']} 个出现过不同父体归属，"
                     f"{membership['partial_children']} 个仅在部分日期计入。")
    for sample in membership["examples"][:1 if q.child else 3 if detail else 0]:
        spans = sample["assignment_history"]
        labels = []
        for span in spans[:6]:
            period = span["start_date"]
            if span["end_date"] != period:
                period += " 至 " + span["end_date"]
            parent = span["parent_asin"] or "父体待核"
            flag = "" if span["included"] else "（未计入）"
            labels.append(f"{period} {parent} · {CATEGORIES[span['category']]}{flag}")
        if len(spans) > 6:
            labels.append(f"另有 {len(spans)-6} 段，详见依据")
        prefix = "" if q.child else "\n子体 " + sample["child_asin"] + " · "
        notes.append(prefix + "，".join(labels) + "。")
    if q.child and membership["missing_child_days"]:
        notes.append(f"另有 {membership['missing_child_days']} 天未返回该子体记录。")
    return "".join(notes)


@router.get("/capabilities")
def capabilities(store_id: str|None=None, release_id: Annotated[int | None, Query(gt=0, lt=2**63)] = None):
    with connect() as db:
        ctx=current(db,store_id,release_id=release_id)
        return envelope(store_id=ctx["store_id"], release_id=ctx["release_id"],stage=ctx["stage"])


@router.post("")
def chat(body: Question):
    with connect() as db, snapshot(db), localcontext() as arithmetic:
        arithmetic.prec = 60
        ctx=current(db,body.store_id,release_id=body.release_id)
        prefix=dict(release_id=ctx["release_id"],stage=ctx["stage"],store_id=ctx["store_id"])
        def stop(message):
            return envelope(**prefix, status="unsupported", answer_markdown=message, traces=[])
        plain = ASIN.sub(" ", body.query)
        reason = unsupported_scope(plain)
        if reason:
            return stop(reason)
        metrics = re.search("销售|订单|销量|件数|广告支出|花费|广告费|广告归因|ACOS|ROAS|经营|三率|表现|汇总",plain,re.I)
        ownership = OWNERSHIP.search(plain)
        if UNSUPPORTED.search(plain) or not (metrics or ownership):
            return stop("可以复核销售、订单、广告花费与三率，也能查询指定 ASIN 的父体归属变化。")
        today=datetime.now(PT).date()
        try:
            first,last=interval(body.query,today,body.context,closed_through=ctx.get("closed_through"))
        except ValueError:
            return stop("请指定一个美西业务日或连续区间，例如 12 月 6 日可写作 12/06。")
        if not ctx["first"]<=first<=last<=min(ctx["last"],today):
            return stop(f"版本 #{ctx['release_id']} 覆盖 {ctx['first']} 至 {ctx['last']}，无法完整回答 {first} 至 {last}。")
        try:
            q=scope(db,ctx,body.query,body.context,first,last)
            window=Window(db,ctx,q,first,last)
            result=window.overview()
            data=_measure(result["total"])
        except InvalidEvidence as exc:
            if str(exc) in ("no_matching_rows","scope_empty"):
                return stop("当前版本在这个范围内没有可核对的商品数据。")
            raise
        except ValueError:
            return stop("无法确定唯一的商品或品类。请使用一个准确的父体或子体 ASIN。")
        membership = window.membership
        note = _membership_note(q, membership, detail=bool(ownership))
        if metrics and result["total"]["observed_days"]!=(last-first).days+1:
            return envelope(**prefix, status="unsupported", membership=membership, traces=[],
                            answer_markdown="当前范围只覆盖部分日期，无法提供完整汇总。"+note)
        meta=result["meta"]
        args=dict(store_id=q.store,release_id=q.release,start_date=str(first),end_date=str(last),
                  category=q.category,paired="true",membership_hash=membership["sha256"])
        if q.parent: args["parent_asin"]=q.parent
        if q.child: args["child_asin"]=q.child
        label=" · ".join(filter(None,[CATEGORIES[q.category],"父体 "+q.parent if q.parent else None,
                                  "子体 "+q.child if q.child else None]))
        noun="含盘中" if meta["is_intraday"] else "历史"
        stamp=meta["captured_at"][:19].replace("T"," ")
        answer=[f"{first} 至 {last} 美西 · {q.store} · {label} · 版本 #{q.release}（{noun}）"]
        evidence = dict(**prefix, status="ready", scope=args, membership=membership,
                        evidence_url="/api/v1/overview/summary-cards?"+urlencode(args),
                        traces=[dict(source="lingxing",tool="产品表现",status=f"版本 #{q.release}")])
        if not metrics:
            return envelope(**evidence, answer_markdown="\n".join([*answer,note]))
        answer.extend([f"销售额 {_fmt(data['sales'])} 美元，订单 {data['orders']} 单，销量 {data['units']} 件。",
                       f"广告花费 {_fmt(data['spend'])} 美元，广告销售额 {_fmt(data['ad_sales'])} 美元。"])
        for k,formula in [("acos","花费 ÷ 广告销售额"),("tacos","花费 ÷ 销售额"),("roas","广告销售额 ÷ 花费")]:
            origin=data["sources"][k]
            basis="领星同粒度直返" if origin=="lingxing" else formula if data[k] is not None else "分母非正或数据缺失"
            answer.append(f"{k.upper()} {_fmt(data[k], '' if k=='roas' else '%')}（{basis}）")
        answer.append(note)
        answer.append(f"所选批次最晚接收于 {stamp} 美西。")
        return envelope(**evidence, answer_markdown="\n".join(answer),
                        metrics={k:data[k] for k in ("sales","spend","ad_sales","acos","tacos","roas")})
