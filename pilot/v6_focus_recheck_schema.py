"""Append-only review ledger and day selection for the four-family preview.

The writer verifies raw bytes, projections and field differences in the same
transaction as the new manifest. The database binds those checks to exact
day, scope, origin and version identities. Old releases remain addressable.
"""
from datetime import date
import re

from psycopg import sql

from v6_deployment import DATABASE
from v6_focus import CHILDREN
from v6_focus_schema import COLUMNS
from v6_metrics import PERFORMANCE
from v6_pc_direct import LOGIN
from v6_release import require
from v6_store import canonical


def schema():
    from v6_focus_openapi import query
    # Use the collector's exact 28-child request. Only SID and business date
    # vary between rows. All SQL constants here are server-owned.
    fixed = query(1, date(2026, 1, 1))
    for name in ("sid", "start_date", "end_date"):
        del fixed[name]
    children = ",".join(f"'{key}'" for key in sorted(CHILDREN))
    fields = ",".join(f"'{key}'" for key in (*COLUMNS, "seller_skus"))
    return f"""
CREATE TABLE v6.focus_recheck (
    store_id text NOT NULL CHECK (lower(store_id)='gotonovo-us'),
    sid bigint NOT NULL CHECK (sid>0),
    scope_id text NOT NULL CHECK (scope_id ~ '^[a-f0-9]{{64}}$'),
    report_date date NOT NULL,
    checkpoint int NOT NULL CHECK (checkpoint BETWEEN 0 AND 15 OR checkpoint IN (30,60)),
    run_day date NOT NULL,
    checked_at timestamptz NOT NULL,
    prior_release_id bigint NOT NULL REFERENCES v6.focus_manifest(release_id),
    release_id bigint NOT NULL REFERENCES v6.focus_manifest(release_id),
    prior_batch_id text NOT NULL REFERENCES v6.focus_origin(batch_id),
    batch_id text NOT NULL REFERENCES v6.focus_origin(batch_id),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{{64}}$'),
    changes jsonb NOT NULL CHECK (jsonb_typeof(changes)='object'),
    PRIMARY KEY (store_id,scope_id,report_date,checkpoint,run_day),
    CHECK (isfinite(checked_at) AND run_day=(checked_at AT TIME ZONE 'America/Los_Angeles')::date
           AND run_day-report_date BETWEEN 1 AND 60 AND (checkpoint=0 OR run_day-report_date=checkpoint)),
    CHECK (release_id>=prior_release_id AND (changes='{{}}'::jsonb)=(batch_id=prior_batch_id)
           AND (release_id<>prior_release_id OR batch_id=prior_batch_id))
);
CREATE UNIQUE INDEX focus_recheck_changed_batch ON v6.focus_recheck(batch_id)
    WHERE batch_id<>prior_batch_id;
REVOKE ALL ON v6.focus_recheck FROM PUBLIC;
CREATE TRIGGER focus_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.focus_recheck
    FOR EACH STATEMENT EXECUTE FUNCTION v6.focus_immutable();

CREATE FUNCTION v6.focus_recheck_validate() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog AS $body$
DECLARE
    child text;
    names jsonb;
BEGIN
    IF jsonb_typeof(NEW.changes) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'invalid_recheck_changes' USING ERRCODE='23514';
    END IF;
    FOR child, names IN SELECT * FROM jsonb_each(NEW.changes) LOOP
        IF child NOT IN ({children}) OR jsonb_typeof(names)<>'array' THEN
            RAISE EXCEPTION 'invalid_recheck_changes' USING ERRCODE='23514';
        END IF;
        IF jsonb_array_length(names)=0 OR jsonb_array_length(names)<>(
            SELECT count(DISTINCT name) FROM jsonb_array_elements_text(names) AS f(name)
            WHERE name IN ({fields})) THEN
            RAISE EXCEPTION 'invalid_recheck_changes' USING ERRCODE='23514';
        END IF;
    END LOOP;
    IF NOT EXISTS (
        SELECT FROM v6.focus_manifest m JOIN v6.focus_manifest p
          USING(store_id,sid,scope_id,first_day,effective_day,legacy_release_id)
        JOIN v6.focus_release_day prior ON prior.release_id=p.release_id
          AND prior.store_id=p.store_id AND prior.scope_id=p.scope_id
          AND prior.report_date=NEW.report_date AND prior.batch_id=NEW.prior_batch_id
        JOIN v6.focus_origin o ON o.store_id=m.store_id AND o.sid=m.sid AND o.scope_id=m.scope_id
          AND o.report_date=NEW.report_date AND o.batch_id=NEW.batch_id
        WHERE m.store_id=NEW.store_id AND m.sid=NEW.sid AND m.scope_id=NEW.scope_id
          AND m.release_id=NEW.release_id AND p.release_id=NEW.prior_release_id
          AND p.published_at<=NEW.checked_at AND o.verified_at<=m.published_at
          AND m.last_day=NEW.run_day AND m.last_day>=p.last_day
          AND m.batches->>NEW.report_date::text=NEW.batch_id
          AND (m.release_id=p.release_id OR
               (m.previous_id=p.release_id AND m.published_at>=NEW.checked_at))
          AND (NEW.batch_id=NEW.prior_batch_id OR
               (o.receipt_id=NEW.batch_id AND o.received_at=NEW.checked_at
                AND EXISTS (SELECT FROM lx_source.receipt r
                    WHERE r.store_id=o.store_id AND r.receipt_id=o.receipt_id
                      AND r.origin='lingxing-openapi' AND r.object_name='{PERFORMANCE}'
                      AND r.acquired_at=NEW.checked_at AND r.byte_sha256=NEW.source_sha256
                      AND r.attrs->>'kind'='focus_product_capture_v1'
                      AND r.attrs->>'day'=NEW.report_date::text
                      AND r.attrs->>'source_kind'='response' AND r.attrs->>'original' IS NULL
                      AND r.attrs->'query'=('{canonical(fixed)}'::jsonb || jsonb_build_object(
                        'sid',NEW.sid::text,'start_date',NEW.report_date::text,'end_date',NEW.report_date::text))))))
    THEN
        RAISE EXCEPTION 'invalid_recheck_binding' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $body$;
REVOKE ALL ON FUNCTION v6.focus_recheck_validate() FROM PUBLIC;
CREATE TRIGGER focus_recheck_binding BEFORE INSERT ON v6.focus_recheck
    FOR EACH ROW EXECUTE FUNCTION v6.focus_recheck_validate();

CREATE OR REPLACE VIEW v6.focus_release_day AS
  SELECT m.store_id,m.scope_id,m.release_id,o.report_date,o.batch_id
  FROM v6.focus_manifest m JOIN v6.focus_origin o
    ON o.store_id=m.store_id AND o.scope_id=m.scope_id AND o.sid=m.sid
       AND o.report_date BETWEEN m.first_day AND m.last_day
       AND m.batches->>o.report_date::text=o.batch_id
       AND ((o.report_date<m.effective_day AND o.legacy_release_id=m.legacy_release_id)
            OR (o.report_date>=m.effective_day AND o.receipt_id IS NOT NULL)
            OR (o.report_date<m.effective_day AND o.receipt_id=o.batch_id AND EXISTS (
                SELECT FROM v6.focus_recheck k
                WHERE k.store_id=m.store_id AND k.sid=m.sid AND k.scope_id=m.scope_id
                  AND k.report_date=o.report_date AND k.batch_id=o.batch_id
                  AND k.prior_batch_id<>k.batch_id AND k.release_id<=m.release_id
                  AND k.checked_at=o.received_at AND o.verified_at<=m.published_at
                  AND EXISTS (
                    -- An unrelated newer version cannot borrow the approval.
                    -- The whole path must keep the same day and approved batch.
                    WITH RECURSIVE lineage(id,prev,stamp,last_day) AS (
                      SELECT m.release_id,m.previous_id,m.published_at,m.last_day
                      UNION ALL
                      SELECT p.release_id,p.previous_id,p.published_at,p.last_day
                      FROM lineage a JOIN v6.focus_manifest p ON p.release_id=a.prev
                      WHERE p.release_id<a.id AND p.release_id>=k.release_id
                        AND p.store_id=m.store_id AND p.sid=m.sid AND p.scope_id=m.scope_id
                        AND p.legacy_release_id=m.legacy_release_id AND p.first_day=m.first_day
                        AND p.effective_day=m.effective_day AND p.last_day<=a.last_day
                        AND p.published_at<=a.stamp AND p.batches->>o.report_date::text=o.batch_id
                    )
                    SELECT FROM lineage WHERE id=k.release_id AND prev=k.prior_release_id
                         AND last_day=k.run_day AND stamp>=o.verified_at
                  )
            )));
"""


