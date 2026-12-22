-- Ad entities with an entirely unreported metrics section. The original
-- lives once in lx_source.receipt. No money, counters or numeric estimates
-- enter this table. The first complete pending observation stays immutable.
CREATE TABLE IF NOT EXISTS lx_source.pending_metric_page (
    store_id text NOT NULL,
    sid bigint NOT NULL,
    profile_id text NOT NULL,
    report_day date NOT NULL,
    tool_id text NOT NULL CHECK(tool_id IN ('ad_campaign_product_report','ad_campaign_report')),
    page_no integer NOT NULL CHECK(page_no BETWEEN 1 AND 50),
    receipt_id text NOT NULL CHECK(receipt_id ~ '^[0-9a-f]{64}$'),
    report_rows integer NOT NULL CHECK(report_rows BETWEEN 1 AND 40000),
    entities jsonb NOT NULL CHECK(jsonb_typeof(entities)='array'),
    manifest_sha256 text NOT NULL CHECK(manifest_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY(store_id,profile_id,tool_id,report_day,page_no),
    UNIQUE(store_id,receipt_id),
    FOREIGN KEY(store_id,sid,profile_id) REFERENCES lx_source.binding(store_id,sid,profile_id),
    FOREIGN KEY(store_id,receipt_id) REFERENCES lx_source.receipt(store_id,receipt_id),
    CHECK(CASE WHEN tool_id='ad_campaign_product_report' THEN
              report_rows<=40000 AND page_no<=40 AND
              jsonb_array_length(entities)=least(1000,report_rows-1000*(page_no-1))
          ELSE
              report_rows<=10000 AND
              jsonb_array_length(entities)=least(200,report_rows-200*(page_no-1))
          END AND jsonb_array_length(entities)>0)
);
REVOKE ALL ON lx_source.pending_metric_page FROM PUBLIC;
