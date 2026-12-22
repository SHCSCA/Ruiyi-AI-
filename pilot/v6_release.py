"""Pin consecutive product days for the V6 test lane. No implicit V5 cutover.

A release lists exact batches. A date is either one closed observation or the
current Pacific day. A newer observation can only append a new manifest. The
oldest successfully checked closed version stays addressable by release_id.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import os
from pathlib import Path

from v6_deployment import DEPLOYMENT, ENV as DEPLOYMENT_ENV, STORE
from v6_metrics import ADDITIVE, PERFORMANCE, PT, InvalidEvidence, bounds, instant
from v6_reconcile import daily_result_fields_valid, daily_rows, differences, totals
from v6_store import canonical, connect, digest, scope_of


def product_scope(sid):
    filters = dict(sid=str(sid), currency_code="USD", summary_field="asin",
                   stat_scope="ALL", is_recently_enum=False)
    return digest(canonical(scope_of(PERFORMANCE,filters)))


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('ruiyi:v6:release-schema',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf8"))


def require(ok, reason):
    if not ok:
        raise InvalidEvidence(reason)


def days(first,last):
    require(type(first) is date and type(last) is date and first<=last,"invalid_release_window")
    return [first+timedelta(days=i) for i in range((last-first).days+1)]


def head(db,store,scope,stage="preview",release_id=None):
    require(stage in {"preview","verified"},"invalid_stage")
    row = db.execute("""SELECT r.release_id,r.first_day,r.last_day,r.manifest_sha256,
            r.is_intraday,p.last_closed,r.published_at FROM v6.sys_release r
            JOIN v6.sys_release_proof p USING(release_id)
            WHERE r.store_id=%s AND r.scope_id=%s AND p.stage=%s
              AND (%s::bigint IS NULL OR r.release_id=%s)
            ORDER BY release_id DESC LIMIT 1""",(store,scope,stage,release_id,release_id)).fetchone()
    if not row:
        require(release_id is None,"release_unavailable")
        return None
    release,first,last,sha,intraday,closed,stamp=row
    extra = {}
    if stage == "preview" and store.lower() == STORE and os.environ.get(DEPLOYMENT_ENV) == DEPLOYMENT:
        # A same-day snapshot carried into history and a recent single-receipt
        # manual correction are provisional. Join by the *exact* date and batch
        # of this release. A correction cannot change older pinned results.
        rows = db.execute("""
            WITH single_receipts AS (
              SELECT x.report_date,x.batch_id
              FROM v6.sys_release_proof p JOIN v6.sys_release_day x
                ON x.release_id=p.release_id AND x.report_date=p.changed_on[1]
              WHERE p.release_id<=%s AND x.store_id=%s AND x.scope_id=%s
                AND p.stage='preview' AND p.reason='manual' AND p.task_key IS NOT NULL
                AND cardinality(p.changed_on)=1 AND cardinality(p.check_ids)=0
            )
            SELECT d.report_date,d.batch_id,
                   (b.received_at AT TIME ZONE 'America/Los_Angeles')::date=d.report_date
                   OR (d.report_date,d.batch_id) IN (SELECT report_date,batch_id FROM single_receipts)
            FROM v6.sys_release_day d JOIN v6.sys_batch b USING(store_id,scope_id,batch_id)
            WHERE d.release_id=%s AND d.store_id=%s AND d.scope_id=%s ORDER BY d.report_date""",
            (release,store,scope)*2).fetchall()
        batches = {d:bid for d,bid,_ in rows}
        extra["local_closed_days"] = tuple(d for d,_,same_day in rows if closed and d<=closed and same_day)
    else:
        batches=dict(db.execute("""SELECT report_date,batch_id FROM v6.sys_release_day
            WHERE release_id=%s AND store_id=%s AND scope_id=%s ORDER BY report_date""",
            (release,store,scope)).fetchall())
    require(list(batches)==days(first,last),"release_date_gap")
    require(manifest_hash(stage,store,scope,batches)==sha,"invalid_manifest")
    return dict(release_id=release,batches=batches,intraday=intraday,closed_through=closed,
                first=first,last=last,stage=stage,published=stamp,**extra)


def manifest_hash(stage,store,scope,batches):
    return digest(canonical([stage,store,scope,{str(k):v for k,v in batches.items()}]))


def _inspection_cutoff(ctx, store, scope, batches):
    require(ctx.get("stage") == "verified" and ctx.get("store_id") == store
            and ctx.get("scope_id") == scope and type(ctx.get("sid")) is int and ctx["sid"] > 0
            and len(batches) == 1 and ctx.get("closed_through") is not None
            and all(bid and ctx["batches"].get(day) == bid and day <= ctx["closed_through"]
                    for day, bid in batches.items()), "invalid_inspection_scope")
    return instant(ctx.get("published"))


def checked(db,store,scope,batches,*,inspection=None):
    """Publishers lock candidate rows. Inspection reads only already released receipts."""
    suffix = " FOR SHARE OF b"
    args = (list(batches.values()),store,scope,PERFORMANCE)
    if inspection is not None:
        cutoff = _inspection_cutoff(inspection,store,scope,batches)
        suffix = " AND b.sid=%s AND b.received_at<=b.verified_at AND b.verified_at<=%s"
        args += (inspection["sid"],cutoff)
    rows=db.execute("""SELECT b.batch_id,b.first_day,b.received_at,b.source_kind,b.received_rows,
        b.scope,b.page_count,b.verified_at FROM v6.sys_batch b
        JOIN v6.dim_stores s ON s.store_id=b.store_id AND s.sid=b.sid
        WHERE b.batch_id=ANY(%s) AND b.store_id=%s AND b.scope_id=%s AND b.endpoint=%s
        AND b.first_day=b.last_day AND b.state='checked' AND b.verified_at IS NOT NULL
        AND b.currency='USD' AND s.currency_code='USD' AND s.timezone='America/Los_Angeles'
        AND b.scope->'filters'->>'summary_field'='asin'
        AND b.expected_rows=b.received_rows AND b.received_rows>0
        AND b.issues->'blocking' = '[]'::jsonb""" + suffix, args).fetchall()
    require(rows and len(rows)==len(batches),"unchecked_batch")
    result={}
    for bid,day,stamp,kind,n,doc,pages,_ in rows:
        require(batches.get(day)==bid and digest(canonical(doc))==scope,"batch_scope_or_day_mismatch")
        require(stamp.astimezone(PT).date()>=day,"future_business_day")
        result[day]=(stamp,kind,n,pages)
    return result


def projection(db,store,scope,day,bid,meta):
    stamp,kind,n,pages=meta
    count,bad=db.execute("""SELECT count(*),count(*) FILTER (WHERE d.store_id<>%s
        OR d.scope_id<>%s OR d.report_date<>%s OR d.captured_at<>%s OR d.currency_code<>'USD')
        FROM v6.dwd_product_performance_daily d WHERE d.batch_id=%s""",
        (store,scope,day,stamp,bid)).fetchone()
    zeros=db.execute("""SELECT count(*) FROM v6.ods_record WHERE batch_id=%s
                      AND raw_payload#>>'{asins,0,asin}'='-'""",(bid,)).fetchone()[0]
    saved=db.execute("""SELECT count(*),max(page_no),sum(row_count),min(observed_at),max(observed_at)
         FROM v6.ods_response WHERE batch_id=%s""",(bid,)).fetchone()
    require(saved[:3]==(pages,pages,n) and saved[4]==stamp and
            saved[3].astimezone(PT).date()==stamp.astimezone(PT).date(),"page_drift")
    require(zeros in (0,1) and count and not bad and count+zeros==n,"incomplete_typed_day")


