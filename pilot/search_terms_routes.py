"""Private FastAPI entry points for search-term review and enrichment."""
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import search_terms as terms
import v6_context
from term_attribution import attributed_rows, in_view
from business_rules import current_rules
from negative_handoff import prepare

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "sample-search-terms.csv"
MAX_BYTES = 5 * 1024 * 1024
API = "/api/v1/ads/search-terms"
router = APIRouter()
DEMO_EVIDENCE = {"shower head": {"aba_rank": 24800, "weekly_search_volume": 11200},
                 "bathroom filler extension": {"aba_rank": 88000, "weekly_search_volume": 70}}


class TermItem(BaseModel):
    term_id: str
    keyword: str
    target_asin: str | None = None


class Enrichment(BaseModel):
    store_id: str
    start_date: str | None = None
    end_date: str | None = None
    items: list[TermItem] = Field(min_length=1, max_length=20)


class MarkRequest(BaseModel):
    store_id: str
    start_date: str | None = None
    end_date: str | None = None
    term_ids: list[str] = Field(min_length=1)
    ops_status: Literal["TO_NEGATE", "TO_SCALE", "REVIEWED", "UNMARKED"]
    expected_revisions: dict[str, int] | None = None


def db_path():
    if v6_context.enabled():
        return None
    return Path(os.environ.get("RUIYI_SEARCH_TERM_DB", ROOT / "data" / "search-terms.sqlite3"))


def closed_period(start, end):
    if start is None and end is None:
        today = datetime.now(terms.PACIFIC).date()
        return ((today - timedelta(days=30)).isoformat(), (today - timedelta(days=1)).isoformat())
    if start is None or end is None:
        raise ValueError("查询时请同时填写开始和结束日期")
    start, end = terms.period(start, end)
    if end >= datetime.now(terms.PACIFIC).date().isoformat():
        raise ValueError("搜索词只查询已结束的美西业务日")
    return start, end


def fresh_evidence(store_id, rows):
    if v6_context.enabled():
        # Absence of a V6 ABA observation must not imply a zero rank or a safe negative.
        return {}
    if store_id == "DEMO":
        return DEMO_EVIDENCE
    if not rows or not os.environ.get("RUIYI_XIYOU_CACHE_DSN"):
        return {}
    import psycopg
    from mcp_check import CheckError
    from xiyou_cache import cache_from_env, key_for
    from xiyou_keyword import KeywordEvidence

    keys = {key_for("", row["keyword"]): row["keyword"] for row in rows}
    try:
        found = cache_from_env().fresh_many(keys, KeywordEvidence)
    except (CheckError, psycopg.Error):
        return {}
    return {keys[key]: data for key, data in found.items()}


def enrich_words(store_id, keywords):
    if v6_context.enabled():
        raise HTTPException(503, "V6 西柚补查尚未启用")
    unique = list(dict.fromkeys(keywords))
    if store_id == "DEMO":
        return {word: {"status": "OK", "source": "demo", "cache_hit": False, "data": DEMO_EVIDENCE.get(word)}
                for word in unique}, 0
    if not os.environ.get("RUIYI_XIYOU_CACHE_DSN"):
        return {word: {"status": "PENDING_CONFIGURATION", "source": "none", "cache_hit": False, "data": None}
                for word in unique}, 0
    from mcp_check import CheckError
    from xiyou_cache import cache_from_env, key_for
    from xiyou_keyword import KeywordEvidence, live_keywords

    try:
        cache = cache_from_env()
    except CheckError:
        return {word: {"status": "PENDING_CONFIGURATION", "source": "none", "cache_hit": False, "data": None}
                for word in unique}, 0
    token = os.environ.get("XYDC_MCP_TOKEN")
    results, live_calls = {}, 0
    for start in range(0, len(unique), 10):
        keys = {key_for("", word): word for word in unique[start:start + 10]}

        def fetch(missing):
            queried = live_keywords(token, [keys[key] for key in missing])
            return {key: queried[keys[key]] for key in missing}

        values, calls = cache.lookup_many(keys, KeywordEvidence, fetch if token else None)
        live_calls += calls
        results.update({keys[key]: value for key, value in values.items()})
    return results, live_calls


