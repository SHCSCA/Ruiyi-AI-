"""Additive schema for the four-family preview. Historical facts stay in place."""
from v6_focus_project import _COUNTS
from v6_store import PRODUCT_FIELDS
from v6_release import require
from v6_focus import MIN_RELEASE,MAX_RELEASE,PAIRS

OBJECTS=("focus_origin","focus_item","focus_manifest","focus_release_day","focus_batch","focus_product_daily")
COLUMNS=tuple(PRODUCT_FIELDS.values())


def _pair(alias):
    # Internal constants validated at module import. No request text is SQL.
    return "("+" OR ".join(
        f"({alias}.parent_asin='{p}' AND {alias}.child_asin IN ("+
        ",".join("'"+c+"'" for c in sorted(children))+"))" for p,children in PAIRS.items())+")"


def schema():
    spec=", ".join(column+(" bigint" if k in _COUNTS else " numeric")
                   for k,column in PRODUCT_FIELDS.items())
    columns=", ".join("d."+name for name in COLUMNS)
    pairs=", ".join(f"('{p}','{c}')" for p in sorted(PAIRS) for c in sorted(PAIRS[p]))
    return f"""
CREATE TABLE v6.focus_origin (
    store_id text NOT NULL CHECK (lower(store_id)='gotonovo-us'),
    sid bigint NOT NULL CHECK(sid>0),
    scope_id text NOT NULL CHECK (scope_id ~ '^[a-f0-9]{{64}}$'),
    batch_id text PRIMARY KEY CHECK(batch_id ~ '^[a-f0-9]{{64}}$'),
    report_date date NOT NULL,
    legacy_release_id bigint,
    legacy_scope text,
    receipt_id text,
    fact_key text,
    received_at timestamptz NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (received_at<=verified_at AND (received_at AT TIME ZONE 'America/Los_Angeles')::date>=report_date),
    CHECK ((legacy_release_id IS NOT NULL AND legacy_scope IS NOT NULL AND fact_key IS NULL
            AND receipt_id IS NULL AND legacy_scope<>scope_id)
        OR (legacy_release_id IS NULL AND legacy_scope IS NULL AND fact_key IS NOT NULL
            AND fact_key ~ '^[a-f0-9]{{64}}$' AND receipt_id IS NOT NULL AND batch_id=receipt_id)),
    FOREIGN KEY (store_id,receipt_id) REFERENCES lx_source.receipt(store_id,receipt_id)
);
CREATE INDEX focus_origin_day ON v6.focus_origin(store_id,scope_id,report_date);
CREATE TABLE v6.focus_item (
    fact_key text NOT NULL CHECK(fact_key ~ '^[a-f0-9]{{64}}$'),
    row_no integer NOT NULL CHECK(row_no BETWEEN 1 AND 28),
    child_asin text NOT NULL,
    parent_asin text NOT NULL,
    seller_skus text[] NOT NULL,
    raw_payload jsonb NOT NULL CHECK(raw_payload ? '_focus_row_sha256'),
    {spec},
    PRIMARY KEY(fact_key,row_no),
    UNIQUE(fact_key,child_asin),
    CHECK ({_pair('focus_item')})
);
CREATE TABLE v6.focus_manifest (
    release_id bigint GENERATED ALWAYS AS IDENTITY (START WITH {MIN_RELEASE} MAXVALUE {MAX_RELEASE}) PRIMARY KEY,
    store_id text NOT NULL CHECK(lower(store_id)='gotonovo-us'),
    sid bigint NOT NULL CHECK(sid>0),
    scope_id text NOT NULL CHECK(scope_id ~ '^[a-f0-9]{{64}}$'),
    previous_id bigint REFERENCES v6.focus_manifest(release_id),
    legacy_release_id bigint NOT NULL CHECK(legacy_release_id>0 AND legacy_release_id<{MIN_RELEASE}),
    first_day date NOT NULL,
    effective_day date NOT NULL,
    last_day date NOT NULL,
    product_received_at timestamptz NOT NULL,
    published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    batches jsonb NOT NULL CHECK(jsonb_typeof(batches)='object'),
    manifest_sha256 text NOT NULL UNIQUE CHECK(manifest_sha256 ~ '^[0-9a-f]{{64}}$'),
    CHECK(first_day<effective_day AND effective_day<=last_day AND product_received_at<=published_at
        AND (product_received_at AT TIME ZONE 'America/Los_Angeles')::date=last_day
        AND (published_at AT TIME ZONE 'America/Los_Angeles')::date=last_day)
);
CREATE VIEW v6.focus_release_day AS
  SELECT m.store_id,m.scope_id,m.release_id,o.report_date,o.batch_id
  FROM v6.focus_manifest m JOIN v6.focus_origin o
    ON o.store_id=m.store_id AND o.scope_id=m.scope_id AND o.sid=m.sid
       AND o.report_date BETWEEN m.first_day AND m.last_day
       AND m.batches->>o.report_date::text=o.batch_id
       AND ((o.report_date<m.effective_day AND o.legacy_release_id=m.legacy_release_id)
            OR (o.report_date>=m.effective_day AND o.receipt_id IS NOT NULL));
CREATE VIEW v6.focus_batch AS
 SELECT o.store_id,o.sid,o.scope_id,o.batch_id,o.report_date AS first_day,o.report_date AS last_day,
        b.endpoint,b.source_kind,b.state,b.issues,b.currency,o.received_at,b.source_updated_at,
        b.verified_at,28 AS received_rows,28 AS expected_rows
   FROM v6.focus_origin o JOIN v6.sys_release_day r
     ON r.release_id=o.legacy_release_id AND r.store_id=o.store_id AND r.scope_id=o.legacy_scope
        AND r.batch_id=o.batch_id AND r.report_date=o.report_date
   JOIN v6.sys_batch b ON b.batch_id=r.batch_id AND b.store_id=r.store_id AND b.scope_id=r.scope_id
   WHERE b.first_day=o.report_date AND b.last_day=o.report_date AND b.sid=o.sid
         AND b.expected_rows=b.received_rows AND b.received_rows>=28 AND b.received_at=o.received_at
 UNION ALL
 SELECT o.store_id,o.sid,o.scope_id,o.batch_id,o.report_date,o.report_date,
        CASE WHEN t.origin='lingxing-openapi' THEN '/bd/productPerformance/openApi/asinList'
             ELSE 'query_product_performance_asin_lists' END,
        CASE WHEN t.origin='lingxing-openapi' THEN 'lingxing_openapi' ELSE 'lingxing_mcp' END,
        'checked','{{"blocking":[]}}'::jsonb,'USD',
        o.received_at,NULL::timestamptz,o.verified_at,28,28
   FROM v6.focus_origin o JOIN lx_source.receipt t USING(store_id,receipt_id)
   WHERE t.origin IN ('lingxing-mcp','lingxing-openapi')
     AND t.acquired_at=o.received_at AND t.attrs->>'kind'='focus_product_capture_v1'
     AND t.attrs->>'day'=o.report_date::text AND o.receipt_id=o.batch_id;
CREATE VIEW v6.focus_product_daily AS
 SELECT o.store_id,o.sid,o.scope_id,o.batch_id,o.report_date,d.child_asin,d.parent_asin,
        d.page_no,d.row_no,d.seller_skus,d.raw_payload,d.currency_code,d.source_scope,d.captured_at,{columns}
   FROM v6.focus_origin o
   CROSS JOIN (VALUES {pairs}) AS allowed(parent_asin,child_asin)
   CROSS JOIN LATERAL (
     SELECT x.* FROM v6.dwd_product_performance_daily x
      WHERE x.store_id=o.store_id AND x.scope_id=o.legacy_scope AND x.report_date=o.report_date
        AND x.batch_id=o.batch_id AND x.child_asin=allowed.child_asin AND x.parent_asin=allowed.parent_asin
        AND x.sid=o.sid AND x.captured_at=o.received_at AND x.currency_code='USD' AND x.source_scope='asin'
      OFFSET 0
   ) d
   WHERE o.legacy_release_id IS NOT NULL
 UNION ALL
 SELECT o.store_id,o.sid,o.scope_id,o.batch_id,o.report_date,d.child_asin,d.parent_asin,
        1,d.row_no,d.seller_skus,d.raw_payload,'USD','asin',o.received_at,{columns}
   FROM v6.focus_origin o JOIN v6.focus_item d USING(fact_key)
   WHERE o.receipt_id IS NOT NULL AND {_pair('d')};
REVOKE ALL ON {",".join("v6."+n for n in OBJECTS)} FROM PUBLIC;
CREATE FUNCTION v6.focus_immutable() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
 RAISE EXCEPTION 'focus evidence is append-only';
END $$;
REVOKE ALL ON FUNCTION v6.focus_immutable() FROM PUBLIC;
"""+"\n".join(f"CREATE TRIGGER focus_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.{name} "
                 "FOR EACH STATEMENT EXECUTE FUNCTION v6.focus_immutable();" for name in OBJECTS[:3])


