"""SP campaign / group timelines retain immutable paging, action filters and bid folding."""
from collections import defaultdict

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from m1_rule import DAY
from m3_action_data import campaigns
from w4_ads_common import ID, invalid, result, scope_day
from w4_ads_scope import params


def verified_timeline(s,cid,gid,action,only):
    if not ID.fullmatch(cid or "") or s.q.get("ad_type","SP") not in ("SP","ALL"):
        invalid()
    desired={scope_day(s.q,s.dates)} if s.q.get("day") else set(s.dates)
    group_days=s.group(cid,gid) if gid else set()
    partial={(d,gid) for d in group_days}
    start=max(s.ctx["first"],min(min(desired),s.ctx["last"]-6*DAY))
    view=campaigns(s.db,s.ctx,s.access,{cid},start,selected=s.selected,
                   partial=partial,through=max(desired)).get(cid)
    granted=set(view.wide) if view else set()
    approved=desired.intersection(group_days if gid else granted)
    if not view or not approved:
        raise HTTPException(403,"所选日期缺少完整的广告归属或未获授权。")
    wide=approved.intersection(granted)
    if gid:
        wide.intersection_update(s.keyed(cid,gid,wide=True))
    visible={}
    by_day=defaultdict(dict)
    for e in view.events:
        if e.day not in approved or action not in ("all",e.kind) or only and not view.conflict(e):
            continue
        if gid and e.field[0] and e.field[0]!=gid or not e.field[0] and e.day not in wide:
            continue
        visible[e.key]=e
        by_day[str(e.day)][e.key[1]]=True

    # Context contains no object labels. Read display strings only for the requested page.
    page,size=int(s.q.get("page","1")),int(s.q.get("page_size","20"))
    args=dict(params(s),cid=cid,days=sorted(approved),events=Jsonb(dict(by_day)),
              limit=size,offset=(page-1)*size)
    rows=s.db.execute("""SELECT a.pacific_date,a.event_key,a.changed_at_utc,a.action,
                    a.source_label,a.kind,a.object_label,a.before_value,a.after_value,a.raw_log_count
             FROM w5.publish_day p JOIN w5.dwd_ad_config_change_log a
               USING(store_id,sid,marketplace,pacific_date,batch_id)
            WHERE p.store_id=%(store)s AND p.sid=%(sid)s AND p.marketplace=%(market)s
              AND p.domain='ads' AND p.release_id=%(release)s
              AND a.campaign_id=%(cid)s AND a.pacific_date=ANY(%(days)s::date[])
              AND a.observation_type='operation' AND (%(events)s::jsonb->a.pacific_date::text) ? a.event_key
            ORDER BY a.changed_at_utc DESC,a.event_key,a.pacific_date
            LIMIT %(limit)s OFFSET %(offset)s""",args).fetchall() if visible else []
    items=[]
    for d,key,at,label,origin,kind,obj,old,new,n in rows:
        op=visible[d,key]
        items.append(dict(at=at,action=label,source=origin,kind=kind,object=s.clean(obj),
                          before=s.clean(old),after=s.clean(new),raw_log_count=n,is_dedup_folded=n==2,
                          verification=view.verification(op)))
    summary=view.summary(wide)
    if not wide:
        summary.update(current_budget=None,current_controller="来源待核实",conflict_count=0,
                       conflict_summary="仅核实当前广告组",attribution_summary="缺少整活动授权，无法复盘。")
    return result(s,items,note=s.span(approved),total_rows=len(visible),control_summary=summary)
