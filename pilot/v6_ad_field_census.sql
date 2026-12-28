-- Optional projection keyed by immutable origin, wire contract and profiling semantics.
-- No business values, search terms, opaque tokens or payloads in this table.
CREATE TABLE IF NOT EXISTS v6.ad_field_census (
    store_id text NOT NULL REFERENCES v6.dim_stores(store_id),
    sid bigint NOT NULL CHECK (sid>0),
    endpoint_id integer NOT NULL CHECK (endpoint_id BETWEEN 1 AND 66),
    origin text NOT NULL CHECK (origin IN ('ods','sealed')),
    batch_id text NOT NULL CHECK (batch_id ~ '^[0-9a-f]{64}$'),
    revision text NOT NULL,
    contract_version text NOT NULL,
    row_count bigint NOT NULL CHECK (row_count>0),
    stats jsonb NOT NULL CHECK (jsonb_typeof(stats)='object'),
    evidence_sha256 text NOT NULL CHECK(evidence_sha256 ~ '^[0-9a-f]{64}$'),
    reviewed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,sid,endpoint_id,origin,batch_id,revision),
    CHECK (origin='ods' OR endpoint_id=53),
    FOREIGN KEY(contract_version,endpoint_id) REFERENCES v6.sys_contract(version,endpoint_id)
);
REVOKE ALL ON v6.ad_field_census FROM PUBLIC;
