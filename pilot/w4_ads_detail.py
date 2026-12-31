"""Read proven configuration intervals, action events, placements and hourly facts."""
from collections import defaultdict
from datetime import timedelta

from fastapi import HTTPException
from v6_data_routes import response
from v6_metrics import PT,bounds
from w4_ads_common import STATE,MATCH,invalid,ratio,result,scope_day,total
from w4_ads_scope import DAILY,pinned,params,amounts
from w4_ads_settings import Configuration


PLACEMENTS = {
    "TOP OF SEARCH ON-AMAZON":("top","搜索结果顶部"),
    "OTHER ON-AMAZON":("rest","其他站内位置"),
    "DETAIL PAGE ON-AMAZON":("product","商品详情页"),
    "OFF AMAZON":("other","站外"),
}


def hourly(s,cid,gid):
    approved=s.group(cid,gid)
    day=scope_day(s.q,s.dates) if s.q.get("day") else max(approved)
    if day not in approved:
        raise HTTPException(403,"该日未取得完整广告组归属，无法读取小时表现。")
    args=dict(params(s),cid=cid,gid=gid,first=day,last=day)
    query=pinned("ad_group_hour","a.hour_label,a.impressions,a.clicks,a.spend,a.orders,a.sales",
                 "AND a.campaign_id=%(cid)s AND a.group_id=%(gid)s")
    hourly={h:amounts(*m) for _,h,*m in s.db.execute(query,args)}
    query=pinned("ad_group_hour_issue","a.reason",
                 "AND a.campaign_id=%(cid)s AND a.group_id=%(gid)s")
    issue=next((code for _,code in s.db.execute(query,args)),None)
    if issue:
        hourly={}
    slots=(bounds(day)[1]-bounds(day)[0])//timedelta(hours=1)
    items=[]
    for h in range(24):
        clock_issue=("ambiguous_fall_hour" if h==1 and slots==25 else
               "nonexistent_spring_hour" if h==2 and slots==23 else None)
        items.append(dict(hour=h,clock_issue=clock_issue,**total([hourly.get(h,{})])))
    wide=s.keyed(cid,gid,wide=True)
    cfg=Configuration(s,day,{cid})
    budget=[]
    events=[]
    if day in wide and cid in cfg.wide:
        query=pinned("dwd_ad_config_change_log",
               "a.observation_type,a.changed_at_utc,a.before_value,a.after_value,a.source_label",
               """AND a.campaign_id=%(cid)s AND a.group_id='' AND a.kind='budget'
                  AND a.observation_type IN ('snapshot','operation') AND a.slot_complete""")
        for _,kind,at,old,new,source in s.db.execute(query+" ORDER BY 3",args):
            if kind=="snapshot":
                budget.append(dict(hour=at.astimezone(PT).hour,value=new,at=at))
            elif old is not None and new is not None and old!=new:
                events.append(dict(at=at,before=old,after=new,source=source))
    note="活动日预算为美西时间的独立观测，不可累加。组报表未标明时区或归因窗，不能据此断言调价效果。"
    if not budget:
        note+="当日缺少可核对的活动预算快照。"
    if issue:
        from w12_hours import NOTICE
        note+=NOTICE+"。"
    elif len(hourly)!=24:
        note+="广告组小时表现不全，缺值已留空。"
    header=cfg.header(cid)
    return response(dict(release_id=s.ctx["release_id"],day=day,items=items,budget=budget,events=events,hour_issue=issue,
                         recent_days=sorted(approved,reverse=True)[:7],note=note,
                         daily_budget=header["daily_budget"],template=header["template"],
                         base_budget=header["base_budget"],template_fields=cfg.templates.get(cid,{}).get("template_fields",{})))


def placements(s,cid,gid):
    allowed=s.group(cid,gid,wide=True)
    cfg=Configuration(s,max(allowed),{cid},templates=False)
    changes=cfg.modifiers.get(cid,{})
    grouped=defaultdict(list)
    known=set()
    from v6_sp_placement_reference import observations
    for day,raw,metrics in observations(s.db,s.ctx,cid,s.window,min(allowed),max(allowed)):
        if day in allowed:
            grouped[raw].append(metrics)
            known.add(day)
    all_spend=total(facts for group in grouped.values() for facts in group)["spend"]
    items=[]
    for raw,group in sorted(grouped.items()):
        code,label=PLACEMENTS.get(raw,("other","其他位置"))
        if s.q.get("placement","ALL") not in ("ALL","all",code):
            continue
        metrics=total(group)
        items.append(dict(placement=label,code=code,bid_modifier_pct=changes.get(code),
                          spend_share=ratio(metrics["spend"],all_spend,100),**metrics))
    summary=total(items)
    summary.update(spend_share=ratio(summary["spend"],all_spend,100))
    note=s.span(known) or ""
    if s.window==1:
        note+="领星未返回广告位 1 天归因的订单额或销售额。"
    if not known:
        note="缺少可核验的整活动广告位日报。"
    return result(s,items,summary=summary,note=note or None,modifier_day=cfg.day if changes else None)


LABELS={"negative":"否定","state":"启停","name":"名称修改","budget":"改预算",
        "bid":"改竞价","placement":"广告位调整","other":"操作记录"}
OBJECTS={"campaign":"活动","keyword":"投放词","product_target":"定向","product_ad":"推广商品",
         "group":"广告组","ad_group":"广告组","negative_keyword":"否定词","negative_target":"否定商品"}


