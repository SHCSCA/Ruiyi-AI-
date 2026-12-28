-- In-flight pages are committed before the next request, even when a worker dies.
-- On successful ingestion the canonical ODS copy replaces the transient copy.
CREATE TABLE IF NOT EXISTS v6.sys_product_inflight (
    store_id text NOT NULL, task_key text NOT NULL, run_id uuid NOT NULL, page_no integer NOT NULL,
    meta jsonb NOT NULL, body_gzip bytea NOT NULL,
    compressed_sha256 bytea NOT NULL CHECK (compressed_sha256=sha256(body_gzip)),
    PRIMARY KEY(store_id,task_key,run_id,page_no),
    FOREIGN KEY (store_id,task_key,run_id,page_no) REFERENCES v6.sys_capture_page
        DEFERRABLE INITIALLY DEFERRED
);
REVOKE ALL ON v6.sys_product_inflight FROM PUBLIC;
