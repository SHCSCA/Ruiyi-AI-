-- Membership is bound to the same date as the measurements. Amounts are never
-- split across advertised products. Array positions are 1/7/14/30 day windows.
CREATE TABLE IF NOT EXISTS w5.dm_campaign_daily (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT transaction_timestamp(),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL,
    asins text[] NOT NULL,
    name text, state text, method text,
    budget numeric, template text, base_budget numeric, template_fields jsonb,
    modifiers jsonb,
    placement_complete boolean NOT NULL,
    impressions bigint, clicks bigint, spend numeric,
    orders bigint[] CHECK(cardinality(orders)=4), sales numeric[] CHECK(cardinality(sales)=4),
    PRIMARY KEY(store_id,sid,marketplace,pacific_date,batch_id,campaign_id)
);
CREATE TABLE IF NOT EXISTS w5.dm_ad_group_daily (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT transaction_timestamp(),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL,
    group_id text NOT NULL,
    asins text[] NOT NULL, active_asins text[] NOT NULL,
    campaign_parents text[], name text, state text, default_bid numeric,
    term_state text NOT NULL, config_complete boolean NOT NULL, negative_complete boolean NOT NULL,
    impressions bigint, clicks bigint, spend numeric,
    orders bigint[] CHECK(cardinality(orders)=4), sales numeric[] CHECK(cardinality(sales)=4),
    PRIMARY KEY(store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id)
);
CREATE INDEX IF NOT EXISTS w5_ad_group_range ON w5.dm_ad_group_daily
    (store_id,sid,marketplace,campaign_id,group_id,pacific_date,batch_id);
CREATE TABLE IF NOT EXISTS w5.dm_search_term_daily (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT transaction_timestamp(),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL,
    group_id text NOT NULL,
    term text NOT NULL, target_id text NOT NULL, match_type text NOT NULL,
    target_label text, target_kind text NOT NULL, ordinal integer NOT NULL,
    impressions bigint, clicks bigint, spend numeric,
    orders bigint[] CHECK(cardinality(orders)=4), sales numeric[] CHECK(cardinality(sales)=4),
    PRIMARY KEY(store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id,ordinal)
);
CREATE INDEX IF NOT EXISTS w5_term_range ON w5.dm_search_term_daily
    (store_id,sid,marketplace,campaign_id,group_id,pacific_date,batch_id);
CREATE INDEX IF NOT EXISTS w5_term_compare ON w5.dm_search_term_daily
    (store_id,sid,marketplace,md5(term),pacific_date,batch_id);
CREATE TABLE IF NOT EXISTS w5.dm_placement_daily (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT transaction_timestamp(),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL, placement text NOT NULL, modifier numeric,
    impressions bigint, clicks bigint, spend numeric,
    orders bigint[] CHECK(cardinality(orders)=4), sales numeric[] CHECK(cardinality(sales)=4),
    PRIMARY KEY(store_id,sid,marketplace,campaign_id,pacific_date,batch_id,placement)
);
CREATE TABLE IF NOT EXISTS w5.ad_target_day (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT transaction_timestamp(),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL,
    group_id text NOT NULL,
    target_id text NOT NULL, target_kind text NOT NULL, label text,
    match_type text, state text, bid numeric, configured boolean NOT NULL,
    impressions bigint, clicks bigint, spend numeric,
    orders bigint[] CHECK(cardinality(orders)=4), sales numeric[] CHECK(cardinality(sales)=4),
    PRIMARY KEY(store_id,sid,marketplace,campaign_id,group_id,pacific_date,batch_id,target_kind,target_id)
);
CREATE TABLE IF NOT EXISTS w5.ad_negative_day (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT transaction_timestamp(),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL,
    group_id text NOT NULL,
    origin_level text NOT NULL, object_id text NOT NULL, label text, match_type text, kind text,
    source text, effective_at timestamptz, created_at timestamptz, observed_at timestamptz NOT NULL,
    PRIMARY KEY(store_id,sid,marketplace,campaign_id,group_id,pacific_date,batch_id,
                origin_level,kind,object_id)
);
CREATE TABLE IF NOT EXISTS w5.ad_group_hour (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT transaction_timestamp(),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL,
    group_id text NOT NULL,
    hour_label smallint NOT NULL CHECK(hour_label BETWEEN 0 AND 23),
    impressions bigint, clicks bigint, spend numeric, orders bigint, sales numeric,
    PRIMARY KEY(store_id,sid,marketplace,campaign_id,group_id,pacific_date,batch_id,hour_label)
);
-- Coverage is distinct from a monetary observation. No verified #6 means
-- no group values, even if the entire historical period has source logs.
CREATE TABLE IF NOT EXISTS w5.ad_day_seal (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT transaction_timestamp(),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    group_count integer NOT NULL CHECK(group_count>=0),
    log_complete boolean NOT NULL,
    expected_slots smallint NOT NULL,
    proof_count integer NOT NULL,
    PRIMARY KEY(store_id,sid,marketplace,pacific_date,batch_id)
);
DO $policies$
DECLARE n text;
BEGIN
  FOREACH n IN ARRAY ARRAY['dm_campaign_daily','dm_ad_group_daily','dm_search_term_daily',
                            'dm_placement_daily','ad_target_day','ad_negative_day','ad_group_hour','ad_day_seal']
  LOOP
    EXECUTE format('REVOKE ALL ON TABLE w5.%I FROM PUBLIC',n);
    EXECUTE format('ALTER TABLE w5.%I ENABLE ROW LEVEL SECURITY',n);
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename=n AND policyname='w5_ad_scope') THEN
      EXECUTE format('CREATE POLICY w5_ad_scope ON w5.%I FOR SELECT TO ruiyi_web_reader
                      USING (w5.asins_allowed(store_id,parents))',n);
    END IF;
    EXECUTE format('GRANT SELECT ON TABLE w5.%I TO ruiyi_web_reader',n);
  END LOOP;
END;
$policies$;
