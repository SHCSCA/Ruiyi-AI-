"""Scoped historical group review outcomes. No payloads, ASINs or exception text."""
from datetime import date
import re
from uuid import uuid4

from psycopg.pq import TransactionStatus

from v6_deployment import DATABASE, STORE
from v6_gap_attempts import _scope
from v6_gap_schema import _authorize, _shape
from v6_release import require


REASONS=frozenset(("group_roster_not_exclusive","empty_group_words","missing_product_measure"))
_TABLE="lx_source.focus_group_hold"
_ROLE="ruiyi_pc_app"
_ID=re.compile("[1-9][0-9]{0,30}")
_HASH=re.compile("[0-9a-f]{64}")
_KEY="(store_id, sid, profile_id, report_day, campaign_id, group_id, product_batch)"
_OWNER="FOREIGN KEY (store_id, sid, profile_id) REFERENCES lx_source.binding(store_id, sid, profile_id)"
_COLUMNS=f"""
    store_id text NOT NULL, sid bigint NOT NULL, profile_id text NOT NULL,
    report_day date NOT NULL, campaign_id text NOT NULL, group_id text NOT NULL,
    product_batch text NOT NULL, reason text NOT NULL,
    PRIMARY KEY {_KEY},
    CONSTRAINT focus_hold_store CHECK (lower(store_id)='gotonovo-us' AND sid>0 AND isfinite(report_day)),
    CONSTRAINT focus_hold_identity CHECK (profile_id COLLATE "C" ~ '^[1-9][0-9]{{0,30}}$'
        AND campaign_id COLLATE "C" ~ '^[1-9][0-9]{{0,30}}$'
        AND group_id COLLATE "C" ~ '^[1-9][0-9]{{0,30}}$'
        AND product_batch COLLATE "C" ~ '^[0-9a-f]{{64}}$'),
    CONSTRAINT focus_hold_reason CHECK (reason COLLATE "C" IN
        ('group_roster_not_exclusive','empty_group_words','missing_product_measure'))
"""


def _verify(db,role_exists):
    # Let this PG version canonicalize the checks. A temporary reference
    # cannot point to a persistent FK, so compare that key separately.
    temp="group_hold_reference_"+uuid4().hex
    db.execute(f"CREATE TEMP TABLE {temp} ({_COLUMNS}) ON COMMIT DROP")
    cols,checks,keys=_shape(db,"pg_temp."+temp)
    require(_shape(db,_TABLE)==(cols,checks,sorted([*keys,_OWNER])),"unexpected_group_hold_shape")
    relation=db.execute("""SELECT c.relkind='r' AND c.relpersistence='p' AND NOT c.relispartition
           AND NOT c.relrowsecurity AND NOT c.relforcerowsecurity AND NOT c.relhasrules
           AND c.relowner=current_user::regrole
           AND NOT EXISTS(SELECT FROM pg_inherits WHERE inhparent=c.oid OR inhrelid=c.oid)
           AND NOT EXISTS(SELECT FROM pg_trigger WHERE tgrelid=c.oid AND NOT tgisinternal)
           AND NOT EXISTS(SELECT FROM pg_attribute WHERE attrelid=c.oid AND attacl IS NOT NULL)
           FROM pg_class c WHERE c.oid=%s::regclass""",(_TABLE,)).fetchone()
    require(relation==(True,),"unexpected_group_hold_relation")
    indexes=db.execute("""SELECT indisprimary AND indisunique AND indisvalid AND indisready AND indislive,
                           pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid=%s::regclass""",
                       (_TABLE,)).fetchall()
    require(len(indexes)==1 and indexes[0][0] is True
            and indexes[0][1].partition(" USING ")[2]=="btree "+_KEY,"unexpected_group_hold_index")
    grants=db.execute("""SELECT x.grantee::regrole::text,x.privilege_type,x.is_grantable
           FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) x
           WHERE c.oid=%s::regclass AND x.grantee<>c.relowner ORDER BY x.privilege_type""",
           (_TABLE,)).fetchall()
    expected=[(_ROLE,"INSERT",False),(_ROLE,"SELECT",False)] if role_exists else []
    require(grants==expected,"unexpected_group_hold_grants")
    if role_exists:
        require(db.execute("""SELECT NOT has_table_privilege('ruiyi_pc_app',%s,
                   'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')""",(_TABLE,)).fetchone()==(True,),
                "unsafe_group_hold_role")


