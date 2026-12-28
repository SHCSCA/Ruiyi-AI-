-- One row for the test store. No credentials, response bodies or user data.
-- Apply v6_mcp_cooldown_diagnostic.sql separately for insert-only 429 evidence.
CREATE TABLE lx_source.mcp_rate_window (
    source text PRIMARY KEY CHECK (source='GOTONOVO-US'),
    limited_at timestamptz,
    blocked_until timestamptz,
    last_request_at timestamptz,
    strikes smallint NOT NULL DEFAULT 0 CHECK (strikes BETWEEN 0 AND 4),
    CHECK ((strikes=0 AND limited_at IS NULL AND blocked_until IS NULL) OR
           (strikes>0 AND limited_at IS NOT NULL AND blocked_until IS NOT NULL AND
            isfinite(limited_at) AND isfinite(blocked_until) AND blocked_until>limited_at))
);
REVOKE ALL ON TABLE lx_source.mcp_rate_window FROM PUBLIC;
INSERT INTO lx_source.mcp_rate_window(source) VALUES ('GOTONOVO-US');
GRANT SELECT,UPDATE(limited_at,blocked_until,strikes,last_request_at) ON lx_source.mcp_rate_window TO ruiyi_pc_app;
