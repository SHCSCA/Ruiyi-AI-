"""Restricted, administrator-initiated reviews of one product in a pinned release.

Only status columns are mutable. Every reviewed date is bound to the product,
release, original batch and (for differences) a direct OpenAPI observation.
There is no collector, publisher or privilege elevation in this module.
"""
from datetime import date
import re

from psycopg import sql

from v6_deployment import DATABASE
from v6_focus import CHILDREN, PAIRS
from v6_focus_schema import COLUMNS
from v6_metrics import PERFORMANCE
from v6_pc_direct import LOGIN
from v6_release import require
from v6_store import canonical


ORIGIN_CHECK = f"""origin IN ('merchant-xlsx','lingxing-mcp') OR
    (origin='lingxing-openapi' AND (attrs->>'kind'='focus_product_capture_v1') IS TRUE
     AND object_name IN ('{PERFORMANCE}','focus_product_observation_v1'))"""
_KIND = "focus_manual_product_v1"
_EDITABLE = ("state", "updated_at", "token", "result_release_id", "reason")


def _origin():
    # Compare deparsed expressions on the same server, under the same lock
    # that protects the replacement. Never drop an unfamiliar constraint.
    return f"""
CREATE TEMP TABLE manual_origin_reference (
    origin text, attrs jsonb, object_name text,
    CONSTRAINT expected_origin CHECK ({ORIGIN_CHECK})
) ON COMMIT DROP;
LOCK TABLE lx_source.receipt IN ACCESS EXCLUSIVE MODE;
DO $guard$
DECLARE
    expected text;
    actual text;
BEGIN
    SELECT pg_get_expr(conbin,conrelid) INTO expected FROM pg_constraint
      WHERE conrelid='pg_temp.manual_origin_reference'::regclass AND conname='expected_origin';
    SELECT pg_get_expr(conbin,conrelid) INTO actual FROM pg_constraint
      WHERE conrelid='lx_source.receipt'::regclass AND conname='receipt_origin_check'
        AND contype='c' AND convalidated AND conislocal AND coninhcount=0;
    IF expected IS NULL OR actual IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'unknown_receipt_origin_check' USING ERRCODE='23514';
    END IF;
END $guard$;
ALTER TABLE lx_source.receipt DROP CONSTRAINT receipt_origin_check,
    ADD CONSTRAINT receipt_origin_check CHECK (({ORIGIN_CHECK}) OR
      ((origin='lingxing-openapi' AND object_name='{PERFORMANCE}'
        AND attrs->>'kind'='{_KIND}' AND attrs->>'job_id' ~ '^[0-9a-f]{{64}}$'
        AND attrs->>'prior_batch_id' ~ '^[0-9a-f]{{64}}$'
        AND attrs->>'day' ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$'
        AND jsonb_typeof(attrs->'query')='object') IS TRUE));
"""


def _literals(values):
    return ",".join(f"'{s}'" for s in sorted(values))


def _tables():
    return f"""
CREATE TABLE v6.product_review_job (
    job_id text PRIMARY KEY CHECK (job_id ~ '^[0-9a-f]{{64}}$'),
    store_id text NOT NULL CHECK (lower(store_id)='gotonovo-us'),
    sid bigint NOT NULL CHECK (sid>0),
    scope_id text NOT NULL CHECK (scope_id ~ '^[0-9a-f]{{64}}$'),
    username text NOT NULL CHECK (username ~ '^[a-z0-9][a-z0-9_.-]{{2,63}}$'),
    parent_asin text CHECK (parent_asin IN ({_literals(PAIRS)})),
    child_asin text CHECK (child_asin IN ({_literals(CHILDREN)})),
    first_day date NOT NULL,
    last_day date NOT NULL,
    base_release_id bigint NOT NULL REFERENCES v6.focus_manifest(release_id),
    state text NOT NULL DEFAULT 'queued' CHECK (state IN
        ('queued','running','preview','confirmed','applied','cancelled','failed','expired','unchanged')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL DEFAULT clock_timestamp()+interval '48 hours',
    token text CHECK (token ~ '^[0-9a-f]{{64}}$'),
    result_release_id bigint REFERENCES v6.focus_manifest(release_id),
    reason text,
    CHECK ((parent_asin IS NULL) <> (child_asin IS NULL)),
    CHECK (isfinite(first_day) AND isfinite(last_day) AND last_day-first_day BETWEEN 0 AND 364),
    CHECK (isfinite(created_at) AND isfinite(updated_at) AND isfinite(expires_at)
           AND updated_at>=created_at AND expires_at>created_at),
    CHECK (state NOT IN ('preview','confirmed','applied') OR token IS NOT NULL),
    CHECK ((state='applied' AND result_release_id IS NOT NULL AND result_release_id>base_release_id)
        OR (state='unchanged' AND result_release_id=base_release_id)
        OR (state<>'applied' AND result_release_id IS NULL))
);
CREATE INDEX product_review_pending ON v6.product_review_job(store_id,scope_id,state,created_at,job_id)
    WHERE state IN ('queued','running','confirmed','preview');
CREATE INDEX product_review_owner ON v6.product_review_job(store_id,scope_id,username,created_at DESC);
CREATE TABLE v6.product_review_day (
    job_id text NOT NULL REFERENCES v6.product_review_job(job_id),
    report_date date NOT NULL,
    prior_batch_id text NOT NULL REFERENCES v6.focus_origin(batch_id),
    checked_at timestamptz NOT NULL CHECK (isfinite(checked_at)),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[0-9a-f]{{64}}$'),
    receipt_id text UNIQUE CHECK (receipt_id ~ '^[0-9a-f]{{64}}$'),
    changes jsonb NOT NULL CHECK (jsonb_typeof(changes)='object'),
    PRIMARY KEY (job_id,report_date),
    CHECK ((receipt_id IS NULL)=(changes='{{}}'::jsonb))
);
REVOKE ALL ON v6.product_review_job,v6.product_review_day FROM PUBLIC;
CREATE TRIGGER review_immutable BEFORE DELETE OR TRUNCATE ON v6.product_review_job
    FOR EACH STATEMENT EXECUTE FUNCTION v6.focus_immutable();
CREATE TRIGGER review_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.product_review_day
    FOR EACH STATEMENT EXECUTE FUNCTION v6.focus_immutable();
"""


