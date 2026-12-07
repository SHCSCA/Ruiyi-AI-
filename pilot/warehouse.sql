CREATE TABLE IF NOT EXISTS public.dwd_store_scope (
    store_id text PRIMARY KEY,
    sid bigint NOT NULL UNIQUE CHECK (sid > 0),
    scope_sha256 text NOT NULL CHECK (length(scope_sha256) = 64)
);

CREATE TABLE IF NOT EXISTS public.dwd_load_day (
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    report_date date NOT NULL,
    source_sha256 text NOT NULL CHECK (length(source_sha256) = 64),
    captured_from timestamptz NOT NULL,
    captured_to timestamptz NOT NULL CHECK (captured_to >= captured_from),
    sb_unqualified_rows bigint NOT NULL CHECK (sb_unqualified_rows >= 0),
    sbv_unclassified_rows bigint NOT NULL CHECK (sbv_unclassified_rows >= 0),
    PRIMARY KEY (store_id, report_date)
);

CREATE TABLE IF NOT EXISTS public.dwd_ads_daily (
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    report_date date NOT NULL,
    ad_type text NOT NULL CHECK (ad_type IN ('SP','SD')),
    campaign_id text NOT NULL,
    ad_group_id text NOT NULL,
    child_asin text NOT NULL,
    parent_asin text NOT NULL,
    impressions bigint NOT NULL CHECK (impressions >= 0),
    clicks bigint NOT NULL CHECK (clicks >= 0),
    spend numeric(20,4) NOT NULL CHECK (spend >= 0),
    ad_orders bigint CHECK (ad_orders >= 0),
    ad_units bigint NOT NULL CHECK (ad_units >= 0),
    ad_sales numeric(20,4) NOT NULL CHECK (ad_sales >= 0),
    is_provisional boolean NOT NULL,
    PRIMARY KEY (store_id, report_date, ad_type, campaign_id, ad_group_id, child_asin)
);

CREATE TABLE IF NOT EXISTS public.dwd_promoted_groups (
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    report_date date NOT NULL,
    source_sha256 text NOT NULL,
    groups jsonb NOT NULL,
    PRIMARY KEY (store_id, report_date)
);

CREATE TABLE IF NOT EXISTS public.dwd_campaign_daily (
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    report_date date NOT NULL,
    ad_type text NOT NULL CHECK (ad_type IN ('SP','SD','SB','SBV')),
    profile_id bigint NOT NULL CHECK (profile_id > 0),
    campaign_id bigint NOT NULL CHECK (campaign_id > 0),
    spend numeric(20,4) NOT NULL,
    ad_sales numeric(20,4) NOT NULL,
    ad_orders bigint CHECK (ad_orders >= 0),
    daily_budget numeric(20,4) CHECK (daily_budget >= 0),
    budget_observed_at timestamptz,
    PRIMARY KEY (store_id, report_date, ad_type, profile_id, campaign_id)
);

CREATE TABLE IF NOT EXISTS public.dwd_search_term_daily (
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    report_date date NOT NULL,
    term_id text NOT NULL,
    campaign_id text NOT NULL,
    ad_group_id text NOT NULL,
    child_asin text,
    parent_asin text,
    category text,
    match_type text NOT NULL,
    keyword text NOT NULL,
    clicks bigint NOT NULL CHECK (clicks >= 0),
    ad_orders bigint CHECK (ad_orders >= 0),
    ad_units bigint CHECK (ad_units >= 0),
    spend numeric(20,4) NOT NULL CHECK (spend >= 0),
    ad_sales numeric(20,4) NOT NULL CHECK (ad_sales >= 0),
    PRIMARY KEY (store_id, report_date, term_id)
);

CREATE TABLE IF NOT EXISTS public.dwd_ads_snapshot_manifest (
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    snapshot_date date NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    day_sources jsonb NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    CHECK (end_date = snapshot_date - 1 AND end_date - start_date = 13),
    PRIMARY KEY (store_id, snapshot_date)
);

ALTER TABLE public.dwd_ads_snapshot_manifest ADD COLUMN IF NOT EXISTS scheduled_job_id text
    CHECK (scheduled_job_id ~ '^[a-f0-9]{32}$');

CREATE TABLE IF NOT EXISTS public.dwd_ads_snapshot (
    store_id text NOT NULL,
    snapshot_date date NOT NULL,
    report_date date NOT NULL,
    ad_type text NOT NULL,
    campaign_id text NOT NULL,
    child_asin text NOT NULL,
    impressions numeric(30,0) NOT NULL,
    clicks numeric(30,0) NOT NULL,
    spend numeric(26,4) NOT NULL,
    ad_orders numeric(30,0),
    ad_units numeric(30,0) NOT NULL,
    ad_sales numeric(26,4) NOT NULL,
    PRIMARY KEY (store_id, snapshot_date, report_date, ad_type, campaign_id, child_asin),
    FOREIGN KEY (store_id, snapshot_date) REFERENCES public.dwd_ads_snapshot_manifest
);

