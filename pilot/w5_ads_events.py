"""Offline-only W2 source replay and intra-day configuration history."""
from collections import defaultdict, Counter
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace

from lx_collect_routes import PATHS
import v6_native_bid_evidence as bids
import v6_native_operations as ops
import v6_campaign_budget_observations as obs
from v6_metrics import PT,bounds
from v6_release import require
from v6_store import canonical,digest,scope_of
from w4_ads_common import ID
from w4_ads_detail import _project
from w5_ads_offline import _same,_modifiers,_state

HOUR=timedelta(hours=1)
UTC=timezone.utc
LOG="dwd_ad_config_change_log"
ORIGINS={"TimingTactics":"timing_tactics","WebPage":"manual","RuleEngine":"auto_rule"}


class Proof:
    def __init__(self):
        self.complete=set()
        self.counts=Counter()
        self.negative=defaultdict(list)

    def origin(self,d,c,g,obj,seen):
        candidates=[e for e in self.negative[d,c,g,str(obj)] if e["occurred_at"]<=seen]
        enabled=[e for e in candidates if any(f["label"]=="状态" and str(f["after"]).upper()=="ENABLED"
                 and str(f["before"]).upper()!="ENABLED" for f in e.get("fields",[]))]
        created=[e["source"] for e in candidates if e.get("source_change")=="create"]
        return (created[0] if len(created)==1 else "领星否定清册",
                max((e["occurred_at"] for e in enabled),default=None))


_ARCHIVE="""
 WITH seals AS MATERIALIZED (
    SELECT DISTINCT ON (report_day) report_day,capture_id,row_count
      FROM lx_source.product_day_batch
     WHERE store_id=%(store)s AND sid=%(sid)s AND profile_id=%(profile)s
       AND report_day=ANY(%(days)s::date[]) AND status='checked'
       AND tool_id='ad_campaign_product_report' AND last_seen<=sealed_at
       AND sealed_at<=%(cutoff)s AND (first_seen AT TIME ZONE 'America/Los_Angeles')::date>report_day
     ORDER BY report_day,last_seen DESC,sealed_at DESC,capture_id DESC
 ), population AS MATERIALIZED (
    SELECT b.report_day,b.row_count,i.campaign_id,i.group_id,i.child_asin,i.ad_type,
           count(*) OVER(PARTITION BY b.capture_id) AS n
      FROM seals b JOIN lx_source.product_day_item i
       ON i.store_id=%(store)s AND i.capture_id=b.capture_id
 ), match AS (
    SELECT DISTINCT report_day,campaign_id FROM population
     WHERE ad_type='SP' AND child_asin=ANY(%(asins)s::text[]) AND n=row_count
 )
 SELECT DISTINCT p.report_day,p.campaign_id,p.group_id,p.child_asin
   FROM population p JOIN match USING(report_day,campaign_id)
  WHERE p.ad_type='SP'
"""


def _historic(writer,s,pending):
    # A sealed full account roster grants only same-day log inspection.
    # It cannot supply a single cent to the OpenAPI reporting tables.
    groups=defaultdict(set)
    campaigns=defaultdict(set)
    closed=[d for d in pending if d not in s.native and d<=s.ctx["closed_through"]]
    if not closed:
        return {},{}
    args=dict(store=s.scope[0],sid=s.scope[1],profile=s.scope[2],days=closed,cutoff=s.ctx["published"],
              asins=sorted(s.allowed))
    for d,c,g,asin in s.db.execute(_ARCHIVE,args):
        groups[d,c,g].add(asin)
        campaigns[d,c].add(asin)
    keys={k:writer.parents(v) for k,v in groups.items() if v and v<=s.allowed
          and ID.fullmatch(k[1] or "") and ID.fullmatch(k[2] or "")}
    wide={k:writer.parents(v) for k,v in campaigns.items() if v and v<=s.allowed and ID.fullmatch(k[1] or "")}
    return keys,wide


