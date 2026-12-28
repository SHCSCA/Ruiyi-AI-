"""Exact group-day queries, attributed targeting rows and effective negative snapshots."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import re

from fastapi import HTTPException

from v6_ad_routes import QUERY, OK, Scope, select_batches, _negative_page_allowed
from v6_group_compare import _FIELDS
from v6_metrics import PT, InvalidEvidence
from v6_native_group_window import _batch, _columns, _identity, _measure
from v6_release import require
from w4_ads_common import MATCH, accepted, contains, invalid, result, sorted_rows, total, values
from w4_ads_scope import Session
from w4_ads_settings import Configuration, _state, _filters, targets_for, _over
from w4_filters import days


_WORDS = """
    WITH approved AS (
        SELECT * FROM unnest(%(dates)s::date[],%(bids)s::text[],%(scopes)s::text[],%(kinds)s::text[])
           AS a(day,bid,scope,kind)
    ), eligible AS (
        SELECT * FROM unnest(%(day)s::date[],%(cids)s::text[],%(gids)s::text[]) AS e(day,cid,gid)
    )
    SELECT a.day,e.cid,e.gid,a.kind,t.query_raw,t.target_id,t.match_type,t.target_text,t.raw_payload,{columns}
      FROM approved a JOIN eligible e ON e.day=a.day
      JOIN v6.dwd_ad_search_term_daily t ON t.batch_id=a.bid AND t.scope_id=a.scope
        AND t.report_date=a.day AND t.target_type=a.kind AND t.campaign_id=e.cid AND t.ad_group_id=e.gid
     WHERE t.store_id=%(store)s AND t.profile_id=%(profile)s AND t.sid=%(sid)s
       AND t.source_report='SP_QUERY_WORD' AND t.ad_type='SP' AND t.report_date BETWEEN %(first)s AND %(last)s
