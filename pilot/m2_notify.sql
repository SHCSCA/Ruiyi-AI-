-- W19 additive migration, run once by the existing owner inside the deployment transaction.
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
CREATE TABLE alerting.notify_channel(
 store_id text PRIMARY KEY CHECK(store_id='GOTONOVO-US'),
 mode text NOT NULL DEFAULT 'OFF' CHECK(mode IN ('OFF','SELF','TEAM_DM','GROUP')),
 epoch bigint NOT NULL DEFAULT 1 CHECK(epoch>0), revision bigint NOT NULL DEFAULT 1 CHECK(revision>0),
 enabled_at timestamptz, quiet_start time NOT NULL DEFAULT '22:00', quiet_end time NOT NULL DEFAULT '08:00',
 daily_limit smallint NOT NULL DEFAULT 10 CHECK(daily_limit BETWEEN 1 AND 10),
 brief_time time NOT NULL DEFAULT '08:30' CHECK(brief_time='08:30'), brief_enabled boolean NOT NULL DEFAULT true,
 send_empty boolean NOT NULL DEFAULT false,p0_enabled boolean NOT NULL DEFAULT true,
 detail text NOT NULL DEFAULT 'summary' CHECK(detail IN ('summary','minimal')),
 host_mode text NOT NULL DEFAULT 'OFF' CHECK(host_mode IN ('OFF','SELF','TEAM_DM','GROUP')),
 host_ready boolean NOT NULL DEFAULT false,heartbeat timestamptz,host_version text NOT NULL DEFAULT '',
 self_actor text NOT NULL DEFAULT '',host_targets jsonb NOT NULL DEFAULT '{}',
 capacity_state smallint NOT NULL DEFAULT 0 CHECK(capacity_state BETWEEN 0 AND 2),
 CHECK((mode='OFF')=(enabled_at IS NULL)),CHECK(quiet_start<>quiet_end),
 CHECK(jsonb_typeof(host_targets)='object')
);
INSERT INTO alerting.notify_channel(store_id) VALUES('GOTONOVO-US');
CREATE TABLE alerting.notify_route(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US' REFERENCES alerting.notify_channel,
 epoch bigint NOT NULL, target text NOT NULL CHECK(target ~ '^[a-f0-9]{64}$'),
 kind text NOT NULL CHECK(kind IN ('SELF','TEAM_DM','GROUP')),
 actors text[] NOT NULL CHECK(cardinality(actors)>0 AND array_position(actors,NULL) IS NULL),
 label text NOT NULL CHECK(length(label) BETWEEN 1 AND 48),
 parents text[] NOT NULL DEFAULT '{}' CHECK(array_position(parents,NULL) IS NULL),
 enabled boolean NOT NULL,PRIMARY KEY(store_id,epoch,target),
 CHECK(kind='GROUP' OR cardinality(actors)=1)
);
CREATE TABLE alerting.notify_job(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US' REFERENCES alerting.notify_channel,
 id uuid NOT NULL DEFAULT gen_random_uuid(),epoch bigint NOT NULL,target text NOT NULL,
 kind text NOT NULL CHECK(kind IN ('p0','brief','test','digest')),
 public_id text CHECK(public_id ~ '^[a-f0-9]{32}$'),first_rev bigint,series text,
 dedupe text NOT NULL CHECK(length(dedupe)<=120), parent_job_id uuid,
 status text NOT NULL CHECK(status IN ('queued','deferred','leased','dispatching','retry_wait',
       'unknown','accepted','cancelled','failed','suppressed','confirmed','bundled')),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),next_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL,leased_until timestamptz,lease uuid,
 attempt smallint NOT NULL DEFAULT 0 CHECK(attempt BETWEEN 0 AND 3),
 reason text NOT NULL DEFAULT 'queued' CHECK(reason ~ '^[a-z_]{1,48}$'),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),business_day date NOT NULL,
 PRIMARY KEY(store_id,id),UNIQUE(store_id,epoch,target,kind,dedupe),
 FOREIGN KEY(store_id,epoch,target) REFERENCES alerting.notify_route,
 FOREIGN KEY(store_id,parent_job_id) REFERENCES alerting.notify_job(store_id,id),
 CHECK((kind='p0')=(public_id IS NOT NULL AND first_rev IS NOT NULL AND series IS NOT NULL)),
 CHECK((status IN ('leased','dispatching'))=(lease IS NOT NULL AND leased_until IS NOT NULL))
);
CREATE INDEX m2_ready ON alerting.notify_job(store_id,next_at,id)
 WHERE status IN ('queued','deferred','retry_wait');
