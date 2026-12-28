"""Finite exact SP group recovery. Use an explicit published pilot version.

Only already authenticated positive-click group days can become candidates.
A hold is a non-financial outcome, never a count, coverage or authorization.
"""
from collections import Counter
from datetime import timedelta
import re
import sys
import time

import v6_focus as focus
import v6_group_archive as archive
import v6_group_hold as hold
from v6_ad_host import host_connection
from v6_ad_routes import PRODUCT,select_batches
from v6_campaigns import Options
from v6_context import current
from v6_focus_capture import _clock,_service
from v6_focus_sp_job import _available
from v6_focus_sp_receipt import supplement
from v6_group_capture import capture
from v6_history_requests import ConnectionExhausted, Requests
from v6_lingxing_read import Reader
from v6_mcp_product_routes import _members,_selected
from v6_mcp_terms import _period
from v6_metrics import InvalidEvidence,PT
from v6_product_terms import focus_links
from v6_read import snapshot
from v6_release import days,require
from v6_store import canonical

LOCK="ruiyi:gotonovo-us:exact-group-pass-v1"
_MAX_CONSECUTIVE=2
_MAX_DEFERRED=4
SAFE=frozenset({"history_slot_changed","history_gate_busy","group_pass_busy","invalid_group_archive_window","missing_group_archive_members",
    "group_control_mismatch","group_control_changed","group_hold_failed","group_recovery_busy",
    "group_roster_seed_mismatch","missing_group_roster_seed","group_words_totals_mismatch",
    "group_words_scope_mismatch","group_words_already_covered","group_roster_not_eligible",
    "unsupported_group_words_filter","unsupported_group_roster_filter","invalid_group_archive",
    "history_near_capacity","history_disk_reserve","mcp_connection_failed","mcp_http_rejected",
    "focus_sp_service_not_ready","focus_sp_slot_unavailable","business_day_changed","invalid_group_result",
    "duplicate_group_candidate","invalid_group_candidate","group_pass_lock_lost","group_archive_changed",
    "mcp_query_rejected","mcp_tool_unavailable","not_focus_host_session"})


def _queue(targeted,existing,rejected,batches,common,*,recover_empty=False):
    # A whole group is queried at most once, even with multiple pilot ads.
    hits={}
    for (day,child),(pages,_,_) in sorted(targeted.items()):
        require(child in focus.CHILDREN and day in batches,"invalid_group_candidate")
        for _,_,_,rows in pages:
            for row in rows:
                channel,cid,gid,_,asin=row[:5]
                require(channel=="SP" and asin==child and archive._ID.fullmatch(cid)
                        and archive._ID.fullmatch(gid),"invalid_group_candidate")
                if row[10]>0:
                    hits.setdefault((day,cid,gid),child)
    for key in common:
        require(key not in hits,"duplicate_group_candidate")
        hits[key]=None
    skipped=Counter()
    pending=[]
    for (day,cid,gid),seed in hits.items():
        reason=rejected.get((day,cid,gid,batches[day]))
        if (day,cid,gid) in existing:
            skipped["saved"]+=1
        elif recover_empty and reason=="empty_group_words":
            # Only the legacy rejection survives. Require the same complete
            # roster and product pin as a normal recovery, never trust a hold.
            pending.append((day,cid,gid,seed))
        elif reason:
            skipped[reason]+=1
        elif recover_empty:
            skipped["ordinary_gap"]+=1
        else:
            pending.append((day,cid,gid,seed))
    # Most recent incomplete dates first to close the gap beside the common reports.
    pending.sort(key=lambda k:(-k[0].toordinal(),k[1],k[2]))
    return pending,dict(skipped)


