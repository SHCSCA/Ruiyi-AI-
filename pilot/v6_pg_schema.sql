-- ============================================================================
-- Ruiyi AI Workbench V6 - Unified Full-Field PostgreSQL Data Warehouse Schema
-- Engine: PostgreSQL 15+ / 18.0. Install via v6_store.py.
-- Timezone Basis: America/Los_Angeles (US Pacific Business Day)
-- Iron Rules:
--   1. Full-field lossless capture: strong-typed columns + raw_payload jsonb NOT NULL + captured_at timestamptz NOT NULL.
--   2. Zero 14/18 artificial child ASIN split: full store Listings dynamically managed (500+ parents / 2,000+ children / multi-MSKU); 'pilot' is strictly a tag in tags text[].
--   3. All Amazon Advertising IDs stored as text to prevent 64-bit / JS IEEE-754 truncation.
--   4. High-volume daily/hourly/timeline tables partitioned by RANGE on Pacific date with covering composite indexes.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS v6;
REVOKE CREATE ON SCHEMA v6 FROM PUBLIC;

-- ----------------------------------------------------------------------------
-- 1. DIMENSION LAYER (dim_* & ods_lingxing_listings)
-- ----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS v6.dim_stores (
    store_id                text PRIMARY KEY,
    sid                     bigint NOT NULL UNIQUE CHECK (sid > 0),
    store_name              text NOT NULL,
    marketplace             text NOT NULL DEFAULT 'US',
    country_code            text NOT NULL DEFAULT 'US',
    currency_code           text NOT NULL DEFAULT 'USD',
    timezone                text NOT NULL DEFAULT 'America/Los_Angeles',
    status                  smallint NOT NULL DEFAULT 1,
    advertising_authorized  boolean,
    seller_id               text,
    profile_ids             text[] NOT NULL DEFAULT '{}',
    raw_payload             jsonb NOT NULL DEFAULT '{}'::jsonb,
    captured_at             timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now()
);

-- Raw MSKU-level Listing table: 1:1 lossless preservation of /erp/sc/data/mws/listing
CREATE TABLE IF NOT EXISTS v6.ods_lingxing_listings (
    store_id                    text NOT NULL REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    sid                         bigint NOT NULL CHECK (sid > 0),
    child_asin                  text NOT NULL,
    seller_sku                  text NOT NULL DEFAULT '',
    parent_asin                 text,
    msku                        text,
    local_sku                   text,
    local_name                  text,
    fnsku                       text,
    item_name                   text,
    title_differentiation       text,
    small_image_url             text,
    status                      smallint,
    fulfillment_channel_type    text,
    price                       numeric(18,4),
    landed_price                numeric(18,4),
    listing_price               numeric(18,4),
    shipping_price              numeric(18,4),
    fba_fee                     numeric(18,4),
    referral_fee                numeric(18,4),
    cg_price                    numeric(18,4),
    cg_transport_costs          numeric(18,4),
    afn_fulfillable_quantity    bigint,
    open_date                   text,
    listing_update_date         text,
    raw_payload                 jsonb NOT NULL,
    captured_at                 timestamptz NOT NULL,
    PRIMARY KEY (store_id, child_asin, seller_sku)
);

CREATE INDEX IF NOT EXISTS idx_ods_listings_parent
    ON v6.ods_lingxing_listings (store_id, parent_asin, child_asin);

-- Deduplicated Child-ASIN Dimension (strictly 1 row per store_id + child_asin to prevent MSKU join fan-out)
CREATE TABLE IF NOT EXISTS v6.dim_listings (
    store_id                text NOT NULL REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    sid                     bigint NOT NULL CHECK (sid > 0),
    child_asin              text NOT NULL,
    parent_asin             text NOT NULL,
    is_standalone           boolean NOT NULL DEFAULT false,
    primary_sku             text,
    seller_skus             text[] NOT NULL DEFAULT '{}',
    fnskus                  text[] NOT NULL DEFAULT '{}',
    local_skus              text[] NOT NULL DEFAULT '{}',
    title                   text,
    local_name              text,
    spec_label              text,
    category                text NOT NULL DEFAULT 'unclassified',
    category_label          text,
    brand_name              text,
    image_url               text,
    listing_status          smallint NOT NULL DEFAULT 1,
    status_label            text NOT NULL DEFAULT 'ACTIVE',
    fulfillment_channel     text NOT NULL DEFAULT 'FBA',
    price                   numeric(18,4),
    tags                    text[] NOT NULL DEFAULT '{}',
    msku_count              integer NOT NULL DEFAULT 1,
    raw_payload             jsonb NOT NULL,
    captured_at             timestamptz NOT NULL,
    updated_at              timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (store_id, child_asin)
);

CREATE INDEX IF NOT EXISTS idx_dim_listings_store_parent
    ON v6.dim_listings (store_id, parent_asin, child_asin);

CREATE INDEX IF NOT EXISTS idx_dim_listings_store_cat_parent
    ON v6.dim_listings (store_id, category, parent_asin);

CREATE INDEX IF NOT EXISTS idx_dim_listings_tags_gin
    ON v6.dim_listings USING gin (tags);

CREATE INDEX IF NOT EXISTS idx_dim_listings_skus_gin
    ON v6.dim_listings USING gin (seller_skus);

-- ASIN Operational Profiles & Manual Category Overrides (replaces profiles.sqlite3)
CREATE TABLE IF NOT EXISTS v6.dim_asin_profiles (
    store_id                text NOT NULL REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    child_asin              text NOT NULL,
    parent_asin             text,
    variant_role            text NOT NULL DEFAULT 'NORMAL'
                            CHECK (variant_role IN ('DRIVER', 'HARVESTER', 'NEW_TEST', 'NORMAL')),
    lifecycle_stage         text NOT NULL DEFAULT 'MATURE',
    target_acos             numeric(8,2) CHECK (target_acos IS NULL OR (target_acos >= 0 AND target_acos <= 9999.99)),
    return_reserve_rate     numeric(6,2) CHECK (return_reserve_rate IS NULL OR (return_reserve_rate >= 0 AND return_reserve_rate <= 100.00)),
    rank_keywords           text[] NOT NULL DEFAULT '{}',
    category_override       text,
    ops_tags                text[] NOT NULL DEFAULT '{}',
    notes                   text,
    updated_by              text,
    updated_at              timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (store_id, child_asin)
);

CREATE INDEX IF NOT EXISTS idx_dim_asin_profiles_parent
    ON v6.dim_asin_profiles (store_id, parent_asin);

