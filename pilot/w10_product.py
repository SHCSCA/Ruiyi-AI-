"""A single 28-child observation and atomic D0-only promotion on the signed pilot host."""
from datetime import timedelta
import os

from v6_ad_pulse import _hour
from v6_context import current
from v6_deployment import ENV,DEPLOYMENT,STORE
import v6_focus as focus
import v6_focus_capture as capture
import v6_focus_job as hourly
import v6_focus_openapi as product
from v6_focus_recheck import _guard, _new_manifest
import v6_focus_release as publication
from v6_lingxing_pg import bound, receipt
from v6_metrics import PERFORMANCE,PT
from v6_release import head as legacy_head,product_scope,require
from v6_store import canonical,digest
import w5_publish
from w10_product_marker import W10_DDL,installed,register
import w10_product_source as source

STORE_ID=STORE.upper()
DAY=timedelta(days=1)


def _environment(db):
    require(os.name=="posix" and os.environ.get(ENV)==DEPLOYMENT and os.path.ismount("/data")
            and focus.independent() and db.autocommit and int(db.info.transaction_status)==0
            and db.info.host=="/tmp","invalid_intraday_host")
    focus.require_private_roster()
    identity=db.execute("""SELECT current_database(),current_user,session_user,current_setting('port'),
        current_setting('server_version_num')::int/10000,inet_server_addr() IS NULL,pg_is_in_recovery()""").fetchone()
    require(identity==("ruiyi","ruiyi","ruiyi","5432",18,True,False) and installed(db),
            "intraday_migration_required")


def _active(db,scope,today):
    ctx=current(db,STORE_ID)
    require(ctx["stage"]=="preview" and ctx["release_kind"]=="focus" and ctx["intraday"]
            and scope[:2]==(STORE_ID,ctx["sid"]) and ctx["scope_id"]==focus.data_scope(scope[1]),
            "invalid_focus_binding")
    # Only the hourly rolling job may close the previous day or advance the calendar.
    require(ctx["last"]==today and ctx["closed_through"]==today-DAY and today in ctx["batches"],
            "awaiting_daily_close")
    registry=dict(ctx)
    w5_publish._scope(db,registry)
    prior=db.execute("""SELECT source_release_id,product_digest,scope_version,last_day,closed_through
        FROM w5.publish_manifest WHERE store_id=%s AND marketplace='US' AND sid=%s AND scope_id=%s
        AND head AND published_at<=statement_timestamp()""",(*scope[:2],ctx["scope_id"])).fetchall()
    require(prior==[(ctx["release_id"],ctx["manifest_sha256"],registry["scope_version"],today,today-DAY)],
            "projection_pending")
    return ctx


def _ready(db,scope,today,start):
    now=capture._clock(db)
    require(start<=now and now.astimezone(PT).date()==today,"intraday_day_changed")
    require(bound(db)==scope and db.execute(hourly._OWNED,([hourly.LOCK,publication.LOCK],)).fetchone()==(True,),
            "focus_lock_lost")
    w5_publish.capacity(db)
    return now


def _legacy(db,scope,at):
    # This is the existing receipt metadata anchor, never a product lookup or a fallback.
    anchor=legacy_head(db,scope[0],product_scope(scope[1]),"preview")
    require(anchor and 0<anchor["release_id"]<focus.MIN_RELEASE and anchor["published"]<=at,
            "missing_capture_anchor")
    return anchor


def _calendar(prior,day,key,at):
    require(day==prior["last"]==at.astimezone(PT).date() and prior["closed_through"]==day-DAY
            and prior["published"]<=at and prior["product_received_at"]<at and day in prior["batches"]
            and key not in prior["batches"].values(),"invalid_intraday_calendar")
    mapping=prior["batches"].copy()
    mapping[day]=key
    publication._window(mapping,prior["first"],prior["last"])
    return mapping


