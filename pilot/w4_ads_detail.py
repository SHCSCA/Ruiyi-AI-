"""Campaign detail from the selected period, with separate observation and event clocks."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import groupby

from fastapi import HTTPException

import v6_ad_routes as ads
import v6_campaign_budget_log as log
import v6_campaign_budget_observations as obs
import v6_focus_group_hours as hours
import v6_native_operations as operations
import v6_sp_placement_reference as placements_source
from v6_data_routes import response
from v6_metrics import PT, bounds
from v6_store import canonical, digest, scope_of
from w4_ads_common import STATE, MATCH, invalid, ratio, result, scope_day, total, values
from w4_ads_settings import Configuration


PLACEMENTS = {
    "TOP OF SEARCH ON-AMAZON":("top","搜索结果顶部"),
    "OTHER ON-AMAZON":("rest","其他站内位置"),
    "DETAIL PAGE ON-AMAZON":("product","商品详情页"),
    "OFF AMAZON":("other","站外"),
}
ORIGIN = {"manual":"手动调整","schedule":"分时策略","other":"其他来源"}


def _hour_budgets(s,day,cid):
    """Pair actual #48 and #50 checkpoints. Re-prove the actor scope at every hour."""
    q=s.options(day,cid)
    scope=s.scope
    lo,hi=bounds(day)
    cutoff=obs._utc(s.ctx["published"])
    paths=[obs.campaigns.PATHS[i] for i in (48,50)]
    scopes=[digest(canonical(dict(scope_of(path,{"sid":scope[1]}),profile_id=scope[2]))) for path in paths]
    buckets=defaultdict(list)
    for header in s.db.execute(obs._HEADERS,dict(sid=scope[1],store=scope[0],paths=paths,
                                  scopes=scopes,day=day,lo=lo,hi=hi,cutoff=cutoff)):
        slot=obs._utc(header[0])
        if lo<=slot<hi and slot<=cutoff:
            buckets[slot.replace(minute=0,second=0,microsecond=0)].append(header)
    candidates=[pair for _,pair in sorted(buckets.items()) if len(pair)==2 and
                {row[1] for row in pair}==set(paths) and all(h[-1] is True for h in pair)]
    bids=[h[4] for pair in candidates for h in pair]
    if not bids:
        return []
    members,selected=obs.settings._roster_selection(s.db,s.ctx,q,day)
    members={k:v for k,v in members.items() if k[1] in s.allowed}
    pages=defaultdict(list)
    params=dict(batches=bids,profile=s.profile,campaign=cid)
    for bid,*row in s.db.execute(obs.settings_read(s.db,obs._PAGES),params):
        pages[bid].append(row)
    rows=[]
    for pair in candidates:
        try:
            item,_=obs._observe(pair,pages,s.ctx,scope,q,day,members,selected)
        except obs.settings._BAD:
            continue
        stamp=datetime.fromisoformat(item["observed_at"]).astimezone(PT)
        rows.append(dict(hour=stamp.hour,value=item["daily_budget"],at=stamp))
    return rows


def hourly(s,cid,gid):
    approved=s.group(cid,gid)
    day=scope_day(s.q,s.dates) if s.q.get("day") else max(approved)
    if day not in approved:
        raise HTTPException(403,"该日未取得完整广告组归属，无法读取小时表现。")
    source=hours.read(s.db,s.ctx,s.options(day,cid,gid))
    items=[]
    for row in source["items"]:
        metrics=row["metrics"]
        facts=values(metrics["values"] if metrics else None)
        if metrics:
            facts.update(metrics["display"])
        items.append(dict(hour=row["hour"],clock_issue=row["clock_issue"],**facts))
    wide=s.keyed(cid,gid,wide=True)
    cfg=Configuration(s,day,{cid})
    budget=[]
    events=[]
    if day in wide and cid in cfg.wide:
        budget=_hour_budgets(s,day,cid)
        receipt=log.read(s.db,s.ctx,s.scope,cid,{day})[day]
        events=[dict(at=e["at"],before=e["before"],after=e["after"],source=ORIGIN.get(e["origin"],"其他来源"))
                for e in receipt["events"] if e.get("changed")]
    note="活动日预算为美西时间的独立观测，不可累加。组报表未标明时区或归因窗，不能据此断言调价效果。"
    if not budget:
        note+="当日缺少可核对的活动预算快照。"
    if source["status"] not in ("ready","intraday"):
        note+="广告组小时表现不全，缺值已留空。"
    header=cfg.header(cid)
    return response(dict(release_id=s.ctx["release_id"],day=day,items=items,budget=budget,events=events,
                         recent_days=sorted(approved,reverse=True)[:7],note=note,
                         daily_budget=header["daily_budget"],template=header["template"],
                         base_budget=header["base_budget"],template_fields=cfg.templates.get(cid,{}).get("template_fields",{})))


def placements(s,cid,gid):
    allowed=s.group(cid,gid,wide=True)
    first,last=s.dates[0],s.dates[-1]
    q=ads.Scope(first,last,s.profile,cid,gid,s.scope[0],s.ctx["release_id"],s.window)
    refs=ads.select_batches(s.db,s.ctx,first,last,s.profile,[ads.PLACEMENT])
    report=placements_source.read_many(s.db,s.ctx,q,[v for v in refs.values() if v.day in allowed])
    cfg=Configuration(s,max(allowed),{cid},templates=False)
    changes=cfg.modifiers.get(cid,{})
    grouped=defaultdict(list)
    known=set()
    for day in allowed:
        part=report[day]
        if part["status"] not in ("ready","intraday","empty","no_record"):
            continue
        known.add(day)
        for row in part["items"]:
            grouped[row["placement"]].append(values(row["values"]))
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
    return response(dict(release_id=s.ctx["release_id"],items=items,summary=summary,note=note or None,
                         modifier_day=cfg.day if changes else None))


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
    if action not in {"all",*LABELS}:
        invalid()
    approved=s.group(cid,gid)
    if s.q.get("day"):
        approved&={scope_day(s.q,s.dates)}
        if not approved:
            raise HTTPException(403,"该日缺少可信的广告组归属。")
    wide=s.keyed(cid,gid,wide=True)
    known=set()
    items=[]
    partial=False
    # Separate contiguous proven days, with no bridging of authorisation gaps.
    for (_,include),group in groupby(enumerate(sorted(approved)),lambda row:(row[1].toordinal()-row[0],row[1] in wide)):
        span=[d for _,d in group]
        data=operations.read(s.db,s.ctx,s.scope,span[0],span[-1],cid,gid,
                             campaign_access=include,withheld_days=[])
        if not data:
            continue
        known.update(span)
        partial|=data["status"]=="partial"
        items.extend(_timeline_rows(s,data,action))
    items.sort(key=lambda item:item["at"].astimezone(timezone.utc),reverse=True)
    note="部分操作尚无完整记录，未按设置快照推测。" if partial or known!=approved else None
    return result(s,items,note=note)
