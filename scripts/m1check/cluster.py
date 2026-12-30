"""Disposable identities. All database traffic stays on a fresh PG18 loopback instance."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import os
import secrets
import socket
import subprocess
import sys
import time
from tempfile import NamedTemporaryFile

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

import seed

ROOT=Path(__file__).resolve().parents[2]
PILOT=ROOT/"pilot"
HERE=Path(__file__).resolve().parent
PG=Path(os.environ["LOCALAPPDATA"])/"Ruiyi/pg18-bench/20261214/pgsql/bin"
HOST="127.0.0.1"
DB="test_m1"


def port():
    with socket.socket() as sock:
        sock.bind((HOST,0))
        n=sock.getsockname()[1]
    if n in (5432,55471):
        return port()
    return n


def clean_env():
    return {k:v for k,v in os.environ.items() if not k.upper().startswith(("PG","RUIYI","W6_","M1_"))}


def pg(program,*args,stdin=None):
    if program=="pg_ctl":
        subprocess.run([str(PG/"pg_ctl.exe"),*map(str,args)],timeout=95,check=True,
                       env=clean_env(),stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        return
    result=subprocess.run([str(PG/(program+".exe")),*map(str,args)],timeout=100,capture_output=True,
                        env=clean_env(),input=stdin,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError(program+" "+result.stderr.decode("utf8","replace")[-600:])


@contextmanager
def instance(directory):
    home=directory/"pg18"
    if home.exists() or directory in ROOT.parents or ROOT in directory.parents:
        raise RuntimeError("requires a fresh isolated destination")
    n=port()
    pw=secrets.token_urlsafe(36)
    admin=make_conninfo(host=HOST,port=n,dbname="postgres",user="postgres",password=pw,connect_timeout=5)
    # Windows PG18 opens "-" as a literal filename. Keep this generated, local test bootstrap
    # outside the evidence pack and dispose of it before the server can accept a connection.
    with NamedTemporaryFile(mode="w",encoding="ascii",delete_on_close=False) as bootstrap:
        bootstrap.write(pw+"\n")
        bootstrap.close()
        pg("initdb","-D",home,"-U","postgres","--auth=scram-sha-256","--pwfile="+bootstrap.name,
           "--no-sync","--locale=C","--encoding=UTF8")
    flags=f"-p {n} -h {HOST} -c max_connections=85 -c timezone=UTC -c jit=off -c log_min_error_statement=panic"
    pg("pg_ctl","-D",home,"-l",directory/"pg.log","-o",flags,"-w","start")
    try:
        with psycopg.connect(admin,autocommit=True) as conn:
            location=conn.execute("SHOW data_directory").fetchone()[0]
            assert home.samefile(location)
            conn.execute("CREATE DATABASE test_m1")
        owner=make_conninfo(admin,dbname=DB)
        accounts={a:secrets.token_urlsafe(24) for a in ("admin","operator","viewer")}
        login={}
        with psycopg.connect(owner,autocommit=True) as conn:
            for r in ("ruiyi_pc_app","ruiyi_web_reader","m1_evaluator"):
                key=secrets.token_urlsafe(32)
                conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                    sql.Identifier(r),sql.Literal(key)))
                login[r]=make_conninfo(owner,user=r,password=key)
            families=seed.install(conn,accounts)
        yield SimpleNamespace(owner=owner,reader=login["ruiyi_web_reader"],app=login["ruiyi_pc_app"],
                 evaluator=login["m1_evaluator"],accounts=accounts,families=families,out=directory)
    finally:
        pg("pg_ctl","-D",home,"-m","fast","-w","stop")


@contextmanager
def serve(env,pilot,*,extension,tag,old_dist=None):
    n=port()
    url=f"http://{HOST}:{n}"
    options=dict(clean_env(),M1_PORT=str(n),M1_EVIDENCE_DIR=str(env.out),RUIYI_V6_DSN=env.app,
                 RUIYI_W5_DSN=env.reader,PYTHONUTF8="1",RUIYI_M1_ENABLED="1" if extension else "0",
                 RUIYI_M2_ENABLED="1" if extension and not old_dist else "0")
    if old_dist:
        options["M1_DIST"]=str(old_dist)
    log=env.out/(tag+".log")
    with log.open("wb") as stream:
        process=subprocess.Popen([sys.executable,"-B",str(HERE/"serve.py")],env=options,cwd=pilot,
                 stdout=stream,stderr=stream,stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            with httpx.Client(timeout=2,trust_env=False) as client:
                for _ in range(150):
                    if process.poll() is not None:
                        raise RuntimeError("gateway did not start: "+tag)
                    try:
                        if client.get(url+"/login").status_code==200:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(.18)
                else:
                    raise RuntimeError("gateway not ready: "+tag)
            yield url
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=20)
