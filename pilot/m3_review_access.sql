-- W5 publisher only. No raw report identifiers are available through either Web view.
CREATE TABLE IF NOT EXISTS w5.review_day (
    store_id text NOT NULL CHECK (store_id='GOTONOVO-US'),
    sid bigint NOT NULL,
    marketplace text NOT NULL CHECK (marketplace='US'),
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    complete boolean NOT NULL,
    rechecked boolean NOT NULL CHECK (NOT rechecked OR complete),
    PRIMARY KEY (store_id,sid,marketplace,pacific_date,batch_id),
    FOREIGN KEY (store_id,sid,marketplace,pacific_date,batch_id) REFERENCES w5.term_receipt
);

CREATE TABLE IF NOT EXISTS w5.review_negative (
    store_id text NOT NULL CHECK (store_id='GOTONOVO-US'),
    sid bigint NOT NULL,
    marketplace text NOT NULL CHECK (marketplace='US'),
    pacific_date date NOT NULL,
    batch_id text NOT NULL,
    campaign_id text NOT NULL,
    group_id text NOT NULL,
    parents text[] NOT NULL CHECK (cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
    complete boolean NOT NULL,
    observed_at timestamptz,
    CHECK (complete=(observed_at IS NOT NULL)),
    CHECK ((observed_at AT TIME ZONE 'America/Los_Angeles')::date=pacific_date),
    PRIMARY KEY (store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id),
    FOREIGN KEY (store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id)
       REFERENCES w5.dm_ad_group_daily(store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id)
);

REVOKE ALL ON w5.review_day,w5.review_negative FROM PUBLIC,ruiyi_pc_app,ruiyi_web_reader;
DO $review$
DECLARE n text;
BEGIN
  FOREACH n IN ARRAY ARRAY['review_day','review_negative'] LOOP
    IF NOT EXISTS (SELECT FROM pg_class c WHERE c.relnamespace='w5'::regnamespace
             AND c.relname=n AND c.relowner=current_user::regrole AND c.relkind='r') THEN
      RAISE EXCEPTION 'unexpected review relation';
    END IF;
    EXECUTE format('ALTER TABLE w5.%I ENABLE ROW LEVEL SECURITY',n);
    EXECUTE format('ALTER TABLE w5.%I FORCE ROW LEVEL SECURITY',n);
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename=n
                   AND policyname='review_owner') THEN
      EXECUTE format('CREATE POLICY review_owner ON w5.%I FOR SELECT TO CURRENT_USER
        USING (store_id=''GOTONOVO-US'' AND marketplace=''US'')',n);
    END IF;
    IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w5' AND tablename=n
                   AND policyname='review_append') THEN
      EXECUTE format('CREATE POLICY review_append ON w5.%I FOR INSERT TO CURRENT_USER
        WITH CHECK (store_id=''GOTONOVO-US'' AND marketplace=''US'')',n);
    END IF;
  END LOOP;
END $review$;

-- W12 already applies the authenticated store, physical release and family scope.
-- Missing S2.1 observations remain incomplete, even on a pre-upgrade calendar.
CREATE OR REPLACE VIEW w5.review_day_proof WITH (security_barrier=true) AS
 SELECT d.store_id,d.sid,d.marketplace,d.release_id,d.pacific_date,
        (d.complete AND coalesce(r.complete,false)) AS complete,
        (d.complete AND coalesce(r.complete AND r.rechecked,false)
           AND d.pacific_date<=m.closed_through-7) AS rechecked
   FROM w5.term_day_proof d JOIN w5.publish_manifest m USING(store_id,sid,marketplace,release_id)
   JOIN w5.publish_day p USING(store_id,sid,marketplace,release_id,pacific_date)
   LEFT JOIN w5.review_day r ON (r.store_id,r.sid,r.marketplace,r.pacific_date,r.batch_id)=
        (p.store_id,p.sid,p.marketplace,p.pacific_date,p.batch_id)
  WHERE m.head AND p.domain='ads' AND d.pacific_date BETWEEN m.closed_through-29 AND m.closed_through;

CREATE OR REPLACE VIEW w5.review_negative_proof WITH (security_barrier=true) AS
 SELECT p.store_id,p.sid,p.marketplace,p.release_id,p.pacific_date,
        r.campaign_id,r.group_id,r.parents,r.complete,r.observed_at
   FROM w5.publish_manifest m JOIN w5.publish_day p USING(store_id,sid,marketplace,release_id)
   JOIN w5.review_negative r USING(store_id,sid,marketplace,pacific_date,batch_id)
   JOIN w5.term_release b USING(store_id,sid,marketplace,release_id)
  WHERE m.head AND p.domain='ads' AND p.pacific_date=m.last_day
    AND p.release_id=nullif(current_setting('w5.release',true),'')::bigint
    AND w5.asins_allowed(r.store_id,r.parents)
    AND (r.observed_at IS NULL OR r.observed_at<=m.ad_cutoff)
    AND EXISTS (SELECT FROM w5.term_membership t
          WHERE (t.store_id,t.sid,t.marketplace,t.calendar_id,t.campaign_id,t.group_id)=
                (b.store_id,b.sid,b.marketplace,b.calendar_id,r.campaign_id,r.group_id)
            AND p.pacific_date=ANY(t.days) AND w5.asins_allowed(t.store_id,t.parents));

REVOKE ALL ON w5.review_day_proof,w5.review_negative_proof FROM PUBLIC,ruiyi_pc_app,ruiyi_web_reader;
GRANT SELECT ON w5.review_day_proof,w5.review_negative_proof TO ruiyi_web_reader;
