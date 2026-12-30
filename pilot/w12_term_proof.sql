-- The owner checks the two account receipts once per immutable advertising day.
-- Raw identifiers are retained for audit only. Reader views expose no batch keys.
CREATE TABLE IF NOT EXISTS w5.term_receipt (
    store_id text NOT NULL, sid bigint NOT NULL, marketplace text NOT NULL CHECK(marketplace='US'),
    pacific_date date NOT NULL, batch_id text NOT NULL,
    keyword_state text NOT NULL, target_state text NOT NULL, keyword_batch text, target_batch text,
    CHECK(keyword_state IN ('captured','empty','missing','conflict','intraday_only','unprojected')),
    CHECK(target_state IN ('captured','empty','missing','conflict','intraday_only','unprojected')),
    CHECK(keyword_state NOT IN ('captured','empty') OR
          (keyword_batch IS NOT NULL AND keyword_batch ~ '^[0-9a-f]{64}$')),
    CHECK(target_state NOT IN ('captured','empty') OR
          (target_batch IS NOT NULL AND target_batch ~ '^[0-9a-f]{64}$')),
    CHECK(keyword_batch IS NULL OR target_batch IS NULL OR keyword_batch<>target_batch),
    PRIMARY KEY(store_id,sid,marketplace,pacific_date,batch_id),
    FOREIGN KEY(store_id,sid,marketplace,pacific_date,batch_id) REFERENCES w5.ad_day_seal
);

-- One segment contains the exact days with an identical member and permission set.
-- A new head can reuse a calendar even if spend, clicks or term counts have changed.
CREATE TABLE IF NOT EXISTS w5.term_membership (
    store_id text NOT NULL, sid bigint NOT NULL, marketplace text NOT NULL CHECK(marketplace='US'),
    calendar_id text NOT NULL CHECK(calendar_id ~ '^[0-9a-f]{64}$'),
    campaign_id text NOT NULL, group_id text NOT NULL, segment integer NOT NULL,
    parents text[] NOT NULL, asins text[] NOT NULL, active_asins text[] NOT NULL, days date[] NOT NULL,
    CHECK(campaign_id ~ '^[1-9][0-9]{0,30}$' AND group_id ~ '^[1-9][0-9]{0,30}$'),
    CHECK(cardinality(parents) BETWEEN 1 AND 4 AND array_position(parents,NULL) IS NULL),
    CHECK(cardinality(asins) BETWEEN 1 AND 28 AND array_position(asins,NULL) IS NULL),
    CHECK(cardinality(active_asins)>0 AND array_position(active_asins,NULL) IS NULL AND active_asins<@asins),
    CHECK(cardinality(days) BETWEEN 1 AND 366 AND array_position(days,NULL) IS NULL),
    PRIMARY KEY(store_id,sid,marketplace,calendar_id,campaign_id,group_id,segment)
);
CREATE TABLE IF NOT EXISTS w5.term_release (
    store_id text NOT NULL, sid bigint NOT NULL, marketplace text NOT NULL CHECK(marketplace='US'),
    release_id bigint NOT NULL, calendar_id text NOT NULL CHECK(calendar_id ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY(store_id,release_id),
    FOREIGN KEY(store_id,release_id) REFERENCES w5.publish_manifest
);
REVOKE ALL ON w5.term_receipt,w5.term_membership,w5.term_release FROM PUBLIC,ruiyi_pc_app,ruiyi_web_reader;
ALTER TABLE w5.term_receipt ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.term_membership ENABLE ROW LEVEL SECURITY;
ALTER TABLE w5.term_release ENABLE ROW LEVEL SECURITY;

-- The explicit pin keeps pre-migration releases from inheriting recovered evidence.
-- Match the same physical W5 head as the approved term and group facts, including hot slots.
CREATE OR REPLACE VIEW w5.term_day_proof WITH (security_barrier=true) AS
    SELECT p.store_id,p.sid,p.marketplace,p.release_id,p.pacific_date,
           t.keyword_state,t.target_state,
           (t.keyword_state IN ('captured','empty') AND t.target_state IN ('captured','empty')) AS complete
      FROM w5.term_release b JOIN w5.publish_day p USING(store_id,sid,marketplace,release_id)
      JOIN w5.term_receipt t USING(store_id,sid,marketplace,pacific_date,batch_id)
     WHERE b.store_id=current_setting('w5.store',true)
       AND b.release_id=nullif(current_setting('w5.release',true),'')::bigint AND p.domain='ads'
       AND (w5.full_scope(b.store_id) OR EXISTS (
           SELECT 1 FROM w5.publish_manifest m JOIN w5.sys_scope_rule r USING(store_id,sid,marketplace,scope_version)
            WHERE m.store_id=b.store_id AND m.release_id=b.release_id AND m.sid=b.sid AND m.marketplace=b.marketplace
              AND r.active AND w5.parent_allowed(r.store_id,r.parent_asin)));
CREATE OR REPLACE VIEW w5.term_group_proof WITH (security_barrier=true) AS
    SELECT b.store_id,b.sid,b.marketplace,b.release_id,d.pacific_date,
           g.campaign_id,g.group_id,g.parents,g.asins,g.active_asins
      FROM w5.term_release b JOIN w5.term_membership g USING(store_id,sid,marketplace,calendar_id)
      CROSS JOIN LATERAL unnest(g.days) AS d(pacific_date)
     WHERE b.store_id=current_setting('w5.store',true)
       AND b.release_id=nullif(current_setting('w5.release',true),'')::bigint
       AND w5.asins_allowed(g.store_id,g.parents);
REVOKE ALL ON w5.term_day_proof,w5.term_group_proof FROM PUBLIC,ruiyi_pc_app,ruiyi_web_reader;
GRANT SELECT ON w5.term_day_proof,w5.term_group_proof TO ruiyi_web_reader;
