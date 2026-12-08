"""Serve the original V5 workspace with the authenticated data adapter."""
from datetime import datetime, timezone
from hashlib import sha256
import json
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


@router.get("/workbench", response_class=HTMLResponse)
def workbench():
    from annual_workbench import calendar_window
    first, today, closed = calendar_window()
    page = PROTOTYPE.read_text(encoding="utf-8")
    page = page.replace('<html lang="zh-CN">',
                        f'<html lang="zh-CN" data-pilot-live data-server-time="{datetime.now(timezone.utc).isoformat()}" data-pilot-start="{first}" data-pilot-today="{today}" data-pilot-closed="{closed or ''}">', 1)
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
    for original, live in live_labels.items():
        page = page.replace(original, live)
    start = page.index('<button data-subtab="searchterms"')
    end = page.index('</button>', page.index('<button data-subtab="campaigns"', start)) + len('</button>')
    page = page[:start] + '<button data-subtab="products" class="ads-subtab-btn px-3.5 py-1.5 text-xs text-slate-600">商品列表</button><span hidden id="subTabStBadge"></span>' + page[end:]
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
    page = page.replace('</body>', '<script src="/v5-shell.js"></script><script src="/v5-workbench.js"></script>\n</body>', 1)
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