def install(db, role=LOGIN):
    """Install once under the owner's transaction. Isolated fixtures may omit grants."""
    isolated = bool(re.fullmatch("test_[a-z0-9_]+", db.info.dbname or ""))
    require(isolated or db.info.dbname == DATABASE, "invalid_recheck_database")
    require(role == "ruiyi_pc_app" or isolated and
            (role is None or re.fullmatch("test_[a-z0-9_]{1,58}", role)), "invalid_application_role")
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='2s'")
        require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended("
                           "'ruiyi:gotonovo-us:focus-publication/1',0))").fetchone() == (True,),
                "focus_publisher_busy")
        require(db.execute("SELECT to_regclass('v6.focus_recheck') IS NULL "
                           "AND to_regclass('v6.focus_release_day') IS NOT NULL").fetchone() == (True,),
                "unexpected_recheck_schema")
        db.execute(schema())
        if role is not None:
            db.execute(sql.SQL("REVOKE ALL ON v6.focus_recheck FROM {}; "
                               "GRANT SELECT,INSERT ON v6.focus_recheck TO {}").format(
                                   sql.Identifier(role), sql.Identifier(role)))
            rights = db.execute("""
                SELECT has_table_privilege(%s,'v6.focus_recheck','SELECT'),
                       has_table_privilege(%s,'v6.focus_recheck','INSERT'),
                       has_table_privilege(%s,'v6.focus_recheck','UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'),
                       has_any_column_privilege(%s,'v6.focus_recheck','UPDATE,REFERENCES')
                """, (role,)*4).fetchone()
            require(rights == (True, True, False, False), "invalid_recheck_grants")
    return {"status": "installed"}
