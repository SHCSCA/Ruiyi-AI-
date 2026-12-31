-- Only the requested SP configuration values, never the multi-product proof.
-- Run once as the installation administrator. W19 does not depend on this function.
DO $guard$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ruiyi_alert_eval' AND NOT rolcanlogin
                 AND NOT rolsuper AND NOT rolbypassrls) THEN
    RAISE EXCEPTION 'unsafe observation reader';
  END IF;
END $guard$;
CREATE FUNCTION alerting.m3_slot_values(cids text[], first_day date, last_day date)
RETURNS TABLE(cid text, day date, observed_at timestamptz, budget text, state text, parents text[])
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog SET row_security=on AS $slot$
 WITH selected AS MATERIALIZED (
   SELECT DISTINCT v AS id FROM unnest(cids) AS k(v)
   WHERE cardinality(cids) BETWEEN 1 AND 100 AND last_day-first_day BETWEEN 0 AND 365
     AND v ~ '^[1-9][0-9]{0,30}$' AND session_user='ruiyi_web_reader'
     AND current_setting('transaction_read_only')='on'
     AND current_setting('w5.store',true)='GOTONOVO-US'
     AND current_setting('alerting.store',true)='GOTONOVO-US'
     AND current_setting('w5.release',true) ~ '^[1-9][0-9]*$'
     AND current_setting('w5.release',true)=current_setting('w5.m3_release',true)
     AND current_setting('w5.m3_ads',true)='1'
 ), candidates AS MATERIALIZED (
   SELECT ids.id,p.day,p.parents AS owners,p.observed_at AS batch_at,item.value AS v
     FROM alerting.source_proof p
     CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(p.payload->'rows')='object'
                                      THEN p.payload->'rows' ELSE '{}'::jsonb END) AS item
     JOIN selected ids ON ids.id=item.key
    WHERE p.store_id='GOTONOVO-US' AND p.kind='slot' AND p.object_key='SP'
      AND p.day BETWEEN first_day AND last_day AND p.observed_at<=transaction_timestamp()
      AND (p.observed_at AT TIME ZONE 'America/Los_Angeles')::date=p.day
      AND p.source_digest ~ '^[a-f0-9]{64}$'
      AND p.observed_at<=nullif(current_setting('w5.m3_cutoff',true),'')::timestamptz
      AND p.payload->>'_scope'=current_setting('w5.m3_scope',true)
 ), measured AS (
   SELECT x.*, ARRAY(SELECT jsonb_array_elements_text(
             CASE WHEN jsonb_typeof(x.v->3)='array' THEN x.v->3 ELSE '[]'::jsonb END)) AS pp,
          CASE WHEN jsonb_array_length(CASE WHEN jsonb_typeof(x.v)='array' THEN x.v ELSE '[]'::jsonb END)=4 THEN x.batch_at
               WHEN x.v->>4 ~ '(Z|[+-][0-9]{2}:[0-9]{2})$' AND
                    pg_input_is_valid(x.v->>4,'timestamptz') THEN (x.v->>4)::timestamptz END AS seen
     FROM candidates x
 )
 SELECT m.id,m.day,m.seen,
        CASE WHEN m.v->>0 ~ '^[0-9]{1,16}([.][0-9]{1,16})?$' THEN m.v->>0 END,m.v->>1,m.pp
   FROM measured m
  WHERE m.v->>1 IN ('ENABLED','PAUSED','ARCHIVED')
    AND m.seen<=m.batch_at AND (m.seen AT TIME ZONE 'America/Los_Angeles')::date=m.day
    AND alerting.visible(m.pp) AND m.pp<@m.owners
    AND (current_setting('w5.all_parents',true)='1'
         OR m.pp<@string_to_array(current_setting('w5.parents',true),','))
$slot$;
REVOKE ALL ON FUNCTION alerting.m3_slot_values(text[],date,date) FROM PUBLIC;
ALTER FUNCTION alerting.m3_slot_values(text[],date,date) OWNER TO ruiyi_alert_eval;
GRANT EXECUTE ON FUNCTION alerting.m3_slot_values(text[],date,date) TO ruiyi_web_reader;
