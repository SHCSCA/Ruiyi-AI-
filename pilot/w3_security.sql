-- Applied by the deployment owner in one transaction, never at application startup.
-- v6.sys_accounts remains the identity registry used by the existing preview guards.
CREATE SCHEMA IF NOT EXISTS w3;
REVOKE ALL ON SCHEMA w3 FROM PUBLIC;
CREATE TABLE IF NOT EXISTS w3.sys_user (
    username text PRIMARY KEY REFERENCES v6.sys_accounts(username),
    verifier text NOT NULL CHECK (verifier LIKE '$argon2id$%'),
    legacy_pending boolean NOT NULL DEFAULT false,
    auth_version bigint NOT NULL DEFAULT 1 CHECK (auth_version > 0),
    failures integer NOT NULL DEFAULT 0 CHECK(failures>=0),
    locked_until timestamptz,
    changed_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS w3.sys_role (
    code text PRIMARY KEY,
    label text NOT NULL,
    is_admin boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS w3.sys_permission (
    code text PRIMARY KEY,
    label text NOT NULL
);
CREATE TABLE IF NOT EXISTS w3.sys_role_permission (
    role_code text NOT NULL REFERENCES w3.sys_role,
    permission text NOT NULL REFERENCES w3.sys_permission,
    PRIMARY KEY (role_code,permission)
);
CREATE TABLE IF NOT EXISTS w3.sys_user_scope (
    username text NOT NULL REFERENCES w3.sys_user,
    store_id text NOT NULL,
    role_code text NOT NULL REFERENCES w3.sys_role,
    scope_mode text NOT NULL CHECK(scope_mode IN ('ALL_PILOT','CATEGORY','CUSTOM_ASIN')),
    PRIMARY KEY(username,store_id)
);
CREATE TABLE IF NOT EXISTS w3.sys_scope_item (
    username text NOT NULL,
    store_id text NOT NULL,
    scope_key text NOT NULL,
    PRIMARY KEY(username,store_id,scope_key),
    FOREIGN KEY(username,store_id) REFERENCES w3.sys_user_scope
);
CREATE INDEX IF NOT EXISTS scope_reverse ON w3.sys_scope_item(store_id,scope_key,username);
CREATE TABLE IF NOT EXISTS w3.sys_session (
    session_hash text PRIMARY KEY CHECK(session_hash ~ '^[a-f0-9]{64}$'),
    username text NOT NULL,
    store_id text NOT NULL,
    auth_version bigint NOT NULL,
    scope_name text NOT NULL,
    issued_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    CHECK(expires_at>issued_at),
    FOREIGN KEY(username,store_id) REFERENCES w3.sys_user_scope
);
CREATE INDEX IF NOT EXISTS w3_session_by_account ON w3.sys_session(username,expires_at) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS w3.auth_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    store_id text NOT NULL,
    actor text NOT NULL,
    action text NOT NULL,
    permission text,
    outcome integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS audit_history ON w3.auth_audit(store_id,created_at DESC,id DESC);
CREATE TABLE IF NOT EXISTS w3.model_config (
    store_id text NOT NULL,
    provider text NOT NULL CHECK (provider IN ('openai','deepseek')),
    base_url text NOT NULL,
    model text NOT NULL,
    sealed_key bytea,
    revision bigint NOT NULL CHECK (revision>0),
    changed_by text NOT NULL REFERENCES w3.sys_user,
    changed_at timestamptz NOT NULL DEFAULT now(),
    checked_at timestamptz,
    PRIMARY KEY(store_id,provider)
);
INSERT INTO w3.sys_permission VALUES
    ('overview:read','总览与日报'),('matrix:read','父子体矩阵'),('ads:read','广告活动'),
    ('terms:read','搜索词与排名'),('keywords:write','维护监控词'),('terms:tag','标记搜索词'),
    ('export:csv','导出已授权报表'),('audit:read','审计与同步'),('audit:recheck','复核与修订'),
    ('model:config','规则与模型配置'),('rbac:manage','用户与权限'),
    ('profile:write','修改单款目标'),('category:write','调整父体品类'),
    ('audit:supplement','许可内单次补查') ON CONFLICT DO NOTHING;
WITH created AS (
    INSERT INTO w3.sys_role VALUES ('admin','超级管理员',true),('operator','广告运营专员',false),
        ('viewer','只读访客',false) ON CONFLICT DO NOTHING RETURNING code,is_admin
)
INSERT INTO w3.sys_role_permission
    SELECT r.code,p.code FROM created r CROSS JOIN w3.sys_permission p
    WHERE (r.code='admin' AND r.is_admin)
       OR (r.code IN ('operator','viewer') AND p.code IN ('overview:read','matrix:read','ads:read','terms:read'))
       OR (r.code='operator' AND p.code IN ('keywords:write','terms:tag','export:csv'))
    ON CONFLICT DO NOTHING;
-- Recheck the live W3 session, its store scope, the legacy identity, and the precise
-- capability in the privileged W2 worker before every provider request.
CREATE OR REPLACE VIEW w3.supplement_session WITH (security_barrier=true) AS
    SELECT s.username,s.session_hash,s.store_id FROM w3.sys_session s
    JOIN w3.sys_user u USING(username,auth_version)
    JOIN v6.sys_accounts a ON a.username=s.username AND a.active AND a.role='admin'
    JOIN w3.sys_user_scope g ON (g.username,g.store_id)=(s.username,s.store_id)
    JOIN w3.sys_role r ON r.code=g.role_code AND r.is_admin
    JOIN w3.sys_role_permission p ON p.role_code=r.code AND p.permission='audit:supplement'
    WHERE s.revoked_at IS NULL AND s.expires_at>clock_timestamp() AND g.scope_mode='ALL_PILOT'
      AND s.scope_name='hosted' AND EXISTS(
          SELECT FROM w3.sys_role_permission x WHERE x.role_code=r.code AND x.permission='audit:read');
REVOKE ALL ON ALL TABLES IN SCHEMA w3 FROM PUBLIC;
GRANT USAGE ON SCHEMA w3 TO ruiyi_pc_app;
GRANT SELECT ON w3.sys_user,w3.sys_user_scope,w3.sys_scope_item,w3.sys_role,w3.sys_role_permission,
    w3.sys_permission,w3.sys_session,w3.supplement_session,w3.model_config TO ruiyi_pc_app;
GRANT UPDATE(verifier,legacy_pending,auth_version,failures,locked_until,changed_at) ON w3.sys_user TO ruiyi_pc_app;
GRANT INSERT, UPDATE(revoked_at) ON w3.sys_session TO ruiyi_pc_app;
GRANT INSERT ON w3.auth_audit TO ruiyi_pc_app;
GRANT INSERT,UPDATE ON w3.model_config TO ruiyi_pc_app;
