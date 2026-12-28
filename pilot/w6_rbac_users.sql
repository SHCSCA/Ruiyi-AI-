-- Only the service entry point has EXECUTE. No dynamically generated SQL.
CREATE OR REPLACE FUNCTION w3.rbac_user_edit(actor_name text, opaque_session text, expected bigint,
        shop text, request_tag text, verb text, subject text, patch jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $body$
DECLARE
  prior jsonb;
  saved jsonb;
  mode_next text;
  keys_next text[];
  display_next text;
  role_next text;
  enabled_next boolean;
  legacy_role text;
BEGIN
  PERFORM w3.rbac_authorize(actor_name,opaque_session,expected,shop);
  IF subject IS NULL OR subject !~ '^[a-z0-9][a-z0-9_.-]{2,63}$'
     OR request_tag IS NULL OR request_tag !~ '^[0-9a-f]{32}$'
     OR verb IS NULL OR verb NOT IN ('create','update','scope','reset','retire')
     OR jsonb_typeof(patch) IS DISTINCT FROM 'object' THEN
    RAISE EXCEPTION 'invalid_user';
  END IF;
  IF verb='create' THEN
    IF EXISTS (SELECT FROM v6.sys_accounts WHERE username=subject) THEN
      RAISE EXCEPTION 'user_taken';
    END IF;
  ELSE
    PERFORM 1 FROM w3.sys_user WHERE username=subject FOR UPDATE;
    SELECT to_jsonb(v) INTO prior FROM w3.rbac_user_safe v
       WHERE v.username=subject AND v.store_id=shop;
    IF prior IS NULL THEN RAISE EXCEPTION 'missing_user'; END IF;
    IF patch->'auth_version' IS DISTINCT FROM prior->'auth_version' THEN
      RAISE EXCEPTION 'version_conflict';
    END IF;
  END IF;

  IF verb IN ('create','reset') AND (patch->>'verifier' IS NULL OR
      patch->>'verifier' NOT LIKE '$argon2id$%') THEN
    RAISE EXCEPTION 'invalid_user';
  END IF;
  IF verb IN ('create','update','scope') THEN
    IF verb='scope' AND (patch - ARRAY['scope_mode','scope_keys','auth_version'])<>'{}' THEN
      RAISE EXCEPTION 'invalid_scope';
    END IF;
    IF patch ? 'active' AND jsonb_typeof(patch->'active')<>'boolean' THEN
      RAISE EXCEPTION 'invalid_user';
    END IF;
    role_next:=coalesce(patch->>'role',prior->>'role');
    display_next:=coalesce(patch->>'display_name',prior->>'display_name');
    enabled_next:=coalesce((patch->>'active')::boolean,(prior->>'active')::boolean,true);
    mode_next:=coalesce(patch->>'scope_mode',prior->>'scope_mode');
    IF (patch ? 'scope_mode')<>(patch ? 'scope_keys') THEN RAISE EXCEPTION 'invalid_scope'; END IF;
    keys_next:=ARRAY(SELECT jsonb_array_elements_text(coalesce(patch->'scope_keys',prior->'scope_keys')));
    IF NOT EXISTS (SELECT FROM w3.sys_role r WHERE r.code=role_next AND r.retired_at IS NULL
       AND r.is_admin=(r.code='admin')) OR display_next IS NULL
       OR length(btrim(display_next)) NOT BETWEEN 1 AND 64 THEN
      RAISE EXCEPTION 'invalid_user';
    END IF;
    IF role_next='admin' AND mode_next IS DISTINCT FROM 'ALL_PILOT' THEN
      RAISE EXCEPTION 'invalid_scope';
    END IF;
    PERFORM w3.rbac_check_scope(shop,mode_next,keys_next);
    legacy_role:=CASE WHEN role_next IN ('admin','viewer') THEN role_next ELSE 'operator' END;
    IF verb='create' THEN
      -- Legacy credentials must be unusable even if an old launcher is started.
      INSERT INTO v6.sys_accounts(username,role,active,salt,password_hash)
        VALUES (subject,legacy_role,enabled_next,uuid_send(gen_random_uuid()),
                sha256(uuid_send(gen_random_uuid())));
      INSERT INTO w3.sys_user(username,display_name,verifier)
        VALUES (subject,display_next,patch->>'verifier');
      INSERT INTO w3.sys_user_scope(username,store_id,role_code,scope_mode)
        VALUES (subject,shop,role_next,mode_next);
    ELSE
      UPDATE v6.sys_accounts SET role=legacy_role,active=enabled_next,updated_at=clock_timestamp()
        WHERE username=subject;
      UPDATE w3.sys_user SET display_name=display_next WHERE username=subject;
      UPDATE w3.sys_user_scope SET role_code=role_next,scope_mode=mode_next
        WHERE store_id=shop AND username=subject;
      DELETE FROM w3.sys_scope_item WHERE store_id=shop AND username=subject;
    END IF;
    INSERT INTO w3.sys_scope_item(username,store_id,scope_key)
      SELECT subject,shop,k FROM unnest(keys_next) AS t(k);
  ELSIF verb='reset' THEN
    UPDATE w3.sys_user SET verifier=patch->>'verifier',legacy_pending=false,failures=0,
                          locked_until=NULL WHERE username=subject;
    UPDATE v6.sys_accounts SET salt=uuid_send(gen_random_uuid()),password_hash=sha256(uuid_send(gen_random_uuid())),
                               updated_at=clock_timestamp() WHERE username=subject;
  ELSE
    UPDATE v6.sys_accounts SET active=false,updated_at=clock_timestamp() WHERE username=subject;
    UPDATE w3.sys_user SET retired_at=clock_timestamp() WHERE username=subject;
  END IF;

  -- The same transaction lock protects role and category writes, including concurrent self-demotions.
  IF NOT EXISTS (SELECT FROM w3.rbac_user_safe x JOIN v6.sys_accounts a USING(username)
       WHERE x.store_id=shop AND x.role='admin' AND x.active AND x.scope_mode='ALL_PILOT'
         AND a.role='admin') THEN RAISE EXCEPTION 'last_admin'; END IF;
  IF verb<>'create' THEN
    UPDATE w3.sys_user SET auth_version=auth_version+1,changed_at=clock_timestamp()
      WHERE username=subject;
    UPDATE w3.sys_session SET revoked_at=clock_timestamp()
      WHERE username=subject AND revoked_at IS NULL;
    UPDATE v6.sys_account_sessions SET expires_epoch=0 WHERE username=subject AND expires_epoch>0;
  END IF;
  SELECT to_jsonb(v) INTO saved FROM w3.rbac_user_safe v
    WHERE v.store_id=shop AND v.username=subject;
  INSERT INTO w3.auth_audit(store_id,actor,action,permission,outcome,target,request_id,before_state,after_state)
    VALUES(shop,actor_name,'user.'||verb,'rbac:manage',200,subject,request_tag,prior,saved);
  RETURN coalesce(saved,jsonb_build_object('id',subject,'retired',true));
END;
$body$;
REVOKE ALL ON FUNCTION w3.rbac_user_edit(text,text,bigint,text,text,text,text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION w3.rbac_user_edit(text,text,bigint,text,text,text,text,jsonb) TO ruiyi_pc_app;
