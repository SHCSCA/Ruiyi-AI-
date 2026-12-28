-- Independent daily group receipts. A campaign-sharded capture is never a full profile report.
CREATE TABLE IF NOT EXISTS lx_source.group_batch (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    profile_id text NOT NULL,
    report_day date NOT NULL,
    capture_id text NOT NULL,
    scope_kind text NOT NULL CHECK (scope_kind IN ('profile','campaigns')),
    campaign_ids text[] NOT NULL,
    status text NOT NULL CHECK (status IN ('matched','different','incomplete','empty')),
    row_count integer NOT NULL CHECK (row_count >= 0),
    page_count integer NOT NULL CHECK (page_count > 0),
    ad_types jsonb NOT NULL CHECK (jsonb_typeof(ad_types)='object'),
    summary jsonb NOT NULL CHECK (jsonb_typeof(summary)='object'),
    detail_totals jsonb NOT NULL CHECK (jsonb_typeof(detail_totals)='object'),
    differences jsonb NOT NULL CHECK (jsonb_typeof(differences)='array'),
    first_seen timestamptz NOT NULL,
    last_seen timestamptz NOT NULL,
    sealed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (store_id,capture_id),
    UNIQUE (store_id,capture_id,report_day),
    FOREIGN KEY (store_id,sid,profile_id) REFERENCES lx_source.binding(store_id,sid,profile_id),
    FOREIGN KEY (store_id,capture_id) REFERENCES lx_source.ad_capture(store_id,capture_id),
    CHECK ((scope_kind='profile') = (cardinality(campaign_ids)=0)),
    CHECK ((status IN ('matched','empty')) = (jsonb_array_length(differences)=0)),
    CHECK ((status='empty') = (row_count=0)),
    CHECK (first_seen<=last_seen AND last_seen<=sealed_at)
);
CREATE INDEX IF NOT EXISTS group_batch_selection
    ON lx_source.group_batch(store_id,profile_id,report_day,scope_kind,last_seen DESC);

CREATE TABLE IF NOT EXISTS lx_source.group_item (
    store_id text NOT NULL,
    capture_id text NOT NULL,
    report_day date NOT NULL,
    page_no integer NOT NULL,
    row_no integer NOT NULL,
    campaign_id text NOT NULL CHECK (campaign_id ~ '^[1-9][0-9]{0,30}$'),
    group_id text NOT NULL CHECK (group_id ~ '^[1-9][0-9]{0,30}$'),
    ad_type text NOT NULL CHECK (ad_type IN ('SP','SB','SBV','SD')),
    campaign_name text,
    name text,
    impressions bigint,
    clicks bigint,
    spends numeric,
    sales numeric,
    orders bigint,
    ad_units bigint,
    cpc numeric,
    acos numeric,
    roas numeric,
    PRIMARY KEY (store_id,capture_id,page_no,row_no),
    UNIQUE (store_id,capture_id,campaign_id,group_id),
    FOREIGN KEY (store_id,capture_id,report_day) REFERENCES lx_source.group_batch(store_id,capture_id,report_day),
    FOREIGN KEY (store_id,capture_id,page_no,row_no) REFERENCES lx_source.ad_row(store_id,capture_id,page_no,row_no)
);
COMMENT ON COLUMN lx_source.group_item.acos IS 'Lingxing GROUP percentage points, 24.90 means 24.90 percent';
CREATE INDEX IF NOT EXISTS group_item_history
    ON lx_source.group_item(store_id,ad_type,campaign_id,group_id,report_day,capture_id);
REVOKE ALL ON lx_source.group_batch,lx_source.group_item FROM PUBLIC;
