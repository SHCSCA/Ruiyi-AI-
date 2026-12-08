"""Private, evidence-backed queries over the V5 read-only tool allowlist."""
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
import sqlite3
import re
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ai_model_provider import effective_provider, request_plan
from business_rules import AIModelConfig, current_rules
from asin_matrix import category_code, ratio, settlement_display_enabled
import annual_workbench as annual
import parent_sales
from asin_matrix_routes import cached_aba, require_same_origin, scoped_matrix, selected_family
from assemble_reconciliation import PACIFIC
from core import MONEY_SCALE, StorageError
from operating_report_store import PublishedMatrix, matrix_for_window
from overview_metrics import load_evidence, total_if_complete
from search_terms import review_window
from search_terms_routes import db_path, fresh_evidence
from xiyou_rank_history import refresh_daily, reports, snapshot_path

API = "/api/v1/ai/mcp-chat"
PAGE = Path(__file__).resolve().parent / "static" / "ask.html"
router = APIRouter()
ASIN = Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Za-z0-9]{10}$")]
Store = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
Intent = Literal[
    "query_store_summary", "get_parent_attribution", "check_fba_dos_and_organic", "get_search_term_metrics",
    "diff_existing_keywords", "query_keyword_aba_rank", "get_asin_keyword_ranks", "reverse_asin_traffic_keywords",
    "review_search_term", "query_pilot_summary", "get_asin_keyword_orders",
]
UNAVAILABLE = {"diff_existing_keywords": "领星当前缺少可核验的投放关键词清单。",
               "reverse_asin_traffic_keywords": "西柚当前缺少可核验的 ASIN 流量反查接口。"}
INTENT_FIELDS = {
    "query_store_summary": (), "query_pilot_summary": (), "get_parent_attribution": ("parent_asin",),
    "check_fba_dos_and_organic": ("child_asin",), "get_search_term_metrics": ("keyword",),
    "query_keyword_aba_rank": ("keyword",), "get_asin_keyword_ranks": ("child_asin",),
    "review_search_term": ("keyword",), "get_asin_keyword_orders": ("child_asin",),
}
INTENT_PHRASES = (
    ("diff_existing_keywords", ("关键词去重", "对比投放关键词")),
    ("reverse_asin_traffic_keywords", ("流量反查", "流量反推", "asin 反查")),
    ("review_search_term", ("否定", "否词", "加词", "放量")),
    ("check_fba_dos_and_organic", ("自然单", "自然订单", "库存", "dos")),
    ("get_parent_attribution", ("父体", "广告归因")),
    ("query_keyword_aba_rank", ("aba", "搜索量")),
    ("get_asin_keyword_ranks", ("排名", "坑位")),
    ("get_asin_keyword_orders", ("关键词出单", "核心词出单", "子体关键词的广告订单")),
    ("get_search_term_metrics", ("搜索词", "搜索字词")),
    ("query_pilot_summary", ("运营子集", "运营子体汇总", "14个子体", "14 个子体")),
    ("query_store_summary", ("总订单", "订单数", "总件数", "总销量", "销售汇总", "总览", "店铺汇总", "销售额", "毛利润", "tacos", "acos")),
)
STATUS_TEXT = {
    "ready": "已找到所需证据", "partial": "部分证据可用", "input_required": "需要补充查询条件",
    "unsupported_query": "此问题超出试点问数范围", "contract_unavailable": "工具暂不可用",
    "range_unavailable": "所选日期暂无对应证据", "awaiting_evidence": "等待数据覆盖",
    "awaiting_data": "等待发布试点数据", "pending_configuration": "等待试点配置",
    "store_unavailable": "该店铺暂无已发布的试点范围", "data_unavailable": "数据暂时无法读取",
    "evidence_scope_mismatch": "证据与当前试点范围不一致", "invalid_scope": "查询条件超出试点范围",
}


