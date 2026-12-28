-- Run all three W6 migrations in order in an owner transaction. No seed or reset here.
ALTER TABLE w3.sys_user ADD COLUMN IF NOT EXISTS display_name text;
ALTER TABLE w3.sys_user ADD COLUMN IF NOT EXISTS retired_at timestamptz;
ALTER TABLE w3.sys_role ADD COLUMN IF NOT EXISTS revision bigint NOT NULL DEFAULT 1;
ALTER TABLE w3.sys_role ADD COLUMN IF NOT EXISTS retired_at timestamptz;
ALTER TABLE w3.auth_audit ADD COLUMN IF NOT EXISTS target text;
ALTER TABLE w3.auth_audit ADD COLUMN IF NOT EXISTS request_id text;
ALTER TABLE w3.auth_audit ADD COLUMN IF NOT EXISTS reason text;
ALTER TABLE w3.auth_audit ADD COLUMN IF NOT EXISTS before_state jsonb;
ALTER TABLE w3.auth_audit ADD COLUMN IF NOT EXISTS after_state jsonb;
CREATE INDEX IF NOT EXISTS w6_audit_target ON w3.auth_audit(store_id,target,created_at DESC);
CREATE INDEX IF NOT EXISTS w6_audit_actor ON w3.auth_audit(store_id,actor,created_at DESC);
CREATE INDEX IF NOT EXISTS w6_audit_result ON w3.auth_audit(store_id,outcome,created_at DESC);
CREATE INDEX IF NOT EXISTS w6_role_users ON w3.sys_user_scope(store_id,role_code,username);

-- Small allowlisted representations shared by reads and immutable audit events.
CREATE OR REPLACE VIEW w3.rbac_user_safe WITH (security_barrier=true) AS
  SELECT u.username,u.username AS id,coalesce(u.display_name,u.username) AS display_name,
         a.active,s.store_id,s.role_code AS role,s.scope_mode,u.auth_version,
         ARRAY(SELECT i.scope_key FROM w3.sys_scope_item i WHERE i.username=u.username
                 AND i.store_id=s.store_id ORDER BY i.scope_key) AS scope_keys
    FROM w3.sys_user u JOIN v6.sys_accounts a USING(username)
    JOIN w3.sys_user_scope s USING(username)
    WHERE u.retired_at IS NULL;
CREATE OR REPLACE VIEW w3.rbac_role_safe WITH (security_barrier=true) AS
  SELECT r.code AS id,r.code,r.label AS name,r.revision,r.is_admin,
         r.code IN ('admin','operator','viewer') AS builtin,
         ARRAY(SELECT p.permission FROM w3.sys_role_permission p
                WHERE p.role_code=r.code ORDER BY p.permission) AS permissions,
         (SELECT count(*) FROM w3.rbac_user_safe x WHERE x.role=r.code) AS user_count
    FROM w3.sys_role r WHERE r.retired_at IS NULL;
CREATE OR REPLACE VIEW w3.rbac_audit_safe WITH (security_barrier=true) AS
  SELECT id,store_id,actor,action,permission,outcome,created_at,target,request_id,reason,
         before_state,after_state FROM w3.auth_audit;

-- Never grant direct INSERT/UPDATE on role membership, permission codes or legacy accounts.
-- Hash the submitted secret in SQL. A digest read from the session table cannot be replayed.
CREATE OR REPLACE FUNCTION w3.rbac_authorize(actor_name text, opaque_session text,
              expected bigint, shop text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $body$
BEGIN
  IF shop IS DISTINCT FROM 'GOTONOVO-US' OR opaque_session IS NULL
     OR opaque_session !~ '^[0-9a-f]{48}$' THEN
     RAISE EXCEPTION 'rbac_denied';
  END IF;
  -- Settings, category scope changes and admin edits serialize under one transaction lock.
  PERFORM pg_advisory_xact_lock(hashtextextended('profile:'||shop,0));
  PERFORM 1 FROM w3.sys_session s
    JOIN w3.sys_user u ON (u.username,u.auth_version)=(s.username,s.auth_version)
    JOIN v6.sys_accounts a ON a.username=s.username AND a.active AND a.role='admin'
    JOIN w3.sys_user_scope g ON (g.username,g.store_id)=(s.username,s.store_id)
    JOIN w3.sys_role r ON r.code=g.role_code AND r.is_admin AND r.retired_at IS NULL
    WHERE s.username=actor_name AND s.store_id=shop AND s.auth_version=expected
      AND s.session_hash=encode(sha256(convert_to(opaque_session,'UTF8')),'hex')
      AND s.revoked_at IS NULL AND s.expires_at>clock_timestamp() AND u.retired_at IS NULL
      AND g.role_code='admin' AND g.scope_mode='ALL_PILOT'
      AND (SELECT count(*) FROM w3.sys_role_permission p WHERE p.role_code=g.role_code
           AND p.permission IN ('rbac:manage','audit:read'))=2
    FOR UPDATE OF u,s;
  IF NOT FOUND THEN RAISE EXCEPTION 'rbac_denied'; END IF;
END;
$body$;

CREATE OR REPLACE FUNCTION w3.rbac_check_scope(shop text, new_mode text, keys text[]) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog AS $body$
BEGIN
  IF keys IS NULL OR array_position(keys,NULL) IS NOT NULL OR
     cardinality(keys)<>(SELECT count(DISTINCT k) FROM unnest(keys) AS t(k)) THEN
     RAISE EXCEPTION 'invalid_scope';
  END IF;
  IF new_mode='ALL_PILOT' THEN
     IF cardinality(keys)<>0 THEN RAISE EXCEPTION 'invalid_scope'; END IF;
  ELSIF new_mode='CATEGORY' THEN
     IF cardinality(keys)=0 OR NOT keys <@ ARRAY['shower','faucet','tub','unclassified']::text[] THEN
        RAISE EXCEPTION 'invalid_scope';
     END IF;
  ELSIF new_mode='CUSTOM_ASIN' THEN
     IF cardinality(keys)=0 OR EXISTS (
         SELECT FROM unnest(keys) AS chosen(asin) WHERE NOT EXISTS (
            SELECT FROM w5.sys_scope_rule r JOIN w5.publish_manifest m
             USING (store_id,sid,marketplace,scope_version)
             WHERE m.head AND r.active AND m.store_id=shop AND r.parent_asin=chosen.asin)) THEN
        RAISE EXCEPTION 'invalid_scope';
     END IF;
  ELSE
     RAISE EXCEPTION 'invalid_scope';
  END IF;
END;
$body$;

REVOKE ALL ON FUNCTION w3.rbac_authorize(text,text,bigint,text) FROM PUBLIC;
REVOKE ALL ON FUNCTION w3.rbac_check_scope(text,text,text[]) FROM PUBLIC;
REVOKE ALL ON w3.rbac_user_safe,w3.rbac_role_safe,w3.rbac_audit_safe FROM PUBLIC;
GRANT SELECT ON w3.rbac_user_safe,w3.rbac_role_safe,w3.rbac_audit_safe TO ruiyi_pc_app;
GRANT SELECT(display_name,retired_at) ON w3.sys_user TO ruiyi_pc_app;
GRANT SELECT(revision,retired_at) ON w3.sys_role TO ruiyi_pc_app;
GRANT INSERT(target,request_id,reason,before_state,after_state) ON w3.auth_audit TO ruiyi_pc_app;