CREATE INDEX m2_recover ON alerting.notify_job(store_id,leased_until) WHERE status IN ('leased','dispatching');
CREATE INDEX m2_order ON alerting.notify_job(store_id,created_at DESC,id DESC);
CREATE INDEX m2_subject ON alerting.notify_job(store_id,target,series,updated_at DESC) WHERE kind='p0';
CREATE INDEX m2_bundle ON alerting.notify_job(store_id,parent_job_id) WHERE parent_job_id IS NOT NULL;
CREATE UNIQUE INDEX m2_test_request ON alerting.notify_job(store_id,dedupe) WHERE kind='test';
CREATE UNIQUE INDEX m2_daily_send ON alerting.notify_job(store_id,target,kind,business_day)
 WHERE kind IN ('brief','digest');
CREATE TABLE alerting.notify_event(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US',job_id uuid NOT NULL,
 seq bigint GENERATED ALWAYS AS IDENTITY,at timestamptz NOT NULL DEFAULT clock_timestamp(),
 status text NOT NULL CHECK(status ~ '^[a-z_]{1,24}$'),reason text NOT NULL CHECK(reason ~ '^[a-z_]{1,48}$'),
 attempt smallint NOT NULL CHECK(attempt BETWEEN 0 AND 3),
 receipt_hash text CHECK(receipt_hash ~ '^[0-9a-f]{64}$'),PRIMARY KEY(store_id,job_id,seq),
 FOREIGN KEY(store_id,job_id) REFERENCES alerting.notify_job(store_id,id)
);
CREATE UNIQUE INDEX m2_dispatch_once ON alerting.notify_event(store_id,job_id,attempt)
 WHERE status='dispatching';
CREATE TABLE alerting.notify_day(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US' REFERENCES alerting.notify_channel,
 target text NOT NULL CHECK(target ~ '^[a-f0-9]{64}$'),bj_day date NOT NULL,
 used smallint NOT NULL DEFAULT 0 CHECK(used BETWEEN 0 AND 10),
 tests smallint NOT NULL DEFAULT 0 CHECK(tests BETWEEN 0 AND 2 AND tests<=used), last_test timestamptz,
 suppressed integer NOT NULL DEFAULT 0 CHECK(suppressed>=0), PRIMARY KEY(store_id,target,bj_day)
);
CREATE TABLE alerting.notify_brief(
 store_id text NOT NULL DEFAULT 'GOTONOVO-US' REFERENCES alerting.notify_channel,
 target text NOT NULL CHECK(target ~ '^[a-f0-9]{64}$'),bj_day date NOT NULL,epoch bigint NOT NULL,
 status text NOT NULL CHECK(status ~ '^[a-z_]{1,24}$'),job_id uuid,
 summary_hash text CHECK(summary_hash ~ '^[a-f0-9]{64}$'),updated_at timestamptz NOT NULL,
 PRIMARY KEY(store_id,target,bj_day),FOREIGN KEY(store_id,job_id) REFERENCES alerting.notify_job(store_id,id)
);

