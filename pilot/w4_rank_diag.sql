-- Apply as the W4 schema owner. No plaintext ASIN, term, supplier message or raw request.
CREATE TABLE IF NOT EXISTS w4.xiyou_daily_diag (
 store_id text NOT NULL CHECK (store_id='GOTONOVO-US'),
 marketplace text NOT NULL CHECK (marketplace='US'),
 slot timestamptz NOT NULL,
 ordinal integer NOT NULL CHECK (ordinal>=0),
 operation text NOT NULL DEFAULT 'rank' CHECK (operation='rank'),
 report_day date NOT NULL,
 combo bytea NOT NULL CHECK (octet_length(combo)=32),
 parser_version smallint NOT NULL CHECK (parser_version>0),
 period_match boolean NOT NULL,
 total bigint CHECK (total>=0),
 page_len integer CHECK (page_len>=0),
 truncated boolean,
 exact_match boolean NOT NULL,
 rank_count integer NOT NULL CHECK (rank_count>=0),
 naive_count integer NOT NULL CHECK (naive_count BETWEEN 0 AND rank_count),
 offset_hits integer NOT NULL CHECK (offset_hits BETWEEN 0 AND rank_count-naive_count),
 pacific_hits integer NOT NULL CHECK (pacific_hits BETWEEN 0 AND rank_count-naive_count),
 offset_only integer NOT NULL CHECK (offset_only BETWEEN 0 AND offset_hits),
 pacific_only integer NOT NULL CHECK (pacific_only BETWEEN 0 AND pacific_hits),
 page_pairs integer NOT NULL CHECK (page_pairs BETWEEN 0 AND rank_count),
 offset_pairs integer NOT NULL CHECK (offset_pairs BETWEEN 0 AND least(page_pairs,offset_hits)),
 pacific_pairs integer NOT NULL CHECK (pacific_pairs BETWEEN 0 AND least(page_pairs,pacific_hits)),
 invalid_times integer NOT NULL CHECK (invalid_times BETWEEN 0 AND rank_count-naive_count),
 reason text NOT NULL CHECK (reason IN ('period_mismatch','invalid_response','empty_page',
   'truncated_missing','missing_word','duplicate_word','invalid_ranks','empty_ranks',
   'invalid_time','no_offset','pacific_only','outside_day','no_page_pair','observed')),
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 CHECK (offset_hits-offset_only=pacific_hits-pacific_only),
 CHECK (truncated IS NOT DISTINCT FROM (total>page_len)),
 CHECK (exact_match OR rank_count=0),
 PRIMARY KEY (store_id,marketplace,slot,ordinal,combo),
 FOREIGN KEY (store_id,marketplace,slot,operation,ordinal)
     REFERENCES w4.xiyou_cost(store_id,marketplace,slot,operation,ordinal)
);
REVOKE ALL ON w4.xiyou_daily_diag FROM PUBLIC,ruiyi_pc_app,ruiyi_web_reader;
ALTER TABLE w4.xiyou_daily_diag ENABLE ROW LEVEL SECURITY;
ALTER TABLE w4.xiyou_daily_diag FORCE ROW LEVEL SECURITY;
GRANT INSERT ON w4.xiyou_daily_diag TO ruiyi_pc_app;

-- A statement bypassing the normal writer must respect the same serialized size gate.
-- The reserve covers index splits, heap and visibility-map growth for five observations.
CREATE OR REPLACE FUNCTION w4.limit_daily_diag() RETURNS trigger
 LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $limit$
BEGIN
 IF NOT pg_try_advisory_xact_lock(hashtextextended('w4:rank_diag',0))
    OR pg_total_relation_size(TG_RELID)>=4194304-131072 THEN
   RETURN NULL;
 END IF;
 RETURN NEW;
END
$limit$;
REVOKE ALL ON FUNCTION w4.limit_daily_diag() FROM PUBLIC;
DO $ddl$
BEGIN
 IF NOT EXISTS (SELECT FROM pg_trigger WHERE tgrelid='w4.xiyou_daily_diag'::regclass
                AND tgname='rank_diag_limit') THEN
   CREATE TRIGGER rank_diag_limit BEFORE INSERT ON w4.xiyou_daily_diag
       FOR EACH ROW EXECUTE FUNCTION w4.limit_daily_diag();
 END IF;
 IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w4' AND tablename='xiyou_daily_diag'
                AND policyname='diag_owner_read') THEN
   CREATE POLICY diag_owner_read ON w4.xiyou_daily_diag FOR SELECT TO CURRENT_USER
       USING (store_id='GOTONOVO-US' AND marketplace='US');
 END IF;
 IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w4' AND tablename='xiyou_daily_diag'
                AND policyname='diag_history_append') THEN
   CREATE POLICY diag_history_append ON w4.xiyou_daily_diag FOR INSERT TO ruiyi_pc_app
   WITH CHECK (
       current_user='ruiyi_pc_app' AND session_user=current_user
       AND current_setting('application_name')='ruiyi-ads-history'
       AND store_id=current_setting('w4.store',true) AND marketplace='US'
       AND EXISTS (
         SELECT FROM w4.xiyou_keyword_rank_cache c
         WHERE c.store_id=xiyou_daily_diag.store_id AND c.marketplace=xiyou_daily_diag.marketplace
           AND c.slot=xiyou_daily_diag.slot AND c.report_day=xiyou_daily_diag.report_day
           AND c.child_asin=current_setting('w4.selected_child',true))
       AND NOT EXISTS (
         SELECT FROM w4.xiyou_rank_backfill b
         WHERE b.store_id=xiyou_daily_diag.store_id AND b.marketplace=xiyou_daily_diag.marketplace
           AND b.slot=xiyou_daily_diag.slot AND b.ordinal=xiyou_daily_diag.ordinal)
   );
 END IF;
END
$ddl$;
