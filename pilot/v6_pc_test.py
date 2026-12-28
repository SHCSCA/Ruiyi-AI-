"""Private PC session served on the PostgreSQL host. No public listener or stored credentials."""
from __future__ import annotations

import ipaddress
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

from v6_deployment import DATABASE, DEPLOYMENT, ENV
from v6_pc_direct import (LOGIN, Reconnect, SSHExit, _base, check_alive,
                          forward_link, local_socket, private_dir, windows_blob)


def backend():
    """Only invoked by the pinned SSH transport as the unprivileged test service."""
    import psycopg
    import pwd
    import resource
    import uvicorn
    if pwd.getpwuid(os.geteuid()).pw_name != 'ruiyi-pilot':
        raise RuntimeError('service_identity_required')
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    server_address = ipaddress.IPv4Address(os.environ['SSH_CONNECTION'].split()[2])
    if server_address.is_loopback or server_address.is_unspecified or server_address.is_multicast:
        raise RuntimeError('invalid_server_endpoint')
    # One line over anonymous SSH stdin. Never log it or pass it as an argument.
    data = sys.stdin.buffer.readline(1024)
    if not data.endswith(b'\n') or len(data) < 16:
        raise RuntimeError('missing_confirmation')
    secret = data[:-1].decode('utf8')
    dsn = psycopg.conninfo.make_conninfo(host=str(server_address), port=5432, user=LOGIN,
            dbname=DATABASE, password=secret, connect_timeout=6, require_auth='scram-sha-256',
            application_name='ruiyi-pc-hosted', sslmode='disable')
    os.environ.update(RUIYI_V6_DSN=dsn, RUIYI_STORAGE_BACKEND='v6_pg', RUIYI_V6_STAGE='preview',
                      RUIYI_V6_STORE='GOTONOVO-US',RUIYI_V6_PC_FAST='1')
    os.environ[ENV] = DEPLOYMENT
    os.environ["RUIYI_W5_DSN"] = "host=/tmp port=5432 dbname=ruiyi user=ruiyi_web_reader"
    import v6_focus
    v6_focus.require_private_roster()
    v6_focus.enable(independent=True)
    from v6_context import current
    from v6_store import connect
    import v6_auth
    with connect() as db:
        if (db.info.dbname != DATABASE or db.info.port != 5432 or db.info.user != LOGIN
                or current(db)['stage'] != 'preview'):
            raise RuntimeError('unexpected_database')
        hosted=db.execute("SELECT inet_client_addr()=inet_server_addr()").fetchone()==(True,)
    v6_auth.check_schema()
    with tempfile.TemporaryDirectory(prefix='ruiyi-local-') as temp, socket.socket() as listener:
        signing = Path(temp) / 'session'
        with signing.open('xb') as out:
            out.write(secrets.token_hex(32).encode('ascii'))
        os.environ['RUIYI_PILOT_AUTH_KEY_FILE'] = str(signing)
        from app import app
        app.state.pc_session_scope = 'hosted'
        app.state.pc_on_pg_host=hosted
        listener.bind(('127.0.0.1', 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        srv = uvicorn.Server(uvicorn.Config(app, workers=1, log_level='warning',
                             proxy_headers=False, access_log=False, timeout_graceful_shutdown=10))

        def shutdown_on_disconnect():
            # Only an SSH child owns this pipe. Its closure ends the private session.
            import select
            select.select([sys.stdin], [], [])
            srv.should_exit = True

        threading.Thread(target=shutdown_on_disconnect, daemon=True).start()
        print(port, flush=True)
        srv.run(sockets=[listener])


def _wait_child(proc):
    # Keep Ctrl+C responsive even on Windows. A timeout is not an exit.
    while True:
        try:
            return proc.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            continue


def _remote_port(proc):
    line = []
    ready = threading.Event()

    def receive():
        try:
            line.append(proc.stdout.readline(12))
        except OSError:
            pass
        finally:
            ready.set()

    # Remote initialization may be slow after a PC resumes. Do not replace
    # or terminate the live backend because a startup timer has elapsed.
    threading.Thread(target=receive, daemon=True).start()
    while not ready.wait(.25):
        check_alive(proc)
    if not line or not line[0]:
        raise SSHExit(_wait_child(proc))
    raw=line[0].strip()
    if not line[0].endswith(b'\n') or not raw.isdigit() or not 1024 < int(raw) < 65536:
        raise RuntimeError('invalid_server_response')
    return int(raw)


@contextmanager
def _desktop(port):
    from v6_pc_relay import serve
    with local_socket(port) as listener,serve(listener) as gateway:
        yield gateway


def _forward_session(args,host,port,proc,remote_port,reconnect,*,gateway=None):
    while True:
        check_alive(proc)
        try:
            private=port
            if gateway is not None:
                with local_socket(0) as candidate:
                    private=candidate.getsockname()[1]
            with forward_link(args,host,private,f'127.0.0.1:{remote_port}',control=proc) as forward, \
                    (gateway.connected(private,proc,forward) if gateway is not None else nullcontext()):
                check_alive(proc)
                reconnect.connected()
                origin='localhost' if reconnect.review else '127.0.0.1'
                print(f'Ruiyi PC  http://{origin}:{port}/workbench  |  PostgreSQL ruiyi', flush=True)
                while True:
                    check_alive(proc)
                    check_alive(forward)
                    if gateway is not None:
                        gateway.check_listener()
                    time.sleep(.5)
        except SSHExit as failure:
            if failure.code != 255:
                raise
            # A failed port forward alone does not invalidate the remote
            # backend, its signing key or the authenticated browser session.
            check_alive(proc)
            time.sleep(reconnect.delay(failure))


def _host_session(args,host,remote,port,reconnect,*,gateway=None):
    if gateway is None:
        with local_socket(port):
            pass
    else:
        gateway.check_listener()
    secret = windows_blob((private_dir() / 'credential.bin').read_bytes(), encode=False)
    if not secret or b'\n' in secret or b'\r' in secret:
        raise RuntimeError('credential_unavailable')
    proc = subprocess.Popen([*args,host,remote],stdout=subprocess.PIPE,stdin=subprocess.PIPE,
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),stderr=subprocess.DEVNULL)
    try:
        try:
            proc.stdin.write(secret+b'\n')
            proc.stdin.flush()
        except BrokenPipeError:
            raise SSHExit(_wait_child(proc)) from None
        del secret
        _forward_session(args,host,port,proc,_remote_port(proc),reconnect,gateway=gateway)
    finally:
        # EOF is the remote server's normal shutdown signal. Do not start a
        # replacement while the old control process still owns the session.
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            _wait_child(proc)
        finally:
            proc.stdout.close()


def client(*,review=False,local_code=False):
    from v6_pc_lifetime import bind_child_lifetime
    bind_child_lifetime()
    cfg = json.loads((private_dir() / 'endpoint.json').read_text(encoding='utf-8-sig'))
    args = _base(cfg)
    host = cfg['user']+'@'+cfg['endpoint']
    local_port=18767 if review else 18766
    remote = ('cd /data/ruiyi-pc-v823/pilot && exec runuser -u ruiyi-pilot -- '
              'env -i PATH=/usr/bin:/bin LANG=C.UTF-8 TMPDIR=/data/ruiyi-pc-v823/tmp SSH_CONNECTION="$SSH_CONNECTION" '
              '/opt/ruiyi-pilot/.venv/bin/python -B v6_pc_test.py --server')
    reconnect=Reconnect(review=review)
    with (_desktop(local_port) if local_code else nullcontext()) as gateway:
        while True:
            try:
                return _host_session(args,host,remote,local_port,reconnect,gateway=gateway)
            except SSHExit as failure:
                if failure.code == 0:
                    return
                try:
                    wait=reconnect.delay(failure)
                except SSHExit:
                    if review or gateway is None or failure.code!=255 or reconnect.attempt<len(reconnect.delays):
                        raise
                    # The previous control and forward have both exited. Only
                    # a deliberate click may start another finite attempt.
                    gateway.wait_for_retry()
                    reconnect=Reconnect()
                else:
                    time.sleep(wait)


if __name__ == '__main__':
    try:
        if os.name == 'nt' and sys.argv[1:] in ([],['--review']):
            client(review=bool(sys.argv[1:]),local_code=True)
        elif os.name == 'posix' and sys.argv[1:] == ['--server']:
            backend()
        else:
            raise SystemExit(2)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print('Workstation unavailable.', type(exc).__name__, getattr(exc, 'sqlstate', None), file=sys.stderr)
        raise SystemExit(1)
