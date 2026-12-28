"""单店日报导入服务，开发时绑定到本机回环地址。"""
import os
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from core import StorageError, daily_report, import_csv, report_csv, select_database
from pilot_auth import LOGIN, TOKEN, authentication, results as auth_response, router as pilot_auth_router
import v6_context

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "sample.csv"
MAX_BYTES = 5 * 1024 * 1024


def reject_client_model_keys(request: Request):
    if any("apikey" in name.lower().replace("_", "").replace("-", "") for name in request.query_params):
        raise HTTPException(422, "模型密钥仅可由服务端配置。")


app = FastAPI(title="锐一 · 单店广告日报", docs_url=None, redoc_url=None, openapi_url=None)
app.middleware("http")(authentication)
if v6_context.enabled():
    from v6_app import mount
    mount(app, reject_client_model_keys)
else:
    from ai_mcp_routes import router as ai_mcp_router
    from asin_matrix_routes import router as asin_matrix_router
    from backfill_routes import router as backfill_router
    from business_rules_routes import router as business_rules_router
    from campaign_routes import router as campaign_router
    from daily_anomalies import router as daily_anomalies_router
    from daily_inspection import router as daily_inspection_router
    from daily_morning_brief import router as daily_morning_brief_router
    from daily_period_logs import router as daily_period_logs_router
    from daily_snapshot import router as daily_snapshot_router
    from matrix_preferences import router as matrix_preferences_router
    from overview_routes import router as overview_router
    from overview_metrics import router as overview_metrics_router
    from overview_today import router as overview_today_router
    from pilot_scope import router as pilot_scope_router
    from search_terms_routes import router as search_terms_router
    from sync_status import router as sync_status_router
    from v5_workspace import router as v5_workspace_router

    app.include_router(search_terms_router)
    app.include_router(sync_status_router)
    app.include_router(asin_matrix_router)
    app.include_router(backfill_router)
    app.include_router(business_rules_router, dependencies=[Depends(reject_client_model_keys)])
    app.include_router(campaign_router)
    app.include_router(overview_router)
    app.include_router(overview_metrics_router)
    app.include_router(overview_today_router)
    app.include_router(daily_snapshot_router)
    app.include_router(daily_anomalies_router)
    app.include_router(daily_inspection_router)
    app.include_router(daily_morning_brief_router)
    app.include_router(daily_period_logs_router)
    app.include_router(ai_mcp_router, dependencies=[Depends(reject_client_model_keys)])
    app.include_router(pilot_scope_router)
    app.include_router(pilot_auth_router)
    app.include_router(matrix_preferences_router)
    from product_workbench_routes import router as product_workbench_router
    app.include_router(v5_workspace_router)
    app.include_router(product_workbench_router)


def database():
    if v6_context.enabled():
        raise HTTPException(410, "独立 CSV 样例不接入正式经营数据。")
    target = select_database(Path(os.environ.get("RUIYI_PILOT_DB", ROOT / "data" / "pilot.sqlite3")))
    if isinstance(target, Path):
        target.parent.mkdir(parents=True, exist_ok=True)
    return target


@app.exception_handler(StorageError)
async def storage_error(request, exc):
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def validation_error(request, exc):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
async def request_error(request, exc):
    if request.url.path.startswith(("/api/v2/auth/", "/api/v2/admin/")):
        return auth_response(422, "输入字段或取值无效，请检查后重试。")
    if request.url.path in (LOGIN, TOKEN):
        return auth_response(422, "请检查用户名和密码格式。")
    if request.url.path.rstrip("/") in ("/api/v1/rules", "/api/v1/ai/mcp-chat", "/api/v1/ai/mcp-chat/capabilities"):
        # FastAPI normally includes rejected input in the validation response.
        return JSONResponse(status_code=422, content={"detail": "输入字段或取值无效，请检查配置与查询条件。"})
    return await request_validation_exception_handler(request, exc)


@app.get("/")
def home():
    if v6_context.enabled():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/workbench", status_code=303)
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/sample.csv")
def sample():
    if v6_context.enabled():
        raise HTTPException(404, "当前工作台未提供示例库。")
    return FileResponse(SAMPLE, media_type="text/csv", filename="demo-ads.csv")


@app.post("/api/import")
async def import_data(
    request: Request, store_id: str, source: Literal["sample", "upload"] = "upload"
):
    if v6_context.enabled():
        raise HTTPException(410, "工作台仅接收经核验的数据源。")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "请在日报页面中导入文件")
    if request.headers.get("content-type", "").split(";")[0] not in (
        "text/csv", "application/octet-stream", "application/vnd.ms-excel"
    ):
        raise HTTPException(415, "请提交 UTF-8 CSV 文件")
    if source == "sample" and store_id.strip() != "DEMO":
        raise HTTPException(422, "示例只支持 DEMO 店铺")
    if source == "upload" and store_id.strip() == "DEMO":
        raise HTTPException(422, "DEMO 用于示例，请选择自己的店铺标识")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "请把 CSV 拆分为每份不超过 5 MiB")
        body.extend(chunk)
    if source == "sample" and bytes(body) != SAMPLE.read_bytes():
        raise HTTPException(422, "示例内容与内置 CSV 不匹配")
    result = await run_in_threadpool(import_csv, database(), bytes(body), store_id)
    return {**result, "source": source}


@app.get("/api/daily")
def report(store_id: str, report_date: str):
    result = daily_report(database(), store_id, report_date)
    return {**result, "source": "sample" if result["store_id"] == "DEMO" else "upload"}


@app.get("/api/daily.csv")
def export(store_id: str, report_date: str):
    result = report(store_id, report_date)
    if not result["rows"]:
        raise HTTPException(404, "所选店铺和日期没有可导出的数据")
    headers = {"Content-Disposition": f'attachment; filename="ads-{result["report_date"]}.csv"'}
    return Response(report_csv(result), media_type="text/csv", headers=headers)