-- ----------------------------------------------------------------------------
-- 2. AD ENTITY CONFIGURATION TABLES (SP / SB / SBV / SD)
-- ----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS v6.dim_ad_portfolios (
    store_id                text NOT NULL REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    sid                     bigint NOT NULL,
    profile_id              text NOT NULL DEFAULT '',
    portfolio_id            text NOT NULL,
    name                    text,
    state                   text,
    serving_status          text,
    in_budget               boolean,
    budget_amount           numeric(20,4),
    budget_currency_code    text,
    budget_policy           text,
    budget_start_date       text,
    budget_end_date         text,
    creation_date           text,
    last_updated_date       text,
    raw_payload             jsonb NOT NULL,
    captured_at             timestamptz NOT NULL,
    PRIMARY KEY (store_id, profile_id, portfolio_id)
);

CREATE TABLE IF NOT EXISTS v6.dim_ad_campaigns (
    store_id                        text NOT NULL REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    sid                             bigint NOT NULL,
    ad_type                         text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    profile_id                      text NOT NULL,
    campaign_id                     text NOT NULL,
    portfolio_id                    text,
    name                            text,
    state                           text,
    serving_status                  text,
    targeting_type                  text,
    cost_type                       text,
    tactic                          text,
    creative_type                   text,
    bid_optimization                text,
    budget_type                     text,
    daily_budget                    numeric(20,4),
    current_effective_budget        numeric(20,4),
    base_budget                     numeric(20,4),
    min_daypart_budget              numeric(20,4),
    max_daypart_budget              numeric(20,4),
    dayparting_active               boolean NOT NULL DEFAULT false,
    dayparting_rule_name            text,
    dayparting_schedule             jsonb,
    bidding_strategy                text,
    placement_top_of_search_pct     numeric(10,2),
    placement_product_page_pct      numeric(10,2),
    placement_rest_of_search_pct    numeric(10,2),
    bidding_adjustments             jsonb,
    start_date                      text,
    end_date                        text,
    creation_date                   text,
    last_updated_date               text,
    raw_payload                     jsonb NOT NULL,
    captured_at                     timestamptz NOT NULL,
    PRIMARY KEY (store_id, ad_type, profile_id, campaign_id)
);

CREATE INDEX IF NOT EXISTS idx_dim_ad_campaigns_cid
    ON v6.dim_ad_campaigns (store_id, campaign_id);

CREATE INDEX IF NOT EXISTS idx_dim_ad_campaigns_state
    ON v6.dim_ad_campaigns (store_id, state, dayparting_active);

CREATE TABLE IF NOT EXISTS v6.dim_ad_groups (
    store_id                text NOT NULL REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    sid                     bigint NOT NULL,
    ad_type                 text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    profile_id              text NOT NULL,
    campaign_id             text NOT NULL,
    ad_group_id             text NOT NULL,
    name                    text,
    state                   text,
    serving_status          text,
    default_bid             numeric(20,4),
    base_default_bid        numeric(20,4),
    dayparting_bid_active   boolean NOT NULL DEFAULT false,
    dayparting_bid_rule     jsonb,
    tactic                  text,
    creative_type           text,
    bid_optimization        text,
    creation_date           text,
    last_updated_date       text,
    raw_payload             jsonb NOT NULL,
    captured_at             timestamptz NOT NULL,
    PRIMARY KEY (store_id, ad_type, profile_id, campaign_id, ad_group_id)
);

CREATE INDEX IF NOT EXISTS idx_dim_ad_groups_gid
    ON v6.dim_ad_groups (store_id, ad_group_id);

CREATE INDEX IF NOT EXISTS idx_dim_ad_groups_cid_gid
    ON v6.dim_ad_groups (store_id, campaign_id, ad_group_id);

CREATE TABLE IF NOT EXISTS v6.dim_ad_product_ads (
    store_id                text NOT NULL REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    sid                     bigint NOT NULL,
    ad_type                 text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    profile_id              text NOT NULL,
    campaign_id             text NOT NULL,
    ad_group_id             text NOT NULL,
    ad_id                   text NOT NULL,
    child_asin              text,
    parent_asin             text,
    seller_sku              text,
    related_asins           text[] NOT NULL DEFAULT '{}',
    name                    text,
    state                   text,
    serving_status          text,
    creative_type           text,
    landing_page            jsonb,
    creative                jsonb,
    video_creatives         jsonb,
    creation_date           text,
    last_updated_date       text,
    raw_payload             jsonb NOT NULL,
    captured_at             timestamptz NOT NULL,
    PRIMARY KEY (store_id, ad_type, profile_id, campaign_id, ad_group_id, ad_id)
);

CREATE INDEX IF NOT EXISTS idx_dim_ad_product_ads_child
    ON v6.dim_ad_product_ads (store_id, child_asin);

CREATE INDEX IF NOT EXISTS idx_dim_ad_product_ads_parent
    ON v6.dim_ad_product_ads (store_id, parent_asin);

CREATE INDEX IF NOT EXISTS idx_dim_ad_product_ads_group
    ON v6.dim_ad_product_ads (store_id, campaign_id, ad_group_id);

CREATE TABLE IF NOT EXISTS v6.dim_ad_targets (
    store_id                    text NOT NULL REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    sid                         bigint NOT NULL,
    ad_type                     text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    target_kind                 text NOT NULL CHECK (target_kind IN ('KEYWORD', 'PRODUCT_TARGET', 'AUTO_TARGET', 'AUDIENCE')),
    profile_id                  text NOT NULL,
    campaign_id                 text NOT NULL,
    ad_group_id                 text NOT NULL,
    target_id                   text NOT NULL,
    keyword_text                text,
    match_type                  text,
    expression_type             text,
    expression                  jsonb,
    resolved_expression         jsonb,
    target_asin                 text,
    state                       text,
    serving_status              text,
    bid                         numeric(20,4),
    base_bid                    numeric(20,4),
    dayparting_active           boolean NOT NULL DEFAULT false,
    native_language_keyword     text,
    native_language_locale      text,
    creation_date               text,
    last_updated_date           text,
    raw_payload                 jsonb NOT NULL,
    captured_at                 timestamptz NOT NULL,
    PRIMARY KEY (store_id, ad_type, target_kind, profile_id, campaign_id, ad_group_id, target_id)
);

CREATE INDEX IF NOT EXISTS idx_dim_ad_targets_group
    ON v6.dim_ad_targets (store_id, campaign_id, ad_group_id);

CREATE INDEX IF NOT EXISTS idx_dim_ad_targets_kw
    ON v6.dim_ad_targets (store_id, lower(keyword_text));

