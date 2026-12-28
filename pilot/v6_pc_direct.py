"""PC-only PostgreSQL connector to the existing gotonovo test DB via verified OpenSSH."""
from contextlib import contextmanager
import ctypes
import ipaddress
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import time

from v6_deployment import DATABASE,DEPLOYMENT,ENV

LOGIN = 'ruiyi_pc_app'


class SSHExit(RuntimeError):
    """An actual child exit, never a failed application probe."""
    def __init__(self, code):
        super().__init__("ssh_child_exited")
        self.code = code


class Reconnect:
    """One finite budget across control and forwarding failures in an outage."""
    delays = (1, 2, 4, 8, 15, 30, 60)

    def __init__(self, *, review=False):
        self.review = review
        self.attempt = 0
        self.ready_since = None

    def connected(self):
        self.ready_since = time.monotonic()

    def delay(self, failure):
        # OpenSSH reports transport failure as 255. A successful exit, a
        # remote application error or an operator-terminated child must stop.
        if self.review or failure.code != 255:
            raise failure
        if self.ready_since is not None and time.monotonic() - self.ready_since >= 60:
            self.attempt = 0
        self.ready_since = None
        if self.attempt >= len(self.delays):
            raise failure
        self.attempt += 1
        return self.delays[self.attempt-1]


def check_alive(proc):
    code = proc.poll()
    if code is not None:
        raise SSHExit(code)


