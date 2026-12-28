"""Compose the morning brief from published evidence for the same Pacific day."""
from datetime import timedelta
from decimal import Decimal
import sqlite3

from fastapi import APIRouter

from asin_matrix_routes import matrix_response
from core import StorageError
from daily_anomalies import anomaly_report
from daily_snapshot import FIELDS, closed_business_day, daily_scope, previous_business_day, snapshot_metrics, totals
from overview_metrics import load_evidence
from overview_routes import SearchCategory
from xiyou_rank_history import RANK_TYPES, rank_records, snapshot_path
import parent_sales

METRIC_LABELS = {"sales": "总销售额", "orders": "总订单", "units": "总件数", "spend": "广告花费",
                 "natural_order_share": "自然单占比", "cpc": "广告 CPC", "cvr": "广告 CVR"}
CATEGORY_LABELS = {"ALL": "全部品类", "shower": "花洒", "faucet": "水龙头", "tub": "浴缸龙头"}
RANK_LABELS = {"organic": "自然位", "advertising": "广告位"}
BRIEF_LIST_LIMIT = 8
router = APIRouter()


def rank_changes(scoped, day, prior):
    bindings = {child.child_asin: child.rank_keywords for _, child in scoped if child.rank_keywords}
    total = sum(len(words) for words in bindings.values()) * len(RANK_TYPES)
    if not total:
        return "keywords_pending", 0, 0, []
    current_date, prior_date = str(day), str(prior)
    try:
        data = rank_records(snapshot_path(), bindings, current_date, prior_date)
    except (OSError, sqlite3.Error):
        return "history_unavailable", 0, total, []
    changes = []
    compared = 0
    for asin, words in bindings.items():
        records = data.get(asin, {})
        for word in words:
            for kind in RANK_TYPES:
                current = records.get((word, kind, current_date))
                previous = records.get((word, kind, prior_date))
                if current is None or previous is None:
                    continue
                compared += 1
                delta = previous[0] - current[0]
                if delta:
                    changes.append((asin, word, kind, previous[0], current[0], delta))
    changes.sort(key=lambda row: (-abs(row[-1]), row[0], row[1], row[2]))
    status = "ready" if compared == total else "partial" if compared else "awaiting_snapshots"
    return status, compared, total, changes


def metric_text(metric, currency):
    key, value = metric["metric"], metric["value"]
    label = METRIC_LABELS[key]
    if value is None:
        reason = "证据待补" if not metric["input_covered"] else "分母为零"
        return f"{label}  —（{reason}）"
    if key in ("natural_order_share", "cvr"):
        display, delta, unit = f"{value}%", metric["change_points"], " 个百分点"
    else:
        display = f"{value:,}" if key in ("orders", "units") else f"{currency} {Decimal(value):,f}"
        delta, unit = metric["change_pct"], "%"
    if delta is not None:
        sign = "+" if Decimal(delta) > 0 else ""
        display += f"（较前一日 {sign}{delta}{unit}）"
    return f"{label}  {display}"


def anomaly_text(item, currency):
    kind, details = item["type"], item["evidence"]
    if kind == "LOW_STOCK_CRIT":
        value = f"FBA 可售 {details['dos_days']} 天，低于高危线 {details['threshold_days']} 天"
    elif kind == "SPEND_JUMP":
        value = (f"广告花费 {currency} {details['baseline_spend']} → {details['spend']}，"
                 f"环比 +{details['change_pct']}%（归因待稳定）")
    else:
        value = (f"自然单占比 {details['baseline_natural_order_share_pct']}% → {details['natural_order_share_pct']}%，"
                 f"变动 {details['change_points']} 个百分点")
    return f"{item['child_asin']}  {value}"


