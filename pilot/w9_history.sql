-- Cold channel evidence is stored once per closed business day and authorized scope.
-- A catalog binds only a monotonically increasing watermark and two dates. Existing
-- release ids never gain access to evidence recovered after they were published.
CREATE TABLE IF NOT EXISTS w5.ad_history_seal (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    store_id text NOT NULL CHECK (store_id='GOTONOVO-US'),
    scope_key text NOT NULL CHECK(scope_key ~ '^[a-f0-9]{64}$'),
    pacific_date date NOT NULL,
    ad_type text NOT NULL CHECK(ad_type IN ('SP','SB','SBV','SD')),
    source_catalog text,
    receipt jsonb NOT NULL CHECK(jsonb_typeof(receipt)='object'),
    evidence_sha256 text NOT NULL CHECK(evidence_sha256 ~ '^[a-f0-9]{64}$'),
    UNIQUE(store_id,scope_key,pacific_date,ad_type),
    FOREIGN KEY(store_id,source_catalog) REFERENCES w5.ad_catalog_receipt
);
CREATE INDEX IF NOT EXISTS history_complete_day ON w5.ad_channel_coverage(store_id,pacific_date,ad_type)
    WHERE complete;
CREATE TABLE IF NOT EXISTS w5.ad_history_fact (
    seq bigint NOT NULL REFERENCES w5.ad_history_seal,
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL,group_id text NOT NULL,
    child_asin text NOT NULL,impressions bigint,clicks bigint,spend numeric NOT NULL CHECK(spend>=0),
    orders bigint[],sales numeric[],portfolio_id text,
    PRIMARY KEY(seq,campaign_id,group_id,child_asin)
);
CREATE TABLE IF NOT EXISTS w5.ad_history_sp (
    seq bigint NOT NULL REFERENCES w5.ad_history_seal,
    parents text[] NOT NULL CHECK(cardinality(parents)=1 AND array_position(parents,NULL) IS NULL),
    portfolio_id text NOT NULL,spend numeric NOT NULL CHECK(spend>=0),
    PRIMARY KEY(seq,portfolio_id)
);
CREATE TABLE IF NOT EXISTS w5.ad_history_pin (
    store_id text NOT NULL,catalog_id text NOT NULL,scope_key text NOT NULL,
    first_day date NOT NULL,last_day date NOT NULL,watermark bigint NOT NULL CHECK(watermark>=0),
    CHECK(last_day-first_day=333),
    PRIMARY KEY(store_id,catalog_id),
    FOREIGN KEY(store_id,catalog_id) REFERENCES w5.ad_catalog_receipt
);
REVOKE ALL ON w5.ad_history_seal,w5.ad_history_fact,w5.ad_history_sp,w5.ad_history_pin
    FROM PUBLIC,ruiyi_web_reader,ruiyi_pc_app;

-- The owner resolves the signed catalog and performs the same row checks as the hot tables.
CREATE OR REPLACE VIEW w5.ad_history_bound WITH (security_barrier=true) AS
    SELECT p.store_id,p.catalog_id,s.seq,s.ad_type,s.pacific_date
      FROM w5.ad_history_pin p JOIN w5.ad_catalog_release a USING(store_id,catalog_id)
      JOIN w5.ad_history_seal s USING(store_id,scope_key)
     WHERE p.store_id=current_setting('w5.store',true)
       AND a.release_id=nullif(current_setting('w5.release',true),'')::bigint
       AND s.pacific_date BETWEEN p.first_day AND p.last_day AND s.seq<=p.watermark;
CREATE OR REPLACE VIEW w5.ad_history_daily WITH (security_barrier=true) AS
    SELECT b.store_id,b.catalog_id,f.parents,b.ad_type,f.campaign_id,f.group_id,b.pacific_date,f.child_asin,
           f.impressions,f.clicks,f.spend,f.orders,f.sales,f.portfolio_id
      FROM w5.ad_history_bound b JOIN w5.ad_history_fact f USING(seq)
     WHERE w5.asins_allowed(b.store_id,f.parents);
CREATE OR REPLACE VIEW w5.ad_history_portfolio WITH (security_barrier=true) AS
    SELECT b.store_id,b.catalog_id,p.parents,p.portfolio_id,b.pacific_date,p.spend
      FROM w5.ad_history_bound b JOIN w5.ad_history_sp p USING(seq)
     WHERE b.ad_type='SP' AND w5.full_scope(b.store_id);
REVOKE ALL ON w5.ad_history_bound,w5.ad_history_daily,w5.ad_history_portfolio FROM PUBLIC,ruiyi_pc_app;
GRANT SELECT ON w5.ad_history_bound,w5.ad_history_daily,w5.ad_history_portfolio TO ruiyi_web_reader;
