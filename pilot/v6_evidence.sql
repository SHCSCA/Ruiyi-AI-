-- This schema is deliberately disjoint from the existing public warehouse.
REVOKE CREATE ON SCHEMA v6 FROM PUBLIC;

CREATE TABLE IF NOT EXISTS v6.sys_contract (
    version text NOT NULL,
    endpoint_id integer NOT NULL CHECK (endpoint_id > 0),
    endpoint text,
    definition jsonb NOT NULL,
    definition_hash text NOT NULL CHECK (length(definition_hash)=64),
    PRIMARY KEY(version,endpoint_id)
);

-- One batch identifies a single query (all its pages), never a mutable "latest" row.
CREATE TABLE IF NOT EXISTS v6.sys_batch (
    batch_id text PRIMARY KEY CHECK (batch_id ~ '^[a-f0-9]{64}$'),
    store_id text NOT NULL REFERENCES v6.dim_stores(store_id),
    sid bigint NOT NULL,
    endpoint text NOT NULL,
    scope_id text NOT NULL,
    scope jsonb NOT NULL,
    source_kind text NOT NULL CHECK(source_kind IN ('response','extracted','legacy')),
    first_day date NOT NULL, last_day date NOT NULL CHECK(last_day>=first_day),
    currency text NOT NULL,
    source_updated_at timestamptz,
    received_at timestamptz NOT NULL,
    contract_version text NOT NULL,
    expected_rows bigint CHECK(expected_rows>=0),
    received_rows bigint NOT NULL CHECK(received_rows>=0),
    page_count int NOT NULL CHECK(page_count>0),
    state text NOT NULL CHECK(state IN ('captured','partial','quarantine','empty','checked')),
    issues jsonb NOT NULL DEFAULT '[]',
    verified_at timestamptz,
    UNIQUE(store_id,scope_id,batch_id),
    CHECK (state <> 'checked' OR
        (expected_rows IS NOT NULL AND received_rows=expected_rows AND received_rows>0 AND verified_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS sys_batch_window ON v6.sys_batch
  (store_id,endpoint,scope_id,first_day,last_day,received_at DESC);

CREATE TABLE IF NOT EXISTS v6.ods_response (
    batch_id text NOT NULL REFERENCES v6.sys_batch,
    page_no integer NOT NULL CHECK(page_no>=1),
    request jsonb NOT NULL,
    request_sha256 text NOT NULL,
    request_id text, source_time_text text,
    observed_at timestamptz NOT NULL,
    row_count bigint NOT NULL CHECK(row_count>=0),
    total bigint,
    body_sha256 text NOT NULL CHECK(length(body_sha256)=64),
    body_gzip bytea NOT NULL,
    gzip_sha256 bytea NOT NULL CHECK(gzip_sha256=sha256(body_gzip)),
    PRIMARY KEY (batch_id,page_no)
);
-- Record ordinal, not a shortened hash of a normalized search term, identifies a raw row.
CREATE TABLE IF NOT EXISTS v6.ods_record (
    batch_id text NOT NULL,
    page_no integer NOT NULL,
    row_no integer NOT NULL CHECK(row_no>0),
    raw_payload jsonb NOT NULL,
    nested_json jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY(batch_id,page_no,row_no),
    FOREIGN KEY(batch_id,page_no) REFERENCES v6.ods_response(batch_id,page_no)
);
CREATE TABLE IF NOT EXISTS v6.ods_archive (
    store_id text NOT NULL REFERENCES v6.dim_stores,
    archive_key text NOT NULL, relative_path text NOT NULL,
    sha256_hex text NOT NULL CHECK(length(sha256_hex)=64),
    content_gzip bytea NOT NULL CHECK(encode(sha256(content_gzip),'hex')=sha256_hex),
    report_date date, source_kind text NOT NULL, record_count bigint,
    granularity text NOT NULL,
    captured_at timestamptz,
    imported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,archive_key,relative_path,sha256_hex)
);
CREATE TABLE IF NOT EXISTS v6.dim_listing_history (
    store_id text NOT NULL REFERENCES v6.dim_stores,
    seller_sku text NOT NULL,
    child_asin text NOT NULL,
    valid_from date NOT NULL,
    valid_until date,
    parent_asin text,
    batch_id text NOT NULL REFERENCES v6.sys_batch,
    raw_payload jsonb NOT NULL,
    PRIMARY KEY(store_id,child_asin,seller_sku,valid_from),
    CHECK(valid_until IS NULL OR valid_until>valid_from)
);
-- No btree_gist privilege required. Serialize each MSKU before testing half-open validity.
CREATE OR REPLACE FUNCTION v6.check_listing_history() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.store_id||'/'||NEW.seller_sku,0));
    IF EXISTS (SELECT 1 FROM v6.dim_listing_history h
               WHERE h.store_id=NEW.store_id AND h.seller_sku=NEW.seller_sku
                 AND daterange(h.valid_from,h.valid_until,'[)') && daterange(NEW.valid_from,NEW.valid_until,'[)')
                 AND (TG_OP='INSERT' OR (h.store_id,h.child_asin,h.seller_sku,h.valid_from)
                         IS DISTINCT FROM (OLD.store_id,OLD.child_asin,OLD.seller_sku,OLD.valid_from))) THEN
        RAISE EXCEPTION 'overlapping MSKU ownership';
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER listing_history_guard BEFORE INSERT OR UPDATE ON v6.dim_listing_history
FOR EACH ROW EXECUTE FUNCTION v6.check_listing_history();

