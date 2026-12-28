"""Append-only history worker attempts. Only the sealed report proves success."""
from datetime import date, datetime, timezone
import re
from uuid import uuid4

from psycopg.pq import TransactionStatus

from v6_context import current
from v6_deployment import DATABASE, STORE
from v6_gap_schema import _shape
from v6_lingxing_pg import bound
from v6_release import require


_TABLE = "lx_source.report_recovery_attempt"
_ROLE = "ruiyi_pc_app"
_FEEDS = ("sp","brand","terms")
_STATES = ("started","held","retry")
_COLUMNS = """
    attempt_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    store_id text NOT NULL, sid bigint NOT NULL, profile_id text NOT NULL,
    report_day date NOT NULL, feed text NOT NULL, state text NOT NULL, reason text NOT NULL,
    attempted_at timestamptz NOT NULL DEFAULT clock_timestamp(), retry_at timestamptz,
    CONSTRAINT attempt_store CHECK (lower(store_id)='gotonovo-us' AND sid>0 AND isfinite(report_day)),
    CONSTRAINT attempt_feed CHECK (feed IN ('sp','brand','terms')),
    CONSTRAINT attempt_state CHECK (state IN ('started','held','retry')),
    CONSTRAINT attempt_reason CHECK (reason COLLATE "C" ~ '^[a-z][a-z0-9_]{0,63}$'
        AND (state='started')=(reason='collecting')),
    CONSTRAINT attempt_retry CHECK (isfinite(attempted_at) AND (state='retry')=(retry_at IS NOT NULL)
        AND (retry_at IS NULL OR (isfinite(retry_at) AND retry_at>attempted_at)))
"""
_OWNER = "FOREIGN KEY (store_id, sid, profile_id) REFERENCES lx_source.binding(store_id, sid, profile_id)"
_INDEX = "(store_id, sid, profile_id, report_day, feed, attempt_id DESC)"


def _scope(db):
    if db.info.dbname==DATABASE:
        return bound(db)
    require(re.fullmatch(r"test_[a-z0-9_]+",db.info.dbname or ""),"isolated_or_bound_database_required")
    rows=db.execute("""SELECT store_id,sid,profile_id FROM lx_source.binding
                       WHERE marketplace='US' AND timezone='America/Los_Angeles'
                       AND lower(store_id)='gotonovo-us' AND (SELECT count(*) FROM lx_source.binding)=1""").fetchall()
    require(len(rows)==1,"invalid_feed_scope")
    return rows[0]


def _verify(db,role_exists):
    # Compare the actual catalog representation against the same DDL parsed
    # by this server. A temporary relation cannot reference a persistent FK.
    name="attempt_reference_"+uuid4().hex
    db.execute(f"CREATE TEMP TABLE {name} ({_COLUMNS}) ON COMMIT DROP")
    cols,checks,keys=_shape(db,"pg_temp."+name)
    require(_shape(db,_TABLE)==(cols,checks,sorted([*keys,_OWNER])),"unexpected_attempt_shape")
    valid=db.execute("""SELECT c.relkind='r' AND c.relpersistence='p' AND NOT c.relispartition
          AND NOT c.relrowsecurity AND NOT c.relforcerowsecurity AND NOT c.relhasrules
          AND c.relowner=current_user::regrole
          AND NOT EXISTS(SELECT FROM pg_inherits WHERE inhparent=c.oid OR inhrelid=c.oid)
          AND NOT EXISTS(SELECT FROM pg_trigger WHERE tgrelid=c.oid AND NOT tgisinternal)
          AND NOT EXISTS(SELECT FROM pg_attribute WHERE attrelid=c.oid AND attacl IS NOT NULL)
          FROM pg_class c WHERE c.oid=%s::regclass""",(_TABLE,)).fetchone()
    require(valid==(True,),"unexpected_attempt_relation")
    indexes=db.execute("""SELECT indisprimary,indisunique,indisvalid AND indisready AND indislive,
                          pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid=%s::regclass""",
                       (_TABLE,)).fetchall()
    require(len(indexes)==2 and {(pk,unique,valid,ddl.partition(" USING ")[2])
             for pk,unique,valid,ddl in indexes}=={
             (True,True,True,"btree (attempt_id)"),(False,False,True,"btree "+_INDEX)},
            "unexpected_attempt_indexes")
    grants=db.execute("""SELECT x.grantee::regrole::text,x.privilege_type,x.is_grantable
            FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) x
            WHERE c.oid=%s::regclass AND x.grantee<>c.relowner ORDER BY x.privilege_type""",
            (_TABLE,)).fetchall()
    expected=[(_ROLE,"INSERT",False),(_ROLE,"SELECT",False)] if role_exists else []
    require(grants==expected,"unexpected_attempt_grants")
    if role_exists:
        require(db.execute("""SELECT NOT has_table_privilege('ruiyi_pc_app',%s,
                    'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')""",(_TABLE,)).fetchone()==(True,),
                "unsafe_attempt_role")


