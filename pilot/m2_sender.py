"""Only this separate systemd worker can deliver. No login, web pool or supplier clients."""
import logging
import os
from pathlib import Path
import signal
import sys
from threading import Event
from time import monotonic

import psycopg
from psycopg_pool import ConnectionPool

from m2_common import now
from m2_delivery import session,step
from m2_dingtalk import DingTalk,Host
from m2_queue import heartbeat,plan
from m2_shutdown import stop

DSN="host=/tmp port=5432 dbname=ruiyi user=ruiyi_alert_sender_login connect_timeout=4"
GATE=Path("/opt/ruiyi/state/gate")
CURRENT=Path("/opt/ruiyi/current")
EXIT=Event()


def writable():
    try:
        return (not EXIT.is_set() and GATE.read_bytes()==b"writable"
                and CURRENT.resolve(strict=True)==Path(__file__).resolve().parent)
    except OSError:
        return False


def identity(db):
    if db.execute("""SELECT current_database()='ruiyi' AND session_user='ruiyi_alert_sender_login'
      AND inet_server_addr() IS NULL AND current_setting('server_version_num')::integer/10000=18
      AND NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname=session_user""").fetchone()!=(True,):
        raise RuntimeError("sender identity")


def shutdown():
    with psycopg.connect(DSN) as db:
        identity(db)
        db.execute("SET LOCAL statement_timeout='10s'")
        db.execute("SET LOCAL ROLE ruiyi_alert_sender")
        stop(db)


def run(host,once=False):
    transport=DingTalk(host)
    with ConnectionPool(DSN,min_size=1,max_size=2,timeout=3,max_waiting=2,
                        kwargs={"autocommit":True,"application_name":"ruiyi-alert-sender"},
                        configure=identity,open=False) as pool:
        deadline=0
        failures=0
        while not EXIT.is_set():
            try:
                if not writable() or os.environ.get("RUIYI_ALERT_MAX_MODE","OFF")!=host.mode:
                    with session(pool) as db:
                        stop(db)
                    return
                if monotonic()>=deadline:
                    with session(pool) as db:
                        heartbeat(db,host,now(db))
                    deadline=monotonic()+60
                if host.mode!="OFF":
                    with session(pool) as db:
                        plan(db,host,now(db))
                    for _ in range(10):
                        if not writable() or monotonic()>=deadline:
                            break
                        if not step(pool,host,transport,allowed=writable):
                            break
                failures=0
            except Exception:
                # Never log provider payloads, database connection info or exception strings.
                print("notification worker temporarily unavailable",file=sys.stderr,flush=True)
                failures=min(4,failures+1)
                if once:
                    raise RuntimeError("worker not ready") from None
            if once:
                return
            EXIT.wait(max(.1,min(10*2**failures,deadline-monotonic() if deadline else 10)))


def main(args):
    if args not in ([],["--stop"],["--once"]):
        return 2
    for name in ("httpx","httpcore","psycopg","psycopg.pool","asyncio"):
        logging.getLogger(name).disabled=True
    signal.signal(signal.SIGTERM,lambda *_:EXIT.set())
    signal.signal(signal.SIGINT,lambda *_:EXIT.set())
    try:
        if args==["--stop"]:
            shutdown()
        else:
            try:
                host=Host.load()
            except Exception:
                shutdown()
                return 2
            run(host,args==["--once"])
        return 0
    except Exception:
        print("notification service unavailable",file=sys.stderr)
        return 1


if __name__=="__main__":
    sys.exit(main(sys.argv[1:]))
