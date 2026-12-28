"""Six quarantined SP wall-clock positions for the 2026 Pacific fall-back.

The source remains in ODS. Only the campaign and the unambiguous local
business day are available to readers. No UTC choice or DWD event is made.
"""
from collections import Counter
from datetime import datetime
import re

from psycopg.pq import TransactionStatus

from lx_contract import V3_VERSION
from v6_ad_facts import LOG
from v6_api_ads_host import LOGIN as COLLECTOR
from v6_deployment import DATABASE, STORE
import v6_log_fold_archive as evidence
import v6_log_fold_prefix as fold
import v6_log_span as span
from v6_metrics import InvalidEvidence, VERSION, PT
from v6_pc_direct import LOGIN as READER
from v6_release import require
from v6_store import Page, canonical, digest, verify_pages


_VERSION = VERSION + "+" + V3_VERSION
_HASH = re.compile("[0-9a-f]{64}")
_CAMPAIGN = re.compile("[1-9][0-9]{0,30}")
_READ = """SELECT batch_id,page_no,row_no,report_date,campaign_id,wall_time,proof_sha256,row_sha256
           FROM v6.sp_log_wall_clock ORDER BY page_no,row_no"""
_INSERT = """INSERT INTO v6.sp_log_wall_clock
    (batch_id,page_no,row_no,report_date,campaign_id,wall_time,proof_sha256,row_sha256)
    SELECT * FROM jsonb_to_recordset(%s::jsonb) AS incoming(
        batch_id text,page_no int,row_no int,report_date date,campaign_id text,
        wall_time timestamp without time zone,proof_sha256 text,row_sha256 text)"""


