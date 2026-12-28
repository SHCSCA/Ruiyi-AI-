"""Read-only timing and bid collection for the bound PostgreSQL host."""
from __future__ import annotations
import os
import uuid
from datetime import timedelta
from v6_ad_pulse import clock, installed, snapshot
from v6_metrics import PT,InvalidEvidence
from v6_release import require
from v6_pc_capture import _scope,_LOCK,collect_round
from v6_lingxing_read import CAMPAIGN,LOG

# Safe public categories. Never store the provider reply, token, network address or SQL diagnostics.
def category(exc):
    if isinstance(exc,(TimeoutError,OSError)):
        return "network"
    if not isinstance(exc,InvalidEvidence):
        return "unavailable"
    reason=str(exc)
    if reason=="mcp_connection_failed":return "network"
    if reason in ("mcp_query_rejected","mcp_tool_unavailable","unlisted_mcp_tool","unsupported_mcp_filter",
                  "mcp_http_rejected","mcp_rate_limited"):
        return "provider"
    if reason in ("report_total_changed","non_unique_ad_page","overlapping_budget_logs","overlapping_ad_logs"):
        return "changed"
    if reason=="missing_timing_roster":return "no_roster"
    if reason in ("business_day_changed","invalid_report_date","invalid_capture_clock"):return "clock"
    return "verification"


def delay(reason):
    return timedelta(minutes={"network":3,"provider":60,"unavailable":15,"clock":5,
                               "changed":10,"no_roster":60,"verification":20}[reason])


def beat(db,store):
    db.execute("""INSERT INTO lx_source.timing_heartbeat(store_id,last_seen) VALUES(%s,clock_timestamp())
        ON CONFLICT (store_id) DO UPDATE SET last_seen=excluded.last_seen""",(store,))


def evidence(db,scope,day,phase,started,summary,ids):
    closing=phase=="close"
    require(summary["day"]==str(day) and summary["timezone"]==PT.key and summary["status"]=="committed"
            and len(set(ids))==len(ids)==summary["budget_shards"]+1+int(not closing),
            "invalid_round_shape")
    rows=db.execute("""SELECT a.tool_id,a.filters,a.first_seen,a.last_seen,a.reviewed_at,a.page_count,a.expected
        FROM unnest(%s::text[]) WITH ORDINALITY AS k(id,seq)
        JOIN lx_source.ad_capture a ON a.capture_id=k.id
        WHERE a.store_id=%s AND a.sid=%s AND a.profile_id=%s
          AND a.first_day=%s AND a.last_day=%s AND a.status IN ('checked','empty')
        ORDER BY k.seq""",(ids,*scope,day,day)).fetchall()
    require(len(rows)==len(ids), "invalid_round_members")
    finished=clock(db)
    last=started
    seen=set()
    campaigns,budgets,bids,pages=(summary[k] for k in
             ("timing_campaigns","timing_budget_events","bid_events","pages"))
    for i,(tool,f,lo,hi,reviewed,n,total) in enumerate(rows):
        require(last<=lo<=hi<=reviewed<=finished,"invalid_capture_clock")
        last=hi
        if not closing and i==0:
            require(tool==CAMPAIGN and f.get("ads_strategy")==["TimingTactics"]
                    and f.get("profile_ids")==[scope[2]] and total==campaigns,"invalid_round_campaigns")
        else:
            require(tool==LOG and f.get("profile_id")==scope[2],"invalid_round_scope")
            if i==len(rows)-1:
                require(f.get("operate_type")==["bid"] and "campaign_id" not in f and "module_name" not in f
                        and total==bids,"invalid_round_bids")
            else:
                group=f.get("campaign_id",[])
                require(f.get("operate_type")==["budget"] and f.get("module_name")==["TimingTactics"]
                        and group and not seen.intersection(group) and len(set(group))==len(group),
                        "invalid_round_budgets")
                seen.update(group)
    require(len(seen)==campaigns and pages==sum(row[5] for row in rows) and
            budgets==sum(row[6] for row in rows[int(not closing):-1]),"invalid_round_total")
    require(last.astimezone(PT).isoformat(timespec='seconds')==summary['last_received_at']
            and started.astimezone(PT).date()==finished.astimezone(PT).date(),"invalid_capture_clock")
    return last,finished


def _acquire(db,scope,day,phase,started):
    summary,ids=collect_round(db,scope,day,closing=phase=="close")
    received,finished=evidence(db,scope,day,phase,started,summary,ids)
    run=uuid.uuid4()
    stats=tuple(summary[k] for k in ("timing_campaigns","budget_shards","timing_budget_events","bid_events","pages"))
    db.execute("""INSERT INTO lx_source.timing_run
      (store_id,sid,profile_id,run_id,report_day,phase,started_at,received_at,finished_at,
       campaign_count,shard_count,budget_count,bid_count,page_count)
      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
      (*scope,run,day,phase,started,received,finished,*stats))
    db.execute("""INSERT INTO lx_source.timing_member(store_id,run_id,ordinal,capture_id)
       SELECT %s,%s,ord,id FROM unnest(%s::text[]) WITH ORDINALITY AS a(id,ord)""",(scope[0],run,ids))
    readback=db.execute("""SELECT m.capture_id,r.report_day,r.phase,r.received_at,r.error_code
              FROM lx_source.timing_member m JOIN lx_source.timing_run r USING(store_id,run_id)
              WHERE m.store_id=%s AND m.run_id=%s ORDER BY m.ordinal""",(scope[0],run)).fetchall()
    require(readback==[(i,day,phase,received,None) for i in ids],"round_receipt_mismatch")
    require(clock(db).astimezone(PT).date()==started.astimezone(PT).date(),"business_day_changed")
    return dict(phase=phase,**summary)


def tick(db):
    """One job at most. The whole round and its ledger are one PG commit."""
    if getattr(getattr(db, "info", None), "dbname", None) == "ruiyi":
        require(os.name=="posix" and os.environ.get("RUIYI_LX_MCP_CREDENTIAL")=="lingxing_mcp_key",
                "host_only")
    require(db.autocommit and installed(db),"warehouse_not_ready")
    scope=_scope(db)
    beat(db,scope[0])
    with db.transaction():
        if db.execute(_LOCK).fetchone()!=(True,):
            return {"status":"busy"}
        s=snapshot(db,scope)
        job=s.next_job()
        if not job:
            return {"status":"idle"}
        day,phase=job
        started=clock(db)
        if s.today!=started.astimezone(PT).date():
            return {"status":"deferred"}
        # Leave the tail of a PT day for the next round. An overrun also rolls back in collect_round.
        if started.astimezone(PT).hour==23 and started.astimezone(PT).minute>=58:
            return {"status":"deferred"}
        try:
            with db.transaction():
                result=_acquire(db,scope,day,phase,started)
        except Exception as exc:
            reason=category(exc)
            end=clock(db)
            require(_scope(db)==scope,"store_binding_changed")
            db.execute("""INSERT INTO lx_source.timing_run
                (store_id,sid,profile_id,run_id,report_day,phase,started_at,finished_at,error_code,retry_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (*scope,uuid.uuid4(),day,phase,started,end,reason,end+delay(reason)))
            result=dict(status="deferred",day=str(day),phase=phase,reason=reason)
        beat(db,scope[0])
    return result


if __name__=="__main__":
    raise SystemExit("Use the managed ad services on the test server.")
