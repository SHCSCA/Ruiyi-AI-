"""Approved, role-filtered search terms, target facts and effective negatives."""
from collections import defaultdict
from datetime import timedelta
import re
from fastapi import HTTPException
from w4_ads_common import MATCH, accepted, contains, invalid, result, sorted_rows, total
from w4_ads_scope import Session, DAILY, amounts, params, pinned
from w4_ads_settings import Configuration, _filters, _over, targets_for
from w4_filters import days
from w8_ads import attach,targeting_ranks
import w9_ads_read as channels
from w12_term_scope import MASKED


def words(s,links):
    if not links:
        return [],{}
    args=params(s)
    clause=""
    cids={k[1] for k in links}
    gids={k[2] for k in links}
    if len(cids)==1:
        args["cid"]=next(iter(cids))
        clause+=" AND a.campaign_id=%(cid)s"
    if len(gids)==1:
        args["gid"]=next(iter(gids))
        clause+=" AND a.group_id=%(gid)s"
    if s.q.get("term"):
        if s.q.get("mode") in ("compare","compare_daily"):
            args["term"]=s.q["term"].strip().lower()
            clause+=" AND lower(btrim(a.term))=%(term)s"
        else:
            args["term"]=s.q["term"]
            clause+=" AND md5(a.term)=md5(%(term)s) AND a.term=%(term)s"
        args["masked"]=s.q["term"]==MASKED
        clause+=" AND (a.target_kind='masked_product')=%(masked)s"
    query=pinned("dm_search_term_daily",
                 "a.campaign_id,a.group_id,a.term,a.match_type,a.target_label,"+DAILY,clause)
    items=[]
    for d,c,g,word,match,target,*metrics in s.db.execute(query,args):
        if (d,c,g) in links and word and s.clean(word)==word:
            items.append((d,c,g,word,match,target,amounts(*metrics)))
    states={k:"no_record" if v=="ready" else v for k,v in s.states.items() if v!="missing"}
    return items,states


