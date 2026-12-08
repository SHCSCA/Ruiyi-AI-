"""Serve the approved product directory and its authenticated operating actions."""
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

import annual_workbench as annual
from asin_matrix_routes import cached_aba, require_same_origin, scoped_matrix
from asin_profiles import parent_categories, profile_path
from gotonovo_demo import STORE_ID
from business_rules import current_rules
from search_terms import classify
from search_terms_routes import enrich_words, fresh_evidence
from xiyou_rank_history import rank_records, snapshot_path, trend
from v5_workspace import render_ads_review

router = APIRouter()
HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
MARKS = "CREATE TABLE IF NOT EXISTS workbench_term_reviews(store TEXT,term TEXT,PRIMARY KEY(store,term)) WITHOUT ROWID"


def period(start, end):
    earliest, today, closed = annual.calendar_window()
    if start is None and end is None:
        last = min(closed or today - timedelta(days=1), today - timedelta(days=1))
        return max(earliest, last - timedelta(days=29)), last
    if not start or not end or start > end or (end - start).days >= 365 or end > today:
        raise HTTPException(422, "请选择最多 365 天且不晚于美西今天的区间")
    return start, end


def classified_terms(rows, store, end, rules):
    words = {r["word"] for r in rows}
    evidence = fresh_evidence(store, [{"keyword": w} for w in words])
    result = []
    for row in rows:
        if any(row[k] is None for k in ("clicks","cost","sales")):
            result.append({**row, "rule": "UNKNOWN", "aba_review_pending": False})
            continue
        child = row["owners"][0] if len(row["owners"]) == 1 and not row["outside"] else None
        source = {"ad_orders":row["orders"],"ad_units":row["units"],"clicks":row["clicks"],"keyword":row["word"],
                  "spend":int(Decimal(str(row["cost"]))*annual.SCALE), "ad_sales":int(Decimal(str(row["sales"]))*annual.SCALE),
                  "target_asin":child}
        weekly = cached_aba(evidence.get(row["word"]),end)
        checked = classify(source,weekly,rules)
        result.append({**row,"rule":checked["rule_category"],"aba_review_pending":checked["aba_review_pending"]})
    return result, evidence


def review_keys():
    path = profile_path()
    if not path or not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workbench_term_reviews'").fetchone():
            return []
        return [r[0] for r in db.execute("SELECT term FROM workbench_term_reviews WHERE store=?", (STORE_ID,))]


