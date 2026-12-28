"""Linux systemd entry point for the two existing single-store advertising collectors."""
from __future__ import annotations

from contextlib import contextmanager
from ipaddress import IPv4Address
import os
from pathlib import Path
import shutil
import stat
import sys
import time

from psycopg.conninfo import make_conninfo
from psycopg.pq import TransactionStatus

import v6_ad_collector as timing
import v6_lingxing_read as lingxing
import v6_mcp_cooldown as cooldown
import v6_recent_terms as reports
from v6_deployment import DATA_RESERVE_MIB, DATABASE, DEPLOYMENT, ENV, PRODUCT_LIMIT_MIB, REPORT_LIMIT_MIB, STORE
from v6_pc_capture import _scope
from v6_pc_direct import LOGIN
from v6_store import canonical, connect


_COMMANDS = ("check","timing","reports","once-timing","once-reports")
_NAMES = {"check":"ruiyi-ads-check","reports":"ruiyi-ads-reports","timing":"ruiyi-ads-timing",
          "history":"ruiyi-ads-history"}
_KEY = "lingxing_mcp_key"
_MIB = 1024**2


class _Stop(Exception):
    """Fixed diagnostic categories only. Never forward driver or credential text."""


def _runtime():
    if not sys.platform.startswith("linux"):
        raise _Stop("service_identity")
    import pwd
    import resource
    uid=os.geteuid()
    if not uid or pwd.getpwuid(uid).pw_name!="ruiyi-pilot":
        raise _Stop("service_identity")
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    os.umask(0o077)
    return uid


def _host():
    try:
        address=IPv4Address(os.environ["RUIYI_DB_HOST"])
    except (KeyError,ValueError):
        raise _Stop("host_config") from None
    if address.is_loopback or address.is_multicast or address.is_unspecified or address.is_reserved:
        raise _Stop("host_config")
    return str(address)


def _file_ok(info,uid):
    return lingxing.systemd_file(info,uid)


def _password(uid):
    """Check both systemd files without copying their contents to the environment."""
    try:
        home=Path(os.environ["CREDENTIALS_DIRECTORY"])
        folder=home.lstat()
        independent=os.environ.get("RUIYI_FOCUS_OPENAPI") in ("relay","direct")
        if (not home.is_absolute() or home.resolve()!=home or not stat.S_ISDIR(folder.st_mode)
                or folder.st_uid not in (0,uid) or folder.st_mode & 0o022
                or (not independent and not _file_ok((home/_KEY).lstat(),uid))):
            raise _Stop("credentials")
        fd=os.open(home/"pg_password",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as source:
            info=os.fstat(fd)
            if not _file_ok(info,uid):
                raise _Stop("credentials")
            value=source.read(4097)
        if len(value)!=info.st_size or any(ch in value for ch in (b"\0",b"\r",b"\n")):
            raise _Stop("credentials")
        if not independent and lingxing.credential_ready() is not True:
            raise _Stop("credentials")
        return value.decode("utf8")
    except Exception:
        raise _Stop("credentials") from None


def _open(lane,host,uid):
    dsn=make_conninfo(host=host,hostaddr=host,port=5432,user=LOGIN,dbname=DATABASE,password=_password(uid),
                      connect_timeout=6,require_auth="scram-sha-256",sslmode="disable",
                      application_name=_NAMES[lane])
    return connect(dsn)


def _verify(db,host):
    if (not db.autocommit or db.info.dbname!=DATABASE or db.info.user!=LOGIN
            or db.info.host!=host or db.info.port!=5432):
        raise _Stop("database_identity")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        verified=db.execute("""
            SELECT current_database()=%s AND current_user=%s AND session_user=current_user
              AND current_setting('search_path')='pg_catalog'
              AND inet_server_port()=5432 AND inet_server_addr()=%s::inet
              AND inet_server_addr()=inet_client_addr() AND NOT rolsuper
            FROM pg_catalog.pg_roles WHERE rolname=current_user""",(DATABASE,LOGIN,host)).fetchone()
        if verified!=(True,):
            raise _Stop("database_identity")
        if _scope(db)[0].lower()!=STORE or not timing.installed(db):
            raise _Stop("warehouse_binding")


def _storage_guard(db,limit_mib):
    if shutil.disk_usage("/data").free<=DATA_RESERVE_MIB*_MIB:
        raise _Stop("data_reserve")
    used=db.execute("SELECT pg_database_size(current_database())").fetchone()[0]
    if type(used) is not int or not 0<used<limit_mib*_MIB:
        raise _Stop("database_limit")


def _capacity(db):
    _storage_guard(db,REPORT_LIMIT_MIB)


def _product_capacity(db):
    _storage_guard(db,PRODUCT_LIMIT_MIB)


def _notice(lane,status):
    print(canonical(dict(service=lane,status=status)),flush=True)


def _check_request(db,lane):
    """Do not issue another RPC after losing the transaction or host identity.

    Schema discovery, initialization and paging can each take many seconds.
    Check on the original connection between calls, without crossing the
    commit boundary, advancing report timestamps or changing any PG timeout.
    """
    if db.closed or lane not in ("timing","reports"):
        raise _Stop("database_identity")
    state=db.info.transaction_status
    if state==TransactionStatus.IDLE:
        return
    if state!=TransactionStatus.INTRANS or db.execute("""
        SELECT pg_backend_pid()=%s AND current_database()=%s AND current_user=%s
           AND current_user=session_user AND current_setting('application_name')=%s
           AND current_setting('search_path')='pg_catalog'
        """,(db.info.backend_pid,DATABASE,LOGIN,_NAMES[lane])).fetchone()!=(True,):
        raise _Stop("database_identity")


@contextmanager
def host_connection(lane="history"):
    """One local connection. Closing it releases any worker's session lock."""
    if lane not in _NAMES:
        raise _Stop("invalid_command")
    uid=_runtime()
    if os.environ.get("RUIYI_FOCUS_OPENAPI"):
        from v6_focus import require_private_roster
        require_private_roster()
    host=_host()
    os.environ.update(RUIYI_LX_MCP_CREDENTIAL=_KEY,RUIYI_STORAGE_BACKEND="v6_pg",
                      RUIYI_V6_STAGE="preview",RUIYI_V6_STORE=STORE.upper())
    os.environ[ENV]=DEPLOYMENT
    with _open(lane,host,uid) as db, cooldown.using(lambda:_open("check",host,uid)):
        _verify(db,host)
        if lane in ("timing","reports"):
            lock="ruiyi:gotonovo-us:ads-host:"+lane
            if db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(lock,)).fetchone()!=(True,):
                raise _Stop("already_running")
            with lingxing.checked_requests(lambda:_check_request(db,lane)):
                yield db
            return
        if lane=="history":
            _capacity(db)
        yield db


