"""A fixed, credential-free recovery page for local PC document navigations."""
from base64 import b64encode
from hashlib import sha256
import re

from starlette.responses import HTMLResponse


_STYLE = """
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f1f5f9;color:#0f172a;
  font:14px/1.65 system-ui,"Microsoft Yahei",sans-serif}
main{width:440px;padding:28px 32px;background:#fff;border:1px solid #dbe4ef;border-radius:12px;
  box-shadow:0 8px 32px #0f172a0a}
header{display:flex;align-items:center;gap:9px;font-weight:650}
header span{display:inline-grid;place-items:center;width:30px;height:30px;background:#0d9488;
  color:#fff;border-radius:8px}
h1{font-size:20px;margin:22px 0 6px}
p{margin:0 0 20px;color:#475569}
button{cursor:pointer;color:#fff;background:#0f766e;border:0;border-radius:7px;padding:8px 18px;font:inherit}
button:hover{background:#115e59}
button:focus-visible{outline:3px solid #99f6e4;outline-offset:2px}
"""

_SCRIPT = """
(()=>{
  'use strict';
  const title=document.getElementById('pcTitle'),status=document.getElementById('pcStatus');
  const retry=document.getElementById('pcRetry'),key='ruiyi.pc.recovery.at';
  const until=Date.now()+120000;
  let stopped=false,timer,request;
  let manual=false;
  const deadline=setTimeout(expire,120000);
  function stop(){
    stopped=true;
    clearTimeout(timer);
    clearTimeout(deadline);
    request?.abort();
  }
  function expire(){
    stop();
    title.textContent='暂时无法连接测试服';
    status.textContent='已停止自动检查。请手动重试，工作台会保留当前链接。';
  }
  function paused(){
    stop();
    manual=true;
    title.textContent='工作台连接已暂停';
    status.textContent='多次连接未成功。点击重新连接后，工作台会再次尝试连接测试服。';
    retry.textContent='重新连接';
    retry.disabled=false;
  }
  async function resume(event){
    if(!manual)return reload();
    if(!event.isTrusted||retry.disabled)return;
    retry.disabled=true;
    const signal=new AbortController();
    const cutoff=setTimeout(()=>signal.abort(),5000);
    try{
      const reply=await fetch('/_pc/reconnect',{method:'POST',mode:'same-origin',credentials:'omit',
        headers:{'X-Ruiyi-Retry':'1'},redirect:'error',cache:'no-store',referrerPolicy:'origin',signal:signal.signal});
      if(reply.status===202||reply.status===409)return reload();
    }catch{}finally{clearTimeout(cutoff);}
    paused();
    status.textContent='本机连接服务暂不可用，请稍后重试。';
  }
  function reload(){
    stop();
    retry.disabled=true;
    location.reload();
  }
  function online(){
    stop();
    // A second failed navigation must not create a reload loop, even if
    // storage is disabled. Never store an address, query or user identity.
    try{
      const now=Date.now(),last=sessionStorage.getItem(key);
      if(last===null||now-Number(last)>=30000){
        sessionStorage.setItem(key,String(now));
        return reload();
      }
    }catch{}
    title.textContent='连接已恢复';
    status.textContent='请手动重试以重新打开页面。';
  }
  async function check(){
    if(stopped)return;
    if(Date.now()>=until)return expire();
    request=new AbortController();
    const timeout=setTimeout(()=>request.abort(),4000);
    try{
      const reply=await fetch('/_pc/ready',{method:'GET',mode:'same-origin',credentials:'omit',
        redirect:'error',cache:'no-store',referrerPolicy:'no-referrer',signal:request.signal});
      if(!stopped&&!request.signal.aborted&&Date.now()<until&&reply.status===204)return online();
      if(!stopped&&!request.signal.aborted&&reply.headers.get('X-Ruiyi-Reconnect')==='manual')return paused();
    }catch{}finally{clearTimeout(timeout);}
    if(!stopped)timer=setTimeout(check,3000);
  }
  retry.addEventListener('click',resume);
  addEventListener('pagehide',stop,{once:true});
  addEventListener('pageshow',event=>{if(event.persisted){retry.disabled=false;expire();}});
  if(document.body.hasAttribute('data-manual'))paused();
  else timer=setTimeout(check,1000);
})();
"""

_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>工作台连接中 · 锐一 AI</title><style>""" + _STYLE + """</style></head>
<body><main id="pcRecovery"><header><span>锐</span>锐一 AI · 广告工作台</header>
<h1 id="pcTitle">正在恢复测试服连接</h1>
<p id="pcStatus" role="status">连接恢复后将自动刷新一次，最多等待 2 分钟。你也可以手动重试。</p>
<button id="pcRetry" type="button">手动重试</button>
</main><script>""" + _SCRIPT + """</script></body></html>"""


def _digest(text):
    return "sha256-" + b64encode(sha256(text.encode("utf-8")).digest()).decode("ascii")


_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        f"default-src 'none'; script-src '{_digest(_SCRIPT)}'; style-src '{_digest(_STYLE)}'; "
        "connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
    ),
}


def _accepts_html(accept):
    for item in accept.lower().split(b","):
        parts = [s.strip() for s in item.split(b";")]
        if parts[0] != b"text/html":
            continue
        weights = [s.split(b"=", 1)[-1].strip() for s in parts[1:] if s.partition(b"=")[0].strip() == b"q"]
        if not weights:
            return True
        return (len(weights) == 1 and re.fullmatch(rb"1(?:\.0{0,3})?|0\.[0-9]{1,3}", weights[0]) is not None
                and float(weights[0]) > 0)
    return False


def recovery_response(scope, status=503, *, manual=False):
    """The relay checks the loopback Host first. Never turn data requests into HTML."""
    path = scope.get("path")
    if (status not in (502, 503) or scope.get("type") != "http" or scope.get("method") != "GET"
            or path not in ("/", "/login", "/workbench")
            or scope.get("raw_path", path.encode("ascii")) != path.encode("ascii")):
        return None
    navigation = {}
    for key, value in scope.get("headers", ()):
        name = key.lower()
        if name in (b"range", b"purpose", b"sec-purpose", b"transfer-encoding"):
            return None
        if name == b"content-length" and value.strip() != b"0":
            return None
        if name in (b"sec-fetch-mode", b"sec-fetch-dest", b"accept"):
            if name in navigation:
                return None
            navigation[name] = value.strip().lower()
    if (navigation.get(b"sec-fetch-mode") != b"navigate"
            or navigation.get(b"sec-fetch-dest") != b"document"
            or not _accepts_html(navigation.get(b"accept", b""))):
        return None
    html = _HTML.replace("<body>", "<body data-manual>", 1) if manual else _HTML
    return HTMLResponse(html, status_code=status, headers=_HEADERS)
