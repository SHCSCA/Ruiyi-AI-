"""Version-pinned campaign and group directory. All group metrics are whole group-days."""
from collections import defaultdict
from w4_ads_common import accepted, contains, result, sorted_rows, total
from w4_ads_scope import DAILY,pinned,params,amounts
import w9_ads_read as channels


class Configuration:
    def __init__(self,session,day,cids,*,targets=False,templates=True,lookback=False):
        self.session,self.day=session,day
        self.headers,self.groups,self.modifiers,self.templates={},{},{},{}
        self.permitted,self.wide=set(),set()
        self.objects=defaultdict(list)
        self.complete=True
        if not cids:
            return
        args=dict(params(session),first=session.dates[0] if lookback else day,last=day,cids=sorted(cids))
        query=pinned("dm_campaign_daily","""a.campaign_id,a.name,a.state,a.method,a.budget,a.template,
                         a.base_budget,a.template_fields,a.modifiers""",
                      "AND a.campaign_id=ANY(%(cids)s::text[])")
        if lookback:
            query+=" ORDER BY 1"
        for observed,cid,title,state,method,budget,template,base,fields,mods in session.db.execute(query,args):
            if lookback and not any(x is not None for x in (title,state,method,budget,template,base)):
                continue
            self.wide.add(cid)
            self.headers[cid]=dict(name=session.clean(title),status=state,method=method,daily_budget=budget,
                template=session.clean(template),base_budget=base,budget_tool="TIMING" if template else None,
                observed_day=observed)
            self.modifiers[cid]=mods or {}
            self.templates[cid]=dict(template_fields=fields or {})
        if not targets:
            return
        for _,c,g,ok in session.db.execute(pinned("dm_ad_group_daily",
              "a.campaign_id,a.group_id,a.config_complete","AND a.campaign_id=ANY(%(cids)s::text[])"),args):
            if (day,c,g) in session.links:
                self.permitted.add((c,g))
                self.complete &= ok
        select=pinned("ad_target_day","a.campaign_id,a.group_id,a.target_id,a.target_kind,a.label,a.match_type,a.state,a.bid",
                      "AND a.configured AND a.campaign_id=ANY(%(cids)s::text[])")
        for _,c,g,oid,kind,text,match,state,bid in session.db.execute(select,args):
            if (c,g) in self.permitted:
                self.objects[c,g].append((51 if kind=="keyword" else 52,dict(keyword_text=text,projected_label=text,
                      keyword_id=oid,target_id=oid,match_type=match,state=state,bid=bid)))

    def header(self,cid):
        return self.headers.get(cid,dict(name=None,status=None,method=None,daily_budget=None,
                       template=None,base_budget=None,budget_tool=None,observed_day=None))


def _filters(q,row):
    kind=q.get("ad_type")
    match=kind in (None,"","ALL",row.get("ad_type")) or kind=="BRAND" and row.get("ad_type") in channels.BRANDS
    return match and all(q.get(k) in (None,"","ALL",row.get(k)) for k in ("method","status","budget_tool"))


def _over(row,targets):
    # A mixed group with different targets has no single comparison baseline.
    goals={targets.get(a) for a in row["asins"]}
    if len(goals)!=1 or None in goals or row["acos"] is None:
        return None
    return row["acos"]>goals.pop()


def targets_for(s):
    return dict(s.db.execute("""SELECT child_asin,target_acos FROM w5.profiles
        WHERE store_id=%s AND target_acos IS NOT NULL""",(s.scope[0],)).fetchall())



def _page_ids(s,entity):
    """For the ordinary spend-ranked list, page the campaign totals in PG.
    Group hydration then touches only the selected campaigns. When a product,
    metric or membership filter changes totals, use the exact scoped path.
    """
    q=s.q
    if (s.ctx.get("catalog_id") or "data_version" not in s.ctx or "export" in q or s.selected!=s.allowed
            or q.get("sort",q.get("sort_by","spend"))!="spend"
            or q.get("kind","campaign")!="campaign"):
        return None
    keys={"release_id","page","page_size","query_id","order","kind","sort","sort_by",
          "start_date","end_date","window","store_id"}
    defaults={"category","ad_type","status","budget_tool","quick","method","match_type"}
    if any(v and (k not in defaults or v not in ("ALL","all")) for k,v in q.items() if k not in keys):
        return None
    size=20 if entity else int(q.get("page_size","20"))
    skip=(int(q.get("page","1"))-1)*size
    direction="ASC" if q.get("order")=="asc" else "DESC"
    detail=pinned("dm_campaign_daily","a.campaign_id,a.spend")
    query=f"""WITH amounts AS (
         SELECT campaign_id,CASE WHEN count(*)=count(spend) THEN sum(spend) END AS spend
         FROM ({detail}) d GROUP BY campaign_id)
        SELECT campaign_id,count(*) OVER() FROM amounts
        ORDER BY spend {direction} NULLS LAST,campaign_id COLLATE "C"
        LIMIT %(limit)s OFFSET %(skip)s"""
    rows=s.db.execute(query,dict(params(s),limit=size,skip=skip)).fetchall()
    return [r[0] for r in rows],(rows[0][1] if rows else 0)