def _localized(value):
    if value is None:
        return None
    code=str(value)
    return STATE.get(code.upper()) or MATCH.get(code.replace("_","").lower()) or code


def _project(s,item):
    fields=item.get("fields") or []
    key=item.get("kind") or next((k for k in item.get("categories",[]) if k in LABELS),"other")
    before=item.get("before")
    after=item.get("after")
    if fields:
        def join(side):
            seen=[f["label"]+" "+str(_localized(f[side])) for f in fields if f[side] is not None]
            return " · ".join(seen) if seen else None
        before,after=join("before"),join("after")
    label=LABELS[key]
    if key=="negative":
        label={"否定精准":"精准否","否定词组":"词组否"}.get(item.get("match_type"),"否定")
        if item.get("object_type")=="negative_target":
            label="否定商品"
    return dict(at=item["occurred_at"],action=label,source=item["source"],kind=key,
                object=s.clean(item["target_label"]) or OBJECTS.get(item["object_type"],"广告对象"),
                before=s.clean(before),after=s.clean(after),is_dedup_folded=False,raw_log_count=1)


def _timeline_rows(s,data,action):
    records={item["event_id"]:item for item in data["operations"]["items"]}
    for item in data["items"]:
        records.setdefault(item["event_id"],item)
    display={}
    for ident,entry in records.items():
        item=_project(s,entry)
        if action in ("all",item["kind"]):
            display[ident]=item
    for pair in data.get("bid_folds",[]):
        first,second=pair["web_id"],pair["history_id"]
        if first in display and second in display and pair["release_id"]==s.ctx["release_id"]:
            display[first].update(is_dedup_folded=True,raw_log_count=2)
            del display[second]
    return list(display.values())


def timeline(s,cid,gid):
    action=s.q.get("action","all").lower()
    only=s.q.get("only_conflict","0")
    if action not in {"all",*LABELS} or "export" in s.q or only not in ("0","1"):
        invalid()
    if s.ctx.get("ad_cutoff") is not None:
        from m3_action_timeline import verified_timeline
        return verified_timeline(s,cid,gid,action,only=="1")
    if only=="1":
        invalid()
    approved=s.group(cid,gid)
    if s.q.get("day"):
        approved&={scope_day(s.q,s.dates)}
        if not approved:
            raise HTTPException(403,"该日缺少可信的广告组归属。")
    wide=s.keyed(cid,gid,wide=True)&approved
    args=dict(params(s),cid=cid,gid=gid,approved=sorted(approved),wide=sorted(wide),
              first=min(approved),last=max(approved),kind=action)
    # Build the approved day map once. Drive two disjoint ranges by the
    # campaign/group/time index instead of replaying an entire batch per day.
    args.update(lo=bounds(min(approved))[0],hi=bounds(max(approved))[1])
    day_map="""WITH approved_days AS MATERIALIZED (
        SELECT jsonb_object_agg(p.pacific_date::text,p.batch_id) AS batches
        FROM w5.publish_day p WHERE p.store_id=%(store)s AND p.sid=%(sid)s
          AND p.marketplace=%(market)s AND p.domain='ads' AND p.release_id=%(release)s
          AND p.pacific_date=ANY(%(approved)s::date[])) """
    def window(predicate):
        return f"""SELECT a.pacific_date,a.changed_at_utc,a.action,a.source_label,a.kind,
                     a.object_label,a.before_value,a.after_value,a.raw_log_count,a.event_key
           FROM w5.dwd_ad_config_change_log a
          WHERE a.store_id=%(store)s AND a.sid=%(sid)s AND a.marketplace=%(market)s
            AND a.campaign_id=%(cid)s AND {predicate}
            AND a.changed_at_utc>=%(lo)s AND a.changed_at_utc<%(hi)s
            AND a.pacific_date=(a.changed_at_utc AT TIME ZONE 'America/Los_Angeles')::date
            AND ((SELECT batches FROM approved_days)->>a.pacific_date::text)=a.batch_id
            AND a.observation_type='operation' AND (%(kind)s='all' OR a.kind=%(kind)s)"""
    query=window("a.group_id=%(gid)s")
    if wide:
        query+=" UNION ALL "+window("a.group_id='' AND a.pacific_date=ANY(%(wide)s::date[])")
    size=int(s.q.get("page_size","20"))
    page=int(s.q.get("page","1"))
    args.update(limit=size,offset=(page-1)*size)
    sql=day_map+"""SELECT t.*,count(*) OVER() FROM ("""+query+""") t
           ORDER BY changed_at_utc DESC,event_key LIMIT %(limit)s OFFSET %(offset)s"""
    rows=s.db.execute(sql,args).fetchall()
    total_count=rows[0][-1] if rows else 0
    def row(at,action,source,kind,obj,old,new,n):
        return dict(at=at,action=action,source=source,kind=kind,object=s.clean(obj),
                    before=s.clean(old),after=s.clean(new),is_dedup_folded=n==2,raw_log_count=n)
    items=[row(*r[1:-2]) for r in rows]
    # The signed manifest pins all dates and all private day hashes; the token is
    # independent of which server-side page happens to be loaded.
    filtered=result(s,[],note=s.span(approved))
    import json
    data=json.loads(filtered.body)
    data.update(items=items,total=total_count)
    return response(data)
