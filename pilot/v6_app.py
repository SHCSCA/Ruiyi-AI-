"""PG application assembly. The legacy report and sync routers remain unmounted."""
import asyncio
import os
from pathlib import Path
from typing import Literal

from fastapi import Depends, Request
from fastapi.responses import FileResponse, JSONResponse
from psycopg import Error as DatabaseError

import asin_matrix_routes
import business_rules_routes
import matrix_preferences
import pilot_auth
import product_workbench_routes
import search_terms_routes
import v5_workspace
import v6_data_routes
import v6_focus_receipts
import v6_focus_calendar
import v6_product_traffic
import v6_manual_review_routes
import v6_product_channels
import v6_capacity
import v6_annual_coverage
import v6_source_reference
import v6_merchant_archive
import v6_merchant_period
import v6_timing_routes
import v6_execution_routes
import v6_focus_settings
import v6_campaign_budget_days
import v6_timing_roster
import v6_manual_supplement
import v6_timing_budget_log
import v6_focus_target_days
import v6_ad_pulse
import v6_mcp_terms
import v6_mcp_product_routes
import v6_brand_routes
import v6_ad_cost_check
import v6_audit_routes
import v6_ad_routes
import v6_ad_hours
import v6_focus_group_hours
import v6_group_observations
import v6_campaigns
import v6_chat
import v6_overview_routes
import v6_preferences
from v6_metrics import InvalidEvidence


ASSETS=Path(__file__).resolve().parent/"static"/"v6"


class RequestBudget:
    """Bound in-flight reads, including PG session lookup, to leave room for ingestion."""

    def __init__(self, app, slots, timeout=12):
        self.app = app
        self.slots = asyncio.BoundedSemaphore(slots)
        self.timeout = timeout

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        try:
            await asyncio.wait_for(self.slots.acquire(), self.timeout)
        except asyncio.TimeoutError:
            reply = JSONResponse({"status":"busy","detail":"读取排队超时，请稍后重试。"},
                                 status_code=503, headers={"Retry-After":"3","Cache-Control":"no-store"})
            return await reply(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            self.slots.release()


def mount(app, reject_client_model_keys):
    from v6_focus import BusinessScope
    app.add_middleware(BusinessScope)
    if os.environ.get("RUIYI_V6_PC_FAST") == "1":
        from v6_pc_assets import asset, CompressPublicCode
        app.add_api_route("/pc-static/{name}", asset, methods=["GET"], include_in_schema=False)
        app.add_middleware(CompressPublicCode)
    limit = int(os.environ.get("RUIYI_V6_HTTP_SLOTS","6"))
    if not 1 <= limit <= 256:
        raise ValueError("invalid_request_budget")
    app.add_middleware(RequestBudget,slots=limit)
    from v6_focus import independent
    if independent():
        from w3_app import mount as mount_w3
        mount_w3(app)
        from w4_app import mount as mount_w4
        mount_w4(app)
    app.include_router(pilot_auth.router)
    app.include_router(v6_data_routes.router)
    app.include_router(v6_focus_receipts.router)
    app.include_router(v6_focus_calendar.router)
    app.include_router(v6_product_traffic.router)
    app.include_router(v6_manual_review_routes.router)
    app.include_router(v6_product_channels.router)
    app.include_router(v6_capacity.router)
    app.include_router(v6_annual_coverage.router)
    app.include_router(v6_source_reference.router)
    app.include_router(v6_merchant_archive.router)
    app.include_router(v6_merchant_period.router)
    app.include_router(v6_timing_routes.router)
    app.include_router(v6_execution_routes.router)
    app.include_router(v6_focus_settings.router)
    app.include_router(v6_campaign_budget_days.router)
    app.include_router(v6_timing_roster.router)
    app.include_router(v6_manual_supplement.router)
    app.include_router(v6_timing_budget_log.router)
    app.include_router(v6_focus_target_days.router)
    app.include_router(v6_ad_pulse.router)
    app.include_router(v6_mcp_terms.router)
    app.include_router(v6_mcp_product_routes.router)
    app.include_router(v6_brand_routes.router)
    app.include_router(v6_ad_cost_check.router)
    app.include_router(v6_audit_routes.router)
    app.include_router(v6_ad_routes.router)
    app.include_router(v6_ad_hours.router)
    app.include_router(v6_focus_group_hours.router)
    app.include_router(v6_group_observations.router)
    app.include_router(v6_campaigns.router)
    app.include_router(v6_chat.router, dependencies=[Depends(reject_client_model_keys)])
    app.include_router(v6_overview_routes.router)
    app.include_router(v6_preferences.router)
    app.include_router(asin_matrix_routes.router)
    app.include_router(business_rules_routes.router,dependencies=[Depends(reject_client_model_keys)])
    app.include_router(matrix_preferences.router)
    app.include_router(search_terms_routes.router)
    app.include_router(product_workbench_routes.router)
    app.include_router(v5_workspace.router)

    @app.get("/v6-assets/{asset}",include_in_schema=False)
    def assets(asset:Literal["workbench.css","products.css","products.js","channels.js","channels.css","brand.js","cost-check.js","data-center.js","settings.js",
                             "source-file.js","source-match.js","source-review.js","source-review.css",
                             "source-period.js","source-ops.js","source-hub.js","source-hub.css",
                             "target-days.js","focus-settings.js","focus-settings.css","native-operations.js","execution.js","execution.css","ad-pulse.js","ad-pulse.css","sp-filters.js","sp-filters.css",
                             "term-group-day.js","sp-placements.js","matrix-targets.js","evidence-notes.js",
                             "term-report.js","term-report.css","group-compare.js","group-compare.css","matrix-pc.css",
                             "manual-review.js","manual-review.css","receipt-status.js","receipt-status.css",
                             "timing-roster.js","timing-roster.css","operation-display.js","timing-strategy.js"]):
        return FileResponse(ASSETS/asset,media_type="text/css" if asset.endswith(".css") else "text/javascript",
                            headers={"Cache-Control":"private,no-cache","X-Content-Type-Options":"nosniff"})

    @app.exception_handler(DatabaseError)
    async def unavailable(request:Request,exc):
        return JSONResponse({"status":"database_unavailable","detail":"经营数据暂时无法读取。"},
                            status_code=503,headers={"Cache-Control":"no-store"})

    @app.exception_handler(InvalidEvidence)
    async def not_ready(request:Request,exc):
        reason=str(exc)
        if reason=="store_not_authorized":
            status,description=403,"无权访问这家店铺。"
        elif reason in ("outside_release_scope","no_matching_rows","release_unavailable"):
            status,description=404,"所选版本或范围暂无已核验数据。"
        elif reason.startswith(("invalid_product_","invalid_scope_","conflicting_parent_","invalid_date")):
            status,description=422,"请检查商品、日期和筛选条件。"
        else:
            status,description=503,"数据依据不完整，暂不可用。"
        return JSONResponse({"status":"unavailable","detail":description},status_code=status,
                            headers={"Cache-Control":"no-store"})
