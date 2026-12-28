-- Keep a compressed JSONB array per group and page, not a second wide row table.
-- Expose the original row ordinal; only sealed batches can enter the workbench.
CREATE TABLE IF NOT EXISTS v6.negative_index (
    batch_id text NOT NULL REFERENCES v6.bulk_batch,
    page_no integer NOT NULL, profile_id text NOT NULL, campaign_id text NOT NULL, ad_group_id text,
    entries jsonb NOT NULL CHECK (jsonb_typeof(entries)='array' AND jsonb_array_length(entries)>0),
    UNIQUE NULLS NOT DISTINCT (batch_id,page_no,profile_id,campaign_id,ad_group_id),
    FOREIGN KEY (batch_id,page_no) REFERENCES v6.bulk_page
);
CREATE INDEX IF NOT EXISTS negative_lookup ON v6.negative_index
    (profile_id,campaign_id,ad_group_id,batch_id,page_no);
CREATE TABLE IF NOT EXISTS v6.negative_seal (
    batch_id text PRIMARY KEY REFERENCES v6.bulk_batch,
    row_count bigint NOT NULL, page_count int NOT NULL, first_received_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL, manifest_sha256 text NOT NULL, receipts_sha256 text NOT NULL,
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK(row_count>0 AND page_count>0 AND first_received_at<=received_at)
);
CREATE OR REPLACE VIEW v6.negative_snapshot AS
SELECT b.store_id,b.sid,b.batch_id,b.scope#>>'{filters,target_type}' AS target_type,
       b.scope_id,(b.scope#>>'{filters,campaign_id}') IS NOT NULL AS per_campaign,
       s.first_received_at,s.received_at,i.profile_id,i.campaign_id,i.ad_group_id,i.page_no,
       p.observed_at,(x.item->>0)::integer AS row_no,x.item#>>'{1,target_id}' AS target_id,
       x.item#>>'{1,negative_type}' AS negative_type,x.item#>>'{1,negative_text}' AS negative_text,
       x.item#>>'{1,negative_match_type}' AS negative_match_type,x.item#>>'{1,state}' AS state,
       x.item->1 AS raw_payload,s.verified_at
FROM v6.negative_index i JOIN v6.negative_seal s USING (batch_id)
JOIN v6.bulk_batch b USING (batch_id) JOIN v6.bulk_page p USING(batch_id,page_no)
CROSS JOIN LATERAL jsonb_array_elements(i.entries) AS x(item)
WHERE b.state='checked' AND b.issue IS NULL AND b.verified_at IS NOT NULL
  AND b.received_rows=b.expected_rows AND b.received_rows=s.row_count AND b.page_count=s.page_count
  AND b.manifest_sha256=s.manifest_sha256 AND b.receipts_sha256=s.receipts_sha256;
CREATE OR REPLACE VIEW v6.negative_coverage AS
SELECT b.store_id,b.sid,b.scope->>'profile_id' AS profile_id,b.batch_id,b.scope_id,
       b.scope#>>'{filters,target_type}' AS target_type,b.scope#>>'{filters,campaign_id}' AS campaign_id,
       b.state,b.received_rows,coalesce(s.first_received_at,p.observed_at) AS first_received_at,
       coalesce(s.received_at,p.observed_at) AS received_at,greatest(s.verified_at,b.verified_at) AS verified_at
FROM v6.bulk_batch b LEFT JOIN v6.negative_seal s USING(batch_id)
JOIN v6.bulk_page p ON p.batch_id=b.batch_id AND p.page_no=1
WHERE b.verified_at IS NOT NULL AND b.issue IS NULL AND b.received_rows=b.expected_rows
AND ((b.state='checked' AND b.page_count=s.page_count AND b.received_rows=s.row_count
      AND b.manifest_sha256=s.manifest_sha256 AND b.receipts_sha256=s.receipts_sha256)
  OR (b.state='empty' AND b.page_count=1 AND p.row_count=0 AND b.expected_rows=0));
-- Published snapshots are append-only. A new observation gets a different batch.
-- Serialize inserts and sealing with the same key used by project().
CREATE OR REPLACE FUNCTION v6.guard_negative_history() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $guard$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'negative_history_immutable';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('v6.bulk:' || NEW.batch_id,0));
    IF EXISTS (SELECT FROM v6.negative_seal s WHERE s.batch_id=NEW.batch_id) THEN
        RAISE EXCEPTION 'negative_batch_already_sealed';
    END IF;
    IF TG_TABLE_NAME = 'negative_seal' THEN
        IF NOT EXISTS (SELECT FROM v6.bulk_batch b JOIN v6.bulk_complete c USING(batch_id)
             WHERE b.batch_id=NEW.batch_id
             AND (b.expected_rows,b.page_count,b.manifest_sha256,b.receipts_sha256)
              = (NEW.row_count,NEW.page_count,NEW.manifest_sha256,NEW.receipts_sha256))
          OR EXISTS (SELECT FROM v6.bulk_page p LEFT JOIN
               (SELECT page_no,sum(jsonb_array_length(entries)) AS n
                  FROM v6.negative_index WHERE batch_id=NEW.batch_id GROUP BY page_no) i USING(page_no)
               WHERE p.batch_id=NEW.batch_id AND p.row_count <> coalesce(i.n,0)) THEN
            RAISE EXCEPTION 'negative_incomplete_projection';
        END IF;
    END IF;
    RETURN NEW;
END;
$guard$;
CREATE OR REPLACE TRIGGER negative_index_append BEFORE INSERT ON v6.negative_index
FOR EACH ROW EXECUTE FUNCTION v6.guard_negative_history();
CREATE OR REPLACE TRIGGER negative_seal_append BEFORE INSERT ON v6.negative_seal
FOR EACH ROW EXECUTE FUNCTION v6.guard_negative_history();
CREATE OR REPLACE TRIGGER negative_index_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.negative_index
FOR EACH STATEMENT EXECUTE FUNCTION v6.guard_negative_history();
CREATE OR REPLACE TRIGGER negative_seal_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.negative_seal
FOR EACH STATEMENT EXECUTE FUNCTION v6.guard_negative_history();
REVOKE ALL ON FUNCTION v6.guard_negative_history() FROM PUBLIC;
REVOKE ALL ON v6.negative_index,v6.negative_seal,v6.negative_snapshot,v6.negative_coverage FROM PUBLIC;
