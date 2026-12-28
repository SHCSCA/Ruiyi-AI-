-- Independent single-day Sponsored Brands reports. The default attribution window is not an OpenAPI window.
CREATE TABLE IF NOT EXISTS lx_source.brand_day_batch (
    store_id text NOT NULL, sid bigint NOT NULL, profile_id text NOT NULL,
    capture_id text NOT NULL CHECK(capture_id ~ '^[0-9a-f]{64}$'),
    report_day date NOT NULL, tool_id text NOT NULL CHECK(tool_id='ad_campaign_report'),
    status text NOT NULL CHECK(status IN ('checked','empty')),
    first_seen timestamptz NOT NULL, last_seen timestamptz NOT NULL,
    sealed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    row_count integer NOT NULL CHECK(row_count>=0), page_count integer NOT NULL CHECK(page_count>0),
    active_rows integer NOT NULL CHECK(active_rows BETWEEN 0 AND row_count),
    manifest_sha256 text NOT NULL CHECK(manifest_sha256 ~ '^[0-9a-f]{64}$'),
    sheet_totals jsonb NOT NULL CHECK(jsonb_typeof(sheet_totals)='object'),
    PRIMARY KEY(store_id,capture_id),
    FOREIGN KEY(store_id,sid,profile_id) REFERENCES lx_source.binding(store_id,sid,profile_id),
    CHECK(first_seen<=last_seen AND last_seen<=sealed_at AND (status='empty')=(row_count=0)),
    CHECK((first_seen AT TIME ZONE 'America/Los_Angeles')::date=(last_seen AT TIME ZONE 'America/Los_Angeles')::date
          AND (first_seen AT TIME ZONE 'America/Los_Angeles')::date-report_day BETWEEN 0 AND 2)
);
CREATE INDEX IF NOT EXISTS brand_day_latest ON lx_source.brand_day_batch
    (store_id,profile_id,report_day,last_seen DESC,sealed_at DESC);
CREATE TABLE IF NOT EXISTS lx_source.brand_day_page (
    store_id text NOT NULL, capture_id text NOT NULL, page_no int NOT NULL CHECK(page_no>0),
    row_count integer NOT NULL CHECK(row_count BETWEEN 0 AND 200),
    received_at timestamptz NOT NULL, request jsonb NOT NULL CHECK(jsonb_typeof(request)='object'),
    body_gzip bytea NOT NULL,
    gzip_sha256 bytea NOT NULL CHECK(sha256(body_gzip)=gzip_sha256),
    body_sha256 text NOT NULL CHECK(body_sha256 ~ '^[0-9a-f]{64}$'),
    items_sha256 text NOT NULL CHECK(items_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY(store_id,capture_id,page_no),
    FOREIGN KEY(store_id,capture_id) REFERENCES lx_source.brand_day_batch(store_id,capture_id)
        DEFERRABLE INITIALLY DEFERRED
);
CREATE TABLE IF NOT EXISTS lx_source.brand_day_item (
    store_id text NOT NULL, capture_id text NOT NULL, page_no integer NOT NULL,
    row_no integer NOT NULL CHECK(row_no BETWEEN 2 AND 201),
    campaign_id text NOT NULL, campaign_name text, state text,
    kind text NOT NULL CHECK(kind IN ('SB','SBV','UNKNOWN','MIXED')),
    creative_types text[] NOT NULL, creative_asins text[] NOT NULL,
    template_count integer CHECK(template_count>=0),
    impressions bigint NOT NULL,clicks bigint NOT NULL,spends numeric NOT NULL,sales numeric NOT NULL,
    orders bigint NOT NULL,ad_units bigint,cpc numeric,acos numeric,roas numeric,
    PRIMARY KEY(store_id,capture_id,page_no,row_no),
    UNIQUE(store_id,capture_id,campaign_id),
    FOREIGN KEY(store_id,capture_id,page_no) REFERENCES lx_source.brand_day_page(store_id,capture_id,page_no)
        DEFERRABLE INITIALLY DEFERRED
);
REVOKE ALL ON lx_source.brand_day_batch,lx_source.brand_day_page,lx_source.brand_day_item FROM PUBLIC;
