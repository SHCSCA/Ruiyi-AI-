-- No decision state. Reuse identical group summaries across immutable publication heads.
CREATE TABLE IF NOT EXISTS w5.review_group (
    store_id text NOT NULL CHECK(store_id='GOTONOVO-US'),
    signature text NOT NULL CHECK(signature ~ '^[a-f0-9]{64}$'),
    parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    campaign_id text NOT NULL, group_id text NOT NULL,
    data jsonb NOT NULL CHECK(jsonb_typeof(data)='object'),
    PRIMARY KEY(store_id,signature)
);
CREATE INDEX IF NOT EXISTS review_group_scope ON w5.review_group USING gin(parents);

CREATE TABLE IF NOT EXISTS w5.review_window (
    store_id text NOT NULL CHECK(store_id='GOTONOVO-US'), release_id bigint NOT NULL,
    first_day date NOT NULL, end_day date NOT NULL, complete boolean NOT NULL,
    signatures text[] NOT NULL CHECK(array_position(signatures,NULL) IS NULL),
    PRIMARY KEY(store_id,release_id),
    CHECK(end_day-first_day=29),
    FOREIGN KEY(store_id,release_id) REFERENCES w5.publish_manifest
);
REVOKE ALL ON w5.review_group,w5.review_window FROM PUBLIC,ruiyi_web_reader,ruiyi_pc_app;
DO $policy$
DECLARE tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['review_group','review_window'] LOOP
    EXECUTE format('ALTER TABLE w5.%I ENABLE ROW LEVEL SECURITY',tbl);
    EXECUTE format('ALTER TABLE w5.%I FORCE ROW LEVEL SECURITY',tbl);
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename=tbl
                   AND policyname='publisher_read') THEN
      EXECUTE format('CREATE POLICY publisher_read ON w5.%I FOR SELECT TO CURRENT_USER
                      USING (store_id=''GOTONOVO-US'')',tbl);
    END IF;
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename=tbl
                   AND policyname='publisher_append') THEN
      EXECUTE format('CREATE POLICY publisher_append ON w5.%I FOR INSERT TO CURRENT_USER
                      WITH CHECK (store_id=''GOTONOVO-US'')',tbl);
    END IF;
  END LOOP;
END $policy$;

-- Materialize only version references once, never repeat an account-sized array per fact.
CREATE OR REPLACE VIEW w5.review_groups WITH (security_barrier=true) AS
WITH selected AS MATERIALIZED (
   SELECT w.store_id,unnest(w.signatures) AS signature
   FROM w5.review_window w WHERE w.store_id=current_setting('w5.store',true)
     AND w.release_id=nullif(current_setting('w5.release',true),'')::bigint
)
SELECT g.campaign_id,g.group_id,g.parents,g.data
FROM selected r JOIN w5.review_group g USING(store_id,signature)
WHERE w5.asins_allowed(g.store_id,g.parents);

CREATE OR REPLACE VIEW w5.review_ready WITH (security_barrier=true) AS
SELECT first_day,end_day,complete FROM w5.review_window
WHERE store_id=current_setting('w5.store',true)
  AND release_id=nullif(current_setting('w5.release',true),'')::bigint
  AND (w5.full_scope(store_id) OR nullif(current_setting('w5.parents',true),'') IS NOT NULL);
REVOKE ALL ON w5.review_groups,w5.review_ready FROM PUBLIC,ruiyi_pc_app,ruiyi_web_reader;
GRANT SELECT ON w5.review_groups,w5.review_ready TO ruiyi_web_reader;