@contextmanager
def local_socket(port):
    """Claim a loopback address exclusively, never borrow another process's listener."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if os.name == 'nt':
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(('127.0.0.1', port))
        yield sock


def _owns_listener(data, pid, port):
    # MIB_TCPTABLE_OWNER_PID: DWORD count, then six DWORDs per IPv4 listener.
    count, = struct.unpack_from('<I', data)
    row = struct.Struct('<6I')
    if len(data) < 4 + count*row.size:
        raise RuntimeError("invalid_tcp_table")
    found = False
    for index in range(count):
        _, address, network_port, _, _, owner = row.unpack_from(data, 4+index*row.size)
        if socket.ntohs(network_port & 65535) != port or address not in (0, 0x0100007f):
            continue
        if not address or owner != pid:
            raise RuntimeError("local_port_in_use")
        found = True
    return found


def _forward_ready(proc, port):
    # Closing the preflight socket and spawning SSH are not atomic. Check
    # ownership rather than assuming a successful TCP connect identifies SSH.
    query = ctypes.WinDLL('iphlpapi').GetExtendedTcpTable
    size = ctypes.c_uint32()
    buf = None
    for _ in range(4):
        result = query(buf, ctypes.byref(size), 0, socket.AF_INET, 3, 0)
        if result == 0 and buf is not None:
            return _owns_listener(buf.raw, proc.pid, port)
        if result in (258,1460):  # WAIT_TIMEOUT / ERROR_TIMEOUT
            return False
        if result != 122:  # ERROR_INSUFFICIENT_BUFFER
            raise RuntimeError('forward_ownership_unavailable')
        buf = ctypes.create_string_buffer(size.value)
    # Listener inventory changed during the read. Recheck the same process.
    return False


@contextmanager
def forward_link(base, host, port, destination, *, control=None):
    with local_socket(port):
        pass
    if control is not None:
        check_alive(control)
    spec = f'127.0.0.1:{port}:{destination}'
    proc = subprocess.Popen([*base,'-N','-L',spec,host], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        while True:
            if control is not None:
                check_alive(control)
            check_alive(proc)
            try:
                ready = _forward_ready(proc,port)
            except (TimeoutError,subprocess.TimeoutExpired):
                ready = False
            if ready:
                check_alive(proc)
                break
            time.sleep(.2)
        yield proc
    finally:
        # A local stop or loss of the control session ends only our own link.
        if proc.poll() is None:
            proc.terminate()
        proc.wait()


def private_dir():
    if os.name!="nt":
        raise RuntimeError("windows_required")
    return Path(os.environ['LOCALAPPDATA'])/'RuiyiPilot'/'pg-direct'


def windows_blob(content,*,encode):
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_=[('length',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]
    memory=(ctypes.c_ubyte*len(content)).from_buffer_copy(content)
    inp=Blob(len(content),memory)
    out=Blob()
    fn=ctypes.windll.crypt32.CryptProtectData if encode else ctypes.windll.crypt32.CryptUnprotectData
    ok=fn(ctypes.byref(inp),None,None,None,None,1,ctypes.byref(out))
    if not ok:raise RuntimeError("credential_protection_failed")
    try:return ctypes.string_at(out.data,out.length)
    finally:ctypes.windll.kernel32.LocalFree(out.data)


def _base(config):
    import re
    if not isinstance(config,dict) or set(config)!={'endpoint','user','port','identity','known_hosts'}:
        raise RuntimeError('invalid_ssh_configuration')
    if not re.fullmatch(r'[a-zA-Z0-9.][a-zA-Z0-9._-]*',config['endpoint']) or not re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_-]*',config['user']):
        raise RuntimeError('invalid_endpoint')
    if not 0<int(config['port'])<=65535:raise RuntimeError('invalid_ssh_port')
    identity=Path(config['identity']).resolve(strict=True)
    hosts=Path(config['known_hosts']).resolve(strict=True)
    # Resolve junctions and short Windows aliases before comparing the two paths.
    cred_dir=(private_dir().parent/'ssh').resolve(strict=True)
    if (cred_dir!=(private_dir().parent.resolve(strict=True)/'ssh') or
            any(p.parent!=cred_dir or not p.is_file() for p in (identity,hosts)) or identity==hosts):
        raise RuntimeError('private_ssh_directory_required')
    return [str(Path(os.environ['WINDIR'])/'System32'/'OpenSSH'/'ssh.exe'),'-F','NUL','-T',
            '-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','ExitOnForwardFailure=yes',
            '-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=40','-o','ServerAliveInterval=20',
            '-o','ServerAliveCountMax=6','-o','UserKnownHostsFile='+str(hosts),'-i',str(identity),'-p',str(config['port'])]


@contextmanager
def tunnel(*,watch=False):
    # Do not forward to loopback on the remote end. The test cluster uses
    # a separate password-authenticated rule for the non-loopback address.
    cfg=json.loads((private_dir()/'endpoint.json').read_text(encoding='utf-8-sig'))
    base=_base(cfg)
    host=cfg['user']+'@'+cfg['endpoint']
    process_args=dict(stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                      creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    try:
        remote=subprocess.check_output([*base,host,"printf '%s' \"$SSH_CONNECTION\""],
                                       timeout=None if watch else 23,**process_args).decode().split()
    except subprocess.CalledProcessError as exc:
        if watch:
            raise SSHExit(exc.returncode) from None
        raise
    endpoint=ipaddress.ip_address(remote[2])
    if endpoint.version!=4 or endpoint.is_loopback or endpoint.is_unspecified:
        raise RuntimeError('database_endpoint_unknown')
    with local_socket(0) as s:
        port=s.getsockname()[1]
    if watch:
        with forward_link(base,host,port,f'{endpoint}:5432') as proc:
            yield port,proc
        return
    # The client is local to this process, with no exposed database listener
    # outside the PC. The server still enforces database/user authentication.
    proc=subprocess.Popen([*base,'-N','-L',f'127.0.0.1:{port}:{endpoint}:5432',host],
                          stdout=subprocess.DEVNULL,**process_args)
    try:
        end=time.monotonic()+17
        while proc.poll() is None and time.monotonic()<end:
            try:
                with socket.create_connection(('127.0.0.1',port),.25):
                    break
            except OSError:time.sleep(.2)
        else:raise RuntimeError('postgres_tunnel_unavailable')
        yield port
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill();proc.wait()


@contextmanager
def direct(*,password=None,bootstrap=False,watch=False):
    import psycopg
    if password is None:
        password=windows_blob((private_dir()/'credential.bin').read_bytes(),encode=False).decode('utf8')
    if not password:raise RuntimeError('missing_credential')
    with (tunnel(watch=True) if watch else tunnel()) as link:
        port,proc=link if watch else (link,None)
        dsn=psycopg.conninfo.make_conninfo(host='127.0.0.1',port=port,dbname=DATABASE,user=LOGIN,
            password=password,sslmode='disable',application_name='ruiyi-pc',connect_timeout=40 if watch else 8,
            require_auth='scram-sha-256')
        env=dict(RUIYI_STORAGE_BACKEND='v6_pg',RUIYI_V6_STAGE='preview',RUIYI_V6_STORE='GOTONOVO-US',
                 RUIYI_V6_DSN=dsn)
        env[ENV]=DEPLOYMENT
        from v6_store import connect
        original={k:os.environ.get(k) for k in env}
        try:
            os.environ.update(env)
            with connect() as con:
                ok=con.execute("""SELECT current_database()='ruiyi' AND current_user='ruiyi_pc_app'
                       AND inet_server_port()=5432 AND current_setting('port')='5432'
                       AND NOT (inet_server_addr() << inet '127.0.0.0/8')
                       AND NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)""").fetchone()
                if ok!=(True,):raise RuntimeError('not_designated_database')
                if not bootstrap:
                    from v6_context import current
                    current(con)
            yield proc
        except psycopg.OperationalError:
            if proc is not None and proc.poll()==255:
                raise SSHExit(255) from None
            raise
        finally:
            for k,v in original.items():
                if v is None:os.environ.pop(k,None)
                else:os.environ[k]=v


def enroll(password):
    with direct(password=password,bootstrap=True):
        path=private_dir()/'credential.bin'
        data=windows_blob(password.encode('utf-8'),encode=True)
        if windows_blob(data,encode=False)!=password.encode('utf-8'):raise RuntimeError('credential_mismatch')
        with path.open('xb') as f:f.write(data)
    print('authenticated',DATABASE,'encrypted_at_rest')


if __name__=='__main__':
    try:
        if sys.argv[1:]==['enroll']:
            from getpass import getpass
            enroll(getpass('PostgreSQL password: '))
        elif sys.argv[1:]==['check']:
            with direct():
                from v6_store import connect
                from v6_context import current
                with connect() as db:print('connected',DATABASE,current(db)['release_id'])
        else:raise SystemExit('choose check or enroll')
    except Exception as e:
        print('unavailable',type(e).__name__,getattr(e,'sqlstate',None))
        raise SystemExit(2)