def parent_classified_rows(rows, matrix, category):
    from asin_matrix import category_code

    by_child = {child.child_asin: category_code(parent.category)
                for parent in matrix.parents for child in parent.children if parent.category} if matrix else {}
    output = []
    for row in rows:
        child_category = by_child.get(row["target_asin"], row["category"])
        if category in ("ALL", child_category):
            output.append({**row, "category": child_category})
    return output


def search_rows(store_id, start, end, category="ALL", match_type="ALL", search="", *, matrix=None, owned_only=False):
    if v6_context.enabled():
        import v6_terms
        if category not in ("ALL", *terms.CATEGORIES) or match_type not in ("ALL", *terms.MATCH_TYPES):
            raise ValueError("品类或匹配筛选无效")
        return v6_terms.runtime(v6_terms.search_rows, terms.store(store_id), start, end, category,
                                match_type, search, matrix=matrix, owned_only=owned_only)
    from asin_matrix_routes import load_matrix
    from promoted_products import group_days
    from warehouse import DSN_ENV, connect

    if category not in ("ALL", *terms.CATEGORIES):
        raise ValueError("品类筛选无效")
    if not os.environ.get(DSN_ENV):
        return terms.aggregate(db_path(), store_id, start, end, category, match_type, search)
    status, matrix = ("ready", matrix) if matrix is not None else load_matrix()
    if status in ("pending_configuration", "awaiting_data"):
        # Search-term intake may be published before the first operating matrix.
        return terms.aggregate(db_path(), store_id, start, end, category, match_type, search)
    if status != "ready":
        raise HTTPException(503, "商品归属数据暂不可用")
    if store_id != matrix.store_id:
        return terms.aggregate(db_path(), store_id, start, end, category, match_type, search)
    with connect(os.environ[DSN_ENV]) as db:
        days = group_days(db, store_id, start, end)
    rows = attributed_rows(db_path(), store_id, start, end, matrix, days, match_type, search, owned_only=owned_only)
    return [row for row in rows if category in ("ALL", row["category"])]


def classified(store_id, start, end, category, match_type, search, rule_cat, *, pending_only=False,
               scope_view="all", parent_asin=None, child_asin=None):
    store_id = terms.store(store_id)
    if rule_cat not in ("ALL", *terms.RULES):
        raise ValueError("规则筛选无效")
    start, end = closed_period(start, end)
    rows = search_rows(store_id, start, end, category, match_type, search, owned_only=scope_view == "pilot" or bool(parent_asin))
    result = classify_rows(store_id, [row for row in rows if in_view(row, scope_view, parent_asin, child_asin)])
    return [row for row in result if (rule_cat == "ALL" or row["rule_category"] == rule_cat)
            and (not pending_only or terms.pending_review(row))]


def classify_rows(store_id, rows):
    data = fresh_evidence(store_id, rows)
    rules = current_rules(store_id).values.search_term_rules.classifier()
    return [terms.classify(row, data.get(row["keyword"]), rules) for row in rows]


def reject_cross_site(request):
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "请在试点页面执行此操作")


@router.get("/search-terms")
def page():
    if v6_context.enabled():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/workbench?view=searchterms", status_code=303)
    return FileResponse(ROOT / "static" / "search-terms.html")


@router.get("/sample-search-terms.csv")
def sample():
    if v6_context.enabled():
        raise HTTPException(503, "V6 不提供旧样例数据")
    return FileResponse(SAMPLE, media_type="text/csv", filename=SAMPLE.name)


