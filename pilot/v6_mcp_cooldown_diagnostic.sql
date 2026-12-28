-- Deploy as the existing test warehouse owner. No change to the rate window.
CREATE TABLE lx_source.mcp_rate_diagnostic (
    source text NOT NULL DEFAULT 'GOTONOVO-US' CHECK (source='GOTONOVO-US'),
    error_code smallint NOT NULL DEFAULT 429 CHECK (error_code=429),
    window_started_at timestamptz NOT NULL CHECK (isfinite(window_started_at)),
    received_at timestamptz NOT NULL CHECK (isfinite(received_at)),
    rpc_method text NOT NULL CHECK (rpc_method IN
        ('initialize','notifications/initialized','tools/list','tools/call')),
    tool text CHECK (tool IN ('help','search','action')),
    target_tool text CHECK (target_tool IN
        ('ad_operation_log_standard','ad_campaign_report','ad_campaign_group_report',
         'ad_campaign_keyword_report','ad_campaign_targeting_report',
         'ad_campaign_search_term_report','ad_campaign_product_report',
         'query_product_performance_asin_lists')),
    trace_id text CHECK (trace_id COLLATE "C" ~ '^[0-9a-fA-F]{32}\.[0-9]{13}$'),
    request_id text CHECK (request_id COLLATE "C" ~
        '^([0-9a-fA-F]{32}\.[0-9]{13}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12})$'),
    CHECK (rpc_method='tools/call' OR (tool IS NULL AND target_tool IS NULL)),
    CHECK (tool IS NOT NULL OR target_tool IS NULL)
);
REVOKE ALL ON TABLE lx_source.mcp_rate_diagnostic FROM PUBLIC;
REVOKE ALL ON TABLE lx_source.mcp_rate_diagnostic FROM ruiyi_pc_app;
GRANT INSERT (window_started_at,received_at,rpc_method,tool,target_tool,trace_id,request_id)
    ON TABLE lx_source.mcp_rate_diagnostic TO ruiyi_pc_app;
-- A duplicate in-flight rejection can carry either identifier. If neither
-- exists, record a single unnumbered incident per operation and rate window.
CREATE UNIQUE INDEX mcp_rate_diag_trace ON lx_source.mcp_rate_diagnostic (trace_id)
    WHERE trace_id IS NOT NULL;
CREATE UNIQUE INDEX mcp_rate_diag_request ON lx_source.mcp_rate_diagnostic (request_id)
    WHERE request_id IS NOT NULL;
CREATE UNIQUE INDEX mcp_rate_diag_unidentified ON lx_source.mcp_rate_diagnostic
    (window_started_at,rpc_method,tool,target_tool) NULLS NOT DISTINCT
    WHERE trace_id IS NULL AND request_id IS NULL;