def _daily_inspection(db, store, scope, bindings, ctx):
    """Choose the latest applicable check BEFORE filtering its outcome or evidence."""
    cutoff = _inspection_cutoff(ctx,store,scope,bindings)
    day,bid = next(iter(bindings.items()))
    # Daily rechecks have no stage in the original format. Bind them to the exact published
    # batch, plus the store, SID and closed day. A period comparison cannot prove daily ratios.
    row = db.execute("""
        WITH latest AS (
          SELECT c.check_id,c.checked_at,c.outcome,c.results,c.inputs
          FROM v6.sys_reconciliation c
          WHERE c.store_id=%s AND c.scope_id=%s AND c.kind='daily_recheck_v1'
            AND c.first_day=%s AND c.last_day=%s AND c.checked_at<=%s
            AND %s::text IN (c.inputs->>'left',c.inputs->>'right')
            AND (NOT (c.inputs ? 'stage') OR c.inputs->>'stage'='verified')
          ORDER BY c.checked_at DESC,c.check_id DESC LIMIT 1
        )
        SELECT c.check_id,c.outcome,c.results,
               (SELECT count(*)=2 AND min(b.received_rows)=max(b.received_rows)
                FROM v6.sys_batch b
                WHERE b.batch_id IN (c.inputs->>'left',c.inputs->>'right')
                  AND b.store_id=%s AND b.scope_id=%s AND b.sid=%s AND b.endpoint=%s
                  AND b.first_day=%s AND b.last_day=%s AND b.currency='USD'
                  AND b.source_kind='response' AND b.state='checked' AND b.page_count>0
                  AND b.issues->'blocking'='[]'::jsonb
                  AND b.expected_rows=b.received_rows AND b.received_rows>0
                  AND b.received_at>=%s AND b.received_at<=b.verified_at
                  AND b.verified_at<=c.checked_at)
        FROM latest c""",
        (store,scope,day,day,cutoff,bid,store,scope,ctx["sid"],PERFORMANCE,day,day,bounds(day)[1])).fetchone()
    require(row and row[1]=="matched" and row[3] is True, "missing_exact_control")
    result = row[2]
    require(isinstance(result,dict) and type(result.get("difference_count")) is int
            and result["difference_count"] == 0 and result.get("differences") == []
            and type(result.get("rows")) is int and result["rows"] > 0
            and daily_result_fields_valid(result,allow_legacy=True,require_original=True), "missing_exact_control")
    return {row[0]}


