-- Separate M2 migration. No changes to the original unscoped draft keys.
CREATE TABLE IF NOT EXISTS v6.sys_term_seed (
    store_id text PRIMARY KEY REFERENCES v6.dim_stores,
    sid bigint NOT NULL CHECK (sid > 0),
    legacy_batch text NOT NULL,
    sources jsonb NOT NULL CHECK (jsonb_typeof(sources)='object'),
    imported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (legacy_batch,store_id) REFERENCES v6.legacy_batch(batch_id,store_id)
);

-- A review ID and an operations ID can have the same text without denoting
-- the same historical identity. Explicit resets remain as versioned rows.
CREATE TABLE IF NOT EXISTS v6.dwd_term_change (
    store_id text NOT NULL REFERENCES v6.dim_stores,
    channel text NOT NULL CHECK (channel IN ('review','ops')),
    term_hash text NOT NULL CHECK (term_hash ~ '^[0-9a-f]{64}$'),
    revision bigint NOT NULL CHECK (revision > 0),
    reviewed boolean,
    ops_status text CHECK (ops_status IN ('TO_NEGATE','TO_SCALE','REVIEWED','UNMARKED')),
    updated_by text NOT NULL CHECK (length(trim(updated_by)) > 0),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    legacy_batch text,
    PRIMARY KEY(store_id,channel,term_hash,revision),
    FOREIGN KEY(legacy_batch,store_id) REFERENCES v6.legacy_batch(batch_id,store_id),
    CHECK ((channel='review' AND reviewed IS NOT NULL AND ops_status IS NULL)
        OR (channel='ops' AND reviewed IS NULL AND ops_status IS NOT NULL))
);

CREATE OR REPLACE VIEW v6.term_current AS
SELECT DISTINCT ON (store_id,channel,term_hash)
       store_id,channel,term_hash,revision,reviewed,ops_status,updated_by,updated_at,legacy_batch
FROM v6.dwd_term_change
ORDER BY store_id,channel,term_hash,revision DESC;

-- Preserve observation revisions. A NULL rank is a confirmed no-placement
-- observation. A missing observation is represented by no row.
CREATE TABLE IF NOT EXISTS v6.dwd_rank_observation (
    store_id text NOT NULL REFERENCES v6.dim_stores,
    marketplace text NOT NULL CHECK (marketplace='US'),
    child_asin text NOT NULL CHECK (child_asin ~ '^[A-Z0-9]{10}$'),
    keyword text NOT NULL CHECK (length(trim(keyword))>0),
    rank_type text NOT NULL CHECK (rank_type IN ('organic','advertising')),
    snapshot_date date NOT NULL,
    observed_at timestamptz NOT NULL,
    total_rank integer CHECK (total_rank > 0),
    position text,
    page_rank integer CHECK (page_rank > 0),
    legacy_batch text,
    PRIMARY KEY(store_id,marketplace,child_asin,keyword,rank_type,snapshot_date,observed_at),
    FOREIGN KEY(legacy_batch,store_id) REFERENCES v6.legacy_batch(batch_id,store_id),
    CHECK ((total_rank IS NULL AND position IS NULL AND page_rank IS NULL)
        OR (total_rank IS NOT NULL AND position IS NOT NULL AND
            ((rank_type='organic' AND position='or') OR
             (rank_type='advertising' AND position IN ('sp','sb','sbv')))))
);
REVOKE ALL ON v6.sys_term_seed,v6.dwd_term_change,v6.term_current,v6.dwd_rank_observation FROM PUBLIC;