_JOB = """
CREATE FUNCTION v6.product_review_job_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog AS $body$
DECLARE
    day_count bigint;
    has_change boolean;
BEGIN
    IF NEW.state NOT IN ('cancelled','failed','expired') AND NEW.updated_at>=NEW.expires_at THEN
        RAISE EXCEPTION 'manual_review_expired' USING ERRCODE='23514';
    END IF;
    IF NEW.state NOT IN ('cancelled','failed','expired') AND NOT EXISTS (
        SELECT FROM v6.sys_accounts a
        WHERE a.username=NEW.username AND a.active IS TRUE AND a.role='admin'
    ) THEN
        RAISE EXCEPTION 'manual_review_requires_admin' USING ERRCODE='23514';
    END IF;
    IF TG_OP='INSERT' THEN
        IF NEW.state<>'queued' OR NEW.token IS NOT NULL OR NEW.result_release_id IS NOT NULL
           OR NOT EXISTS (
                SELECT FROM v6.focus_manifest m
                WHERE m.release_id=NEW.base_release_id AND m.store_id=NEW.store_id
                  AND m.sid=NEW.sid AND m.scope_id=NEW.scope_id AND m.published_at<=NEW.created_at
                  AND NEW.first_day>=greatest(m.first_day,m.last_day-365) AND NEW.last_day<m.last_day
           ) THEN
            RAISE EXCEPTION 'invalid_review_scope' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF (NEW.job_id,NEW.store_id,NEW.sid,NEW.scope_id,NEW.username,NEW.parent_asin,NEW.child_asin,
        NEW.first_day,NEW.last_day,NEW.base_release_id,NEW.created_at,NEW.expires_at)
       IS DISTINCT FROM
       (OLD.job_id,OLD.store_id,OLD.sid,OLD.scope_id,OLD.username,OLD.parent_asin,OLD.child_asin,
        OLD.first_day,OLD.last_day,OLD.base_release_id,OLD.created_at,OLD.expires_at)
       OR NEW.updated_at<OLD.updated_at OR (OLD.token IS NOT NULL AND NEW.token IS DISTINCT FROM OLD.token)
       OR (NEW.token IS NOT NULL AND OLD.token IS NULL AND NEW.state<>'preview')
       OR NOT (
           (OLD.state='queued' AND NEW.state IN ('running','cancelled','failed','expired'))
        OR (OLD.state='running' AND NEW.state IN ('running','preview','unchanged','cancelled','failed','expired'))
        OR (OLD.state='preview' AND NEW.state IN ('confirmed','cancelled','failed','expired'))
        OR (OLD.state='confirmed' AND NEW.state IN ('applied','failed','expired'))
       ) THEN
        RAISE EXCEPTION 'invalid_review_transition' USING ERRCODE='23514';
    END IF;
    IF NEW.state IN ('preview','unchanged') THEN
        SELECT count(*),bool_or(d.receipt_id IS NOT NULL) INTO day_count,has_change
        FROM v6.product_review_day d WHERE d.job_id=NEW.job_id;
        IF day_count<>NEW.last_day-NEW.first_day+1 OR has_change IS DISTINCT FROM (NEW.state='preview') THEN
            RAISE EXCEPTION 'incomplete_manual_review' USING ERRCODE='23514';
        END IF;
    END IF;
    IF NEW.state='applied' AND NOT EXISTS (
        SELECT FROM v6.focus_manifest m WHERE m.release_id=NEW.result_release_id
          AND m.store_id=NEW.store_id AND m.sid=NEW.sid AND m.scope_id=NEW.scope_id
    ) THEN
        RAISE EXCEPTION 'invalid_review_result' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $body$;
REVOKE ALL ON FUNCTION v6.product_review_job_guard() FROM PUBLIC;
CREATE TRIGGER review_job_guard BEFORE INSERT OR UPDATE ON v6.product_review_job
    FOR EACH ROW EXECUTE FUNCTION v6.product_review_job_guard();
"""