-- Campaign-level & Ad-Group-level Negative Keywords and Negative Targets
-- Explicitly distinguishes negativeExact (精准否) vs negativePhrase (词组否)
CREATE TABLE IF NOT EXISTS v6.dwd_ad_negative_rules (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                text NOT NULL REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    sid                     bigint NOT NULL,
    ad_type                 text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    scope_level             text NOT NULL CHECK (scope_level IN ('CAMPAIGN', 'AD_GROUP')),
    negative_kind           text NOT NULL CHECK (negative_kind IN ('NEGATIVE_KEYWORD', 'NEGATIVE_TARGET')),
    profile_id              text NOT NULL,
    campaign_id             text NOT NULL,
    ad_group_id             text NOT NULL DEFAULT '',
    negative_id             text NOT NULL,
    keyword_text            text,
    keyword_norm            text,
    target_asin             text,
    expression              jsonb,
    resolved_expression     jsonb,
    match_type              text NOT NULL,
    match_type_norm         text NOT NULL
                            CHECK (match_type_norm IN ('NEGATIVE_EXACT', 'NEGATIVE_PHRASE', 'NEGATIVE_ASIN', 'NEGATIVE_BRAND', 'OTHER')),
    state                   text NOT NULL DEFAULT 'ENABLED',
    serving_status          text,
    created_by              text,
    creation_date           text,
    last_updated_date       text,
    raw_payload             jsonb NOT NULL,
    captured_at             timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, ad_type, scope_level, negative_kind, profile_id, campaign_id, ad_group_id, negative_id)
);

CREATE INDEX IF NOT EXISTS idx_dwd_neg_rules_group
    ON v6.dwd_ad_negative_rules (store_id, campaign_id, ad_group_id, state);

CREATE INDEX IF NOT EXISTS idx_dwd_neg_rules_kw
    ON v6.dwd_ad_negative_rules (store_id, keyword_norm, match_type_norm);

-- Hourly/High-Frequency Ad Configuration Snapshots (for Snapshot Diff Engine)
CREATE TABLE IF NOT EXISTS v6.ods_ad_config_snapshots (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    snapshot_id             bigint GENERATED ALWAYS AS IDENTITY,
    store_id                text NOT NULL,
    snapshot_date           date NOT NULL,
    captured_at             timestamptz NOT NULL,
    entity_type             text NOT NULL CHECK (entity_type IN ('CAMPAIGN', 'AD_GROUP', 'TARGET', 'NEGATIVE_RULE', 'PLACEMENT')),
    entity_key              text NOT NULL,
    ad_type                 text NOT NULL DEFAULT 'SP',
    profile_id              text NOT NULL DEFAULT '',
    campaign_id             text NOT NULL DEFAULT '',
    ad_group_id             text NOT NULL DEFAULT '',
    state                   text,
    budget                  numeric,
    bid                     numeric,
    placement_top_pct       numeric,
    placement_product_pct   numeric,
    placement_rest_pct      numeric,
    match_type              text,
    snapshot_hash           text NOT NULL,
    raw_payload             jsonb NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, snapshot_date, snapshot_id)
) PARTITION BY RANGE (snapshot_date);

CREATE INDEX IF NOT EXISTS idx_ods_ad_snap_lookup
    ON v6.ods_ad_config_snapshots (store_id, entity_type, entity_key, captured_at DESC);

-- ----------------------------------------------------------------------------
-- 3. PRODUCT PERFORMANCE & INTRADAY REALTIME FACT TABLES
-- ----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS v6.dwd_product_performance_daily (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                        text NOT NULL,
    sid                             bigint NOT NULL,
    report_date                     date NOT NULL,
    child_asin                      text NOT NULL,
    parent_asin                     text,
    page_no integer NOT NULL, row_no integer NOT NULL,
    seller_skus text[] NOT NULL,
    source_scope text NOT NULL,
    currency_code                   text NOT NULL DEFAULT 'USD',
    -- Official LingXing productPerformance Sales & Traffic Fields
    amount                          numeric NOT NULL,
    volume                          bigint NOT NULL,
    order_items                     bigint NOT NULL,
    b2b_amount                      numeric,
    b2b_volume                      bigint,
    b2b_order_items                 bigint,
    promotion_amount                numeric,
    promotion_volume                bigint,
    promotion_order_items           bigint,
    refund_amount                   numeric,
    refund_volume                   bigint,
    refund_rate                     numeric,
    avg_customer_price              numeric,
    -- Official LingXing productPerformance Advertising Fields (SP+SB+SBV+SD)
    spend                           numeric NOT NULL,
    ad_sales_amount                 numeric NOT NULL,
    ad_order_quantity               bigint,
    ads_sales_volume_quantity       bigint,
    impressions                     bigint,
    clicks                          bigint,
    acos                            numeric,
    roas                            numeric,
    tacos                           numeric,
    ad_cpc                          numeric,
    ad_ctr                          numeric,
    ad_cvr                          numeric,
    ads_sp_cost                     numeric,
    ads_sp_sales                    numeric,
    ads_sp_orders                   bigint,
    ads_sp_clicks                   bigint,
    ads_sp_impressions              bigint,
    ads_sd_cost                     numeric,
    ads_sd_sales                    numeric,
    ads_sd_orders                   bigint,
    ads_sd_clicks                   bigint,
    ads_sd_impressions              bigint,
    shared_ads_sb_cost              numeric,
    shared_ads_sb_sales             numeric,
    shared_ads_sb_orders            bigint,
    shared_ads_sbv_cost             numeric,
    shared_ads_sbv_sales            numeric,
    shared_ads_sbv_orders           bigint,
    direct_ad_sales                 numeric,
    -- Sessions & Conversion
    sessions_total                  bigint,
    sessions_browser                bigint,
    sessions_mobile                 bigint,
    page_views_total                bigint,
    page_views_browser              bigint,
    page_views_mobile               bigint,
    buy_box_percentage              numeric,
    volume_cvr                      numeric,
    unit_session_percentage         numeric,
    natural_orders                  bigint,
    natural_volume                  bigint,
    natural_amount                  numeric,
    natural_order_percentage        numeric,
    -- Reserved Settlement Columns (display kept strictly disabled per V6 spec)
    cg_price_total                  numeric,
    cg_transport_costs_total        numeric,
    platform_fee                    numeric,
    fba_delivery_fee                numeric,
    settlement_gross_profit         numeric,
    -- Attribution Lifecycle & Lossless Audit
    attribution_status              text NOT NULL DEFAULT 'provisional'
                                    CHECK (attribution_status IN ('realtime', 'provisional', 'rolling_14d', 'rolling_30d', 'finalized')),
    is_finalized                    boolean NOT NULL DEFAULT false,
    raw_payload                     jsonb NOT NULL,
    captured_at                     timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, child_asin)
) PARTITION BY RANGE (report_date);

