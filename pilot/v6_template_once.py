"""One systemd socket connection, one command, no scheduled or retry mode."""
from datetime import date
import re
import sys

from lx_contract import strict_loads
import pilot_auth
import v6_focus as focus
import v6_mcp_supplement as worker
from v6_metrics import InvalidEvidence
from v6_release import require
from v6_store import canonical

LOCK = "ruiyi:gotonovo-us:timing-template-once"
ADMIN = """SELECT EXISTS (
    SELECT FROM v6.sys_account_sessions s JOIN v6.sys_accounts a USING(username)
     WHERE s.username=%s AND s.session_id=%s AND a.role='admin' AND a.active
       AND s.expires_epoch>extract(epoch FROM clock_timestamp()))"""


def run(db, command):
    require(db.autocommit and type(command) is dict and
            set(command) == {"username", "session", "release_id", "day"}, "admin_required")
    user, session = command["username"], command["session"]
    version = command["release_id"]
    require(type(user) is str and pilot_auth.USER_NAME.fullmatch(user) and type(session) is str
            and re.fullmatch("[a-f0-9]{64}", session) and type(version) is int
            and focus.MIN_RELEASE <= version <= focus.MAX_RELEASE, "admin_required")
    day = date.fromisoformat(command["day"])

    def authorize():
        require(db.execute(ADMIN, (user, session)).fetchone() == (True,), "admin_required")

    authorize()
    # Session lock spans independent quota commits AND the final receipt write.
    # Reserve each RPC separately via the existing owner-ticket gate; never
    # retain an open business transaction while waiting on a remote response.
    locked = db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (LOCK,)).fetchone()
    if locked != (True,):
        return {"status":"busy"}
    try:
        gap = worker.plan(db)
        if not gap:
            return {"status":"no_verified_gap"}
        require((gap.day, gap.release) == (day, version), "supplement_version_changed")
        return worker.collect(db, gap, authorize=authorize)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (LOCK,)).fetchone()
                    == (True,), "supplement_lock_lost")


def handle(stream):
    line = stream.readline(1025)
    if len(line) > 1024 or not line.endswith(b"\n"):
        return {"status":"denied"}
    try:
        command = strict_loads(line)
        focus.require_private_roster()
        focus.enable(independent=True)
        with worker.host.host_connection("history") as db:
            return run(db, command)
    except InvalidEvidence as exc:
        reason = str(exc)
        if reason == "admin_required":
            return {"status":"denied"}
        if reason == "capture_busy":
            return {"status":"busy"}
        if reason in ("mcp_rate_limited", "mcp_supplement_denied", "mcp_supplement_required"):
            return {"status":"limited"}
        if reason in ("supplement_version_changed", "supplement_wait_for_publication",
                      "supplement_already_received", "supplement_binding_changed"):
            return {"status":"changed"}
    except Exception:
        pass
    return {"status":"unavailable"}


if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit(2)
    print(canonical(handle(sys.stdin.buffer)), flush=True)
