-- Single-store historical evidence. Never sum an export with the matching API reports.
CREATE TABLE IF NOT EXISTS v6.merchant_source (
    store_id text NOT NULL REFERENCES v6.dim_stores(store_id),
    sid bigint NOT NULL CHECK(sid>0),
    file_sha256 text NOT NULL CHECK(file_sha256 ~ '^[a-f0-9]{64}$'),
    source_kind text NOT NULL CHECK(source_kind IN ('performance','operations')),
    version text NOT NULL, sheet text NOT NULL, header jsonb NOT NULL CHECK(jsonb_typeof(header)='array'),
    time_label text NOT NULL, first_day date NOT NULL, last_day date NOT NULL CHECK(last_day>=first_day),
    row_count integer NOT NULL CHECK(row_count>0), workbook bytea NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,file_sha256),
    UNIQUE(store_id,file_sha256,source_kind),
    CHECK(file_sha256=encode(sha256(workbook),'hex'))
);
CREATE TABLE IF NOT EXISTS v6.merchant_row (
    store_id text NOT NULL, file_sha256 text NOT NULL,
    source_kind text NOT NULL, row_no integer NOT NULL CHECK(row_no>1), report_date date NOT NULL,
    raw_payload jsonb NOT NULL CHECK(jsonb_typeof(raw_payload)='object'),
    PRIMARY KEY(store_id,file_sha256,row_no), UNIQUE(store_id,file_sha256,source_kind,row_no,report_date),
    FOREIGN KEY(store_id,file_sha256,source_kind) REFERENCES v6.merchant_source(store_id,file_sha256,source_kind)
);
CREATE TABLE IF NOT EXISTS v6.merchant_product_day (
    store_id text NOT NULL, file_sha256 text NOT NULL,
    source_kind text NOT NULL DEFAULT 'performance' CHECK(source_kind='performance'),
    row_no integer NOT NULL, report_date date NOT NULL,
    child_asin text NOT NULL, parent_asin text, seller_skus text[] NOT NULL,
    metrics jsonb NOT NULL CHECK(jsonb_typeof(metrics)='object'),
    PRIMARY KEY(store_id,file_sha256,report_date,child_asin), UNIQUE(store_id,file_sha256,row_no),
    FOREIGN KEY(store_id,file_sha256,source_kind,row_no,report_date)
        REFERENCES v6.merchant_row(store_id,file_sha256,source_kind,row_no,report_date)
);
CREATE TABLE IF NOT EXISTS v6.merchant_ad_event (
    store_id text NOT NULL, file_sha256 text NOT NULL, source_kind text NOT NULL DEFAULT 'operations'
        CHECK(source_kind='operations'), row_no integer NOT NULL, report_date date NOT NULL,
    local_time timestamp without time zone NOT NULL, channel text, campaign_name text, group_name text,
    object_type text NOT NULL, origin text NOT NULL, action text NOT NULL, outcome text NOT NULL,
    counted boolean NOT NULL, duplicate_of integer, detail jsonb NOT NULL CHECK(jsonb_typeof(detail)='object'),
    PRIMARY KEY(store_id,file_sha256,row_no), CHECK(local_time::date=report_date),
    FOREIGN KEY(store_id,file_sha256,source_kind,row_no,report_date)
        REFERENCES v6.merchant_row(store_id,file_sha256,source_kind,row_no,report_date)
);
CREATE INDEX IF NOT EXISTS merchant_event_day_lookup ON v6.merchant_ad_event(store_id,report_date,local_time,row_no);
CREATE OR REPLACE VIEW v6.merchant_inventory AS
SELECT store_id,sid,file_sha256,source_kind,version,sheet,header,time_label,first_day,last_day,row_count,imported_at
FROM v6.merchant_source;
REVOKE ALL ON v6.merchant_source,v6.merchant_row,v6.merchant_product_day,v6.merchant_ad_event,v6.merchant_inventory FROM PUBLIC;