@router.get("/workbench/products", response_class=HTMLResponse)
def directory(start_date: date | None = None, end_date: date | None = None):
    first, last = period(start_date, end_date)
    earliest, today, closed = annual.calendar_window()
    status, matrix = scoped_matrix(STORE_ID, None, None)
    version = annual.source(STORE_ID, getattr(matrix, "lingxing_sid", None))
    catalog = {"families": [], "products": [], "images": []}
    core, terms, campaigns, marks = {}, [], [], []
    heat, ranks = {}, {}
    complete = False
    coverage = "年度数据尚未发布"
    if status == "ready" and version:
        bundle = annual.metadata(version)
        catalog = bundle["catalog"]
        core = {child.child_asin: child.rank_keywords for parent in matrix.parents for child in parent.children}
        marks = review_keys()
        observed_day = min(last, closed)
        date_key, baseline = str(observed_day), str(observed_day - timedelta(days=7))
        for asin, records in rank_records(snapshot_path(),core,date_key,baseline).items():
            for word in core[asin]:
                values = trend(records, word, date_key, baseline)
                natural, ad = values["organic"]["rank"], values["advertising"]["rank"]
                if natural is not None or ad is not None:
                    ranks[asin+"|"+word] = {"organic":natural,"ad":ad,"day":date_key}
        start = date.fromisoformat(bundle["scope"]["range_start"])
        if start <= first <= closed and last <= today and (last <= closed or last == today == closed + timedelta(days=1)):
            effective = min(closed, last)
            complete = True
            terms, campaigns = annual.catalog_period(version, str(first), str(effective))
            rules = current_rules(STORE_ID, matrix.category_return_rates).values.search_term_rules.classifier()
            terms, saved_weeks = classified_terms(terms, STORE_ID, effective, rules)
            for word, entry in saved_weeks.items():
                info = cached_aba(entry,effective)
                if info:
                    heat[word] = {"aba":info["aba_rank"], "volume":info["weekly_search_volume"], "cache_hit":True,
                                  "week":f'{info["aba_week_start"]} 至 {info["aba_week_end"]}'}
            coverage = f"推广商品与搜索词按日关联，数据截至 {effective}。品牌归属及日预算参考 {bundle['settings_as_of'][:10]} 的设置快照。"
            if last > effective:
                coverage += " 当日广告尚未闭合。"
        else:
            coverage = "所选区间暂无完整广告报表。"
    data = {"mode": "live", "period": f"{first} 至 {last}", "start": str(first), "end": str(last),
            "earliest": str(earliest), "today": str(today), "closed": str(closed) if closed else None,
            "coverage": coverage, "complete": complete, "terms": terms, "campaigns": campaigns,
            "heat": heat, "ranks": ranks, "core": core, "marks": marks}
    page = render_ads_review({"productCatalog": catalog, "reviewData": data}, parent_categories(profile_path(), STORE_ID))
    # The review copy works offline. Only the live directory loads the same-origin
    # operations script and calls the authenticated API.
    page = page.replace("script-src 'unsafe-inline';", "script-src 'self' 'unsafe-inline'; connect-src 'self';", 1)
    pos = page.index("<script>", page.index('<script id="reviewData"'))
    page = page[:pos] + '<script src="/v5-shell.js"></script><script src="/product-operations.js"></script>\n' + page[pos:]
    return HTMLResponse(page, headers=HEADERS)


class TermAction(BaseModel):
    term: str = Field(pattern=r"^[0-9a-f]{64}$")
    start_date: date
    end_date: date


class TermMark(TermAction):
    reviewed: bool


def find_word(body):
    first, last = period(body.start_date, body.end_date)
    version = annual.source()
    word = annual.term_word(version, body.term, str(first), str(last)) if version else None
    if word is None:
        raise HTTPException(404, "当前商品区间找不到该搜索词")
    return word


@router.post("/api/v1/products/term-heat")
def heat(body: TermAction, request: Request):
    require_same_origin(request)
    word = find_word(body)
    from mcp_check import CheckError
    try:
        values, _ = enrich_words(STORE_ID, [word])
    except (CheckError, TimeoutError, OSError):
        raise HTTPException(503, "西柚暂时无法返回，请重试") from None
    item = values.get(word, {})
    if item.get("status") != "OK":
        raise HTTPException(503, "西柚查询暂不可用，请稍后重试")
    item_data = item.get("data") or {}
    result = cached_aba(item_data, body.end_date)
    if not result or all(result[k] is None for k in ("aba_rank","weekly_search_volume")):
        return {"status": "empty", "week": item_data.get("aba_week_end"), "cache_hit": bool(item.get("cache_hit"))}
    return {"status": "ready", "aba": result["aba_rank"], "volume": result["weekly_search_volume"],
            "week": f'{result["aba_week_start"]} 至 {result["aba_week_end"]}', "cache_hit": bool(item.get("cache_hit"))}


@router.post("/api/v1/products/term-review")
def review(body: TermMark, request: Request):
    require_same_origin(request)
    find_word(body)
    path = profile_path()
    if not path:
        raise HTTPException(503, "运营档案存储暂不可用")
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute(MARKS)
        if body.reviewed:
            db.execute("INSERT OR IGNORE INTO workbench_term_reviews VALUES(?,?)", (STORE_ID, body.term))
        else:
            db.execute("DELETE FROM workbench_term_reviews WHERE store=? AND term=?", (STORE_ID, body.term))
    return {"status": "saved", "reviewed": body.reviewed}