-- Covering composite index for <15ms 500+ parent aggregation
CREATE INDEX IF NOT EXISTS idx_dwd_perf_daily_parent_cover
    ON v6.dwd_product_performance_daily (store_id, report_date, parent_asin)
    INCLUDE (amount, volume, order_items, spend, ad_sales_amount, ad_order_quantity, refund_amount, sessions_total);

CREATE INDEX IF NOT EXISTS idx_dwd_perf_daily_parent_date
    ON v6.dwd_product_performance_daily (store_id, parent_asin, report_date);

-- Pre-aggregated Parent Daily Rollup Table (DWS layer for sub-10ms 500+ parent pagination)
CREATE TABLE IF NOT EXISTS v6.dws_parent_performance_daily (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                        text NOT NULL,
    report_date                     date NOT NULL,
    parent_asin                     text NOT NULL,
    child_count                     integer NOT NULL DEFAULT 0,
    amount                          numeric,
    volume                          bigint,
    order_items                     bigint,
    spend                           numeric,
    ad_sales_amount                 numeric,
    ad_order_quantity               bigint,
    ads_sales_volume_quantity       bigint,
    ads_sp_cost                     numeric,
    ads_sp_sales                    numeric,
    ads_sd_cost                     numeric,
    ads_sd_sales                    numeric,
    shared_ads_sb_cost              numeric,
    shared_ads_sb_sales             numeric,
    shared_ads_sbv_cost             numeric,
    shared_ads_sbv_sales            numeric,
    direct_ad_sales                 numeric,
    refund_amount                   numeric,
    refund_volume                   bigint,
    sessions_total                  bigint,
    page_views_total                bigint,
    impressions                     bigint,
    clicks                          bigint,
    attribution_status              text NOT NULL DEFAULT 'provisional',
    updated_at                      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, parent_asin)
);

CREATE INDEX IF NOT EXISTS idx_dws_parent_perf_lookup
    ON v6.dws_parent_performance_daily (store_id, report_date, parent_asin)
    INCLUDE (amount, volume, order_items, spend, ad_sales_amount, ad_order_quantity);

CREATE TABLE IF NOT EXISTS v6.dwd_product_performance_hourly (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                text NOT NULL,
    sid                     bigint NOT NULL,
    report_date             date NOT NULL,
    report_hour             smallint NOT NULL CHECK (report_hour BETWEEN 0 AND 23),
    child_asin              text NOT NULL,
    parent_asin             text,
    amount                  numeric,
    volume                  bigint,
    order_items             bigint,
    spend                   numeric,
    ad_sales_amount         numeric,
    ad_order_quantity       bigint,
    impressions             bigint,
    clicks                  bigint,
    sessions                bigint,
    raw_payload             jsonb NOT NULL,
    captured_at             timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, report_hour, child_asin)
) PARTITION BY RANGE (report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_perf_hourly_parent
    ON v6.dwd_product_performance_hourly (store_id, report_date, parent_asin, report_hour);

-- Second-level Pacific Today Intraday Realtime State (replaces today-observation.json)
CREATE TABLE IF NOT EXISTS v6.dwd_intraday_realtime (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                text NOT NULL,
    sid                     bigint NOT NULL,
    report_date             date NOT NULL,
    child_asin              text NOT NULL,
    parent_asin             text NOT NULL,
    amount                  numeric,
    volume                  bigint,
    order_items             bigint,
    spend                   numeric,
    ad_sales_amount         numeric,
    ad_order_quantity       bigint,
    ads_sales_volume_quantity bigint,
    impressions             bigint,
    clicks                  bigint,
    sessions_total          bigint,
    observed_at_pst         text NOT NULL,
    raw_payload             jsonb NOT NULL,
    captured_at             timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, child_asin)
);

CREATE INDEX IF NOT EXISTS idx_dwd_intraday_parent
    ON v6.dwd_intraday_realtime (store_id, report_date, parent_asin);

-- Independent Sales Statistical Cross-Check Ledger (/erp/sc/data/sales_report/asinDailyLists)
CREATE TABLE IF NOT EXISTS v6.dwd_sales_daily_ledger (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                text NOT NULL,
    sid                     bigint NOT NULL,
    report_date             date NOT NULL,
    child_asin              text NOT NULL,
    parent_asin             text,
    currency_code           text NOT NULL DEFAULT 'USD',
    sales_amount            numeric,
    sales_units             bigint,
    sales_orders            bigint,
    raw_payload             jsonb NOT NULL,
    captured_at             timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, child_asin)
);

CREATE INDEX IF NOT EXISTS idx_dwd_sales_ledger_parent
    ON v6.dwd_sales_daily_ledger (store_id, report_date, parent_asin);

