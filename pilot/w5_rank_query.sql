-- Immutable, version-bound provenance. The selected positive and latest query may differ.
-- Install with the W5 publishing owner. No new permissions on source or legacy tables.
CREATE TABLE IF NOT EXISTS w5.keyword_rank_query (
    store_id text NOT NULL CHECK (store_id='GOTONOVO-US'),
    sid bigint NOT NULL,
    marketplace text NOT NULL CHECK (marketplace='US'),
    parent_asin text NOT NULL,
    child_asin text NOT NULL,
    keyword text NOT NULL,
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    query_at timestamptz,
    query_ref bytea,
    origin text NOT NULL CHECK (origin IN ('rolling','repair','daily','trend','legacy','retained')),
    source_ref bytea NOT NULL CHECK (octet_length(source_ref)=32),
    CHECK ((query_at IS NULL)=(query_ref IS NULL) AND (query_ref IS NULL OR octet_length(query_ref)=32)),
    PRIMARY KEY(store_id,child_asin,keyword,pacific_date,batch_id),
    FOREIGN KEY(store_id,child_asin,keyword,pacific_date,batch_id)
        REFERENCES w5.keyword_rank(store_id,child_asin,keyword,pacific_date,batch_id)
);
ALTER TABLE w5.keyword_rank_query ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.keyword_rank_query FORCE ROW LEVEL SECURITY;
REVOKE ALL ON w5.keyword_rank_query FROM PUBLIC,ruiyi_pc_app,ruiyi_web_reader;
DO $rank_query$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='keyword_rank_query'
                  AND policyname='query_project') THEN
    CREATE POLICY query_project ON w5.keyword_rank_query FOR INSERT TO CURRENT_USER
        WITH CHECK (store_id='GOTONOVO-US' AND marketplace='US');
  END IF;
  IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='keyword_rank_query'
                  AND policyname='query_owner') THEN
    CREATE POLICY query_owner ON w5.keyword_rank_query FOR SELECT TO CURRENT_USER
        USING (store_id='GOTONOVO-US' AND marketplace='US');
  END IF;
  IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename='keyword_rank_query'
                  AND policyname='query_visible') THEN
    CREATE POLICY query_visible ON w5.keyword_rank_query FOR SELECT TO ruiyi_web_reader
        USING (w5.parent_allowed(store_id,parent_asin)
          AND child_asin=current_setting('w5.selected_child',true)
          AND EXISTS (SELECT FROM w5.publish_day p
              WHERE p.store_id=keyword_rank_query.store_id AND p.sid=keyword_rank_query.sid
                AND p.marketplace=keyword_rank_query.marketplace AND p.domain='xiyou'
                AND p.pacific_date=keyword_rank_query.pacific_date AND p.batch_id=keyword_rank_query.batch_id
                AND p.release_id=nullif(current_setting('w5.release',true),'')::bigint));
  END IF;
END $rank_query$;
GRANT SELECT ON w5.keyword_rank_query TO ruiyi_web_reader;
