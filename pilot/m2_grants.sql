-- Run by a privileged installer only, within one transaction. Never grant legacy tables to sender.
SET LOCAL lock_timeout='3s';
DO $roles$
BEGIN
 IF EXISTS (SELECT FROM pg_roles WHERE rolname IN ('ruiyi_alert_sender_login','ruiyi_notify_reader'))
 OR NOT EXISTS(SELECT FROM pg_roles WHERE rolname='ruiyi_alert_sender' AND NOT rolcanlogin
      AND NOT rolbypassrls AND NOT rolsuper) THEN RAISE EXCEPTION 'unexpected notification roles'; END IF;
 CREATE ROLE ruiyi_alert_sender_login LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS CONNECTION LIMIT 2;
 CREATE ROLE ruiyi_notify_reader NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS;
 GRANT ruiyi_alert_sender TO ruiyi_alert_sender_login WITH SET TRUE, INHERIT FALSE, ADMIN FALSE;
 EXECUTE format('GRANT CONNECT ON DATABASE %I TO ruiyi_alert_sender_login',current_database());
END $roles$;
GRANT USAGE ON SCHEMA alerting,w3,w5,v6 TO ruiyi_notify_reader;
GRANT SELECT(username,role,active) ON v6.sys_accounts TO ruiyi_notify_reader;
GRANT SELECT(username,retired_at,locked_until) ON w3.sys_user TO ruiyi_notify_reader;
GRANT SELECT(username,store_id,role_code,scope_mode) ON w3.sys_user_scope TO ruiyi_notify_reader;
GRANT SELECT(code,is_admin,retired_at) ON w3.sys_role TO ruiyi_notify_reader;
GRANT SELECT(username,store_id,scope_key) ON w3.sys_scope_item TO ruiyi_notify_reader;
GRANT SELECT(role_code,permission) ON w3.sys_role_permission TO ruiyi_notify_reader;
GRANT SELECT(store_id,parent_asin,category) ON v6.dim_parent_categories TO ruiyi_notify_reader;
GRANT SELECT(store_id,sid,marketplace,head,scope_version,last_day,closed_through) ON w5.publish_manifest TO ruiyi_notify_reader;
GRANT SELECT(store_id,sid,marketplace,scope_version,active,parent_asin,child_asin) ON w5.sys_scope_rule TO ruiyi_notify_reader;
DO $acl$
DECLARE n text;
BEGIN
 FOREACH n IN ARRAY ARRAY['incident','incident_event','user_pref','role_capability','eval_cursor',
                          'notify_route','notify_channel'] LOOP
   EXECUTE format('GRANT SELECT ON alerting.%I TO ruiyi_notify_reader',n);
   EXECUTE format('CREATE POLICY m2_read_bound ON alerting.%I FOR SELECT TO ruiyi_notify_reader
     USING(store_id=''GOTONOVO-US'' AND current_setting(''alerting.store'',true)=store_id)',n);
 END LOOP;
END $acl$;
CREATE POLICY m2_read_bound ON w5.publish_manifest FOR SELECT TO ruiyi_notify_reader
 USING(store_id='GOTONOVO-US' AND marketplace='US' AND head);
CREATE POLICY m2_read_bound ON w5.sys_scope_rule FOR SELECT TO ruiyi_notify_reader
 USING(store_id='GOTONOVO-US' AND marketplace='US' AND active);
-- The caller cannot pick an account, supply the roster or set the visibility context.
CREATE VIEW alerting.notify_scope WITH (security_invoker=true,security_barrier=true) AS
WITH approved AS MATERIALIZED (
 SELECT DISTINCT s.store_id,s.parent_asin AS p,coalesce(c.category,'unclassified') AS category
 FROM w5.publish_manifest h JOIN w5.sys_scope_rule s USING(store_id,sid,marketplace,scope_version)
 LEFT JOIN v6.dim_parent_categories c ON c.store_id=s.store_id AND c.parent_asin=s.parent_asin
 WHERE h.head AND s.active AND h.store_id='GOTONOVO-US' AND h.marketplace='US'
), audience AS (
 SELECT r.store_id,r.target,r.kind,r.parents,r.actors,h.enabled_at,
        unnest(r.actors) AS who
 FROM alerting.notify_channel h JOIN alerting.notify_route r USING(store_id,epoch)
 WHERE h.mode=r.kind AND h.mode=h.host_mode AND h.host_ready AND r.enabled AND
    h.heartbeat BETWEEN statement_timestamp()-interval '3 minutes' AND statement_timestamp()+interval '5 seconds'
    AND h.host_targets->r.target->'actors'=to_jsonb(r.actors)
    AND h.host_targets->r.target->>'kind'=r.kind
    AND (r.kind<>'SELF' OR (r.actors=ARRAY[h.self_actor] AND (SELECT count(*) FROM jsonb_object_keys(h.host_targets))=1))
), users AS (
 SELECT u.*,ARRAY(SELECT v.p FROM approved v WHERE v.store_id=u.store_id
              AND (cardinality(u.parents)=0 OR v.p=ANY(u.parents))
              AND (s.scope_mode='ALL_PILOT' OR EXISTS(
                SELECT FROM w3.sys_scope_item x WHERE x.store_id=u.store_id AND x.username=u.who AND
                   ((s.scope_mode='CATEGORY' AND x.scope_key=v.category) OR
                    (s.scope_mode='CUSTOM_ASIN' AND x.scope_key=v.p))))) AS allowed,
        ARRAY(SELECT v.permission FROM w3.sys_role_permission v WHERE v.role_code=s.role_code) AS perms,
        coalesce(p.prefs->>'quiet_start','22:00') AS start_at,
        coalesce(p.prefs->>'quiet_end','08:00') AS end_at
 FROM audience u JOIN w3.sys_user_scope s ON s.username=u.who AND s.store_id=u.store_id
 JOIN w3.sys_role r ON r.code=s.role_code AND r.retired_at IS NULL
 JOIN w3.sys_user a ON a.username=u.who AND a.retired_at IS NULL
   AND (a.locked_until IS NULL OR a.locked_until<=statement_timestamp())
 JOIN v6.sys_accounts v ON v.username=u.who AND v.active
   AND v.role IN ('admin','operator','viewer') AND ((v.role='admin')=(r.is_admin AND r.code='admin'))
 JOIN alerting.role_capability b ON b.store_id=u.store_id AND b.role_code=s.role_code
   AND b.capability='alerts:read' AND b.enabled
 LEFT JOIN alerting.user_pref p ON p.store_id=u.store_id AND p.actor=u.who
 WHERE u.kind<>'SELF' OR (r.is_admin AND r.code='admin' AND s.scope_mode='ALL_PILOT'
    AND EXISTS(SELECT FROM w3.sys_role_permission rp WHERE rp.role_code=r.code AND rp.permission='audit:read')
    AND EXISTS(SELECT FROM alerting.role_capability rc WHERE rc.store_id=u.store_id AND rc.role_code=r.code
               AND rc.capability='alerts:admin' AND rc.enabled))
), common AS (
 SELECT store_id,target,kind,enabled_at,actors,
   bool_and('ads:read'=ANY(perms)) AS ads,bool_and('terms:read'=ANY(perms)) AS terms,
   bool_and('matrix:read'=ANY(perms)) AS matrix,jsonb_agg(jsonb_build_array(start_at,end_at)) AS quiet
 FROM users WHERE cardinality(allowed)>0 AND perms && ARRAY['ads:read','terms:read','overview:read','matrix:read']
 GROUP BY store_id,target,kind,enabled_at,actors HAVING count(DISTINCT who)=cardinality(actors)
)
SELECT a.*,ARRAY(SELECT t.p FROM approved t WHERE t.store_id=a.store_id AND NOT EXISTS
 (SELECT FROM users u WHERE u.target=a.target AND u.store_id=a.store_id AND NOT t.p=ANY(u.allowed))) AS scope,
 array_remove(ARRAY[CASE WHEN ads THEN 'budget' END,CASE WHEN ads THEN 'efficiency' END,
 CASE WHEN ads THEN 'impression' END,CASE WHEN ads THEN 'schedule' END,
 CASE WHEN terms THEN 'term' END,CASE WHEN matrix THEN 'rank' END],NULL) AS categories
FROM common a;
REVOKE ALL ON alerting.notify_scope FROM PUBLIC;
GRANT SELECT ON alerting.notify_scope TO ruiyi_notify_reader;

-- An episode starts at the first P0 hit since recovery, never at undo/due, data refresh or lease expiry.
CREATE FUNCTION alerting.notify_candidates(k text,after_id text,n integer)
RETURNS TABLE(pid text,rev bigint,since_at timestamptz,series text,day date,rule text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
 SELECT i.public_id,e.revision,e.created_at,i.series_key,i.business_day,i.body->>'rule'
 FROM alerting.notify_scope s JOIN alerting.incident i USING(store_id)
 CROSS JOIN LATERAL (
    SELECT z.revision,z.created_at FROM alerting.incident_event z
    WHERE z.store_id=i.store_id AND z.public_id=i.public_id AND z.action='hit'
      AND z.data->>'severity'='P0' AND z.revision<=i.revision
      AND z.revision>coalesce((SELECT max(y.revision) FROM alerting.incident_event y
        WHERE y.store_id=i.store_id AND y.public_id=i.public_id
          AND (y.action IN ('normal','manual','revoked')
               OR (y.action='hit' AND y.data->>'severity'<>'P0')) AND y.revision<=i.revision),0)
    ORDER BY z.revision LIMIT 1
 ) e
 WHERE s.target=k AND i.admitted AND i.verdict='hit' AND i.workflow='pending' AND i.severity='P0'
   AND cardinality(i.parents)>0 AND i.parents<@s.scope AND i.category=ANY(s.categories)
   AND e.created_at>s.enabled_at
   AND CASE WHEN left(after_id,1)='=' THEN i.public_id=substr(after_id,2) ELSE i.public_id>after_id END
 ORDER BY i.public_id LIMIT least(greatest(n,1),200)
$fn$;

CREATE FUNCTION alerting.notify_recheck(k text,requested text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
 SELECT jsonb_build_object('id',c.pid,'rev',c.rev,'since',c.since_at,'day',c.day,'series',c.series,
    'rule',c.rule,'product',CASE WHEN s.kind='SELF' THEN left(i.body->>'product',80) END,
    'object',CASE WHEN s.kind='SELF' THEN left(i.body->>'object',80) END,
    'actual',CASE WHEN s.kind='SELF' THEN left(i.body->>'actual',80) END,
    'standard',CASE WHEN s.kind='SELF' THEN left(i.body->>'standard',80) END)
 FROM alerting.notify_candidates(k,'='||requested,1) c
 JOIN alerting.incident i ON i.public_id=c.pid AND i.store_id='GOTONOVO-US'
 JOIN alerting.notify_scope s ON s.target=k AND s.store_id=i.store_id WHERE c.pid=requested
$fn$;

CREATE FUNCTION alerting.notify_digest(k text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $fn$
 SELECT jsonb_build_object('quiet',s.quiet,'evaluated',ev.position,'checked',ev.checked_at,
  'last',m.last_day,'closed',m.closed_through,'p0',a.p0,'p1',a.p1,'growth',a.growth,'sync',a.sync)
 FROM alerting.notify_scope s JOIN w5.publish_manifest m ON m.store_id=s.store_id AND m.head
 LEFT JOIN alerting.eval_cursor ev ON ev.store_id=s.store_id AND ev.kind='evaluated_day'
 CROSS JOIN LATERAL (
   SELECT count(*) FILTER(WHERE i.verdict='hit' AND i.workflow='pending' AND i.severity='P0') AS p0,
    count(*) FILTER(WHERE i.verdict='hit' AND i.workflow='pending' AND i.severity='P1') AS p1,
    count(*) FILTER(WHERE i.verdict='hit' AND i.workflow NOT IN ('revoked','snoozed','resolved')
       AND i.severity='OPP') AS growth,
    count(*) FILTER(WHERE i.verdict='waiting') AS sync
   FROM alerting.incident i WHERE i.store_id=s.store_id AND (i.admitted OR i.verdict='waiting')
    AND i.parents<@s.scope AND i.category=ANY(s.categories)
 ) a WHERE s.target=k AND cardinality(s.scope)>0 AND cardinality(s.categories)>0
$fn$;
DO $functions$
DECLARE fn text;
BEGIN
 FOREACH fn IN ARRAY ARRAY['notify_candidates(text,text,integer)','notify_recheck(text,text)','notify_digest(text)'] LOOP
  EXECUTE format('ALTER FUNCTION alerting.%s OWNER TO ruiyi_notify_reader',fn);
  EXECUTE format('REVOKE ALL ON FUNCTION alerting.%s FROM PUBLIC',fn);
  EXECUTE format('GRANT EXECUTE ON FUNCTION alerting.%s TO ruiyi_alert_sender',fn);
 END LOOP;
END $functions$;
