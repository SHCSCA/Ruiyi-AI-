"""Build the overview action center from published pilot evidence and current rules."""
from decimal import Decimal
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter
from fastapi.responses import FileResponse

import search_terms
from asin_matrix import category_code
from asin_matrix_routes import available_window, child_view, matrix_response, scoped_matrix
from asin_profiles import load_profiles, profile_path
from business_rules import current_rules
from core import StorageError
from listing_images import listing_images
from search_terms_routes import closed_period, db_path, fresh_evidence, parent_classified_rows, search_rows

PAGE = Path(__file__).resolve().parent / "static" / "overview.html"
METRICS_SCRIPT = PAGE.with_name("overview-metrics.js")
router = APIRouter()
PRIORITY = {"LOW_STOCK_CRIT": 0, "LOW_STOCK_WARN": 1, "OVER_ACOS": 2, "PENDING_SEARCH_TERMS": 3}
SearchCategory = Literal["ALL", "shower", "faucet", "tub", "unclassified"]


@router.get("/overview")
def overview_page():
    return FileResponse(PAGE)


@router.get("/overview-metrics.js", include_in_schema=False)
def overview_script():
    return FileResponse(METRICS_SCRIPT, media_type="application/javascript")


def action(kind, evidence, target_url, prompt, *, parent=None, child=None):
    return {"id": f"{kind}:{child}" if child else kind, "type": kind, "parent_asin": parent, "child_asin": child,
            "evidence": evidence, "target_url": target_url, "diagnosis_prompt": prompt}


def asin_actions(matrix, category, scope, rules):
    saved = load_profiles(profile_path(), matrix.store_id)
    items = []
    covered = {"children": 0, "inventory": 0, "advertising": 0}
    for parent in matrix.parents:
        if category != "ALL" and category_code(parent.category) != category:
            continue
        for child in parent.children:
            settings = child_view(child, parent, saved.get(child.child_asin), rules)
            covered["children"] += 1
            alert, over_target = settings["dos_alert"], settings["over_target_acos"]
            covered["inventory"] += alert is not None
            covered["advertising"] += over_target is not None
            if alert not in ("critical", "warning") and over_target is not True:
                continue
            link = "/asin-matrix?" + urlencode({**scope, "search": child.child_asin, "detail": child.child_asin})
            subject = f"店铺 {matrix.store_id}，美国站，父 ASIN {parent.parent_asin}，子 ASIN {child.child_asin}。"
            if alert in ("critical", "warning"):
                critical = alert == "critical"
                limit = rules.inventory_dos_alerts.crit_days if critical else rules.inventory_dos_alerts.warn_days
                details = {"dos_days": child.dos_days, "threshold_days": limit, "snapshot_date": str(matrix.inventory_date),
                           "fba_available": child.fba_available, "fba_inbound": child.fba_inbound}
                sales_window = (f"快照日前 30 个已结束的美西业务日" if matrix.inventory_captured_to else
                                f"美西 {scope['start_date']} 至 {scope['end_date']}")
                prompt = (f"{subject} 请只读核对领星 {matrix.inventory_date} 的 FBA 可售和在途库存，"
                          f"按{sales_window}的销量件数核对日均销量和 DOS。"
                          f"当前核验 DOS 为 {child.dos_days} 天，低于 {limit} 天。请给出证据、可能原因和人工复核事项。")
                items.append(action("LOW_STOCK_CRIT" if critical else "LOW_STOCK_WARN", details, link, prompt,
                                    parent=parent.parent_asin, child=child.child_asin))
            if over_target is True:
                ads = child.advertising
                target = settings["effective_target_acos"]
                details = {"acos_pct": ads.acos_pct, "target_acos": target, "target_source": settings["target_acos_source"],
                           "spend": ads.spend, "ad_sales": ads.ad_sales,
                           "parent_acos_pct": parent.advertising.acos_pct if parent.advertising else None}
                prompt = (f"{subject} 请只读核对领星美西 {scope['start_date']} 至 {scope['end_date']} 的广告花费、归因销售额、"
                          f"父体统筹 ACOS 和该子体贡献。子体归因 ACOS 为 {ads.acos_pct}%，目标为 {target}%。"
                          "请列出主要活动和有证据的可能原因，注明归因回补日期及人工复核事项。")
                items.append(action("OVER_ACOS", details, link, prompt, parent=parent.parent_asin, child=child.child_asin))
    return items, covered


