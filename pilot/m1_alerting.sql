-- Applied once by the release owner, never during Web startup. Keep this schema on rollback.
-- No membership in a legacy role or permission registry is added by this script.
CREATE SCHEMA IF NOT EXISTS alerting;
REVOKE ALL ON SCHEMA alerting FROM PUBLIC;
DO $roles$
DECLARE r text;
BEGIN
 FOREACH r IN ARRAY ARRAY['ruiyi_alert_project','ruiyi_alert_eval','ruiyi_alert_sender'] LOOP
   IF NOT EXISTS(SELECT FROM pg_roles WHERE rolname=r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOBYPASSRLS',r);
   END IF;
   IF EXISTS(SELECT FROM pg_roles WHERE rolname=r AND (rolsuper OR rolbypassrls)) THEN
      RAISE EXCEPTION 'unsafe alert role';
   END IF;
 END LOOP;
END $roles$;
GRANT USAGE ON SCHEMA alerting TO ruiyi_alert_project,ruiyi_alert_eval,ruiyi_web_reader,ruiyi_pc_app;
-- M1 sender intentionally has no grants or delivery queue.
CREATE TABLE IF NOT EXISTS alerting.role_capability(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',role_code text NOT NULL,
 capability text NOT NULL CHECK(capability IN ('alerts:read','alerts:handle','alerts:admin')),
 enabled boolean NOT NULL, revision bigint NOT NULL CHECK(revision>0),
 PRIMARY KEY(store_id,role_code,capability),
 CHECK(capability<>'alerts:admin' OR NOT enabled OR role_code='admin')
);
CREATE TABLE IF NOT EXISTS alerting.user_pref(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US', actor text NOT NULL,
 revision bigint NOT NULL, prefs jsonb NOT NULL, PRIMARY KEY(store_id,actor)
);
CREATE TABLE IF NOT EXISTS alerting.rule_revision(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US', revision bigint NOT NULL,
 parent_asin text NOT NULL DEFAULT '', config jsonb NOT NULL,
 actor text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(store_id,revision,parent_asin)
);
CREATE TABLE IF NOT EXISTS alerting.source_proof(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',kind text NOT NULL,object_key text NOT NULL,
 day date NOT NULL,observed_at timestamptz NOT NULL,parents text[] NOT NULL,
 source_digest text NOT NULL,payload jsonb NOT NULL,
 PRIMARY KEY(store_id,kind,object_key,day,source_digest)
);
CREATE INDEX IF NOT EXISTS m1_proof_days ON alerting.source_proof(store_id,kind,day,observed_at DESC);
CREATE TABLE IF NOT EXISTS alerting.eval_cursor(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',kind text NOT NULL,position text NOT NULL,
 checked_at timestamptz NOT NULL,PRIMARY KEY(store_id,kind)
);
CREATE TABLE IF NOT EXISTS alerting.plan_revision(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',plan_key text NOT NULL,revision bigint NOT NULL,
 name text NOT NULL,field text NOT NULL CHECK(field IN ('budget','state','bid')),
 start_date date NOT NULL,end_date date,actor text NOT NULL,created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(store_id,plan_key,revision), CHECK(end_date IS NULL OR start_date<=end_date)
);
CREATE TABLE IF NOT EXISTS alerting.plan_interval(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',plan_key text NOT NULL,revision bigint NOT NULL,
 ordinal integer NOT NULL, mask smallint NOT NULL,exception_date date, start_min smallint NOT NULL,
 end_min smallint NOT NULL,action text NOT NULL,value numeric,cap numeric,
 PRIMARY KEY(store_id,plan_key,revision,ordinal),
 FOREIGN KEY(store_id,plan_key,revision) REFERENCES alerting.plan_revision,
 CHECK((mask BETWEEN 1 AND 127 AND exception_date IS NULL) OR (mask=0 AND exception_date IS NOT NULL)),
 CHECK(start_min>=0 AND start_min<end_min AND end_min<=1440),
 CHECK(action IN ('fixed','enable','pause','percent','base'))
);
CREATE TABLE IF NOT EXISTS alerting.plan_binding(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',plan_key text NOT NULL,revision bigint NOT NULL,
 campaign_id text NOT NULL,parents text[] NOT NULL CHECK(cardinality(parents)>0),
 observed_day date NOT NULL,proof text NOT NULL,binding jsonb NOT NULL,
 PRIMARY KEY(store_id,plan_key,revision,campaign_id,observed_day),
 FOREIGN KEY(store_id,plan_key,revision) REFERENCES alerting.plan_revision
);
CREATE TABLE IF NOT EXISTS alerting.plan_check(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',plan_key text NOT NULL,revision bigint NOT NULL,
 campaign_id text NOT NULL,at_utc timestamptz NOT NULL,field text NOT NULL,
 verdict text NOT NULL,reason text NOT NULL,proofs text[],parents text[] NOT NULL,
 PRIMARY KEY(store_id,plan_key,revision,campaign_id,at_utc,field)
);
CREATE TABLE IF NOT EXISTS alerting.incident(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',public_id text NOT NULL,
 subject text NOT NULL,series_key text NOT NULL,admitted boolean NOT NULL DEFAULT false,
 category text NOT NULL CHECK(category IN
   ('budget','efficiency','impression','schedule','term','rank')),
 parents text[] NOT NULL CHECK(cardinality(parents)>0 AND array_position(parents,NULL) IS NULL),
 verdict text NOT NULL,workflow text NOT NULL DEFAULT 'pending'
  CHECK(workflow IN ('pending','followup','snoozed','resolved','revoked')),
 severity text NOT NULL CHECK(severity IN ('P0','P1','OPP')),
 business_day date NOT NULL,updated_at timestamptz NOT NULL,revision bigint NOT NULL DEFAULT 1,
 followup_at timestamptz,snooze_until timestamptz,actor text,body jsonb NOT NULL,
 PRIMARY KEY(store_id,public_id),UNIQUE(store_id,subject),
 CHECK ((workflow='snoozed')=(snooze_until IS NOT NULL)),
 CHECK ((workflow='followup')=(followup_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS m1_queue ON alerting.incident(store_id,workflow,severity,updated_at DESC,public_id);
CREATE INDEX IF NOT EXISTS m1_series ON alerting.incident(store_id,series_key,business_day DESC);
CREATE INDEX IF NOT EXISTS m1_visible ON alerting.incident USING gin(parents);
CREATE INDEX IF NOT EXISTS m1_group ON alerting.incident(store_id,(body->>'group_key'))
 WHERE body ? 'group_key';
CREATE TABLE IF NOT EXISTS alerting.incident_event(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US', public_id text NOT NULL,revision bigint NOT NULL,
 parents text[] NOT NULL,category text NOT NULL,day date NOT NULL,
 created_at timestamptz NOT NULL,actor text,action text NOT NULL,data jsonb NOT NULL,
 PRIMARY KEY(store_id,public_id,revision),
 FOREIGN KEY(store_id,public_id) REFERENCES alerting.incident
);
CREATE INDEX IF NOT EXISTS m1_trace ON alerting.incident_event(store_id,public_id,day,revision DESC);
CREATE TABLE IF NOT EXISTS alerting.action_receipt(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',actor text NOT NULL,request_id uuid NOT NULL,
 parents text[] NOT NULL,request jsonb NOT NULL,changes jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),PRIMARY KEY(store_id,actor,request_id)
);
CREATE TABLE IF NOT EXISTS alerting.change_log(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',actor text NOT NULL,subject text NOT NULL,
 revision bigint NOT NULL,data jsonb NOT NULL,created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 PRIMARY KEY(store_id,subject,revision)
);
-- This setting is transaction-local and derived exclusively from the authenticated W3 access object.
CREATE OR REPLACE FUNCTION alerting.visible(p text[]) RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE SET search_path=pg_catalog AS $$
 SELECT cardinality(p)>0 AND array_position(p,NULL) IS NULL AND
 p <@ string_to_array(current_setting('alerting.parents',true),',')
$$;
CREATE OR REPLACE FUNCTION alerting.business(c text) RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE SET search_path=pg_catalog AS $$
 SELECT c=ANY(string_to_array(current_setting('alerting.categories',true),','))
$$;
-- Never truncate/reset capability or audit history when applying again.
DO $policies$
DECLARE n text; gate text; own text; who text;
BEGIN
 FOREACH n IN ARRAY ARRAY['role_capability','user_pref','rule_revision','source_proof','eval_cursor',
  'plan_revision','plan_interval','plan_binding','plan_check','incident','incident_event','action_receipt','change_log']
 LOOP
   EXECUTE format('REVOKE ALL ON TABLE alerting.%I FROM PUBLIC',n);
   EXECUTE format('ALTER TABLE alerting.%I ENABLE ROW LEVEL SECURITY',n);
   EXECUTE format('ALTER TABLE alerting.%I FORCE ROW LEVEL SECURITY',n);
   gate:='store_id=''GOTONOVO-US'' AND store_id=current_setting(''alerting.store'',true)';
   own:=CASE
      WHEN n='role_capability' THEN '(role_code=current_setting(''alerting.role'',true) OR current_setting(''alerting.manage'',true)=''1'')'
      WHEN n='user_pref' THEN 'actor=current_setting(''alerting.actor'',true)'
      WHEN n='action_receipt' THEN 'actor=current_setting(''alerting.actor'',true) AND alerting.visible(parents)'
      WHEN n IN ('incident','incident_event') THEN 'alerting.visible(parents) AND alerting.business(category)'
      ELSE 'current_setting(''alerting.admin'',true)=''1''' END;
   IF NOT EXISTS(SELECT FROM pg_policies WHERE schemaname='alerting' AND tablename=n AND policyname='m1_read') THEN
     EXECUTE format('CREATE POLICY m1_read ON alerting.%I FOR SELECT TO ruiyi_web_reader,ruiyi_pc_app USING (%s AND %s)',n,gate,own);
     IF n='role_capability' THEN own:='current_setting(''alerting.manage'',true)=''1'''; END IF;
     IF n IN ('incident','incident_event','action_receipt') THEN
       own:=own||' AND current_setting(''alerting.handle'',true)=''1''';
     END IF;
     EXECUTE format('CREATE POLICY m1_write ON alerting.%I FOR INSERT TO ruiyi_pc_app WITH CHECK (%s AND %s)',n,gate,own);
     EXECUTE format('CREATE POLICY m1_update ON alerting.%I FOR UPDATE TO ruiyi_pc_app USING (%s AND %s) WITH CHECK (%s AND %s)',
                    n,gate,own,gate,own);
     who:=CASE WHEN n IN ('source_proof','eval_cursor') THEN 'ruiyi_alert_project,ruiyi_alert_eval'
               ELSE 'ruiyi_alert_eval' END;
     EXECUTE format('CREATE POLICY m1_internal ON alerting.%I TO %s USING (%s) WITH CHECK (%s)',n,who,gate,gate);
   END IF;
 END LOOP;
END $policies$;
GRANT SELECT ON ALL TABLES IN SCHEMA alerting TO ruiyi_web_reader,ruiyi_pc_app;
GRANT INSERT ON alerting.role_capability,alerting.incident_event,alerting.user_pref,alerting.action_receipt,
  alerting.plan_revision,alerting.plan_interval,alerting.plan_binding,alerting.rule_revision,alerting.change_log TO ruiyi_pc_app;
GRANT UPDATE(enabled,revision) ON alerting.role_capability TO ruiyi_pc_app;
GRANT UPDATE(prefs,revision) ON alerting.user_pref TO ruiyi_pc_app;
GRANT UPDATE(workflow,followup_at,snooze_until,actor,updated_at,revision) ON alerting.incident TO ruiyi_pc_app;
GRANT SELECT,INSERT ON alerting.source_proof TO ruiyi_alert_project;
GRANT SELECT,INSERT,UPDATE ON alerting.eval_cursor TO ruiyi_alert_project,ruiyi_alert_eval;
GRANT SELECT ON alerting.rule_revision,alerting.plan_revision,alerting.plan_interval,alerting.plan_binding,
  alerting.source_proof TO ruiyi_alert_eval;
GRANT SELECT,INSERT,UPDATE ON alerting.plan_check,alerting.incident TO ruiyi_alert_eval;
GRANT SELECT,INSERT ON alerting.incident_event TO ruiyi_alert_eval;
