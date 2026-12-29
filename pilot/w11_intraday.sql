-- One mutable, roster-bound slot. No raw responses or file paths are exposed to Web.
CREATE TABLE IF NOT EXISTS w5.intraday_head (
    store_id text PRIMARY KEY CHECK (store_id='GOTONOVO-US'),
    sid bigint NOT NULL, scope_version bigint NOT NULL, pacific_date date NOT NULL,
    batch_id text NOT NULL CHECK (batch_id ~ '^[0-9a-f]{64}$'),
    observed_at timestamptz NOT NULL, release_id bigint NOT NULL,
    base_id bigint NOT NULL, member_count integer NOT NULL CHECK (member_count>0),
    CHECK (release_id>base_id AND release_id<2000000000),
    CHECK ((observed_at AT TIME ZONE 'America/Los_Angeles')::date=pacific_date),
    FOREIGN KEY (store_id,base_id) REFERENCES w5.publish_manifest(store_id,release_id)
);
CREATE TABLE IF NOT EXISTS w5.intraday_child (
    LIKE w5.dm_child_daily INCLUDING DEFAULTS,
    PRIMARY KEY (store_id,child_asin),
    CHECK(child_count=1 AND child_asin<>'' AND parent_asin<>'')
) WITH (fillfactor=70);
CREATE TABLE IF NOT EXISTS w5.intraday_parent (
    LIKE w5.dm_parent_daily INCLUDING DEFAULTS,
    PRIMARY KEY (store_id,parent_asin), CHECK(child_asin='' AND child_count>0 AND parent_asin<>'')
) WITH (fillfactor=70);
CREATE TABLE IF NOT EXISTS w5.intraday_store (
    LIKE w5.product_store_day INCLUDING DEFAULTS,
    PRIMARY KEY (store_id), CHECK(child_count=28 AND cardinality(parents)=4)
) WITH (fillfactor=70);
REVOKE ALL ON w5.intraday_head,w5.intraday_child,w5.intraday_parent,w5.intraday_store
    FROM PUBLIC,ruiyi_web_reader,ruiyi_pc_app;
GRANT SELECT ON w5.intraday_head,w5.intraday_child,w5.intraday_parent,w5.intraday_store TO ruiyi_web_reader;
GRANT SELECT ON w5.intraday_head TO ruiyi_pc_app;
ALTER TABLE w5.intraday_head ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.intraday_child ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.intraday_parent ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.intraday_store ENABLE ROW LEVEL SECURITY;
DO $policies$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='intraday_head'
                   AND policyname='web_head') THEN
        CREATE POLICY web_head ON w5.intraday_head FOR SELECT TO ruiyi_web_reader
            USING (store_id=current_setting('w5.store',true));
        CREATE POLICY auth_head ON w5.intraday_head FOR SELECT TO ruiyi_pc_app
            USING (store_id='GOTONOVO-US');
        CREATE POLICY by_parent ON w5.intraday_child FOR SELECT TO ruiyi_web_reader
            USING (w5.parent_allowed(store_id,parent_asin));
        CREATE POLICY by_parent ON w5.intraday_parent FOR SELECT TO ruiyi_web_reader
            USING (w5.parent_allowed(store_id,parent_asin));
        CREATE POLICY by_store ON w5.intraday_store FOR SELECT TO ruiyi_web_reader
            USING (w5.asins_allowed(store_id,parents));
    END IF;
END; $policies$;
-- The closing key and the cold history binding are committed WITH the verified manifest.
CREATE TABLE IF NOT EXISTS v6.focus_day_close (
    store_id text NOT NULL CHECK (store_id='GOTONOVO-US'), report_date date NOT NULL,
    release_id bigint NOT NULL REFERENCES v6.focus_manifest(release_id),
    final_batch text NOT NULL REFERENCES v6.focus_origin(batch_id),
    close_minute timestamptz NOT NULL,
    observed_at timestamptz NOT NULL,
    last_member text, member_count integer NOT NULL CHECK (member_count>=0),
    PRIMARY KEY(store_id,report_date),
    CHECK ((last_member IS NULL)=(member_count=0)),
    CHECK (last_member IS NULL OR last_member ~ '^[a-f0-9]{64}$'),
    CHECK (close_minute=((report_date+1)::timestamp AT TIME ZONE 'America/Los_Angeles')-interval '1 minute'
           AND observed_at>=close_minute+interval '1 minute')
);
CREATE TABLE IF NOT EXISTS v6.focus_cold_index (
    store_id text NOT NULL, report_date date NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[a-f0-9]{64}$'),
    byte_count bigint NOT NULL CHECK (byte_count>0),
    indexed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,report_date),
    FOREIGN KEY(store_id,report_date) REFERENCES v6.focus_day_close(store_id,report_date)
);
REVOKE ALL ON v6.focus_day_close,v6.focus_cold_index FROM PUBLIC,ruiyi_web_reader,ruiyi_pc_app;
GRANT SELECT,INSERT ON v6.focus_day_close,v6.focus_cold_index TO ruiyi_pc_app;
DO $guard$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['focus_day_close','focus_cold_index'] LOOP
        IF NOT EXISTS(SELECT FROM pg_trigger WHERE tgrelid=to_regclass('v6.'||tab)
                      AND tgname='focus_immutable') THEN
            EXECUTE format('CREATE TRIGGER focus_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.%I
                        FOR EACH STATEMENT EXECUTE FUNCTION v6.focus_immutable()',tab);
        END IF;
    END LOOP;
END; $guard$;