DO $setup$
DECLARE obj text;
BEGIN
 FOREACH obj IN ARRAY ARRAY['notify_channel','notify_route','notify_job','notify_event','notify_day','notify_brief']
 LOOP
   EXECUTE format('REVOKE ALL ON alerting.%I FROM PUBLIC, ruiyi_web_reader, ruiyi_pc_app, ruiyi_alert_eval, ruiyi_alert_project, ruiyi_alert_sender',obj);
   EXECUTE format('ALTER TABLE alerting.%I ENABLE ROW LEVEL SECURITY',obj);
   EXECUTE format('ALTER TABLE alerting.%I FORCE ROW LEVEL SECURITY',obj);
   EXECUTE format('CREATE POLICY m2_web ON alerting.%I TO ruiyi_web_reader,ruiyi_pc_app
       USING (store_id=''GOTONOVO-US'' AND store_id=current_setting(''alerting.store'',true)
          AND current_setting(''alerting.admin'',true)=''1'' AND current_setting(''alerting.role'',true)=''admin''
          AND coalesce(current_setting(''alerting.actor'',true),'''')<>'''')',obj);
   EXECUTE format('CREATE POLICY m2_sender ON alerting.%I TO ruiyi_alert_sender
       USING (store_id=''GOTONOVO-US'' AND store_id=current_setting(''alerting.store'',true))',obj);
   EXECUTE format('GRANT SELECT ON alerting.%I TO ruiyi_web_reader,ruiyi_pc_app,ruiyi_alert_sender',obj);
 END LOOP;
END $setup$;
GRANT USAGE ON SCHEMA alerting TO ruiyi_alert_sender;
GRANT INSERT,UPDATE ON alerting.notify_route TO ruiyi_pc_app;
GRANT INSERT,UPDATE ON alerting.notify_job TO ruiyi_alert_sender,ruiyi_pc_app;
GRANT INSERT ON alerting.notify_event TO ruiyi_pc_app,ruiyi_alert_sender;
GRANT INSERT,UPDATE ON alerting.notify_day,alerting.notify_brief TO ruiyi_alert_sender;
GRANT UPDATE(mode,epoch,revision,enabled_at,quiet_start,quiet_end,daily_limit,brief_time,
             brief_enabled,send_empty,p0_enabled,detail) ON alerting.notify_channel TO ruiyi_pc_app;
GRANT UPDATE(mode,epoch,revision,enabled_at,host_mode,host_ready,heartbeat,host_targets,
             host_version,self_actor,capacity_state) ON alerting.notify_channel TO ruiyi_alert_sender;
-- A worker may report health or fence a channel. It cannot turn on delivery.
CREATE FUNCTION alerting.m2_channel_guard() RETURNS trigger LANGUAGE plpgsql
 SECURITY INVOKER SET search_path=pg_catalog,pg_temp AS $body$
BEGIN
 IF NEW.epoch<OLD.epoch OR NEW.revision<OLD.revision OR
    (NEW.mode<>OLD.mode AND OLD.mode<>'OFF' AND NEW.mode<>'OFF') OR
    (NEW.mode<>OLD.mode AND NEW.mode='OFF' AND NEW.epoch<=OLD.epoch) OR
    (current_user='ruiyi_alert_sender' AND
      (NEW.mode,NEW.epoch,NEW.revision,NEW.enabled_at) IS DISTINCT FROM
      (OLD.mode,OLD.epoch,OLD.revision,OLD.enabled_at) AND NEW.mode<>'OFF') THEN
     RAISE EXCEPTION 'invalid notification transition';
 END IF;
 RETURN NEW;
END $body$;
REVOKE ALL ON FUNCTION alerting.m2_channel_guard() FROM PUBLIC;
CREATE TRIGGER m2_control BEFORE UPDATE ON alerting.notify_channel
 FOR EACH ROW EXECUTE FUNCTION alerting.m2_channel_guard();
CREATE POLICY m2_web_create ON alerting.notify_job AS RESTRICTIVE FOR INSERT TO ruiyi_pc_app
 WITH CHECK(kind='test' AND status='queued' AND attempt=0 AND public_id IS NULL);
CREATE POLICY m2_web_cancel ON alerting.notify_job AS RESTRICTIVE FOR UPDATE TO ruiyi_pc_app
 USING(status IN ('queued','deferred','retry_wait','leased','bundled'))
 WITH CHECK(status='cancelled');
CREATE POLICY m2_web_history ON alerting.notify_event AS RESTRICTIVE FOR INSERT TO ruiyi_pc_app
 WITH CHECK(status IN ('queued','cancelled') AND receipt_hash IS NULL);
