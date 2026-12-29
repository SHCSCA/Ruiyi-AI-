-- Owner migration. No changes to existing source relations or preview policies.
CREATE SCHEMA IF NOT EXISTS w5;
REVOKE ALL ON SCHEMA w5 FROM PUBLIC;
GRANT USAGE ON SCHEMA w5 TO ruiyi_web_reader,ruiyi_pc_app;
CREATE TABLE IF NOT EXISTS w5.sys_scope_rule(
    store_id text NOT NULL, sid bigint NOT NULL, marketplace text NOT NULL,
    parent_asin text NOT NULL, child_asin text NOT NULL,
    active boolean NOT NULL DEFAULT true, scope_version bigint NOT NULL DEFAULT 1,
    alert_enabled boolean NOT NULL DEFAULT false,
    data_version bigint NOT NULL DEFAULT 1, updated_at_utc timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,sid,marketplace,scope_version,child_asin),
    CHECK (parent_asin<>child_asin AND length(child_asin)=10 AND length(parent_asin)=10)
);
CREATE INDEX IF NOT EXISTS scope_members ON w5.sys_scope_rule(store_id,scope_version,parent_asin,child_asin)
    WHERE active;
CREATE TABLE IF NOT EXISTS w5.publish_manifest(
    store_id text NOT NULL,sid bigint NOT NULL,marketplace text NOT NULL,
    release_id bigint NOT NULL,source_release_id bigint NOT NULL,
    scope_id text NOT NULL,scope_version bigint NOT NULL,
    manifest_sha256 text NOT NULL CHECK(length(manifest_sha256)=64),
    product_digest text NOT NULL,ad_cutoff timestamptz NOT NULL,rank_cutoff timestamptz,
    first_day date NOT NULL,last_day date NOT NULL,closed_through date NOT NULL,
    published_at timestamptz NOT NULL,head boolean NOT NULL DEFAULT false,
    data_version bigint NOT NULL,updated_at_utc timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,release_id),
    UNIQUE(store_id,manifest_sha256),
    CHECK(first_day<=closed_through AND closed_through<=last_day)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_approved_head ON w5.publish_manifest(store_id) WHERE head;
CREATE TABLE IF NOT EXISTS w5.publish_day(
    store_id text NOT NULL,sid bigint NOT NULL,marketplace text NOT NULL,
    release_id bigint NOT NULL,domain text NOT NULL CHECK(domain IN ('product','ads','parent','xiyou')),
    pacific_date date NOT NULL,batch_id text NOT NULL,source_batch text,
    data_version bigint NOT NULL,updated_at_utc timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,release_id,domain,pacific_date),
    FOREIGN KEY(store_id,release_id) REFERENCES w5.publish_manifest
);
CREATE INDEX IF NOT EXISTS daily_lookup ON w5.publish_day(store_id,domain,pacific_date,batch_id);
CREATE TABLE IF NOT EXISTS w5.preference_version(
    store_id text PRIMARY KEY,data_version bigint NOT NULL DEFAULT 1,
    updated_at_utc timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE OR REPLACE FUNCTION w5.full_scope(s text) RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT s=current_setting('w5.store',true) AND current_setting('w5.all_parents',true)='1' $$;
CREATE OR REPLACE FUNCTION w5.parent_allowed(s text,p text) RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT s=current_setting('w5.store',true) AND
    (current_setting('w5.all_parents',true)='1' OR p=ANY(string_to_array(current_setting('w5.parents',true),','))) $$;
CREATE OR REPLACE FUNCTION w5.asins_allowed(s text,parents text[]) RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT s=current_setting('w5.store',true) AND cardinality(parents)>0 AND
    (current_setting('w5.all_parents',true)='1' OR parents<@string_to_array(current_setting('w5.parents',true),',')) $$;
ALTER TABLE w5.sys_scope_rule ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.publish_manifest ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.publish_day ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.preference_version ENABLE ROW LEVEL SECURITY;
DO $policy$
DECLARE rel text;
BEGIN
    FOREACH rel IN ARRAY ARRAY['publish_manifest','publish_day','preference_version','sys_scope_rule'] LOOP
        IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename=rel AND policyname='one_store') THEN
            EXECUTE format('CREATE POLICY one_store ON w5.%I FOR SELECT TO ruiyi_web_reader USING
              (store_id=current_setting(''w5.store'',true)%s)',rel,
              CASE WHEN rel='sys_scope_rule' THEN ' AND active AND w5.parent_allowed(store_id,parent_asin)' ELSE '' END);
        END IF;
        IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename=rel AND policyname='auth_binding') THEN
            EXECUTE format('CREATE POLICY auth_binding ON w5.%I FOR SELECT TO ruiyi_pc_app USING (true)',rel);
        END IF;
    END LOOP;
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='preference_version'
                   AND policyname='on_settings_changed') THEN
        CREATE POLICY on_settings_changed ON w5.preference_version FOR UPDATE TO ruiyi_pc_app
            USING (store_id='GOTONOVO-US') WITH CHECK(store_id='GOTONOVO-US');
    END IF;
