-- M2 additive migration. Unversioned M1 checkpoints remain available, but cannot be leased.
ALTER TABLE v6.sys_capture_checkpoint
    ADD COLUMN IF NOT EXISTS scope_id text CHECK (scope_id ~ '^[a-f0-9]{64}$'),
    ADD COLUMN IF NOT EXISTS slot timestamptz,
    ADD COLUMN IF NOT EXISTS not_before timestamptz,
    ADD COLUMN IF NOT EXISTS run_id uuid,
    ADD COLUMN IF NOT EXISTS lease_id uuid,
    ADD COLUMN IF NOT EXISTS worker_sha256 text,
    ADD COLUMN IF NOT EXISTS page_no integer NOT NULL DEFAULT 0 CHECK (page_no >= 0),
    ADD COLUMN IF NOT EXISTS next_offset bigint NOT NULL DEFAULT 0 CHECK (next_offset >= 0),
    ADD COLUMN IF NOT EXISTS expected_rows bigint CHECK (expected_rows >= 0),
    ADD COLUMN IF NOT EXISTS completed_at timestamptz;

CREATE UNIQUE INDEX IF NOT EXISTS capture_slot_identity
    ON v6.sys_capture_checkpoint(store_id,endpoint,scope_id,report_date,slot)
    WHERE scope_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS capture_first_close
    ON v6.sys_capture_checkpoint(store_id,endpoint,scope_id,report_date)
    WHERE phase='close' AND scope_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS capture_pending
    ON v6.sys_capture_checkpoint(store_id,endpoint,scope_id,not_before)
    WHERE status IN ('pending','retry','running') AND scope_id IS NOT NULL;

-- The highest claimed slot for each day fences slower workers, even for different task keys.
CREATE TABLE IF NOT EXISTS v6.sys_capture_fence (
    store_id text NOT NULL, endpoint text NOT NULL, scope_id text NOT NULL, report_date date NOT NULL,
    slot timestamptz NOT NULL, task_key text NOT NULL,
    PRIMARY KEY (store_id,endpoint,scope_id,report_date),
    FOREIGN KEY (store_id,task_key) REFERENCES v6.sys_capture_checkpoint
);

-- Store only the receipt for a durably staged page. Never persist auth parameters or raw cursors.
CREATE TABLE IF NOT EXISTS v6.sys_capture_page (
    store_id text NOT NULL, task_key text NOT NULL, run_id uuid NOT NULL,
    page_no int NOT NULL CHECK(page_no>0), next_offset bigint NOT NULL CHECK(next_offset>=0),
    expected_rows bigint CHECK(expected_rows>=next_offset),
    page_sha256 text NOT NULL CHECK(page_sha256 ~ '^[0-9a-f]{64}$'),
    committed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (store_id,task_key,run_id,page_no),
    FOREIGN KEY (store_id,task_key) REFERENCES v6.sys_capture_checkpoint
);

-- Independent endpoint cooldowns and one spend record per actual request reservation.
CREATE TABLE IF NOT EXISTS v6.sys_capture_gate (
    store_id text NOT NULL REFERENCES v6.dim_stores, endpoint text NOT NULL,
    paused boolean NOT NULL DEFAULT false, not_before timestamptz NOT NULL,
    reason text CHECK(reason IN ('auth','permission','rate_limit')),
    PRIMARY KEY(store_id,endpoint)
);
CREATE TABLE IF NOT EXISTS v6.sys_capture_request (
    store_id text NOT NULL, endpoint text NOT NULL, task_key text NOT NULL,
    used_at timestamptz NOT NULL, request_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    FOREIGN KEY (store_id,task_key) REFERENCES v6.sys_capture_checkpoint
);
CREATE INDEX IF NOT EXISTS capture_request_store ON v6.sys_capture_request(store_id,used_at DESC);
CREATE INDEX IF NOT EXISTS capture_request_endpoint ON v6.sys_capture_request(store_id,endpoint,used_at DESC);

REVOKE ALL ON v6.sys_capture_checkpoint, v6.sys_capture_fence, v6.sys_capture_page,
              v6.sys_capture_gate, v6.sys_capture_request FROM PUBLIC;

-- Ordinary DML takes compatible shared locks. Only the short check-and-enqueue
-- transaction acquires an exclusive lock, never a network call or a batch download.
CREATE OR REPLACE FUNCTION v6.guard_product_queue_write() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $$
BEGIN
    PERFORM pg_catalog.pg_advisory_xact_lock_shared(
        pg_catalog.hashtextextended('ruiyi:v6:product-queue-write',0));
    RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION v6.guard_product_queue_write() FROM PUBLIC;

DROP TRIGGER IF EXISTS sys_capture_checkpoint_queue_guard ON v6.sys_capture_checkpoint;
CREATE TRIGGER sys_capture_checkpoint_queue_guard
BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON v6.sys_capture_checkpoint
FOR EACH STATEMENT EXECUTE FUNCTION v6.guard_product_queue_write();
DROP TRIGGER IF EXISTS sys_capture_gate_queue_guard ON v6.sys_capture_gate;
CREATE TRIGGER sys_capture_gate_queue_guard
BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON v6.sys_capture_gate
FOR EACH STATEMENT EXECUTE FUNCTION v6.guard_product_queue_write();
DROP TRIGGER IF EXISTS sys_capture_fence_queue_guard ON v6.sys_capture_fence;
CREATE TRIGGER sys_capture_fence_queue_guard
BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON v6.sys_capture_fence
FOR EACH STATEMENT EXECUTE FUNCTION v6.guard_product_queue_write();
DROP TRIGGER IF EXISTS dim_stores_queue_guard ON v6.dim_stores;
CREATE TRIGGER dim_stores_queue_guard
BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON v6.dim_stores
FOR EACH STATEMENT EXECUTE FUNCTION v6.guard_product_queue_write();