def install(db):
    """Deployment only. Existing objects or ACLs must already match exactly."""
    with db.transaction():
        db.execute("SET LOCAL search_path=pg_catalog")
        db.execute("SET LOCAL lock_timeout='2s'")
        db.execute("SET LOCAL statement_timeout='15s'")
        _authorize(db)
        require(db.execute("""SELECT pg_try_advisory_xact_lock(
               hashtextextended('lx_source.focus_group_hold_schema',0))""").fetchone()==(True,),
               "group_hold_schema_busy")
        role,exists=db.execute("""SELECT to_regrole('ruiyi_pc_app') IS NOT NULL,
               to_regclass('lx_source.focus_group_hold') IS NOT NULL""").fetchone()
        require(role or db.info.dbname!=DATABASE,"missing_group_hold_role")
        if not exists:
            db.execute(f"CREATE TABLE {_TABLE} ({_COLUMNS}, {_OWNER})")
            db.execute(f"REVOKE ALL ON TABLE {_TABLE} FROM PUBLIC")
            if role:
                db.execute(f"GRANT SELECT,INSERT ON TABLE {_TABLE} TO ruiyi_pc_app")
        _verify(db,role)
        return dict(status="unchanged" if exists else "installed",tables=1)


def _binding(db,scope):
    require(isinstance(scope,tuple) and len(scope)==3 and type(scope[0]) is str and scope[0].lower()==STORE
            and type(scope[1]) is int and scope[1]>0 and type(scope[2]) is str and _ID.fullmatch(scope[2])
            and scope==_scope(db),"store_not_authorized")


def _validate(day,cid,gid,batch,reason):
    require(type(day) is date and all(type(v) is str and _ID.fullmatch(v) for v in (cid,gid))
            and type(batch) is str and _HASH.fullmatch(batch),"invalid_group_hold_key")
    require(type(reason) is str and reason in REASONS,"invalid_group_hold_reason")


def record(db,scope,day,cid,gid,batch,reason):
    """First reason wins. The caller owns the transaction and candidate proof."""
    require(db.info.transaction_status==TransactionStatus.INTRANS,"group_hold_transaction_required")
    _validate(day,cid,gid,batch,reason)
    _binding(db,scope)
    values=(*scope,day,cid,gid,batch,reason)
    row=db.execute(f"""INSERT INTO {_TABLE}
        (store_id,sid,profile_id,report_day,campaign_id,group_id,product_batch,reason)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT {_KEY} DO NOTHING
        RETURNING store_id,sid,profile_id,report_day,campaign_id,group_id,product_batch,reason""",
        values).fetchone()
    require(row is None or row==values,"group_hold_readback_mismatch")
    return row is not None


def held(db,scope,first,last):
    require(type(first) is date and type(last) is date and first<=last,"invalid_group_hold_range")
    _binding(db,scope)
    rows=db.execute(f"""SELECT report_day,campaign_id,group_id,product_batch,reason FROM {_TABLE}
        WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day BETWEEN %s AND %s
        ORDER BY report_day,campaign_id,group_id,product_batch""",(*scope,first,last)).fetchall()
    result={}
    for day,cid,gid,batch,reason in rows:
        _validate(day,cid,gid,batch,reason)
        key=(day,cid,gid,batch)
        require(first<=day<=last and key not in result,"invalid_group_hold_evidence")
        result[key]=reason
    return result
