"""Eligibility of same-day #48–52 configuration and template observations."""
from collections import defaultdict

import v6_campaigns as campaigns
import v6_focus_settings as settings
from v6_focus_timing import directory_bindings
from v6_metrics import PT, decimal
from v6_settings_reuse import sql as materialized
from w4_ads_common import ID, STATE, accepted, contains, result, sorted_rows, total

_ROWS = """
    SELECT x.endpoint,o.raw_payload
      FROM unnest(%s::int[],%s::text[]) AS x(endpoint,bid)
      JOIN v6.ods_record o ON o.batch_id=x.bid
     WHERE o.batch_id=ANY(%s::text[]) AND o.raw_payload->>'campaign_id'=ANY(%s::text[])
     ORDER BY x.endpoint,o.page_no,o.row_no
"""


def _same(raw,profile,shop_id):
    return (str(raw.get("profile_id"))==profile and str(raw.get("profileId",profile))==profile
            and str(raw.get("sid",shop_id))==str(shop_id)
            and raw.get("currency_code") in (None,"USD")
            and str(raw.get("sponsored_type","sp")).lower()=="sp")


def _state(row):
    raw=str(row.get("state","")).upper()
    return raw if raw in STATE else None


def _modifiers(raw):
    from v6_group_observations import _PLACES
    from lx_contract import strict_loads
    bidding=raw.get("bidding")
    if isinstance(bidding,str):
        bidding=strict_loads(bidding)
    places={}
    if isinstance(bidding,dict):
        for change in bidding.get("adjustments") or ():
            code=_PLACES.get(change["predicate"])
            if code and code not in places:
                places[code]=decimal(change.get("percentage"),"percentage",optional=True)
    return places


class Configuration:
    def __init__(self,session,day,cids,*,targets=False,templates=True):
        self.session,self.day=session,day
        self.campaigns,self.groups={},{}
        self.modifiers={}
        self.members=defaultdict(set)
        self.objects=defaultdict(list)
        self.refs,self.templates={},{}
        self.wide,self.permitted=set(),set()
        self.complete=False
        candidates={cid for d,cid,gid in session.links if d==day and cid in cids}
        if not candidates:
            return
        options=campaigns.Options(profile_id=session.profile,ad_type="SP",start_date=day,end_date=day)
        endpoints={48,49,50,51,52} if targets else {48,49,50}
        db=session.db
        sources=campaigns.snapshots(db,session.ctx,options,observed_day=day,endpoint_ids=endpoints)
        for (_,ep,_),source in sources.items():
            if (settings._grade(source,ep,session.scope,session.ctx) in campaigns.OK
                    and source.received_at.astimezone(PT).date()==day):
                self.refs[ep]=source
        if 50 not in self.refs:
            return
        self.complete=endpoints<=self.refs.keys()
        batches=[r.batch for r in self.refs.values()]
        args=(list(self.refs),batches,batches,sorted(candidates))
        # Filter down to candidate *campaigns*, not candidate groups, before
        # building the veto mask. Archived and paused products still count.
        rows=db.execute(materialized(db,_ROWS),args).fetchall()
        self.project(rows)
        ordered=sorted(self.wide) if templates else []
        for i in range(0,len(ordered),200):
            batch=set(ordered[i:i+200])
            links=directory_bindings(db,session.ctx,session.scope,day,batch)
            self.templates.update({cid:t for cid,t in links.items() if cid in batch})

    def project(self,rows):
        s=self.session
        blocked=set()
        seen=set()
        owner={}
        for ep,raw in rows:
            cid,gid=str(raw["campaign_id"]),str(raw.get("ad_group_id",""))
            if (not _same(raw,s.profile,s.scope[1]) or str(raw.get("campaignId",cid))!=cid
                    or ep!=48 and (not ID.fullmatch(gid) or str(raw.get("adGroupId",gid))!=gid)):
                blocked.add(cid)
                continue
            key=(cid,gid)
            if ep==50:
                aid=str(raw.get("ad_id"))
                if not ID.fullmatch(aid) or aid in seen:
                    blocked.add(cid)
                seen.add(aid)
                if gid in owner and owner[gid]!=cid:
                    blocked.update((cid,owner[gid]))
                owner[gid]=cid
                self.members[key].add(raw.get("asin"))
            elif ep==48:
                if cid in self.campaigns:
                    blocked.add(cid)
                self.campaigns[cid]=raw
            elif ep==49:
                if key in self.groups:
                    blocked.add(cid)
                self.groups[key]=raw
            elif ep in (51,52):
                self.objects[key].append((ep,raw))
        for key,members in self.members.items():
            cid,gid=key
            if not members or not members<=s.allowed or (self.day,cid) in s.blocked:
                blocked.add(cid)
            if members<=s.allowed and members&s.selected and (self.day,cid,gid) in s.links:
                self.permitted.add(key)
        self.wide={c for c,g in self.permitted if c not in blocked}
        for cid in self.wide:
            if cid in self.campaigns:
                self.modifiers[cid]=_modifiers(self.campaigns[cid])

    def header(self,cid):
        raw=self.campaigns.get(cid,{}) if cid in self.wide else {}
        t=self.templates.get(cid,{})
        daily=raw.get("daily_budget")
        if daily in (None,""):
            daily=raw.get("budget")
        if daily in (None,""):
            daily=t.get("daily_budget")
        return dict(name=self.session.clean(raw.get("name")) or self.session.clean(t.get("campaign_name")),
                    status=_state(raw),daily_budget=decimal(daily,"budget",optional=True) if daily!="" else None,
                    base_budget=t.get("base_budget"),template=self.session.clean(t.get("name")),
                    budget_tool="TIMING" if t else None,
                    method=self.method(cid,raw),observed_day=self.day if raw or t else None)

    def method(self,cid,row):
        kind=str(row.get("targeting_type","")).lower()
        if kind=="auto":
            return "AUTO"
        if kind!="manual":
            return None
        kinds={ep for (c,g),records in self.objects.items() if c==cid and (c,g) in self.permitted
               for ep,raw in records if _state(raw) in ("ENABLED","PAUSED")}
        return {frozenset({51}):"MANUAL_KW",frozenset({52}):"MANUAL_ASIN"}.get(frozenset(kinds))


