-- Builtin roles are protected. No custom role has an administrative trust flag.
CREATE OR REPLACE FUNCTION w3.rbac_role_edit(actor_name text, opaque_session text, expected bigint,
        shop text, request_tag text, verb text, subject text, patch jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $body$
DECLARE
  prior jsonb;
  saved jsonb;
  allowed_codes text[];
  display_next text;
BEGIN
  PERFORM w3.rbac_authorize(actor_name,opaque_session,expected,shop);
  IF subject IS NULL OR subject !~ '^[a-z][a-z0-9_]{1,31}$'
     OR request_tag IS NULL OR request_tag !~ '^[0-9a-f]{32}$'
     OR verb IS NULL OR verb NOT IN ('create','update','retire')
     OR jsonb_typeof(patch) IS DISTINCT FROM 'object' THEN RAISE EXCEPTION 'invalid_role'; END IF;
  IF subject IN ('admin','operator','viewer') OR EXISTS (
     SELECT FROM w3.sys_role WHERE code=subject AND is_admin) THEN
    RAISE EXCEPTION 'reserved_role';
  END IF;
  IF verb='create' THEN
    IF EXISTS(SELECT FROM w3.sys_role WHERE code=subject) THEN RAISE EXCEPTION 'role_taken'; END IF;
  ELSE
    SELECT to_jsonb(v) INTO prior FROM w3.rbac_role_safe v WHERE v.code=subject;
    IF prior IS NULL THEN RAISE EXCEPTION 'missing_role'; END IF;
    IF patch->'revision' IS DISTINCT FROM prior->'revision' THEN RAISE EXCEPTION 'version_conflict'; END IF;
  END IF;
  IF verb='retire' THEN
    IF (prior->>'user_count')::bigint>0 THEN RAISE EXCEPTION 'role_in_use'; END IF;
    UPDATE w3.sys_role SET retired_at=clock_timestamp(),revision=revision+1 WHERE code=subject;
    DELETE FROM w3.sys_role_permission WHERE role_code=subject;
  ELSE
    display_next:=coalesce(patch->>'name',prior->>'name');
    IF display_next IS NULL OR length(btrim(display_next)) NOT BETWEEN 1 AND 64 THEN
      RAISE EXCEPTION 'invalid_role';
    END IF;
    allowed_codes:=ARRAY(SELECT jsonb_array_elements_text(coalesce(patch->'permissions',prior->'permissions')));
    IF array_position(allowed_codes,NULL) IS NOT NULL OR
       NOT allowed_codes <@ ARRAY['overview:read','matrix:read','ads:read','terms:read','keywords:write',
          'terms:tag','export:csv','profile:write','category:write']::text[] OR
       NOT allowed_codes && ARRAY['overview:read','matrix:read','ads:read','terms:read']::text[] OR
       cardinality(allowed_codes)<>(SELECT count(DISTINCT k) FROM unnest(allowed_codes) AS t(k)) THEN
      RAISE EXCEPTION 'invalid_permissions';
    END IF;
    IF verb='create' THEN
      INSERT INTO w3.sys_role(code,label) VALUES(subject,display_next);
    ELSE
      UPDATE w3.sys_role SET label=display_next,revision=revision+1 WHERE code=subject;
      DELETE FROM w3.sys_role_permission WHERE role_code=subject;
    END IF;
    INSERT INTO w3.sys_role_permission(role_code,permission)
      SELECT subject,k FROM unnest(allowed_codes) AS t(k);
  END IF;

  IF verb='update' THEN
    UPDATE w3.sys_user u SET auth_version=u.auth_version+1,changed_at=clock_timestamp()
      FROM w3.sys_user_scope g WHERE g.username=u.username AND g.role_code=subject
      AND g.store_id=shop AND u.retired_at IS NULL;
    UPDATE w3.sys_session s SET revoked_at=clock_timestamp()
      FROM w3.sys_user_scope g WHERE g.username=s.username AND g.role_code=subject
      AND g.store_id=shop AND s.revoked_at IS NULL;
    UPDATE v6.sys_account_sessions s SET expires_epoch=0 FROM w3.sys_user_scope g
      WHERE g.username=s.username AND g.role_code=subject AND g.store_id=shop AND s.expires_epoch>0;
  END IF;
  SELECT to_jsonb(v) INTO saved FROM w3.rbac_role_safe v WHERE v.code=subject;
  INSERT INTO w3.auth_audit(store_id,actor,action,permission,outcome,target,request_id,before_state,after_state)
    VALUES(shop,actor_name,'role.'||verb,'rbac:manage',200,subject,request_tag,prior,saved);
  RETURN coalesce(saved,jsonb_build_object('id',subject,'retired',true));
END;
$body$;
REVOKE ALL ON FUNCTION w3.rbac_role_edit(text,text,bigint,text,text,text,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION w3.rbac_role_edit(text,text,bigint,text,text,text,text,jsonb) TO ruiyi_pc_app;
