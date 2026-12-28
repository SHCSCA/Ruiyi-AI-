-- Independent MCP US report snapshots. All original pages live in lx_source.receipt.
CREATE TABLE IF NOT EXISTS lx_source.term_batch (
    store_id text NOT NULL, sid bigint NOT NULL, profile_id text NOT NULL,
    capture_id text NOT NULL, report_day date NOT NULL, first_seen timestamptz NOT NULL,
    last_seen timestamptz NOT NULL, sealed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    row_count integer NOT NULL CHECK(row_count>=0), page_count integer NOT NULL CHECK(page_count>0),
    manifest_sha256 text NOT NULL CHECK(manifest_sha256 ~ '^[0-9a-f]{64}$'),
    sheet_totals jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(sheet_totals)='object'),
    PRIMARY KEY(store_id,capture_id),
    FOREIGN KEY(store_id,capture_id) REFERENCES lx_source.ad_capture(store_id,capture_id),
    FOREIGN KEY(store_id,sid,profile_id) REFERENCES lx_source.binding(store_id,sid,profile_id),
    CHECK(first_seen<=last_seen AND last_seen<=sealed_at),
    CHECK((first_seen AT TIME ZONE 'America/Los_Angeles')::date=(last_seen AT TIME ZONE 'America/Los_Angeles')::date
          AND report_day<=(first_seen AT TIME ZONE 'America/Los_Angeles')::date)
);
CREATE INDEX IF NOT EXISTS term_batch_recent ON lx_source.term_batch(store_id,profile_id,report_day,last_seen DESC,sealed_at DESC);
CREATE TABLE IF NOT EXISTS lx_source.term_item (
    store_id text NOT NULL, capture_id text NOT NULL,
    page_no integer NOT NULL CHECK(page_no>0), row_no integer NOT NULL CHECK(row_no>0),
    ad_type text NOT NULL CHECK(ad_type IN ('SP','SB','SD')),
    campaign_id text NOT NULL, campaign_name text, group_id text NOT NULL, group_name text,
    query_raw text NOT NULL CHECK(length(query_raw)>0),
    target_type text NOT NULL CHECK(target_type IN ('keyword','target','other')), target_text text,
    match_type text, target_id text,
    impressions bigint, clicks bigint, cost numeric, orders bigint, sales numeric, units bigint,
    cpc numeric, acos numeric, roas numeric,
    PRIMARY KEY(store_id,capture_id,page_no,row_no),
    FOREIGN KEY(store_id,capture_id) REFERENCES lx_source.term_batch(store_id,capture_id),
    FOREIGN KEY(store_id,capture_id,page_no,row_no)
        REFERENCES lx_source.ad_row(store_id,capture_id,page_no,row_no)
);
CREATE INDEX IF NOT EXISTS term_lookup ON lx_source.term_item(store_id,capture_id,ad_type,campaign_id,group_id);
CREATE INDEX IF NOT EXISTS term_event_lookup ON lx_source.ad_row(store_id,object_key);
REVOKE ALL ON lx_source.term_batch,lx_source.term_item FROM PUBLIC;