def schema():
    return f"""
CREATE TABLE v6.sp_log_wall_clock (
    batch_id text NOT NULL CHECK (batch_id ~ '^[0-9a-f]{{64}}$'),
    page_no int NOT NULL CHECK (page_no=7),
    row_no int NOT NULL CHECK (row_no BETWEEN 1 AND 1000),
    report_date date NOT NULL CHECK (report_date=DATE '2026-11-01'),
    campaign_id text NOT NULL CHECK (campaign_id ~ '^[1-9][0-9]{{0,30}}$'),
    wall_time timestamp without time zone NOT NULL
        CHECK (wall_time::date=report_date AND extract(hour FROM wall_time)=1),
    proof_sha256 text NOT NULL CHECK (proof_sha256 ~ '^[0-9a-f]{{64}}$'),
    row_sha256 text NOT NULL CHECK (row_sha256 ~ '^[0-9a-f]{{64}}$'),
    PRIMARY KEY(batch_id,page_no,row_no),
    FOREIGN KEY(batch_id,page_no,row_no) REFERENCES v6.ods_record(batch_id,page_no,row_no)
);
REVOKE ALL ON v6.sp_log_wall_clock FROM PUBLIC;

-- Mirror v6_store.canonical on the restricted SP JSON. JSONB's own text
-- rendering sorts keys by length, and inserts spaces between tokens.
CREATE FUNCTION v6.sp_log_wall_json(doc jsonb) RETURNS text
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path=pg_catalog AS $fn$
BEGIN
    CASE jsonb_typeof(doc)
      WHEN 'object' THEN
        RETURN (SELECT '{{'||coalesce(string_agg(to_jsonb(k)::text||':'||v6.sp_log_wall_json(v),
            ',' ORDER BY k COLLATE "C"),'')||'}}' FROM jsonb_each(doc) AS j(k,v));
      WHEN 'array' THEN
        RETURN (SELECT '['||coalesce(string_agg(v6.sp_log_wall_json(v),',' ORDER BY n),'')||']'
                FROM jsonb_array_elements(doc) WITH ORDINALITY AS j(v,n));
      ELSE RETURN doc::text;
    END CASE;
END $fn$;
REVOKE ALL ON FUNCTION v6.sp_log_wall_json(jsonb) FROM PUBLIC;

CREATE FUNCTION v6.sp_log_wall_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog AS $fn$
DECLARE
    bid text;
    profile text;
    account bigint;
BEGIN
    IF TG_OP<>'INSERT' THEN
        RAISE EXCEPTION 'wall_clock_append_only' USING ERRCODE='23514';
    END IF;
    IF (SELECT count(*)<>6 OR count(DISTINCT batch_id)<>1 OR count(DISTINCT proof_sha256)<>1
        FROM incoming) OR (SELECT count(*) FROM v6.sp_log_wall_clock)<>6 THEN
        RAISE EXCEPTION 'invalid_wall_clock_set' USING ERRCODE='23514';
    END IF;
    SELECT batch_id INTO bid FROM incoming LIMIT 1;
    SELECT b.sid,b.scope->>'profile_id' INTO account,profile
       FROM v6.sys_batch b JOIN v6.dim_stores s USING(store_id,sid)
       WHERE b.batch_id=bid AND lower(b.store_id)='{STORE}' AND s.advertising_authorized IS TRUE
         AND s.status=1 AND s.marketplace='US' AND s.country_code='US'
         AND s.currency_code='USD' AND s.timezone='{PT.key}'
         AND b.endpoint='{LOG}' AND b.source_kind='response' AND b.currency='USD'
         AND b.scope->>'profile_id'=ANY(s.profile_ids)
         AND b.scope=jsonb_build_object('endpoint',b.endpoint,'profile_id',b.scope->>'profile_id',
             'zone',s.timezone,'filters',jsonb_build_object('sid',b.sid::text,
              'sponsored_type','sp','operate_type','campaigns','log_source','all'))
         AND b.scope_id=encode(sha256(convert_to(v6.sp_log_wall_json(b.scope),'UTF8')),'hex')
         AND b.contract_version='{_VERSION}' AND b.state='captured'
         AND b.first_day=DATE '2026-10-26' AND b.last_day=DATE '2026-11-01'
         AND b.verified_at>=b.received_at AND b.issues->'blocking'='[]'::jsonb
         AND b.page_count=8 AND b.expected_rows=7719 AND b.received_rows=7719;
    IF NOT FOUND OR profile !~ '^[1-9][0-9]{{0,30}}$' THEN
        RAISE EXCEPTION 'invalid_wall_clock_scope' USING ERRCODE='23514';
    END IF;
    IF current_database()='{DATABASE}' THEN
        IF current_user<>'{COLLECTOR}' OR session_user<>current_user OR NOT EXISTS (
            SELECT FROM lx_source.binding x JOIN v6.deployment_binding z USING(store_id,sid)
            JOIN v6.sys_capture_checkpoint q USING(store_id)
            JOIN v6.sys_capture_fence f USING(store_id,endpoint,scope_id,report_date,slot,task_key)
            JOIN v6.sys_capture_page a ON a.store_id=q.store_id AND a.task_key=q.task_key AND a.run_id=q.run_id
            JOIN v6.ods_response p ON p.batch_id=bid AND p.page_no=a.page_no
            WHERE x.sid=account AND x.profile_id=profile AND lower(x.store_id)='{STORE}'
              AND z.database_name=current_database() AND z.stage='preview' AND z.deployment='gotonovo-us-test'
              AND q.endpoint='{LOG}' AND q.report_date=DATE '2026-10-26'
              AND q.slot=timestamptz '2026-11-02 08:00:00+00' AND q.phase='manual' AND q.attempt=3
              AND q.status='running' AND q.lease_id IS NOT NULL AND q.lease_until>clock_timestamp()
              AND q.page_no=8 AND q.next_offset=7719 AND q.expected_rows=7719
              AND a.page_sha256=p.body_sha256 AND a.expected_rows=p.total
            GROUP BY q.task_key HAVING count(*)=8
        ) THEN
            RAISE EXCEPTION 'invalid_wall_clock_owner' USING ERRCODE='23514';
        END IF;
    ELSIF current_database() !~ '^test_[a-z0-9_]+$' THEN
        RAISE EXCEPTION 'invalid_wall_clock_database' USING ERRCODE='23514';
    END IF;
    IF (SELECT count(*) FROM v6.ods_response p WHERE p.batch_id=bid
           AND p.page_no BETWEEN 1 AND 8 AND p.row_count=CASE WHEN p.page_no=8 THEN 719 ELSE 1000 END
           AND p.total=7719 AND p.observed_at>=timestamptz '2026-11-02 08:00:00+00'
           AND p.request=jsonb_build_object('sid',account,'sponsored_type','sp','operate_type','campaigns',
             'log_source','all','start_date','2026-10-26','end_date','2026-11-01',
             'length',1000,'offset',(p.page_no-1)*1000)
           AND p.request_sha256=encode(sha256(convert_to(v6.sp_log_wall_json(p.request),'UTF8')),'hex')
        )<>8 OR (SELECT count(*) FROM v6.ods_record WHERE batch_id=bid)<>7719 THEN
        RAISE EXCEPTION 'invalid_wall_clock_pages' USING ERRCODE='23514';
    END IF;
    IF (SELECT count(*) FROM incoming w JOIN v6.ods_record r USING(batch_id,page_no,row_no)
        WHERE jsonb_typeof(r.raw_payload)='object'
          AND r.raw_payload->>'profile_id'=profile
          AND (NOT (r.raw_payload ? 'profileId') OR r.raw_payload->>'profileId'=profile)
          AND (NOT (r.raw_payload ? 'sid') OR r.raw_payload->>'sid'=account::text)
          AND r.raw_payload->>'sponsored_type'='sp' AND r.raw_payload->>'operate_type'='campaigns'
          AND r.raw_payload->>'campaign_id'=w.campaign_id AND r.raw_payload->>'object_id'=w.campaign_id
          AND r.raw_payload->'ad_group_id'='null'::jsonb AND r.raw_payload->'ad_group_name'='null'::jsonb
          AND coalesce(r.raw_payload->>'currency_code','USD')='USD'
          AND coalesce(r.raw_payload->>'report_date','2026-11-01')='2026-11-01'
          AND r.raw_payload->>'operate_time' ~ '^2026-11-01[ T]01:[0-5][0-9]:[0-5][0-9]([.][0-9]{{1,6}})?$'
          AND (r.raw_payload->>'operate_time')::timestamp without time zone=w.wall_time
          AND w.row_sha256=encode(sha256(convert_to(v6.sp_log_wall_json(r.raw_payload),'UTF8')),'hex')
        )<>6 OR EXISTS (
            SELECT FROM incoming w JOIN v6.dwd_ad_operation_timeline d ON d.batch_id=w.batch_id
             AND d.event_date_pst=w.report_date AND split_part(d.event_id,':',2)=w.page_no::text
             AND split_part(d.event_id,':',3)=w.row_no::text
        ) THEN
        RAISE EXCEPTION 'invalid_wall_clock_origin' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $fn$;
REVOKE ALL ON FUNCTION v6.sp_log_wall_guard() FROM PUBLIC;
CREATE TRIGGER sp_wall_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON v6.sp_log_wall_clock
    FOR EACH STATEMENT EXECUTE FUNCTION v6.sp_log_wall_guard();
CREATE TRIGGER sp_wall_verified AFTER INSERT ON v6.sp_log_wall_clock
    REFERENCING NEW TABLE AS incoming FOR EACH STATEMENT EXECUTE FUNCTION v6.sp_log_wall_guard();
"""