def _filters(q,row):
    return all(q.get(k) in (None,"","ALL",row.get(k)) for k in ("method","status","budget_tool","ad_type"))


def _over(row,targets):
    # A mixed group with different targets has no single comparison baseline.
    goals={targets.get(a) for a in row["asins"]}
    if len(goals)!=1 or None in goals or row["acos"] is None:
        return None
    return row["acos"]>goals.pop()


def targets_for(s):
    return dict(s.db.execute("""SELECT child_asin,target_acos FROM v6.dim_asin_profiles
        WHERE store_id=%s AND child_asin=ANY(%s::text[])""",(s.scope[0],sorted(s.allowed))).fetchall())


def _records(s,cfg):
    groups=defaultdict(list)
    for (day,cid,gid),link in s.links.items():
        if (day,cid) not in s.blocked:
            groups[cid,gid].append((day,link))
    targets=targets_for(s)
    activities=defaultdict(list)
    for (cid,gid),links in groups.items():
        raw=cfg.groups.get((cid,gid),{}) if (cid,gid) in cfg.permitted else {}
        asins=sorted({a for _,link in links for a in link.members})
        group=dict(id=gid,group_id=gid,campaign_id=cid,asins=asins,shared=len(asins)>1,
                   name=s.clean(raw.get("name")) or "广告组 "+gid,status=_state(raw),
                   default_bid=decimal(raw.get("default_bid"),"bid",optional=True),
                   days=len(links),last_day=max(d for d,_ in links),**total(link.facts for _,link in links))
        group["over_target"]=_over(group,targets)
        activities[cid].append(group)
    for cid,children in activities.items():
        asins=sorted({a for row in children for a in row["asins"]})
        header=cfg.header(cid)
        if not header["name"]:
            header["name"]="广告活动 "+cid
        activity=dict(id=cid,campaign_id=cid,ad_type="SP",**header,asins=asins,
                      groups=sorted_rows({},children),shared=len(asins)>1,days=len(s.keyed(cid,wide=True)),
                      last_day=max(r["last_day"] for r in children),**total(children))
        activity["over_target"]=_over(activity,targets)
        yield activity


def directory(s,*,entity=False):
    """One stable ranking across the authorised rows, including a direct jump to an off-page group."""
    q=s.q
    cid=q.get("campaign_id")
    gid=q.get("group_id")
    if gid and not cid:
        from w4_filters import invalid
        invalid()
    if cid and gid:
        s.group(cid,gid)
    if cid and not s.keyed(cid,wide=True):
        from fastapi import HTTPException
        raise HTTPException(403,"所选时间内没有完整的活动归属依据。")
    kind=q.get("kind","campaign")
    ids={c for d,c,g in s.links if not cid or c==cid}
    cfg=Configuration(s,s.dates[-1],ids,targets=not entity or bool(q.get("method")))
    items=[]
    for row in _records(s,cfg):
        if (cid and row["id"]!=cid) or (gid and not any(g["id"]==gid for g in row["groups"])):
            continue
        if not _filters(q,row):
            continue
        if entity:
            for value in row["groups"] if kind=="group" else [row]:
                if accepted(q,value) and contains(q,value["id"],value["name"],*value["asins"]):
                    items.append(dict(id=value["id"],name=value["name"],label=value["name"],
                                      campaign_id=row["id"],status=value["status"],
                                      asin=value["asins"][0],spend=value["spend"]))
        elif accepted(q,row) and contains(q,row["id"],row["name"],*row["asins"],*(g["name"] for g in row["groups"])):
            items.append(row)
    ordered=sorted_rows(q,items)
    page=None
    if not entity and (q.get("locate_campaign") or q.get("locate_group")):
        wanted=q.get("locate_campaign")
        group=q.get("locate_group")
        # Compute the rank once on the server. Never fetch all preceding pages.
        position=next((i for i,r in enumerate(ordered) if (not wanted or r["id"]==wanted)
                       and (not group or any(g["group_id"]==group for g in r["groups"]))),None)
        if position is None:
            from fastapi import HTTPException
            raise HTTPException(403,"筛选或权限已变化，无法定位所选广告组。")
        page=1+position//int(q.get("page_size","20"))
    note="仅展示有完整归属证据的商品推广组日，金额按推广商品报告汇总。"
    if q.get("ad_type","ALL") not in ("SP","ALL"):
        note="所选渠道尚无完整的试点广告组归属证明，不能跨渠道推算。"
    elif q.get("budget_tool") in ("RULE","BID"):
        note="当前缺少已核实的规则或调价绑定，未按活动名称推断。"
    elif len(s.native)<len(s.dates):
        note+="部分日期缺少可核原件，未补零。"
    return result(s,ordered,page=page,note=note,
                  export=None if entity else ("campaign_id","name","ad_type","status","method","daily_budget","template"))
