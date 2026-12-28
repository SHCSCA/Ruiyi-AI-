"""Serve the original V5 workspace with the authenticated data adapter."""
from contextlib import nullcontext
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
import os
import re
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, HTMLResponse

from asin_matrix import category_code
from asin_profiles import parent_categories, profile_path
from gotonovo_demo import PARENT_CATEGORIES, STORE_ID


ROOT = Path(__file__).resolve().parent
PROTOTYPE = ROOT.parent / "prototype" / "index.html"
SCRIPT = ROOT / "static" / "v5-workbench.js"
VENDOR = SCRIPT.with_name("v5-vendor")
WORKBENCH_CSS = VENDOR / "workbench.css"
CSS_VERSION = sha256(WORKBENCH_CSS.read_bytes()).hexdigest()[:16]
ADS_REVIEW = ROOT / "docs" / "prototypes" / "ads-workbench.html"
ADS_REVIEW_DATA = Path("/var/lib/ruiyi-pilot/design-review/ads.json")
router = APIRouter()


def _boot_user(request):
    from pilot_auth import ROLE, USER_NAME
    principal = getattr(request.state, "principal", None)
    name = getattr(principal, "username", None)
    role = getattr(principal, "role", None)
    if isinstance(name, str) and USER_NAME.fullmatch(name) and isinstance(role, str) and role in ROLE:
        return {"user_id": name, "role": role}
    return None


