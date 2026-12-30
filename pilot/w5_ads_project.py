"""Offline SP publication. Only immutable, scoped facts cross the W5 boundary."""
from collections import defaultdict
from datetime import date,timedelta
from decimal import Decimal
import json
from psycopg import sql

from lx_collect_routes import PATHS
from v6_ad_routes import PLACEMENT, repeated_selection, select_batches, Scope
from v6_data_routes import public
import v6_focus as focus
from v6_group_sources import _verified
from v6_lingxing_pg import bound
from v6_metrics import PT, bounds
from v6_release import require, days
from v6_store import canonical,digest
from w4_ads_common import total,values
import w5_ads_offline as legacy
import w12_term_proof as term_proof

WINDOWS=(1,7,14,30)
COLUMNS={
    "dm_campaign_daily":"campaign_id asins name state method budget template base_budget template_fields "
                        "modifiers placement_complete impressions clicks spend orders sales",
    "dm_ad_group_daily":"campaign_id group_id asins active_asins campaign_parents name state default_bid term_state "
                        "config_complete negative_complete impressions clicks spend orders sales",
    "dm_search_term_daily":"campaign_id group_id term target_id match_type target_label target_kind ordinal "
                           "impressions clicks spend orders sales",
    "dm_placement_daily":"campaign_id placement modifier impressions clicks spend orders sales",
    "ad_group_hour":"campaign_id group_id hour_label impressions clicks spend orders sales",
    "ad_negative_day":"campaign_id group_id origin_level object_id label match_type kind source effective_at created_at observed_at",
    "ad_target_day":"campaign_id group_id target_id target_kind label match_type state bid configured "
                    "impressions clicks spend orders sales",
    "dwd_ad_config_change_log":"campaign_id group_id entity_type entity_id changed_at_utc until_utc event_key "
        "observation_type change_source slot_complete kind action source_label object_label before_value after_value raw_log_count",
    "ad_day_seal":"group_count log_complete expected_slots proof_count",
}
_BASE="store_id sid marketplace pacific_date batch_id data_version parents "


def fingerprints(db,ctx):
    """A recheck changes just its original business days. Never use today's head for every day."""
    first,last,cutoff=ctx["first"],ctx["last"],ctx["published"]
    parts=defaultdict(list)
    scope=bound(db)
    _verified(ctx)
    require(scope[:2]==(ctx["store_id"],ctx["sid"]),"invalid_ads_binding")
    endpoints=[PATHS[i] for i in (1,4,6,7,8,10,27,48,49,50,51,52,53)]
    reports=db.execute("""
       SELECT first_day,last_day,batch_id,state,endpoint,(received_at AT TIME ZONE 'America/Los_Angeles')::date
         FROM v6.sys_batch WHERE store_id=%s AND sid=%s AND endpoint=ANY(%s::text[])
          AND first_day<=%s AND last_day>=%s AND received_at<=%s AND verified_at<=%s
    """,(*scope[:2],endpoints,last,first,cutoff,cutoff))
    for start,end,bid,state,ep,at in reports:
        if ep==PATHS[10] and state=="captured":
            parts[start].append("query-visibility/v3")
        if ep in [PATHS[i] for i in (48,49,50,51,52,53)]:
            parts[at].append("settings:"+bid+":"+state)
        for day in days(max(start,first),min(end,last)):
            parts[day].append("source:"+bid+":"+state)
    args=dict(store=scope[0],sid=scope[1],profile=scope[2],cut=cutoff,lo=first,hi=last)
    for day,tag in db.execute("""
        SELECT report_day,'secondary:'||capture_id FROM lx_source.product_day_batch
         WHERE store_id=%(store)s AND sid=%(sid)s AND profile_id=%(profile)s AND sealed_at<=%(cut)s
        UNION ALL SELECT report_day,'binding:'||run_id::text FROM lx_source.timing_run
         WHERE store_id=%(store)s AND sid=%(sid)s AND profile_id=%(profile)s AND finished_at<=%(cut)s
        UNION ALL SELECT report_day,'supplement:'||capture_id FROM lx_source.mcp_timing_supplement
         WHERE store_id=%(store)s AND sid=%(sid)s AND profile_id=%(profile)s AND verified_at<=%(cut)s
        UNION ALL SELECT (received_at AT TIME ZONE 'America/Los_Angeles')::date,'negative:'||batch_id
         FROM v6.negative_coverage WHERE store_id=%(store)s AND sid=%(sid)s AND profile_id=%(profile)s
         AND verified_at<=%(cut)s
        UNION ALL SELECT report_date,'slot:'||task_key::text||':'||last_batch FROM v6.sys_capture_checkpoint
         WHERE store_id=%(store)s AND phase='intraday' AND status='captured'
           AND completed_at<=%(cut)s AND report_date BETWEEN %(lo)s AND %(hi)s AND last_batch IS NOT NULL
    """,args):
        if day and tag:
            parts[day].append(tag)
    from w12_hours import fingerprints as hour_proofs
    for day,token in hour_proofs(db,ctx):
        require(first<=day<=last,"invalid_hour_proof_date")
        parts[day].append(token)
    from w9_catalog import latest
    catalog=ctx["ad_catalog_id"]=latest(db,ctx)
    # Bootstrap dated term evidence even with an unchanged catalog. Historical
    # ad day hashes and their existing financial projections remain reusable.
    parts[last].append(term_proof.VERSION)
    if catalog:
        parts[last].append("verified-catalog:"+catalog)
    # Active-day ads depend on the signed member set (the caller includes
    # its digest), not on an unrelated re-observation of today's sales.
    # The daily close continues to bind the exact final product batch.
    return {day:digest(canonical(["w5-sp/1",str(day),scope,"pilot-intraday-v1" if day==last else ctx["batches"][day],day==last,
                                  sorted(parts[day])])) for day in days(first,last)}


