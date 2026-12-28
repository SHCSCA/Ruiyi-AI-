"""CSV of a complete, authorized SP product report selection. No further queries."""
from __future__ import annotations

import csv
from datetime import date, datetime
from decimal import Decimal, localcontext
import io
import json
import re
import unicodedata

from fastapi.responses import Response

from lx_contract import redact_sensitive
from v6_campaigns import focus_public
from v6_metrics import InvalidEvidence, PT, report_rate
from v6_release import require


_HASH=re.compile("[0-9a-f]{64}")
_ID=re.compile("[1-9][0-9]{0,30}")
_LEVELS={"campaigns":"广告活动","groups":"广告组"}
_PERIODS={"complete":"完整区间","partial":"已观察小计","pending":"待指标","config":"仅配置"}
_BASIS={"source":"领星原行","ratio_of_sums":"按合计计算"}
_METRICS=("impressions","clicks","cost","sales","orders","units","cpc","acos","roas")
_DENOM={"cpc":"clicks","acos":"sales","roas":"cost"}
_HEADER=(
    "店铺","发布版本","阶段","发布时间（美西）","日报接收至（美西）","开始美西日","截止美西日",
    "父 ASIN","子 ASIN","品类","报表来源","广告类型","归因口径","层级",
    "活动 ID","活动名","广告组 ID","广告组名","配置状态原文","配置快照美西日","表现口径",
    "已观测天数","来源行数","待指标天数","待指标行数","转化未返回天数","转化未返回行数",
    "曝光","点击","花费 USD","广告销售额 USD","订单","件数","CPC USD","ACOS %","ROAS","比率依据",
    "区间天数","已收日报天数","完整闭日天数","盘中天数","缺报天数","定向回执天数","定向仅部分子体天数",
    "筛前总数","筛选结果总数","筛选条件","定向回执截止（UTC）","证据标识","筛选标识",
)


def _check(value):
    require(value,"invalid_sp_export")


def _text(value,*,in_json=False):
    if value is None:
        return ""
    _check(isinstance(value,str))
    # Keep the approved name, but prevent new spreadsheet rows and formulas
    # hidden behind whitespace, directional marks or a second BOM.
    text="".join(" " if unicodedata.category(c) in ("Cc","Cf","Cs","Zl","Zp") else c for c in value)
    if redact_sensitive(text)!=text:
        return "[受限内容]"
    text=focus_public(text)
    risky=unicodedata.normalize("NFKC",text).lstrip().startswith(("=","+","-","@"))
    return "'"+text if risky and not in_json else text


def _identifier(value):
    _check(isinstance(value,str) and _ID.fullmatch(value))
    # A text prefix keeps Excel's 15-digit numeric precision limit out of IDs.
    return "'"+value if len(value)>15 else value


def _time(value):
    if value is None:
        return ""
    _check(isinstance(value,datetime) and value.utcoffset() is not None)
    return value.astimezone(PT).isoformat(timespec="seconds")


def _performance(metrics):
    if metrics is None:
        return [""]*(len(_METRICS)+1)
    cells=[]
    for name in _METRICS:
        value=metrics[name]
        if value is None:
            cells.append("")
            continue
        if name in ("impressions","clicks","orders","units"):
            _check(type(value) is int and value>=0)
            cells.append(value)
        else:
            _check(type(value) is Decimal and value.is_finite())
            # Direct MCP ACOS is already in percentage points. Its zero
            # denominator sentinel is not a valid spreadsheet percentage.
            divisor=metrics[_DENOM[name]] if name in _DENOM else 1
            if name in _DENOM:
                cells.append(report_rate(value) if divisor is not None and divisor>0 else "")
            else:
                cells.append(format(value,"f"))
    return [*cells,_BASIS[metrics["basis"]]]