def _records(s,page_ids):
    if not s.selected or s.q.get("ad_type","ALL") not in ("SP","ALL"):
        return
    args=params(s)
    if page_ids is not None and not page_ids:
        return
    extra=" AND w5.asins_allowed(a.store_id,a.campaign_parents)"
    if page_ids is not None:
        extra+=" AND a.campaign_id=ANY(%(page_ids)s::text[])"
        args["page_ids"]=page_ids
    if s.q.get("campaign_id"):
        extra+=" AND a.campaign_id=%(campaign)s"
        args["campaign"]=s.q["campaign_id"]
    if s.selected!=s.allowed:
        extra+=" AND a.active_asins && %(selected)s::text[]"
        args["selected"]=sorted(s.selected)
    cols="""a.campaign_id,a.group_id,a.asins,a.name,a.state,a.default_bid,
               a.impressions,a.clicks,a.spend,a.orders[%(part)s::integer] AS orders,
               a.sales[%(part)s::integer] AS sales"""
    sums=",".join("CASE WHEN count(*)=count("+k+") THEN sum("+k+") END" for k in
                   ("impressions","clicks","spend","orders","sales"))
    query="WITH daily AS MATERIALIZED ("+pinned("dm_ad_group_daily",cols,extra)+"""),
             grouped AS (
                SELECT campaign_id,group_id,count(*) AS n,max(pacific_date) AS last_day,
                 (array_agg(name ORDER BY pacific_date DESC) FILTER(WHERE name IS NOT NULL))[1],
                 (array_agg(state ORDER BY pacific_date DESC) FILTER(WHERE state IS NOT NULL))[1],
                 (array_agg(default_bid ORDER BY pacific_date DESC) FILTER(WHERE default_bid IS NOT NULL))[1],
                 max(pacific_date) FILTER(WHERE state IS NOT NULL) AS observed_day,
                 jsonb_agg(DISTINCT asins) AS advertised,"""+sums+"""
                FROM daily GROUP BY campaign_id,group_id
             )
             SELECT * FROM grouped ORDER BY campaign_id,group_id"""
    rows=s.db.execute(query,args).fetchall()
    if not rows:
        return
    cfg=Configuration(s,s.dates[-1],{r[0] for r in rows},lookback=True)
    current,groups=channels.metadata(s)
    targets=targets_for(s)
    activities=defaultdict(list)
    for cid,gid,count,last,name,state,bid,observed,member_sets,*facts in rows:
        asins=sorted({a for arr in member_sets for a in arr})
        if not asins or not set(asins)<=s.allowed:
            continue
        settings=groups.get((cid,gid))
        if settings:
            name=settings["name"] or name
            state,bid,observed=settings["status"],settings["default_bid"],settings["observed_day"]
        group=dict(id=gid,group_id=gid,campaign_id=cid,asins=asins,shared=len(asins)>1,
                   name=channels.clean_name(s,name) or "广告组 "+gid,status=state,default_bid=bid,
                   observed_day=observed,has_activity=True,
                   days=count,last_day=last,**total([amounts(*facts)]))
        group["over_target"]=_over(group,targets)
        activities[cid].append(group)
    for cid,children in activities.items():
        asins=sorted({a for row in children for a in row["asins"]})
        header=channels.apply_header(cfg.header(cid),current.get(cid))
        if not channels.clean_name(s,header["name"]):
            header["name"]="广告活动 "+cid
        activity=dict(id=cid,campaign_id=cid,ad_type="SP",has_activity=True,**header,asins=asins,
                      groups=sorted_rows(s.q,children),shared=len(asins)>1,days=max(r["days"] for r in children),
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
    kind=q.get("kind","campaign")
    items=[]
    page_info=_page_ids(s,entity)
    records=list(_records(s,page_info[0] if page_info else None))
    if s.ctx.get("catalog_id") and (not entity or q.get("q") or q.get("search")):
        if q.get("ad_type","ALL") in ("SP","ALL") and s.selected:
            records.extend(channels.config_only(s,{r["id"]:r for r in records}))
        if not entity:
            records.extend(channels.extra(s))
    for row in records:
        if (cid and row["id"]!=cid) or (gid and not any(g["id"]==gid for g in row["groups"])):
            continue
        if not _filters(q,row):
            continue
        if entity:
            for value in row["groups"] if kind=="group" else [row]:
                if accepted(q,value) and contains(q,value["id"],value["name"],*value["asins"]):
                    items.append(dict(id=value["id"],name=value["name"],label=value["name"],
                                      campaign_id=row["id"],status=value["status"],
                                      campaign_name=row["name"],group_name=value["name"] if kind=="group" else None,
                                      observed_day=value.get("observed_day"),has_activity=value.get("has_activity",True),
                                      asin=value["asins"][0],spend=value["spend"]))
        elif accepted(q,row) and contains(q,row["id"],row["name"],row.get("portfolio_name"),*row["asins"],*(g["name"] for g in row["groups"])):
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
    note="状态按最新核实配置，金额按所选区间。无对应表现记录时保留空白。"
    if q.get("ad_type") in (*channels.BRANDS,"BRAND") and q.get("child_asin"):
        note="品牌整活动仅在父体或组合视角展示。"
    elif q.get("budget_tool") in ("RULE","BID"):
        note="当前缺少已核实的规则或调价绑定，未按活动名称推断。"
    elif any(r.get("ad_type") in channels.BRANDS for r in items):
        note+="品牌广告销售按领星整活动报告展示，不拆分给单品。"
    return result(s,ordered,page=page,note=note,total_rows=page_info[1] if page_info else None,
                  export=None if entity else ("campaign_id","name","ad_type","status","method","daily_budget","template",
                                              "observed_day","portfolio_name","scope_label"))
