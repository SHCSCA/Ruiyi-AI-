"""Version only the static, account-independent PC code. Keep the HTML dynamic."""
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re

from fastapi import HTTPException, Request
from fastapi.responses import Response
from starlette.middleware.gzip import GZipMiddleware


ROOT = Path(__file__).resolve().parent / 'static'
_CSS = re.compile(r'<link rel="stylesheet" href="/v6-assets/([a-z0-9-]+\.css)">')
_JS = re.compile(r'<script src="/(v5-shell\.js|v5-workbench\.js|v6-assets/[a-z0-9-]+\.js)"></script>')
PREFIX = '/pc-static/'
_ASSETS = {}


# Runs before blocking stylesheets, independently of both the V6 bundle and
# its business-data requests. The template keeps the entire body invisible
# until the shell starts, so the failure UI must live outside that body.
_LOAD_GUARD = r"""<style>
html[data-pc-load-error]{display:block!important;visibility:visible!important;opacity:1!important}
html[data-pc-load-error]>body{display:none!important}
#pilotPcLoadError{position:fixed;inset:0;z-index:2147483647;display:grid;place-items:center;
  visibility:visible;background:#f1f5f9;color:#0f172a;font:14px/1.6 system-ui,sans-serif}
#pilotPcLoadError>div{background:white;padding:24px 28px;border:1px solid #dbe4ef;border-radius:12px}
#pilotPcLoadError strong{font-size:17px}
#pilotPcLoadError p{margin:8px 0 18px;color:#475569}
#pilotPcLoadError button{cursor:pointer;color:white;background:#0f766e;border:0;border-radius:6px;padding:7px 16px}
</style><script id="pilotPcGuard">
(()=>{
  const root=document.documentElement;
  if(location.pathname!=='/workbench'||!root.hasAttribute('data-v6-pg')||!root.hasAttribute('data-pilot-live'))return;
  const entry='__JS__',sheet='__CSS__';
  let panel,retry,styled=false,stopped=false;
  const ready=()=>root.hasAttribute('data-pilot-shell-ready')||root.hasAttribute('data-pilot-ready');
  const observer=new MutationObserver(()=>{if(ready()&&styled)stop();});
  observer.observe(root,{attributes:true,attributeFilter:['data-pilot-shell-ready','data-pilot-ready']});
  function stop(keepError=false){
    if(stopped)return;
    stopped=true;
    clearTimeout(timer);
    observer.disconnect();
    document.removeEventListener('load',resource,true);
    document.removeEventListener('error',resource,true);
    if(panel&&!keepError){panel.remove();root.removeAttribute('data-pc-load-error');}
  }
  function fail(message){
    if(stopped||ready()&&styled)return stop();
    if(panel)return;
    panel=document.createElement('section');
    panel.id='pilotPcLoadError';
    panel.setAttribute('role','alert');
    panel.innerHTML='<div><strong>工作台未能加载</strong><p></p><button id="pilotPcRefresh" type="button">刷新页面</button></div>';
    panel.querySelector('p').textContent=message;
    panel.querySelector('button').onclick=()=>location.reload();
    root.setAttribute('data-pc-load-error','');
    root.append(panel);
  }
  function resource(event){
    if(stopped||!event.isTrusted)return;
    const el=event.target;
    // A stylesheet event can be queued behind the entry script's load.
    if(el.tagName==='LINK'&&el.rel==='stylesheet'&&el.getAttribute('href')===sheet){
      if(event.type==='error'){
        fail('工作台样式下载失败，请检查连接后刷新页面。');
        return stop(true);
      }
      styled=true;
      if(ready())stop();
      return;
    }
    if(ready()||el.tagName!=='SCRIPT'||(el!==retry&&el.getAttribute('src')!==entry))return;
    // Only a real script resource error proves the browser did not run it.
    // A timeout, a preload error or a JS exception cannot justify a replay.
    if(event.type==='error'&&!retry&&!panel){
      retry=document.createElement('script');
      retry.src=entry+'?retry=1';
      document.head.append(retry);
    }else{
      fail(event.type==='error'?'工作台程序下载失败，请检查连接后刷新页面。':'工作台启动失败，请刷新页面重试。');
    }
  }
  const timer=setTimeout(function pcLoadDeadline(){
    fail('工作台加载超时，请检查连接后刷新页面。');
  },15000);
  document.addEventListener('load',resource,true);
  document.addEventListener('error',resource,true);
})();
</script>"""


