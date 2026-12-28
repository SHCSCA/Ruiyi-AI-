-- The owner inserts a new proof only after the daily membership and five additive
-- controls match. Independent proof time is never substituted for a V6 timestamp.
CREATE SCHEMA IF NOT EXISTS w4;
REVOKE ALL ON SCHEMA w4 FROM PUBLIC;
CREATE TABLE IF NOT EXISTS w4.parent_receipt (
    store_id text NOT NULL,
    sid bigint NOT NULL CHECK (sid > 0),
    scope_id text NOT NULL CHECK (scope_id ~ '^[a-f0-9]{64}$'),
    report_date date NOT NULL,
    child_batch text NOT NULL CHECK (child_batch ~ '^[a-f0-9]{64}$'),
    anchor_release bigint NOT NULL CHECK (anchor_release > 0),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{64}$'),
    request_sha256 text NOT NULL CHECK (request_sha256 ~ '^[a-f0-9]{64}$'),
    received_at timestamptz NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    parent_count integer NOT NULL CHECK (parent_count>0),
    child_count integer NOT NULL CHECK (child_count>=parent_count),
    CHECK (received_at<=verified_at),
    PRIMARY KEY (store_id,sid,scope_id,report_date,child_batch),
    UNIQUE (store_id,sid,scope_id,report_date,child_batch,anchor_release,source_sha256)
);
CREATE TABLE IF NOT EXISTS w4.parent_traffic_day (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    scope_id text NOT NULL,
    report_date date NOT NULL,
    child_batch text NOT NULL,
    anchor_release bigint NOT NULL,
    source_sha256 text NOT NULL,
    parent_asin text NOT NULL CHECK (parent_asin ~ '^[A-Z0-9]{10}$'),
    child_count integer NOT NULL CHECK (child_count>0),
    member_sha256 text NOT NULL CHECK (member_sha256 ~ '^[a-f0-9]{64}$'),
    sessions_total bigint NOT NULL CHECK (sessions_total>=0),
    page_views_total bigint NOT NULL CHECK (page_views_total>=0),
    order_items bigint NOT NULL,
    volume bigint NOT NULL,
    amount numeric NOT NULL,
    spend numeric NOT NULL,
    ad_sales_amount numeric NOT NULL,
    FOREIGN KEY (store_id,sid,scope_id,report_date,child_batch,anchor_release,source_sha256)
        REFERENCES w4.parent_receipt(store_id,sid,scope_id,report_date,child_batch,anchor_release,source_sha256),
    PRIMARY KEY (store_id,sid,scope_id,report_date,child_batch,parent_asin)
);
CREATE INDEX IF NOT EXISTS w4_parent_lookup ON w4.parent_traffic_day
    (store_id,sid,scope_id,parent_asin,report_date DESC);
REVOKE ALL ON w4.parent_receipt,w4.parent_traffic_day FROM PUBLIC;
GRANT USAGE ON SCHEMA w4 TO ruiyi_pc_app;
GRANT SELECT ON w4.parent_traffic_day TO ruiyi_pc_app;
ALTER TABLE w4.parent_traffic_day ENABLE ROW LEVEL SECURITY;
DO $policy$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w4'
                   AND tablename='parent_traffic_day' AND policyname='w4_parent_limit') THEN
        CREATE POLICY w4_parent_limit ON w4.parent_traffic_day FOR SELECT TO ruiyi_pc_app
          USING (store_id=current_setting('w4.traffic_store',true)
             AND parent_asin=ANY(string_to_array(current_setting('w4.traffic_allowed',true),',')));
    END IF;
END;
$policy$;
