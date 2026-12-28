-- Independent application settings migration. Never copy a category onto current children.
ALTER TABLE v6.dim_asin_profiles
    ADD COLUMN IF NOT EXISTS revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    ALTER COLUMN rank_keywords DROP NOT NULL,
    ALTER COLUMN rank_keywords DROP DEFAULT;

CREATE TABLE IF NOT EXISTS v6.dim_parent_categories (
    store_id text NOT NULL REFERENCES v6.dim_stores(store_id),
    parent_asin text NOT NULL,
    category text CHECK (category IN ('shower','faucet','tub','unclassified')),
    revision bigint NOT NULL CHECK (revision > 0),
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    PRIMARY KEY(store_id,parent_asin)
);

-- Null rank keywords mean "not yet configured", an empty array means "cleared".
-- A null category represents a cleared override and survives a snapshot replay.
CREATE TABLE IF NOT EXISTS v6.sys_profile_history (
    store_id text NOT NULL REFERENCES v6.dim_stores(store_id),
    kind text NOT NULL CHECK (kind IN ('child','parent','rules')),
    object_id text NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    values_json jsonb NOT NULL CHECK (jsonb_typeof(values_json)='object'),
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL,
    source_batch text,
    PRIMARY KEY(store_id,kind,object_id,revision),
    FOREIGN KEY(source_batch,store_id) REFERENCES v6.legacy_batch(batch_id,store_id)
);
REVOKE ALL ON v6.dim_parent_categories,v6.sys_profile_history FROM PUBLIC;