def operations(writer,s,wide,pending):
    out=Proof()
    groups,historic=_historic(writer,s,pending)
    groups.update({k:writer.parents(v.members) for k,v in s.links.items()})
    campaigns=historic|wide
    chart,chosen=ops._calendar(s.db,s.ctx,s.scope,min(pending),max(pending))
    out.complete={datetime.fromisoformat(item["day"]).date() for item in chart}
    selected=defaultdict(dict)
    for key,ref in chosen.items():
        if ref.day in pending:
            selected[ref.day][key]=ref
    by_group=defaultdict(set)
    for day,c,g in groups:
        by_group[c,g].add(day)
    seen=set()
    for (cid,gid),dates in sorted(by_group.items()):
        # One request for all approved days for this group. Never one per hour.
        relevant={k:ref for day in dates for k,ref in selected[day].items()}
        records={}
        observations={}
        for raw in ops._originals(s.db,s.scope,relevant,cid,gid,True):
            d,role,at,received,oid,page,row,key,wire,changes=raw
            if key in seen:
                continue
            event=ops._event(s.scope,cid,gid,True,raw)
            if not event:
                continue
            amount,details=event
            entry=details or amount
            if not entry:
                continue
            group=entry["group_id"] or ""
            allowed=groups.get((d,cid,group)) if group else campaigns.get((d,cid))
            if not allowed:
                continue
            seen.add(key)
            bids.observe(observations,raw,event)
            if entry["object_type"].startswith("negative"):
                out.negative[d,cid,group,oid].append(entry)
            records[key]=(entry,allowed,d,group,wire.get("function_name"))
        pairs=bids.candidates(observations)
        first={p["web_id"] for _,_,p in pairs}
        folded={p["history_id"] for _,_,p in pairs}
        for key,(entry,parents,d,group,origin) in records.items():
            if key in folded:
                continue
            item=_project(s,entry)
            writer.add(LOG,d,parents,cid,group,entry["object_type"],entry["object_id"],
                       item["at"],None,key,"operation",ORIGINS.get(origin,"unknown"),True,
                       item["kind"],item["action"],item["source"],item["object"],
                       item["before"],item["after"],2 if key in first else 1)
            out.counts[d]+=1
    return out


def _slots(s,d,candidates):
    start,end=bounds(d)
    paths=[PATHS[i] for i in range(48,53)]
    scopes=[digest(canonical(dict(scope_of(p,{"sid":s.scope[1]}),profile_id=s.profile))) for p in paths]
    args=dict(store=s.scope[0],sid=s.scope[1],day=d,paths=paths,scopes=scopes,
              lo=start,hi=end,cutoff=s.ctx["published"])
    grouped=defaultdict(lambda:defaultdict(list))
    for header in s.db.execute(obs._HEADERS,args):
        slot=header[0].astimezone(UTC).replace(minute=0,second=0,microsecond=0)
        grouped[slot][header[1]].append(header)
    picks={}
    for t,group in grouped.items():
        anchors=group[PATHS[50]]
        if len(anchors)!=1 or not anchors[0][-1]:
            continue
        anchor=anchors[0]
        for ep in range(48,53):
            matches=group[PATHS[ep]]
            if len(matches)==1 and matches[0][-1] and (matches[0][0],matches[0][9])==(anchor[0],anchor[9]):
                picks[matches[0][4]]=t,ep,matches[0][7]
    result=defaultdict(lambda:defaultdict(list))
    if picks:
        query=obs.settings_read(s.db,"""SELECT o.batch_id,o.raw_payload FROM v6.ods_record o
            WHERE o.batch_id=ANY(%s::text[]) AND o.raw_payload->>'campaign_id'=ANY(%s::text[])""")
        for bid,row in s.db.execute(query,(list(picks),sorted(candidates))):
            t,ep,seen=picks[bid]
            result[t,str(row["campaign_id"])][ep].append((seen,row))
    return result


