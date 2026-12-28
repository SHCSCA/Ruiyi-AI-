-- Append-only per-source event history. A snapshot is an observation, not a
-- vendor operation. Window boundaries are never inferred across missing slots.
CREATE TABLE IF NOT EXISTS w5.dwd_ad_config_change_log (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    marketplace text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    data_version bigint NOT NULL,
    updated_at_utc timestamptz NOT NULL DEFAULT transaction_timestamp(),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL,
    group_id text NOT NULL DEFAULT '',
    entity_type text NOT NULL,
    entity_id text NOT NULL,
    changed_at_utc timestamptz NOT NULL,
    until_utc timestamptz,
    event_key text NOT NULL,
    observation_type text NOT NULL CHECK (observation_type IN ('operation','snapshot','gap','binding')),
    change_source text NOT NULL CHECK(change_source IN ('manual','timing_tactics','auto_rule','unknown','snapshot')),
    slot_complete boolean NOT NULL,
    kind text NOT NULL,
    action text NOT NULL,
    source_label text NOT NULL,
    object_label text,
    before_value text, after_value text,
    raw_log_count smallint NOT NULL DEFAULT 1 CHECK(raw_log_count BETWEEN 0 AND 2),
    CHECK(until_utc IS NULL OR changed_at_utc<=until_utc),
    PRIMARY KEY(store_id,sid,marketplace,pacific_date,batch_id,event_key)
);
CREATE INDEX IF NOT EXISTS w5_config_entity_time ON w5.dwd_ad_config_change_log
    (sid,entity_type,entity_id,changed_at_utc DESC);
CREATE INDEX IF NOT EXISTS w5_config_campaign_day ON w5.dwd_ad_config_change_log
    (sid,pacific_date,campaign_id);
CREATE INDEX IF NOT EXISTS w5_config_group_time ON w5.dwd_ad_config_change_log
    (store_id,sid,marketplace,campaign_id,group_id,changed_at_utc DESC,pacific_date,batch_id);
CREATE INDEX IF NOT EXISTS w5_config_day_group ON w5.dwd_ad_config_change_log
    (store_id,sid,marketplace,campaign_id,pacific_date,batch_id,group_id,changed_at_utc DESC)
    WHERE observation_type='operation';
REVOKE ALL ON TABLE w5.dwd_ad_config_change_log FROM PUBLIC;
ALTER TABLE w5.dwd_ad_config_change_log ENABLE ROW LEVEL SECURITY;
DO $policy$
BEGIN
 IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='dwd_ad_config_change_log'
                    AND policyname='w5_config_access') THEN
   CREATE POLICY w5_config_access ON w5.dwd_ad_config_change_log FOR SELECT TO ruiyi_web_reader
     USING (w5.asins_allowed(store_id,parents));
 END IF;
END;
$policy$;
GRANT SELECT ON w5.dwd_ad_config_change_log TO ruiyi_web_reader;
