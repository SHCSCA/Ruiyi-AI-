"""PG18-only authenticated operations and administration application."""
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from core import StorageError
from pilot_auth import authentication
from w6_startup import configured, lifespan


def reject_client_model_keys(request: Request):
    if any("apikey" in name.lower().replace("_", "").replace("-", "") for name in request.query_params):
        raise HTTPException(422, "模型密钥仅可由服务端配置。")


configured()
from v6_app import mount

app = FastAPI(title="锐一 · 单店广告工作台",docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)
app.middleware("http")(authentication)
mount(app,reject_client_model_keys)


@app.exception_handler(StorageError)
async def storage_error(request:Request,exc):
    return JSONResponse({"detail":"存储服务暂时不可用。"},status_code=503,
                        headers={"Cache-Control":"private, no-store"})


@app.exception_handler(RequestValidationError)
@app.exception_handler(ValueError)
async def validation_error(request:Request,exc):
    # Never serialize a request, rejected password, credential or database error.
    return JSONResponse({"detail":"输入字段或取值无效，请检查后重试。"},status_code=422,
                        headers={"Cache-Control":"private, no-store"})


@app.get("/")
def home():
    return RedirectResponse("/workbench-next",status_code=303)