def matched(db,store,scope,bindings,*,full_only,inspection=None,require_daily=False):
    """An older matching control cannot attest a newer daily capture."""
    if inspection is not None:
        require(full_only, "inspection_requires_originals")
        return _daily_inspection(db,store,scope,bindings,inspection)
    # Keep old preview imports readable. A newly collected closed day requires a
    # current pair even if a nine-field period check also covers that date.
    strict_daily = full_only or require_daily
    rows=db.execute("""SELECT check_id,kind,inputs,results,outcome FROM v6.sys_reconciliation
        WHERE store_id=%s AND scope_id=%s AND kind IN ('period_v1','daily_recheck_v1')
          AND last_day >= %s AND first_day <= %s ORDER BY checked_at DESC,check_id DESC""",
        (store,scope,min(bindings),max(bindings))).fetchall()
    proofs={}
    ids={v:d for d,v in bindings.items()}
    seen=set()
    for check,kind,inputs,results,outcome in rows:
        if strict_daily and kind=="period_v1":
            continue
        candidates = (inputs["daily"] if kind=="period_v1" else {str(ids[x]):x for x in
                      (inputs["left"],inputs["right"]) if x in ids})
        if not any(bid in ids and str(ids[bid])==stamp for stamp,bid in candidates.items()):
            continue
        identity = (kind,canonical(candidates))
        if identity in seen:
            continue
        seen.add(identity)
        if kind=="daily_recheck_v1":
            require(outcome=="matched" and inputs["left"]!=inputs["right"]
                    and daily_result_fields_valid(results,allow_legacy=not strict_daily,
                                                  require_original=strict_daily)
                    and type(results.get("difference_count")) is int and results["difference_count"]==0
                    and results.get("differences")==[] and type(results.get("rows")) is int
                    and results["rows"]>0, "missing_exact_control")
        elif outcome!="matched" or results.get("difference_count")!=0 or not set(ADDITIVE)<=set(results.get("fields",())):
            continue
        if full_only:
            control=[inputs["reference"]] if kind=="period_v1" else [inputs["left"],inputs["right"]]
            if db.execute("""SELECT count(*) FROM v6.sys_batch WHERE store_id=%s AND scope_id=%s
                AND batch_id=ANY(%s) AND state='checked' AND source_kind='response'""",
                (store,scope,control)).fetchone()[0]!=len(control):
                continue
        for stamp,bid in candidates.items():
            if bid in ids and str(ids[bid])==stamp:
                proofs.setdefault(ids[bid],check)
    require(set(proofs)==set(bindings),"missing_exact_control")
    return set(proofs.values())


