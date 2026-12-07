"""Serve the original V5 workspace with the authenticated data adapter."""
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse

from asin_matrix import category_code
from asin_profiles import parent_categories, profile_path
from gotonovo_demo import DEMO_START, DEMO_TODAY, PARENT_CATEGORIES, STORE_ID


ROOT = Path(__file__).resolve().parent
PROTOTYPE = ROOT.parent / "prototype" / "index.html"
SCRIPT = ROOT / "static" / "v5-workbench.js"
VENDOR = SCRIPT.with_name("v5-vendor")
ADS_REVIEW = ROOT / "docs" / "prototypes" / "ads-workbench.html"
ADS_REVIEW_DATA = Path("/var/lib/ruiyi-pilot/design-review/ads.json")
router = APIRouter()


@router.get("/workbench", response_class=HTMLResponse)
def workbench():
    page = PROTOTYPE.read_text(encoding="utf-8")
    page = page.replace('<html lang="zh-CN">',
                        f'<html lang="zh-CN" data-pilot-live data-pilot-start="{DEMO_START}" data-pilot-today="{DEMO_TODAY}">', 1)
    page = page.replace('</head>', '''<style>
      html:not([data-pilot-ready]) body { visibility: hidden; }
      html[data-pilot-empty-range] :is(#tab-overview, #tab-daily, #tab-adsdata) { display: none; }
    </style>\n</head>''', 1)
    page = page.replace('https://cdn.tailwindcss.com', '/v5-assets/tailwind-3.4.17.js', 1)
    page = page.replace('https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js', '/v5-assets/chart-4.4.1.js', 1)
    page = page.replace('</body>', '<script src="/v5-workbench.js"></script>\n</body>', 1)
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@router.get("/v5-workbench.js", include_in_schema=False)
def workbench_script():
    return FileResponse(SCRIPT, media_type="text/javascript", headers={"Cache-Control": "no-store"})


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


@router.get("/v5-assets/{asset}", include_in_schema=False)
def vendor_script(asset: Literal["tailwind-3.4.17.js", "chart-4.4.1.js"]):
    return FileResponse(VENDOR / asset, media_type="text/javascript",
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})
