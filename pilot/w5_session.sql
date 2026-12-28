-- Only a yes/no answer for an existing session. No auth rows are exposed to the Web reader.
CREATE OR REPLACE FUNCTION w5.authorized(session_digest text, actor text, shop text, version bigint,
                                      principal_role text, scope_mode text, codes text[])
RETURNS boolean LANGUAGE sql SECURITY DEFINER STABLE SET search_path=pg_catalog AS $check$
    SELECT EXISTS (
      SELECT FROM w3.sys_session s
      JOIN w3.sys_user u ON (u.username,u.auth_version)=(s.username,s.auth_version)
      JOIN v6.sys_accounts a ON a.username=s.username AND a.active
      JOIN w3.sys_user_scope g ON (g.store_id,g.username)=(s.store_id,s.username)
      JOIN w3.sys_role r ON r.code=g.role_code
      WHERE s.session_hash=$1 AND s.username=$2 AND s.store_id=$3 AND s.auth_version=$4
        AND a.role=$5 AND g.scope_mode=$6 AND r.is_admin=(a.role='admin')
        AND s.revoked_at IS NULL AND s.expires_at>statement_timestamp()
        AND ARRAY(SELECT p.permission FROM w3.sys_role_permission p
                   WHERE p.role_code=g.role_code ORDER BY p.permission COLLATE "C")=$7
    )
$check$;
REVOKE ALL ON FUNCTION w5.authorized(text,text,text,bigint,text,text,text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION w5.authorized(text,text,text,bigint,text,text,text[]) TO ruiyi_web_reader;
