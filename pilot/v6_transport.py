"""Use the configured egress for a single read-only worker. No global proxy or auth logs."""
from contextlib import contextmanager
import ipaddress
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time

import httpx
from lingxing_local_sync import verify_egress
from lingxing_openapi_probe import OPENAPI_ENV_KEYS, TOKEN_PATH, OpenApi
from lx_collect_routes import PATHS
from v6_metrics import InvalidEvidence, PERFORMANCE

TOOLBOX="toolbox.lingxing.com"
OPENAPI="openapi.lingxing.com"
ROUTES=frozenset(PATHS.values())|{PERFORMANCE,TOKEN_PATH}


class ReadTransport(httpx.HTTPTransport):
    def __init__(self,ports=None,permit=None):
        super().__init__(verify=True,trust_env=False,retries=0)
        self.ports=ports
        self.permit=permit

    def handle_request(self,request):
        original=request.url
        host=original.host
        if (original.scheme!="https" or original.port not in (None,443) or original.userinfo or
            not ((request.method=="GET" and host==TOOLBOX and original.path=="/api/getIp") or
                 (request.method=="POST" and host==OPENAPI and original.path in ROUTES))):
            raise InvalidEvidence("unexpected_network_destination")
        if self.permit is not None and host==OPENAPI and original.path!=TOKEN_PATH:
            self.permit()
        if self.ports is None:
            return super().handle_request(request)
        request.url=original.copy_with(host="127.0.0.1",port=self.ports[host])
        request.headers["Host"]=host
        request.extensions["sni_hostname"]=host
        try:
            return super().handle_request(request)
        finally:
            request.url=original


def _ports():
    with socket.socket() as first,socket.socket() as second:
        first.bind(("127.0.0.1",0))
        second.bind(("127.0.0.1",0))
        return {OPENAPI:first.getsockname()[1],TOOLBOX:second.getsockname()[1]}


@contextmanager
def tunnel(settings):
    """Use pinned OpenSSH. The password only crosses anonymous stdin and a private local socket."""
    host,port,user,pin,secret=(settings[k] for k in ("host","port","user","known_hosts","password"))
    if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.\-]{0,252}",host) or
        not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9.\-]{0,63}",user) or not 1<=int(port)<=65535 or
        not pin.strip() or len(pin)>65536 or not secret or "\n" in secret or "\r" in secret):
        raise InvalidEvidence("invalid_relay_config")
    ports=_ports()
    with tempfile.TemporaryDirectory(prefix="lx-",dir="/tmp") as private,socket.socket(socket.AF_UNIX) as sock:
        root=Path(private)
        hosts=root/"pinned"
        hosts.write_text(pin,encoding="utf8")
        hosts.chmod(0o600)
        ask=root/"ask"
        ask.write_text("""#!/usr/bin/python3
import socket,sys,os
with socket.socket(socket.AF_UNIX) as c:
    c.connect(os.path.join(os.path.dirname(__file__),"p"))
    sys.stdout.buffer.write(c.recv(8192))
""",encoding="utf8")
        ask.chmod(0o700)
        sock.bind(str(root/"p"))
        sock.listen(1)
        sock.settimeout(.20)
        control=root/"control"
        args=["/usr/bin/ssh","-F","/dev/null","-M","-S",str(control),"-NT","-p",str(int(port)),
              "-o","ExitOnForwardFailure=yes","-o","StrictHostKeyChecking=yes",
              "-o","GlobalKnownHostsFile=/dev/null","-o","UserKnownHostsFile="+str(hosts),
              "-o","ConnectTimeout=15","-o","NumberOfPasswordPrompts=1",
              "-o","PreferredAuthentications=password","-o","PubkeyAuthentication=no",
              "-o","UpdateHostKeys=no","-o","ServerAliveInterval=20","-o","ServerAliveCountMax=3"]
        for domain,local in ports.items():
            args.extend(["-L",f"127.0.0.1:{local}:{domain}:443"])
        args.append(user+"@"+host)
        env=dict(PATH="/usr/bin:/bin",DISPLAY=":0",SSH_ASKPASS_REQUIRE="force",SSH_ASKPASS=str(ask))
        proc=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL,env=env,start_new_session=True)
        try:
            deadline=time.monotonic()+25
            used=False
            while not control.exists():
                if proc.poll() is not None or time.monotonic()>=deadline:
                    raise InvalidEvidence("relay_not_available")
                if used:
                    time.sleep(.1)
                    continue
                try:
                    c,_=sock.accept()
                except socket.timeout:
                    continue
                with c:
                    c.sendall((secret+"\n").encode())
                    used=True
            sock.close()
            yield ports
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


@contextmanager
def api_session(connector,egress,sid,*,relay=None,permit=None):
    from contextlib import nullcontext
    if connector not in ("direct","relay") or (connector=="relay")!=(relay is not None):
        raise InvalidEvidence("missing_explicit_connector")
    app,secret,account=(os.environ.get(key,"") for key in OPENAPI_ENV_KEYS)
    if not app or not secret or str(sid)!=account:
        raise InvalidEvidence("invalid_api_account")
    expected=str(ipaddress.IPv4Address(egress))
    context=tunnel(relay) if relay is not None else nullcontext()
    with context as ports:
        with httpx.Client(transport=ReadTransport(ports,permit),timeout=httpx.Timeout(30,connect=9),
                          trust_env=False, follow_redirects=False) as client:
            verify_egress(client,expected)
            yield OpenApi(client,app,secret)
