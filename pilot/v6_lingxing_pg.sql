-- Raw, append-only input receipts in the existing test database, independent of release state.
CREATE SCHEMA IF NOT EXISTS lx_source;
REVOKE ALL ON SCHEMA lx_source FROM PUBLIC;
CREATE TABLE IF NOT EXISTS lx_source.binding (
    store_id text PRIMARY KEY CHECK(lower(store_id)='gotonovo-us'),
    sid bigint NOT NULL CHECK(sid>0),
    profile_id text NOT NULL CHECK(profile_id ~ '^[1-9][0-9]{0,30}$'),
    marketplace text NOT NULL CHECK(marketplace='US'),
    timezone text NOT NULL CHECK(timezone='America/Los_Angeles'),
    registration_basis text NOT NULL CHECK(registration_basis='campaign_receipt_and_scoped_mcp_read'),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (store_id,sid,profile_id)
);
CREATE TABLE IF NOT EXISTS lx_source.receipt (
    store_id text NOT NULL REFERENCES lx_source.binding,
    receipt_id text NOT NULL CHECK(receipt_id ~ '^[0-9a-f]{64}$'),
    origin text NOT NULL,
    object_name text NOT NULL,
    acquired_at timestamptz NOT NULL, received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    content bytea NOT NULL, byte_sha256 text NOT NULL CHECK(byte_sha256=encode(sha256(content),'hex')),
    attrs jsonb NOT NULL CHECK(jsonb_typeof(attrs)='object'),
    PRIMARY KEY (store_id,receipt_id),
    CONSTRAINT receipt_origin_check CHECK (origin IN ('merchant-xlsx','lingxing-mcp') OR
      (origin='lingxing-openapi' AND (attrs->>'kind'='focus_product_capture_v1') IS TRUE
       AND object_name IN ('/bd/productPerformance/openApi/asinList','focus_product_observation_v1')))
);
CREATE TABLE IF NOT EXISTS lx_source.ad_capture (
    store_id text NOT NULL, sid bigint NOT NULL, profile_id text NOT NULL,
    capture_id text NOT NULL CHECK(capture_id ~ '^[0-9a-f]{64}$'),
    tool_id text NOT NULL CHECK(tool_id IN ('ad_operation_log_standard','ad_campaign_report','ad_campaign_group_report',
      'ad_campaign_keyword_report','ad_campaign_targeting_report','ad_campaign_search_term_report')),
    first_day date NOT NULL, last_day date NOT NULL CHECK(last_day>=first_day),
    filters jsonb NOT NULL CHECK(jsonb_typeof(filters)='object'),
    status text NOT NULL CHECK(status IN ('checked','empty')),
    expected integer NOT NULL CHECK(expected>=0),
    page_count integer NOT NULL CHECK(page_count>0),
    first_seen timestamptz NOT NULL, last_seen timestamptz NOT NULL CHECK(first_seen<=last_seen),
    reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (store_id,capture_id),
    FOREIGN KEY(store_id,sid,profile_id) REFERENCES lx_source.binding(store_id,sid,profile_id),
    CHECK((status='empty')=(expected=0))
);
CREATE TABLE IF NOT EXISTS lx_source.ad_row (
    store_id text NOT NULL, capture_id text NOT NULL, receipt_id text NOT NULL,
    page_no integer NOT NULL CHECK(page_no>0), row_no integer NOT NULL CHECK(row_no>0),
    object_key text NOT NULL CHECK (object_key ~ '^[a-f0-9]{64}$'),
    campaign_id text, group_id text, raw_payload jsonb NOT NULL CHECK(jsonb_typeof(raw_payload)='object'),
    PRIMARY KEY (store_id,capture_id,page_no,row_no), UNIQUE(store_id,capture_id,object_key),
    FOREIGN KEY(store_id,capture_id) REFERENCES lx_source.ad_capture(store_id,capture_id),
    FOREIGN KEY(store_id,receipt_id) REFERENCES lx_source.receipt(store_id,receipt_id)
);
CREATE INDEX IF NOT EXISTS ad_row_campaign ON lx_source.ad_row(store_id,campaign_id,group_id,capture_id);
CREATE TABLE IF NOT EXISTS lx_source.ad_page (
    store_id text NOT NULL, capture_id text NOT NULL, receipt_id text NOT NULL,
    page_no integer NOT NULL CHECK(page_no>0),row_count integer NOT NULL CHECK(row_count>=0),
    PRIMARY KEY(store_id,capture_id,page_no),
    FOREIGN KEY(store_id,capture_id) REFERENCES lx_source.ad_capture(store_id,capture_id),
    FOREIGN KEY(store_id,receipt_id) REFERENCES lx_source.receipt(store_id,receipt_id)
);
REVOKE ALL ON ALL TABLES IN SCHEMA lx_source FROM PUBLIC;