END; $policy$;
-- Expose only compact operating settings. Auth secrets, private rosters and evidence never pass through.
CREATE OR REPLACE VIEW w5.categories WITH (security_barrier=true) AS
    SELECT c.store_id,c.parent_asin,c.category,c.revision FROM v6.dim_parent_categories c
    JOIN w5.publish_manifest m ON m.store_id=c.store_id AND m.head
    WHERE w5.parent_allowed(c.store_id,c.parent_asin)
      AND EXISTS (SELECT FROM w5.sys_scope_rule r WHERE r.store_id=m.store_id AND r.sid=m.sid
         AND r.marketplace=m.marketplace AND r.scope_version=m.scope_version AND r.active AND r.parent_asin=c.parent_asin);
CREATE OR REPLACE VIEW w5.profiles WITH (security_barrier=true) AS
    SELECT p.store_id,p.child_asin,p.variant_role,p.target_acos,p.return_reserve_rate,p.rank_keywords,p.revision
    FROM v6.dim_asin_profiles p JOIN w5.publish_manifest m ON m.store_id=p.store_id AND m.head
    JOIN w5.sys_scope_rule r ON r.store_id=m.store_id AND r.sid=m.sid AND r.marketplace=m.marketplace
       AND r.scope_version=m.scope_version AND r.active AND r.child_asin=p.child_asin
    WHERE w5.parent_allowed(r.store_id,r.parent_asin);
CREATE OR REPLACE VIEW w5.rules WITH (security_barrier=true) AS
    SELECT store_id,(settings#>>'{search_term_rules,click_waste}')::integer AS click_waste,revision
    FROM v6.sys_business_rules WHERE marketplace_id='US' AND store_id=current_setting('w5.store',true);
CREATE TABLE IF NOT EXISTS w5.keyword_rank(
    store_id text NOT NULL,sid bigint NOT NULL,marketplace text NOT NULL,
    parent_asin text NOT NULL,child_asin text NOT NULL,keyword text NOT NULL,
    pacific_date date NOT NULL,batch_id text NOT NULL,observed_at timestamptz NOT NULL,
    status text NOT NULL,organic int,advertising int,
    data_version bigint NOT NULL,updated_at_utc timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,child_asin,keyword,pacific_date,batch_id)
);
CREATE TABLE IF NOT EXISTS w5.keyword_bid(
    store_id text NOT NULL,sid bigint NOT NULL,marketplace text NOT NULL,keyword text NOT NULL,
    batch_id text NOT NULL,status text NOT NULL,cpc numeric,min_bid numeric,max_bid numeric,
    aba bigint,weekly bigint,difficulty numeric,period_start date,period_end date,observed_at timestamptz NOT NULL,
    data_version bigint NOT NULL,updated_at_utc timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,keyword,batch_id)
);
ALTER TABLE w5.keyword_rank ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.keyword_bid ENABLE ROW LEVEL SECURITY;
DO $policy$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='keyword_rank' AND policyname='rank_scope') THEN
        CREATE POLICY rank_scope ON w5.keyword_rank FOR SELECT TO ruiyi_web_reader
          USING(w5.parent_allowed(store_id,parent_asin) AND child_asin=current_setting('w5.selected_child',true));
    END IF;
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='keyword_bid' AND policyname='bid_scope') THEN
        CREATE POLICY bid_scope ON w5.keyword_bid FOR SELECT TO ruiyi_web_reader
          USING(store_id=current_setting('w5.store',true) AND keyword=ANY(string_to_array(current_setting('w5.keywords',true),chr(31))));
    END IF;
END; $policy$;
REVOKE ALL ON ALL TABLES IN SCHEMA w5 FROM PUBLIC;
GRANT SELECT ON w5.publish_manifest,w5.publish_day,w5.sys_scope_rule,w5.preference_version,
    w5.categories,w5.profiles,w5.rules,w5.keyword_rank,w5.keyword_bid TO ruiyi_web_reader;
GRANT SELECT ON w5.publish_manifest,w5.sys_scope_rule,w5.preference_version TO ruiyi_pc_app;
GRANT UPDATE(data_version,updated_at_utc) ON w5.preference_version TO ruiyi_pc_app;
ALTER TABLE w5.keyword_rank
    ADD COLUMN IF NOT EXISTS organic_page integer CHECK (organic_page>0),
    ADD COLUMN IF NOT EXISTS organic_page_rank integer CHECK (organic_page_rank>0),
    ADD COLUMN IF NOT EXISTS ad_page integer CHECK (ad_page>0),
    ADD COLUMN IF NOT EXISTS ad_page_rank integer CHECK (ad_page_rank>0);

-- W9: a release pins an immutable channel catalog without changing the product calendar.
CREATE TABLE IF NOT EXISTS w5.ad_catalog_release (
    store_id text NOT NULL,sid bigint NOT NULL,marketplace text NOT NULL CHECK(marketplace='US'),
    release_id bigint NOT NULL,catalog_id text NOT NULL CHECK(length(catalog_id)=64),
    PRIMARY KEY(store_id,release_id),
    FOREIGN KEY(store_id,release_id) REFERENCES w5.publish_manifest(store_id,release_id)
);
REVOKE ALL ON w5.ad_catalog_release FROM PUBLIC;
ALTER TABLE w5.ad_catalog_release ENABLE ROW LEVEL SECURITY;
DO $w9$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='ad_catalog_release'
                   AND policyname='catalog_scope') THEN
        CREATE POLICY catalog_scope ON w5.ad_catalog_release FOR SELECT TO ruiyi_web_reader
           USING (store_id=current_setting('w5.store',true));
    END IF;
END; $w9$;
GRANT SELECT ON w5.ad_catalog_release TO ruiyi_web_reader;
