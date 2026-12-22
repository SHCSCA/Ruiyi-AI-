"""Relay to this session's pinned loopback SSH tunnel. No user data is cached.

Only locally packaged CSS/JS with an identical full content hash can replace
an origin-confirmed 304. Authentication, HTML, data and downloads always use
the server, as do all other static paths. No request is replayed.
"""
import hashlib
import threading
from contextlib import contextmanager

import httpx
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

from v6_pc_public_code import lookup

_HOP={b"connection",b"proxy-connection",b"proxy-authenticate",b"proxy-authorization",
      b"keep-alive",b"te",b"trailer",b"transfer-encoding",b"upgrade"}
_PROTECTED={b"authorization",b"cookie",b"host",b"origin",b"sec-fetch-site",
            b"content-length",b"content-type",b"if-none-match"}


def _headers(raw):
    nominated={h.strip().lower() for k,v in raw if k.lower()==b"connection" for h in v.split(b",")}
    if nominated&_PROTECTED:
        raise ValueError("invalid_connection_headers")
    return [(k.lower(),v) for k,v in raw if k.lower() not in _HOP|nominated]


def _failed(status=502):
    return PlainTextResponse("测试服连接中断，请重新读取。",status_code=status,
                             headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})


def _offline(scope,status,*,manual=False):
    from v6_pc_recovery import recovery_response
    return recovery_response(scope,status,manual=manual) or _failed(status)


def _candidate(method,raw_path,headers):
    if (method!="GET" or not raw_path.startswith(b"/pc-static/")
        or any(k.lower() in (b"range",b"if-match",b"if-modified-since",b"if-none-match",b"if-range",b"if-unmodified-since")
               for k,_ in headers)):
        return None
    local=lookup(raw_path.decode("ascii"))
    if local is None:
        return None
    body,tag,content_type=local
    digest=hashlib.sha256(body).hexdigest()
    name=raw_path.split(b"/")[-1].decode("ascii")
    if name not in (digest+".js",digest+".css") or tag!='W/"'+name+'"':
        return None
    return body,tag,content_type


class Relay:
    def __init__(self,port,remote,owned):
        if port not in (18766,18767) or type(remote) is not int or not 1024<remote<65536 or port==remote:
            raise ValueError("invalid_loopback_ports")
        self.remote=remote
        self.hosts={(name+":"+str(port)).encode("ascii") for name in ("127.0.0.1","localhost")}
        self.owned=owned

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http":
            if scope["type"]=="websocket":
                await send({"type":"websocket.close","code":1008})
            return
        started=False
        try:
            request=Request(scope,receive)
            headers=_headers(scope["headers"])
            host=[v.lower() for k,v in headers if k==b"host"]
            if len(host)!=1 or host[0] not in self.hosts or request.method in ("CONNECT","TRACE"):
                return await _failed(403)(scope,receive,send)
            path=scope["raw_path"]
            if not path.startswith(b"/") or path.startswith(b"//") or b"\\" in path or b"#" in path:
                return await _failed(400)(scope,receive,send)
            if scope["query_string"]:
                path+=b"?"+scope["query_string"]
            url=httpx.URL(scheme="http",host="127.0.0.1",port=self.remote,raw_path=path)
            if url.raw_path!=path:
                return await _failed(400)(scope,receive,send)
            local=_candidate(request.method,path,headers)
            if local:
                headers.append((b"if-none-match",local[1].encode("ascii")))
            has_body=any(k.lower()==b"transfer-encoding" or k.lower()==b"content-length" and v!=b"0"
                         for k,v in scope["headers"])
            req=httpx.Request(request.method,url,headers=headers,content=request.stream() if has_body else None,
                              extensions={"timeout":{"connect":8.0,"read":240.0,"write":60.0,"pool":8.0}})
            # No proxy, Cookie jar, redirects, connection reuse or automatic
            # retry. The Host and browser origin remain the original pair.
            async with httpx.AsyncHTTPTransport(trust_env=False,retries=0) as transport:
                if not self.owned():
                    return await _offline(scope,503)(scope,receive,send)
                reply=await transport.handle_async_request(req)
                reply.request=req
                try:
                    raw=_headers(reply.headers.raw)
                    if not self.owned():
                        return await _offline(scope,502)(scope,receive,send)
                    if local and reply.status_code==304:
                        if reply.headers.get_list("etag")!=[local[1]]:
                            return await _failed()(scope,receive,send)
                        body,tag,content_type=local
                        response=Response(body,headers={"Content-Type":content_type,
                            "ETag":tag,"X-Content-Type-Options":"nosniff","Vary":"Accept-Encoding",
                            "Cache-Control":"private, max-age=31536000, immutable"})
                        response.raw_headers.extend((k,v) for k,v in raw if k==b"set-cookie")
                        started=True
                        return await response(scope,receive,send)
                    # A broken document body cannot be replaced by the recovery
                    # page once a 200 has reached the browser. Hold only this
                    # request's small HTML response until its transfer completes.
                    # Never collect or reissue an API reply, form or export.
                    if (request.method=="GET" and reply.status_code==200 and not has_body
                            and scope["raw_path"] in (b"/",b"/login",b"/workbench")
                            and reply.headers.get("content-type","").split(";",1)[0].strip().lower()=="text/html"):
                        content=bytearray()
                        async for chunk in reply.aiter_raw():
                            if len(content)+len(chunk)>4*1024*1024:
                                return await _offline(scope,502)(scope,receive,send)
                            content.extend(chunk)
                        length=reply.headers.get("content-length")
                        if (not content or length is not None and int(length)!=len(content) or not self.owned()):
                            return await _offline(scope,502)(scope,receive,send)
                        started=True
                        await send({"type":"http.response.start","status":200,"headers":raw})
                        return await send({"type":"http.response.body","body":bytes(content)})
                    await send({"type":"http.response.start","status":reply.status_code,"headers":raw})
                    started=True
                    async for chunk in reply.aiter_raw():
                        await send({"type":"http.response.body","body":chunk,"more_body":True})
                    await send({"type":"http.response.body","body":b"","more_body":False})
                finally:
                    await reply.aclose()
        except Exception:
            if started:
                # Never terminate a broken stream as a successful empty body.
                raise RuntimeError("interrupted_test_server_response") from None
            await _offline(scope,502)(scope,receive,send)