def _csv(data):
    from v6_sp_filters import KEYS
    items=data["items"]
    level=data["level"]
    count=data["total"]
    start,end=data["start_date"],data["end_date"]
    sources={"lingxing-mcp":"领星 MCP 推广商品日报","lingxing-openapi":"领星 OpenAPI 推广商品日报",
             "lingxing-mixed":"领星推广商品日报 · OpenAPI 优先，MCP 按日补充"}
    _check(level in _LEVELS and data["ad_type"]=="SP" and data["source"] in sources
           and data["attribution"]=="provider_default" and data["timezone"]==PT.key and data["currency"]=="USD"
           and type(data["release_id"]) is int and 0<data["release_id"]<2**63
           and type(data["page"]) is int and data["page"]==1 and data.get("detail_id") is None
           and type(count) is int and count==len(items) and type(data["unfiltered_total"]) is int
           and count<=data["unfiltered_total"]
           and type(start) is date and type(end) is date and 0<=(end-start).days<365
           and all(_HASH.fullmatch(data[k]) for k in ("evidence_id","selection_id")))
    filters=data["filters"]
    _check(isinstance(filters,dict))
    criteria=json.dumps({k:_text(filters[k],in_json=True) for k in sorted(KEYS) if k in filters},
                        ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if "selection_totals" in data:
        totals=data["selection_totals"]
        costs=[r["metrics"]["cost"] for r in items if r["metrics"] is not None]
        with localcontext() as dec:
            dec.prec=70
            cost=sum(costs,Decimal(0)) if costs and None not in costs else None
        _check(totals["cost"]==cost and totals["priced_items"]==len(costs)
               and all(totals[k]==sum(r[k] for r in items)
                       for k in ("source_rows","pending_rows","conversion_pending_rows")))
    cutoff=data.get("targeted_as_of")
    if cutoff is not None:
        stamp=datetime.fromisoformat(cutoff)
        _check(stamp.utcoffset() is not None and stamp.utcoffset().total_seconds()==0)
        cutoff=stamp.isoformat(timespec="microseconds")
    calendar=data["days"]
    if data["source"]!="lingxing-mcp":
        providers={r["report_provider"] for r in calendar if r["status"]!="missing"}
        _check(providers==({"openapi"} if data["source"]=="lingxing-openapi" else {"openapi","mcp"})
               and all((r["report_provider"] is None)==(r["status"]=="missing") for r in calendar))
    span=(end-start).days+1
    _check(span==data["expected_days"]==len(calendar)==len({r["day"] for r in calendar})
           and all(start<=r["day"]<=end for r in calendar))
    missing=sum(r["status"]=="missing" for r in calendar)
    live=sum(r["status"]=="intraday" for r in calendar)
    pending=sum(r["status"]=="pending" for r in calendar)
    targeted=[r for r in calendar if "targeted_children" in r]
    limited=sum(r["targeted_children"]<r["spend_check"]["children"] for r in targeted)
    _check(span-missing==data["covered_days"] and live==data["intraday_days"] and pending==data["pending_days"]
           and span-missing-live-pending-limited==data["closed_days"])
    leading=[_text(data["store_id"]),_identifier(str(data["release_id"])),_text(data["stage"]),_time(data["published_at"]),
             _time(data["observed_at"]),start,end,_text(data["parent_asin"]),_text(data["child_asin"]),
             _text(data["category"]),sources[data["source"]],"SP","领星默认归因",_LEVELS[level]]
    trailing=[span,data["covered_days"],data["closed_days"],live,missing,len(targeted),limited,
              data["unfiltered_total"],count,criteria,cutoff,data["evidence_id"],data["selection_id"]]
    output=io.StringIO(newline="")
    writer=csv.writer(output)
    writer.writerow(_HEADER)
    seen=set()
    for item in items:
        cid,gid=item["campaign_id"],item["ad_group_id"]
        _check((cid,gid) not in seen and (gid is not None)==(level=="groups")
               and (not data.get("campaign_id") or data["campaign_id"]==cid)
               and (not data.get("ad_group_id") or data["ad_group_id"]==gid))
        seen.add((cid,gid))
        config=item["configuration_day"]
        if isinstance(config,str):
            config=date.fromisoformat(config)
        _check(config is None or type(config) is date and start<=config<=end)
        counts=[item[k] for k in ("observed_days","source_rows","pending_days","pending_rows",
                                  "conversion_pending_days","conversion_pending_rows")]
        _check(all(type(n) is int and n>=0 for n in counts))
        row=[*leading,_identifier(cid),_text(item["campaign_name"]),_identifier(gid) if gid else "",
             _text(item["group_name"]) if gid else "",_text(item["state"]),config,
             _PERIODS[item["period_status"]],*counts,*_performance(item["metrics"]),*trailing]
        _check(len(row)==len(_HEADER))
        writer.writerow(row)
    return output.getvalue().encode("utf-8-sig")


def csv_response(data):
    """Honor server order and snapshot. Never export a partial page or a drill."""
    try:
        body=_csv(data)
    except InvalidEvidence:
        raise
    except (KeyError,TypeError,AttributeError,ValueError,ArithmeticError,csv.Error):
        raise InvalidEvidence("invalid_sp_export") from None
    name=f"sp-{data['level']}-{data['start_date']}-{data['end_date']}.csv"
    return Response(body,media_type="text/csv",headers={
        "Content-Disposition":f'attachment; filename="{name}"',"Cache-Control":"no-store",
        "X-Content-Type-Options":"nosniff","X-Evidence-Id":data["evidence_id"],
        "X-Selection-Id":data["selection_id"],"X-Result-Count":str(data["total"])})
