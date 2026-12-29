"""D0-only service. No listening TCP socket. Both timer and web use this same admission path."""
import json
import math
import os
from pathlib import Path
import socket
import socketserver
import struct
import sys
import threading
import time

from v6_metrics import PT,InvalidEvidence
from v6_store import connect
from w3_identity import STORE
from w10_refresh import command,SOCKET

COOLDOWN=180
LOCK="ruiyi:gotonovo-us:today-only:v1"
OWNER="host=/tmp port=5432 dbname=ruiyi user=ruiyi application_name=w10-today connect_timeout=5"
DDL="""
CREATE TABLE IF NOT EXISTS v6.focus_refresh_guard (
    store_id text PRIMARY KEY CHECK(store_id='GOTONOVO-US'),
    initiated_at timestamptz NOT NULL, last_success timestamptz, state text NOT NULL
        CHECK(state IN ('started','unavailable','updated')), release_id bigint,
    origin text NOT NULL CHECK(origin IN ('manual','timer'))
);
REVOKE ALL ON v6.focus_refresh_guard FROM PUBLIC,ruiyi_web_reader,ruiyi_pc_app;
"""
REASON={
    "projection_capacity":"capacity","awaiting_daily_close":"cutover","projection_pending":"pending",
    "openapi_rate_limited":"throttled","intraday_day_changed":"cutover",
}


def delay(now,stamp):
    if stamp is None:
        return 0
    if now<stamp:
        raise InvalidEvidence("invalid_clock")
    return max(0,math.ceil(COOLDOWN-(now-stamp).total_seconds()))


def admit(db,origin):
    # This durable reservation survives a worker crash and is never cleared on a network failure.
    clock,source_time,last,attempt,success,state=db.execute("""
        SELECT clock_timestamp(),m.product_received_at,m.last_day,g.initiated_at,
               g.last_success,g.state
          FROM (SELECT product_received_at,last_day,store_id
                  FROM v6.focus_manifest WHERE store_id=%s ORDER BY release_id DESC LIMIT 1) m
          LEFT JOIN v6.focus_refresh_guard g USING(store_id)""",(STORE,)).fetchone()
    today=clock.astimezone(PT).date()
    if last!=today:
        return dict(status="unavailable",reason="cutover")
    wait=delay(clock,max(source_time,success or source_time))
    if wait:
        return dict(status="cooldown",retry_after_seconds=wait)
    if state!="updated" and delay(clock,attempt):
        return dict(status="unavailable",retry_after_seconds=delay(clock,attempt))
    db.execute("""INSERT INTO v6.focus_refresh_guard(store_id,initiated_at,state,origin)
              VALUES(%s,clock_timestamp(),'started',%s)
              ON CONFLICT(store_id) DO UPDATE SET initiated_at=excluded.initiated_at,
                    state=excluded.state,origin=excluded.origin""",(STORE,origin))
    return None


def once(db,origin,fetch):
    if origin not in ("manual","timer") or not db.autocommit or int(db.info.transaction_status)!=0:
        raise ValueError("unexpected entry")
    if db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(LOCK,)).fetchone()!=(True,):
        return dict(status="running")
    try:
        # The original hourly product collector already owns this lock when collecting D0.
        from v6_focus_job import LOCK as hourly
        if db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(hourly,)).fetchone()!=(True,):
            return dict(status="running")
        try:
            with db.transaction():
                result=admit(db,origin)
            if result:
                return result
            try:
                result=fetch(db)
                rid=result["release_id"]
                db.execute("""UPDATE v6.focus_refresh_guard SET state='updated',last_success=clock_timestamp(),
                          release_id=%s WHERE store_id=%s""",(rid,STORE))
                return dict(status="updated",release_id=rid,published_at=result["published_at"].isoformat())
            except Exception as exc:
                if not db.closed:
                    db.execute("UPDATE v6.focus_refresh_guard SET state='unavailable' WHERE store_id=%s",(STORE,))
                import traceback
                reason=str(exc) if isinstance(exc,InvalidEvidence) else ""
                print(json.dumps(dict(event="held",kind=type(exc).__name__,sqlstate=getattr(exc,"sqlstate",None),
                     reason=reason if reason.replace("_","").isalnum() and len(reason)<67 else "",
                     frames=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)[-7:]])),
                     flush=True)
                return dict(status="unavailable",reason=REASON.get(reason,"upstream"),retry_after_seconds=COOLDOWN)
        finally:
            if not db.closed:
                db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(hourly,))
    finally:
        if not db.closed:
            db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",(LOCK,))


class Gate:
    def __init__(self,operation):
        self.operation=operation
        self.lock=threading.Lock()

    def result(self,origin):
        if not self.lock.acquire(blocking=False):
            return dict(status="running")
        try:
            return self.operation(origin)
        finally:
            self.lock.release()


class Handler(socketserver.StreamRequestHandler):
    timeout=3
    def handle(self):
        peer=self.request.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i"))
        if struct.unpack("3i",peer)[1]!=os.geteuid():
            return
        name=self.rfile.readline(16)
        if name not in (b"manual\n",b"timer\n"):
            return
        origin=name.strip().decode("ascii")
        started=time.monotonic()
        try:
            result=self.server.gate.result(origin)
        except Exception as exc:
            print(json.dumps(dict(event="guard_error",kind=type(exc).__name__)),flush=True)
            result=dict(status="unavailable")
        elapsed=round(time.monotonic()-started,3)
        print(json.dumps(dict(origin=origin,elapsed=elapsed,**result)),file=sys.stderr,flush=True)
        try:
            self.wfile.write((json.dumps(result)+"\n").encode("ascii"))
        except OSError:
            pass


class LocalServer(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):
    daemon_threads=False
    request_queue_size=24

    def __init__(self,path,operation):
        self.gate=Gate(operation)
        super().__init__(path,Handler)
        os.chmod(path,0o600)


def production(origin):
    from w6_rbac_gateway import writable
    from w10_product import refresh
    if not os.environ.get("RUIYI_WRITE_GATE_FILE") or not writable():
        return dict(status="unavailable",reason="maintenance")
    with connect(OWNER) as db:
        return once(db,origin,refresh)


def main():
    if sys.argv[1:]==["--tick"]:
        reply=command(b"timer\n")
        print(json.dumps(reply),flush=True)
        return 0 if reply["status"] in ("updated","cooldown","running") else 1
    if sys.argv[1:]!=["--serve"] or os.getenv("W10_ISOLATED") or os.getenv("W6_ISOLATED"):
        return 2
    import v6_ad_host
    import v6_focus as focus
    v6_ad_host._runtime()
    focus.require_private_roster()
    focus.enable(independent=True)
    path=Path(SOCKET)
    if path.parent.resolve(strict=True)!=path.parent or path.parent.stat().st_uid!=os.geteuid():
        return 2
    with LocalServer(SOCKET,production) as server:
        server.serve_forever()


if __name__=="__main__":
    sys.exit(main())