def _boot_script(scope, user):
    # Script data is raw text to the HTML parser. JSON escapes preserve the
    # original content without permitting a closing tag or comment delimiter.
    data = json.dumps({"version": 1, "scope": scope, "user": user},
                      ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'<script type="application/json" id="pilotBootData">{data}</script>'


def _unavailable_version(status):
    return HTMLResponse(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>无法回看商品版本</title>'
        '<main style="margin:10vh auto;max-width:540px;font:15px/1.8 system-ui;color:#172b48">'
        '<h2>无法回看这个商品版本</h2><p>请核对版本号，或打开最新的试点数据。</p>'
        '<a href="/workbench">查看最新版本</a></main></html>',
        status_code=status,headers={"Cache-Control":"no-store"})


@router.get("/workbench", response_class=HTMLResponse)
def workbench(request: Request = None):
    import v6_context
    marker = ""
    boot = ""
    stamp = None
    fast = os.environ.get("RUIYI_V6_PC_FAST") == "1"
    if v6_context.enabled():
        from v6_store import connect
        from v6_metrics import PT, InvalidEvidence
        import v6_focus
        from v6_deployment import STORE
        from v6_read import snapshot
        user = _boot_user(request) if fast and request is not None else None
        selected = None
        query = request.query_params if request is not None and getattr(request,"scope",{}).get("query_string") else None
        if query and "release_id" in query and v6_focus.independent():
            pins = query.getlist("release_id")
            if (len(pins)!=1 or not re.fullmatch(r"[0-9]{10}",pins[0])
                    or not v6_focus.MIN_RELEASE<=int(pins[0])<=v6_focus.MAX_RELEASE):
                return _unavailable_version(422)
            selected = int(pins[0])
        with connect() as db, (snapshot(db) if user else nullcontext()):
            if selected is None:
                ctx = v6_context.current(db)
            else:
                try:
                    ctx = v6_context.current(db,release_id=selected)
                except InvalidEvidence as exc:
                    if str(exc) == "focus_release_unavailable":
                        return _unavailable_version(404)
                    raise
                if (ctx.get("release_id")!=selected or ctx.get("release_kind")!="focus"
                        or ctx.get("stage")!="preview" or ctx.get("store_id","").lower()!=STORE):
                    return _unavailable_version(409)
            first, today, closed = ctx["first"], datetime.now(PT).date(), ctx["closed_through"]
            stage, release = ctx["stage"], ctx["release_id"]
            marker = f' data-v6-pg data-v6-stage="{escape(str(stage))}" data-v6-release="{escape(str(release))}"'
            if selected is not None:
                marker += ' data-v6-pinned="1"'
            if (user and stage == "preview" and type(release) is int and 0 < release < 2**53
                    and isinstance(ctx.get("store_id"), str) and ctx["store_id"].lower() == STORE):
                from v6_data_routes import public, store_data
                scope = public(store_data(db, ctx))
                stamp, today = scope["server_time"], scope["today"]
                marker += f' data-v6-store="{escape(ctx["store_id"])}"'
                boot = _boot_script(scope, user)
    else:
        from annual_workbench import calendar_window
        first, today, closed = calendar_window()
    page = PROTOTYPE.read_text(encoding="utf-8")
    stamp = stamp or datetime.now(timezone.utc).isoformat()
    page = page.replace('<html lang="zh-CN">',
                        f'<html lang="zh-CN" data-pilot-live{marker} data-server-time="{stamp}" data-pilot-start="{first}" data-pilot-today="{today}" data-pilot-closed="{closed or ""}">', 1)
    page = page.replace('<button data-preset="custom"', '<button data-preset="annual" class="lx-seg-btn">近一年</button><button data-preset="custom"', 1)
    live_labels = {
        "领星 + 西柚双 MCP 融合版": "领星 OpenAPI + 西柚",
        "内部财务库存 (lingxing-mcp) × 外部词库坑位 (xydc-mcp)": "领星已发布报表 · 西柚词库与坑位快照",
        "支持双 MCP 路由拼接": "按问题匹配已接入的查询",
        "ABA / 月搜": "ABA / 周搜索量",
        "ABA 排名 / 月搜索量": "ABA 排名 / 周搜索量",
        "月搜索量与自然/广告坑位": "周搜索量与自然/广告坑位",
        "fmtQuantity(item.searchVol) + '/月'": "fmtQuantity(item.searchVol) + '/周'",
    }
    if marker:
        live_labels.update({
            "1. 广告后贡献利润拆解（领星财务与广告口径）": "销售与广告表现",
            "3. 单品经营参数覆盖（PATCH /api/v1/asins/{asin}/profile）": "单品经营参数",
            "2. 西柚核心词坑位监控 (Top 5 核心词)": "核心词排名 · 西柚",
            "坑位 / 调参": "单品详情",
            "刷新坑位 (24h缓存)": "刷新排名",
            '<button onclick="closeAsinDrawer()"': '<button aria-label="关闭单品详情" onclick="closeAsinDrawer()"',
            '<button onclick="toggleMcp(false)"': '<button aria-label="关闭经营问数" onclick="toggleMcp(false)"',
        })
    for original, live in live_labels.items():
        page = page.replace(original, live)
    start = page.index('<button data-subtab="searchterms"')
    end = page.index('</button>', page.index('<button data-subtab="campaigns"', start)) + len('</button>')
    directory = '' if marker else '<button data-subtab="products" class="ads-subtab-btn px-3.5 py-1.5 text-xs text-slate-600">商品列表</button>'
    page = page[:start] + directory + '<span hidden id="subTabStBadge"></span>' + page[end:]
    page = page.replace('</head>', '''<style>
      html:not([data-pilot-shell-ready]) body { visibility: hidden; }
      html:not([data-pilot-ready]) main > :not(#pilotBootStatus), html[data-pilot-ready] #pilotBootStatus,
      #ruleReserveRates[hidden], #ruleReserveRates [hidden] { display: none !important; }
      html[data-pilot-empty-range] :is(#tab-overview, #tab-daily, #tab-adsdata) { display: none; }
    </style>\n</head>''', 1)
    page = page.replace('<script src="https://cdn.tailwindcss.com"></script>',
                        f'<link rel="stylesheet" href="/v5-assets/workbench-{CSS_VERSION}.css">', 1)
    page = page.replace('<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>', '', 1)
    page = '\n'.join(line for line in page.split('\n') if 'href="https://fonts.googleapis.com' not in line)
    page = page.replace('<div id="pilotEmptyRange"', '<div id="pilotBootStatus" role="status" class="text-sm text-slate-600">正在读取店铺数据…</div><div id="pilotEmptyRange"', 1)
    scripts = ("v5-shell.js", "v5-workbench.js")
    if marker:
        from v6_pc_public_code import SCRIPTS, STYLES
        styles = ''.join(f'<link rel="stylesheet" href="/{name}">' for name in STYLES)
        page = page.replace('</head>', styles + '</head>', 1)
        scripts = SCRIPTS
    tags = ''.join(f'<script src="/{name}"></script>' for name in scripts)
    page = page.replace('</body>', tags + '\n</body>', 1)
    if marker:
        if fast:
            from v6_pc_assets import render
            page = render(page)
            if boot:
                # Start the exact first read during script transfer. The public
                # request scope and identity never become part of a cached asset.
                startup = (SCRIPT.parent / "v6" / "pc-startup.js").read_text("utf-8")
                marker = '<meta charset="UTF-8" />'
                page = page.replace(marker, marker + boot + "<script>" + startup + "</script>", 1)
    if marker:
        import v6_focus
        if v6_focus.active():
            config=json.dumps(v6_focus.public_config(ctx),ensure_ascii=True,separators=(",",":"))
            page=page.replace("<head>",'<head><script>window.RuiyiFocus='+config+';</script>',1)
    if request is not None and getattr(request.state, "csrf", None):
        from w3_web import protect_legacy
        page = protect_legacy(page, request.state.csrf)
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


def static_script(path, request):
    response = FileResponse(path, stat_result=path.stat(), media_type="text/javascript",
                            headers={"Cache-Control": "private, no-cache"})
    if response.headers["etag"] in request.headers.get("if-none-match", "").split(", "):
        return Response(status_code=304, headers={"ETag": response.headers["etag"], "Cache-Control": "private, no-cache"})
    return response


@router.get("/v5-workbench.js", include_in_schema=False)
def workbench_script(request: Request):
    return static_script(SCRIPT, request)


@router.get("/v5-shell.js", include_in_schema=False)
def shell_script(request: Request):
    return static_script(SCRIPT.with_name("v5-shell.js"), request)


@router.get("/product-operations.js", include_in_schema=False)
def product_operations_script(request: Request):
    return static_script(SCRIPT.with_name("product-operations.js"), request)


def render_ads_review(sample=None, categories=None):
    page = ADS_REVIEW.read_text(encoding="utf-8")
    if sample is not None:
        categories = {**PARENT_CATEGORIES, **(categories or {})}
        catalog = sample["productCatalog"]
        families = [{**family, "category": category_code(categories.get(family["id"], family.get("category")))}
                    for family in catalog["families"]]
        sample = {**sample, "productCatalog": {**catalog, "families": families}}
        for section in ("productCatalog", "reviewData"):
            marker = f'<script id="{section}" type="application/json">'
            start = page.index(marker) + len(marker)
            end = page.index("</script>", start)
            data = json.dumps(sample[section], ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            data = data.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
            page = page[:start] + data + page[end:]
    return page


@router.get("/workbench/review/ads", response_class=HTMLResponse, include_in_schema=False)
def ads_review():
    from v6_context import enabled
    if enabled():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/workbench?view=products", status_code=303)
    sample = json.loads(ADS_REVIEW_DATA.read_text(encoding="utf-8")) if ADS_REVIEW_DATA.is_file() else None
    page = render_ads_review(sample, parent_categories(profile_path(), STORE_ID) if sample else None)
    return HTMLResponse(page, headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/v5-assets/workbench-{version}.css", include_in_schema=False)
def workbench_styles(version: str):
    if version != CSS_VERSION:
        return Response(status_code=404)
    return FileResponse(WORKBENCH_CSS, media_type="text/css", headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/v5-assets/{asset}", include_in_schema=False)
def vendor_script(asset: Literal["tailwind-3.4.17.js", "chart-4.4.1.js"]):
    return FileResponse(VENDOR / asset, media_type="text/javascript",
                        headers={"Cache-Control": "private, max-age=31536000, immutable"})
