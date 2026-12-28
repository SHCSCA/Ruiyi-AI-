"""Read yesterday's scoped inventory and advertising evidence without provider calls."""
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

from fastapi import APIRouter

from asin_matrix import ratio
from asin_matrix_routes import matrix_response
from business_rules import current_rules, dos_alert
from daily_snapshot import closed_business_day, daily_scope, human_value, previous_business_day
from overview_evidence import DailyFact
from overview_metrics import load_evidence
from overview_routes import SearchCategory, action

SPEND_JUMP_PCT = 25
NATURAL_SHARE_POINTS = 10
PRIORITY = {"LOW_STOCK_CRIT": 0, "SPEND_JUMP": 1, "NATURAL_SHARE_CHANGE": 2}
router = APIRouter()


def order_share(fact):
    natural, orders = fact.natural_orders, fact.total_orders
    if natural is not None and orders and natural <= orders:
        return natural, orders
    return None


def spend_comparison(current, baseline):
    if current.spend is None or baseline.spend is None:
        return None
    spend, prior = Decimal(current.spend), Decimal(baseline.spend)
    return (spend, prior) if prior > 0 else None


def issue(kind, evidence, matrix, parent, child, day, question):
    url = "/asin-matrix?" + urlencode({"store_id": matrix.store_id, "search": child.child_asin,
                                        "detail": child.child_asin})
    baseline = day - timedelta(days=1)
    prompt = (f"店铺 {matrix.store_id}，美国站，父 ASIN {parent.parent_asin}，子 ASIN {child.child_asin}。"
              f"美西业务日 {day}，对比 {baseline}。{question}"
              "如已配置核心词，请用西柚 MCP 核对同日期的自然位和广告位，只使用可取得的历史记录。"
              "注明来源、日期和缺口，列出可能原因及人工复核事项。")
    return {**action(kind, evidence, url, prompt, parent=parent.parent_asin, child=child.child_asin),
            "drawer_id": child.child_asin, "diagnosis_sources": ["lingxing", "xiyou"]}


def anomaly_report(matrix, scoped, day, report, evidence_status):
    prior_day = day - timedelta(days=1)
    yesterday = report.facts.get(day, {}) if report else {}
    previous = report.facts.get(prior_day, {}) if report else {}
    stock_in_scope = matrix.inventory_date == day or (
        matrix.inventory_captured_to is not None and matrix.inventory_date == day + timedelta(days=1))
    stock_rules = current_rules(matrix.store_id, matrix.category_return_rates).values.inventory_dos_alerts if stock_in_scope else None
    items = []
    coverage = dict.fromkeys(("inventory", "spend", "natural_order_share"), 0)
    empty = DailyFact()
    for parent, child in scoped:
        stock_covered = stock_in_scope and (child.dos_state == "no_sales" or (
            child.dos_state == "calculated" and child.dos_days is not None))
        coverage["inventory"] += stock_covered
        active = child.inventory_detail is None or child.inventory_detail.listing_active is not False
        if stock_covered and active and child.dos_state == "calculated" and dos_alert(child.dos_days, stock_rules) == "critical":
            evidence = {"dos_days": child.dos_days, "threshold_days": stock_rules.crit_days,
                        "fba_available": child.fba_available, "fba_inbound": child.fba_inbound,
                        "snapshot_date": str(matrix.inventory_date)}
            question = (f"FBA 快照为美西 {matrix.inventory_date}，可售 {child.dos_days} 天，低于高危线 {stock_rules.crit_days} 天。"
                        "请用领星 MCP 只读核对该快照的可售、在途及近 30 天日均销量。")
            items.append(issue("LOW_STOCK_CRIT", evidence, matrix, parent, child, day, question))

        current, baseline = yesterday.get(child.child_asin, empty), previous.get(child.child_asin, empty)
        spend_pair = spend_comparison(current, baseline)
        if spend_pair is not None:
            coverage["spend"] += 1
            spend, prior = spend_pair
            if (spend - prior) * 100 > prior * SPEND_JUMP_PCT:
                change = ratio(spend - prior, prior)
                evidence = {"spend": current.spend, "baseline_spend": baseline.spend, "change_pct": change,
                            "threshold_pct": SPEND_JUMP_PCT, "provisional": True}
                question = (f"子体广告花费环比增加 {change}%，近三天广告归因仍可能回补。"
                            "请用领星 MCP 只读核对两天 SP、SD、SB/SBV 花费、分摊和活动变化。")
                items.append(issue("SPEND_JUMP", evidence, matrix, parent, child, day, question))

        share, prior_share = order_share(current), order_share(baseline)
        if share is not None and prior_share is not None:
            coverage["natural_order_share"] += 1
            natural, orders = share
            prior_natural, prior_orders = prior_share
            numerator = (natural * prior_orders - prior_natural * orders) * 100
            denominator = orders * prior_orders
            if abs(numerator) >= NATURAL_SHARE_POINTS * denominator:
                points = human_value("natural_order_share", Decimal(numerator) / denominator)
                evidence = {"natural_order_share_pct": ratio(Decimal(natural), orders),
                            "baseline_natural_order_share_pct": ratio(Decimal(prior_natural), prior_orders),
                            "natural_orders": natural, "total_orders": orders, "baseline_natural_orders": prior_natural,
                            "baseline_total_orders": prior_orders, "change_points": points,
                            "threshold_points": NATURAL_SHARE_POINTS}
                question = (f"自然单占比环比变动 {points} 个百分点。请用领星 MCP 只读核对同一产品表现来源的"
                            "总订单、广告订单、可售库存及变动日期。")
                items.append(issue("NATURAL_SHARE_CHANGE", evidence, matrix, parent, child, day, question))

    items.sort(key=lambda item: (PRIORITY[item["type"]], item["child_asin"]))
    children = len(scoped)
    readiness = "ready" if all(count == children for count in coverage.values()) else (
        "partial" if any(coverage.values()) else "awaiting_daily_evidence")
    return {"status": readiness, "report_date": str(day), "baseline_date": str(prior_day),
            "inventory_date": str(matrix.inventory_date), "daily_evidence_status": evidence_status,
            "child_count": children, "coverage": coverage, "items": items}


@router.get("/api/v1/daily/anomalies")
def anomalies(store_id: str | None = None, parent_asin: str = "ALL", category: SearchCategory = "ALL",
              report_date: str | None = None):
    status, matrix, scoped, context = daily_scope(store_id, parent_asin, category)
    if status != "ready":
        return matrix_response(status, items=[], **context)
    evidence_status, report = load_evidence(matrix)
    day = previous_business_day() if report_date is None else closed_business_day(report_date)
    return matrix_response(**context, **anomaly_report(matrix, scoped, day, report, evidence_status))