"""


def words(s,links):
    """Reject a half-observed day. A query can belong to multiple targets in the same group."""
    if not links:
        return [],{}
    first,last=s.dates[0],s.dates[-1]
    all_refs=select_batches(s.db,s.ctx,first,last,s.profile,[QUERY])
    states,refs={},[]
    for day in {k[0] for k in links}:
        parts=[all_refs[day,QUERY,kind] for kind in ("keyword","target")]
        if all(_batch(s.ctx,(day,QUERY,r.variant),r)=="ok" for r in parts):
            states[day]="empty" if all(not r.rows for r in parts) else "no_record"
            refs.extend(r for r in parts if r.rows)
    if not refs:
        return [],states
    args=dict(dates=[r.day for r in refs],bids=[r.batch_id for r in refs],scopes=[r.scope_id for r in refs],
              kinds=[r.variant for r in refs],day=[k[0] for k in links],cids=[k[1] for k in links],
              gids=[k[2] for k in links],first=first,last=last,store=s.scope[0],profile=s.profile,sid=s.scope[1])
    columns=_columns(s.window)
    statement=_WORDS.format(columns=",".join("t."+k for k in columns))
    records=[]
    for day,cid,gid,kind,word,target,match,text,raw,*amounts in s.db.execute(statement,args):
        link=links[day,cid,gid]
        identity=_identity(raw,s.scope,day,cid,gid,kind,link.members)
        require(identity==(target,match,word) and text==raw["target_text"],"invalid_term_link")
        facts={key:_measure(raw,col,value,key) for col,value,key in zip(columns,amounts,_FIELDS,strict=True)}
        if not word or s.clean(word)!=word:
            continue
        records.append((day,cid,gid,word,match,text,values(facts)))
    return records,states


def terms(s,cid,gid):
    mode=s.q.get("mode","group")
    phrase=s.q.get("term")
    if mode in ("daily","compare") and not phrase:
        invalid()
    eligible=s.group(cid,gid)
    links={k:v for k,v in s.links.items() if mode=="compare" or k[1:]==(cid,gid)}
    rows,states=words(s,links)
    grouped=defaultdict(list)
    matched=set()
    asins=defaultdict(set)
    matches=defaultdict(set)
    texts=defaultdict(set)
    for day,campaign,group,word,match,text,metrics in rows:
        if ((phrase and phrase!=word) or not contains(s.q,word)
                or s.q.get("match_type","ALL") not in ("ALL","",match,match.upper())):
            continue
        key=(campaign,group,word,day if mode=="daily" else None)
        grouped[key].append(metrics)
        asins[key].update(links[day,campaign,group].members)
        matches[key].add(MATCH.get((match or "").lower(),"商品定向"))
        texts[key].add(s.clean(text))
        if (campaign,group)==(cid,gid):
            matched.add(word)
    if mode=="daily":
        for d in reversed(s.dates):
            grouped[(cid,gid,phrase,d)]
    output=[]
    goals=targets_for(s)
    filtered=any(s.q.get(k) not in (None,"","ALL") for k in ("method","status","budget_tool"))
    cfg=(Configuration(s,s.dates[-1],{c for d,c,g in links},targets=True)
         if filtered or s.q.get("quick")=="paused_timing" else None)
    for key,metrics in grouped.items():
        campaign,group,word,day=key
        if mode=="compare" and word not in matched:
            continue
        item=dict(term=word,group_id=group,campaign_id=campaign,shared=len(asins[key])>1,
                  asins=sorted(asins[key]),match_type=" · ".join(sorted(matches[key])) or None,
                  target=next(iter(texts[key])) if len(texts[key])==1 else "多个投放对象" if texts[key] else None,
                  **total(metrics))
        if cfg:
            header=cfg.header(campaign)
            item.update(status=header["status"],budget_tool=header["budget_tool"],
                        method=header["method"],ad_type="SP")
            if not _filters(s.q,item):
                continue
        item["over_target"]=_over(item,goals)
        if day:
            state=states.get(day,"missing") if day in eligible else "missing"
            item.update(day=day,status="ready" if metrics else state)
        if accepted(s.q,item):
            output.append(item)
    if mode=="daily":
        output.sort(key=lambda r:r["day"],reverse=True)
    else:
        output=sorted_rows(s.q,output)
    note=s.span(eligible & set(states))
    if s.q.get("quick")=="over_target":
        note=(note or "")+"仅比较目标一致的商品。未设目标或目标不同的共享组不参与。"
    if any(r["shared"] for r in output):
        note=(note or "")+"共享广告组按整组显示，不分摊给单款。"
    if not output and len(eligible & set(states))==len(s.dates):
        note="所查日期没有匹配的客户搜索词，可查看来源组当日操作。"
    return result(s,output,note=note,export=("campaign_id","group_id","term","day") if mode=="daily"
                  else ("campaign_id","group_id","term"))


def hot_terms(db,ctx,access,asin):
    """Only exclusive groups may contribute ASIN-level term numbers."""
    if not access.permits_product(child=asin):
        raise HTTPException(403,"无权读取该商品。")
    end=ctx["closed_through"]
    span=days(max(end-timedelta(days=6),ctx["first"]),end)
    s=Session(db,ctx,access,{"child_asin":asin},calendar=span)
    links={k:v for k,v in s.links.items() if v.members=={asin}}
    data,states=words(s,links)
    grouped=defaultdict(list)
    for d,c,g,term,match,text,metrics in data:
        grouped[term.strip().casefold()].append(metrics)
    output=[]
    for term,entries in grouped.items():
        item=total(entries)
        output.append(dict(term=term,orders=item["orders"],spend=item["spend"],acos=item["acos"],
                           coverage_days=len(states),window=7))
    return sorted(output,key=lambda i:(i["orders"] is None,-(i["orders"] or 0),i["term"]))


def bid_keywords(db,ctx,access):
    """Background job input. Read verified active keywords from this publication only."""
    day=ctx["last"]
    s=Session(db,ctx,access,{},calendar=[day])
    cfg=Configuration(s,day,{c for d,c,g in s.links},targets=True,templates=False)
    output=set()
    for key,targets in cfg.objects.items():
        if key not in cfg.permitted or key[0] not in cfg.wide:
            continue
        if any(_state(row)!="ENABLED" for row in (cfg.groups.get(key,{}),cfg.campaigns.get(key[0],{}))):
            continue
        for ep,raw in targets:
            if ep!=51 or _state(raw)!="ENABLED":
                continue
            term=raw.get("keyword_text")
            if term and s.clean(term)==term and not re.fullmatch(r"[Bb]0[A-Za-z0-9]{8}",term.strip()):
                output.add(term.strip().casefold())
    return sorted(output)


def _target_stats(s,dates,cid,gid):
    from v6_sp_group_references import _identity as checked, _select, _metric, _ROWS, _ROLES
    from lx_contract import strict_loads
    q=Scope(s.dates[0],s.dates[-1],s.profile,cid,gid,s.scope[0],s.ctx["release_id"],s.window)
    picked=_select(s.db,s.ctx,q,sorted(dates),{d:{} for d in dates})
    refs={bid:v for entries in picked.values() for bid,v in entries.items() if v[0] in ("keyword","target")}
    entries=defaultdict(list)
    unique=set()
    if refs:
        for bid,page,n,raw in s.db.execute(_ROWS,(list(refs),s.profile,cid,gid)):
            role,source,pages=refs[bid]
            require(1<=n<=pages[page],"invalid_target_position")
            wire=strict_loads(raw)
            obj=checked(wire,s.ctx["sid"],q,source.day,_ROLES[role])
            key=role,str(obj)
            require((source.day,key) not in unique,"ambiguous_target")
            unique.add((source.day,key))
            line={k:_metric(wire.get(f),k) for k,f in zip(_FIELDS,_columns(s.window),strict=True)}
            entries[key].append(values(line))
    return entries,len(refs)==len(dates)*2


def _text(s,raw,kind):
    from v6_focus_settings import _expression
    if kind=="keyword":
        return s.clean(raw.get("keyword_text"))
    try:
        phrase=_expression(raw.get("expression"),[s.profile])
    except (ValueError,KeyError,TypeError):
        return None
    if not phrase:
        return None
    parts=[]
    for part in phrase.split(" · "):
        code,_,value=part.partition(" = ")
        label=MATCH.get(code,"商品定向")
        parts.append(label+(" "+value if value else ""))
    return s.clean(" · ".join(parts))


def targetings(s,cid,gid):
    from w4_keywords import bids
    from v6_metrics import decimal
    eligible=s.group(cid,gid)
    end=max(eligible)
    cfg=Configuration(s,end,{cid},targets=True,templates=False)
    if (cid,gid) not in cfg.permitted:
        return result(s,[],note="所选日期缺少完整的组内投放快照。")
    facts,complete=_target_stats(s,eligible,cid,gid)
    items=[]
    for ep,raw in cfg.objects[cid,gid]:
        kind="keyword" if ep==51 else "target"
        text=_text(s,raw,kind)
        key=str(raw.get("keyword_id" if ep==51 else "target_id"))
        match=str(raw.get("match_type" if ep==51 else "expression_type","")).lower()
        if s.q.get("status","ALL") not in ("ALL","",_state(raw)) or not contains(s.q,text):
            continue
        keyword=ep==51 and text is not None and not re.fullmatch(r"[Bb]0[A-Za-z0-9]{8}",text.strip())
        row=dict(text=text,kind="关键词" if ep==51 else "自动投放" if match=="auto" else "商品定向",
                 match_type=MATCH.get(match),status=_state(raw),keyword=keyword,
                 bid=decimal(raw.get("bid"),"bid",optional=True),**total(facts.get((kind,key),[])))
        if accepted(s.q,row):
            items.append(row)
    found=[v["text"] for v in items if v["keyword"]]
    cached=bids(s.db,s.scope[0],found) if found else {}
    for row in items:
        suggestion=cached.get(row["text"].strip().casefold(),{}) if row.pop("keyword") else {}
        row.update(suggested_bid=suggestion.get("cpc"),aba=suggestion.get("aba"),
                   weekly=suggestion.get("weekly"),difficulty=suggestion.get("difficulty"),
                   observed_at=suggestion.get("observed_at"),bid_status=suggestion.get("status"),
                   stale=suggestion.get("stale"))
    note=s.span(eligible) or ""
    if not complete or not cfg.complete:
        note+="部分投放报表或配置不全，仅列已核实数据。"
    if any(r.get("stale") for r in items):
        note+="部分西柚建议竞价已超过四小时，请以最近一次观测为准。"
    if any(r.get("bid_status")=="failed" for r in items):
        note+="部分建议价查询失败。"
    return result(s,sorted_rows(s.q,items),snapshot_date=end,note=note or None)


def _additions(s,cid,gid,eligible,wide,objects):
    """Link exact operations only. The snapshot's creation and update dates
    alone say nothing about the time the object became effective."""
    from itertools import groupby
    import v6_native_operations as operations
    by_id=defaultdict(list)
    for (_,include),run in groupby(enumerate(sorted(eligible)),lambda pair:(
            pair[1].toordinal()-pair[0],pair[1] in wide)):
        span=[d for _,d in run]
        try:
            report=operations.read(s.db,s.ctx,s.scope,span[0],span[-1],cid,gid,
                                   campaign_access=include,withheld_days=[])
        except InvalidEvidence:
            continue
        for event in report["operations"]["items"] if report else ():
            level="group" if event.get("group_id") else "campaign"
            key=(level,event["object_id"])
            if (key not in objects or event["object_type"] not in ("negative_keyword","negative_target")
                    or not (event.get("source_change")=="create"
                            or "STATE_TOGGLE" in event.get("action_types",[]))):
                continue
            by_id[key].append(event)
    for key,events in by_id.items():
        item=objects[key]
        events=sorted((e for e in events if e["occurred_at"]<=item["observed_at"]),
                      key=lambda e:e["occurred_at"])
        creates=[e for e in events if e.get("source_change")=="create"]
        if len(creates)==1:
            item["source"]=creates[0]["source"]
        if events and any(f["label"]=="状态" and str(f["after"]).upper()=="ENABLED" and
                          str(f["before"]).upper()!="ENABLED" for f in events[-1]["fields"]):
            item["effective_at"]=events[-1]["occurred_at"]


def negatives(s,cid,gid):
    from v6_focus_negative_days import _calendar
    from v6_ad_archive import _negative_query
    eligible=s.group(cid,gid)
    day=max(eligible)
    wide=(day,cid) not in s.blocked
    q=Scope(day,day,s.profile,cid,gid,s.scope[0],s.ctx["release_id"],s.window)
    refs=list(_calendar(s.db,s.ctx,q,[day])[day].values())
    query,args=_negative_query(s.ctx,q,refs,wide,"")
    accepted_rows={r.batch_id:r for r in refs if r.state=="captured"}
    objects={}
    items=[]
    if query:
        sql=query+""" SELECT r.level,r.batch_id,r.object_id,r.observed_at,r.text,r.match_type,
                     r.negative_type,o.raw_payload->>'creation_date'
                     FROM result r LEFT JOIN v6.ods_record o
                       ON (r.batch_id,r.page_no,r.row_no)=(o.batch_id,o.page_no,o.row_no)
                     WHERE lower(r.state)='enabled' ORDER BY r.level,r.object_id"""
        for level,bid,obj,seen,text,match,kind,stamp in s.db.execute(sql,args):
            require((level=="group" or wide and level=="campaign") and bid in accepted_rows and
                    _negative_page_allowed(q,accepted_rows[bid],seen),"unapproved_negative")
            text=s.clean(text)
            if not contains(s.q,text):
                continue
            created=None
            if stamp and re.fullmatch("[0-9]{13}",stamp):
                stamp=datetime.fromtimestamp(int(stamp)/1000,tz=timezone.utc)
                if stamp<=seen:
                    created=stamp.astimezone(PT)
            target=kind in ("negativeAsin","target")
            items.append(dict(text=text,kind="否定商品" if target else "否定关键词",
                              match_type="否定商品" if target else MATCH.get(str(match).replace("_","").lower()),
                              level="广告组级" if level=="group" else "活动级",
                              source="领星否定清册",effective_at=None,created_at=created,observed_at=seen))
            objects[level,str(obj)]=items[-1]
    if objects:
        _additions(s,cid,gid,eligible,s.keyed(cid,gid,wide=True),objects)
    note="清册以当日生效状态为准，生效时刻仅采信明确启用日志。"
    if not wide:
        note+="活动级可见范围不完整，仅显示广告组级。"
    if not all(r.state in OK for r in refs):
        note+="当日清册不全，缺项不代表没有否定词。"
    return result(s,items,note=note,snapshot_date=day)
