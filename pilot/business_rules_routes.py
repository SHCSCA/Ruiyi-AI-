"""Read and change the published pilot store's operating rules."""
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from ai_model_provider import effective_provider, test_connection
from asin_matrix import settlement_display_enabled
from asin_matrix_routes import matrix_response, require_same_origin, scoped_matrix
from asin_profiles import profile_path
from business_rules import BusinessRules, RulesConflict, current_rules, save_rules

PAGE = Path(__file__).resolve().parent / "static" / "business-rules.html"
router = APIRouter()


@router.get("/rules")
def page():
    return FileResponse(PAGE)


def rules_response(matrix, state, editable):
    return matrix_response("ready", store_id=matrix.store_id, marketplace="US", editable=editable,
                           settlement_available=settlement_display_enabled() and matrix.settlement is not None,
                           revision=state.revision, updated_at=state.updated_at, rules=state.values.model_dump(mode="json"),
                           ai_runtime=effective_provider(state.values.ai_model_config).metadata())


@router.get("/api/v1/rules")
def get_rules(store_id: str | None = None):
    status, matrix = scoped_matrix(store_id, None, None)
    if status != "ready":
        return matrix_response(status)
    return rules_response(matrix, current_rules(matrix.store_id, matrix.category_return_rates), profile_path() is not None)


@router.put("/api/v1/rules")
def put_rules(values: BusinessRules, request: Request, store_id: str):
    require_same_origin(request)
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "请提交 JSON 格式的运营规则")
    status, matrix = scoped_matrix(store_id, None, None)
    if status != "ready":
        return matrix_response(status, status_code=409)
    path = profile_path()
    if path is None:
        return matrix_response("rules_storage_pending", status_code=503)
    version = request.headers.get("if-match")
    if version is not None and not re.fullmatch(r'"[0-9]{1,18}"', version):
        raise ValueError("运营规则版本格式无效")
    try:
        state = save_rules(path, matrix.store_id, values, None if version is None else int(version[1:-1]))
    except RulesConflict:
        return matrix_response("version_conflict", status_code=412)
    return rules_response(matrix, state, True)


@router.post("/api/v1/rules/model-test")
async def probe_model(request: Request, store_id: str | None = None):
    require_same_origin(request)
    if await request.body():
        raise HTTPException(400, "连通测试只读取服务器配置")
    status, matrix = await run_in_threadpool(scoped_matrix, store_id, None, None)
    if status != "ready":
        return matrix_response(status, status_code=409)
    rules = current_rules(matrix.store_id, matrix.category_return_rates).values
    provider = effective_provider(rules.ai_model_config)
    return matrix_response(await run_in_threadpool(test_connection, provider), **provider.metadata())