def plan(db,release,*,recover_empty=False):
    _service(db)
    require(type(recover_empty) is bool,"invalid_group_candidate")
    with snapshot(db):
        ctx=current(db,release_id=release)
        scope=archive._scope(db,ctx)
        today=_clock(db).astimezone(PT).date()
        first=max(ctx["first"],ctx["closed_through"]-timedelta(days=364),today-timedelta(days=365))
        end=min(today-timedelta(days=3),ctx["closed_through"]-timedelta(days=2))
        require(first<=end and ctx["release_id"]==release,"invalid_group_archive_window")
        dates=days(first,end)
        selected=_selected(db,ctx,scope[2],first,end)
        words=_period(db,scope,dates)
        refs=select_batches(db,ctx,first,end,scope[2],[PRODUCT])
        protected={d:True for d in dates if refs[d,PRODUCT,""].state!="missing"
                   or refs[d,PRODUCT,""].reason=="empty_profile_unproven"}
        members,prices=_members(db,ctx,Options(profile_id=scope[2],ad_type="SP"),first,end)
        require(len(members)==len(dates)*len(focus.CHILDREN),"missing_group_archive_members")
        # Never query search words for a date with an existing common receipt.
        evidence=supplement(db,ctx,scope[2],{**selected,**words,**protected},members,prices)
        require(all(item[1]["spends"]==prices[k][2] for k,item in evidence.items()),"group_control_mismatch")
        common=set()
        for day in sorted((selected.keys()|protected.keys())-words.keys()):
            links,by_day,extra=focus_links(db,ctx,scope[2],[day],Options(ad_type="SP",profile_id=scope[2]))
            ref=by_day[day]
            if not links:
                continue
            if day in extra:
                entry=selected[day]
                require(extra[day]["capture_id"]==entry["capture_id"],"group_control_changed")
                clicked=db.execute("""SELECT DISTINCT campaign_id,group_id,child_asin FROM lx_source.product_day_item
                    WHERE store_id=%s AND capture_id=%s AND child_asin=ANY(%s::text[]) AND ad_type='SP' AND clicks>0""",
                    (scope[0],entry["capture_id"],sorted(focus.CHILDREN)))
            elif ref.state=="captured" and ref.source=="response":
                clicked=db.execute("""SELECT DISTINCT campaign_id,ad_group_id,child_asin FROM v6.dwd_ad_product_daily
                    WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_date=%s AND batch_id=%s
                    AND scope_id=%s AND child_asin=ANY(%s::text[]) AND ad_type='SP'
                    AND source_report='SP_PRODUCT_AD' AND clicks>0""",
                    (*scope,day,ref.batch_id,ref.scope_id,sorted(focus.CHILDREN)))
            else:
                continue
            for cid,gid,child in clicked:
                k=(day,cid,gid)
                if k in links and child in links[k][1]:
                    common.add(k)
        existing=archive._read(db,ctx,archive.WORDS,dates)
        held=hold.held(db,scope,first,end)
        pending,excluded=_queue(evidence,existing,held,ctx["batches"],common,recover_empty=recover_empty)
        summary=dict(version=release,first=str(first),last=str(end),already=excluded,pending=len(pending),
                     supported_days=len({r[0] for r in pending}))
        return scope,today,pending,summary,ctx["batches"]


def _save_hold(db,scope,day,cid,gid,batch,reason):
    with db.transaction():
        require(current(db)["batches"].get(day)==batch,"group_control_changed")
        hold.record(db,scope,day,cid,gid,batch,reason)
        require(hold.held(db,scope,day,day).get((day,cid,gid,batch))==reason,"group_hold_failed")