def search_action(scope, category, days, rules, matrix):
    published = bool(getattr(matrix, "lingxing_sid", None))
    from annual_workbench import source, metadata, catalog_period
    version = source(matrix.store_id, getattr(matrix,"lingxing_sid",None))
    annual_scope = metadata(version)["scope"] if version else {}
    if annual_scope and annual_scope["range_start"] <= scope["start_date"] <= scope["end_date"] <= annual_scope["closed_through"]:
        from product_workbench_routes import classified_terms, review_keys
        from datetime import date
        raw, _ = catalog_period(version,scope["start_date"],scope["end_date"])
        children = {c.child_asin for p in matrix.parents for c in p.children if category=="ALL" or category_code(p.category)==category}
        marked = set(review_keys())
        rows = [r for r in raw if r["id"] not in marked and any(c in children for c in r["owners"])]
        classified, _ = classified_terms(rows, matrix.store_id,date.fromisoformat(scope["end_date"]),rules.search_term_rules.classifier())
        pending = [dict(r,rule_category=r["rule"]) for r in classified if r["rule"] in {"WASTE","PROTECTED","ACCIDENTAL","SCALE"}]
        coverage = {"status":"ready","window_days":days,"observed_days":days,"verified_days":days}
    else:
        try:
            rows, observed, verified = search_terms.review_window(
                db_path(), scope["store_id"], scope["start_date"], scope["end_date"], "ALL", coverage_only=published)
        except StorageError:
            return None, {"status": "unavailable", "window_days": days, "observed_days": None, "verified_days": None}
        coverage = {"status": "ready" if len(verified) == days else "partial" if observed else "awaiting_data",
                    "window_days": days, "observed_days": len(observed), "verified_days": len(verified)}
        if not observed:
            return None, coverage
        if published:
            rows = search_rows(scope["store_id"], scope["start_date"], scope["end_date"], category, matrix=matrix, owned_only=True)
        else:
            rows = parent_classified_rows(rows, matrix, category)
        unmarked = [row for row in rows if row["ops_status"] == "UNMARKED"]
        evidence = fresh_evidence(scope["store_id"], unmarked)
        classifier = rules.search_term_rules.classifier()
        pending = []
        for row in unmarked:
            result = search_terms.classify(row, evidence.get(row["keyword"]), classifier)
            if search_terms.pending_review(result):
                pending.append(result)
    if not pending:
        return None, coverage
    counts = {name: sum(row["rule_category"] == name for row in pending) for name in search_terms.RULES if name != "NORMAL"}
    details = {"pending_count": len(pending), "aba_pending_count": sum(row["aba_review_pending"] for row in pending),
               "rule_counts": counts, "coverage": coverage["status"]}
    link = "/search-terms?" + urlencode({**scope, "category": category, "pending_only": "true"})
    label = {"ALL": "全部品类", "shower": "花洒", "faucet": "水龙头", "tub": "浴缸龙头", "unclassified": "待分类"}[category]
    prompt = (f"店铺 {scope['store_id']}，美国站，美西 {scope['start_date']} 至 {scope['end_date']}，"
              f"品类 {label}，目前已导入数据内有 {len(pending)} 条搜索词待复核。请使用领星只读核对点击、订单、"
              "件数和广告归因，优先复核高花费条目。仅在需要时补充西柚 ABA 排名，标注核心词保护和证据缺口，列出供人工复核的建议。")
    return action("PENDING_SEARCH_TERMS", details, link, prompt), coverage


def action_order(item):
    kind = item["type"]
    details = item["evidence"]
    if kind.startswith("LOW_STOCK"):
        rank = details["dos_days"]
    elif kind == "OVER_ACOS":
        rank = -Decimal(details["spend"])
    else:
        rank = 0
    return PRIORITY[kind], rank, item["child_asin"] or ""


@router.get("/api/v1/overview/action-center")
def action_center(store_id: str | None = None, start_date: str | None = None, end_date: str | None = None,
                  category: SearchCategory = "ALL"):
    status, matrix = scoped_matrix(store_id, start_date, end_date, current_risk=True)
    if status != "ready":
        return matrix_response(status, items=[], **available_window(matrix))
    start, end = closed_period(matrix.sales_start_date.isoformat(), matrix.sales_end_date.isoformat())
    scope = {"store_id": matrix.store_id, "start_date": start, "end_date": end}
    rules = current_rules(matrix.store_id, matrix.category_return_rates).values
    items, covered = asin_actions(matrix, category, scope, rules)
    days = (matrix.sales_end_date - matrix.sales_start_date).days + 1
    term_item, term_coverage = search_action(scope, category, days, rules, matrix)
    if term_item:
        items.append(term_item)
    thumbnails = listing_images(os.environ, matrix.store_id)
    for item in items:
        if item["child_asin"] in thumbnails:
            item["thumbnail_url"] = thumbnails[item["child_asin"]]
    return matrix_response("ready", **scope, inventory_date=str(matrix.inventory_date),
                           inventory_captured_to=matrix.inventory_captured_to.isoformat() if matrix.inventory_captured_to else None,
                           currency=matrix.currency,
                           category=category, coverage={**covered, "search_terms": term_coverage},
                           items=sorted(items, key=action_order))
