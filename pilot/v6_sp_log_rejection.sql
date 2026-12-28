-- Install transactionally as the warehouse owner. A rejection is not a report.
CREATE TABLE lx_source.sp_log_rejection (
    store_id text NOT NULL CHECK (store_id='GOTONOVO-US'),
    scope_id text NOT NULL CHECK (scope_id COLLATE "C" ~ '^[a-f0-9]{64}$'),
    report_day date NOT NULL CHECK (isfinite(report_day)),
    variant text NOT NULL CHECK (variant IN ('campaigns','adGroups','productAds','keywords','targets',
                                             'negativeKeywords','negativeTargets')),
    task_key text NOT NULL CHECK (task_key COLLATE "C" ~ '^[a-f0-9]{64}$'),
    run_id uuid NOT NULL,
    attempt int NOT NULL CHECK (attempt>0),
    slot timestamptz NOT NULL CHECK (isfinite(slot)),
    rejected_at timestamptz NOT NULL CHECK (isfinite(rejected_at) AND rejected_at>=slot),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (recorded_at>=rejected_at),
    page_no int NOT NULL CHECK (page_no>0),
    page_offset bigint NOT NULL CHECK (page_offset>=0 AND (page_no=1)=(page_offset=0)),
    provider_code smallint NOT NULL CHECK (provider_code=102),
    reason text NOT NULL CHECK (reason IN ('day_not_ready','today_excluded','date_range','date_argument',
           'permission','authentication','rate_limit','quota','parameter','unclassified','conflicting')),
    source_field text NOT NULL CHECK (source_field IN ('message','msg','error_details','none','multiple')),
    request_id text CHECK (request_id COLLATE "C" ~ '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'),
    provenance text NOT NULL DEFAULT 'collector' CHECK (provenance IN ('collector','journal')),
    CHECK ((reason='unclassified')=(source_field='none') AND (reason<>'conflicting' OR source_field='multiple')),
    CHECK ((slot AT TIME ZONE 'America/Los_Angeles')::date-report_day BETWEEN 0 AND 2),
    CHECK (provenance='collector' OR request_id IS NULL),
    PRIMARY KEY(store_id,task_key,run_id,attempt)
);
CREATE INDEX sp_log_rejection_day ON lx_source.sp_log_rejection
    (store_id,report_day,variant,rejected_at DESC);
REVOKE ALL ON lx_source.sp_log_rejection FROM PUBLIC,ruiyi_pc_app,ruiyi_api_collector;
GRANT INSERT (store_id,scope_id,report_day,variant,task_key,run_id,attempt,slot,rejected_at,
              page_no,page_offset,provider_code,reason,source_field,request_id)
    ON lx_source.sp_log_rejection TO ruiyi_api_collector;
GRANT SELECT (store_id,scope_id,report_day,variant,task_key,slot,rejected_at,recorded_at,page_no,
              provider_code,reason,source_field)
    ON lx_source.sp_log_rejection TO ruiyi_pc_app;