def _target(db):
    name = db.info.dbname
    require(name==DATABASE or re.fullmatch("test_[a-z0-9_]+",name or ""),
            "invalid_wall_clock_database")
    return name==DATABASE


def install(db):
    """Only the deployment collector can append. Local test schemas use their owner."""
    deployed = _target(db)
    with db.transaction():
        db.execute("SET LOCAL lock_timeout='2s'")
        require(db.execute("""SELECT pg_try_advisory_xact_lock(
            hashtextextended('v6.sp_log_wall_clock',0))""").fetchone()==(True,),"fold_install_busy")
        require(db.execute("""SELECT to_regclass('v6.sp_log_wall_clock') IS NULL
                AND to_regclass('v6.ods_record') IS NOT NULL
                AND to_regclass('v6.dwd_ad_operation_timeline') IS NOT NULL""").fetchone()==(True,),
                "unexpected_wall_clock_schema")
        if deployed:
            require(db.execute("""SELECT count(*) FROM lx_source.binding x
                JOIN v6.deployment_binding z USING(store_id,sid)
                WHERE lower(x.store_id)='gotonovo-us' AND z.database_name=current_database()
                  AND z.stage='preview' AND z.deployment='gotonovo-us-test'""").fetchone()==(1,),
                    "invalid_wall_clock_database")
        db.execute(schema())
        if deployed:
            require((COLLECTOR,READER)==("ruiyi_api_collector","ruiyi_pc_app"),"invalid_wall_clock_role")
            db.execute("""REVOKE ALL ON v6.sp_log_wall_clock FROM ruiyi_api_collector,ruiyi_pc_app;
                GRANT SELECT,INSERT ON v6.sp_log_wall_clock TO ruiyi_api_collector;
                GRANT SELECT ON v6.sp_log_wall_clock TO ruiyi_pc_app;
                GRANT EXECUTE ON FUNCTION v6.sp_log_wall_json(jsonb) TO ruiyi_api_collector""")
            for actor in (COLLECTOR,READER):
                grants=db.execute("""SELECT has_table_privilege(%s,'v6.sp_log_wall_clock','SELECT'),
                    has_any_column_privilege(%s,'v6.sp_log_wall_clock','INSERT'),
                    has_any_column_privilege(%s,'v6.sp_log_wall_clock','UPDATE,REFERENCES'),
                    has_table_privilege(%s,'v6.sp_log_wall_clock','DELETE,TRUNCATE,TRIGGER'),
                    has_function_privilege(%s,'v6.sp_log_wall_json(jsonb)','EXECUTE')""",
                    (actor,)*5).fetchone()
                require(grants==(True,actor==COLLECTOR,False,False,actor==COLLECTOR),
                        "invalid_wall_clock_grants")
    return {"status":"installed"}


