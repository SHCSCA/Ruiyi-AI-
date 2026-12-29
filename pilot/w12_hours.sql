-- The signed page remains intact. A review never mutates a task, its staged page or its denial.
CREATE TABLE IF NOT EXISTS v6.hour_group_isolation (
    store_id text NOT NULL CHECK(store_id='GOTONOVO-US'),
    batch_id text NOT NULL, report_date date NOT NULL, task_key text NOT NULL, run_id uuid NOT NULL,
    campaign_id text NOT NULL, group_id text NOT NULL,
    source_sha256 text NOT NULL CHECK(source_sha256 ~ '^[0-9a-f]{64}$'),
    anomalous_rows jsonb NOT NULL CHECK(jsonb_typeof(anomalous_rows)='array' AND jsonb_array_length(anomalous_rows)>0),
    group_rows integer NOT NULL CHECK(group_rows BETWEEN 1 AND 24),
    source_kind text NOT NULL CHECK(source_kind IN ('capture','staged_review')),
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,batch_id,campaign_id,group_id)
);
REVOKE ALL ON v6.hour_group_isolation FROM PUBLIC,ruiyi_pc_app,ruiyi_api_collector,ruiyi_web_reader;
GRANT SELECT,INSERT ON v6.hour_group_isolation TO ruiyi_api_collector;
CREATE TABLE IF NOT EXISTS v6.ad_timeout_evidence (
    store_id text NOT NULL CHECK(store_id='GOTONOVO-US'), task_key text NOT NULL, run_id uuid NOT NULL,
    attempt integer NOT NULL, endpoint text NOT NULL, report_date date NOT NULL, slot timestamptz NOT NULL,
    page_no integer NOT NULL, next_offset bigint NOT NULL, expected_rows bigint, failed_at timestamptz NOT NULL,
    last_error text NOT NULL CHECK(last_error='timeout'), recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,task_key,run_id,attempt)
);
REVOKE ALL ON v6.ad_timeout_evidence FROM PUBLIC,ruiyi_pc_app,ruiyi_api_collector,ruiyi_web_reader;
GRANT SELECT,INSERT ON v6.ad_timeout_evidence TO ruiyi_api_collector;
DO $guard$
BEGIN
    IF NOT EXISTS(SELECT FROM pg_trigger WHERE tgrelid='v6.ad_timeout_evidence'::regclass
                  AND tgname='timeout_immutable') THEN
        CREATE TRIGGER timeout_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.ad_timeout_evidence
            FOR EACH STATEMENT EXECUTE FUNCTION v6.focus_immutable();
    END IF;
    IF NOT EXISTS(SELECT FROM pg_trigger WHERE tgrelid='v6.hour_group_isolation'::regclass
                  AND tgname='hour_immutable') THEN
        CREATE TRIGGER hour_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.hour_group_isolation
            FOR EACH STATEMENT EXECUTE FUNCTION v6.focus_immutable();
    END IF;
END; $guard$;

-- Only the release-pinned fact of a group being withheld is visible to the web reader.
CREATE TABLE IF NOT EXISTS w5.ad_group_hour_issue (
    store_id text NOT NULL CHECK(store_id='GOTONOVO-US'), sid bigint NOT NULL,
    marketplace text NOT NULL CHECK(marketplace='US'), pacific_date date NOT NULL,
    batch_id text NOT NULL, campaign_id text NOT NULL,group_id text NOT NULL,
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    reason text NOT NULL CHECK(reason='negative_impressions'),
    PRIMARY KEY(store_id,sid,marketplace,campaign_id,group_id,pacific_date,batch_id)
);
REVOKE ALL ON w5.ad_group_hour_issue FROM PUBLIC,ruiyi_pc_app,ruiyi_api_collector,ruiyi_web_reader;
ALTER TABLE w5.ad_group_hour_issue ENABLE ROW LEVEL SECURITY;
DO $policy$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='ad_group_hour_issue'
                   AND policyname='hour_visibility') THEN
        CREATE POLICY hour_visibility ON w5.ad_group_hour_issue FOR SELECT TO ruiyi_web_reader
            USING (w5.asins_allowed(store_id,parents));
    END IF;
END; $policy$;
GRANT SELECT ON w5.ad_group_hour_issue TO ruiyi_web_reader;
