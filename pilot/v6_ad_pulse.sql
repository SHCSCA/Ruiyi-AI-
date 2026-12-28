-- Project-specific read jobs in the existing single-store test database.
-- All monetary details stay on immutable MCP pages; this ledger contains references and counts.
CREATE TABLE IF NOT EXISTS lx_source.timing_run (
    store_id text NOT NULL, sid bigint NOT NULL, profile_id text NOT NULL,
    run_id uuid NOT NULL, report_day date NOT NULL,
    phase text NOT NULL CHECK (phase IN ('hour','refresh','close')),
    started_at timestamptz NOT NULL, received_at timestamptz, finished_at timestamptz NOT NULL,
    campaign_count integer, shard_count integer, budget_count integer, bid_count integer, page_count integer,
    error_code text CHECK (error_code IN ('network','provider','verification','changed','no_roster','clock','unavailable')),
    retry_at timestamptz,
    PRIMARY KEY (store_id,run_id),
    FOREIGN KEY(store_id,sid,profile_id) REFERENCES lx_source.binding(store_id,sid,profile_id),
    CHECK (finished_at>=started_at),
    CHECK (CASE WHEN phase='close'
           THEN (started_at AT TIME ZONE 'America/Los_Angeles')::date-report_day BETWEEN 1 AND 7
           ELSE (started_at AT TIME ZONE 'America/Los_Angeles')::date=report_day END),
    CHECK (CASE WHEN error_code IS NULL THEN
           received_at IS NOT NULL AND received_at BETWEEN started_at AND finished_at
           AND retry_at IS NULL AND num_nonnulls(campaign_count,shard_count,budget_count,bid_count,page_count)=5
           AND campaign_count>=0 AND shard_count>=0 AND budget_count>=0 AND bid_count>=0 AND page_count>0
           AND (started_at AT TIME ZONE 'America/Los_Angeles')::date=(finished_at AT TIME ZONE 'America/Los_Angeles')::date
           ELSE received_at IS NULL AND retry_at IS NOT NULL AND retry_at>finished_at
           AND num_nonnulls(campaign_count,shard_count,budget_count,bid_count,page_count)=0 END)
);
CREATE UNIQUE INDEX IF NOT EXISTS timing_close_once
  ON lx_source.timing_run(store_id,report_day) WHERE phase='close' AND error_code IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS timing_hour_once
  ON lx_source.timing_run(store_id,(date_trunc('hour',started_at AT TIME ZONE 'UTC')))
  WHERE phase='hour' AND error_code IS NULL;
CREATE INDEX IF NOT EXISTS timing_run_recent ON lx_source.timing_run(store_id,report_day,finished_at DESC);
CREATE TABLE IF NOT EXISTS lx_source.timing_member (
    store_id text NOT NULL, run_id uuid NOT NULL, ordinal integer NOT NULL CHECK(ordinal>0),
    capture_id text NOT NULL, PRIMARY KEY(store_id,run_id,ordinal), UNIQUE(store_id,capture_id),
    FOREIGN KEY(store_id,run_id) REFERENCES lx_source.timing_run(store_id,run_id),
    FOREIGN KEY(store_id,capture_id) REFERENCES lx_source.ad_capture(store_id,capture_id)
);
CREATE TABLE IF NOT EXISTS lx_source.timing_refresh (
    store_id text NOT NULL REFERENCES lx_source.binding, requested_at timestamptz NOT NULL,
    PRIMARY KEY(store_id,requested_at)
);
CREATE TABLE IF NOT EXISTS lx_source.timing_heartbeat (
    store_id text PRIMARY KEY REFERENCES lx_source.binding, last_seen timestamptz NOT NULL
);
REVOKE ALL ON lx_source.timing_run,lx_source.timing_member,lx_source.timing_refresh,
   lx_source.timing_heartbeat FROM PUBLIC;
