-- Append-only evidence. The immutable v6 rank observations are not used as a cache.
CREATE SCHEMA IF NOT EXISTS w4;
REVOKE ALL ON SCHEMA w4 FROM PUBLIC;
GRANT USAGE ON SCHEMA w4 TO ruiyi_pc_app;
CREATE TABLE IF NOT EXISTS w4.xiyou_run (
    store_id text NOT NULL,
    marketplace text NOT NULL,
    slot timestamptz NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,marketplace,slot)
);
CREATE TABLE IF NOT EXISTS w4.xiyou_cost (
    store_id text NOT NULL,
    marketplace text NOT NULL,
    slot timestamptz NOT NULL,
    operation text NOT NULL CHECK (operation IN ('rank','bid')),
    ordinal integer NOT NULL CHECK (ordinal>=0),
    credits integer CHECK (credits>=0),
    result text NOT NULL CHECK (result IN ('ok','failed')),
    request_size integer NOT NULL CHECK(request_size BETWEEN 1 AND 100),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,marketplace,slot,operation,ordinal),
    FOREIGN KEY(store_id,marketplace,slot) REFERENCES w4.xiyou_run
);
CREATE TABLE IF NOT EXISTS w4.xiyou_keyword_rank_cache (
    store_id text NOT NULL,
    marketplace text NOT NULL,
    slot timestamptz NOT NULL,
    child_asin text NOT NULL CHECK(child_asin ~ '^[A-Z0-9]{10}$'),
    keyword text NOT NULL CHECK (length(keyword) BETWEEN 1 AND 160),
    report_day date NOT NULL,
    status text NOT NULL CHECK (status IN ('ranked','unranked','unobserved','failed')),
    organic integer CHECK (organic>0),
    advertising integer CHECK (advertising>0),
    observed_at timestamptz NOT NULL,
    PRIMARY KEY(store_id,marketplace,slot,child_asin,keyword),
    FOREIGN KEY(store_id,marketplace,slot) REFERENCES w4.xiyou_run,
    CHECK ((organic IS NOT NULL OR advertising IS NOT NULL)=(status='ranked'))
);
CREATE INDEX IF NOT EXISTS rank_by_item_day ON w4.xiyou_keyword_rank_cache
    (store_id,marketplace,child_asin,keyword,report_day DESC,slot DESC);
CREATE TABLE IF NOT EXISTS w4.xiyou_keyword_bid_cache (
    store_id text NOT NULL,
    marketplace text NOT NULL,
    slot timestamptz NOT NULL,
    keyword text NOT NULL CHECK(length(keyword) BETWEEN 1 AND 160),
    status text NOT NULL CHECK(status IN ('returned','unobserved','failed')),
    cpc numeric CHECK(cpc>=0),
    min_bid numeric CHECK(min_bid>=0),
    max_bid numeric CHECK(max_bid>=min_bid),
    aba bigint CHECK(aba>0),
    weekly bigint CHECK(weekly>=0),
    difficulty numeric,
    period_start date,
    period_end date,
    observed_at timestamptz NOT NULL,
    PRIMARY KEY(store_id,marketplace,slot,keyword),
    FOREIGN KEY(store_id,marketplace,slot) REFERENCES w4.xiyou_run
);
CREATE INDEX IF NOT EXISTS bid_by_term_date ON w4.xiyou_keyword_bid_cache
    (store_id,marketplace,keyword,slot DESC);
REVOKE ALL ON w4.xiyou_run,w4.xiyou_cost,w4.xiyou_keyword_rank_cache,w4.xiyou_keyword_bid_cache FROM PUBLIC;
GRANT SELECT,INSERT ON w4.xiyou_run,w4.xiyou_cost,w4.xiyou_keyword_rank_cache,w4.xiyou_keyword_bid_cache
    TO ruiyi_pc_app;
ALTER TABLE w4.xiyou_keyword_rank_cache ENABLE ROW LEVEL SECURITY;
ALTER TABLE w4.xiyou_keyword_bid_cache ENABLE ROW LEVEL SECURITY;
DO $policy$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w4' AND tablename='xiyou_keyword_rank_cache'
                   AND policyname='rank_selection') THEN
        CREATE POLICY rank_selection ON w4.xiyou_keyword_rank_cache FOR SELECT TO ruiyi_pc_app
            USING (store_id=current_setting('w4.store',true) AND marketplace='US'
                   AND child_asin=current_setting('w4.selected_child',true));
        CREATE POLICY append_rank ON w4.xiyou_keyword_rank_cache FOR INSERT TO ruiyi_pc_app
            WITH CHECK (store_id=current_setting('w4.store',true) AND marketplace='US'
                AND child_asin=current_setting('w4.selected_child',true));
    END IF;
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w4' AND tablename='xiyou_keyword_bid_cache'
                   AND policyname='bid_selection') THEN
        CREATE POLICY bid_selection ON w4.xiyou_keyword_bid_cache FOR SELECT TO ruiyi_pc_app
            USING (store_id=current_setting('w4.store',true) AND marketplace='US');
        CREATE POLICY append_bid ON w4.xiyou_keyword_bid_cache FOR INSERT TO ruiyi_pc_app
            WITH CHECK (store_id=current_setting('w4.store',true) AND marketplace='US');
    END IF;
