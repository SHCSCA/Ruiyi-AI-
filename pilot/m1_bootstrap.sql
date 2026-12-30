-- Initial administrator grant only. Explicit owner operation after M1 schema installation.
DO $grant$
BEGIN
 IF NOT EXISTS (SELECT FROM w3.sys_role WHERE code='admin' AND is_admin AND retired_at IS NULL)
    OR (SELECT count(*) FROM w3.sys_permission)<>14 THEN
   RAISE EXCEPTION 'unapproved registry';
 END IF;
END $grant$;
SET LOCAL ROLE ruiyi_pc_app;
SELECT set_config('alerting.store','GOTONOVO-US',true),set_config('alerting.manage','1',true);
INSERT INTO alerting.role_capability(role_code,capability,enabled,revision)
 SELECT 'admin',code,true,1 FROM unnest(ARRAY['alerts:read','alerts:handle','alerts:admin']) code
 ON CONFLICT DO NOTHING;
RESET ROLE;
