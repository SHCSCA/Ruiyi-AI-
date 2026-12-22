-- Apply once as the owner of the existing shared MCP window, in one transaction.
-- Operator tickets are never issued by a timer or by the workbench login.
CREATE TABLE lx_source.mcp_supplement_ticket (
    proof text PRIMARY KEY CHECK (proof COLLATE "C" ~ '^[0-9a-f]{64}$'),
    report_day date NOT NULL CHECK (isfinite(report_day)),
    release_id bigint NOT NULL CHECK (release_id BETWEEN 1000000001 AND 1999999999),
    approved_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(approved_at)),
    calls int NOT NULL DEFAULT 0 CHECK (calls BETWEEN 0 AND 7),
    claimed_by text CHECK (claimed_by COLLATE "C" ~ '^[0-9a-f]{32}$'),
    last_at timestamptz CHECK (isfinite(last_at)),
    CHECK ((calls=0 AND claimed_by IS NULL AND last_at IS NULL) OR
           (calls>0 AND claimed_by IS NOT NULL AND last_at IS NOT NULL AND last_at>=approved_at))
);
CREATE TABLE lx_source.mcp_timing_supplement (
    store_id text NOT NULL CHECK (store_id='GOTONOVO-US'),
    sid bigint NOT NULL CHECK (sid>0),
    profile_id text NOT NULL CHECK (profile_id COLLATE "C" ~ '^[1-9][0-9]{0,30}$'),
    report_day date NOT NULL,
    capture_id text NOT NULL UNIQUE CHECK (capture_id COLLATE "C" ~ '^[0-9a-f]{64}$'),
    release_id bigint NOT NULL CHECK (release_id BETWEEN 1000000001 AND 1999999999),
    verified_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (report_day=(verified_at AT TIME ZONE 'America/Los_Angeles')::date),
    PRIMARY KEY (store_id,report_day)
);
REVOKE ALL ON lx_source.mcp_supplement_ticket,lx_source.mcp_timing_supplement FROM PUBLIC,ruiyi_pc_app;
GRANT SELECT ON lx_source.mcp_timing_supplement TO ruiyi_pc_app;
GRANT INSERT(store_id,sid,profile_id,report_day,capture_id,release_id)
    ON lx_source.mcp_timing_supplement TO ruiyi_pc_app;
-- Old jobs cannot use their original UPDATE to bypass a ticket. Keep the
-- existing 429 writer's three column grants and all historical values.
REVOKE UPDATE(last_request_at) ON lx_source.mcp_rate_window FROM ruiyi_pc_app;

CREATE FUNCTION lx_source.reserve_mcp_supplement(p text, run_id text, step int)
RETURNS double precision LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE
    stamp timestamptz;
    w lx_source.mcp_rate_window%ROWTYPE;
    t lx_source.mcp_supplement_ticket%ROWTYPE;
BEGIN
    IF run_id IS NULL OR run_id COLLATE "C" !~ '^[0-9a-f]{32}$'
       OR step IS NULL OR step NOT BETWEEN 1 AND 7 THEN RETURN -1; END IF;
    SELECT * INTO w FROM lx_source.mcp_rate_window WHERE source='GOTONOVO-US' FOR UPDATE;
    IF NOT FOUND THEN RETURN -1; END IF;
    SELECT * INTO t FROM lx_source.mcp_supplement_ticket WHERE proof=p FOR UPDATE;
    IF NOT FOUND THEN RETURN -1; END IF;
    stamp:=clock_timestamp();
    IF t.report_day<>(stamp AT TIME ZONE 'America/Los_Angeles')::date
       OR stamp<t.approved_at OR stamp>=t.approved_at+interval '10 minutes'
       OR t.approved_at<w.blocked_until OR stamp<w.blocked_until
       OR t.calls<>step-1 OR w.last_request_at>stamp THEN RETURN -1; END IF;
    IF step=1 THEN
        IF w.last_request_at>stamp-interval '6 hours' OR
           (SELECT count(*) FROM lx_source.mcp_supplement_ticket
             WHERE last_at>stamp-interval '24 hours')>=2
           OR EXISTS(SELECT FROM lx_source.mcp_timing_supplement WHERE report_day=t.report_day)
           THEN RETURN -1; END IF;
    ELSIF t.claimed_by IS DISTINCT FROM run_id OR t.last_at IS DISTINCT FROM w.last_request_at THEN
        RETURN -1;
    ELSIF stamp<t.last_at+interval '15 seconds' THEN
        RETURN extract(epoch FROM t.last_at+interval '15 seconds'-stamp)::double precision;
    END IF;
    UPDATE lx_source.mcp_supplement_ticket
       SET calls=step,claimed_by=run_id,last_at=stamp WHERE proof=p;
    UPDATE lx_source.mcp_rate_window SET last_request_at=stamp WHERE source=w.source;
    RETURN 0;
END $$;
REVOKE ALL ON FUNCTION lx_source.reserve_mcp_supplement(text,text,int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lx_source.reserve_mcp_supplement(text,text,int) TO ruiyi_pc_app;