END;
$policy$;
ALTER TABLE w4.xiyou_keyword_rank_cache
    ADD COLUMN IF NOT EXISTS organic_page integer CHECK (organic_page>0),
    ADD COLUMN IF NOT EXISTS organic_page_rank integer CHECK (organic_page_rank>0),
    ADD COLUMN IF NOT EXISTS ad_page integer CHECK (ad_page>0),
    ADD COLUMN IF NOT EXISTS ad_page_rank integer CHECK (ad_page_rank>0);
-- One durable reservation per word. A successful cost row is its completion
-- receipt. No call is repeated automatically when a response or commit is lost.
CREATE TABLE IF NOT EXISTS w4.xiyou_rank_backfill (
    store_id text NOT NULL, marketplace text NOT NULL CHECK(marketplace='US'),
    child_asin text NOT NULL CHECK(child_asin ~ '^[A-Z0-9]{10}$'),
    keyword text NOT NULL CHECK(length(keyword) BETWEEN 1 AND 160),
    slot timestamptz NOT NULL, ordinal integer NOT NULL CHECK(ordinal>=0),
    through_day date NOT NULL, claimed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (store_id,marketplace,child_asin,keyword),
    UNIQUE (store_id,marketplace,slot,ordinal),
    FOREIGN KEY (store_id,marketplace,slot) REFERENCES w4.xiyou_run
);
-- Daily observations remain keyed by 4h slot in the original cache. Multiple
-- historical days from the same RPC use their own append-only date grain.
CREATE TABLE IF NOT EXISTS w4.xiyou_rank_trend_days (
    store_id text NOT NULL, marketplace text NOT NULL,
    child_asin text NOT NULL, keyword text NOT NULL, report_day date NOT NULL,
    observed_at timestamptz NOT NULL,
    status text NOT NULL CHECK(status IN ('ranked','unranked')),
    organic integer CHECK(organic>0), advertising integer CHECK(advertising>0),
    organic_page integer CHECK(organic_page>0), organic_page_rank integer CHECK(organic_page_rank>0),
    ad_page integer CHECK(ad_page>0), ad_page_rank integer CHECK(ad_page_rank>0),
    CHECK ((organic IS NOT NULL OR advertising IS NOT NULL)=(status='ranked')),
    CHECK ((organic_page IS NULL)=(organic_page_rank IS NULL)),
    CHECK ((ad_page IS NULL)=(ad_page_rank IS NULL)),
    CHECK (organic_page IS NULL OR organic IS NOT NULL),
    CHECK (ad_page IS NULL OR advertising IS NOT NULL),
    PRIMARY KEY (store_id,marketplace,child_asin,keyword,report_day),
    FOREIGN KEY (store_id,marketplace,child_asin,keyword) REFERENCES w4.xiyou_rank_backfill
);
REVOKE ALL ON w4.xiyou_rank_backfill,w4.xiyou_rank_trend_days FROM PUBLIC;
GRANT SELECT,INSERT ON w4.xiyou_rank_backfill,w4.xiyou_rank_trend_days TO ruiyi_pc_app;
ALTER TABLE w4.xiyou_rank_backfill ENABLE ROW LEVEL SECURITY;
ALTER TABLE w4.xiyou_rank_trend_days ENABLE ROW LEVEL SECURITY;
DO $w8$
DECLARE rel text;
BEGIN
    FOREACH rel IN ARRAY ARRAY['xiyou_rank_backfill','xiyou_rank_trend_days'] LOOP
        IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w4' AND tablename=rel
                       AND policyname='rank_worker') THEN
            EXECUTE format('CREATE POLICY rank_worker ON w4.%I TO ruiyi_pc_app USING
                (store_id=current_setting(''w4.store'',true) AND marketplace=''US''
                 AND child_asin=current_setting(''w4.selected_child'',true))',rel);
        END IF;
    END LOOP;
END; $w8$;