-- ----------------------------------------------------------------------------
-- 4. ADVERTISING DAILY & HOURLY FACT TABLES (100% 1d/7d/14d/30d & same_* Windows)
-- ----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS v6.dwd_ad_campaign_daily (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                        text NOT NULL,
    sid                             bigint NOT NULL,
    report_date                     date NOT NULL,
    ad_type                         text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    profile_id                      text NOT NULL,
    campaign_id                     text NOT NULL,
    campaign_name                   text,
    campaign_status                 text,
    targeting_type                  text,
    daily_budget                    numeric,
    bidding_strategy                text,
    impressions                     bigint,
    viewable_impressions            bigint,
    clicks                          bigint,
    cost                            numeric,
    orders                          bigint,
    orders_1d                       bigint,
    orders_7d                       bigint,
    orders_14d                      bigint,
    orders_30d                      bigint,
    units                           bigint,
    units_1d                        bigint,
    units_7d                        bigint,
    units_14d                       bigint,
    units_30d                       bigint,
    sales                           numeric,
    sales_1d                        numeric,
    sales_7d                        numeric,
    sales_14d                       numeric,
    sales_30d                       numeric,
    same_orders                     bigint,
    same_orders_1d                  bigint,
    same_orders_7d                  bigint,
    same_orders_14d                 bigint,
    same_orders_30d                 bigint,
    same_units                      bigint,
    same_units_1d                   bigint,
    same_units_7d                   bigint,
    same_units_14d                  bigint,
    same_units_30d                  bigint,
    same_sales                      numeric,
    same_sales_1d                   numeric,
    same_sales_7d                   numeric,
    same_sales_14d                  numeric,
    same_sales_30d                  numeric,
    new_to_brand_orders             bigint,
    new_to_brand_units              bigint,
    new_to_brand_sales              numeric,
    new_to_brand_order_rate         numeric,
    new_to_brand_order_percentage   numeric,
    dpv                             bigint,
    vtr                             numeric,
    vctr                            numeric,
    attribution_status              text NOT NULL DEFAULT 'provisional',
    raw_payload                     jsonb NOT NULL,
    captured_at                     timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, ad_type, profile_id, campaign_id)
) PARTITION BY RANGE (report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_camp_daily_cid
    ON v6.dwd_ad_campaign_daily (store_id, campaign_id, report_date);

CREATE TABLE IF NOT EXISTS v6.dwd_ad_group_daily (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                        text NOT NULL,
    sid                             bigint NOT NULL,
    report_date                     date NOT NULL,
    ad_type                         text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    profile_id                      text NOT NULL,
    campaign_id                     text NOT NULL,
    ad_group_id                     text NOT NULL,
    ad_group_name                   text,
    ad_group_status                 text,
    default_bid                     numeric,
    impressions                     bigint,
    viewable_impressions            bigint,
    clicks                          bigint,
    cost                            numeric,
    orders                          bigint,
    orders_1d                       bigint,
    orders_7d                       bigint,
    orders_14d                      bigint,
    orders_30d                      bigint,
    units                           bigint,
    units_1d                        bigint,
    units_7d                        bigint,
    units_14d                       bigint,
    units_30d                       bigint,
    sales                           numeric,
    sales_1d                        numeric,
    sales_7d                        numeric,
    sales_14d                       numeric,
    sales_30d                       numeric,
    same_orders                     bigint,
    same_orders_1d                  bigint,
    same_orders_7d                  bigint,
    same_orders_14d                 bigint,
    same_orders_30d                 bigint,
    same_units                      bigint,
    same_units_1d                   bigint,
    same_units_7d                   bigint,
    same_units_14d                  bigint,
    same_units_30d                  bigint,
    same_sales                      numeric,
    same_sales_1d                   numeric,
    same_sales_7d                   numeric,
    same_sales_14d                  numeric,
    same_sales_30d                  numeric,
    new_to_brand_orders             bigint,
    new_to_brand_units              bigint,
    new_to_brand_sales              numeric,
    new_to_brand_order_rate         numeric,
    new_to_brand_order_percentage   numeric,
    dpv                             bigint,
    vtr                             numeric,
    vctr                            numeric,
    raw_payload                     jsonb NOT NULL,
    captured_at                     timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, ad_type, profile_id, campaign_id, ad_group_id)
) PARTITION BY RANGE (report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_grp_daily_lookup
    ON v6.dwd_ad_group_daily (store_id, campaign_id, ad_group_id, report_date);

-- Three Major Placements Daily Fact (TOP_OF_SEARCH / PRODUCT_PAGE / REST_OF_SEARCH)
CREATE TABLE IF NOT EXISTS v6.dwd_ad_placement_daily (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                        text NOT NULL,
    sid                             bigint NOT NULL,
    report_date                     date NOT NULL,
    ad_type                         text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    profile_id                      text NOT NULL,
    campaign_id                     text NOT NULL,
    placement_code                  text NOT NULL,
    placement_raw                   text,
    bidding_strategy                text,
    bid_adjustment_pct              numeric,
    impressions                     bigint,
    clicks                          bigint,
    cost                            numeric,
    orders                          bigint,
    orders_1d                       bigint,
    orders_7d                       bigint,
    orders_14d                      bigint,
    orders_30d                      bigint,
    units                           bigint,
    units_1d                        bigint,
    units_7d                        bigint,
    units_14d                       bigint,
    units_30d                       bigint,
    sales                           numeric,
    sales_1d                        numeric,
    sales_7d                        numeric,
    sales_14d                       numeric,
    sales_30d                       numeric,
    same_orders                     bigint,
    same_orders_1d                  bigint,
    same_orders_7d                  bigint,
    same_orders_14d                 bigint,
    same_orders_30d                 bigint,
    same_units                      bigint,
    same_units_1d                   bigint,
    same_units_7d                   bigint,
    same_units_14d                  bigint,
    same_units_30d                  bigint,
    same_sales                      numeric,
    same_sales_1d                   numeric,
    same_sales_7d                   numeric,
    same_sales_14d                  numeric,
    same_sales_30d                  numeric,
    new_to_brand_orders             bigint,
    new_to_brand_units              bigint,
    new_to_brand_sales              numeric,
    vtr                             numeric,
    vctr                            numeric,
    raw_payload                     jsonb NOT NULL,
    captured_at                     timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, ad_type, profile_id, campaign_id, placement_code)
) PARTITION BY RANGE (report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_place_daily_cid
    ON v6.dwd_ad_placement_daily (store_id, campaign_id, report_date);

-- Promoted Product & SB Creative / Purchased ASIN Daily Fact
CREATE TABLE IF NOT EXISTS v6.dwd_ad_product_daily (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                        text NOT NULL,
    sid                             bigint NOT NULL,
    report_date                     date NOT NULL,
    source_report                   text NOT NULL
                                    CHECK (source_report IN ('SP_PRODUCT_AD', 'SD_PRODUCT_AD', 'SB_CREATIVE_AD', 'SB_PURCHASED_ASIN')),
    ad_type                         text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    profile_id                      text NOT NULL,
    campaign_id                     text NOT NULL,
    ad_group_id                     text NOT NULL DEFAULT '',
    ad_id                           text NOT NULL DEFAULT '',
    child_asin                      text NOT NULL DEFAULT '',
    seller_sku                      text NOT NULL DEFAULT '',
    parent_asin                     text,
    purchased_asin                  text,
    attribution_type                text,
    impressions                     bigint,
    viewable_impressions            bigint,
    clicks                          bigint,
    cost                            numeric,
    orders                          bigint,
    orders_1d                       bigint,
    orders_7d                       bigint,
    orders_14d                      bigint,
    orders_30d                      bigint,
    units                           bigint,
    units_1d                        bigint,
    units_7d                        bigint,
    units_14d                       bigint,
    units_30d                       bigint,
    sales                           numeric,
    sales_1d                        numeric,
    sales_7d                        numeric,
    sales_14d                       numeric,
    sales_30d                       numeric,
    same_orders                     bigint,
    same_orders_1d                  bigint,
    same_orders_7d                  bigint,
    same_orders_14d                 bigint,
    same_orders_30d                 bigint,
    same_units                      bigint,
    same_units_1d                   bigint,
    same_units_7d                   bigint,
    same_units_14d                  bigint,
    same_units_30d                  bigint,
    same_sales                      numeric,
    same_sales_1d                   numeric,
    same_sales_7d                   numeric,
    same_sales_14d                  numeric,
    same_sales_30d                  numeric,
    new_to_brand_orders             bigint,
    new_to_brand_units              bigint,
    new_to_brand_sales              numeric,
    new_to_brand_order_rate         numeric,
    new_to_brand_order_percentage   numeric,
    dpv                             bigint,
    vtr                             numeric,
    vctr                            numeric,
    raw_payload                     jsonb NOT NULL,
    captured_at                     timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, source_report, ad_type, profile_id, campaign_id, ad_group_id, ad_id, child_asin, seller_sku)
) PARTITION BY RANGE (report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_prod_daily_parent
    ON v6.dwd_ad_product_daily (store_id, report_date, parent_asin);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_prod_daily_child
    ON v6.dwd_ad_product_daily (store_id, report_date, child_asin);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_prod_daily_group
    ON v6.dwd_ad_product_daily (store_id, campaign_id, ad_group_id, report_date);

-- Keyword & Product Targeting Daily Fact
CREATE TABLE IF NOT EXISTS v6.dwd_ad_target_daily (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                        text NOT NULL,
    sid                             bigint NOT NULL,
    report_date                     date NOT NULL,
    ad_type                         text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    target_kind                     text NOT NULL CHECK (target_kind IN ('KEYWORD', 'TARGET')),
    profile_id                      text NOT NULL,
    campaign_id                     text NOT NULL,
    ad_group_id                     text NOT NULL,
    target_id                       text NOT NULL,
    target_text                     text,
    match_type                      text,
    target_state                    text,
    bid                             numeric,
    top_of_search_impression_share  numeric,
    impressions                     bigint,
    viewable_impressions            bigint,
    clicks                          bigint,
    cost                            numeric,
    orders                          bigint,
    orders_1d                       bigint,
    orders_7d                       bigint,
    orders_14d                      bigint,
    orders_30d                      bigint,
    units                           bigint,
    units_1d                        bigint,
    units_7d                        bigint,
    units_14d                       bigint,
    units_30d                       bigint,
    sales                           numeric,
    sales_1d                        numeric,
    sales_7d                        numeric,
    sales_14d                       numeric,
    sales_30d                       numeric,
    same_orders                     bigint,
    same_orders_1d                  bigint,
    same_orders_7d                  bigint,
    same_orders_14d                 bigint,
    same_orders_30d                 bigint,
    same_units                      bigint,
    same_units_1d                   bigint,
    same_units_7d                   bigint,
    same_units_14d                  bigint,
    same_units_30d                  bigint,
    same_sales                      numeric,
    same_sales_1d                   numeric,
    same_sales_7d                   numeric,
    same_sales_14d                  numeric,
    same_sales_30d                  numeric,
    new_to_brand_orders             bigint,
    new_to_brand_units              bigint,
    new_to_brand_sales              numeric,
    dpv                             bigint,
    vtr                             numeric,
    vctr                            numeric,
    raw_payload                     jsonb NOT NULL,
    captured_at                     timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, ad_type, target_kind, profile_id, campaign_id, ad_group_id, target_id)
) PARTITION BY RANGE (report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_target_daily_group
    ON v6.dwd_ad_target_daily (store_id, campaign_id, ad_group_id, report_date);

-- Customer Search Term Daily Fact (queryWordReports keyword + target & SB search terms)
-- Named dwd_ad_search_term_daily in public (with v6.dwd_search_term_daily view) to preserve legacy V5 table compatibility
CREATE TABLE IF NOT EXISTS v6.dwd_ad_search_term_daily (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                        text NOT NULL,
    sid                             bigint NOT NULL,
    report_date                     date NOT NULL,
    ad_type                         text NOT NULL CHECK (ad_type IN ('SP', 'SB', 'SBV', 'SD')),
    source_report text NOT NULL,
    target_type                     text NOT NULL CHECK (target_type IN ('keyword', 'target')),
    profile_id                      text NOT NULL,
    campaign_id                     text NOT NULL,
    ad_group_id                     text NOT NULL,
    target_id                       text NOT NULL DEFAULT '',
    match_type                      text NOT NULL DEFAULT 'UNKNOWN',
    query_term                      text NOT NULL,
    query_raw                       text NOT NULL,
    term_hash                       text NOT NULL,
    target_text                     text,
    primary_child_asin              text,
    primary_parent_asin             text,
    child_asins                     text[] NOT NULL DEFAULT '{}',
    parent_asins                    text[] NOT NULL DEFAULT '{}',
    outside_store_scope             boolean NOT NULL DEFAULT false,
    impressions                     bigint,
    clicks                          bigint,
    cost                            numeric,
    orders                          bigint,
    orders_1d                       bigint,
    orders_7d                       bigint,
    orders_14d                      bigint,
    orders_30d                      bigint,
    units                           bigint,
    units_1d                        bigint,
    units_7d                        bigint,
    units_14d                       bigint,
    units_30d                       bigint,
    sales                           numeric,
    sales_1d                        numeric,
    sales_7d                        numeric,
    sales_14d                       numeric,
    sales_30d                       numeric,
    same_orders                     bigint,
    same_orders_1d                  bigint,
    same_orders_7d                  bigint,
    same_orders_14d                 bigint,
    same_orders_30d                 bigint,
    same_units                      bigint,
    same_units_1d                   bigint,
    same_units_7d                   bigint,
    same_units_14d                  bigint,
    same_units_30d                  bigint,
    same_sales                      numeric,
    same_sales_1d                   numeric,
    same_sales_7d                   numeric,
    same_sales_14d                  numeric,
    same_sales_30d                  numeric,
    new_to_brand_orders             bigint,
    new_to_brand_units              bigint,
    new_to_brand_sales              numeric,
    raw_payload                     jsonb NOT NULL,
    captured_at                     timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, ad_type, source_report, target_type, profile_id, campaign_id, ad_group_id, target_id, match_type, query_term)
) PARTITION BY RANGE (report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_st_group_date
    ON v6.dwd_ad_search_term_daily (store_id, campaign_id, ad_group_id, report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_st_query_date
    ON v6.dwd_ad_search_term_daily (store_id, query_term, report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_st_parents_gin
    ON v6.dwd_ad_search_term_daily USING gin (parent_asins);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_st_children_gin
    ON v6.dwd_ad_search_term_daily USING gin (child_asins);

-- Unified Hourly Advertising Fact (spCampaignHourData / spAdPlacementHourData / spTargetHourData)
CREATE TABLE IF NOT EXISTS v6.dwd_ad_hourly (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                text NOT NULL,
    sid                     bigint NOT NULL,
    report_date             date NOT NULL,
    report_hour             smallint NOT NULL CHECK (report_hour BETWEEN 0 AND 23),
    hour_ordinal smallint NOT NULL DEFAULT 0 CHECK(hour_ordinal IN (0,1)),
    source_zone text, utc_offset_minutes smallint, source_hour_text text,
    ambiguous_hour boolean NOT NULL DEFAULT false,
    hour_grain              text NOT NULL CHECK (hour_grain IN ('CAMPAIGN', 'AD_GROUP', 'AD', 'PLACEMENT', 'TARGET')),
    ad_type                 text NOT NULL DEFAULT 'SP',
    profile_id              text NOT NULL,
    campaign_id             text NOT NULL,
    ad_group_id             text NOT NULL DEFAULT '',
    placement_code          text NOT NULL DEFAULT '',
    ad_id                   text NOT NULL DEFAULT '',
    target_id               text NOT NULL DEFAULT '',
    child_asin              text,
    parent_asin             text,
    impressions             bigint,
    clicks                  bigint,
    cost                    numeric,
    orders                  bigint,
    orders_7d               bigint,
    orders_14d              bigint,
    units                   bigint,
    sales                   numeric,
    sales_7d                numeric,
    sales_14d               numeric,
    same_orders             bigint,
    same_sales              numeric,
    same_units              bigint,
    raw_payload             jsonb NOT NULL,
    captured_at             timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, report_date, report_hour, hour_grain, hour_ordinal, ad_type, profile_id, campaign_id, ad_group_id, placement_code, ad_id, target_id)
) PARTITION BY RANGE (report_date);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_hourly_cid
    ON v6.dwd_ad_hourly (store_id, campaign_id, report_date, report_hour);

-- ----------------------------------------------------------------------------
-- 5. AD OPERATION & DAYPARTING TIMELINE (apiLogStandard + Rules + Snapshot Diff)
-- ----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS v6.dwd_ad_operation_timeline (
    batch_id text NOT NULL,
    scope_id text NOT NULL,
    store_id                    text NOT NULL,
    sid                         bigint NOT NULL,
    event_date_pst              date NOT NULL,
    event_id                    text NOT NULL,
    occurred_at                 timestamptz NOT NULL,
    occurred_at_pst             text NOT NULL,
    ad_type                     text NOT NULL DEFAULT 'SP',
    profile_id                  text NOT NULL DEFAULT '',
    campaign_id                 text NOT NULL DEFAULT '',
    campaign_name               text,
    ad_group_id                 text NOT NULL DEFAULT '',
    ad_group_name               text,
    parent_asins                text[] NOT NULL DEFAULT '{}',
    child_asins                 text[] NOT NULL DEFAULT '{}',
    object_type                 text NOT NULL
                                CHECK (object_type IN ('CAMPAIGN', 'AD_GROUP', 'KEYWORD', 'TARGET', 'PLACEMENT', 'NEGATIVE_KEYWORD', 'NEGATIVE_TARGET', 'PRODUCT_AD', 'PORTFOLIO')),
    object_id                   text NOT NULL DEFAULT '',
    object_name                 text,
    action_type                 text NOT NULL
                                CHECK (action_type IN ('DAYPART_BUDGET', 'BUDGET_CHANGE', 'DAYPART_BID', 'BID_CHANGE', 'PLACEMENT_ADJUST', 'STATE_TOGGLE', 'NEGATIVE_ADD', 'NEGATIVE_REMOVE', 'STRATEGY_CHANGE', 'OTHER')),
    execution_source            text NOT NULL
                                CHECK (execution_source IN ('MANUAL', 'DAYPARTING', 'AUTO_RULE', 'SNAPSHOT_DIFF', 'API_LOG')),
    operator_name               text,
    rule_name                   text,
    field_changed               text,
    before_value                text,
    after_value                 text,
    before_numeric              numeric,
    after_numeric               numeric,
    diff_display                text,
    negative_match_type         text,
    negative_details            jsonb,
    previous_toggle_at          timestamptz,
    toggle_duration_seconds     bigint,
    context_note                text,
    raw_payload                 jsonb NOT NULL,
    captured_at                 timestamptz NOT NULL,
    PRIMARY KEY (store_id, scope_id, batch_id, event_date_pst, event_id)
) PARTITION BY RANGE (event_date_pst);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_tl_group_time
    ON v6.dwd_ad_operation_timeline (store_id, campaign_id, ad_group_id, event_date_pst DESC, occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_tl_action_date
    ON v6.dwd_ad_operation_timeline (store_id, action_type, event_date_pst DESC, occurred_at DESC);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_tl_parents_gin
    ON v6.dwd_ad_operation_timeline USING gin (parent_asins);

CREATE INDEX IF NOT EXISTS idx_dwd_ad_tl_children_gin
    ON v6.dwd_ad_operation_timeline USING gin (child_asins);

-- ----------------------------------------------------------------------------
-- 6. FBA INVENTORY, XIYOU RANKS & SEARCH TERM REVIEWS (Retiring SQLite DBs)
-- ----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS v6.dwd_fba_inventory_daily (
    store_id                            text NOT NULL,
    sid                                 bigint NOT NULL,
    snapshot_date                       date NOT NULL,
    child_asin                          text NOT NULL,
    seller_sku                          text NOT NULL DEFAULT '',
    fnsku                               text NOT NULL DEFAULT '',
    warehouse_name                      text NOT NULL DEFAULT '',
    storage_type_name                   text NOT NULL DEFAULT '',
    parent_asin                         text,
    scope                               text NOT NULL DEFAULT 'selected_store',
    afn_fulfillable_quantity            bigint,
    afn_reserved_quantity               bigint,
    afn_inbound_working_quantity        bigint,
    afn_inbound_shipped_quantity        bigint,
    afn_inbound_receiving_quantity      bigint,
    afn_unsellable_quantity             bigint,
    afn_total_quantity                  bigint,
    inv_age_0_to_90_days                bigint,
    inv_age_91_to_180_days              bigint,
    inv_age_181_to_270_days             bigint,
    inv_age_271_to_365_days             bigint,
    inv_age_365_plus_days               bigint,
    cg_price                            numeric(18,4),
    cg_transport_costs                  numeric(18,4),
    raw_payload                         jsonb NOT NULL,
    captured_at                         timestamptz NOT NULL,
    PRIMARY KEY (store_id, snapshot_date, child_asin, seller_sku, fnsku, warehouse_name, storage_type_name)
);

CREATE INDEX IF NOT EXISTS idx_dwd_fba_inv_latest
    ON v6.dwd_fba_inventory_daily (store_id, snapshot_date DESC, parent_asin, child_asin);

-- Xiyou Keyword Organic & Ad Rank Snapshots (replaces ranks.sqlite3)
CREATE TABLE IF NOT EXISTS v6.dwd_xiyou_ranks (
    store_id                    text NOT NULL DEFAULT 'GOTONOVO-US',
    marketplace                 text NOT NULL DEFAULT 'US',
    child_asin                  text NOT NULL,
    parent_asin                 text,
    keyword                     text NOT NULL,
    rank_type                   text NOT NULL CHECK (rank_type IN ('organic', 'advertising')),
    snapshot_date               date NOT NULL,
    total_rank                  integer NOT NULL CHECK (total_rank > 0),
    position                    text NOT NULL,
    page_rank                   integer,
    aba_rank                    integer,
    weekly_search_volume        integer,
    observed_at                 timestamptz NOT NULL,
    raw_payload                 jsonb NOT NULL DEFAULT '{}'::jsonb,
    captured_at                 timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (marketplace, child_asin, keyword, rank_type, snapshot_date)
);

CREATE INDEX IF NOT EXISTS idx_dwd_xiyou_ranks_lookup
    ON v6.dwd_xiyou_ranks (store_id, child_asin, snapshot_date DESC);

-- Operational Search Term Review Marks (replaces search-terms.sqlite3 marks & workbench_term_reviews)
CREATE TABLE IF NOT EXISTS v6.dwd_search_term_reviews (
    store_id                text NOT NULL,
    term_hash               text NOT NULL,
    query_term              text,
    campaign_id             text,
    ad_group_id             text,
    ops_status              text NOT NULL DEFAULT 'UNMARKED'
                            CHECK (ops_status IN ('TO_NEGATE', 'TO_SCALE', 'REVIEWED', 'UNMARKED')),
    reviewed                boolean NOT NULL DEFAULT false,
    updated_by              text,
    updated_at              timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (store_id, term_hash)
);

-- ----------------------------------------------------------------------------
-- 7. SYSTEM ACCOUNTS, BUSINESS RULES, MODEL KEYS & SYNC STATE (sys_*)
-- ----------------------------------------------------------------------------

-- Replaces auth/accounts.sqlite3 (pilot_user & pilot_session)
CREATE TABLE IF NOT EXISTS v6.sys_accounts (
    username                text PRIMARY KEY,
    role                    text NOT NULL CHECK (role IN ('viewer', 'operator', 'admin')),
    salt                    bytea NOT NULL,
    password_hash           bytea NOT NULL,
    active                  boolean NOT NULL DEFAULT true,
    failures                integer NOT NULL DEFAULT 0,
    locked_until            bigint NOT NULL DEFAULT 0,
    created_at              timestamptz NOT NULL DEFAULT now(),
    updated_at              timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS v6.sys_account_sessions (
    session_id              text PRIMARY KEY,
    username                text NOT NULL REFERENCES v6.sys_accounts(username) ON DELETE CASCADE,
    kind                    text NOT NULL CHECK (kind IN ('browser', 'api')),
    expires_epoch           bigint NOT NULL,
    created_at              timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_sys_account_sessions_user
    ON v6.sys_account_sessions (username, expires_epoch);

-- Replaces cfg_business_rules in profiles.sqlite3
CREATE TABLE IF NOT EXISTS v6.sys_business_rules (
    store_id                text NOT NULL,
    marketplace_id          text NOT NULL DEFAULT 'US',
    settings                jsonb NOT NULL,
    revision                integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    updated_by              text,
    updated_at              timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (store_id, marketplace_id)
);

-- Replaces file-only model-keys/*.key with PostgreSQL centralized key state
CREATE TABLE IF NOT EXISTS v6.sys_model_keys (
    provider                text PRIMARY KEY CHECK (provider IN ('deepseek', 'openai', 'rules')),
    model_name              text NOT NULL DEFAULT 'deepseek-flash',
    api_base                text,
    secret_value            text,
    key_fingerprint         text,
    is_configured           boolean NOT NULL DEFAULT false,
    updated_by              text,
    updated_at              timestamptz NOT NULL DEFAULT now()
);

-- Unified Realtime & Rolling Attribution Sync State (replaces queue.sqlite3 & status JSONs)
CREATE TABLE IF NOT EXISTS v6.sys_sync_state (
    store_id                        text PRIMARY KEY REFERENCES v6.dim_stores(store_id) ON DELETE CASCADE,
    sid                             bigint NOT NULL,
    closed_through_date             date,
    earliest_loaded_date            date,
    loaded_closed_days              integer NOT NULL DEFAULT 0,
    last_realtime_date              date,
    last_realtime_at                timestamptz,
    last_realtime_pst               text,
    realtime_latency_ms             integer,
    last_daily_close_at             timestamptz,
    rolling_14d_start               date,
    rolling_14d_end                 date,
    rolling_14d_refreshed_at        timestamptz,
    rolling_30d_start               date,
    rolling_30d_end                 date,
    rolling_30d_refreshed_at        timestamptz,
    last_config_snapshot_at         timestamptz,
    last_operation_log_at           timestamptz,
    egress_ip                       text,
    relay_mode                      text NOT NULL DEFAULT 'direct_or_proxy',
    sqlite_retired                  boolean NOT NULL DEFAULT false,
    sync_summary                    jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at                      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS v6.sys_sync_jobs (
    job_id                  text PRIMARY KEY,
    store_id                text NOT NULL,
    job_kind                text NOT NULL
                            CHECK (job_kind IN ('MIGRATION', 'INTRADAY_REALTIME', 'DAILY_CLOSE', 'ROLLING_14D', 'ROLLING_30D', 'CONFIG_SNAPSHOT_DIFF', 'OPERATION_LOGS')),
    status                  text NOT NULL CHECK (status IN ('queued', 'running', 'complete', 'failed')),
    start_date              date,
    end_date                date,
    rows_affected           bigint NOT NULL DEFAULT 0,
    duration_ms             integer,
    error_message           text,
    details                 jsonb NOT NULL DEFAULT '{}'::jsonb,
    started_at              timestamptz NOT NULL DEFAULT now(),
    finished_at             timestamptz
);

CREATE INDEX IF NOT EXISTS idx_sys_sync_jobs_recent
    ON v6.sys_sync_jobs (store_id, started_at DESC);

-- ----------------------------------------------------------------------------

-- Install monthly partitions only for months actually ingested. Never strand data
-- in a DEFAULT partition as the calendar advances.
CREATE OR REPLACE FUNCTION v6.ensure_month(tbl text, day date) RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
    start_on date := date_trunc('month', day::timestamp)::date;
    part text := tbl || '_p' || to_char(day,'YYYYMM');
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n
                      ON c.relnamespace=n.oid WHERE n.nspname='v6' AND c.relname=tbl AND c.relkind='p') THEN
        RAISE EXCEPTION 'unknown warehouse partitioned table';
    END IF;
    IF to_regclass(format('v6.%I',part)) IS NULL THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('v6.'||part,0));
        EXECUTE format('CREATE TABLE IF NOT EXISTS v6.%I PARTITION OF v6.%I FOR VALUES FROM (%L) TO (%L)',
                       part,tbl,start_on,(start_on + interval '1 month')::date);
    END IF;
END $$;
CREATE OR REPLACE VIEW v6.dwd_search_term_daily AS SELECT * FROM v6.dwd_ad_search_term_daily;
