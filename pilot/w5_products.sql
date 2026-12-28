-- Immutable compact ASIN/parent facts. A new source batch or parent proof makes a new key.
-- Rates are raw fractions for a single child/day only. All aggregates use exact components.
CREATE TABLE IF NOT EXISTS w5.dm_child_daily (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    parent_asin text NOT NULL,
    child_asin text NOT NULL,
    child_count integer NOT NULL CHECK (child_count>0),
    sales numeric, spend numeric, ad_sales numeric,
    orders bigint, units bigint, impressions bigint, clicks bigint, ad_orders bigint, ad_units bigint,
    natural_orders bigint, sessions bigint, page_views bigint, stock bigint, dos numeric,
    acos numeric, tacos numeric, roas numeric, ctr numeric, cpc numeric, ad_cvr numeric,
    volume_cvr numeric, cvr numeric, title text, has_image boolean NOT NULL DEFAULT false,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (store_id,pacific_date,batch_id,parent_asin,child_asin),
    CHECK (child_asin<>'' AND child_count=1 AND parent_asin<>'')
);
CREATE TABLE IF NOT EXISTS w5.dm_parent_daily (
    LIKE w5.dm_child_daily INCLUDING DEFAULTS,
    PRIMARY KEY (store_id,pacific_date,batch_id,parent_asin),
    CHECK(child_asin='' AND child_count>0 AND parent_asin<>'')
);
-- One row per store/day only when the reader is entitled to ALL component families.
CREATE TABLE IF NOT EXISTS w5.product_store_day (
    LIKE w5.dm_child_daily INCLUDING DEFAULTS,
    parents text[] NOT NULL,
    PRIMARY KEY (store_id,pacific_date,batch_id),
    CHECK (cardinality(parents)>0 AND child_count>=cardinality(parents))
);
-- Hot date windows reuse the same exact columns. The hash binds every ordered underlying day key.
CREATE TABLE IF NOT EXISTS w5.product_window (
    LIKE w5.dm_child_daily INCLUDING DEFAULTS,
    first_day date NOT NULL,
    PRIMARY KEY (store_id,pacific_date,first_day,batch_id,parent_asin,child_asin),
    CHECK(first_day<pacific_date AND child_count>0)
);
REVOKE ALL ON w5.dm_child_daily,w5.dm_parent_daily,w5.product_store_day,w5.product_window FROM PUBLIC;
GRANT SELECT ON w5.dm_child_daily,w5.dm_parent_daily,w5.product_store_day,w5.product_window TO ruiyi_web_reader;
ALTER TABLE w5.dm_child_daily ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.dm_parent_daily ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.product_store_day ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.product_window ENABLE ROW LEVEL SECURITY;

DO $policy$
DECLARE relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['dm_child_daily','dm_parent_daily','product_window'] LOOP
        IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename=relation
                       AND policyname='scoped_family_read') THEN
            EXECUTE format('CREATE POLICY scoped_family_read ON w5.%I FOR SELECT TO ruiyi_web_reader
                              USING (w5.parent_allowed(store_id,parent_asin))',relation);
        END IF;
    END LOOP;
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='product_store_day'
                   AND policyname='scoped_store_read') THEN
        CREATE POLICY scoped_store_read ON w5.product_store_day FOR SELECT TO ruiyi_web_reader
        USING (w5.asins_allowed(store_id,parents));
    END IF;
END;
$policy$;