def terms(s,cid,gid):
    mode=s.q.get("mode","group")
    if mode=="compare_daily":
        mode="daily"
    phrase=s.q.get("term")
    if mode in ("daily","compare") and not phrase:
        invalid()
    if phrase and (not phrase.strip() or s.clean(phrase)!=phrase):
        invalid()
    if phrase==MASKED and mode=="compare":
        invalid()
    if mode=="daily":
        from w12_term_calendar import classify, proofs
        s.validate_group(cid,gid)
        if not s.selected or s.q.get("ad_type","ALL") not in ("SP","ALL"):
            raise HTTPException(403,"无法核实该广告组的搜索词归属。")
        evidence=proofs(s,cid,gid)
        if getattr(s,"term_proof_bound",False):
            # A dated directory can reveal an out-of-scope sibling. The real
            # term row still needs the complete, current membership to be visible.
            owners=evidence[1]
            s.links={k:v for k,v in s.links.items() if k[1:]==(cid,gid)
                     and k[0] in owners and v.members<=owners[k[0]]}
        eligible=s.keyed(cid,gid)
    else:
        eligible=s.group(cid,gid)
    links={k:v for k,v in s.links.items() if mode=="compare" or k[1:]==(cid,gid)}
    rows,states=words(s,links)
    grouped=defaultdict(list)
    matched=set()
    asins=defaultdict(set)
    matches=defaultdict(set)
    texts=defaultdict(set)
    excluded=set()
    for day,campaign,group,word,match,text,metrics in rows:
        if mode=="daily" and (day not in eligible or (campaign,group)!=(cid,gid)):
            continue
        if s.q.get("mode") in ("compare","compare_daily") and phrase and word.strip().lower()==phrase.strip().lower():
            word=phrase
        if phrase and phrase!=word:
            continue
        if (not contains(s.q,word)
                or s.q.get("match_type","ALL") not in ("ALL","",match,(match or "").upper())):
            excluded.add(day)
            continue
        key=(campaign,group,word,day if mode=="daily" else None)
        grouped[key].append(metrics)
        asins[key].update(links[day,campaign,group].members)
        matches[key].add(MATCH.get((match or "").lower(),"商品定向"))
        texts[key].add(s.clean(text))
        if (campaign,group)==(cid,gid):
            matched.add(word)
    calendar=None
    if mode=="daily":
        calendar,classification=classify(s,cid,gid,phrase,grouped,asins,evidence)
    output=[]
    goals=targets_for(s)
    filtered=any(s.q.get(k) not in (None,"","ALL") for k in ("method","status","budget_tool"))
    cfg=(Configuration(s,s.dates[-1],{c for d,c,g in links},targets=True)
         if filtered or s.q.get("quick")=="paused_timing" else None)
    current=channels.metadata(s)[0] if cfg else {}
    for key,metrics in grouped.items():
        campaign,group,word,day=key
        if mode=="compare" and word not in matched:
            continue
        item=dict(term=word,group_id=group,campaign_id=campaign,shared=len(asins[key])>1,
                  asins=sorted(asins[key]),match_type=" · ".join(sorted(matches[key])) or None,
                  target=next(iter(texts[key])) if len(texts[key])==1 else "多个投放对象" if texts[key] else None,
                  **total(metrics))
        if word==MASKED:
            item.update(masked_product=True,match_type="商品定向",target="按广告组汇总")
        if cfg:
            header=channels.apply_header(cfg.header(campaign),current.get(campaign))
            item.update(status=header["status"],budget_tool=header["budget_tool"],
                        method=header["method"],ad_type="SP")
            if not _filters(s.q,item):
                continue
        item["over_target"]=_over(item,goals)
        if not accepted(s.q,item):
            continue
        if day:
            item.update(classification[day])
            if item["status"]!="active":
                if day in excluded or not contains(s.q,word):
                    continue
                item.update(match_type=None,target=None)
        output.append(item)
    if mode=="daily":
        counts=calendar["counts"]
        for k in counts:
            counts[k]=sum(row["status"]==k for row in output)
        if s.q.get("day_status","all")!="all":
            output=[r for r in output if r["status"]==s.q["day_status"]]
        output.sort(key=lambda r:r["day"],reverse=s.q.get("order","desc")=="desc")
    else:
        output=sorted_rows(s.q,output)
    note=None if mode=="daily" else s.span(eligible & set(states))
    if s.q.get("quick")=="over_target":
        note=(note or "")+"仅比较目标一致的商品。未设目标或目标不同的共享组不参与。"
    if any(r["shared"] for r in output):
        note=(note or "")+"共享广告组按整组显示，不分摊给单款。"
    if any(r.get("masked_product") for r in output):
        note=(note or "")+"商品编号已隐藏的行只汇总领星返回的商品定向明细，不能用于关键词监控。"
    if mode!="daily" and not output and len(eligible & set(states))==len(s.dates):
        note="所查日期没有匹配的客户搜索词，可查看来源组当日操作。"
    if "export" not in s.q:
        attach(s,output)
    extra=dict(calendar=calendar,first_seen_day=calendar["first_seen_day"]) if calendar else {}
    return result(s,output,note=note,**extra,
                  export=("campaign_id","group_id","term","day","status_label","first_seen_day","intraday") if mode=="daily"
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
        if term!=MASKED:
            grouped[term.strip().casefold()].append(metrics)
    output=[]
    for term,entries in grouped.items():
        item=total(entries)
        output.append(dict(term=term,orders=item["orders"],spend=item["spend"],acos=item["acos"],
                           coverage_days=len(states),window=7))
    return sorted(output,key=lambda i:(i["orders"] is None,-(i["orders"] or 0),i["term"]))



def bid_keywords(db,ctx,access):
    # Called by the scheduled refresh only. Pin the approved ad day before extracting words.
    sql="""SELECT DISTINCT a.label FROM w5.publish_manifest m
        JOIN w5.publish_day p USING(store_id,sid,marketplace,release_id)
        JOIN w5.ad_target_day a USING(store_id,sid,marketplace,pacific_date,batch_id)
        JOIN w5.dm_ad_group_daily g USING(store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id)
        JOIN w5.dm_campaign_daily c USING(store_id,sid,marketplace,pacific_date,batch_id,campaign_id)
        WHERE m.store_id=%s AND m.sid=%s AND m.head AND p.domain='ads' AND p.pacific_date=m.last_day
          AND a.target_kind='keyword' AND a.configured AND a.state='ENABLED'
          AND c.state='ENABLED' AND g.state='ENABLED' AND a.label IS NOT NULL"""
    with db.transaction(force_rollback=True):
        db.execute("SET LOCAL ROLE ruiyi_web_reader")
        db.execute("""SELECT set_config('w5.store',%s,true),set_config('w5.all_parents','0',true),
                      set_config('w5.parents',%s,true)""",(ctx["store_id"],",".join(sorted(access.parents))))
        return sorted({r[0].strip().casefold() for r in db.execute(sql,(ctx["store_id"],ctx["sid"]))
                       if r[0].strip() and not re.fullmatch(r"[Bb]0[A-Za-z0-9]{8}",r[0].strip())})


def _target_stats(s,dates,cid,gid):
    query=pinned("ad_target_day","a.target_kind,a.target_id,"+DAILY,
                 "AND a.campaign_id=%(cid)s AND a.group_id=%(gid)s")
    rows=defaultdict(list)
    for d,kind,obj,*fields in s.db.execute(query,dict(params(s),cid=cid,gid=gid)):
        if d in dates:
            rows[kind,obj].append(amounts(*fields))
    return rows, all(len(v)==len(dates) for v in rows.values())


def _text(s,raw,kind):
    return s.clean(raw.get("projected_label",raw.get("keyword_text")))


def _state(raw):
    return str(raw.get("state") or "").upper() or None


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
    ranks=targeting_ranks(s,cid,gid,found)
    for row in items:
        row["rank"]=ranks.get(row["text"]) if row["keyword"] else None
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



def negatives(s,cid,gid):
    approved=s.group(cid,gid)
    day=max(approved)
    args=dict(params(s),cid=cid,gid=gid,first=day,last=day)
    query=pinned("ad_negative_day","""a.origin_level,a.label,a.match_type,a.kind,a.source,
                    a.effective_at,a.created_at,a.observed_at""",
                 "AND a.campaign_id=%(cid)s AND a.group_id=%(gid)s")
    items=[]
    wide=(day,cid) not in s.blocked
    for _,level,keyword,match,kind,source,effective,created,seen in s.db.execute(query,args):
        if level=="campaign" and not wide:
            continue
        text=s.clean(keyword)
        if not contains(s.q,text):
            continue
        items.append(dict(text=text,kind=kind,match_type=match,level="广告组级" if level=="group" else "活动级",
                          source=source,effective_at=effective,created_at=created,observed_at=seen))
    note="清册以当日生效状态为准，生效时刻仅采信明确启用日志。"
    if not wide:
        note+="活动级可见范围不完整，仅显示广告组级。"
    if not s.negatives.get((day,cid,gid)):
        note+="当日清册不全，缺项不代表没有否定词。"
    items.sort(key=lambda x:(x["level"],x["kind"],x["text"] or ""))
    return result(s,items,note=note,snapshot_date=day)
