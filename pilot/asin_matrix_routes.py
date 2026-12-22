"""Read published evidence for the private ASIN matrix and child detail."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import os
import re
from pathlib import Path
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path as PathParam, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from asin_matrix import CATEGORY_CODES, Matrix, category_code, settlement_display_enabled
from asin_profiles import (CategoryChange, ProfilePatch, family_reserve, load_profiles, parent_categories,
                           profile_path, profile_view, save_categories, save_profile)
from assemble_reconciliation import PACIFIC
from business_rules import RulesConflict, below_margin, current_rules, dos_alert
from v6_context import enabled as pg_enabled
from v6_metrics import InvalidEvidence
from listing_images import listing_images
from operating_report_store import PublishedMatrix, matrix_for_window, published_matrix
from rank_keyword_candidates import candidates_for
from reconcile_30d import parse_day
from search_terms_routes import fresh_evidence, reject_cross_site
from warehouse import WarehouseUnavailable
from xiyou_rank_history import latest_rank_records, refresh_configured, refresh_daily, reports, snapshot_path

ENV_FILE = "RUIYI_ASIN_MATRIX_FILE"
MAX_BYTES = 1024 * 1024
PAGE = Path(__file__).resolve().parent / "static" / "asin-matrix.html"
router = APIRouter()
ChildAsin = Annotated[str, PathParam(pattern=r"^[A-Za-z0-9]{10}$")]


def matrix_response(status, *, status_code=200, **values):
    return JSONResponse({"status": status, **values}, status_code=status_code, headers={"Cache-Control": "no-store"})


def require_same_origin(request):
    reject_cross_site(request)
    base = str(request.base_url).rstrip("/")
    if request.headers.get("origin", base) != base:
        raise HTTPException(403, "请在试点页面执行此操作")


@router.get("/asin-matrix")
def page():
    if pg_enabled():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/workbench?view=asin-matrix", status_code=303)
    return FileResponse(PAGE)


def load_source_matrix():
    if pg_enabled():
        from v6_profiles import catalog
        return catalog()
    try:
        if (matrix := published_matrix(os.environ)) is not None:
            return "ready", matrix
    except WarehouseUnavailable:
        return "data_unavailable", None
    path = os.environ.get(ENV_FILE)
    if not path:
        return "pending_configuration", None
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("矩阵摘要超出限制")
        matrix = Matrix.model_validate_json(raw)
    except FileNotFoundError:
        return "awaiting_data", None
    except (OSError, ValueError):
        return "data_unavailable", None
    return "ready", matrix


def load_matrix():
    status, matrix = load_source_matrix()
    if pg_enabled():
        return status, matrix
    if matrix is not None:
        manual = parent_categories(profile_path(), matrix.store_id)
        if manual:
            matrix = matrix.model_copy(update={"parents": [
                parent.model_copy(update={"category": manual[parent.parent_asin]}) if parent.parent_asin in manual else parent
                for parent in matrix.parents]})
    return status, matrix


@router.patch("/api/v1/ads/parent-categories")
def edit_categories(body: CategoryChange, request: Request, store_id: str, release_id: int | None = None):
    require_same_origin(request)
    if pg_enabled():
        from v6_profiles import actor
        try:
            revisions = save_categories(None, store_id, body, actor=actor(request),release_id=release_id)
        except InvalidEvidence as exc:
            if str(exc) == "product_not_in_release":
                raise HTTPException(422, "所选父 ASIN 超出当前店铺发布范围") from None
            return matrix_response("data_unavailable", status_code=409)
        return matrix_response("saved", parent_asins=list(dict.fromkeys(body.parent_asins)),
                               category=body.category, revisions=revisions)
    status, matrix = scoped_matrix(store_id, None, None)
    if status != "ready":
        return matrix_response(status, status_code=409)
    allowed = {parent.parent_asin for parent in matrix.parents}
    if not set(body.parent_asins) <= allowed:
        raise HTTPException(422, "所选父 ASIN 超出当前店铺试点范围")
    path = profile_path()
    if path is None:
        raise HTTPException(503, "父体档案存储尚未配置")
    save_categories(path, matrix.store_id, body)
    return matrix_response("saved", parent_asins=list(dict.fromkeys(body.parent_asins)), category=body.category)


def scoped_matrix(store_id, start_date, end_date, *, current_risk=False, child_asin=None, release_id=None):
    if (start_date is None) != (end_date is None):
        raise ValueError("开始和结束日期需同时提供")
    requested = None if start_date is None else (parse_day(start_date, "开始日期"), parse_day(end_date, "结束日期"))
    if requested and requested[0] > requested[1]:
        raise ValueError("开始日期须早于或等于结束日期")
    if pg_enabled():
        from v6_profiles import catalog
        return catalog(store_id, requested, child_asin=child_asin, release_id=release_id)
    status, matrix = load_matrix()
    if matrix is None:
        return status, None
    if store_id is not None and store_id.strip().upper() != matrix.store_id.upper():
        return "store_unavailable", None
    window = matrix.sales_start_date, matrix.sales_end_date
    if requested is not None and (requested != window or getattr(matrix, "_inventory_history", None)):
        selected = matrix_for_window(matrix, *requested, current_risk=current_risk) if isinstance(matrix, PublishedMatrix) else None
        if selected is None:
            return "range_unavailable", matrix
        matrix = selected
    overrides = {asin: profile.rank_keywords for asin, profile in load_profiles(profile_path(), matrix.store_id).items()
                 if profile.rank_keywords is not None}
    if overrides:
        parents = []
        for parent in matrix.parents:
            children = [child.model_copy(update={"rank_keywords": overrides[child.child_asin]})
                        if child.child_asin in overrides else child for child in parent.children]
            parents.append(parent.model_copy(update={"children":children}))
        matrix = matrix.model_copy(update={"parents":parents})
    return "ready", matrix


def available_window(matrix):
    return {"sales_start_date": str(matrix.sales_start_date), "sales_end_date": str(matrix.sales_end_date)} if matrix else {}


def selected_family(matrix, child_asin):
    asin = child_asin.upper()
    if asin in getattr(matrix, "_mixed", {}):
        combined = matrix._mixed[asin]
        return combined, combined.children[0]
    for parent in matrix.parents:
        for child in parent.children:
            if child.child_asin == asin:
                return parent, child
    return None, None


def child_view(child, parent, saved, rules):
    rate = rules.category_return_rates.model_dump().get(category_code(parent.category))
    settings = profile_view(child, saved, rate, rules.profit_targets.mature_target_acos)
    breakdown = child.settlement_breakdown
    income = breakdown.gross_profit_income if breakdown else None
    inactive = child.inventory_detail is not None and child.inventory_detail.listing_active is False
    supply = "normal" if inactive or child.dos_state == "no_sales" else dos_alert(child.dos_days, rules.inventory_dos_alerts)
    return {**settings, "dos_alert": supply,
            "below_profit_floor": below_margin(child.settlement_gross_profit, income, rules.profit_targets.min_margin)}


def family_view(parent, profiles, rules):
    settings = {child.child_asin: child_view(child, parent, profiles.get(child.child_asin), rules) for child in parent.children}
    incomes = [child.settlement_breakdown.gross_profit_income if child.settlement_breakdown else None
               for child in parent.children]
    income = None if None in incomes else sum(map(Decimal, incomes))
    targets = {item["over_target_acos"] for item in settings.values()}
    alerts = {item["dos_alert"] for item in settings.values()}
    supply = next((value for value in ("critical", "warning") if value in alerts), None)
    if supply is None and alerts == {"normal"}:
        supply = "normal"
    summary = {
        **family_reserve(settings.values()), "dos_alert": supply,
        "over_target_acos": True if True in targets else False if targets == {False} else None,
        "below_profit_floor": below_margin(parent.settlement_gross_profit, income, rules.profit_targets.min_margin),
    }
    return settings, summary


def show_alert(family, alert_filter):
    return {"ALL": True, "LOW_STOCK": family["dos_alert"] in {"critical", "warning"},
            "OVER_ACOS": family["over_target_acos"] is True,
            "LOW_MARGIN": family["below_profit_floor"] is True}[alert_filter]


@router.get("/api/v1/ads/parent-matrix")
def parent_matrix(store_id: str | None = None, start_date: str | None = None, end_date: str | None = None,
                  category: str | None = Query(default=None, max_length=80), search: str = Query(default="", max_length=80),
                  sort_by: Literal["dos_asc", "profit_desc", "spend_desc", "acos_desc", "sales_desc",
                                   "tacos_desc", "roas_desc", "count_desc"] = "dos_asc",
                  alert_filter: Literal["ALL", "LOW_STOCK", "OVER_ACOS", "LOW_MARGIN"] = "ALL",
                  stage: Literal["ALL", "NEW", "GROWTH", "MATURE", "CLEARANCE"] = "ALL",
                  metric_mode: Literal["orders", "units"] = "orders", release_id: int | None = None,
                  page: Annotated[int | None, Query(ge=1)] = None,
                  page_size: Annotated[int, Query(ge=1,le=100)] = 25, export: Literal["csv"] | None = None,
                  view: Literal["parent","child"] = "parent", summary_only: bool = False,
                  family_key: Annotated[str | None, Query(pattern=r"^(parent|unassigned):[A-Z0-9]{10}$")] = None,
                  unassigned: bool = False, has_spend: bool = False,
                  sales_min: Decimal | None = None, sales_max: Decimal | None = None,
                  spend_min: Decimal | None = None, spend_max: Decimal | None = None,
                  acos_min: Decimal | None = None, acos_max: Decimal | None = None,
                  tacos_min: Decimal | None = None, tacos_max: Decimal | None = None,
                  roas_min: Decimal | None = None, roas_max: Decimal | None = None,
                  ad_orders_max: Annotated[int | None, Query(ge=0)] = None, first_family: bool = False):
    postgres = pg_enabled()
    limits = {}
    for name, low, high in (("sales",sales_min,sales_max),("spend",spend_min,spend_max),
                            ("acos",acos_min,acos_max),("tacos",tacos_min,tacos_max),("roas",roas_min,roas_max)):
        if (any(n is not None and (not Decimal(n).is_finite() or not 0 <= n <= 10**18)
                for n in (low,high)) or low is not None and high is not None and low > high):
            raise HTTPException(422, "请检查数值范围和上下限。")
        if low is not None:
            limits[name+"_min"] = low
        if high is not None:
            limits[name+"_max"] = high
    if has_spend:
        limits["has_spend"] = True
    if ad_orders_max is not None:
        limits["ad_orders_max"] = ad_orders_max
    if not postgres and (view!="parent" or summary_only or first_family or family_key or limits or unassigned or
                         sort_by not in ("dos_asc","profit_desc","spend_desc","acos_desc")):
        raise HTTPException(422, "该筛选仅适用于 PostgreSQL 经营版本。")
    if family_key and (view!="parent" or (unassigned and family_key.startswith("parent:"))):
        raise HTTPException(422, "请核对商品和父体范围。")
    if export and (not postgres or page is not None):
        raise HTTPException(422,"请选择完整的已核版本导出。")
    paged = postgres and page is not None
    fast = paged and stage=="ALL" and alert_filter=="ALL"
    summary_only = bool(summary_only and view=="parent" and fast and not family_key)
    if postgres:
        from v6_profiles import matrix_page
        if (start_date is None) != (end_date is None):
            raise ValueError("开始和结束日期需同时提供")
        start = parse_day(start_date,"开始日期") if start_date is not None else None
        end = parse_day(end_date,"结束日期") if end_date is not None else None
        if start is not None and start>end:
            raise ValueError("开始日期须早于或等于结束日期")
        matrix,total = matrix_page(store_id,start,end,release_id,CATEGORY_CODES.get(category,category),
                                  search,sort_by,page if fast else None,page_size,with_rules=not summary_only,
                                  view=view, summary_only=summary_only, family_key=family_key,
                                  unassigned=unassigned, limits=limits, first_family=first_family and summary_only)
        status = "ready"
    else:
        status, matrix = scoped_matrix(store_id, start_date, end_date, release_id=release_id)
    if status != "ready":
        return matrix_response(status, parents=[], **available_window(matrix))
    window = matrix.sales_start_date, matrix.sales_end_date
    if postgres:
        # Search is evaluated across all selected days in PostgreSQL. Filtering
        # again by the most recent display title would drop renamed products.
        parents = matrix.parents if stage=="ALL" else [
            row for row in matrix.parents if any(child.lifecycle_stage==stage for child in row.children)]
    else:
        term = search.strip().upper()
        parents = [row for row in matrix.parents if (category in (None, "", "ALL", row.category, category_code(row.category)))
                   and (stage == "ALL" or any(child.lifecycle_stage == stage for child in row.children))
                   and (not term or term in (row.parent_asin or "") or any(
                       term in child.child_asin or term in (getattr(child, "title", None) or "").upper()
                       or any(term in sku.upper() for sku in getattr(child, "seller_skus", ()))
                       for child in row.children))]
        def sort_key(row):
            ads = row.advertising
            attributed_sales = Decimal(ads.ad_sales) if ads and ads.ad_sales is not None else 0
            acos = Decimal(ads.spend) / attributed_sales if attributed_sales > 0 and ads.spend is not None else None
            value = {"dos_asc": row.dos_days, "profit_desc": row.settlement_gross_profit,
                     "spend_desc": ads.spend if ads else None, "acos_desc": acos}[sort_by]
            factor = 1 if sort_by == "dos_asc" else -1
            return value is None, factor * Decimal(value or 0), row.parent_asin or row.group_key
        parents.sort(key=sort_key)
    data = matrix.model_copy(update={"parents": parents}).model_dump(mode="json", exclude={
        "purpose": True, "category_return_rates": True,
        "parents": {"__all__": {"children": {"__all__": {"rank_keywords", "settlement_breakdown"}}}}
    })
    saved = matrix._saved if postgres else load_profiles(profile_path(), matrix.store_id)
    rules = matrix._rule_values if postgres else current_rules(matrix.store_id, matrix.category_return_rates).values
    thumbnails = None if postgres else listing_images(os.environ, matrix.store_id)
    if postgres:
        data.update(view=view, summary_only=summary_only)
    for source, parent in zip(parents, data["parents"]):
        if summary_only and not source.children:
            continue
        settings, summary = family_view(source, saved, rules)
        parent.update(summary)
        for child in parent["children"]:
            child.update(settings[child["child_asin"]])
            if thumbnails is not None:
                child["thumbnail_url"] = thumbnails.get(child["child_asin"])
        parent["thumbnail_url"] = next((child["thumbnail_url"] for child in parent["children"]
                                        if child["thumbnail_url"] and (child["inventory_detail"] or {}).get("listing_active") is not False),
                                       next((child["thumbnail_url"] for child in parent["children"] if child["thumbnail_url"]), None))
    data["settlement_available"] = settlement_display_enabled() and matrix.settlement is not None
    if alert_filter != "ALL":
        data["parents"] = [family for family in data["parents"] if show_alert(family, alert_filter)]
    rolling = getattr(matrix,"_rolling_day",None) if postgres else None
    if export:
        return _matrix_export(data,matrix.store_id,matrix.release_id,*window,rolling=rolling)
    if paged:
        if not fast:
            total = len(data["parents"])
            data["parents"] = data["parents"][(page-1)*page_size:page*page_size]
        data.update(page=page,page_size=page_size,total=total)
    today = rolling or datetime.now(PACIFIC).date()
    days = (today - timedelta(days=offset) for offset in ((2,1,0) if rolling else (3,2,1)))
    provisional = [str(day) for day in days if window[0] <= day <= window[1]] if matrix.advertising_basis else []
    if postgres:
        import v6_focus
        if v6_focus.active():
            data["focus_active"]=True
    return matrix_response("ready", **data, metric_mode=metric_mode, advertising_provisional_dates=provisional)


def _matrix_export(data, store, release_id, first, last, *, rolling=None):
    import csv
    from io import StringIO
    from fastapi import Response
    from v6_overview_routes import _safe_cell
    from v6_metrics import report_rate

    out = StringIO(newline="")
    writer = csv.writer(out)
    # Keep publication-relative dates even after the PC and server roll over.
    # A moving child may be absent from a particular parent on the intraday date.
    recent=[str(rolling-timedelta(days=i)) for i in (0,1,2)] if rolling else []
    notes=["本行盘中暂定日（美西）","本行可回补的已结束日（美西）"] if recent else []
    writer.writerow(["店铺","版本","开始美西日","截止美西日","币种","父 ASIN","子 ASIN","卖家 SKU",
                     "商品","销售额","广告花费","广告销售额","ACOS%","TACOS%","ROAS",
                     "ACOS 来源","TACOS 来源","ROAS 来源","父体 ACOS%","接收时刻",
                     "归属键","本行计入日期（美西）","计入天数","查询天数","归属说明",*notes])
    for parent in data["parents"]:
        for child in parent["children"]:
            ad = child["advertising"]
            spans = child["assignment_history"]
            flat = data.get("view")=="child"
            if not flat and any(span["parent_asin"]!=parent["parent_asin"] for span in spans):
                raise InvalidEvidence("matrix_export_assignment_mismatch")
            days = " | ".join(span["start_date"] if span["start_date"]==span["end_date"] else
                              span["start_date"]+" 至 "+span["end_date"] for span in spans)
            observed, expected = ad["observed_days"], ad["expected_days"]
            assignment = "父体待核" if parent["parent_asin"] is None else "按当日父体"
            if flat and len(child["parent_asins"])>1:
                assignment = "按子体合计，跨父体 " + " | ".join(
                    f"{span['start_date']} 至 {span['end_date']} {span['parent_asin'] or '父体待核'}"
                    for span in spans)
            if observed != expected:
                assignment += "，仅计所列日期"
            fields = [store,release_id,first,last,"USD",parent["parent_asin"],child["child_asin"],
                      " | ".join(child["seller_skus"]),child["title"],ad["total_sales"],ad["spend"],ad["ad_sales"],
                      report_rate(ad["acos_pct"]),report_rate(ad["tacos_pct"]),report_rate(ad["roas"]),
                      *(ad["ratio_sources"][k] for k in ("acos","tacos","roas")),
                      None if flat else report_rate(parent["advertising"]["acos_pct"]),child["captured_at"],
                      parent["group_key"],days,observed,expected,assignment]
            if recent:
                def included(day):
                    return str(first)<=day<=str(last) and any(
                        str(span["start_date"])<=day<=str(span["end_date"]) for span in spans)
                fields.extend([recent[0] if included(recent[0]) else "",
                               " | ".join(d for d in reversed(recent[1:]) if included(d))])
            writer.writerow([_safe_cell(value) for value in fields])
    return Response(out.getvalue().encode("utf-8-sig"),media_type="text/csv",
                    headers={"Content-Disposition":f'attachment; filename="asin-matrix-{release_id}.csv"',
                             "Cache-Control":"no-store"})


def cached_aba(entry, end_date):
    if not entry or not entry["returned"] or not entry["aba_week_start"] or not entry["aba_week_end"]:
        return None
    try:
        if not date.fromisoformat(entry["aba_week_start"]) <= date.fromisoformat(entry["aba_week_end"]) <= end_date:
            return None
    except ValueError:
        return None
    return {key: entry[key] for key in ("aba_rank", "aba_week_start", "aba_week_end", "weekly_search_volume")}


def rank_day(matrix):
    overview = getattr(matrix, "published_overview", None)
    return overview.available_end_date if overview is not None else matrix.sales_end_date


def child_rank_view(matrix, child, words, end=None):
    result = top_ranks(matrix.store_id, child.child_asin, words, end or rank_day(matrix))
    if child.inventory_detail is not None and child.inventory_detail.listing_active is False:
        result.update(refresh_available=False, listing_inactive=True)
    return result


def top_ranks(store_id, asin, words, end_date):
    if pg_enabled():
        return {"status": "awaiting_snapshots" if words else "keywords_pending",
                "items": [], "refresh_available": False}
    if not words:
        return {"status": "keywords_pending", "items": [], "refresh_available": False}
    path = snapshot_path()
    try:
        trends = reports(path, asin, words, end_date)
        latest = latest_rank_records(path, asin, words, datetime.now(PACIFIC).date() - timedelta(days=1))
        recorded = any(series["rank"] is not None or series["baseline_rank"] is not None
                       for by_kind in trends.values() for series in by_kind.values())
        status = "ready" if recorded else "awaiting_snapshots"
    except (OSError, sqlite3.Error):
        status = "history_unavailable"
        trends = reports(None, asin, words, end_date)
        latest = {}
    cached_terms = fresh_evidence(store_id, [{"keyword": word} for word in words])
    items = [{"keyword": word, **trends[word], "latest": latest.get(word.lower(), {}), "aba": cached_aba(cached_terms.get(word), end_date)} for word in words]
    available = status != "history_unavailable" and end_date < datetime.now(PACIFIC).date() and refresh_configured()
    return {"status": status, "items": items, "refresh_available": available}


@router.get("/api/v1/asins/{child_asin}/detail")
def child_detail(child_asin: ChildAsin,
                 store_id: str | None = None, start_date: str | None = None, end_date: str | None = None,
                 release_id: int | None = None):
    status, matrix = scoped_matrix(store_id, start_date, end_date, child_asin=child_asin,release_id=release_id)
    if status != "ready":
        return matrix_response(status, **available_window(matrix))
    parent, child = selected_family(matrix, child_asin)
    if child is None:
        return matrix_response("asin_unavailable")
    path = profile_path()
    settings = (matrix._saved if pg_enabled() else load_profiles(path, matrix.store_id)).get(child.child_asin)
    rules = current_rules(matrix.store_id, matrix.category_return_rates).values
    profile = child.model_dump(mode="json", exclude={"rank_keywords", "advertising", "settlement_breakdown"})
    profile.update(parent_asin=parent.parent_asin, category=parent.category, rank_keywords=child.rank_keywords)
    profile.update(child_view(child, parent, settings, rules))
    context = matrix.model_dump(mode="json", exclude={"purpose", "parents", "category_return_rates"})
    advertising = child.advertising.model_dump(mode="json") if child.advertising else None
    breakdown = child.settlement_breakdown.model_dump(mode="json") if child.settlement_breakdown else None
    rank_end = matrix.sales_end_date if end_date is not None else rank_day(matrix)
    return matrix_response("ready", **context, profile=profile, profile_editable=pg_enabled() or path is not None,
                           advertising=advertising,
                           profit_waterfall=breakdown,
                           settlement_available=settlement_display_enabled() and matrix.settlement is not None,
                           keyword_candidates=None if pg_enabled() else candidates_for(path, matrix, child.child_asin, rank_end),
                           xiyou_top5_ranks=child_rank_view(matrix, child, child.rank_keywords, rank_end))


@router.patch("/api/v1/asins/{child_asin}/profile")
def edit_profile(child_asin: ChildAsin, changes: ProfilePatch, request: Request, store_id: str,
                 start_date: str | None = None, end_date: str | None = None, release_id: int | None = None):
    require_same_origin(request)
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "请提交 JSON 格式的单品档案")
    status, matrix = scoped_matrix(store_id, start_date, end_date, child_asin=child_asin,release_id=release_id)
    if status != "ready":
        return matrix_response(status, status_code=409, **available_window(matrix))
    parent, child = selected_family(matrix, child_asin)
    if child is None:
        return matrix_response("asin_unavailable", status_code=404)
    path = profile_path()
    revision_data = {}
    publication = {}
    if pg_enabled():
        from v6_profiles import actor
        version = request.headers.get("if-match")
        if version is not None and not re.fullmatch(r'"[0-9]{1,18}"', version):
            raise HTTPException(400, "单品档案版本格式无效")
        try:
            updated, revision = save_profile(None, matrix.store_id, child.child_asin, changes,
                                             actor=actor(request), release_id=matrix.release_id,
                                             expected=int(version[1:-1]) if version else None)
        except RulesConflict:
            return matrix_response("version_conflict", status_code=412)
        except InvalidEvidence:
            return matrix_response("data_unavailable", status_code=409)
        profiles = {**matrix._saved, child.child_asin: updated}
        revision_data = {"profile_revision": revision, "keywords_configured": updated.rank_keywords is not None,
                         "rank_keyword_count": len(updated.rank_keywords or []),
                         "child_asin": child.child_asin}
        publication = {"store_id": matrix.store_id, "release_id": matrix.release_id}
    else:
        if path is None:
            return matrix_response("profile_storage_pending", status_code=503)
        save_profile(path, matrix.store_id, child.child_asin, changes)
        profiles = load_profiles(path, matrix.store_id)
    rules = current_rules(matrix.store_id, matrix.category_return_rates).values
    settings, summary = family_view(parent, profiles, rules)
    words = profiles[child.child_asin].rank_keywords
    words = child.rank_keywords if words is None else words
    rank_update = {}
    if "rank_keywords" in changes.model_fields_set:
        rank_update["xiyou_top5_ranks"] = child_rank_view(matrix, child, words, matrix.sales_end_date if end_date else None)
    return matrix_response("saved", profile={**settings[child.child_asin], **revision_data, "rank_keywords": words},
                           parent=summary,
                           **publication, **rank_update)


@router.post("/api/v1/asins/{child_asin}/refresh-ranks")
def refresh_child_ranks(child_asin: ChildAsin, request: Request, store_id: str,
                        start_date: str | None = None, end_date: str | None = None):
    require_same_origin(request)
    if pg_enabled():
        return matrix_response("awaiting_snapshots", status_code=409, refresh_available=False)
    status, matrix = scoped_matrix(store_id, start_date, end_date)
    if status != "ready":
        return matrix_response(status, status_code=409, **available_window(matrix))
    _, child = selected_family(matrix, child_asin)
    if child is None:
        return matrix_response("asin_unavailable", status_code=404)
    if child.inventory_detail is not None and child.inventory_detail.listing_active is False:
        return matrix_response("listing_inactive", status_code=409)
    end = matrix.sales_end_date if end_date is not None else rank_day(matrix)
    if not child.rank_keywords or end >= datetime.now(PACIFIC).date():
        return matrix_response("keywords_pending" if not child.rank_keywords else "range_unavailable", status_code=409)
    result = refresh_daily(child.child_asin, child.rank_keywords, end)
    ranks = child_rank_view(matrix, child, child.rank_keywords, end)
    status = result.pop("status")
    return matrix_response(status, **result, closed_day=end.isoformat(),
                           cache_hit=status == "OK" and result.get("live_calls") == 0, xiyou_top5_ranks=ranks)