def _require_day():
    # Validate the reverse link at commit. Unrelated regular and MCP inserts
    # never schedule the deferred trigger.
    return f"""
CREATE FUNCTION v6.product_review_receipt_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog AS $body$
BEGIN
    IF NOT EXISTS (
        SELECT FROM v6.product_review_day d JOIN v6.product_review_job j USING(job_id)
        WHERE d.job_id=NEW.attrs->>'job_id' AND j.store_id=NEW.store_id
          AND d.receipt_id=NEW.receipt_id AND d.changes<>'{{}}'::jsonb
    ) THEN
        RAISE EXCEPTION 'missing_review_day' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $body$;
REVOKE ALL ON FUNCTION v6.product_review_receipt_guard() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER review_receipt_guard AFTER INSERT ON lx_source.receipt
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.origin='lingxing-openapi' AND NEW.attrs->>'kind'='{_KIND}')
    EXECUTE FUNCTION v6.product_review_receipt_guard();
"""


def _daily():
    from v6_focus_openapi import query
    fixed = query(1, date(2026, 1, 1))
    for name in ("sid", "start_date", "end_date", "search_value", "length"):
        del fixed[name]
    groups = " ".join(f"WHEN '{parent}' THEN ARRAY[{_literals(children)}]::text[]"
                      for parent, children in sorted(PAIRS.items()))
    return f"""
CREATE FUNCTION v6.product_review_day_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog AS $body$
DECLARE
    j v6.product_review_job%ROWTYPE;
    allowed text[];
    child text;
    fields jsonb;
    col text;
    pair jsonb;
    skus jsonb;
BEGIN
    -- Serialize a final date against cancellation and preview sealing. Dates
    -- stay pinned to the original version even when a worker spans midnight.
    SELECT * INTO j FROM v6.product_review_job WHERE job_id=NEW.job_id FOR UPDATE;
    IF NOT FOUND OR j.state<>'running' OR NEW.report_date NOT BETWEEN j.first_day AND j.last_day
       OR NEW.checked_at<j.created_at OR NEW.checked_at>=j.expires_at
       OR NOT EXISTS (SELECT FROM v6.sys_accounts a WHERE a.username=j.username AND a.active IS TRUE AND a.role='admin')
       OR NOT EXISTS (
            SELECT FROM v6.focus_release_day d
            WHERE d.release_id=j.base_release_id AND d.store_id=j.store_id AND d.scope_id=j.scope_id
              AND d.report_date=NEW.report_date AND d.batch_id=NEW.prior_batch_id
       ) THEN
        RAISE EXCEPTION 'invalid_review_day' USING ERRCODE='23514';
    END IF;
    allowed := CASE j.parent_asin {groups} ELSE ARRAY[j.child_asin]::text[] END;
    IF NEW.receipt_id IS NOT NULL AND NOT EXISTS (
        SELECT FROM lx_source.receipt r
        WHERE r.store_id=j.store_id AND r.receipt_id=NEW.receipt_id
          AND r.origin='lingxing-openapi' AND r.object_name='{PERFORMANCE}'
          AND r.byte_sha256=NEW.source_sha256 AND r.acquired_at=NEW.checked_at
          AND r.attrs->>'kind'='{_KIND}' AND r.attrs->>'day'=NEW.report_date::text
          AND r.attrs->>'job_id'=j.job_id AND r.attrs->>'prior_batch_id'=NEW.prior_batch_id
          AND r.attrs->'query'=('{canonical(fixed)}'::jsonb || jsonb_build_object(
              'sid',j.sid::text,'start_date',NEW.report_date::text,'end_date',NEW.report_date::text,
              'search_value',allowed,'length',cardinality(allowed)))
    ) THEN
        RAISE EXCEPTION 'invalid_review_receipt' USING ERRCODE='23514';
    END IF;
    IF jsonb_typeof(NEW.changes) IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'invalid_review_changes' USING ERRCODE='23514';
    END IF;
    FOR child,fields IN SELECT * FROM jsonb_each(NEW.changes) LOOP
        IF NOT child=ANY(allowed) OR fields='{{}}'::jsonb OR jsonb_typeof(fields)<>'object' THEN
            RAISE EXCEPTION 'invalid_review_child' USING ERRCODE='23514';
        END IF;
        FOR col,pair IN SELECT * FROM jsonb_each(fields) LOOP
            IF col NOT IN ({_literals((*COLUMNS, 'seller_skus'))}) OR jsonb_typeof(pair)<>'array' THEN
                RAISE EXCEPTION 'invalid_review_field' USING ERRCODE='23514';
            END IF;
            IF jsonb_array_length(pair)<>2 OR pair->0=pair->1 THEN
                RAISE EXCEPTION 'invalid_review_values' USING ERRCODE='23514';
            END IF;
            IF col='seller_skus' THEN
                FOR skus IN SELECT value FROM jsonb_array_elements(pair) LOOP
                    IF jsonb_typeof(skus)<>'array' THEN
                        RAISE EXCEPTION 'invalid_review_skus' USING ERRCODE='23514';
                    END IF;
                    IF jsonb_array_length(skus)<>(SELECT count(DISTINCT value)
                        FROM jsonb_array_elements(skus)
                        WHERE jsonb_typeof(value)='string' AND btrim(value#>>'{{}}')<>'') THEN
                        RAISE EXCEPTION 'invalid_review_skus' USING ERRCODE='23514';
                    END IF;
                END LOOP;
                IF (pair->0) @> (pair->1) AND (pair->1) @> (pair->0) THEN
                    RAISE EXCEPTION 'invalid_review_skus' USING ERRCODE='23514';
                END IF;
            ELSIF jsonb_typeof(pair->0) NOT IN ('number','null')
               OR jsonb_typeof(pair->1) NOT IN ('number','null') THEN
                RAISE EXCEPTION 'invalid_review_values' USING ERRCODE='23514';
            END IF;
        END LOOP;
    END LOOP;
    RETURN NEW;
END $body$;
REVOKE ALL ON FUNCTION v6.product_review_day_guard() FROM PUBLIC;
CREATE TRIGGER review_day_guard BEFORE INSERT ON v6.product_review_day
    FOR EACH ROW EXECUTE FUNCTION v6.product_review_day_guard();
"""


