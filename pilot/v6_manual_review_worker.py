"""Read one explicitly requested product through the test server, then wait for approval.

Each daily preview is committed with the receipt it references. No preview,
including a complete one, changes a single published amount. A full year can
span worker invocations without retrying dates that have already succeeded.
"""
from datetime import timedelta
import sys
import time

from psycopg import DataError,IntegrityError

from v6_focus_recheck import _guard,_new_manifest,_rows
from v6_focus_recheck_rules import compare
import v6_focus_release as pub
import v6_focus_capture as cap
import v6_focus_job as job
import v6_manual_review_store as store
import v6_focus_openapi as api
import v6_primary as primary
from v6_metrics import InvalidEvidence,PT,PERFORMANCE
from v6_release import days,require
from v6_store import canonical,digest
from v6_traffic_fields import EXTRA,compact_extra

KIND="focus_manual_product_v1"
DAY=timedelta(days=1)
LOCK="ruiyi:gotonovo-us:manual-review/1"


def _live(db,item):
    now=store._time(db)
    require(now<item["expires_at"],"manual_review_expired")
    return now


def _publication_day(db,prior,item):
    today=_live(db,item).astimezone(PT).date()
    if prior["last"]<today:
        # The first publication of the new Pacific day owns the intraday
        # tail. Keep the approval pending until that publication exists.
        raise job._Deferred("awaiting_focus_release")
    require(prior["last"]==today,"manual_review_changed")


def _permit(db,item,window):
    # Called again before authentication and every transport attempt,
    # including retries after a delay. Never hold a row lock across I/O.
    window._before_rpc()
    row=db.execute("""SELECT j.state,clock_timestamp()<j.expires_at,
           EXISTS(SELECT FROM v6.sys_accounts a WHERE a.username=j.username AND a.active AND a.role='admin')
        FROM v6.product_review_job j WHERE j.job_id=%s AND j.username=%s AND j.store_id=%s
          AND j.sid=%s AND j.scope_id=%s""",
        (item["job_id"],item["username"],item["store_id"],item["sid"],item["scope_id"])).fetchone()
    require(row,"manual_review_changed")
    if row[0]!="running":
        raise job._Deferred("manual_review_stopped")
    require(row[1],"manual_review_expired")
    require(row[2],"admin_required")


def selection(item):
    return dict(parent=item["parent_asin"],child=item["child_asin"])


def _decode(scope,item,day,raw,params):
    _,rows=api.manual_decode(scope,day,params,raw,**selection(item))
    data={r["child_asin"]:r for r in rows}
    require(len(rows)==len(data) and data.keys()==store.members(item),"manual_review_changed")
    return data


def _changes(before,after):
    changed=compare(before,after)
    original={r["child_asin"]:r for r in before}
    current={r["child_asin"]:r for r in after}
    return {child:{field:[original[child][field],current[child][field]] for field in fields}
            for child,fields in changed.items()}


def _merge(before,replacement):
    after=[replacement.get(r["child_asin"],r) for r in before]
    changes=_changes(before,after)
    require(changes.keys()<=replacement.keys(),"manual_review_changed")
    return changes


def _verify_revision(before,after,approved,selected):
    # Compare the published rows against the original and the signed delta,
    # independently of the projection assembled by the writer. Even a sibling
    # in the selected family must be copied exactly if it had no approved change.
    require(approved and approved.keys()<=selected and _changes(before,after)==approved,
            "manual_review_changed")
    original={r["child_asin"]:r for r in before}
    require(all(row==original[row["child_asin"]] for row in after if row["child_asin"] not in approved),
            "manual_review_changed")


def _attrs(item,day,prior,params):
    return dict(kind=KIND,job_id=item["job_id"],prior_batch_id=prior,query=params,day=str(day))