def _change_row(writer,d,parents,c,g,etype,oid,at,end,obs_kind,kind,before,after,caption):
    key=digest(canonical([str(d),c,g,etype,oid,at.isoformat(),kind]))
    writer.add(LOG,d,parents,c,g,etype,oid,at,end,key,obs_kind,"snapshot",
               obs_kind!="gap",kind,caption,"配置观测",caption,
               str(before) if before is not None else None,str(after) if after is not None else None,0)


def _values(s,d,c,parts):
    # A matching #50 slot must prove all advertised siblings, including paused ones.
    required=parts[50]
    if len(parts[48])!=1 or not required or not all(
          v.get("asin") in s.allowed and _same(v,s.profile,s.scope[1]) for _,v in required):
        return
    group_ids={str(v.get("ad_group_id")) for _,v in required}
    when,raw=parts[48][0]
    if not _same(raw,s.profile,s.scope[1]):
        return
    budget=raw.get("daily_budget")
    if budget in (None,""):
        budget=raw.get("budget")
    yield ("","campaign",c,"budget","日预算"),when,budget
    yield ("","campaign",c,"state","活动状态"),when,_state(raw)
    for place,value in _modifiers(raw).items():
        yield ("","campaign",c,"placement_"+place,"广告位调整"),when,value
    for ep,name,field,rate in ((49,"ad_group","ad_group_id","default_bid"),
                               (51,"keyword","keyword_id","bid"),(52,"product_target","target_id","bid")):
        for at,row in parts[ep]:
            g=str(row.get("ad_group_id"))
            oid=str(row.get(field))
            if not (g in group_ids and (d,c,g) in s.links and ID.fullmatch(oid)
                    and _same(row,s.profile,s.scope[1])):
                continue
            yield (g,name,oid,"bid","竞价"),at,row.get(rate)
            yield (g,name,oid,"state","状态"),at,_state(row)


def observations(writer,s,wide,configs):
    last_templates={}
    for d,cfg in sorted(configs.items()):
        ids={c for day,c in wide if day==d}
        if not ids:
            continue
        data=_slots(s,d,ids)
        start,end=bounds(d)
        stop=min(end,s.ctx["published"])
        for c in sorted(ids):
            parents=wide[d,c]
            if c in cfg.templates and cfg.templates[c].get("name"):
                template=cfg.templates[c]
                name=s.clean(template["name"])
                at=template.get("observed_at")
                if isinstance(at,str):
                    at=datetime.fromisoformat(at)
                if isinstance(at,datetime) and start<=at<=stop and name:
                    prior=last_templates.get(c)
                    prior=prior[1] if prior and prior[0]==d-HOUR*24 else None
                    _change_row(writer,d,parents,c,"","campaign",c,at,None,
                                "binding","template",prior,name,"分时绑定")
                    last_templates[c]=(d,name)
            t=start
            prior={}
            while t<stop:
                current={}
                for key,at,value in _values(s,d,c,data[t,c]):
                    if value is None or value=="" or not t<=at<t+HOUR or at>stop:
                        continue
                    current[key]=(at,value)
                # Maintain [observed, next change) intervals on adjacent complete slots.
                # Budget observations are kept at each original observation for the 24h chart.
                for key,(since,old) in prior.items():
                    g,entity,oid,kind,label=key
                    next_obs=current.get(key)
                    if not next_obs or old!=next_obs[1] or kind=="budget":
                        # Validity is bounded by the last observed slot, not a future capture.
                        finish=next_obs[0] if next_obs else t
                        if finish>=since:
                            _change_row(writer,d,parents,c,g,entity,oid,since,finish,
                                        "snapshot",kind,None,old,label)
                    else:
                        current[key]=(since,old)
                if ("","campaign",c,"budget","日预算") not in current:
                    _change_row(writer,d,parents,c,"","campaign",c,t,min(stop,t+HOUR),
                                "gap","budget",None,None,"缺少同轮预算或商品依据")
                prior=current
                t+=HOUR
            for (g,entity,oid,kind,label),(at,value) in prior.items():
                _change_row(writer,d,parents,c,g,entity,oid,at,stop,"snapshot",kind,None,value,label)
