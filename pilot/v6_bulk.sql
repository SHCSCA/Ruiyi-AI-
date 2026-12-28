-- Optional M2 migration, separate from the installed V6 schema revision.
-- One immutable collector origin per store, scope, first receipt and review version.
CREATE TABLE IF NOT EXISTS v6.bulk_batch (
    batch_id text PRIMARY KEY CHECK (batch_id ~ '^[0-9a-f]{64}$'),
    store_id text NOT NULL REFERENCES v6.dim_stores(store_id),
    sid bigint NOT NULL CHECK (sid > 0),
    endpoint_id integer NOT NULL DEFAULT 53 CHECK (endpoint_id = 53),
    scope_id text NOT NULL CHECK (scope_id ~ '^[0-9a-f]{64}$'),
    scope jsonb NOT NULL CHECK (jsonb_typeof(scope) = 'object'),
    collector_version text NOT NULL,
    contract_version text NOT NULL,
    first_receipt_sha256 text NOT NULL CHECK (first_receipt_sha256 ~ '^[0-9a-f]{64}$'),
    expected_rows bigint NOT NULL CHECK (expected_rows >= 0),
    page_size integer NOT NULL CHECK (page_size BETWEEN 1 AND 1000),
    page_count integer NOT NULL DEFAULT 0 CHECK (page_count >= 0),
    received_rows bigint NOT NULL DEFAULT 0 CHECK (received_rows BETWEEN 0 AND expected_rows),
    state text NOT NULL DEFAULT 'partial' CHECK (state IN ('partial','checked','empty','quarantine')),
    issue text,
    manifest_sha256 text CHECK (manifest_sha256 ~ '^[0-9a-f]{64}$'),
    receipts_sha256 text CHECK (receipts_sha256 ~ '^[0-9a-f]{64}$'),
    verified_at timestamptz,
    FOREIGN KEY (contract_version,endpoint_id) REFERENCES v6.sys_contract(version,endpoint_id),
    CHECK (scope->>'endpoint' IS NOT DISTINCT FROM '/pb/openapi/newad/spNegativeTargetsOrKeywords'
           AND scope->>'endpoint_id' IS NOT DISTINCT FROM '53'
           AND scope->>'sid' IS NOT DISTINCT FROM sid::text
           AND COALESCE(scope#>>'{filters,target_type}' IN ('keyword','target'),false)),
    CHECK (state NOT IN ('checked','empty') OR
           (verified_at IS NOT NULL AND manifest_sha256 IS NOT NULL AND receipts_sha256 IS NOT NULL
            AND page_count > 0 AND issue IS NULL AND expected_rows = received_rows
            AND (state = 'empty') = (received_rows = 0)))
);

-- Only one persistent copy of the source envelope. PostgreSQL has native sha256
-- and jsonb but no portable gunzip; the offline reader supplies verified bytes.
CREATE TABLE IF NOT EXISTS v6.bulk_page (
    batch_id text NOT NULL REFERENCES v6.bulk_batch(batch_id),
    page_no integer NOT NULL CHECK (page_no >= 1),
    observed_at timestamptz NOT NULL,
    receipt jsonb NOT NULL CHECK (jsonb_typeof(receipt) = 'object'),
    receipt_sha256 text NOT NULL CHECK (receipt_sha256 ~ '^[0-9a-f]{64}$'),
    field_issues jsonb NOT NULL CHECK (jsonb_typeof(field_issues) = 'array'),
    row_count integer NOT NULL CHECK (row_count BETWEEN 0 AND 1000),
    through_count bigint NOT NULL CHECK (through_count >= row_count),
    body_sha256 text NOT NULL CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
    gzip_sha256 bytea NOT NULL CHECK (gzip_sha256 = sha256(body_gzip)),
    body_gzip bytea NOT NULL,
    next_cursor_sha256 text CHECK (next_cursor_sha256 ~ '^[0-9a-f]{64}$'),
    identities uuid[] NOT NULL CHECK (cardinality(identities) = row_count AND
                                     array_position(identities,NULL) IS NULL),
    PRIMARY KEY(batch_id,page_no),
    UNIQUE(batch_id,next_cursor_sha256),
    CHECK ((receipt->>'page')::integer IS NOT DISTINCT FROM page_no
           AND (receipt->>'records')::integer IS NOT DISTINCT FROM row_count
           AND (receipt->>'records_through_page')::bigint IS NOT DISTINCT FROM through_count
           AND receipt->>'sha256' IS NOT DISTINCT FROM body_sha256
           AND NOT (receipt->'request' ?| ARRAY['next_token','nextToken']))
);

-- Do not recompress gzip or dense 128-bit identity fingerprints with TOAST.
ALTER TABLE v6.bulk_page ALTER COLUMN body_gzip SET STORAGE EXTERNAL;
ALTER TABLE v6.bulk_page ALTER COLUMN identities SET STORAGE EXTERNAL;
REVOKE ALL ON v6.bulk_batch, v6.bulk_page FROM PUBLIC;

-- No opaque cursor, raw query parameters or response bytes on the read surface.
-- Empty is evidence of a request, never a populated business snapshot.
CREATE OR REPLACE VIEW v6.bulk_complete AS
SELECT b.batch_id,b.store_id,b.sid,b.scope_id,b.scope#>>'{filters,target_type}' AS target_type,
       b.contract_version,b.expected_rows,b.page_count,b.verified_at
FROM v6.bulk_batch b
WHERE b.state='checked' AND b.expected_rows>0 AND b.expected_rows=b.received_rows
      AND b.verified_at IS NOT NULL AND b.issue IS NULL
      AND EXISTS (
          SELECT FROM v6.bulk_page p WHERE p.batch_id=b.batch_id
          HAVING count(*)=b.page_count AND min(page_no)=1 AND max(page_no)=b.page_count
                 AND sum(row_count)=b.expected_rows AND max(through_count)=b.expected_rows
      );
REVOKE ALL ON v6.bulk_complete FROM PUBLIC;