def schema():
    return _origin() + _tables() + _JOB + _daily() + _require_day()


def install(db, role=LOGIN):
    """Require the original origin check and leave all previous grants unchanged."""
    isolated = bool(re.fullmatch("test_[a-z0-9_]+", db.info.dbname or ""))
    require(isolated or db.info.dbname == DATABASE, "invalid_review_database")
    require(role == "ruiyi_pc_app" or isolated and (role is None or
            isinstance(role,str) and re.fullmatch("test_[a-z0-9_]{1,58}",role)), "invalid_application_role")
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='1s'")
        require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended("
                           "'ruiyi:gotonovo-us:focus-publication/1',0))").fetchone() == (True,),
                "focus_publisher_busy")
        require(db.execute("""SELECT to_regclass('v6.product_review_job') IS NULL
               AND to_regclass('v6.product_review_day') IS NULL
               AND to_regclass('v6.focus_release_day') IS NOT NULL
               AND to_regclass('v6.sys_accounts') IS NOT NULL""").fetchone() == (True,),
                "unexpected_review_schema")
        db.execute(schema())
        if role is not None:
            db.execute(sql.SQL("""
                REVOKE ALL ON v6.product_review_job,v6.product_review_day FROM {role};
                GRANT SELECT,INSERT ON v6.product_review_job,v6.product_review_day TO {role};
                GRANT UPDATE ({columns}) ON v6.product_review_job TO {role}
                """).format(role=sql.Identifier(role),columns=sql.SQL(",").join(map(sql.Identifier,_EDITABLE))))
            for table in ("product_review_job","product_review_day"):
                rights = db.execute("""
                    SELECT has_table_privilege(%s,oid,'SELECT'),has_table_privilege(%s,oid,'INSERT'),
                           has_table_privilege(%s,oid,'UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'),
                           ARRAY(SELECT a.attname::text FROM pg_attribute a
                                 WHERE a.attrelid=t.oid AND a.attnum>0 AND NOT a.attisdropped
                                   AND has_column_privilege(%s,t.oid,a.attnum,'UPDATE') ORDER BY a.attnum)
                    FROM pg_class t WHERE t.relnamespace='v6'::regnamespace AND t.relname=%s
                    """,(role,role,role,role,table)).fetchone()
                editable = list(_EDITABLE) if table=="product_review_job" else []
                require(rights==(True,True,False,editable),"invalid_review_grants")
    return {"status":"installed"}