def run(db,release,*,write=False,defer_network=False,recover_empty=False,pause=time.sleep,emit=lambda _:None):
    _service(db)
    require(type(write) is bool and type(defer_network) is bool and
            db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
                                              (LOCK,)).fetchone()==(True,),"group_pass_busy")
    try:
        scope,today,queue,info,batches=plan(db,release,recover_empty=recover_empty)
        if recover_empty:
            info=dict(info,mode="recover_empty")
        if not write or not queue:
            return dict(info,status="planned" if queue else "no_candidates")
        emit(dict(info,status="started"))
        transport=Requests(db,scope,today,pause,Reader,emit)
        created=rows=held=deferred=consecutive=empty=0
        reasons=Counter()
        for pos,(day,cid,gid,child) in enumerate(queue,1):
            postponed=False
            try:
                entry=transport.call(lambda reader:capture(db,release,day,cid,gid,child,reader=reader,pause=pause),
                                     lambda:_available(db,scope,today,pause))
            except ConnectionExhausted:
                if not defer_network:
                    raise
                # No hold, saved receipt or checkpoint for a network failure.
                # The next invocation discovers this gap from PG afresh.
                deferred+=1
                consecutive+=1
                postponed=True
            except InvalidEvidence as exc:
                reason=str(exc)
                if reason not in hold.REASONS:
                    raise
                if not recover_empty:
                    _save_hold(db,scope,day,cid,gid,batches[day],reason)
                held+=1
                reasons[reason]+=1
                consecutive=0
            else:
                blank=entry.get("empty",False)
                require((entry["day"],entry["campaign"],entry["group"])==(str(day),cid,gid)
                        and type(entry["term_rows"]) is int and type(blank) is bool and entry["proof"]
                        and (entry["term_rows"]>0 and not blank or blank and entry["term_rows"]==0
                             and len(entry["proof"])==1 and all(k in entry and entry[k] is None
                             for k in ("clicks","spend","sales"))),"invalid_group_result")
                empty+=int(blank)
                created+=int(entry["created"])
                rows+=entry["term_rows"]
                # Replaying an existing group does not establish connectivity.
                if entry["created"]:
                    consecutive=0
            # In recovery mode a fresh rejection leaves the legacy hold
            # unchanged. It remains eligible on a later explicit recheck.
            unresolved=held if recover_empty else 0
            status=dict(processed=pos-deferred-unresolved,created=created,held=held,term_rows=rows,
                        remaining=len(queue)-pos+deferred+unresolved,
                        reasons=dict(reasons))
            if empty or recover_empty:
                status["verified_empty"]=empty
            if defer_network:
                status.update(attempted=pos,deferred=deferred,unattempted=len(queue)-pos,
                              reused=pos-deferred-held-created,consecutive=consecutive)
            if postponed:
                emit(dict(status,status="deferred",day=str(day),reason="mcp_connection_failed"))
                if consecutive>=_MAX_CONSECUTIVE or deferred>=_MAX_DEFERRED:
                    break
            elif pos==1 or pos%15==0:
                emit(dict(status,status="collecting"))
            if pos<len(queue):
                pause(2)
        if deferred:
            stop=("consecutive_failures" if consecutive>=_MAX_CONSECUTIVE else
                  "failure_limit" if deferred>=_MAX_DEFERRED else "end_of_pass")
            return dict(status,status="incomplete",reason="mcp_connection_failed",stop_reason=stop)
        if recover_empty and held:
            return dict(status,status="incomplete",reason="empty_recheck_held",stop_reason="end_of_pass")
        # One pass never claims full coverage. New SP candidates may have
        # arrived in the meantime and excluded groups remain unconfirmed.
        return dict(status,status="pass_finished")
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                               (LOCK,)).fetchone()==(True,),"group_pass_lock_lost")


def main(args):
    if (len(args)!=2 or args[0] not in ("--plan","--missing-groups","--plan-empty","--recover-empty")
        or not re.fullmatch("[0-9]{10}",args[1]) or not focus.MIN_RELEASE<=int(args[1])<=focus.MAX_RELEASE):
        return 2
    focus.enable(independent=True)
    try:
        with host_connection("check") as db:
            write=args[0] in ("--missing-groups","--recover-empty")
            result=run(db,int(args[1]),write=write,defer_network=write,recover_empty=args[0].endswith("-empty"),
                       emit=lambda e:print(canonical(e),flush=True))
            print(canonical(result),flush=True)
        return 3 if result["status"]=="incomplete" else 0
    except Exception as exc:
        reason=str(exc) if isinstance(exc,InvalidEvidence) and str(exc) in SAFE else "host_failure"
        print(canonical(dict(status="stopped",reason=reason)),flush=True)
        return 3


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1:]))