def install(db):
    """Deployment only. Never change an existing table, role or unrelated ACL."""
    with db.transaction():
        db.execute("SET LOCAL search_path=pg_catalog")
        db.execute("SET LOCAL lock_timeout='2s'")
        db.execute("SET LOCAL statement_timeout='15s'")
        if db.info.dbname==DATABASE:
            ctx=current(db)
            require(ctx["stage"]=="preview" and ctx["store_id"].lower()==STORE
                    and (ctx["store_id"],ctx["sid"])==bound(db)[:2],"store_not_authorized")
        else:
            require(re.fullmatch(r"test_[a-z0-9_]+",db.info.dbname or ""),"isolated_or_bound_database_required")
        require(db.execute("""SELECT pg_try_advisory_xact_lock(
                hashtextextended('lx_source.report_recovery_attempt_schema',0))""").fetchone()==(True,),
                "attempt_schema_busy")
        role_exists,existing=db.execute("""SELECT to_regrole('ruiyi_pc_app') IS NOT NULL,
                                to_regclass('lx_source.report_recovery_attempt') IS NOT NULL""").fetchone()
        require(role_exists or db.info.dbname!=DATABASE,"missing_attempt_role")
        if not existing:
            db.execute(f"CREATE TABLE {_TABLE} ({_COLUMNS}, {_OWNER})")
            db.execute(f"CREATE INDEX report_recovery_latest ON {_TABLE} {_INDEX}")
            db.execute(f"REVOKE ALL ON TABLE {_TABLE} FROM PUBLIC")
            if role_exists:
                db.execute(f"GRANT SELECT,INSERT ON TABLE {_TABLE} TO ruiyi_pc_app")
        _verify(db,role_exists)
        return dict(status="unchanged" if existing else "installed",tables=1)


def _event(state,reason,retry_at):
    require(state in _STATES and type(reason) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,63}",reason)
            and (state=="started")==(reason=="collecting"),"invalid_attempt_code")
    require((state=="retry")==(retry_at is not None) and (retry_at is None or
            isinstance(retry_at,datetime) and retry_at.utcoffset() is not None),"invalid_attempt_retry")


def record(db,scope,day,feed,state,reason,retry_at=None):
    """One event in the caller's transaction. Never store exception text or credentials."""
    require(db.info.transaction_status==TransactionStatus.INTRANS,"attempt_transaction_required")
    require(type(day) is date and feed in _FEEDS,"invalid_attempt_scope")
    _event(state,reason,retry_at)
    require(scope==_scope(db),"store_not_authorized")
    retry_at=retry_at.astimezone(timezone.utc) if retry_at else None
    row=db.execute(f"""WITH attempt_clock AS MATERIALIZED (SELECT clock_timestamp() AS t)
        INSERT INTO {_TABLE}(store_id,sid,profile_id,report_day,feed,state,reason,attempted_at,retry_at)
        SELECT %s,%s,%s,%s,%s,%s,%s,t,%s::timestamptz FROM attempt_clock
        WHERE %s::timestamptz IS NULL OR %s::timestamptz>t
        RETURNING store_id,sid,profile_id,report_day,feed,state,reason,retry_at""",
        (*scope,day,feed,state,reason,retry_at,retry_at,retry_at)).fetchone()
    require(row==(*scope,day,feed,state,reason,retry_at),"attempt_readback_mismatch")
    return 1


def latest(db,scope,first,last):
    """An outcome does not double-count the corresponding started event."""
    require(type(first) is date and type(last) is date and first<=last,"invalid_attempt_range")
    require(scope==_scope(db),"store_not_authorized")
    rows=db.execute(f"""SELECT DISTINCT ON (report_day,feed)
            report_day,feed,state,reason,attempted_at,retry_at,
            count(*) FILTER(WHERE state='started') OVER (PARTITION BY report_day,feed)
        FROM {_TABLE} WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s
        ORDER BY report_day,feed,attempt_id DESC""",(*scope,first,last)).fetchall()
    result={}
    for day,feed,state,reason,at,retry,count in rows:
        _event(state,reason,retry)
        require(first<=day<=last and feed in _FEEDS and (day,feed) not in result
                and isinstance(at,datetime) and at.utcoffset() is not None
                and (retry is None or retry.astimezone(timezone.utc)>at.astimezone(timezone.utc))
                and type(count) is int and count>=int(state=="started"),
                "invalid_attempt_evidence")
        result[day,feed]=dict(state=state,reason=reason,attempted_at=at,retry_at=retry,attempts=count)
    return result
