"""Preserve the native #27 page and withhold an entire group, never an individual metric."""
from collections import Counter, defaultdict

from v6_release import require
from v6_store import canonical, digest

NOTICE="领星曝光数据异常，待核实"


def split(rows):
    """The caller must verify every row's scope, ordinal and unique hour first."""
    from v6_focus_group_hours import _valid_row
    counts=Counter()
    bad=defaultdict(list)
    for n,row in rows:
        require(_valid_row(row,allow_negative_impressions=True),"invalid_hourly_receipt")
        key=str(row["campaign_id"]),str(row["group_id"])
        counts[key]+=1
        if row["impressions"]<0:
            bad[key].append([n,row["hour"],row["impressions"]])
    good=[(n,r) for n,r in rows if (str(r["campaign_id"]),str(r["group_id"])) not in bad]
    return good,{key:(counts[key],issues) for key,issues in bad.items()}


def verify_batch(db,job,batch,state,size):
    from v6_ad_hours import _rows
    ref=dict(state=state,endpoint_id=27,batch_id=batch,batch_rows=size,
             request_ids=tuple(map(str,job.campaign_ids)),day=job.report_date)
    rows=_rows(db,ref,job.profile_id)
    require(ref["state"]==state and len(rows)==size,"invalid_hourly_receipt")
    return split(rows)


def record(db,lease,bid,source,blocked,kind):
    """Only the collector and the isolated/offline reviewer may append exceptions."""
    if not blocked:
        return
    require(len(source)==1 and not source[0].extracted,"invalid_hourly_page")
    sha=digest(source[0].body)
    for (campaign,group),(count,issues) in sorted(blocked.items()):
        args=(lease.store_id,bid,lease.report_date,lease.task_key,lease.run_id,
              campaign,group,sha,canonical(issues),count,kind)
        db.execute("""INSERT INTO v6.hour_group_isolation
            (store_id,batch_id,report_date,task_key,run_id,campaign_id,group_id,source_sha256,
             anomalous_rows,group_rows,source_kind)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s) ON CONFLICT DO NOTHING""",args)
    rows=db.execute("""SELECT campaign_id,group_id,group_rows,anomalous_rows,source_sha256,
        report_date,task_key,run_id::text,source_kind FROM v6.hour_group_isolation
        WHERE store_id=%s AND batch_id=%s ORDER BY campaign_id,group_id""",(lease.store_id,bid)).fetchall()
    require(rows==[(c,g,n,data,sha,lease.report_date,lease.task_key,str(lease.run_id),kind)
                  for (c,g),(n,data) in sorted(blocked.items())],"isolation_readback_difference")


def fingerprints(db,ctx):
    """Include reviewed groups in the immutable W5 calendar's identity."""
    return db.execute("""SELECT report_date,'hour-isolation:'||batch_id||':'||campaign_id||':'||group_id
        FROM v6.hour_group_isolation WHERE store_id=%s AND report_date BETWEEN %s AND %s
        AND verified_at<=%s ORDER BY report_date,batch_id,campaign_id,group_id""",
        (ctx["store_id"],ctx["first"],ctx["last"],ctx["published"]))


def reviewed(db,ctx,task,job,now):
    """Recognize an independently repaired D-2 slot without clearing the original failure."""
    from v6_ad_backfill import _coverage
    rows=db.execute("""SELECT i.batch_id,i.campaign_id,i.group_id,i.group_rows,i.anomalous_rows,
             b.received_rows FROM v6.hour_group_isolation i
        JOIN v6.sys_capture_checkpoint q USING(store_id,task_key,run_id)
        JOIN v6.sys_batch b ON b.store_id=i.store_id AND b.batch_id=i.batch_id
        JOIN v6.ods_response o ON o.batch_id=i.batch_id AND o.page_no=1
        JOIN v6.sys_capture_page p ON (p.store_id,p.task_key,p.run_id,p.page_no)=
                                     (q.store_id,q.task_key,q.run_id,1)
        WHERE i.store_id=%s AND i.task_key=%s AND i.source_kind='staged_review' AND i.verified_at<=%s
          AND q.status='failed' AND q.last_error='validation' AND q.last_batch IS NULL
          AND i.report_date=q.report_date AND q.report_date=b.first_day AND q.endpoint=b.endpoint
          AND q.scope_id=b.scope_id AND i.source_sha256=p.page_sha256 AND o.body_sha256=p.page_sha256""",
          (task.store_id,task.task_key,now)).fetchall()
    if not rows:
        return None
    batch,=set(r[0] for r in rows)
    day=task.report_date
    grade=_coverage(db,ctx,{task.scope_id:job},day,day,now,expected=batch).get((day,task.scope_id))
    require(grade=="captured","hour_review_conflict")
    _,blocked=verify_batch(db,job,batch,grade,rows[0][-1])
    require(blocked=={(c,g):(n,issues) for _,c,g,n,issues,_ in rows},"hour_review_conflict")
    return len(blocked)


def publish_issues(writer,s,refs,day,bid,blocked):
    if not blocked:
        return
    store,sid=writer.scope[:2]
    actual=writer.db.execute("""SELECT campaign_id,group_id,group_rows,anomalous_rows
          FROM v6.hour_group_isolation WHERE store_id=%s AND report_date=%s AND batch_id=%s
            AND verified_at<=%s""",(store,day,bid,s.ctx["published"])).fetchall()
    require({(c,g):(n,rows) for c,g,n,rows in actual}==blocked,"missing_hour_isolation")
    for c,g in blocked:
        key=day,c,g
        if key not in s.links or refs.get((day,s.profile,c),{}).get("batch_id")!=bid:
            continue
        parents=writer.parents(s.links[key].members)
        writer.db.execute("""INSERT INTO w5.ad_group_hour_issue
            (store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id,parents,reason)
            VALUES(%s,%s,'US',%s,%s,%s,%s,%s,'negative_impressions')""",
            (store,sid,day,writer.days[day],c,g,parents))
