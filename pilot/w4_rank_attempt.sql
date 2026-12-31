-- S1.1: the installation owner creates these two append-only records in one transaction.
-- Worker reads are confined to the already-authorized history identity and bound child.
CREATE TABLE IF NOT EXISTS w4.xiyou_rank_attempt (
    store_id text NOT NULL CHECK (store_id='GOTONOVO-US'),
    marketplace text NOT NULL CHECK (marketplace='US'),
    slot timestamptz NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal>=0),
    child_asin text NOT NULL CHECK (child_asin ~ '^[A-Z0-9]{10}$'),
    keyword text NOT NULL CHECK (length(keyword) BETWEEN 1 AND 160),
    report_day date NOT NULL,
    lane text NOT NULL,
    attempt smallint NOT NULL,
    claimed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (store_id,marketplace,slot,child_asin,keyword),
    UNIQUE (store_id,marketplace,child_asin,keyword,report_day,lane,attempt),
    FOREIGN KEY (store_id,marketplace,slot) REFERENCES w4.xiyou_run,
    CHECK ((lane='rolling' AND attempt BETWEEN 1 AND 2 AND report_day NOT IN (DATE '2026-12-28',DATE '2026-12-29'))
        OR (lane='repair' AND attempt=1 AND report_day IN (DATE '2026-12-28',DATE '2026-12-29'))),
    CHECK (report_day < (slot AT TIME ZONE 'America/Los_Angeles')::date)
);
CREATE INDEX IF NOT EXISTS xiyou_attempt_receipt ON w4.xiyou_rank_attempt
    (store_id,marketplace,slot,ordinal);

-- No row is inserted by installation. Each stage requires an independent administrator action.
CREATE TABLE IF NOT EXISTS w4.xiyou_rank_repair_gate (
    store_id text NOT NULL CHECK (store_id='GOTONOVO-US'),
    marketplace text NOT NULL CHECK (marketplace='US'),
    phase text NOT NULL CHECK (phase IN ('verify','expand')),
    roster_digest text NOT NULL CHECK (roster_digest ~ '^[0-9a-f]{64}$'),
    approved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (store_id,marketplace,phase)
);
REVOKE ALL ON w4.xiyou_rank_attempt,w4.xiyou_rank_repair_gate FROM PUBLIC,ruiyi_pc_app,ruiyi_web_reader;
ALTER TABLE w4.xiyou_rank_attempt ENABLE ROW LEVEL SECURITY;
ALTER TABLE w4.xiyou_rank_attempt FORCE ROW LEVEL SECURITY;
ALTER TABLE w4.xiyou_rank_repair_gate ENABLE ROW LEVEL SECURITY;
ALTER TABLE w4.xiyou_rank_repair_gate FORCE ROW LEVEL SECURITY;
DO $policies$
BEGIN
 IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w4' AND tablename='xiyou_rank_attempt'
                AND policyname='rank_attempt_owner') THEN
   CREATE POLICY rank_attempt_owner ON w4.xiyou_rank_attempt FOR SELECT TO CURRENT_USER
     USING (store_id='GOTONOVO-US' AND marketplace='US');
   CREATE POLICY rank_attempt_history ON w4.xiyou_rank_attempt TO ruiyi_pc_app
     USING (session_user=current_user AND current_setting('application_name')='ruiyi-ads-history'
       AND store_id=current_setting('w4.store',true) AND marketplace='US'
       AND child_asin=current_setting('w4.selected_child',true));
 END IF;
 IF NOT EXISTS (SELECT FROM pg_policies WHERE schemaname='w4' AND tablename='xiyou_rank_repair_gate'
                AND policyname='rank_gate_owner') THEN
   CREATE POLICY rank_gate_owner ON w4.xiyou_rank_repair_gate TO CURRENT_USER
     USING (store_id='GOTONOVO-US' AND marketplace='US') WITH CHECK
       (store_id='GOTONOVO-US' AND marketplace='US' AND session_user=current_user);
   CREATE POLICY rank_gate_history ON w4.xiyou_rank_repair_gate FOR SELECT TO ruiyi_pc_app
     USING (session_user=current_user AND current_setting('application_name')='ruiyi-ads-history'
       AND store_id=current_setting('w4.store',true) AND marketplace='US');
 END IF;
END
$policies$;
GRANT SELECT,INSERT ON w4.xiyou_rank_attempt TO ruiyi_pc_app;
GRANT SELECT ON w4.xiyou_rank_repair_gate TO ruiyi_pc_app;