CREATE TABLE IF NOT EXISTS v6.sys_release (
    release_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    store_id text NOT NULL REFERENCES v6.dim_stores,
    scope_id text NOT NULL, first_day date NOT NULL, last_day date NOT NULL,
    published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    manifest_sha256 text NOT NULL,
    is_intraday boolean NOT NULL,
    CHECK(first_day<=last_day),
    UNIQUE(store_id,scope_id,manifest_sha256),
    UNIQUE(release_id,store_id,scope_id)
);
CREATE TABLE IF NOT EXISTS v6.sys_release_day (
    release_id bigint NOT NULL,
    store_id text NOT NULL, scope_id text NOT NULL, report_date date NOT NULL,
    batch_id text NOT NULL,
    PRIMARY KEY(release_id,report_date),
    FOREIGN KEY(release_id,store_id,scope_id) REFERENCES v6.sys_release(release_id,store_id,scope_id),
    FOREIGN KEY(store_id,scope_id,batch_id) REFERENCES v6.sys_batch(store_id,scope_id,batch_id)
);
CREATE INDEX IF NOT EXISTS release_day_history ON v6.sys_release_day(store_id,scope_id,report_date,release_id DESC);

CREATE TABLE IF NOT EXISTS v6.dwd_ad_purchased_asin (
    store_id text NOT NULL, report_date date NOT NULL,
    ad_type text NOT NULL, profile_id text NOT NULL, campaign_id text NOT NULL,
    ad_group_id text, advertised_asin text, purchased_asin text NOT NULL,
    attribution_type text NOT NULL, batch_id text NOT NULL, page_no int NOT NULL, row_no int NOT NULL,
    raw_payload jsonb NOT NULL, captured_at timestamptz NOT NULL,
    PRIMARY KEY (batch_id,page_no,row_no),
    FOREIGN KEY(batch_id,page_no,row_no) REFERENCES v6.ods_record
);
CREATE INDEX IF NOT EXISTS purchased_asin_lookup ON v6.dwd_ad_purchased_asin
   (store_id,profile_id,report_date,purchased_asin,attribution_type);

ALTER TABLE v6.dwd_product_performance_daily
    ADD CONSTRAINT perf_batch_scope FOREIGN KEY (store_id,scope_id,batch_id)
      REFERENCES v6.sys_batch(store_id,scope_id,batch_id),
    ADD CONSTRAINT perf_row_source FOREIGN KEY (batch_id,page_no,row_no)
      REFERENCES v6.ods_record(batch_id,page_no,row_no);
CREATE INDEX IF NOT EXISTS perf_batch ON v6.dwd_product_performance_daily(batch_id,page_no,row_no);

-- A check records both its inputs and any disagreement. Results never change facts.
CREATE TABLE IF NOT EXISTS v6.sys_reconciliation (
    check_id text PRIMARY KEY,
    store_id text NOT NULL REFERENCES v6.dim_stores,
    scope_id text NOT NULL,
    kind text NOT NULL,
    first_day date NOT NULL,last_day date NOT NULL,
    inputs jsonb NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('matched','different','insufficient')),
    results jsonb NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS v6.sys_capture_checkpoint (
    store_id text NOT NULL REFERENCES v6.dim_stores, task_key text NOT NULL,
    report_date date NOT NULL, endpoint text NOT NULL,
    phase text NOT NULL, attempt int NOT NULL DEFAULT 0,
    status text NOT NULL CHECK(status IN ('pending','running','retry','captured','failed','checked')),
    lease_until timestamptz, last_error text, last_batch text REFERENCES v6.sys_batch,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,task_key)
);