def _identity(archive):
    require(isinstance(archive,evidence.Archive) and len(archive.pages)==8
            and _HASH.fullmatch(archive.pin) and archive.task.store_id.lower()==STORE
            and archive.summary==dict(rows=7719,prefix_rows=6000,ambiguous=6,publication=False,
                days={str(d):n for d,n in evidence._DAILY.items()},ambiguous_days={str(fold.LAST):6}),
            "invalid_fold_archive")
    meta=archive.pages[0].meta
    job=next(j for j in span.jobs(meta["sid"],meta["profile_id"],fold.FIRST,fold.LAST)
             if j.operate_type=="campaigns")
    ctx=dict(store_id=archive.task.store_id,stage="preview",sid=job.sid)
    require(span.task(ctx,job)==archive.task,"invalid_wall_clock_task")
    # Match v6_store.ingest exactly, including the original wire timezone.
    batch=digest(canonical([ctx["store_id"],LOG,span.live._scope(job),_VERSION,
              [[p.meta["request"],p.observed.isoformat(),p.meta["sha256"],p.meta["total"],
                p.meta["capture_state"]] for p in archive.pages]]))
    return job,batch


def _records(job,batch_id,archive):
    daily=Counter()
    result=[]
    for no,p in enumerate(archive.pages,1):
        require(p.meta["request"]==job.request(1000,no,1000*(no-1),None)
                and p.meta["capture_state"]=="complete" and p.meta["total"]==7719
                and len(p.data)==(719 if no==8 else 1000),"invalid_wall_clock_pages")
        source=Page.parse(p.meta,p.body)
        require(source.path==("data",) and not source.extracted and p.observed==source.observed
                and canonical(p.data)==canonical(source.data),"changed_manual_receipt")
        for row_no,raw in enumerate(source.data,1):
            day,ambiguous=fold.inspect_row(job,raw,p.observed)
            daily[day]+=1
            if not ambiguous:
                continue
            wall=datetime.fromisoformat(raw["operate_time"])
            campaign=str(raw["campaign_id"])
            require(no==7 and day==fold.LAST and wall.tzinfo is None and wall.hour==1
                  and raw["sponsored_type"]=="sp" and raw["operate_type"]=="campaigns"
                  and _CAMPAIGN.fullmatch(campaign) and str(raw["object_id"])==campaign
                  and raw["ad_group_id"] is None and raw["ad_group_name"] is None
                  and fold.facts._text(raw,"function_name") and list(fold.facts._changes(raw)),
                  "invalid_wall_clock_origin")
            result.append((batch_id,no,row_no,day,campaign,wall,archive.pin,digest(canonical(raw))))
    require(len(result)==6 and dict(daily)==evidence._DAILY,"changed_fold_evidence")
    return result