def _save_day(db,scope,base,item,day,at,params,raw):
    require(item["created_at"]<=at<item["expires_at"],"manual_review_expired")
    today=at.astimezone(PT).date()
    require(today-365*DAY<=day<today,"manual_review_window")
    replacement=_decode(scope,item,day,raw,params)
    pub._verify_dates(db,base,day,day)
    before=_rows(db,base,day)
    changes=_merge(before,replacement)
    prior=base["batches"][day]
    _live(db,item)
    key=None
    if changes:
        attrs=_attrs(item,day,prior,params)
        key,added=cap.receipt(db,scope[0],cap.OPENAPI_ORIGIN,PERFORMANCE,at,raw,attrs)
        require(added,"nonunique_manual_review")
    stored=db.execute("""INSERT INTO v6.product_review_day(job_id,report_date,prior_batch_id,
        checked_at,source_sha256,receipt_id,changes) VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb)
        RETURNING report_date,prior_batch_id,source_sha256,receipt_id,changes,checked_at""",
        (item["job_id"],day,prior,at,digest(raw),key,canonical(changes))).fetchone()
    require(stored==(day,prior,digest(raw),key,changes,at),"manual_review_changed")


def _seal(db,item):
    records=store._dates(db,item["job_id"])
    token=store.signature(item,records)
    mode="preview" if any(r[3] for r in records) else "unchanged"
    _live(db,item)
    result=db.execute("""UPDATE v6.product_review_job SET state=%s,token=%s,
       result_release_id=%s,updated_at=clock_timestamp() WHERE job_id=%s AND state='running'""",
       (mode,token if mode=="preview" else None,item["base_release_id"] if mode=="unchanged" else None,item["job_id"]))
    require(result.rowcount==1,"manual_review_changed")
    return mode


def _project(db,scope,prior,item,entry):
    day,old,sha,key,expected,at=entry
    params=api.manual_query(scope[1],day,**selection(item))
    attrs=_attrs(item,day,old,params)
    row=db.execute("""SELECT content,byte_sha256,origin,object_name,attrs,acquired_at FROM lx_source.receipt
             WHERE store_id=%s AND receipt_id=%s""",(scope[0],key)).fetchone()
    require(row and row[1:]==(sha,cap.OPENAPI_ORIGIN,PERFORMANCE,attrs,at) and digest(row[0])==sha
            and key==digest(canonical([scope[0],cap.OPENAPI_ORIGIN,PERFORMANCE,sha,attrs]))
            and prior["batches"][day]==old and item["created_at"]<=at<item["expires_at"],
            "manual_review_changed")
    replacement=_decode(scope,item,day,row[0],params)
    before=_rows(db,prior,day)
    require(expected and expected.keys()<=store.members(item) and _merge(before,replacement)==expected,
            "manual_review_changed")
    # Keep unselected rows and labels bound to their own evidence. Only a
    # compact provenance pointer is carried into this combined projection.
    labels=dict(db.execute("""SELECT child_asin,raw_payload FROM v6.focus_product_daily
            WHERE store_id=%s AND scope_id=%s AND batch_id=%s AND report_date=%s""",
            (scope[0],prior["scope_id"],old,day)))
    require(labels.keys()=={row["child_asin"] for row in before},"manual_review_changed")
    result=[]
    for index,original in enumerate(before,1):
        child=original["child_asin"]
        if child in expected:
            source=replacement[child]
            meta=dict(source["raw_payload"],_review_source_row=source["row_no"])
        else:
            source=original
            label=labels[child]
            meta={k:label.get(k) for k in ("item_name","local_name","small_image_url")}
            extras=label[EXTRA] if EXTRA in label else compact_extra(label)
            if extras or EXTRA in label:
                meta[EXTRA]=extras
            meta.update(_prior_batch=old,_focus_row_sha256=label.get("_focus_row_sha256") or
                        label.get("_lx_ref_v1") or digest(canonical(label)))
        result.append(dict(source,row_no=index,raw_payload=meta))
    pub._store_rows(db,scope,day,key,prior["scope_id"],at,result)
    return before