def install(db):
    """One transaction. Never replace any previously installed object."""
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:focus-v1-install',0))")
        require(not db.execute("""SELECT EXISTS(SELECT FROM pg_class WHERE relnamespace=to_regnamespace('v6')
              AND relname=ANY(%s::text[]))""",(list(OBJECTS),)).fetchone()[0],"focus_schema_present")
        db.execute(schema())


def grant_application(db):
    """The existing host process may append new evidence and read its projections."""
    from v6_pc_direct import LOGIN
    require(LOGIN=="ruiyi_pc_app","invalid_application_role")
    with db.transaction():
        db.execute("""GRANT SELECT ON v6.focus_release_day,v6.focus_batch,
                          v6.focus_product_daily TO ruiyi_pc_app;
                      GRANT SELECT,INSERT ON v6.focus_origin,v6.focus_item,
                          v6.focus_manifest TO ruiyi_pc_app;
                      GRANT USAGE ON SEQUENCE v6.focus_manifest_release_id_seq TO ruiyi_pc_app""")
        for name in OBJECTS:
            perms=db.execute("""SELECT has_table_privilege(%s,oid,'SELECT'),
                        has_table_privilege(%s,oid,'INSERT'),
                        has_table_privilege(%s,oid,'UPDATE,DELETE,TRUNCATE')
                    FROM pg_catalog.pg_class WHERE relnamespace='v6'::regnamespace AND relname=%s""",
                    (LOGIN,LOGIN,LOGIN,name)).fetchone()
            require(perms==(True,name in OBJECTS[:3],False),"invalid_focus_grants")