class Context(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    intent: Intent | None = None
    category: Literal["ALL","shower","faucet","tub","unclassified"] = "ALL"
    date_start: date | None = None
    date_end: date | None = None
    parent_asin: ASIN | None = None
    child_asin: ASIN | None = None
    keyword: str | None = Field(default=None, min_length=1, max_length=160, pattern=r"^[^\x00-\x1f\x7f<>]+$")

    @model_validator(mode="after")
    def validate_dates(self):
        if (self.date_start is None) != (self.date_end is None):
            raise ValueError("查询须同时提供开始和结束日期")
        if self.date_end is not None and (
                not timedelta() <= self.date_end - self.date_start < timedelta(days=366)
                or self.date_start < date(2000, 1, 1) or self.date_end > datetime.now(PACIFIC).date()):
            raise ValueError("请选择顺序正确、最多 366 天的已结束美西业务日")
        return self


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    store_id: Store | None = None
    session_id: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    query: str = Field(min_length=1, max_length=600)
    context: Context = Field(default_factory=Context)


@dataclass(frozen=True)
class Window:
    start: date
    end: date

    @property
    def days(self):
        return (self.end - self.start).days + 1

    def __iter__(self):
        return (self.start + timedelta(days=i) for i in range(self.days))

    def args(self):
        return {"date_start": str(self.start), "date_end": str(self.end)}


def response(status, answer=None, *, intent=None, traces=(), **data):
    return JSONResponse({"code": 0, "message": STATUS_TEXT[status], "request_id": uuid4().hex,
                         "data": {"status": status, "intent": intent, "traces": list(traces),
                                  "answer_markdown": answer or STATUS_TEXT[status], **data}},
                        headers={"Cache-Control": "no-store"})


def trace(source, tool, basis, status, args, *, cache_hit=False, **evidence):
    return {"source": source, "tool": tool, "basis": basis, "status": status, "args": args,
            "cache_hit": cache_hit, "evidence": evidence}


def classify(query):
    normalized = query.casefold()
    return next((intent for intent, phrases in INTENT_PHRASES
                 if any(phrase in normalized for phrase in phrases)), None)


def escaped(word):
    return "".join("\\" + char if char in r"\`*_{}[]()#+-.!|~" else char for char in word)


def amount(value, suffix=""):
    return "待覆盖" if value is None else f"{value}{suffix}"


def coverage(values):
    values = list(values)
    return total_if_complete(values), sum(value is not None for value in values)


def store_summary(matrix, window, *, pilot=False, category="ALL"):
    tool = "query_pilot_summary" if pilot else "query_store_summary"
    args = {"store_id": matrix.store_id, **window.args()}
    status, report = load_evidence(matrix)
    if report is None:
        return status, None, [trace("lingxing", tool, "published_daily_report", status, args)]
    labels = {"total_orders": ("订单数", " 单"), "total_sales": ("销售额", " USD"),
              "spend": ("广告花费", " USD"), "ad_sales": ("广告归因销售额", " USD")}
    include_settlement = settlement_display_enabled()
    if include_settlement:
        labels["gross_profit"] = ("领星结算毛利润", " USD")
    parents = {p.parent_asin for p in matrix.parents if category == "ALL" or category_code(p.category) == category}
    children = tuple(asin for asin, parent in report.parent_by_child.items() if parent in parents)
    labels["total_units"] = ("总件数", " 件")
    if not children:
        return "awaiting_evidence", "所选品类没有已发布商品。", []
    rows = [report.facts.get(day, {}).get(child) for day in window for child in children]
    fields = {field: coverage(Decimal(value) if (value := getattr(row, field, None)) is not None else None
                              for row in rows) for field in labels}
    total = len(rows)
    values = {field: value for field, (value, _) in fields.items()}
    status = "ready" if all(value is not None for value in values.values()) else (
        "partial" if any(known for _, known in fields.values()) else "awaiting_evidence")
    pilot_sales = values["total_sales"]
    lines = [f"已发布试点子体汇总，美西 {window.start} 至 {window.end}。"]
    basis = parent_sales.sales_by_parent(matrix, parents, window.start, window.end) if not pilot else None
    if not pilot and getattr(matrix, "lingxing_sid", None):
        daily = [parent_sales.day_totals(basis, day) if basis else {} for day in window]
        for name in parent_sales.SALES.values():
            values[name], known = coverage(record.get(name) for record in daily)
            fields[name] = values[name], known
        lines = [f"完整父体销售 · 美西 {window.start} 至 {window.end} · USD。广告与 TACOS 取同一运营子集。"]
        for name in parent_sales.SALES.values():
            label, suffix = labels.pop(name)
            lines.append(f"- {label} {amount(values[name], suffix)}（{fields[name][1]}/{window.days} 个业务日）")
        if any(values[name] is None for name in parent_sales.SALES.values()):
            status = "partial"
    lines.extend(f"- {label} {amount(values[field], suffix)}（覆盖 {fields[field][1]}/{total} 个子体日）"
                 for field, (label, suffix) in labels.items())
    spend = values["spend"]
    acos = ratio(spend, values["ad_sales"]) if spend is not None else None
    tacos = ratio(spend, pilot_sales) if spend is not None else None
    lines += [f"- ACOS {amount(acos, '%')}，TACOS {amount(tacos, '%')}",
              "ACOS＝运营子体广告花费 ÷ 同范围广告归因销售额，TACOS＝运营子体广告花费 ÷ 同范围销售额。分母为零或缺数据时留空。"]
    settlement_evidence = {}
    if include_settlement:
        lines.append("毛利润按领星结算日汇总原始 grossProfit。")
        settlement_evidence["settlement_status"] = report.settlement_status
    item = trace("lingxing", tool, "published_daily_report", status, args, expected_child_days=total,
                 totals={field: str(value) if value is not None else None for field, value in values.items()},
                 covered_child_days={field: known for field, (_, known) in fields.items()},
                 last_sync=report.last_sync.isoformat() if report.last_sync else None, **settlement_evidence)
    if basis:
        item["basis"] = "listing_parent_sales_and_pilot_ads"
        item["evidence"].update(listing_as_of=basis["listing_as_of"], parent_count=len(parents), operating_children=len(children))
    return status, "\n".join(lines), [item]


def parent_attribution(matrix, parent, window):
    args = {"parent_asin": parent.parent_asin, **window.args()}
    if (window.start, window.end) != (matrix.sales_start_date, matrix.sales_end_date) and isinstance(matrix, PublishedMatrix):
        requested = matrix_for_window(matrix, window.start, window.end)
        if requested is not None:
            matrix = requested
            parent = next(candidate for candidate in matrix.parents if candidate.parent_asin == parent.parent_asin)
    if (window.start, window.end) != (matrix.sales_start_date, matrix.sales_end_date):
        status = "range_unavailable"
    else:
        status = "ready" if parent.advertising is not None else "awaiting_evidence"
    item = trace("lingxing", "get_parent_attribution", "published_parent_matrix", status, args,
                 published_dates=Window(matrix.sales_start_date, matrix.sales_end_date).args())
    ads = parent.advertising
    if status != "ready":
        return status, None, [item]
    lines = [f"父体 {parent.parent_asin} 的广告汇总，美西 {window.start} 至 {window.end}。",
             f"- 广告花费 {amount(ads.spend, ' USD')}，归因销售额 {amount(ads.ad_sales, ' USD')}，广告订单 {amount(ads.ad_orders, ' 单')}",
             f"- ACOS {amount(ads.acos_pct, '%')}，TACOS {amount(ads.tacos_pct, '%')}",
             "沿用父体矩阵的汇总归因口径，每项比率以区间总额相除。"]
    return status, "\n".join(lines), [item]


def child_ranks(child, end, keyword, *, fetch_live=False):
    if keyword is not None and keyword not in child.rank_keywords:
        return "invalid_scope", "请使用该子体已绑定的核心词。", []
    words = [keyword] if keyword else child.rank_keywords
    baseline = str(end - timedelta(days=7))
    args = {"child_asin": child.child_asin, "keywords": words, "marketplace": "US",
            "rank_date": str(end), "baseline_date": baseline}
    statuses = []
    live = None
    lines = [f"西柚美国站核心词排名，美西 {end} 对比 {baseline}。排名数字越小越靠前。"]
    try:
        data = reports(snapshot_path(), child.child_asin, words, end)
        if (fetch_live and words and end < datetime.now(PACIFIC).date()
                and (child.inventory_detail is None or child.inventory_detail.listing_active is not False)
                and any(all(kind["rank"] is None for kind in kinds.values()) for kinds in data.values())):
            live = refresh_daily(child.child_asin, words, end)
            if live["status"] in {"OK","PARTIAL"}:
                data = reports(snapshot_path(), child.child_asin, words, end)
        for word, kinds in data.items():
            for kind, label in (("organic", "自然位"), ("advertising", "广告位")):
                values = kinds[kind]
                rank, before = values["rank"], values["baseline_rank"]
                statuses.append(rank is not None and before is not None)
                lines.append(f"- {escaped(word)} {label} {amount(before)} → {amount(rank)}")
        any_value = any(v["rank"] is not None or v["baseline_rank"] is not None
                        for kinds in data.values() for v in kinds.values())
        status = "ready" if statuses and all(statuses) else "partial" if any_value else "awaiting_evidence"
    except (OSError, sqlite3.Error):
        status = "data_unavailable"
    if not words:
        lines.append("该子体等待绑定核心词。")
    source_query = {}
    if live is not None:
        source_query = {"mcp_status":live["status"], "live_calls":live["live_calls"]}
        if live["live_calls"]:
            source_query["upstream_tool"] = "get_asin_keywords_daily"
        if live["status"] not in ("OK","PARTIAL","PENDING_CONFIGURATION"):
            lines.append("西柚实时查询无可用结果，以上为已保存快照。")
    item = trace("xiyou", "get_asin_keyword_ranks", "published_rank_snapshots", status, args, **source_query)
    return status, "\n".join(lines) if status != "data_unavailable" else None, [item]


def child_keyword_orders(matrix, child, window, keyword):
    tool = "get_asin_keyword_orders"
    if keyword and keyword not in child.rank_keywords:
        return "invalid_scope", "请使用该子体已绑定的核心词。", []
    words = [keyword] if keyword else child.rank_keywords
    args = {"child_asin": child.child_asin, "keywords": words, **window.args()}
    version = annual.source(matrix.store_id, getattr(matrix, "lingxing_sid", None))
    if not words or version is None:
        text = "该子体等待绑定核心词。" if not words else "暂无按子体核验的关键词出单证据。"
        return "awaiting_evidence", text, [trace("lingxing", tool, "exclusive_search_term_ownership", "awaiting_evidence", args)]
    scope = annual.metadata(version)["scope"]
    if not scope["range_start"] <= str(window.start) <= str(window.end) <= scope["closed_through"]:
        return "range_unavailable", "所选期间缺少闭合的领星搜索词报表。", [
            trace("lingxing", tool, "exclusive_search_term_ownership", "range_unavailable", args)]
    marks = ",".join("?" for _ in words)
    try:
        with closing(annual.connect(version)) as db:
            rows = db.execute(f"""SELECT word,COUNT(*),COUNT(orders),SUM(orders)
                FROM terms
                WHERE word IN ({marks}) AND day BETWEEN ? AND ? AND outside=0
                  AND json_array_length(owners)=1 AND json_extract(owners,'$[0]')=?
                GROUP BY word""", (*words, str(window.start), str(window.end), child.child_asin)).fetchall()
    except (OSError, sqlite3.Error):
        return "data_unavailable", "领星搜索词归因数据暂不可读。", [
            trace("lingxing", tool, "exclusive_search_term_ownership", "data_unavailable", args)]
    totals = {word:total if count == covered else None for word, count, covered, total in rows}
    known = sum(totals.get(word) is not None for word in words)
    status = "ready" if known == len(words) else "partial" if known else "awaiting_evidence"
    lines = [f"领星搜索词广告订单，美西 {window.start} 至 {window.end}。",
             "仅统计可唯一归属当前子体的 SP 搜索词记录。"]
    for word in words:
        total = totals.get(word)
        value = (f"{total} 单" if total is not None else
                 "订单字段缺失" if word in totals else "暂无该子体可核验的归因记录")
        lines.append(f"- {escaped(word)}：{value}")
    return status, "\n".join(lines), [
        trace("lingxing", tool, "exclusive_search_term_ownership", status,args,
              ad_orders={word:totals.get(word) for word in words})]


def organic_diagnosis(matrix, child, window, keyword):
    if keyword is not None and keyword not in child.rank_keywords:
        return "invalid_scope", "请使用该子体已绑定的核心词。", []
    prior = Window(window.start - timedelta(days=window.days), window.start - timedelta(days=1))
    source_status, report = load_evidence(matrix)
    values = [(None, 0), (None, 0)]
    if report is not None:
        values = [coverage(row.natural_orders if (row := report.facts.get(day, {}).get(child.child_asin)) else None
                           for day in period) for period in (prior, window)]
    (before, before_days), (now, now_days) = values
    dos = "近 30 天销量为零" if child.dos_state == "no_sales" else amount(child.dos_days, " 天")
    inventory = child.fba_available is not None
    ready = before is not None and now is not None and inventory and child.dos_days is not None
    status = "ready" if ready else "partial" if inventory or before_days or now_days else (
        "awaiting_evidence" if report is not None else source_status)
    args = {"child_asin": child.child_asin, **window.args(), "previous": prior.args()}
    item = trace("lingxing", "check_fba_dos_and_organic", "published_daily_report_and_fba_snapshot", status, args,
                 inventory_date=str(matrix.inventory_date), covered_days=now_days, previous_covered_days=before_days)
    change = ratio(Decimal(now - before), before) if now is not None and before is not None else None
    lines = [f"领星自然单，美西 {window.start} 至 {window.end}，对比 {prior.start} 至 {prior.end}。",
             f"- 从 {amount(before, ' 单')} 到 {amount(now, ' 单')}，覆盖 {before_days}/{window.days} 天 → {now_days}/{window.days} 天",
             f"- 自然单变化 {change + '%' if change is not None else '基期为零或覆盖不足，无法计算'}",
             f"- FBA 快照 {matrix.inventory_date}，可售 {amount(child.fba_available, ' 件')}，DOS {dos}",
             "自然单＝同一领星产品表现行的总订单减广告订单。DOS＝快照可售库存 ÷ 近 30 天日均销量后向下取整，日均销量为零时显示无销量。"]
    rank_status, rank_text, ranks = child_ranks(child, window.end, keyword)
    combined = "ready" if status == rank_status == "ready" else (
        "partial" if {"ready", "partial"} & {status, rank_status} else "awaiting_evidence")
    return combined, "\n".join(lines + [rank_text or "西柚排名暂时无法读取。",
                                         "库存和排名提供排查线索，订单变化原因需结合其他经营证据。"]), [item, *ranks]


def search_metrics(matrix, window, keyword):
    args = {"store_id": matrix.store_id, "term": keyword, **window.args()}
    version = annual.source(matrix.store_id, getattr(matrix, "lingxing_sid", None))
    if version:
        scope = annual.metadata(version)["scope"]
        if scope["range_start"] <= str(window.start) <= str(window.end) <= scope["closed_through"]:
            with closing(annual.connect(version)) as db:
                count, clicks, spend, orders, sales = db.execute("""SELECT count(*),sum(clicks),sum(cost),sum(orders),sum(sales)
                    FROM terms WHERE word=? AND day BETWEEN ? AND ?""", (keyword,str(window.start),str(window.end))).fetchone()
            detail = (f"{clicks} 次点击，{orders} 个广告订单，花费 {Decimal(spend)/annual.SCALE:.2f} USD，归因销售额 {Decimal(sales)/annual.SCALE:.2f} USD。"
                      if count and None not in (clicks,spend,orders,sales) else "所选日期没有该词的完整推广商品数据。")
            return "ready", f"领星运营子体关联搜索词 {escaped(keyword)}，美西 {window.start} 至 {window.end}。"+detail, [
                trace("lingxing","get_search_term_metrics","same_day_promoted_products","ready",args)]
    try:
        rows, _, closed = review_window(db_path(), matrix.store_id, str(window.start), str(window.end),
                                         "ALL", lingxing_keyword=keyword)
    except StorageError:
        status, text, closed = "data_unavailable", None, set()
    else:
        status = "ready" if len(closed) == window.days else "awaiting_evidence"
        if status != "ready":
            text = f"领星已核验 {len(closed)}/{window.days} 天，待日期齐全后展示搜索词区间汇总。"
        elif not rows:
            text = "领星已覆盖所选日期，报表中未找到该搜索词的精确匹配。"
        else:
            spend = Decimal(sum(row["spend"] for row in rows)) / MONEY_SCALE
            orders = total_if_complete(row["ad_orders"] for row in rows)
            if orders is None:
                status = "partial"
            clicks = sum(row["clicks"] for row in rows)
            sales = Decimal(sum(row["ad_sales"] for row in rows)) / MONEY_SCALE
            text = (f"领星搜索词 {escaped(keyword)}，美西 {window.start} 至 {window.end}。\n"
                    f"- 点击 {clicks}，广告订单 {amount(orders)}，花费 {spend:.4f} USD，归因销售额 {sales:.4f} USD\n"
                    f"- CVR {amount(ratio(Decimal(orders), clicks) if orders is not None else None, '%')}，"
                    f"ACOS {amount(ratio(spend, sales), '%')}\n"
                    "按精确词合计已核验领星报表行。CVR＝广告订单 ÷ 点击，ACOS＝广告花费 ÷ 广告归因销售额。")
    item = trace("lingxing", "get_search_term_metrics", "published_search_term_report", status, args,
                 covered_days=len(closed), expected_days=window.days)
    return status, text, [item]


def aba_rank(matrix, end, keyword):
    args = {"keyword": keyword, "marketplace": "US", "latest_week_end": str(end)}
    cached = fresh_evidence(matrix.store_id, [{"keyword": keyword}]).get(keyword) if matrix.store_id != "DEMO" else None
    aba = cached_aba(cached, end) if cached else None
    status = "ready" if aba and aba["aba_rank"] is not None else "awaiting_evidence"
    item = trace("xiyou", "query_keyword_aba_rank", "keyword_cache", status, args, cache_hit=cached is not None,
                 upstream_tool="get_keyword_info", report_week={key: aba[key] for key in ("aba_week_start", "aba_week_end")}
                 if aba else None)
    if status != "ready":
        return status, "西柚缓存暂无符合截止日的美国站 ABA 周报。", [item]
    return status, (f"西柚美国站 {escaped(keyword)}，报告周 {aba['aba_week_start']} 至 {aba['aba_week_end']}。\n"
                    f"- ABA 排名 {aba['aba_rank']}，周搜索量 {amount(aba['weekly_search_volume'])}"), [item]


@router.get("/ask")
def page():
    return FileResponse(PAGE, headers={"Cache-Control": "no-store"})


def model_for_store(matrix):
    preference = current_rules(matrix.store_id, matrix.category_return_rates).values.ai_model_config if matrix else AIModelConfig()
    return effective_provider(preference)


@router.get(API + "/capabilities")
def capabilities(store_id: Store | None = None):
    status, matrix = scoped_matrix(store_id, None, None)
    scope = None if matrix is None else {
        "store_id": matrix.store_id, **Window(matrix.sales_start_date, matrix.sales_end_date).args(),
        "families": [{"parent_asin": parent.parent_asin,
                      "children": [{"child_asin": child.child_asin, "keywords": child.rank_keywords}
                                   for child in parent.children]} for parent in matrix.parents],
    }
    return response(status, scope=scope, timezone=PACIFIC.key, intents=INTENT_FIELDS, **model_for_store(matrix).metadata())


def rank_and_orders_intents(query):
    if any(word in query for word in ("排名","坑位")) and any(
        word in query for word in ("出单","广告订单","广告转化")
    ):
        return "get_asin_keyword_ranks", "get_asin_keyword_orders"
    return ()


def fallback_intents(query):
    if combined := rank_and_orders_intents(query):
        return combined
    shortcut = "query_store_summary" if query in {"1","2","3","4"} else None
    intent = shortcut or classify(query)
    return (intent,) if intent else ()


GREETING = "你好。可以问“所选区间的销售额、订单数和件数”，也可以输入商品 ASIN 查库存、输入具体词查搜索表现。"
SUPPORT = "可以查询店铺汇总、广告归因、自然单与库存、搜索词表现、ABA 或子体排名。"
QUERY_LABELS = {"get_asin_keyword_ranks":"关键词排名", "get_asin_keyword_orders":"关键词出单",
                "get_search_term_metrics":"搜索词表现", "query_keyword_aba_rank":"ABA",
                "query_store_summary":"店铺汇总", "check_fba_dos_and_organic":"自然单和库存",
                "get_parent_attribution":"父体广告", "query_pilot_summary":"试点子体汇总",
                "review_search_term":"搜索词复核"}


@router.post(API)
def ask(body: Question, request: Request):
    require_same_origin(request)
    scope_status, matrix = scoped_matrix(body.store_id, None, None)
    provider = model_for_store(matrix)
    context = body.context
    message = body.query.strip().strip("。！!").casefold()
    greeting = message in {"你好","您好","hi","hello"}
    route, reason = "rules", None
    if context.intent:
        intents = (context.intent,)
    elif provider.state == "configured" and matrix is not None and scope_status == "ready":
        plan = request_plan(provider, body.query, INTENT_PHRASES)
        if plan is None:
            intents = () if greeting else fallback_intents(message)
            reason = "model_unavailable"
        elif plan.route == "unsupported":
            return response("unsupported_query", SUPPORT, **provider.metadata("model_unsupported"))
        else:
            route = "model_tools" if plan.route == "tools" else "model_rules"
            intents = plan.intents or (() if greeting else fallback_intents(message))
            # Preserve the explicitly requested second metric if the plan kept only one.
            combined = rank_and_orders_intents(message)
            if combined and set(intents) & set(combined) and not set(combined) <= set(intents):
                intents = tuple(dict.fromkeys((*combined, *intents)))[:3]
            if len(intents) > 1:
                route = "model_tools"
    else:
        intents = () if greeting else fallback_intents(message)
    reply = partial(response, **provider.metadata(route, reason))
    if not intents:
        return reply("ready", GREETING) if greeting else reply("unsupported_query", SUPPORT)
    role = getattr(getattr(request.state, "principal", None), "role", None)
    fetch_live = route == "model_tools" and role in ("admin","operator")
    results = [execute_query(intent, body.query, context.model_copy(), matrix, scope_status, fetch_live=fetch_live)
               for intent in intents]
    if len(results) == 1:
        return reply(**results[0])
    states = [part["status"] for part in results]
    missing = list(dict.fromkeys(field for part in results for field in part.get("required_fields", ())))
    if all(state == "ready" for state in states):
        status = "ready"
    elif any(state in {"ready","partial"} for state in states):
        status = "partial"
    elif missing:
        status = "input_required"
    else:
        status = "awaiting_evidence"
    sections = [f"{QUERY_LABELS.get(part['intent'], part['intent'])}\n{part['answer'] or STATUS_TEXT[part['status']]}" for part in results]
    return reply(status, "\n\n".join(sections), intent=intents[0], intents=intents,
                 traces=[item for part in results for item in part.get("traces", ())], required_fields=missing,
                 timezone=PACIFIC.key)


def execute_query(intent, query, context, matrix, scope_status, *, fetch_live=False):
    def reply(status, answer=None, **values):
        return {"status":status,"answer":answer,**values}

    if intent in UNAVAILABLE:
        source = "lingxing" if intent == "diff_existing_keywords" else "xiyou"
        item = trace(source, intent, "unavailable", "contract_unavailable", {})
        return reply("contract_unavailable", UNAVAILABLE[intent], intent=intent, traces=[item])
    required = INTENT_FIELDS[intent]
    asins = re.findall(r"(?<![A-Za-z0-9])([A-Z0-9]{10})(?![A-Za-z0-9])", query.upper())
    for field in ("child_asin","parent_asin"):
        if field in required and not getattr(context, field) and len(asins)==1:
            setattr(context,field,asins[0])
    if "keyword" in required and not context.keyword:
        match = re.search(r'["“「]([^"”」]{1,160})["”」]', query)
        if not match:
            match = re.search(r'([a-zA-Z][a-zA-Z0-9-]*(?: [a-zA-Z0-9-]+)+)', query)
        if match:
            context.keyword = match.group(1).strip()
    missing = [field for field in required if getattr(context, field) is None]
    if missing:
        labels = {"child_asin":"款式的子 ASIN", "parent_asin":"商品的父 ASIN", "keyword":"要查询的具体搜索词（可用引号括起来）"}
        return reply("input_required", "请补充"+"、".join(labels[f] for f in missing)+"。", intent=intent, required_fields=missing)
    if matrix is None:
        return reply(scope_status, intent=intent)
    published = getattr(matrix, "published_overview", None)
    default = published.available_window if published else (matrix.sales_start_date, matrix.sales_end_date)
    window = Window(context.date_start or default[0], context.date_end or default[1])
    today = datetime.now(PACIFIC).date()
    today_note = ""
    if window.end == today:
        parents = {p.parent_asin for p in matrix.parents if context.category == "ALL" or category_code(p.category) == context.category}
        observation = annual.intraday(matrix, parents, today) if intent == "query_store_summary" else None
        if observation:
            s = observation["sales"]
            today_note = (f"美西 {today} 当日暂估，截至 {observation['collected_at'][11:16]}："
                f"完整父体销售额 {s['total_sales']} USD，{s['total_orders']} 单、{s['total_units']} 件。")
        if window.start == today:
            return reply("ready" if observation else "awaiting_evidence", today_note or "今天尚无该指标的已核验观察。",
                intent=intent, traces=[trace("lingxing",intent,"intraday_product_performance","ready",window.args())] if observation else [])
        window = Window(window.start, today-timedelta(days=1))
        today_note = today_note or "今日数据尚未闭合。"

    parent, child = selected_family(matrix, context.child_asin) if context.child_asin else (None, None)
    if context.child_asin and (child is None or context.parent_asin not in (None, parent.parent_asin)):
        return reply("invalid_scope", "该子体不在所选试点父体范围。", intent=intent)
    if context.parent_asin and parent is None:
        parent = next((candidate for candidate in matrix.parents if candidate.parent_asin == context.parent_asin), None)
        if parent is None:
            return reply("invalid_scope", "该父体不在已发布的试点范围。", intent=intent)
    keyword = context.keyword.lower() if context.keyword else None
    if intent in ("query_store_summary","query_pilot_summary"):
        result = store_summary(matrix, window, pilot=intent=="query_pilot_summary", category=context.category)
    elif intent == "get_parent_attribution":
        result = parent_attribution(matrix, parent, window)
    elif intent == "check_fba_dos_and_organic":
        result = organic_diagnosis(matrix, child, window, keyword)
    elif intent == "get_asin_keyword_ranks":
        result = child_ranks(child, window.end, keyword, fetch_live=fetch_live)
    elif intent == "get_asin_keyword_orders":
        result = child_keyword_orders(matrix, child, window, keyword)
    elif intent == "query_keyword_aba_rank":
        result = aba_rank(matrix, window.end, keyword)
    else:
        result = search_metrics(matrix, window, keyword)
        if intent == "review_search_term":
            term_status, term_text, term_traces = result
            aba_status, aba_text, aba_traces = aba_rank(matrix, window.end, keyword)
            status = "ready" if term_status == aba_status == "ready" else (
                "partial" if {"ready", "partial"} & {term_status, aba_status} else "awaiting_evidence")
            combined = "\n".join((term_text or "领星搜索词暂时无法读取。", aba_text,
                                  "搜索词处置需结合投放目标和同一词的报表、排名证据。"))
            result = status, combined, [*term_traces, *aba_traces]
    status, answer, traces = result
    return reply(status, "\n".join(filter(None,(answer,today_note))) or None, intent=intent, traces=traces, window=window.args(), timezone=PACIFIC.key)
