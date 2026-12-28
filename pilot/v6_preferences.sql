-- The application lane has no dependency on the V5 public warehouse tables.
CREATE TABLE IF NOT EXISTS v6.sys_user_preferences (
    user_id text NOT NULL,
    store_id text NOT NULL REFERENCES v6.dim_stores,
    pref_key text NOT NULL,
    pref_value jsonb NOT NULL CHECK (jsonb_typeof(pref_value)='array'),
    revision bigint NOT NULL CHECK (revision>0),
    updated_at timestamptz NOT NULL,
    PRIMARY KEY(user_id,store_id,pref_key)
);
CREATE TABLE IF NOT EXISTS v6.sys_preference_revision (
    user_id text NOT NULL,
    store_id text NOT NULL,
    pref_key text NOT NULL,
    revision bigint NOT NULL CHECK (revision>0),
    pref_value jsonb NOT NULL CHECK (jsonb_typeof(pref_value)='array'),
    updated_at timestamptz NOT NULL,
    source_batch text,
    PRIMARY KEY(user_id,store_id,pref_key,revision),
    FOREIGN KEY(user_id,store_id,pref_key) REFERENCES v6.sys_user_preferences,
    FOREIGN KEY(source_batch,store_id) REFERENCES v6.legacy_batch(batch_id,store_id)
);
CREATE TABLE IF NOT EXISTS v6.legacy_pilot_inspection (
    batch_id text NOT NULL,
    store_id text NOT NULL,
    source_id text NOT NULL,
    ordinal bigint NOT NULL,
    evidence_scope text NOT NULL DEFAULT 'legacy_pilot' CHECK (evidence_scope='legacy_pilot'),
    inspection_date date NOT NULL,
    report_date date NOT NULL CHECK (report_date=inspection_date-1),
    publication_sha256 text NOT NULL CHECK (publication_sha256 ~ '^[a-f0-9]{64}$'),
    operator_id text NOT NULL,
    completed_at timestamptz NOT NULL,
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence)='object'),
    PRIMARY KEY(batch_id,store_id,inspection_date),
    FOREIGN KEY(batch_id,store_id) REFERENCES v6.legacy_batch(batch_id,store_id),
    FOREIGN KEY(source_id,ordinal) REFERENCES v6.legacy_row(source_id,ordinal)
);
-- Reviewed scope is deliberately narrower than the historical pilot checklist.
CREATE TABLE IF NOT EXISTS v6.sys_daily_inspection (
    store_id text NOT NULL,
    scope_id text NOT NULL,
    release_id bigint NOT NULL,
    batch_id text NOT NULL,
    inspection_date date NOT NULL,
    report_date date NOT NULL CHECK (report_date=inspection_date-1),
    evidence_scope text NOT NULL CHECK (evidence_scope='verified_product_daily'),
    revision text NOT NULL CHECK (revision ~ '^[a-f0-9]{64}$'),
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence)='object'),
    operator_id text NOT NULL,
    completed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(store_id,scope_id,release_id,report_date),
    FOREIGN KEY(release_id,store_id,scope_id) REFERENCES v6.sys_release(release_id,store_id,scope_id),
    FOREIGN KEY(release_id,report_date) REFERENCES v6.sys_release_day(release_id,report_date),
    FOREIGN KEY(store_id,scope_id,batch_id) REFERENCES v6.sys_batch(store_id,scope_id,batch_id)
);
REVOKE ALL ON v6.sys_user_preferences,v6.sys_preference_revision,
    v6.legacy_pilot_inspection,v6.sys_daily_inspection FROM PUBLIC;
