"""Serve the approved product directory and its authenticated operating actions."""
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
import json
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

import annual_workbench as annual
import v6_context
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


def _require_legacy_catalog():
    if v6_context.enabled():
        raise HTTPException(503, {"status": "ad_catalog_pending",
                                  "message": "V6 商品广告目录与搜索词时间轴尚未发布"})


def period(start, end, calendar=None):
    if calendar is None:
        _require_legacy_catalog()
    earliest, today, closed = calendar or annual.calendar_window()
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
    if v6_context.enabled():
        import v6_terms
        return v6_terms.runtime(v6_terms.review_keys)
    path = profile_path()
    if not path or not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workbench_term_reviews'").fetchone():
            return []
        return [r[0] for r in db.execute("SELECT term FROM workbench_term_reviews WHERE store=?", (STORE_ID,))]


def catalog_window(start_date, end_date):
    _require_legacy_catalog()
    version = annual.source()
    calendar = annual.published_calendar(version)
    first, last = period(start_date, end_date, calendar)
    earliest, today, closed = calendar
    bundle = annual.metadata(version) if version else None
    effective = min(last, closed) if closed else None
    complete = bool(bundle and effective and str(first) >= bundle["scope"]["range_start"] and first <= effective
                    and (last <= closed or last == today == closed + timedelta(days=1)))
    if complete:
        coverage = f"推广商品与搜索词按日关联，数据截至 {effective}。品牌归属及日预算参考 {bundle['settings_as_of'][:10]} 的设置快照。"
        if last > effective:
            coverage += " 当日广告尚未闭合。"
    else:
        coverage = "所选区间暂无完整广告报表。" if version else "年度数据尚未发布"
    window = {"period": f"{first} 至 {last}", "start": str(first), "end": str(last),
              "earliest": str(earliest), "today": str(today), "closed": str(closed) if closed else None,
              "coverage": coverage, "complete": complete, "revision": f"{version[1]}-{version[2]}-{version[3]}" if version else None}
    return version, window, effective


@lru_cache(maxsize=4)
def directory_template(version, categories):
    _require_legacy_catalog()
    catalog = annual.metadata(version)["catalog"] if version else {"families": [], "products": [], "images": []}
    page = render_ads_review({"productCatalog": catalog, "reviewData": {}}, dict(categories))
    # The review copy works offline. Only the live directory loads the same-origin
    # operations script and calls the authenticated API.
    page = page.replace("script-src 'unsafe-inline';", "script-src 'self' 'unsafe-inline'; connect-src 'self';", 1)
    pos = page.index("<script>", page.index('<script id="reviewData"'))
    page = page[:pos] + '<script src="/v5-shell.js"></script><script src="/product-operations.js"></script>\n' + page[pos:]
    marker = '<script id="reviewData" type="application/json">'
    offset = page.index(marker) + len(marker)
    return page[:offset], page[page.index("</script>", offset):]


@router.get("/workbench/products", response_class=HTMLResponse)
def directory(start_date: date | None = None, end_date: date | None = None, category: str | None = None,
              preset: str | None = None):
    if v6_context.enabled():
        from urllib.parse import urlencode
        from fastapi.responses import RedirectResponse
        args = {"view": "products", "start_date": start_date, "end_date": end_date,
                "category": category, "preset": preset}
        return RedirectResponse("/workbench?" + urlencode({k: v for k, v in args.items() if v}), status_code=303)
    version, window, _ = catalog_window(start_date, end_date)
    manual = parent_categories(profile_path(), STORE_ID)
    before, after = directory_template(version, tuple(sorted(manual.items())))
    data = {**window, "mode": "live", "deferred": True, "server_time": datetime.now(timezone.utc).isoformat(),
            "terms": [], "campaigns": [], "heat": {}, "ranks": {}, "core": {}, "marks": []}
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return HTMLResponse(before + payload + after, headers=HEADERS)


@router.get("/api/v1/products/counts")
def counts(start_date: date, end_date: date):
    version, window, effective = catalog_window(start_date, end_date)
    result = annual.directory_counts(version, window["start"], str(effective)) if window["complete"] else {}
    return {"counts": result, "complete": window["complete"], "revision": window["revision"]}


@router.get("/api/v1/products/{asin}/activity")
def product_activity(asin: str, start_date: date, end_date: date):
    version, window, effective = catalog_window(start_date, end_date)
    status, matrix = scoped_matrix(STORE_ID, None, None)
    if status != "ready" or not version or annual.source(matrix.store_id, getattr(matrix, "lingxing_sid", None)) != version:
        raise HTTPException(503, "商品数据暂不可用")
    catalog = annual.metadata(version)["catalog"]
    members = {p["id"] for p in catalog["products"] if asin in (p["id"], p["family"])}
    core = {c.child_asin: c.rank_keywords for p in matrix.parents for c in p.children if c.child_asin in members}
    if not members or members != core.keys():
        raise HTTPException(404, "当前试点中没有这个商品")
    terms, campaigns, heat, ranks = [], [], {}, {}
    if window["complete"]:
        raw, ads = annual.catalog_period(version, window["start"], str(effective))
        rows = [r for r in raw if not members.isdisjoint(r["owners"])]
        rules = current_rules(STORE_ID, matrix.category_return_rates).values.search_term_rules.classifier()
        terms, saved_weeks = classified_terms(rows, STORE_ID, effective, rules)
        for word, entry in saved_weeks.items():
            info = cached_aba(entry, effective)
            if info:
                heat[word] = {"aba": info["aba_rank"], "volume": info["weekly_search_volume"], "cache_hit": True,
                              "week": f'{info["aba_week_start"]} 至 {info["aba_week_end"]}'}
        campaigns = [c for c in ads if any(not members.isdisjoint(g["parts"]) or not members.isdisjoint(g["related"])
                                           for g in c["groups"])]
    if effective:
        day, baseline = str(effective), str(effective - timedelta(days=7))
        for child, records in rank_records(snapshot_path(), core, day, baseline).items():
            for word in core[child]:
                values = trend(records, word, day, baseline)
                natural, ad = values["organic"]["rank"], values["advertising"]["rank"]
                if natural is not None or ad is not None:
                    ranks[child + "|" + word] = {"organic": natural, "ad": ad, "day": day}
    marked = set(review_keys())
    return {**window, "terms": terms, "campaigns": campaigns, "core": core, "heat": heat, "ranks": ranks,
            "marks": [r["id"] for r in terms if r["id"] in marked]}


class TermAction(BaseModel):
    term: str = Field(pattern=r"^[0-9a-f]{64}$")
    start_date: date
    end_date: date


class TermMark(TermAction):
    reviewed: bool
    expected_revision: int | None = Field(default=None, ge=0, strict=True)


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
    if v6_context.enabled():
        import v6_terms
        actor = v6_terms.actor(request)
        if (body.end_date < body.start_date or (body.end_date - body.start_date).days >= 365
                or body.end_date > datetime.now(v6_terms.PT).date()):
            raise HTTPException(422, "请选择最多 365 天且不晚于美西今天的区间")
        expected = None if body.expected_revision is None else {body.term: body.expected_revision}
        try:
            revisions = v6_terms.runtime(v6_terms.change, "review", [body.term], body.reviewed, actor,
                                         first=body.start_date, last=body.end_date, expected=expected)
        except v6_terms.RevisionConflict:
            raise HTTPException(409, "搜索词审核状态已更新，请刷新后重试") from None
        except v6_terms.TermInput:
            raise HTTPException(404, "当前商品区间找不到该搜索词") from None
        return {"status": "saved", "reviewed": body.reviewed, "revision": revisions[body.term]}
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

