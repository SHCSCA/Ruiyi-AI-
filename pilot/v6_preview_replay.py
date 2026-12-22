"""Share the observed product day between two isolated previews, without a second live API caller.

Only an exact native receipt is transferable. Backfill and the realtime observer have
independent release numbers. There is never a write to the observer or a verified stage.
"""
from datetime import timedelta
import gzip
import hashlib

from v6_context import current
from v6_metrics import PT, PERFORMANCE
from v6_reconcile import compare_repeated_day
from v6_release import append, require
from v6_store import CONTRACT, Page, canonical, digest, ingest, inspect_batch, verify_pages

DAY = timedelta(days=1)


def _valid_pair(left, right):
    keys = ("store_id", "sid", "scope_id", "stage")
    require(left["stage"] == "preview" and all(left[k] == right[k] for k in keys),
            "incompatible_previews")


def _pages(db, ctx, day, bid, cutoff):
    row = db.execute("""SELECT received_at,expected_rows,page_count,contract_version
        FROM v6.sys_batch WHERE batch_id=%s AND store_id=%s AND scope_id=%s
        AND sid=%s AND endpoint=%s AND currency='USD' AND state='checked'
        AND source_kind='response' AND received_at<=verified_at AND verified_at<=%s
        AND first_day=%s AND last_day=%s AND expected_rows=received_rows
        AND received_rows>0 AND issues->'blocking'='[]'::jsonb""",
        (bid,ctx["store_id"],ctx["scope_id"],ctx["sid"],PERFORMANCE,cutoff,day,day)).fetchone()
    require(row and row[3] == CONTRACT, "incomplete_preview_receipt")
    received,total,count,version = row
    pages = []
    for n,request,stamp,records,reported,sha,body,zipped_sha in db.execute("""
        SELECT page_no,request,observed_at,row_count,total,body_sha256,body_gzip,gzip_sha256
        FROM v6.ods_response WHERE batch_id=%s ORDER BY page_no""",(bid,)):
        require(n == len(pages)+1 and total == reported and hashlib.sha256(body).digest()==zipped_sha,
                "preview_page_mismatch")
        meta = dict(endpoint=PERFORMANCE,page=n,request=request,records=records,total=total,
                    observed=stamp.astimezone(PT).isoformat(),sha256=sha,file=f"{n:05}-{sha}.json.gz")
        pages.append(Page.parse(meta,gzip.decompress(body)))
    require(len(pages)==count and count>0 and not any(p.extracted for p in pages)
            and max(p.observed for p in pages)==received, "preview_page_count")
    verify_pages(db,bid,pages)
    scope,first,last,rows,state,_=inspect_batch(pages,ctx["sid"])
    require(first==last==day and total==rows and state=="captured"
            and digest(canonical(scope))==ctx["scope_id"], "preview_scope_mismatch")
    calculated=digest(canonical([ctx["store_id"],PERFORMANCE,ctx["scope_id"],version,
        [[p.meta["request"],p.observed.isoformat(),p.meta["sha256"],p.meta["total"],None] for p in pages]]))
    require(calculated==bid,"preview_identity_mismatch")
    return pages


def _source_day(db, ctx, day, *, closed):
    bid=ctx["batches"].get(day)
    require(bid and (day<=ctx["closed_through"])==closed, "missing_source_day")
    if not closed:
        pages=_pages(db,ctx,day,bid,ctx["published"])
        require(all(p.observed.astimezone(PT).date()==day for p in pages),"unexpected_live_capture")
        return [(bid,pages)]
    # Daily controls are locally re-executed as well. A stale match must not override
    # a later contradictory control for the exact same observation.
    control=db.execute("""SELECT inputs->>'left',inputs->>'right',outcome,checked_at
        FROM v6.sys_reconciliation WHERE store_id=%s AND scope_id=%s AND kind='daily_recheck_v1'
        AND first_day=%s AND last_day=%s AND %s IN (inputs->>'left',inputs->>'right')
        AND checked_at<=%s ORDER BY checked_at DESC,check_id DESC LIMIT 1""",
        (ctx["store_id"],ctx["scope_id"],day,day,bid,ctx["published"])).fetchone()
    require(control and control[2]=="matched" and control[0] and control[1] and control[0]!=control[1],
            "unproven_observer_close")
    other = control[1] if control[0]==bid else control[0]
    receipts=[(key,_pages(db,ctx,day,key,control[3])) for key in (bid,other)]
    times=[[p.observed for p in pages] for _,pages in receipts]
    require(all(stamp.astimezone(PT).date()>day for seq in times for stamp in seq)
            and (max(times[0])<min(times[1]) or max(times[1])<min(times[0])),
            "unproven_independent_close")
    return receipts