@router.post(API + "/import")
async def upload(request: Request, store_id: str, source: Literal["sample", "upload"] = "upload"):
    reject_cross_site(request)
    if v6_context.enabled():
        raise HTTPException(503, "V6 搜索词隔离导入尚未启用")
    if request.headers.get("content-type", "").split(";")[0] not in ("text/csv", "application/octet-stream"):
        raise HTTPException(415, "请提交 UTF-8 CSV 文件")
    store_id = terms.store(store_id)
    if (source == "sample") != (store_id == "DEMO"):
        raise HTTPException(422, "DEMO 店铺仅用于内置样例")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "每份搜索词 CSV 须小于 5 MiB")
        content.extend(chunk)
    if source == "sample" and content != SAMPLE.read_bytes():
        raise HTTPException(422, "示例内容与内置 CSV 不匹配")
    return await run_in_threadpool(terms.import_terms, db_path(), bytes(content), store_id)


@router.get(API)
def listing(store_id: str, start_date: str | None = None, end_date: str | None = None,
            category: str = "ALL", match_type: str = "ALL", rule_cat: str = "ALL", search: str = "",
            page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100), pending_only: bool = False,
            scope_view: Literal["all","pilot","shared","outside"]="all", parent_asin: str | None=None, child_asin: str | None=None):
    if rule_cat not in ("ALL", *terms.RULES):
        raise ValueError("规则筛选无效")
    store_id = terms.store(store_id)
    start, end = closed_period(start_date, end_date)
    rows = search_rows(store_id, start, end, category, match_type, search,
                       owned_only=scope_view == "pilot" or bool(parent_asin))
    shared_groups = {(r["campaign_id"],r["ad_group_id"]) for r in rows if child_asin and
                     r.get("attribution_scope") == "PARENT_SHARED" and child_asin in r["related_children"]}
    items = classify_rows(store_id, [r for r in rows if in_view(r, scope_view, parent_asin, child_asin)])
    items = [r for r in items if rule_cat in ("ALL",r["rule_category"]) and (not pending_only or terms.pending_review(r))]
    offset = (page - 1) * page_size
    return {"items": items[offset:offset + page_size], "total": len(items), "page": page, "page_size": page_size,
            "shared_group_count": len(shared_groups)}


@router.post(API + "/enrich-xiyou")
def enrich(body: Enrichment, request: Request):
    reject_cross_site(request)
    store_id = terms.store(body.store_id)
    start, end = closed_period(body.start_date, body.end_date)
    available = {row["term_id"]: row for row in search_rows(store_id, start, end)}
    wanted = {}
    for item in body.items:
        row = available.get(item.term_id)
        if row is None or item.keyword != row["keyword"] or (item.target_asin or "") != row["target_asin"]:
            raise HTTPException(422, "部分搜索词与店铺、日期或子体范围不一致")
        wanted[item.term_id] = row
    rules = current_rules(store_id).values.search_term_rules.classifier()
    evidence, live_calls = enrich_words(store_id, [row["keyword"] for row in wanted.values()])
    items = []
    for row in wanted.values():
        result = evidence[row["keyword"]]
        reviewed = terms.classify(row, result["data"] if result["status"] == "OK" else None, rules)
        items.append({**reviewed, "xiyou_status": result["status"], "xiyou_source": result["source"],
                      "xiyou_cached_snapshot": result["data"] if result["source"] == "stale" else None})
    return {"items": items, "live_calls": live_calls, "cache_hits": sum(r["cache_hit"] for r in evidence.values()),
            "protected_count": sum(row["rule_category"] == "PROTECTED" for row in items)}