def _publish(db,scope,prior,item):
    require(item["state"]=="confirmed" and scope[:2]==(item["store_id"],item["sid"])
            and item["scope_id"]==prior["scope_id"],"manual_review_changed")
    _publication_day(db,prior,item)
    entries=store.validate_approval(db,prior,item)
    mapping=prior["batches"].copy()
    affected={}
    for entry in entries:
        day,old,sha,key,changes,at=entry
        affected[day]=(_project(db,scope,prior,item,entry),changes)
        mapping[day]=key
    # A year of verified rows can span midnight or the approval deadline.
    # Throw inside the same transaction so no partially projected day survives.
    _publication_day(db,prior,item)
    version=_new_manifest(db,prior,mapping)
    require(db.execute("""UPDATE v6.product_review_job SET state='applied',result_release_id=%s,
            updated_at=clock_timestamp() WHERE job_id=%s AND state='confirmed' AND token=%s""",
            (version,item["job_id"],item["token"])).rowcount==1,"manual_review_changed")
    fresh=pub.head(db,prior)
    require(fresh["release_id"]==version and fresh["batches"]==mapping and
            fresh["product_received_at"]==prior["product_received_at"] and
            pub.head(db,prior,prior["release_id"])==prior,"manual_review_changed")
    pub._verify_dates(db,fresh,min(affected),max(affected))
    selected=store.members(item)
    for day,(before,approved) in affected.items():
        _verify_revision(before,_rows(db,fresh,day),approved,selected)
    _publication_day(db,prior,item)
    from w5_signal import published
    published(db)
    return version


def _next(db,ctx):
    db.execute("""UPDATE v6.product_review_job SET state='expired',updated_at=clock_timestamp()
                  WHERE store_id=%s AND scope_id=%s AND state=ANY(%s::text[])
                    AND expires_at<=clock_timestamp()""",(ctx["store_id"],ctx["scope_id"],list(store.EDITABLE)))
    row=db.execute("""SELECT j.job_id,j.username,j.state FROM v6.product_review_job j
        WHERE j.store_id=%s AND j.scope_id=%s AND j.state IN ('queued','running','confirmed')
        ORDER BY CASE WHEN j.state<>'confirmed' THEN 1
                      WHEN %s::date<(statement_timestamp() AT TIME ZONE 'America/Los_Angeles')::date THEN 2
                      ELSE 0 END,j.updated_at,j.job_id LIMIT 1 FOR UPDATE SKIP LOCKED""",
        (ctx["store_id"],ctx["scope_id"],ctx["last"])).fetchone()
    if not row:return None
    key,user,state=row
    if not db.execute("""SELECT 1 FROM v6.sys_accounts WHERE username=%s AND role='admin' AND active""",
                      (user,)).fetchone():
        _fail(db,key,"admin_required")
        return None
    try:
        with db.transaction():
            if state=="queued":
                db.execute("UPDATE v6.product_review_job SET state='running',updated_at=clock_timestamp() WHERE job_id=%s",
                           (key,))
            return store._load(db,ctx,user,key)
    except (InvalidEvidence,IntegrityError,DataError):
        # Isolate malformed queue rows after rolling the claim savepoint back.
        _fail(db,key,"verification_failed")
        return None


def _fail(db,key,code):
    if code=="manual_review_window":
        row=db.execute("""UPDATE v6.product_review_job
              SET state='expired',updated_at=clock_timestamp(),reason=%s
              WHERE job_id=%s AND state IN ('queued','running','confirmed') RETURNING state""",
              (code,key)).fetchone()
        return row[0] if row else "deferred"
    row=db.execute("""UPDATE v6.product_review_job
          SET state=CASE WHEN expires_at<=clock_timestamp() THEN 'expired' ELSE 'failed' END,
              updated_at=clock_timestamp(),reason=%s
          WHERE job_id=%s AND state IN ('queued','running','confirmed') RETURNING state""",
          (code,key)).fetchone()
    return row[0] if row else "deferred"