def _selected(src, dst, now):
    _valid_pair(src,dst)
    today=now.astimezone(PT).date()
    require(src["last"]<=today and dst["last"]<=today, "preview_clock_mismatch")
    for side in (src,dst):
        through=side["closed_through"]
        require(through and through<today and through==side["last"]-int(side["intraday"])*DAY,
                "calendar_out_of_range")
    count=(src["closed_through"]-dst["closed_through"]).days
    if count<0 or (not count and (not src["intraday"] or src["last"]!=today)):
        return None
    require(count<=7,"explicit_larger_replay_required")
    changes=[(dst["closed_through"]+i*DAY,True) for i in range(1,count+1)]
    require(all(day in src["batches"] for day,_ in changes),"observer_date_gap")
    if src["last"]==today and src["intraday"] and dst["batches"].get(today)!=src["batches"].get(today):
        changes.append((today,False))
    return changes


def advance(source, dest, *, expected_release):
    """Read one consistent observer snapshot. Import a missing close before its new live day."""
    require(type(expected_release) is int and expected_release>0,"invalid_release_request")
    require(source.info.dbname!=dest.info.dbname,"same_preview")
    dst=current(dest)
    require(dst["release_id"]==expected_release,"preview_head_changed")
    with source.transaction():
        source.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        src=current(source)
        now=source.execute("SELECT transaction_timestamp()").fetchone()[0]
        require(src["published"]<=now,"future_observer_publication")
        changes=_selected(src,dst,now)
        if changes is None:
            return dict(status="waiting_for_observer",source_release=src["release_id"])
        live=source.execute("""SELECT received_at FROM v6.sys_batch
            WHERE batch_id=%s AND store_id=%s AND scope_id=%s AND state='checked'
              AND source_kind='response' AND received_at<=verified_at AND verified_at<=%s""",
            (src["batches"][src["last"]],src["store_id"],src["scope_id"],src["published"])).fetchone()
        require(live and live[0]<=now and (live[0].astimezone(PT).date()==src["last"] if src["intraday"]
                else live[0].astimezone(PT).date()>src["last"]),"invalid_observer_clock")
        packets=[(day,closed,_source_day(source,src,day,closed=closed)) for day,closed in changes]
    result=dict(status="unchanged",source_release=src["release_id"],release=dst["release_id"],
                closed=False,observed=(live[0].astimezone(PT).isoformat(timespec="seconds")
                                       if src["intraday"] and src["last"]==now.astimezone(PT).date() else None))
    if not changes:
        return result
    with dest.transaction():
        locked=dest.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
            (canonical(["v6-release",dst["store_id"],dst["scope_id"],dst["stage"]]),)).fetchone()[0]
        require(locked and current(dest)["release_id"]==expected_release,"preview_head_changed")
        require(not dest.execute("SELECT EXISTS(SELECT FROM v6.sys_release_proof WHERE stage='verified')").fetchone()[0],
                "mixed_stages")
        clock=dest.execute("SELECT clock_timestamp()").fetchone()[0]
        require(clock.astimezone(PT).date()==now.astimezone(PT).date(),"preview_clock_mismatch")
        updates={}
        for day,closed,items in packets:
            for key,pages in items:
                saved=ingest(dest,dst["store_id"],dst["sid"],pages)
                require(saved["batch"]==key and saved["state"]=="checked","invalid_preview_copy")
            if closed:
                r=compare_repeated_day(dest,dst["store_id"],items[0][0],items[1][0])
                require(r["outcome"]=="matched","close_replay_mismatch")
                result["closed"]=True
            updates[day]=items[0][0]
        new=append(dest,dst["store_id"],dst["scope_id"],updates,stage="preview")
        require(new["batches"]=={**dst["batches"],**updates} and new["release_id"]>expected_release,
                "preview_readback_failed")
        result.update(status="replayed",release=new["release_id"])
    return result
