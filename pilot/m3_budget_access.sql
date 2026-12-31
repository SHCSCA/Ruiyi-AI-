-- Execute as the installer in one transaction, after the original M1 schema.
-- Never switch a Web session into the administrative policy for store-wide proof rows.
DO $guard$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ruiyi_alert_eval' AND NOT rolcanlogin
                   AND NOT rolsuper AND NOT rolbypassrls) THEN
        RAISE EXCEPTION 'unexpected evidence reader';
    END IF;
END $guard$;

CREATE FUNCTION alerting.m3_budget_pair(public_ids text[], scope_version bigint)
RETURNS TABLE(pid text, prev_at timestamptz, prev_spend numeric, prev_budget numeric,
              curr_at timestamptz, curr_spend numeric, curr_budget numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog SET row_security=on
AS $pair$
    WITH selected AS MATERIALIZED (
      SELECT i.public_id, i.business_day, i.parents, i.body#>>'{scene,campaign_id}' AS cid,
             i.body->'proofs'->> (-2) AS first_ref, i.body->'proofs'->> (-1) AS last_ref
      FROM alerting.incident i
      WHERE i.public_id=ANY(public_ids) AND jsonb_typeof(i.body->'proofs')='array'
        AND i.store_id='GOTONOVO-US' AND i.store_id=current_setting('alerting.store',true)
        AND i.store_id=current_setting('w5.store',true)
        AND current_setting('w5.release',true) ~ '^[1-9][0-9]*$'
        AND session_user='ruiyi_web_reader' AND current_setting('transaction_read_only')='on'
        AND i.category='budget' AND i.admitted AND i.verdict<>'waiting'
        AND i.body->>'rule'='spend' AND i.body#>>'{scene,ad_type}'='SP'
        AND alerting.business(i.category) AND alerting.visible(i.parents)
        AND (current_setting('w5.all_parents',true)='1' OR
             i.parents <@ string_to_array(current_setting('w5.parents',true),','))
    ), links AS MATERIALIZED (
      SELECT public_id,business_day,parents,cid,unnest(ARRAY[first_ref,last_ref]) AS ref
      FROM selected WHERE first_ref<>last_ref
    ), requests AS MATERIALIZED (
      SELECT DISTINCT business_day,ref FROM links
    ), proofs AS MATERIALIZED (
      -- Detoast each referenced document once. Keep its store-wide parent list out of per-campaign rows.
      SELECT p.day,p.source_digest,p.observed_at,p.parents,p.payload->'rows' AS rows_obj
      FROM requests r JOIN alerting.source_proof p
        ON p.day=r.business_day AND p.source_digest=r.ref
      WHERE p.store_id='GOTONOVO-US' AND p.kind='spend' AND p.object_key='SP'
        -- Bound the history scan by indexed days before reading JSON. The exact
        -- (day, digest) join above still decides which receipts belong to a pair.
        AND p.day=ANY(ARRAY(SELECT business_day FROM requests))
        AND p.source_digest=ANY(ARRAY(SELECT ref FROM requests))
        AND p.payload->>'_scope'=scope_version::text
        AND p.source_digest ~ '^[a-f0-9]{64}$' AND p.observed_at<=transaction_timestamp()
        AND (p.observed_at AT TIME ZONE 'America/Los_Angeles')::date=p.day
        AND jsonb_typeof(p.payload->'rows')='object'
    ), matched AS MATERIALIZED (
      SELECT s.public_id,s.parents,p.observed_at,p.rows_obj->s.cid AS val
      FROM links s JOIN proofs p ON s.business_day=p.day AND s.ref=p.source_digest
        AND s.parents <@ p.parents
    ), amounts AS (
      SELECT public_id,observed_at,
             CASE WHEN val->>0 ~ '^[0-9]{1,36}([.][0-9]{1,36})?([eE][+-]?[0-9]{1,2})?$'
                  THEN (val->>0)::numeric END AS spent,
             CASE WHEN val->>3 ~ '^[0-9]{1,36}([.][0-9]{1,36})?([eE][+-]?[0-9]{1,2})?$'
                  THEN (val->>3)::numeric END AS budget
      FROM matched WHERE jsonb_typeof(val)='array' AND val->5=to_jsonb(parents)
    ), pairs AS (
      SELECT public_id,min(observed_at) AS first_at,max(observed_at) AS last_at,
             array_agg(spent ORDER BY observed_at) AS amounts,
             array_agg(budget ORDER BY observed_at) AS limits
      FROM amounts WHERE spent>=0 AND budget>0
      GROUP BY public_id HAVING count(*)=2 AND min(observed_at)<max(observed_at)
    )
    SELECT public_id,first_at,amounts[1],limits[1],last_at,amounts[2],limits[2] FROM pairs
$pair$;
ALTER FUNCTION alerting.m3_budget_pair(text[],bigint) OWNER TO ruiyi_alert_eval;
REVOKE ALL ON FUNCTION alerting.m3_budget_pair(text[],bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION alerting.m3_budget_pair(text[],bigint) TO ruiyi_web_reader;


CREATE FUNCTION alerting.m3_budget_plan(public_ids text[], scope_version bigint)
RETURNS TABLE(pid text, starts date, ends date, confirmed boolean, baseline text,
              valid_from text, valid_to text, intervals jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog SET row_security=on
AS $plan$
    WITH selected AS MATERIALIZED (
      SELECT i.store_id, i.public_id, i.business_day AS d, i.parents,
             i.body#>>'{scene,campaign_id}' AS cid
      FROM alerting.incident i
      WHERE i.public_id=ANY(public_ids)
        AND i.store_id='GOTONOVO-US' AND i.store_id=current_setting('alerting.store',true)
        AND i.store_id=current_setting('w5.store',true)
        AND current_setting('w5.release',true) ~ '^[1-9][0-9]*$'
        AND session_user='ruiyi_web_reader' AND current_setting('transaction_read_only')='on'
        AND i.category='budget' AND i.admitted AND i.verdict<>'waiting'
        AND i.body->>'rule'='spend' AND i.body#>>'{scene,ad_type}'='SP'
        AND alerting.business(i.category) AND alerting.visible(i.parents)
        AND (current_setting('w5.all_parents',true)='1' OR
             i.parents <@ string_to_array(current_setting('w5.parents',true),','))
    ), current_plans AS (
      SELECT DISTINCT ON (plan_key) store_id,plan_key,revision,field,start_date,end_date,created_at
      FROM alerting.plan_revision WHERE store_id='GOTONOVO-US' ORDER BY plan_key,revision DESC
    ), wanted AS (
      SELECT s.*,b.binding,b.plan_key,b.revision,r.start_date,r.end_date
      FROM selected s JOIN alerting.plan_binding b
        ON b.store_id=s.store_id AND b.campaign_id=s.cid AND b.parents=s.parents
      JOIN current_plans r ON r.store_id=b.store_id AND r.plan_key=b.plan_key AND r.revision=b.revision
      WHERE r.field='budget' AND r.start_date<=s.d AND (r.end_date IS NULL OR r.end_date>=s.d)
        AND r.created_at<=transaction_timestamp()
        AND (r.created_at AT TIME ZONE 'America/Los_Angeles')::date<=s.d
    )
    SELECT w.public_id,w.start_date,w.end_date,
      CASE WHEN live.payload IS NULL THEN w.plan_key LIKE 'activity-%'
          AND w.binding @> '{"manual":true,"confirmed":true}'::jsonb
          AND w.binding->>'campaign_id'=w.cid AND w.binding->'parents'=to_jsonb(w.parents)
          AND coalesce(head.data->>'template','')=''
        ELSE live.payload->>'plan_key'=w.plan_key AND live.parents=w.parents
      END AS confirmed,
      coalesce(live.payload,w.binding)->>'baseline',live.payload->>'valid_from',live.payload->>'valid_to',
      parts.intervals
    FROM wanted w
    LEFT JOIN LATERAL (
      SELECT p.payload->'heads'->w.cid AS data FROM alerting.source_proof p
      WHERE p.store_id=w.store_id AND p.kind='directory' AND p.object_key='ads' AND p.day=w.d
        AND p.payload->>'_scope'=scope_version::text AND p.observed_at<=transaction_timestamp()
      ORDER BY p.observed_at DESC,p.source_digest DESC LIMIT 1
    ) head ON true
    LEFT JOIN LATERAL (
      SELECT p.payload->'proofs' AS refs FROM alerting.source_proof p
      WHERE p.store_id=w.store_id AND p.kind='binding_set' AND p.object_key='active' AND p.day=w.d
        AND p.payload->>'_scope'=scope_version::text AND p.observed_at<=transaction_timestamp()
      ORDER BY p.observed_at DESC,p.source_digest DESC LIMIT 1
    ) active ON true
    LEFT JOIN LATERAL (
      SELECT p.payload,p.parents FROM alerting.source_proof p
      WHERE p.store_id=w.store_id AND p.kind='binding' AND p.object_key=w.cid AND p.day=w.d
        AND p.payload->>'field'='budget' AND p.payload->>'_scope'=scope_version::text
        AND p.observed_at<=transaction_timestamp() AND (active.refs IS NULL OR active.refs ? p.source_digest)
      ORDER BY p.observed_at DESC,p.source_digest DESC LIMIT 1
    ) live ON true
    JOIN LATERAL (
      SELECT jsonb_agg(jsonb_build_object('mask',x.mask,'date',x.exception_date,'start',x.start_min,
               'end',x.end_min,'action',x.action,'value',x.value::text) ORDER BY x.ordinal) AS intervals
      FROM alerting.plan_interval x
      WHERE x.store_id=w.store_id AND x.plan_key=w.plan_key AND x.revision=w.revision
    ) parts ON parts.intervals IS NOT NULL
    WHERE head.data->'parents'=to_jsonb(w.parents) AND head.data->>'ad_type'='SP'
      AND (live.parents IS NULL OR live.parents=w.parents)
$plan$;
ALTER FUNCTION alerting.m3_budget_plan(text[],bigint) OWNER TO ruiyi_alert_eval;
REVOKE ALL ON FUNCTION alerting.m3_budget_plan(text[],bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION alerting.m3_budget_plan(text[],bigint) TO ruiyi_web_reader;
