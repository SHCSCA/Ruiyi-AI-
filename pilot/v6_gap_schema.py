"""Add a narrowly scoped history lane to the two existing MCP daily ledgers.

Deployment-only. No collector calls this function, and no report content,
capture identity, read selector or role grant is modified.
"""
from __future__ import annotations

import re
from uuid import uuid4

from v6_context import current
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_release import require


_TABLES = {"product_day_batch":"ad_campaign_product_report", "brand_day_batch":"ad_campaign_report"}
_FIRST = "(first_seen AT TIME ZONE 'America/Los_Angeles')::date"
_LAST = "(last_seen AT TIME ZONE 'America/Los_Angeles')::date"
_OLD = f"{_FIRST}={_LAST} AND {_FIRST}-report_day BETWEEN 0 AND 2"
_NEW = f"""{_FIRST}={_LAST} AND (
           (NOT recovered AND {_FIRST}-report_day BETWEEN 0 AND 2)
        OR (recovered AND {_FIRST}-report_day BETWEEN 3 AND 365 AND status='checked' AND row_count>0))"""


def _authorize(db):
    if db.info.dbname==DATABASE:
        ctx=current(db)
        scope=bound(db)
        require(ctx["stage"]=="preview" and scope[0].lower()==STORE
                and scope[:2]==(ctx["store_id"],ctx["sid"]),"store_not_authorized")
    else:
        require(re.fullmatch(r"test_[a-z0-9_]+",db.info.dbname or ""),"isolated_or_bound_database_required")


def _reference(db,tool):
    # Use the server's own parser and deparser, including its casts and
    # parentheses. Never identify a check merely by its name or a substring.
    name="gap_reference_"+uuid4().hex
    db.execute(f"""
        CREATE TEMP TABLE {name} (
            store_id text NOT NULL, sid bigint NOT NULL, profile_id text NOT NULL,
            capture_id text NOT NULL CHECK(capture_id ~ '^[0-9a-f]{{64}}$'),
            report_day date NOT NULL, tool_id text NOT NULL CHECK(tool_id='{tool}'),
            status text NOT NULL CHECK(status IN ('checked','empty')),
            first_seen timestamptz NOT NULL, last_seen timestamptz NOT NULL,
            sealed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            row_count integer NOT NULL CHECK(row_count>=0), page_count integer NOT NULL CHECK(page_count>0),
            active_rows integer NOT NULL CHECK(active_rows BETWEEN 0 AND row_count),
            manifest_sha256 text NOT NULL CHECK(manifest_sha256 ~ '^[0-9a-f]{{64}}$'),
            sheet_totals jsonb NOT NULL CHECK(jsonb_typeof(sheet_totals)='object'),
            recovered boolean NOT NULL DEFAULT false,
            CHECK(first_seen<=last_seen AND last_seen<=sealed_at AND (status='empty')=(row_count=0)),
            CONSTRAINT old_window CHECK({_OLD}),
            CONSTRAINT new_window CHECK({_NEW})
        ) ON COMMIT DROP""")
    return _shape(db,"pg_temp."+name)


def _shape(db,relation):
    cols=db.execute("""
        SELECT a.attname,a.atttypid,a.atttypmod,a.attcollation,a.attnotnull,
               a.attidentity,a.attgenerated,a.attisdropped,pg_get_expr(d.adbin,d.adrelid)
        FROM pg_attribute a LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
        WHERE a.attrelid=%s::regclass AND a.attnum>0 ORDER BY a.attnum""",(relation,)).fetchall()
    records=db.execute("""
        SELECT conname,contype,pg_get_constraintdef(oid),
               convalidated AND conislocal AND coninhcount=0
               AND coalesce((to_jsonb(c)->>'conenforced')::boolean,true)
        FROM pg_constraint c WHERE conrelid=%s::regclass AND contype<>'n'""",(relation,)).fetchall()
    require(all(r[3] for r in records),"unverified_batch_constraint")
    return cols,{name:definition for name,kind,definition,_ in records if kind=="c"},sorted(
        definition for _,kind,definition,_ in records if kind!="c")