CREATE TABLE IF NOT EXISTS public.dwd_store_sales_daily (
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    report_date date NOT NULL,
    total_sales numeric(26,4) NOT NULL,
    total_orders numeric(30,0) NOT NULL CHECK (total_orders >= 0),
    captured_to timestamptz NOT NULL,
    PRIMARY KEY (store_id, report_date)
);

CREATE TABLE IF NOT EXISTS public.sys_sync_audit_log (
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    end_date date NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT now(),
    result jsonb NOT NULL,
    PRIMARY KEY (store_id,end_date)
);

CREATE TABLE IF NOT EXISTS public.sys_sync_audit_alert (
    store_id text NOT NULL,
    end_date date NOT NULL,
    metric text NOT NULL,
    opened_at timestamptz NOT NULL DEFAULT now(),
    details jsonb NOT NULL,
    PRIMARY KEY (store_id,end_date,metric),
    FOREIGN KEY (store_id,end_date) REFERENCES public.sys_sync_audit_log
);

CREATE TABLE IF NOT EXISTS public.sys_sync_weekly_audit_log (
    LIKE public.sys_sync_audit_log INCLUDING DEFAULTS INCLUDING INDEXES,
    FOREIGN KEY (store_id) REFERENCES public.dwd_store_scope
);

CREATE TABLE IF NOT EXISTS public.sys_sync_weekly_audit_alert (
    LIKE public.sys_sync_audit_alert INCLUDING DEFAULTS INCLUDING INDEXES,
    FOREIGN KEY (store_id,end_date) REFERENCES public.sys_sync_weekly_audit_log
);

CREATE TABLE IF NOT EXISTS public.sys_user_preferences (
    id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    user_id varchar(64) NOT NULL,
    store_id varchar(64) NOT NULL,
    pref_key varchar(64) NOT NULL,
    pref_value jsonb NOT NULL CHECK (jsonb_typeof(pref_value) = 'array'),
    revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id,store_id,pref_key)
);

CREATE TABLE IF NOT EXISTS public.dwd_campaign_workbench (
    store_id text PRIMARY KEY REFERENCES public.dwd_store_scope,
    start_date date NOT NULL,
    end_date date NOT NULL,
    evidence jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (end_date - start_date BETWEEN 0 AND 29)
);

CREATE TABLE IF NOT EXISTS public.dwd_operating_report_publication (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    end_date date NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[a-f0-9]{64}$'),
    matrix jsonb NOT NULL,
    overview jsonb NOT NULL,
    source_sha256 jsonb NOT NULL,
    published_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (store_id,sha256)
);

CREATE INDEX IF NOT EXISTS operating_report_current
    ON public.dwd_operating_report_publication (store_id,end_date DESC,id DESC);

CREATE TABLE IF NOT EXISTS public.dwd_operating_day (
    store_id text NOT NULL,
    report_date date NOT NULL,
    ad_sha256 text NOT NULL CHECK (length(ad_sha256) = 64),
    ad_captured_to timestamptz NOT NULL,
    sales_sha256 text NOT NULL CHECK (length(sales_sha256) = 64),
    sales_captured_to timestamptz NOT NULL,
    performance_sha256 text NOT NULL CHECK (length(performance_sha256) = 64),
    performance_captured_to timestamptz NOT NULL,
    facts jsonb NOT NULL,
    brand_pending boolean NOT NULL,
    PRIMARY KEY (store_id,report_date),
    FOREIGN KEY (store_id,report_date) REFERENCES public.dwd_load_day
);

CREATE TABLE IF NOT EXISTS public.dwd_fba_inventory_snapshot (
    store_id text NOT NULL REFERENCES public.dwd_store_scope,
    captured_to timestamptz NOT NULL,
    scope_sha256 text NOT NULL CHECK (scope_sha256 ~ '^[a-f0-9]{64}$'),
    source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{64}$'),
    children jsonb NOT NULL,
    inventory_date date GENERATED ALWAYS AS ((captured_to AT TIME ZONE 'America/Los_Angeles')::date) STORED,
    PRIMARY KEY (store_id,captured_to)
);

CREATE INDEX IF NOT EXISTS fba_inventory_snapshot_latest
    ON public.dwd_fba_inventory_snapshot (store_id,scope_sha256,captured_to DESC);

CREATE TABLE IF NOT EXISTS public.sys_pilot_inspection (
    store_id text NOT NULL,
    inspection_date date NOT NULL,
    report_date date NOT NULL CHECK (report_date = inspection_date - 1),
    publication_sha256 text NOT NULL,
    operator_id text NOT NULL,
    evidence jsonb NOT NULL,
    completed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (store_id,inspection_date),
    FOREIGN KEY (store_id,publication_sha256)
        REFERENCES public.dwd_operating_report_publication (store_id,sha256)
);
CREATE TABLE IF NOT EXISTS public.dwd_child_sales_receipt (
    store_id text NOT NULL, report_date date NOT NULL, source_sha256 text NOT NULL,
    observed_at timestamptz NOT NULL, children jsonb NOT NULL, PRIMARY KEY(store_id,report_date)
);
CREATE TABLE IF NOT EXISTS public.dwd_sales_listing (
    store_id text PRIMARY KEY, observed_at timestamptz NOT NULL, parents jsonb NOT NULL
);