@lru_cache(maxsize=6)
def _pack(names, kind):
    paths = [ROOT / name.replace('v6-assets/', 'v6/') for name in names]
    if not paths or any(not file.resolve().is_relative_to(ROOT.resolve()) for file in paths):
        raise RuntimeError('invalid_pc_bundle')
    joiner = b'\n;\n' if kind == 'js' else b'\n'
    data = joiner.join(path.read_bytes() for path in paths)
    tag = sha256(data).hexdigest()
    key = tag + '.' + kind
    _ASSETS[key] = data
    return PREFIX + key


def render(page):
    # Only process the exact tags inserted by v5_workspace, never a URL parameter.
    scripts = tuple(_JS.findall(page))
    styles = tuple(_CSS.findall(page))
    if not styles or scripts[:1] != ('v5-shell.js',) or scripts[-1:] != ('v5-workbench.js',):
        raise RuntimeError('pc_asset_order')
    js = _pack(scripts, 'js')
    css = _pack(tuple('v6-assets/'+name for name in styles), 'css')
    # The V5 vendor CSS precedes inline styles. Keep its position in the cascade.
    page = _CSS.sub('', page)
    page = _JS.sub('', page)
    page = page.replace('</head>', f'<link rel="stylesheet" href="{css}"></head>', 1)
    page = page.replace('<head>', f'<head><link rel="preload" as="script" href="{js}">', 1)
    if 'data-v6-pg' in page and 'data-pilot-live' in page and 'id="pilotBootStatus"' in page:
        # v5_workspace inserts the optional authenticated early read at this
        # same marker afterwards. No per-user values enter the static files.
        meta = '<meta charset="UTF-8" />'
        page = page.replace(meta, meta + _LOAD_GUARD.replace('__JS__', js).replace('__CSS__', css), 1)
    return page.replace('</body>', f'<script src="{js}"></script>\n</body>', 1)


def asset(name: str, request: Request):
    data = _ASSETS.get(name)
    if data is None:
        raise HTTPException(404, "静态资源已更新，请刷新页面。")
    # A weak validator covers both gzip and identity representations.
    headers = {"Cache-Control":"private, max-age=31536000, immutable",
               "ETag": 'W/"'+name+'"', "X-Content-Type-Options":"nosniff","Vary":"Accept-Encoding"}
    if headers["ETag"] in [v.strip() for v in request.headers.get("if-none-match","").split(",")]:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type='text/css' if name.endswith('.css') else 'text/javascript',headers=headers)


class CompressPublicCode:
    """Compress program files and the workbench shell only, never auth or API responses."""
    def __init__(self, app):
        self.app = app
        self.compressed = GZipMiddleware(app, minimum_size=1024, compresslevel=5)

    async def __call__(self, scope, receive, send):
        def accepts_gzip(value):
            for part in value.lower().split(b','):
                name, _, params = part.strip().partition(b';')
                if name.strip()==b'gzip':
                    if not params:
                        return True
                    try:
                        key, _, weight=params.strip().partition(b'=')
                        return key.strip()==b'q' and 0<float(weight)<=1
                    except ValueError:
                        return False
            return False
        path = scope.get("path", "")
        on = (scope["type"]=="http" and scope["method"]=="GET" and
              (path=="/workbench" or path.startswith((PREFIX, "/v5-assets/"))) and
              accepts_gzip(dict(scope["headers"]).get(b"accept-encoding",b"")))
        await (self.compressed if on else self.app)(scope,receive,send)