def _bound(db,job,archive):
    # The caller has already verified both runs under lock before reclaiming
    # the failed lease. Bind the resulting third, offline claim to all pages.
    require(db.info.user==COLLECTOR and span.bound(db)==(archive.task.store_id,job.sid,job.profile_id),
            "invalid_wall_clock_owner")
    task=archive.task
    rows=db.execute("""SELECT p.page_no,p.page_sha256,i.meta
        FROM v6.sys_capture_checkpoint q JOIN v6.sys_capture_fence f
           USING(store_id,endpoint,scope_id,report_date,slot,task_key)
        JOIN v6.sys_capture_page p USING(store_id,task_key,run_id)
        JOIN v6.sys_product_inflight i ON (i.store_id,i.task_key,i.run_id,i.page_no)=
                                          (p.store_id,p.task_key,p.run_id,p.page_no)
        WHERE q.store_id=%s AND q.task_key=%s AND q.scope_id=%s AND q.run_id=%s
          AND q.status='running' AND q.attempt=3 AND q.phase='manual'
          AND q.page_no=8 AND q.expected_rows=7719 AND q.next_offset=7719
          AND q.lease_id IS NOT NULL AND q.lease_until>clock_timestamp()
        ORDER BY p.page_no""",(task.store_id,task.task_key,task.scope_id,archive.run)).fetchall()
    require(len(rows)==8 and all(no==n and sha==p.meta["sha256"]
                 and canonical(dict(meta,capture_state="complete"))==canonical(p.meta)
                 for n,((no,sha,meta),p) in enumerate(zip(rows,archive.pages,strict=True),1)),
            "invalid_wall_clock_owner")


def _store(db,batch_id,archive):
    require(db.info.transaction_status==TransactionStatus.INTRANS,"fold_transaction_required")
    deployed=_target(db)
    job,expected=_identity(archive)
    require(batch_id==expected,"wrong_fold_batch")
    if deployed:
        _bound(db,job,archive)
    rows=_records(job,batch_id,archive)
    verify_pages(db,batch_id,archive.pages)
    names=("batch_id","page_no","row_no","report_date","campaign_id","wall_time","proof_sha256","row_sha256")
    if not db.execute(_READ).fetchall():
        data=[dict(zip(names,(key,no,n,str(day),cid,wall.isoformat(),pin,sha),strict=True))
              for key,no,n,day,cid,wall,pin,sha in rows]
        db.execute(_INSERT,(canonical(data),))
    require(db.execute(_READ).fetchall()==rows,"wall_clock_readback_mismatch")
    return {(no,n):(day,cid) for _,no,n,day,cid,*_ in rows}


def store(db,batch_id,archive):
    """Use after ingest and before cleanup in the verified archive transaction."""
    require(db.info.transaction_status==TransactionStatus.INTRANS,"fold_transaction_required")
    try:
        with db.transaction():
            return _store(db,batch_id,archive)
    except InvalidEvidence:
        raise
    except (TypeError,KeyError,AttributeError,IndexError,ValueError,ArithmeticError,RecursionError):
        raise InvalidEvidence("invalid_fold_archive") from None