def _state(db,table,reference):
    name="lx_source."+table
    valid=db.execute("""
        SELECT c.relkind='r' AND c.relpersistence='p' AND NOT c.relispartition
          AND NOT c.relrowsecurity AND NOT c.relhasrules
          AND NOT EXISTS(SELECT FROM pg_inherits WHERE inhparent=c.oid OR inhrelid=c.oid)
          AND NOT EXISTS(SELECT FROM pg_trigger WHERE tgrelid=c.oid AND NOT tgisinternal)
        FROM pg_class c WHERE c.oid=to_regclass(%s)""",(name,)).fetchone()
    require(valid==(True,),"unexpected_batch_relation")
    cols,checks,keys=_shape(db,name)
    expected,definitions,_=reference
    migrated=cols==expected
    require(migrated or cols==expected[:-1],"unexpected_batch_columns")
    require(keys==["FOREIGN KEY (store_id, sid, profile_id) REFERENCES lx_source.binding(store_id, sid, profile_id)",
                   "PRIMARY KEY (store_id, capture_id)"],"unexpected_batch_keys")
    old=table+"_check2"
    new=table+"_receipt_window"
    window=new if migrated else old
    require(checks.pop(window,None)==definitions["new_window" if migrated else "old_window"]
            and old not in checks and new not in checks
            and sorted(checks.values())==sorted(v for k,v in definitions.items()
                                               if k not in ("old_window","new_window")),
            "unexpected_batch_checks")
    index=table+"_recovered_once"
    indexes=db.execute("""
        SELECT x.relname,i.indisunique,i.indisprimary,i.indisvalid AND i.indisready AND i.indislive,
               pg_get_indexdef(i.indexrelid)
        FROM pg_index i JOIN pg_class x ON x.oid=i.indexrelid WHERE i.indrelid=%s::regclass""",
        (name,)).fetchall()
    required={table+"_pkey":(True,True,"btree (store_id, capture_id)"),
              table.removesuffix("_batch")+"_latest":
                (False,False,"btree (store_id, profile_id, report_day, last_seen DESC, sealed_at DESC)")}
    if migrated:
        required[index]=(True,False,"btree (store_id, sid, profile_id, report_day) WHERE recovered")
    require(all(ok for _,_,_,ok,_ in indexes) and
            {k:(unique,primary,ddl.partition(" USING ")[2]) for k,unique,primary,_,ddl in indexes}==required,
            "unexpected_batch_indexes")
    return migrated


def install(db):
    """Validate both live shapes before any ALTER, then read back under the same locks."""
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='1s'")
        db.execute("SET LOCAL statement_timeout='15s'")
        db.execute("SET LOCAL search_path=pg_catalog")
        _authorize(db)
        for table in _TABLES:
            require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                               ("lx_source."+table.removesuffix("_batch")+"_schema",)).fetchone()==(True,),
                    "batch_schema_busy")
        references={table:_reference(db,tool) for table,tool in _TABLES.items()}
        db.execute("LOCK TABLE lx_source.product_day_batch, lx_source.brand_day_batch IN ACCESS EXCLUSIVE MODE")
        states={_state(db,table,ref) for table,ref in references.items()}
        require(len(states)==1,"inconsistent_batch_migration")
        if states=={True}:
            return {"status":"unchanged","tables":2}
        for table in _TABLES:
            name="lx_source."+table
            db.execute(f"ALTER TABLE {name} ADD COLUMN recovered boolean NOT NULL DEFAULT false")
            db.execute(f"ALTER TABLE {name} ADD CONSTRAINT {table}_receipt_window CHECK ({_NEW}) NOT VALID")
            db.execute(f"ALTER TABLE {name} VALIDATE CONSTRAINT {table}_receipt_window")
            db.execute(f"ALTER TABLE {name} DROP CONSTRAINT {table}_check2")
            db.execute(f"CREATE UNIQUE INDEX {table}_recovered_once ON {name} "
                       "(store_id,sid,profile_id,report_day) WHERE recovered")
        require(all(_state(db,table,ref) for table,ref in references.items()),"batch_migration_readback_failed")
    return {"status":"installed","tables":2}