def brief_text(context, day, prior, metrics, alerts, ranking, *, brand_pending=False):
    parent = "全部父体" if context["parent_asin"] == "ALL" else context["parent_asin"]
    scope = f"{context['store_id']} · 美国站 · {CATEGORY_LABELS[context['category']]} · {parent}"
    lines = [f"运营早会简报｜美西 {day}", f"{scope}（对比 {prior}）", "", "领星昨日经营"]
    if context.get("sales_scope") == "lingxing_parents":
        lines.append("销售、订单、件数按领星完整父体汇总。广告和自然单占比按确认的试点子体计算。")
    lines.extend(metric_text(metric, context["currency"]) for metric in metrics)
    if any(metric["metric"] == "spend" and metric["value"] is not None for metric in metrics):
        lines.append("昨日广告数据仍可能回补。")
    if brand_pending:
        lines.append("部分 SB/SBV 广告分摊指标待核验。")

    lines.extend(("", "昨日重点异动"))
    if alerts:
        coverage, count = alerts["coverage"], alerts["child_count"]
        lines.append(f"可判定子体 · 库存 {coverage['inventory']}/{count} · 花费 {coverage['spend']}/{count} · 自然单占比 {coverage['natural_order_share']}/{count}")
        items = alerts["items"]
        lines.extend(anomaly_text(item, context["currency"]) for item in items[:BRIEF_LIST_LIMIT])
        if len(items) > BRIEF_LIST_LIMIT:
            lines.append(f"共 {len(items)} 项，日报可查看完整清单。")
        elif not items:
            lines.append("已核验范围内未触发异动。" if any(coverage.values()) else "昨日异动证据待补。")
    else:
        lines.append("异动证据暂不可读。")

    lines.extend(("", "西柚核心词排名"))
    rank_status, compared, total, moves = ranking
    if total:
        lines.append(f"同词同位置类型两日覆盖 {compared}/{total} 组。")
    for asin, word, kind, before, after, delta in moves[:BRIEF_LIST_LIMIT]:
        direction = "上升" if delta > 0 else "下降"
        clean = " ".join(word.split())
        lines.append(f"{asin} · {clean} · {RANK_LABELS[kind]} {before} → {after}（{direction} {abs(delta)} 位）")
    if len(moves) > BRIEF_LIST_LIMIT:
        lines.append(f"共 {len(moves)} 组变动，列出幅度最大的 {BRIEF_LIST_LIMIT} 组。")
    if not moves:
        lines.append({"ready": "可比排名持平。", "partial": "可比排名持平，其余排名待补。",
                      "keywords_pending": "试点范围未绑定核心词。", "history_unavailable": "排名快照暂不可读。",
                      "awaiting_snapshots": "昨日与前一日的同词排名快照待补。"}[rank_status])
    return "\n".join(lines)


def compose_brief(matrix, scoped, context, day, report, evidence_status, *, paired=False):
    prior = day - timedelta(days=1)
    children = [child.child_asin for _, child in scoped]
    current, previous = (totals(report, when, children) if report else dict.fromkeys(FIELDS) for when in (day, prior))
    metrics = snapshot_metrics(current, [previous], paired=paired)
    if paired and getattr(matrix, "lingxing_sid", None):
        basis = parent_sales.sales_by_parent(matrix, {p.parent_asin for p, _ in scoped}, prior, day)
        counts = [{**parts, **(parent_sales.day_totals(basis, when) if basis else dict.fromkeys(parent_sales.SALES.values()))}
                  for parts, when in ((current, day), (previous, prior))]
        sales_cards = {card["metric"]: card for card in snapshot_metrics(counts[0], counts[1:], paired=True)}
        metrics = [sales_cards[c["metric"]] if c["metric"] in ("sales", "orders", "units") else c for c in metrics]
        context = {**context, "sales_scope": "lingxing_parents"}
    try:
        alerts = anomaly_report(matrix, scoped, day, report, evidence_status)
    except StorageError:
        alerts = None
    ranking = rank_changes(scoped, day, prior)
    rank_status, compared, total, _ = ranking
    metric_count = sum(metric["value"] is not None for metric in metrics)
    anomaly_status = alerts["status"] if alerts else "data_unavailable"
    has_content = metric_count > 0 or anomaly_status in ("ready", "partial") or compared > 0
    complete = metric_count == len(metrics) and rank_status == anomaly_status == "ready"
    status = "ready" if complete else "partial" if has_content else "awaiting_daily_evidence"
    return {"status":status, **context, "report_date":str(day), "baseline_date":str(prior),
            "metrics_ready":metric_count, "lingxing_status":evidence_status, "anomalies_status":anomaly_status,
            "ranking":{"status":rank_status,"compared_series":compared,"configured_series":total},
            "brief_text":brief_text(context,day,prior,metrics,alerts,ranking,
                                    brand_pending=report is not None and day in report.brand_pending_days)
                         if has_content else None}


@router.get("/api/v1/daily/morning-brief")
def morning_brief(store_id: str | None = None, parent_asin: str = "ALL", category: SearchCategory = "ALL",
                  report_date: str | None = None, paired: bool = False):
    status, matrix, scoped, context = daily_scope(store_id, parent_asin, category)
    if status != "ready":
        return matrix_response(status, brief_text=None, **context)
    evidence_status, report = load_evidence(matrix)
    day = previous_business_day() if report_date is None else closed_business_day(report_date)
    return matrix_response(**compose_brief(matrix, scoped, context, day, report, evidence_status, paired=paired))