@router.post(API + "/mark-status")
def mark(body: MarkRequest, request: Request):
    reject_cross_site(request)
    if v6_context.enabled():
        from asin_matrix_routes import require_same_origin
        import v6_terms
        require_same_origin(request)
        actor = v6_terms.actor(request)
        first = last = None
        if body.start_date is not None or body.end_date is not None:
            first, last = closed_period(body.start_date, body.end_date)
        try:
            revisions = v6_terms.runtime(v6_terms.change, "ops", body.term_ids, body.ops_status, actor,
                                         store=terms.store(body.store_id), first=first, last=last,
                                         expected=body.expected_revisions)
        except v6_terms.RevisionConflict:
            raise HTTPException(409, "搜索词标记已更新，请刷新后重试") from None
        return {"updated": len(revisions), "revisions": revisions}
    allowed = None
    if body.start_date is not None or body.end_date is not None:
        start, end = closed_period(body.start_date, body.end_date)
        allowed = {row["term_id"] for row in search_rows(terms.store(body.store_id), start, end)}
    return {"updated": terms.change_marks(db_path(), body.store_id, body.term_ids, body.ops_status, allowed=allowed)}


def negative_handoff(store_id, start, end, category, match_type, rule_cat, search,
                     scope_view="all", parent_asin=None, child_asin=None):
    if category not in ("ALL", *terms.CATEGORIES) or match_type not in ("ALL", *terms.MATCH_TYPES) or (
            rule_cat not in ("ALL", *terms.RULES)):
        raise ValueError("搜索词筛选无效")
    store_id = terms.store(store_id)
    start, end = closed_period(start, end)
    # A negative applies to the ad group even when the screen shows one source match type or child.
    rows = classify_rows(store_id, search_rows(store_id, start, end))
    product_scope = {"scope_view": scope_view, "parent_asin": parent_asin, "child_asin": child_asin}
    selected = {r["term_id"] for r in rows if in_view(r, scope_view, parent_asin, child_asin)}
    return prepare(rows, store_id=store_id, start=start, end=end, category=category,
                   match_type=match_type, rule_cat=rule_cat, search=search.strip(), selected_ids=selected,
                   product_scope=product_scope if parent_asin or child_asin or scope_view != "all" else None)


@router.get(API + "/negative-preview")
def negative_preview(store_id: str, start_date: str | None = None, end_date: str | None = None,
                     category: str = "ALL", match_type: str = "ALL", rule_cat: str = "ALL", search: str = "",
                     scope_view: Literal["all","pilot","shared","outside"]="all", parent_asin: str | None=None, child_asin: str | None=None):
    result = negative_handoff(store_id, start_date, end_date, category, match_type, rule_cat, search, scope_view, parent_asin, child_asin)
    return JSONResponse(result.preview(), headers={"Cache-Control": "no-store"})


@router.get(API + "/export")
def export(store_id: str, start_date: str | None = None, end_date: str | None = None, category: str = "ALL",
           match_type: str = "ALL", rule_cat: str = "ALL", search: str = "", pending_only: bool = False,
           view: Literal["marked", "negative", "negative-handoff"] = "marked",
           scope_view: Literal["all","pilot","shared","outside"]="all", parent_asin: str | None=None, child_asin: str | None=None,
           revision: str | None = Query(None, pattern=r"^[0-9a-f]{64}$")):
    if view == "negative-handoff":
        result = negative_handoff(store_id, start_date, end_date, category, match_type, rule_cat, search, scope_view, parent_asin, child_asin)
        if revision != result.revision:
            raise HTTPException(409, "否词证据或标记已变化，请刷新预览。")
        if not result.items:
            raise HTTPException(409, "当前范围没有可导出的否定词。")
        demo = "-demo" if result.scope["demo"] else ""
        filename = f'negative-keywords{demo}-{result.scope["start_date"]}-{result.scope["end_date"]}.csv'
        return StreamingResponse(result.csv(), media_type="text/csv",
                                 headers={"Cache-Control": "no-store",
                                          "Content-Disposition": f'attachment; filename="{filename}"'})
    items = classified(store_id, start_date, end_date, category, match_type, search, rule_cat, pending_only=pending_only,
                       scope_view=scope_view, parent_asin=parent_asin, child_asin=child_asin)
    return Response(terms.export_terms(items, view == "negative"), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="search-term-review.csv"'})