class DesktopGateway:
    """One loopback listener for the launcher's entire finite reconnect budget."""

    def __init__(self,port):
        if port not in (18766,18767):
            raise ValueError("invalid_loopback_port")
        self.port=port
        self.current=None
        self.stopped=None
        self._retry=None
        self._lock=threading.Lock()
        self.hosts={(name+":"+str(port)).encode("ascii") for name in ("127.0.0.1","localhost")}

    def check_listener(self):
        if self.stopped is not None and self.stopped.is_set():
            raise RuntimeError("pc_listener_stopped")

    def wait_for_retry(self):
        """Keep the public loopback socket, with no SSH process or timer."""
        with self._lock:
            if self.current is not None or self._retry is not None or self.port!=18766:
                raise RuntimeError("invalid_reconnect_state")
            event=self._retry=threading.Event()
        try:
            while not event.wait(.5):
                self.check_listener()
            self.check_listener()
        finally:
            with self._lock:
                self._retry=None

    def _manual(self):
        with self._lock:
            return self._retry is not None and not self._retry.is_set()

    def _wake(self,scope,headers,host):
        # This endpoint is entirely local. Require an empty same-origin
        # browser request. Never forward it or accept a destination or token.
        def values(name):
            return [v.lower() for k,v in headers if k==name]
        if (self.port!=18766 or scope["method"]!="POST" or scope["raw_path"]!=b"/_pc/reconnect"
                or scope["query_string"] or values(b"origin")!=[b"http://"+host]
                or values(b"sec-fetch-site")!=[b"same-origin"] or values(b"x-ruiyi-retry")!=[b"1"]
                or values(b"content-length")!=[b"0"] or values(b"authorization") or values(b"cookie")
                or any(k.lower()==b"transfer-encoding" for k,v in scope["headers"])):
            return 403
        with self._lock:
            if self._retry is None or self._retry.is_set() or self.current is not None:
                return 409
            self._retry.set()
            return 202

    @contextmanager
    def connected(self,remote,control,forward):
        from v6_pc_direct import _forward_ready

        def owned():
            return (self.current is channel and control.poll() is None and forward.poll() is None
                    and _forward_ready(forward,remote))

        if self.current is not None:
            raise RuntimeError("overlapping_pc_sessions")
        channel=Relay(self.port,remote,owned)
        self.current=channel
        try:
            yield
        finally:
            self.current=None

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http":
            if scope["type"]=="websocket":
                await send({"type":"websocket.close","code":1008})
            return
        try:
            headers=_headers(scope["headers"])
            hosts=[v.lower() for k,v in headers if k==b"host"]
            if len(hosts)!=1 or hosts[0] not in self.hosts or scope["method"] in ("CONNECT","TRACE"):
                raise ValueError("invalid_host")
        except (ValueError,KeyError):
            return await _failed(403)(scope,receive,send)
        # Capture the link once. A delayed request must never be transferred
        # to another forward, whose peer or login may have changed.
        channel=self.current
        if scope["path"]=="/_pc/reconnect":
            return await Response(status_code=self._wake(scope,headers,hosts[0]),
                headers={"Cache-Control":"no-store"})(scope,receive,send)
        if scope["path"]=="/_pc/ready":
            if scope["method"]!="GET" or scope["raw_path"]!=b"/_pc/ready" or scope["query_string"]:
                return await _failed(404)(scope,receive,send)
            try:
                ready=channel is not None and channel.owned()
            except (OSError,RuntimeError):
                ready=False
            state={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"}
            if not ready and self._manual():
                state["X-Ruiyi-Reconnect"]="manual"
            return await Response(status_code=204 if ready else 503,headers=state)(scope,receive,send)
        if channel is None:
            return await _offline(scope,503,manual=self._manual())(scope,receive,send)
        return await channel(scope,receive,send)


@contextmanager
def serve(sock):
    """Keep the local tab available while SSH reconnects on the main thread."""
    import uvicorn

    if sock.getsockname()[0]!="127.0.0.1":
        raise ValueError("loopback_required")
    gateway=DesktopGateway(sock.getsockname()[1])
    server=uvicorn.Server(uvicorn.Config(gateway,proxy_headers=False,access_log=False,log_level="critical",
        lifespan="off",ws="none",timeout_graceful_shutdown=5,server_header=False,date_header=False))
    done=threading.Event()
    gateway.stopped=done

    def run():
        try:
            server.run(sockets=[sock])
        finally:
            done.set()

    thread=threading.Thread(target=run,daemon=True,name="Ruiyi PC")
    thread.start()
    try:
        while not server.started:
            if done.wait(.1):
                raise RuntimeError("pc_listener_failed")
        yield gateway
    finally:
        gateway.current=None
        server.should_exit=True
        thread.join(8)