class Writer:
    def __init__(self,db,ctx):
        self.db,self.ctx=db,ctx
        self.queue=defaultdict(list)
        self.counts=defaultdict(int)
        self.parent={c:p for p in focus.PARENTS for c in focus.members(p)}
        self.scope=bound(db)
        self.days=ctx["ad_days"]
        require(set(self.parent)==focus.CHILDREN and self.scope[:2]==(ctx["store_id"],ctx["sid"]),
                "invalid_ads_scope")

    def parents(self,asins):
        return sorted({self.parent[a] for a in asins})

    def add(self,table,day,parents,*row):
        require(bool(parents) and set(parents)<=focus.PARENTS,"unverified_projection_parents")
        common=(*self.scope[:2],"US",day,self.days[day],self.ctx["publish_id"],sorted(parents))
        self.queue[table].append((*common,*row))
        self.counts[table]+=1

    def flush(self):
        for table,rows in self.queue.items():
            if not rows:
                continue
            keys=(_BASE+COLUMNS[table]).split()
            stmt=sql.SQL("COPY w5.{} ({}) FROM STDIN").format(sql.Identifier(table),
                sql.SQL(",").join(map(sql.Identifier,keys)))
            with self.db.cursor().copy(stmt) as pipe:
                for row in rows:
                    require(len(row)==len(keys),"ads_projection_width")
                    pipe.write_row(row)
        self.queue.clear()


def _measures(index,key):
    group=[index[w].get(key,{}) for w in WINDOWS]
    return (group[0].get("impressions"),group[0].get("clicks"),group[0].get("spend"),
            [int(r["orders"]) if r.get("orders") is not None else None for r in group],[r.get("sales") for r in group])


def _placements(writer,base,configs,allowed):
    import w5_ads_placement_proof as proof
    from types import SimpleNamespace
    from w4_ads_detail import PLACEMENTS
    if not allowed:
        return set()
    first,last=min(k[0] for k in allowed),max(k[0] for k in allowed)
    refs=select_batches(writer.db,writer.ctx,first,last,base.profile,[PLACEMENT])
    good=set()
    index=defaultdict(dict)
    for cid in sorted({k[1] for k in allowed}):
        picks=[r for r in refs.values() if (r.day,cid) in allowed]
        if not picks:
            continue
        for w in WINDOWS:
            q=SimpleNamespace(start=first,end=last,profile_id=base.profile,campaign_id=cid,window=w)
            for day,row in proof._many(writer.db,writer.ctx,base.scope,q,picks).items():
                if row["status"] in ("ready","intraday","empty","no_record"):
                    good.add((day,cid))
                    for item in row["items"]:
                        index[w][day,cid,item["placement"]]=values(item["values"])
    for key in index[7]:
        day,cid,raw=key
        code=PLACEMENTS.get(raw,("other",""))[0]
        modifier=configs[day].modifiers.get(cid,{}).get(code)
        writer.add("dm_placement_daily",day,allowed[day,cid],cid,raw,modifier,*_measures(index,key))
    return good


def _campaigns(writer,base,sessions,configs,wide):
    placement=_placements(writer,base,configs,wide)
    groups=defaultdict(list)
    for day,cid,gid in base.links:
        groups[day,cid].append(gid)
    for (day,cid),parents in wide.items():
        cfg=configs[day]
        head=cfg.header(cid)
        members=sorted({a for gid in groups[day,cid] for a in base.links[day,cid,gid].members})
        k=day,cid
        facts={w:{k:total(s.links[day,cid,gid].facts for gid in groups[k])} for w,s in sessions.items()}
        writer.add("dm_campaign_daily",day,parents,cid,members,head["name"],head["status"],
            head["method"],head["daily_budget"],head["template"],head["base_budget"],
            canonical(public(cfg.templates.get(cid,{}).get("template_fields",{}))),
            canonical(public(cfg.modifiers.get(cid,{}))),k in placement,*_measures(facts,k))