def _round(db,scope,ctx,item):
    key=item["job_id"]
    if item["state"]=="confirmed":
        with _guard(db,job.LOCK),db.transaction():
            # Match the rolling job's lock order. The head read before
            # dequeue may already have been superseded by an hourly roll.
            for name in ("v6:preview-daemon:"+scope[0],pub.LOCK):
                require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                        (name,)).fetchone()==(True,),"manual_review_busy")
            prior=pub.head(db,ctx)
            require(job.bound(db)==scope and prior["release_id"]>=ctx["release_id"],"manual_review_changed")
            cap._capacity(db)
            active=store._load(db,prior,item["username"],key,lock=True)
            version=_publish(db,scope,prior,active)
            cap._capacity(db)
            return dict(status="applied",release_id=version)
    base=pub.head(db,ctx,item["base_release_id"])
    done={d for d, in db.execute("SELECT report_date FROM v6.product_review_day WHERE job_id=%s",(key,))}
    remaining=[d for d in days(item["first_day"],item["last_day"]) if d not in done]
    if not remaining:
        with db.transaction():
            current=store._load(db,ctx,item["username"],key,lock=True)
            if current["state"]!="running":return dict(status=current["state"])
            return dict(status=_seal(db,current))
    # Never hold a transaction during an HTTP call. Bound each turn, and
    # leave the top of the hour, the regular collector and D+3..60 priority.
    start=cap._clock(db)
    today=start.astimezone(PT).date()
    require(remaining[0]>=today-365*DAY and remaining[-1]<today,"manual_review_window")
    if start.minute not in (*range(12,20),*range(26,33),*range(40,53)):
        return dict(status="deferred")
    since=time.monotonic()
    window=job._Round(db,scope,start,None,since)
    def permit():
        _permit(db,item,window)
    with _guard(db,job.LOCK),primary.session():
        reader=primary.current_primary()
        require(reader is not None,"missing_explicit_connector")
        for index,day in enumerate(remaining[:20],1):
            if time.monotonic()-since>=80 or window._clock().minute in (20,21,22,33,34,35,53):
                break
            current=store._load(db,ctx,item["username"],key)
            if current["state"]!="running":return dict(status=current["state"])
            _live(db,current)
            window.ready()
            permit()
            params,raw=reader.read_manual(scope[1],day,permit,**selection(current))
            stamp=window._clock()
            with db.transaction():
                current=store._load(db,ctx,item["username"],key,lock=True)
                if current["state"]!="running":return dict(status=current["state"])
                _live(db,current)
                cap._capacity(db)
                _save_day(db,scope,base,current,day,stamp,params,raw)
                if index==len(remaining):
                    return dict(status=_seal(db,current),days=index+len(done))
                db.execute("UPDATE v6.product_review_job SET updated_at=clock_timestamp() WHERE job_id=%s",(key,))
                cap._capacity(db)
    return dict(status="running")


def run(db):
    cap._service(db)
    scope=job.bound(db)
    with _guard(db,LOCK):
        ctx=pub.head(db,cap._context(db,scope))
        with db.transaction():
            item=_next(db,ctx)
        if not item:return dict(status="idle")
        try:
            now=store._time(db)
            if now<item["expires_at"] and item["first_day"]<now.astimezone(PT).date()-365*DAY:
                deadline,_=store._window(db,item,now)
                require(now<deadline,"manual_review_window")
            return _round(db,scope,ctx,item)
        except job._Deferred:
            return dict(status="deferred")
        except (InvalidEvidence,IntegrityError,DataError) as exc:
            # At the midnight statement boundary the database may detect a
            # changed day before Python does. No projection has committed.
            if (isinstance(exc,IntegrityError) and exc.diag.table_name=="focus_manifest"
                    and ctx["last"]<store._time(db).astimezone(PT).date()):
                return dict(status="deferred")
            code=str(exc) if isinstance(exc,InvalidEvidence) else "verification_failed"
            if code in ("manual_review_busy","focus_publisher_busy","primary_temporarily_unavailable",
                        "openapi_rate_limited","focus_hour_changed"):
                return dict(status="deferred")
            reason=code if code in ("manual_review_changed","manual_review_expired","manual_review_window","admin_required","incomplete_focus_products",
                "invalid_focus_pair","focus_ratio_mismatch","openapi_rejected","openapi_grant_rejected",
                "missing_recheck_measure","invalid_focus_request") else "verification_failed"
            status=_fail(db,item["job_id"],reason)
            return dict(status=status,reason=reason)


def main(args):
    if args!=["--process"]:return 2
    try:
        with job.host_connection("check") as db:
            out=run(db)
        if out["status"]!="idle":print(canonical(out),flush=True)
        return 3 if out["status"]=="failed" else 0
    except Exception:
        print(canonical(dict(status="unavailable")),flush=True)
        return 2


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
