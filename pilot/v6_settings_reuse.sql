-- Optional additive migration, run by the schema owner in one transaction.
-- Keep v6.ods_record as the physical table (COPY, PK and existing FKs).
-- No UPDATE, DELETE, backfill, triggers, functions or automatic grants.
CREATE TABLE IF NOT EXISTS v6.ods_setting_reference (
    batch_id text PRIMARY KEY,
    owner_id text NOT NULL,
    store_id text NOT NULL,
    sid bigint NOT NULL CHECK (sid>0),
    scope_id text NOT NULL CHECK (scope_id ~ '^[0-9a-f]{64}$'),
    report_date date NOT NULL,
    contract_version text NOT NULL CHECK (contract_version LIKE '%+lx-ads/3.0.0'),
    endpoint_id integer NOT NULL CHECK (endpoint_id BETWEEN 48 AND 52),
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    page_count integer NOT NULL CHECK (page_count>0),
    row_count bigint NOT NULL CHECK (row_count>0),
    -- Only a physical owner has a non-null anchor. An alias cannot itself
    -- become a target, even transiently or across store, day or dictionary.
    anchor text GENERATED ALWAYS AS
        (CASE WHEN batch_id=owner_id THEN batch_id END) STORED,
    FOREIGN KEY (store_id,scope_id,batch_id)
        REFERENCES v6.sys_batch (store_id,scope_id,batch_id),
    UNIQUE (anchor,store_id,sid,scope_id,report_date,contract_version,endpoint_id,
            content_sha256,page_count,row_count),
    FOREIGN KEY (owner_id,store_id,sid,scope_id,report_date,contract_version,endpoint_id,
                 content_sha256,page_count,row_count)
        REFERENCES v6.ods_setting_reference
            (anchor,store_id,sid,scope_id,report_date,contract_version,endpoint_id,
             content_sha256,page_count,row_count)
);
CREATE UNIQUE INDEX IF NOT EXISTS ods_setting_owner_identity
    ON v6.ods_setting_reference
       (store_id,sid,scope_id,report_date,contract_version,endpoint_id,content_sha256)
    WHERE batch_id=owner_id;

-- Keep both batch_id outputs as bare keys for predicate pushdown. The caller
-- still joins v6.ods_response on the OBSERVATION batch and its own page_no.
-- A mapped batch with any physical rows is inconsistent. Neither branch is
-- allowed to turn that overlap into a successful roster.
CREATE OR REPLACE VIEW v6.ods_record_resolved AS
    SELECT r.batch_id,r.page_no,r.row_no,r.raw_payload,r.nested_json
    FROM v6.ods_record r
    WHERE NOT EXISTS (SELECT FROM v6.ods_setting_reference a
                      WHERE a.batch_id=r.batch_id AND a.owner_id<>a.batch_id)
    UNION ALL
    SELECT a.batch_id,r.page_no,r.row_no,r.raw_payload,r.nested_json
    FROM v6.ods_setting_reference a
    JOIN v6.sys_batch b ON b.batch_id=a.batch_id
    JOIN v6.sys_batch s ON s.batch_id=a.owner_id
    JOIN v6.ods_record r ON r.batch_id=a.owner_id
    JOIN v6.ods_response p ON p.batch_id=a.batch_id AND p.page_no=r.page_no
    JOIN v6.ods_response o ON o.batch_id=a.owner_id AND o.page_no=r.page_no
    WHERE a.batch_id<>a.owner_id
      AND (b.store_id,b.sid,b.scope_id,b.contract_version,b.first_day,b.last_day,
           b.page_count,b.received_rows,b.expected_rows,b.source_kind,b.state,b.currency)=
          (a.store_id,a.sid,a.scope_id,a.contract_version,a.report_date,a.report_date,
           a.page_count,a.row_count,a.row_count,'response','captured','USD')
      AND (s.store_id,s.sid,s.scope_id,s.contract_version,s.first_day,s.last_day,
           s.page_count,s.received_rows,s.expected_rows,s.source_kind,s.state,s.currency)=
          (a.store_id,a.sid,a.scope_id,a.contract_version,a.report_date,a.report_date,
           a.page_count,a.row_count,a.row_count,'response','captured','USD')
      AND b.issues->'blocking'='[]'::jsonb AND s.issues->'blocking'='[]'::jsonb
      AND b.endpoint=s.endpoint AND b.scope=s.scope
      AND b.scope->>'endpoint'=b.endpoint AND b.scope->>'zone'='America/Los_Angeles'
      AND b.scope->>'profile_id' ~ '^[1-9][0-9]{0,30}$'
      AND b.scope->'filters'=jsonb_build_object('sid',a.sid::text)
      AND b.endpoint=CASE a.endpoint_id
          WHEN 48 THEN '/pb/openapi/newad/spCampaigns'
          WHEN 49 THEN '/pb/openapi/newad/spAdGroups'
          WHEN 50 THEN '/pb/openapi/newad/spProductAds'
          WHEN 51 THEN '/pb/openapi/newad/spKeywords'
          WHEN 52 THEN '/pb/openapi/newad/spTargets' END
      AND s.received_at<=s.verified_at AND s.received_at<=b.received_at
      AND (b.verified_at IS NULL OR b.verified_at>=greatest(s.verified_at,b.received_at))
      AND p.row_count=o.row_count AND p.total=a.row_count AND o.total=a.row_count
      AND p.observed_at<=b.received_at AND o.observed_at<=s.received_at
      AND (p.observed_at AT TIME ZONE 'America/Los_Angeles')::date=a.report_date
      AND (o.observed_at AT TIME ZONE 'America/Los_Angeles')::date=a.report_date
      AND NOT EXISTS (SELECT FROM v6.ods_record d WHERE d.batch_id=a.batch_id);

REVOKE ALL ON v6.ods_setting_reference,v6.ods_record_resolved FROM PUBLIC;
-- Deployment grants are intentionally separate. Writer needs SELECT, INSERT
-- on ods_setting_reference and SELECT on ods_record_resolved. Audit needs
-- SELECT. PC app needs only SELECT(batch_id,page_no,row_no,raw_payload)
-- on ods_record_resolved, with no access to the mapping or response bytes.