def _record(db,scope,prior,day,at,raw,rows):
    require(int(db.info.transaction_status)==int(capture.TransactionStatus.INTRANS),"transaction_required")
    now=_ready(db,scope,day,at)
    current_ctx=_active(db,scope,day)
    require((current_ctx["release_id"],current_ctx["manifest_sha256"])==
            (prior["release_id"],prior["manifest_sha256"]) and _hour(now)==_hour(at),
            "focus_input_changed")
    legacy=_legacy(db,scope,at)
    attrs=capture._attrs(scope,day,legacy,at,None,origin=capture.OPENAPI_ORIGIN)
    key,added=receipt(db,scope[0],capture.OPENAPI_ORIGIN,PERFORMANCE,at,raw,attrs)
    require(added and key==digest(canonical([scope[0],capture.OPENAPI_ORIGIN,PERFORMANCE,digest(raw),attrs])),
            "invalid_intraday_receipt")
    mapping=_calendar(prior,day,key,at)
    publication._store_rows(db,scope,day,key,prior["scope_id"],at,rows)
    version=_new_manifest(db,dict(prior,product_received_at=at),mapping)
    approved=current(db,STORE_ID)
    # current() returns the public calendar. Verify its predecessor from the
    # immutable source row, without adding internal linkage to that contract.
    link=db.execute("""SELECT previous_id FROM v6.focus_manifest
            WHERE store_id=%s AND sid=%s AND scope_id=%s AND release_id=%s""",
            (*scope[:2],prior["scope_id"],version)).fetchone()
    require(approved["release_id"]==version and link==(prior["release_id"],)
            and approved["batches"]==mapping and approved["product_received_at"]==at
            and _hour(approved["published"])==_hour(at),"intraday_publication_mismatch")
    publication._verify_dates(db,approved,day,day)
    register(db,scope,day,key,version,at)
    require(capture._latest(db,scope,day)==(key,at),"intraday_receipt_not_latest")
    return approved


def _promote(db,scope,prior,day,at,raw):
    # Validate the complete native receipt before starting a publishing transaction.
    facts,rows=product.decode(scope,day,product.query(scope[1],day),raw)
    require(set(facts)==focus.CHILDREN and len(rows)==28,"focus_members_incomplete")
    approved=None

    def observe(connection):
        nonlocal approved
        require(connection is db and approved is None,"invalid_intraday_transaction")
        approved=_record(connection,scope,prior,day,at,raw,rows)

    release=w5_publish.publish(db,before_publish=observe)
    require(approved and release.get("source_release_id")==approved["release_id"],
            "intraday_projection_mismatch")
    result=db.execute("""SELECT release_id,published_at FROM w5.publish_manifest WHERE store_id=%s
        AND release_id=%s AND source_release_id=%s AND product_digest=%s AND last_day=%s
        AND marketplace='US' AND sid=%s AND scope_id=%s""",
        (scope[0],release["release_id"],approved["release_id"],approved["manifest_sha256"],
         day,scope[1],prior["scope_id"])).fetchone()
    require(result==(release["release_id"],approved["published"]),"intraday_readback_difference")
    return dict(release_id=result[0],published_at=result[1])


def refresh(db):
    """Called by the owner worker after admission. Never accept a caller-provided date or ASIN."""
    _environment(db)
    with _guard(db,hourly.LOCK),_guard(db,publication.LOCK):
        start=capture._clock(db)
        today=start.astimezone(PT).date()
        with _guard(db,f"ruiyi:focus-product:{STORE_ID}:{today}"):
            scope=bound(db)
            _ready(db,scope,today,start)
            prior=_active(db,scope,today)

            def guard():
                return _ready(db,scope,today,start)

            raw,at=source.read(scope,today,guard)
            with w5_publish.writer_turn(db):
                from w11_slot import enabled,promote
                if enabled():
                    return promote(db,scope,prior,today,at,raw)
                return _promote(db,scope,prior,today,at,raw)