def revision(db,store,scope,release,day,old,new,live):
    left=daily_rows(db,store,scope,day,old,with_identity=True)
    right=daily_rows(db,store,scope,day,new,with_identity=True)
    changes=list(differences(left,right))
    cause=("observation" if live else "upstream_change_unconfirmed") if changes else "unchanged"
    db.execute("""INSERT INTO v6.sys_revision
         (release_id,report_date,previous_batch,current_batch,difference_count,before_values,
          after_values,changes,cause) VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s)""",
         (release,day,old,new,len(changes),canonical(totals(left,include_extras=True)),
          canonical(totals(right,include_extras=True)),canonical(changes),cause))

def append(db,store,scope,updates,*,stage="preview",lease=None):
    """Bootstrap in the isolated preview lane, or commit exactly one owned collection."""
    require(bool(updates) and all(type(day) is date for day in updates),"invalid_release_dates")
    require(stage in {"preview","verified"},"invalid_stage")
    if lease is None:
        require(stage=="preview","unowned_publication")
    else:
        import v6_queue
        require((store,scope,PERFORMANCE)==(lease.store_id,lease.scope_id,lease.endpoint)
                and list(updates)==[lease.report_date],"lease_scope_mismatch")
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                   (canonical(["v6-release",store,scope,stage]),))
        if lease:
            v6_queue.assert_owner(db,lease)
        now=db.execute("SELECT clock_timestamp()").fetchone()[0]
        today=now.astimezone(PT).date()
        prior=head(db,store,scope,stage)
        before=prior["batches"] if prior else {}
        after={**before,**updates}
        first,last=min(after),max(after)
        require(last<=today and set(after)==set(days(first,last)),"nonconsecutive_days")
        oldlive=prior["last"] if prior and prior["intraday"] else None
        local_day = None
        recent = os.environ.get("RUIYI_V6_RECENT_DAYS") == "3"
        if recent:
            from v6_local_close import validate_publication
            local_day = validate_publication(db, store, scope, stage, prior, today, lease)
        if lease and lease.phase=="close" and prior:
            closed=prior["closed_through"]
            expected=closed+timedelta(days=1) if closed is not None else prior["first"]
            require(lease.report_date==expected and (expected not in before or expected==oldlive),
                    "unexpected_first_close")
        if oldlive and oldlive<today and local_day is None:
            require(oldlive in updates,"close_previous_day_first")
        changed={day:key for day,key in updates.items() if before.get(day)!=key}

        def commit_lease():
            if lease:
                v6_queue.finish(db,lease,updates[lease.report_date])

        if not changed:
            require(not recent, "stale_batch")
            commit_lease()
            return prior
        meta=checked(db,store,scope,changed)
        old={day:before[day] for day in changed if day in before}
        previous=checked(db,store,scope,old) if old else {}
        for day,bid in changed.items():
            at,kind,_,_=meta[day]
            require(at<=now+timedelta(seconds=5),"future_capture")
            require(kind=="response" or (stage=="preview" and not recent),"raw_response_required")
            require((day==today)==(at.astimezone(PT).date()==day),"unclosed_observation")
            if lease:
                require(lease.slot<=at and (lease.phase=="intraday")== (day==today),
                        "capture_outside_lease")
            if day in previous:
                require(at>previous[day][0],"stale_batch")
            projection(db,store,scope,day,bid,meta[day])
            if recent:
                from v6_local_close import validate_capture
                validate_capture(db, bid, day, meta[day], lease.slot, today, now)
        closed={day:key for day,key in changed.items() if day<today}
        checks=matched(db,store,scope,closed,full_only=stage=="verified",
                       require_daily=lease is not None) if closed and not recent else set()
        live=last==today
        through=last-timedelta(days=int(live))
        sha=manifest_hash(stage,store,scope,after)
        release=db.execute("""INSERT INTO v6.sys_release(store_id,scope_id,first_day,last_day,
                is_intraday,manifest_sha256) VALUES (%s,%s,%s,%s,%s,%s) RETURNING release_id""",
                (store,scope,first,last,live,sha)).fetchone()[0]
        with db.cursor() as cur:
            cur.executemany("""INSERT INTO v6.sys_release_day(release_id,store_id,scope_id,
                report_date,batch_id) VALUES (%s,%s,%s,%s,%s)""",
                [(release,store,scope,day,bid) for day,bid in sorted(after.items())])
        db.execute("""INSERT INTO v6.sys_release_proof
            (release_id,previous_id,stage,changed_on,check_ids,task_key,reason,last_closed)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",(release,prior["release_id"] if prior else None,
            stage,sorted(changed),sorted(checks),lease.task_key if lease else None,
            lease.phase if lease else "replay",through if through>=first else None))
        for day in old:
            revision(db,store,scope,release,day,old[day],changed[day],day==today or day==oldlive)
        result=head(db,store,scope,stage,release)
        require(result["batches"]==after,"manifest_readback_mismatch")
        if local_day is not None:
            # A fresh receipt for a missing neighbour after downtime closes that
            # date too. The last published live day must keep its exact source.
            expected = local_day if live else local_day + timedelta(days=1)
            require(result["closed_through"]==expected and local_day in result["local_closed_days"]
                    and result["batches"][local_day]==before[local_day],"local_close_readback_mismatch")
        if recent and closed:
            require(set(closed) <= set(result["local_closed_days"]), "local_revision_readback_mismatch")
        require(db.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date").fetchone()
                ==(today,),"date_changed_before_commit")
        commit_lease()
        return result


def preview_range(db,store,sid,first,last,*,include_live=False):
    """Use the newest closed batch of every requested day. Never skip a missing day."""
    scope=product_scope(sid)
    rows=db.execute("""SELECT DISTINCT ON (first_day) first_day,batch_id FROM v6.sys_batch
        WHERE store_id=%s AND sid=%s AND scope_id=%s AND state='checked' AND endpoint=%s
        AND first_day=last_day AND first_day BETWEEN %s AND %s
        AND (received_at AT TIME ZONE 'America/Los_Angeles')::date>first_day
        ORDER BY first_day,received_at DESC,batch_id DESC""",
        (store,sid,scope,PERFORMANCE,first,last)).fetchall()
    require([d for d,_ in rows]==days(first,last),"missing_closed_days")
    out=append(db,store,scope,dict(rows))
    yield out
    if include_live:
        obs=db.execute("""SELECT first_day,batch_id FROM v6.sys_batch WHERE store_id=%s AND
           sid=%s AND scope_id=%s AND endpoint=%s AND state='checked' AND first_day=last_day
           AND first_day=(clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date
           AND (received_at AT TIME ZONE 'America/Los_Angeles')::date=first_day
           ORDER BY received_at,batch_id""",(store,sid,scope,PERFORMANCE)).fetchall()
        for day,bid in obs:
            if out["batches"].get(day):
                prior_at=db.execute("SELECT received_at FROM v6.sys_batch WHERE batch_id=%s",
                                    (out["batches"][day],)).fetchone()[0]
                if db.execute("SELECT received_at<=%s FROM v6.sys_batch WHERE batch_id=%s",
                              (prior_at,bid)).fetchone()[0]:
                    continue
            out=append(db,store,scope,{day:bid})
            yield out


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("action",choices=["install","preview"])
    p.add_argument("--store")
    p.add_argument("--sid",type=int)
    p.add_argument("--first",type=date.fromisoformat)
    p.add_argument("--last",type=date.fromisoformat)
    p.add_argument("--include-live",action="store_true")
    args=p.parse_args()
    with connect() as db:
        if args.action=="install":
            return install(db)
        if not all((args.store,args.sid,args.first,args.last)):
            p.error("preview requires store, sid, first, last")
        for item in preview_range(db,args.store,args.sid,args.first,args.last,include_live=args.include_live):
            print(canonical({k:str(v) for k,v in item.items() if k!="batches"}),flush=True)


if __name__=="__main__":
    main()