def _refresh(db,completed):
    # This follow-up cannot turn a committed daily ad receipt into a failure.
    # Keep the live collectors available if the optional check is unavailable.
    try:
        import v6_focus
        # The accounting control refers only to a whole-store product
        # version. A pilot has its own hourly, ASIN-scoped requests.
        if v6_focus.hosted_publication(db):
            return "focus_managed",completed
        import v6_intraday_refresh
        return v6_intraday_refresh.tick(db,completed)
    except Exception:
        if db.closed:
            raise
        return "unavailable",completed


def _operations(db,completed):
    # One supplemental pass per elapsed hour. A failure here must never
    # invalidate the already committed reports or start a second collector.
    slot=completed
    try:
        from v6_ad_pulse import _hour,clock
        slot=_hour(clock(db))
        from v6_log_supplement import tick
        return tick(db,completed)
    except Exception:
        if db.closed:
            raise
        return "unavailable",slot


def _after_product_wait(db):
    try:
        _capacity(db)
    except _Stop as stop:
        if stop.args[0] not in ("data_reserve","database_limit"):
            raise
        return "capacity"
    return None


def _run(db,lane,once):
    previous=None
    completed=last_check=operation_slot=None
    while True:
        try:
            _capacity(db)
        except _Stop as stop:
            if once:
                raise
            if previous!=stop.args[0]:
                _notice(lane,stop.args[0])
            previous=stop.args[0]
            time.sleep(90)
            continue
        if lane=="check":
            _notice(lane,"ready")
            return 0
        if lane=="timing":
            status=timing.tick(db)["status"]
            if status not in ("idle","busy","committed","deferred"):
                raise _Stop("invalid_worker_status")
            delay=25
        else:
            if once:
                report_cycle=reports.cycle_result(db)
            else:
                from v6_report_priority import before_jobs
                report_cycle=reports.cycle_result(db,before_job=before_jobs(db,_after_product_wait))
            delay=report_cycle.delay
            if delay not in (90,300):
                raise _Stop("invalid_worker_status")
            # Keep the existing retry cadence even for valid pending metrics.
            limited="rate_limited" in report_cycle.states
            status="rate_limited" if limited else "retry" if delay==300 else "cycle"
            # A prior day or a search-term retry must not mask a comparable
            # pair of current-day SP and brand reports. The check independently
            # verifies both receipts and capacity before requesting anything.
            if not once and not limited:
                check,completed=_refresh(db,completed)
                if check!="unchanged" and (check!=last_check or check in ("queued","matched")):
                    _notice("product_recheck",check)
                    last_check=check
                if report_cycle.allow_operations:
                    note,operation_slot=_operations(db,operation_slot)
                    if note not in ("idle","deferred"):
                        _notice("operation_log",note)
        if once or status!=previous or status=="committed":
            _notice(lane,status)
        if once:
            return 2 if status in ("deferred","rate_limited") else 0
        previous=status
        time.sleep(delay)


def main(argv=None):
    args=sys.argv[1:] if argv is None else argv
    if len(args)!=1 or args[0] not in _COMMANDS:
        _notice("host","invalid_command")
        return 2
    lane=args[0].removeprefix("once-")
    try:
        with host_connection(lane) as db:
            return _run(db,lane,lane=="check" or args[0].startswith("once-"))
    except _Stop as stop:
        _notice(lane,stop.args[0])
    except Exception:
        # A failed connection must be closed before systemd reopens it.
        # Keep retries inside the collector for ordinary provider failures.
        _notice(lane,"unavailable")
    return 2


if __name__=="__main__":
    raise SystemExit(main())
