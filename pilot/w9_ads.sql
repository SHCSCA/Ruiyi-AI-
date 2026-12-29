-- Owner-only checksummed source. The web role sees only individual projected rows.
CREATE TABLE IF NOT EXISTS w5.ad_catalog_receipt (
    store_id text NOT NULL,sid bigint NOT NULL,marketplace text NOT NULL CHECK(marketplace='US'),
    scope_version bigint NOT NULL,catalog_id text NOT NULL CHECK(length(catalog_id)=64),
    through_day date NOT NULL,verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    evidence jsonb NOT NULL,PRIMARY KEY(store_id,catalog_id)
);
REVOKE ALL ON w5.ad_catalog_receipt FROM PUBLIC,ruiyi_web_reader,ruiyi_pc_app;
CREATE INDEX IF NOT EXISTS ad_catalog_newest ON w5.ad_catalog_receipt(store_id,through_day DESC,verified_at DESC);

CREATE TABLE IF NOT EXISTS w5.ad_directory (
    store_id text NOT NULL,catalog_id text NOT NULL,parents text[] NOT NULL,
    ad_type text NOT NULL CHECK(ad_type IN ('SP','SB','SBV','SD')),campaign_id text NOT NULL,
    group_id text NOT NULL DEFAULT '',asins text[] NOT NULL,observed_day date NOT NULL,
    name text,state text NOT NULL CHECK(state IN ('PAUSED','ENABLED','ARCHIVED')),
    method text,daily_budget numeric,template text,base_budget numeric,default_bid numeric,
    portfolio_id text,portfolio_name text,
    CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    CHECK(array_position(asins,NULL) IS NULL AND
        ((ad_type IN ('SB','SBV') AND cardinality(asins)=0 AND group_id='') OR
         (ad_type IN ('SP','SD') AND cardinality(asins)>0))),
    PRIMARY KEY(store_id,catalog_id,ad_type,campaign_id,group_id),
    FOREIGN KEY(store_id,catalog_id) REFERENCES w5.ad_catalog_receipt
);
CREATE TABLE IF NOT EXISTS w5.ad_channel_day (
    store_id text NOT NULL,catalog_id text NOT NULL,parents text[] NOT NULL,
    ad_type text NOT NULL,campaign_id text NOT NULL,group_id text NOT NULL DEFAULT '',
    pacific_date date NOT NULL,child_asin text NOT NULL DEFAULT '',
    impressions bigint,clicks bigint,spend numeric NOT NULL,orders bigint[],sales numeric[],
    CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    CHECK((ad_type IN ('SP','SB','SBV') AND group_id='' AND child_asin='')
       OR (ad_type='SD' AND group_id<>'' AND length(child_asin)=10)),
    CHECK(cardinality(orders)=4 AND cardinality(sales)=4),
    PRIMARY KEY(store_id,catalog_id,ad_type,pacific_date,campaign_id,group_id,child_asin),
    FOREIGN KEY(store_id,catalog_id,ad_type,campaign_id,group_id) REFERENCES w5.ad_directory
);
CREATE TABLE IF NOT EXISTS w5.ad_membership (
    store_id text NOT NULL,catalog_id text NOT NULL,parents text[] NOT NULL,
    campaign_id text NOT NULL,group_id text NOT NULL,child_asin text NOT NULL,days date[] NOT NULL,
    CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    PRIMARY KEY(store_id,catalog_id,campaign_id,group_id,child_asin),
    FOREIGN KEY(store_id,catalog_id) REFERENCES w5.ad_catalog_receipt
);
CREATE TABLE IF NOT EXISTS w5.ad_channel_event (
    store_id text NOT NULL,catalog_id text NOT NULL,parents text[] NOT NULL,
    ad_type text NOT NULL,campaign_id text NOT NULL,group_id text NOT NULL DEFAULT '',
    pacific_date date NOT NULL,occurred_at timestamptz NOT NULL,event_key text NOT NULL,
    kind text NOT NULL,action text NOT NULL,source text NOT NULL,before_value text,after_value text,
    CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    PRIMARY KEY(store_id,catalog_id,ad_type,campaign_id,pacific_date,event_key),
    FOREIGN KEY(store_id,catalog_id,ad_type,campaign_id,group_id) REFERENCES w5.ad_directory
);
CREATE TABLE IF NOT EXISTS w5.ad_portfolio_day (
    store_id text NOT NULL,catalog_id text NOT NULL,parents text[] NOT NULL,
    portfolio_id text NOT NULL,pacific_date date NOT NULL,spend numeric NOT NULL,
    CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    PRIMARY KEY(store_id,catalog_id,portfolio_id,pacific_date),
    FOREIGN KEY(store_id,catalog_id) REFERENCES w5.ad_catalog_receipt
);
CREATE TABLE IF NOT EXISTS w5.ad_channel_coverage (
    store_id text NOT NULL,catalog_id text NOT NULL,ad_type text NOT NULL,
    pacific_date date NOT NULL,complete boolean NOT NULL,
    PRIMARY KEY(store_id,catalog_id,ad_type,pacific_date),
    FOREIGN KEY(store_id,catalog_id) REFERENCES w5.ad_catalog_receipt
);
DO $w9$
DECLARE n text;
BEGIN
  FOREACH n IN ARRAY ARRAY['ad_directory','ad_channel_day','ad_membership','ad_channel_event','ad_portfolio_day','ad_channel_coverage']
  LOOP
    EXECUTE format('REVOKE ALL ON w5.%I FROM PUBLIC,ruiyi_pc_app',n);
    EXECUTE format('ALTER TABLE w5.%I ENABLE ROW LEVEL SECURITY',n);
    IF NOT EXISTS(SELECT FROM pg_policies WHERE schemaname='w5' AND tablename=n AND policyname='pilot_only') THEN
      EXECUTE format('CREATE POLICY pilot_only ON w5.%I FOR SELECT TO ruiyi_web_reader USING
          (EXISTS (SELECT 1 FROM w5.ad_catalog_release b WHERE b.store_id=%I.store_id
           AND b.catalog_id=%I.catalog_id AND b.release_id=nullif(current_setting(''w5.release'',true),'''')::bigint)
           AND %s)',n,n,n,CASE WHEN n='ad_channel_coverage' THEN 'store_id=current_setting(''w5.store'',true)'
           WHEN n='ad_portfolio_day' THEN 'w5.full_scope(store_id)'
           ELSE 'w5.asins_allowed(store_id,parents)' END);
    END IF;
    EXECUTE format('GRANT SELECT ON w5.%I TO ruiyi_web_reader',n);
  END LOOP;
END; $w9$;
