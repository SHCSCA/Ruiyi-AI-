-- Rebuildable preview-only product directory, isolated from captures and publication.
-- No triggers or writes to business tables. A replacement is visible only after read-back.
CREATE TABLE IF NOT EXISTS v6.dws_product_window (
    projection_id text PRIMARY KEY CHECK (projection_id ~ '^[a-f0-9]{64}$'),
    store_id text NOT NULL,
    scope_id text NOT NULL,
    release_id bigint NOT NULL,
    stage text NOT NULL CHECK (stage='preview'),
    manifest_sha256 text NOT NULL,
    first_day date NOT NULL,
    last_day date NOT NULL CHECK (last_day>=first_day),
    level text NOT NULL CHECK (level IN ('parent','child')),
    reference_batch text,
    dictionary_version text NOT NULL,
    layout_version text NOT NULL,
    item_count integer NOT NULL CHECK (item_count>0),
    block_hashes text[] NOT NULL CHECK (cardinality(block_hashes)>0),
    root_sha256 text NOT NULL CHECK (root_sha256 ~ '^[a-f0-9]{64}$'),
    built_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (release_id,store_id,scope_id) REFERENCES v6.sys_release(release_id,store_id,scope_id),
    FOREIGN KEY (store_id,scope_id,reference_batch) REFERENCES v6.sys_batch(store_id,scope_id,batch_id)
);
CREATE INDEX IF NOT EXISTS dws_product_window_scope
 ON v6.dws_product_window (store_id,scope_id,release_id,first_day,last_day,level);

-- Preserve JSON decimal literals (including scale) independently of JSONB normalization.
CREATE TABLE IF NOT EXISTS v6.dws_product_window_block (
    projection_id text NOT NULL REFERENCES v6.dws_product_window,
    block_no integer NOT NULL CHECK (block_no>=0),
    payload text NOT NULL,
    PRIMARY KEY (projection_id,block_no)
);
REVOKE ALL ON v6.dws_product_window,v6.dws_product_window_block FROM PUBLIC;