def _terms(writer,base,sessions):
    index=defaultdict(dict)
    for w,s in sessions.items():
        records,states=legacy.words(s,s.links)
        if w==7:
            status=states
        for n,record in enumerate(records):
            d,c,g,term,match,label,kind,target,facts=record
            key=(d,c,g,term,match,label,kind,target)
            require(key not in index[w],"duplicated_ad_search_fact")
            index[w][key]=facts
    totals=defaultdict(list)
    for key in index[7]:
        d,c,g,term,match,label,kind,target=key
        group=d,c,g
        totals[group].append(index[7][key])
        writer.add("dm_search_term_daily",d,writer.parents(base.links[group].members),
                   c,g,term,target,match or "",base.clean(label),kind,len(totals[group]),*_measures(index,key))
    from w12_term_calendar import coverage
    return coverage(base.links,status,totals)


def _settings(writer,base):
    configs={}
    wide={}
    cids=defaultdict(set)
    for day,cid,gid in base.links:
        cids[day].add(cid)
    for day,cs in sorted(cids.items()):
        cfg=legacy.Configuration(base,day,cs,targets=True)
        configs[day]=cfg
        for c in cs:
            if (day,c) in base.blocked:
                continue
            members={a for (d,cid,g),l in base.links.items() if (d,cid)==(day,c) for a in l.members}
            # Include paused siblings too. Incomplete ownership blocks the campaign scope.
            siblings={a for (cid,g),children in cfg.members.items() if cid==c for a in children}
            if siblings and not siblings<=base.allowed:
                continue
            wide[day,c]=writer.parents(members|siblings)
    return configs,wide


def project(db,ctx):
    """New day bonds only. The enclosing owner transaction flips the manifest last."""
    from w5_ads_objects import targets,negatives,hours
    from w5_ads_events import operations,observations
    from w9_catalog import pin
    if ctx.get("ad_catalog_id"):
        pin(db,ctx["store_id"],ctx["sid"],ctx["publish_id"],ctx["ad_catalog_id"])
    writer=Writer(db,ctx)
    existing=dict(db.execute("""
        SELECT pacific_date,batch_id FROM w5.ad_day_seal
        WHERE store_id=%s AND sid=%s AND marketplace='US' AND batch_id=ANY(%s::text[])
    """,(*writer.scope[:2],list(writer.days.values()))))
    pending=sorted(d for d,k in writer.days.items() if existing.get(d)!=k)
    if not pending:
        return dict(term_proof=term_proof.project(db,ctx,writer.scope[2]))
    with repeated_selection(db,ctx):
        sessions={w:legacy.Session(db,ctx,writer.scope[2],pending,w) for w in WINDOWS}
        base=sessions[7]
        require(all(s.links.keys()==base.links.keys() for s in sessions.values()),"inconsistent_profile")
        configs,wide=_settings(writer,base)
        _campaigns(writer,base,sessions,configs,wide)
        states=_terms(writer,base,sessions)
        targets(writer,base,configs)
        hours(writer,base)
        proofs=operations(writer,base,wide,pending)
        coverage=negatives(writer,base,wide,proofs)
        observations(writer,base,wide,configs)
        facts={w:{k:l.facts for k,l in session.links.items()} for w,session in sessions.items()}
        for (d,c,g),link in base.links.items():
            cfg=configs[d]
            raw=cfg.groups.get((c,g),{}) if (c,g) in cfg.permitted else {}
            writer.add("dm_ad_group_daily",d,writer.parents(link.members),c,g,sorted(link.members),
                sorted(link.selected),wide.get((d,c)),base.clean(raw.get("name")),legacy._state(raw),
                legacy.decimal(raw.get("default_bid"),"bid",optional=True),
                states.get((d,c,g),"missing"),cfg.complete and (c,g) in cfg.permitted,
                coverage.get((d,c,g),False),*_measures(facts,(d,c,g)))
        for day in pending:
            lo,hi=bounds(day)
            expected=min((hi-lo)//timedelta(hours=1),(ctx["published"]-lo)//timedelta(hours=1)+1)
            count=sum(1 for k in base.links if k[0]==day)
            writer.add("ad_day_seal",day,focus.PARENTS,count,day in proofs.complete,expected,
                       proofs.counts[day])
        writer.flush()
        evidence=term_proof.project(db,ctx,writer.scope[2])
    return dict(writer.counts,term_proof=evidence)
