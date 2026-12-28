"""One isolated rollback drill. Launch a private proxy, never signal the system Nginx master."""
from contextlib import ExitStack,contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess as sp
import sys
import time

import httpx

import w6_release as release

BASE="/api/v2/"
USERS=BASE+"admin/rbac/users"


def require(ok,msg):
    if not ok:
        raise RuntimeError(msg)


def atom(path,text):
    temp=path.with_name(".tmp-"+secrets.token_hex(8))
    with temp.open("x") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp,path)


def address(port):
    return "http://127.0.0.1:"+str(port)


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]


def startup_error(root,child):
    # Never ship private stderr, URLs, file names or request headers to the client.
    errors=b""
    for file in (root/"run.log",root/"logs"/"dr.log"):
        if file.is_file():
            with file.open("rb") as stream:
                stream.seek(max(0,file.stat().st_size-8192))
                errors+=stream.read(8192).lower()
    category=next((code for code in (b"resty.core",b"permission denied",b"unknown directive",
        b"address already in use",b"no such file",b"application startup failed",b"modulenotfounderror")
        if code in errors),b"unknown")
    return "private worker exit %s (%s)"%(child.returncode,category.decode())


def wait_for(child,target,folder,version=None):
    deadline=time.monotonic()+22
    with httpx.Client(trust_env=False,timeout=2,headers={"Connection":"close"}) as client:
        while time.monotonic()<deadline:
            if child.poll() is not None:
                raise RuntimeError(startup_error(folder,child))
            try:
                r=client.get(address(target)+"/login")
                if r.status_code==200 and (not version or r.headers.get("X-Release")==version):
                    return
            except httpx.HTTPError:
                pass
            time.sleep(.08)
    raise RuntimeError("worker not ready")


@contextmanager
def process(cmd,folder,env):
    with (folder/"run.log").open("ab") as log:
        child=sp.Popen(cmd,env=env,cwd=folder,stderr=log,stdout=log,stdin=sp.DEVNULL)
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=12)
                except sp.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=10)


def nginx_config(root,public):
    conf=root/"nginx.conf"
    (root/"logs").mkdir()
    # This host's Nginx links ngx_http_lua. An independent prefix cannot inherit
    # the main configuration's Lua path, and must never include its virtual hosts.
    flags=sp.run(["/usr/bin/nginx","-V"],capture_output=True,check=True,timeout=8).stderr
    modules=""
    if re.search(rb"(?:lua_nginx_module|lua-nginx-module)",flags):
        library=Path("/www/server/nginx/lib/lua")
        core=library/"resty/core.lua"
        require(core.resolve(strict=True)==core and core.stat().st_uid==0 and
                not core.stat().st_mode & 0o022,"untrusted Nginx module")
        modules=f'lua_package_path "{library}/?.lua;;";'
    atom(conf,f"""daemon off;
worker_processes 1;
pid {root}/dr.pid;
error_log {root}/logs/dr.log warn;
events {{ worker_connections 96; }}
http {{
    {modules}
    access_log off;
    client_body_temp_path {root}/body;
    proxy_temp_path {root}/proxy;
    fastcgi_temp_path {root}/fastcgi;
    scgi_temp_path {root}/scgi;
    uwsgi_temp_path {root}/uwsgi;
    server {{
        listen 127.0.0.1:{public};
        location / {{
            proxy_set_header Host $http_host;
            proxy_set_header X-Forwarded-For "";
            proxy_set_header X-Forwarded-Proto "";
            proxy_http_version 1.1;
            proxy_intercept_errors off;
            proxy_buffering off;
            include {root}/current/upstream.conf;
        }}
    }}
}}
""")
    return ["/usr/bin/nginx","-p",str(root)+"/","-c",str(conf),"-e","stderr"]


def session(client,secret):
    resp=client.post(BASE+"auth/login",json={"username":"shc","password":secret})
    require(resp.status_code==200,"warm login")
    client.headers["X-CSRF-Token"]=resp.json()["csrf_token"]
    require(client.get(USERS).status_code==200,"warm role")
    require(client.get(BASE+"operations/context").status_code==200,"warm context")


def drill(root,current,previous,secret,emit,external):
    require(os.geteuid()!=0 and os.getenv("W6_ISOLATED")=="1" and root.resolve()==root and
            root.is_relative_to(Path("/dev/shm")) and root.name=="ruiyi","unsafe drill")
    require(current.name.startswith("w6-") and previous.name.startswith("w5-secure-ro-"),"wrong releases")
    gate=root/"gate"
    atom(gate,"writable")
    with ExitStack() as stack:
        clients=[]
        for folder in (current,previous):
            private=port()
            cfg=dict(os.environ,RUIYI_WRITE_GATE_FILE=str(gate),RUIYI_READ_ONLY=str(int(folder==previous)))
            for key in ("W6_ADMIN_PASSWORD","RUIYI_V6_INTEGRATION_DSN","PRIVATE_REDIS_BINARY"):
                cfg.pop(key,None)
            backend=stack.enter_context(process([sys.executable,"-B","-m","uvicorn","w6_launch:app",
                "--host","127.0.0.1","--port",str(private),"--no-proxy-headers","--no-access-log",
                "--log-level","warning","--lifespan","on"],folder,cfg))
            wait_for(backend,private,folder)
            url=address(private)
            atom(folder/"upstream.conf",f"proxy_pass {url};\nadd_header X-Release {folder.name} always;\n")
            client=stack.enter_context(httpx.Client(base_url=url,trust_env=False,headers={"Origin":url},timeout=8))
            session(client,secret)
            clients.append(client)
        release.select(current,root)
        public=port()
        cmd=nginx_config(root,public)
        validation=sp.run([*cmd,"-t"],capture_output=True,timeout=8,stdin=sp.DEVNULL)
        if validation.returncode:
            with (root/"run.log").open("ab") as log:
                log.write(validation.stderr)
            raise RuntimeError(startup_error(root,validation))
        master=stack.enter_context(process(cmd,root,dict(os.environ)))
        wait_for(master,public,root,current.name)
        require(int((root/"dr.pid").read_text())==master.pid,"private master")
        emit("browser",dict(port=public,current=current.name,previous=previous.name))
        require(external()=="ready","external not ready")
        started=time.monotonic()
        marks={}
        def window(offset):
            remaining=started+offset-time.monotonic()
            if remaining>0:
                time.sleep(remaining)
        def mark(key):
            marks[key]=round(time.monotonic()-started,6)
            emit("phase",{key:marks[key]})
        atom(gate,"readonly")
        marks["write_checks"]=[c.post(USERS,json={}).status_code for c in clients]
        require(marks["write_checks"]==[503,503],"both writers must stop")
        mark("frozen_s")
        window(10)
        release.select(previous,root)
        mark("link_s")
        window(25)
        sp.run([*cmd,"-t"],capture_output=True,check=True,timeout=8,stdin=sp.DEVNULL)
        require(master.poll() is None and int((root/"dr.pid").read_text())==master.pid,"master changed")
        master.send_signal(signal.SIGHUP)
        wait_for(master,public,root,previous.name)
        mark("reload_s")
        window(40)
        emit("switched",dict(previous=previous.name))
        accepted=external()=="passed"
        mark("external_s")
        marks["ok"]=(accepted and marks["frozen_s"]<=10 and marks["link_s"]<=25 and
                      marks["reload_s"]<=40 and marks["external_s"]<=60)
        emit("rollback",marks)
