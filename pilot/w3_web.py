"""Serve a fixed Vite entry plus only hash-named files reachable through its manifest."""
from functools import lru_cache
import json
from pathlib import Path
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

ROOT = Path(__file__).resolve().parent / "frontend" / "dist"
ASSET = re.compile(r"assets/[a-zA-Z0-9_.-]+-[a-f0-9]{16}\.(?:css|js)")
PREFIX = "/w3-assets/"
router = APIRouter(include_in_schema=False)


def _local(name):
    target = ROOT / name
    if target.resolve(strict=True) != target or not target.is_file() or target.stat().st_size > 500_000:
        raise ValueError("invalid asset")
    return target


@lru_cache(maxsize=2)
def _bundle(root, generation):
    manifest = json.loads(_local(".vite/manifest.json").read_text("utf-8"))
    entry = manifest["index.html"]
    if entry["isEntry"] is not True:
        raise ValueError("missing entry")
    pending, used, allowed = ["index.html"], set(), set()
    while pending:
        name = pending.pop()
        if name in used:
            continue
        used.add(name)
        item = manifest[name]
        pending.extend(item.get("imports", []))
        pending.extend(item.get("dynamicImports", []))
        for asset in [item["file"], *item.get("css", [])]:
            if not ASSET.fullmatch(asset):
                raise ValueError("unexpected asset")
            _local(asset)
            allowed.add(asset)
    html = _local("index.html").read_text("utf-8")
    if PREFIX + entry["file"] not in html:
        raise ValueError("stale html")
    return html, frozenset(allowed)


def bundle():
    try:
        return _bundle(ROOT, _local(".vite/manifest.json").stat().st_mtime_ns)
    except (KeyError, OSError, TypeError, ValueError, AttributeError):
        raise HTTPException(503,"工作台静态资源未就绪，请联系管理员检查发布包。") from None


def page(status=200):
    return HTMLResponse(bundle()[0],status_code=status,headers={
        "Cache-Control":"private, no-store",
        "Content-Security-Policy":"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                  "connect-src 'self'; img-src 'self' data:; base-uri 'none'; object-src 'none'; "
                                  "frame-ancestors 'none'; form-action 'self'",
        "X-Content-Type-Options":"nosniff", "Referrer-Policy":"same-origin",
    })


@router.get("/login")
@router.get("/workbench-next")
@router.get("/admin/audit")
@router.get("/admin/rbac")
def shell(request: Request):
    if request.url.path == "/admin/rbac" and not request.state.access.allows("rbac:manage", admin=True):
        return page(403)
    if request.url.path == "/admin/audit" and not request.state.access.allows("audit:read", admin=True):
        return page(403)
    return page()


@router.get("/w3-assets/assets/{filename}")
def asset(filename: str):
    name = "assets/" + filename
    if name not in bundle()[1]:
        raise HTTPException(404,"资源不可用。")
    try:
        file = _local(name)
    except (ValueError, OSError):
        raise HTTPException(404,"资源不可用。") from None
    return FileResponse(file,media_type="text/css" if name.endswith(".css") else "text/javascript",
                        headers={"Cache-Control":"public, max-age=31536000, immutable",
                                 "X-Content-Type-Options":"nosniff"})


def protect_legacy(page, csrf):
    # Inject only into this user's no-store shell, never into the shared JS/CSS bundles.
    if not re.fullmatch(r"[0-9a-f]{64}",csrf):
        raise ValueError("missing token")
    boot = """<script>(()=>{const send=window.fetch.bind(window);
    window.fetch=(input,init={})=>{
      const req=input instanceof Request;
      const url=new URL(req?input.url:input,location.href);
      const method=(init.method||(req&&input.method)||"GET").toUpperCase();
      if(url.origin===location.origin&&url.pathname==="/api/v2/ads/campaigns"&&method==="GET"){
        const headers=new Headers(init.headers||(req?input.headers:undefined));
        headers.set("X-Ruiyi-Legacy","1");
        return send(input,{...init,headers});
      }
      if(url.origin===location.origin&&url.pathname.startsWith("/api/")&&!["GET","HEAD"].includes(method)){
        const headers=new Headers(init.headers||(req?input.headers:undefined));
        headers.set("X-CSRF-Token","%s");
        return send(input,{...init,headers,redirect:"error",referrerPolicy:"same-origin"});
      }
      return send(input,init);
    };})();</script>""" % csrf
    return page.replace("<head>","<head>"+boot,1)
