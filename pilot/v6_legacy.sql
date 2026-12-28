-- An evidence snapshot is deliberately separate from a published business release.
-- Source digests cover the ordered logical records (including SQLite WAL state).
-- An unchanged source can belong to multiple batches without copying its rows.
CREATE SCHEMA IF NOT EXISTS v6;

CREATE TABLE IF NOT EXISTS v6.legacy_batch (
    batch_id        text PRIMARY KEY CHECK (batch_id ~ '^[0-9a-f]{64}$'),
    store_id        text NOT NULL,
    sid             bigint NOT NULL CHECK (sid > 0),
    mapping_version text NOT NULL,
    verified_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (batch_id, store_id)
);

CREATE TABLE IF NOT EXISTS v6.legacy_source (
    source_id       text PRIMARY KEY CHECK (source_id ~ '^[0-9a-f]{64}$'),
    store_id        text NOT NULL,
    origin          text NOT NULL,  -- relative file#table or schema.table
    source_kind     text NOT NULL CHECK (source_kind IN ('sqlite','postgres','json','archive')),
    disposition     text NOT NULL CHECK (disposition IN
        ('loaded','partial','excluded_sessions','archive_only','missing','uninitialized','unsupported')),
    descriptor      jsonb NOT NULL CHECK (jsonb_typeof(descriptor) = 'object'),
    content_sha256  text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    row_count       bigint NOT NULL CHECK (row_count >= 0),
    loaded_count    bigint NOT NULL CHECK (loaded_count >= 0),
    rejected_count  bigint NOT NULL CHECK (rejected_count >= 0),
    excluded_count  bigint NOT NULL CHECK (excluded_count >= 0),
    first_day       date,
    last_day        date,
    created_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (source_id, store_id, origin),
    CHECK (row_count = loaded_count + rejected_count + excluded_count),
    CHECK ((first_day IS NULL AND last_day IS NULL) OR
           (first_day IS NOT NULL AND last_day IS NOT NULL AND first_day <= last_day))
);

CREATE TABLE IF NOT EXISTS v6.legacy_manifest (
    batch_id        text NOT NULL,
    store_id        text NOT NULL,
    origin          text NOT NULL,
    source_id       text NOT NULL,
    PRIMARY KEY (batch_id, origin),
    FOREIGN KEY (batch_id, store_id) REFERENCES v6.legacy_batch (batch_id, store_id),
    FOREIGN KEY (source_id, store_id, origin) REFERENCES v6.legacy_source (source_id, store_id, origin)
);

CREATE TABLE IF NOT EXISTS v6.legacy_row (
    source_id       text NOT NULL REFERENCES v6.legacy_source,
    ordinal         bigint NOT NULL CHECK (ordinal > 0),
    source_key      jsonb NOT NULL CHECK (jsonb_typeof(source_key) = 'object'),
    business_day    date,
    raw_payload     jsonb NOT NULL,
    row_sha256      text NOT NULL CHECK (row_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (source_id, ordinal)
);
CREATE INDEX IF NOT EXISTS legacy_row_days ON v6.legacy_row (source_id, business_day);

-- Password material is never included in the general JSON records. Preserve the
-- existing PBKDF2 parameters and lock state. No session IDs or signing keys.
CREATE TABLE IF NOT EXISTS v6.legacy_account (
    source_id       text NOT NULL REFERENCES v6.legacy_source,
    ordinal         bigint NOT NULL CHECK (ordinal > 0),
    username        text NOT NULL,
    role            text NOT NULL CHECK (role IN ('viewer','operator','admin')),
    salt            bytea NOT NULL CHECK (octet_length(salt) = 16),
    password_hash   bytea NOT NULL CHECK (octet_length(password_hash) = 32),
    active          boolean NOT NULL,
    failures        bigint NOT NULL CHECK (failures >= 0),
    locked_until    bigint NOT NULL CHECK (locked_until >= 0),
    row_sha256      text NOT NULL CHECK (row_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (source_id, ordinal),
    UNIQUE (source_id, username)
);

-- Locate rejected rows by ordinal in the immutable source and its fingerprint.
-- Never persist a raw secret, a session ID, or a rejected payload here.
CREATE TABLE IF NOT EXISTS v6.legacy_quarantine (
    source_id       text NOT NULL REFERENCES v6.legacy_source,
    ordinal         bigint NOT NULL CHECK (ordinal > 0),
    reason          text NOT NULL,
    row_sha256      text NOT NULL CHECK (row_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (source_id, ordinal)
);

CREATE OR REPLACE VIEW v6.legacy_daily_counts AS
    SELECT m.batch_id, m.store_id, m.origin, r.business_day, count(*) AS records
    FROM v6.legacy_manifest m JOIN v6.legacy_row r USING (source_id)
    GROUP BY m.batch_id, m.store_id, m.origin, r.business_day;

REVOKE ALL ON v6.legacy_account, v6.legacy_row, v6.legacy_quarantine,
              v6.legacy_source, v6.legacy_batch, v6.legacy_manifest,
              v6.legacy_daily_counts FROM PUBLIC;
