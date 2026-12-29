"""Read only immutable release-pinned metadata, campaign and SD product observations."""
from collections import defaultdict
from fastapi import HTTPException

from w4_ads_common import total,sorted_rows,invalid,scope_day,result
from w4_ads_scope import params,amounts
from w4_filters import BOUNDS

BRANDS=("SB","SBV")
TYPES=("SP",*BRANDS,"SD")


def _sources(db,ctx,first):
    """All fragments are constants. Each cold view checks the same release and parent permissions."""
    daily="""SELECT a.*,d.portfolio_id FROM w5.ad_channel_day a
               JOIN w5.ad_directory d USING(store_id,catalog_id,ad_type,campaign_id,group_id)
              WHERE a.parents=d.parents"""
    coverage="SELECT * FROM w5.ad_channel_coverage"
    portfolios="SELECT * FROM w5.ad_portfolio_day"
    if "ad_cutoff" in ctx and ("last" not in ctx or (ctx["last"]-first).days>=31) and db.execute(
            "SELECT to_regclass('w5.ad_history_bound') IS NOT NULL").fetchone()==(True,):
        daily+=" UNION ALL SELECT * FROM w5.ad_history_daily"
        coverage+=" UNION ALL SELECT store_id,catalog_id,ad_type,pacific_date,true FROM w5.ad_history_bound"
        portfolios+=" UNION ALL SELECT * FROM w5.ad_history_portfolio"
    return daily,coverage,portfolios


def catalog_args(s):
    return dict(params(s),book=s.ctx["catalog_id"])


def clean_name(s,value):
    name=s.clean(value)
    return name if name and not name.strip().isdecimal() else None


def directory(s):
    if not s.ctx.get("catalog_id"):
        return {}
    if hasattr(s,"w9_directory"):
        return s.w9_directory
    rows=s.db.execute("""SELECT ad_type,campaign_id,group_id,parents,asins,name,state,observed_day,
                method,daily_budget,base_budget,template,default_bid,portfolio_id,portfolio_name
            FROM w5.ad_directory WHERE store_id=%(store)s AND catalog_id=%(book)s""",catalog_args(s))
    data={}
    for kind,c,g,parents,asins,name,state,day,method,budget,base,template,bid,pid,pname in rows:
        if not set(parents)<=s.access.parents or not set(asins)<=s.allowed:
            continue
        data[kind,c,g]=dict(ad_type=kind,campaign_id=c,group_id=g,asins=asins,parents=parents,
            name=clean_name(s,name),status=state,observed_day=day,method=method,daily_budget=budget,
            base_budget=base,template=s.clean(template),budget_tool="TIMING" if template else None,
            default_bid=bid,portfolio_id=pid,portfolio_name=clean_name(s,pname))
    s.w9_directory=data
    return data


def current_names(s,found):
    if not s.ctx.get("catalog_id"):
        return
    book=directory(s)
    for c,g in {(c,g) for _,c,g in s.links}:
        entry=found.setdefault((c,g),dict(campaign_name=None,group_name=None))
        for key,gid in (("campaign_name",""),("group_name",g)):
            title=book.get(("SP",c,gid),{}).get("name")
            if title:
                entry[key]=title


def apply_header(old,item):
    if item:
        for key in ("name","status","observed_day","method","daily_budget","base_budget","template",
                    "budget_tool","portfolio_id","portfolio_name"):
            # A missing time binding today must not inherit yesterday's schedule.
            if key not in ("name","method") or item.get(key):
                old[key]=item.get(key)
    return old


def metadata(s):
    """Latest campaign status wins; no performance or budget is carried to a different day."""
    campaign={}
    groups={}
    rows=directory(s)
    for (k,c,g),row in rows.items():
        if k=="SP":
            if g:
                groups[c,g]=row
            else:
                campaign[c]=row
    return campaign,groups


def config_only(s,known):
    """A checked item-day proves membership, not spend or the presence of an hourly report."""
    if not s.ctx.get("catalog_id"):
        return []
    campaigns,groups=metadata(s)
    args=dict(catalog_args(s),children=sorted(s.selected))
    proven=set(s.db.execute("""SELECT DISTINCT campaign_id,group_id FROM w5.ad_membership
        WHERE store_id=%(store)s AND catalog_id=%(book)s AND child_asin=ANY(%(children)s::text[])
        AND days && ARRAY(SELECT generate_series(%(first)s::date,%(last)s::date,'1 day')::date)""",args))
    grouped=defaultdict(list)
    for (c,g),row in groups.items():
        if (c not in campaigns or not s.selected.intersection(row["asins"])
                or (c in known and any(x["id"]==g for x in known[c]["groups"]))
                or (not s.dates[0]<=row["observed_day"]<=s.dates[-1] and (c,g) not in proven)):
            continue
        grouped[c].append(dict(id=g,group_id=g,campaign_id=c,name=row["name"] or "广告组 "+g,
              status=row["status"],observed_day=row["observed_day"],default_bid=row["default_bid"],
              asins=row["asins"],shared=len(row["asins"])>1,days=0,has_activity=False,**total([])))
    items=[]
    for c,children in grouped.items():
        if c in known:
            known[c]["groups"]=sorted_rows(s.q,[*known[c]["groups"],*children])
            continue
        row=campaigns[c]
        items.append(dict(row,id=c,groups=sorted_rows(s.q,children),shared=len(row["asins"])>1,
                     name=row["name"] or "广告活动 "+c,days=0,has_activity=False,**total([])))
    return items


def schedule(s,k,c):
    return dict(catalog_args(s),cid=c,kind=k)


def _selected(s,row):
    # A child selection is never a legitimate grain for a brand campaign.
    if row["ad_type"] in BRANDS:
        if s.q.get("child_asin"):
            return False
        parents={p for p,a in s.access.roster if a in s.selected}
        return bool(row["parents"]) and set(row["parents"])<=parents
    return bool(s.selected.intersection(row["asins"]))


def extra(s):
    if not s.ctx.get("catalog_id") or not s.selected:
        return
    requested=s.q.get("ad_type","ALL")
    channels=BRANDS if requested=="BRAND" else (*BRANDS,"SD") if requested=="ALL" else (requested,)
    if not set(channels).intersection((*BRANDS,"SD")):
        return
    book=directory(s)
    selected_parents=sorted({p for p,a in s.access.roster if a in s.selected}) if set(channels)&set(BRANDS) else []
    args=dict(catalog_args(s),kinds=list(channels),selected_parents=selected_parents)
    items=defaultdict(list)
    daily,_,_=_sources(s.db,s.ctx,s.dates[0])
    for k,c,g,day,child,*fields in s.db.execute(f"""SELECT ad_type,campaign_id,group_id,pacific_date,child_asin,
             impressions,clicks,spend,orders[CASE WHEN ad_type='SD' THEN %(part)s::int ELSE 3 END],
             sales[CASE WHEN ad_type='SD' THEN %(part)s::int ELSE 3 END]
        FROM ({daily}) facts WHERE store_id=%(store)s AND catalog_id=%(book)s AND ad_type=ANY(%(kinds)s::text[])
          AND (ad_type NOT IN ('SB','SBV') OR parents <@ %(selected_parents)s::text[])
          AND pacific_date BETWEEN %(first)s AND %(last)s""",args):
        if (k,c,g) in book and (not child or child in s.selected):
            items[k,c,g].append(dict(day=day,child=child,**amounts(*fields)))
    logs=set(s.db.execute("""SELECT DISTINCT ad_type,campaign_id FROM w5.ad_channel_event
        WHERE store_id=%(store)s AND catalog_id=%(book)s AND ad_type=ANY(%(kinds)s::text[])
         AND pacific_date BETWEEN %(first)s AND %(last)s""",args))
    subgroups=defaultdict(list)
    for (k,c,g),row in book.items():
        if g and k=="SD" and _selected(s,row):
            subgroups[c].append(row)
    for (k,c,g),row in book.items():
        if g or k not in channels or not _selected(s,row):
            continue
        children=[]
        facts=list(items[k,c,""])
        if k=="SD":
            for sub in subgroups[c]:
                key=sub["group_id"]
                current=items[k,c,key]
                facts.extend(current)
                selected=sorted(s.selected.intersection(sub["asins"]))
                children.append(dict(sub,id=key,has_activity=bool(current),asins=selected,shared=len(selected)>1,
                    days=len({r["day"] for r in current}),**total(current)))
            if not children:
                continue
        has_log=(k,c) in logs
        if not facts and not has_log and not s.dates[0]<=row["observed_day"]<=s.dates[-1]:
            continue
        asins=sorted(s.selected.intersection(row["asins"]))
        yield dict(row,id=c,groups=sorted_rows(s.q,children),shared=len(asins)>1,
              name=row["name"] or "广告活动 "+c,asins=asins,has_timeline=has_log,has_activity=bool(facts),
              days=len({x["day"] for x in facts}),last_day=max((x["day"] for x in facts),default=None),
              attribution_days=14 if k in BRANDS else s.window,**total(facts))


def timeline(s,cid,kind):
    from w4_ads_detail import LABELS
    entry=directory(s).get((kind,cid,""))
    if not entry or not _selected(s,entry):
        raise HTTPException(403,"没有该活动的完整授权。")
    action=s.q.get("action","all").lower()
    if s.q.get("group_id") or action not in {"all",*LABELS}:
        invalid()
    args=dict(schedule(s,kind,cid),action=action)
    if s.q.get("day"):
        args["first"]=args["last"]=scope_day(s.q,s.dates)
    rows=s.db.execute("""SELECT occurred_at,kind,action,source,before_value,after_value
         FROM w5.ad_channel_event WHERE store_id=%(store)s AND catalog_id=%(book)s AND ad_type=%(kind)s
           AND campaign_id=%(cid)s AND pacific_date BETWEEN %(first)s AND %(last)s
           AND (%(action)s='all' OR kind=%(action)s) ORDER BY occurred_at DESC,event_key""",args)
    events=[dict(at=at,kind=key,action=op,source=origin,object="广告活动",before=a,after=b,
               raw_log_count=1,is_dedup_folded=False) for at,key,op,origin,a,b in rows]
    return result(s,events,note="仅展示已核实的整活动操作记录。")


def types(db,ctx,access):
    if not access.permissions.intersection({"ads:read","terms:read"}):
        return []
    if not ctx.get("catalog_id"):
        return ["SP"] if db.execute("""SELECT 1 FROM w5.publish_day d JOIN w5.dm_campaign_daily c
                USING(store_id,sid,marketplace,pacific_date,batch_id)
                WHERE d.store_id=%s AND d.release_id=%s AND d.domain='ads' LIMIT 1""",
                (ctx["store_id"],ctx.get("base_id",ctx["release_id"]))).fetchone() else []
    actual={k for k, in db.execute("""SELECT DISTINCT ad_type FROM w5.ad_directory
               WHERE store_id=%s AND catalog_id=%s""",(ctx["store_id"],ctx["catalog_id"]))}
    return [k for k in TYPES if k in actual and (k=="SP" or access.allows("ads:read"))]


def reference(db,ctx,access,parents,first,last,query):
    """Keep whole campaigns separate from the product ledger and its filtered subtotals."""
    if (not ctx.get("catalog_id") or not parents or not access.allows("ads:read")
            or not set(parents)<=access.parents or query.get("child_asin") or query.get("q","").strip()
            or query.get("alert") or set(query)&BOUNDS):
        return None
    full=access.unrestricted and set(parents)==access.parents
    args=dict(store=ctx["store_id"],book=ctx["catalog_id"],parents=sorted(parents),first=first,last=last)
    # One SB/SBV campaign-day or one SD child/group-day. A multi-parent campaign
    # must be wholly inside BOTH the RLS scope and the requested category.
    daily,seals,costs=_sources(db,ctx,first)
    observed=db.execute(f"""SELECT a.ad_type,sum(a.spend),bool_and(a.portfolio_id IS NOT NULL OR a.spend=0)
       FROM ({daily}) a
       JOIN ({seals}) v ON v.store_id=a.store_id AND v.catalog_id=a.catalog_id
         AND v.ad_type=a.ad_type AND v.pacific_date=a.pacific_date AND v.complete
       WHERE a.store_id=%(store)s AND a.catalog_id=%(book)s AND a.ad_type IN ('SB','SBV','SD')
         AND a.pacific_date BETWEEN %(first)s AND %(last)s
         AND a.parents <@ %(parents)s::text[]
       GROUP BY a.ad_type""",args).fetchall()
    if not full and not observed:
        return None
    days=(last-first).days+1
    complete=dict(db.execute(f"""SELECT ad_type,array_agg(pacific_date) FROM ({seals}) v
        WHERE store_id=%(store)s AND catalog_id=%(book)s AND pacific_date BETWEEN %(first)s AND %(last)s
        AND complete GROUP BY ad_type""",args).fetchall())
    brand_days=set(complete.get("SB",())).intersection(complete.get("SBV",()))
    sd_days=set(complete.get("SD",()))
    sp_days=set()

    def channel(kinds,count):
        amounts=[v for k,v,_ in observed if k in kinds]
        if amounts:
            return sum(amounts) if count==days or any(amounts) else None
        # A missing row on a sealed, unrestricted report proves zero. RLS
        # exclusions, partial days and absent reports cannot prove this.
        return 0 if full and count==days else None

    brand=channel(BRANDS,len(brand_days))
    sd=channel(("SD",),len(sd_days))
    sp=None
    if full:
        # SP portfolio controls include mixed campaigns. Never replace these
        # with single-product attribution or add campaign SP to them again.
        sp,verified=db.execute(f"""SELECT sum(cost),array_agg(pacific_date) FROM (
            SELECT p.pacific_date,sum(p.spend) AS cost FROM ({costs}) p
            JOIN ({seals}) v USING(store_id,catalog_id,pacific_date)
            WHERE p.store_id=%(store)s AND p.catalog_id=%(book)s AND v.ad_type='SP' AND v.complete
              AND p.pacific_date BETWEEN %(first)s AND %(last)s AND p.parents <@ %(parents)s::text[]
            GROUP BY p.pacific_date HAVING count(*)=4 AND count(DISTINCT p.parents)=4
        ) verified""",args).fetchone()
        sp_days=set(complete.get("SP",())).intersection(verified or ())
        if not sp_days or (not sp and len(sp_days)<days):
            sp=None
    unassigned=any(not ok for _,_,ok in observed)
    coverage=dict(sp=len(sp_days),brand=len(brand_days),sd=len(sd_days))
    common=len(sp_days & sd_days & brand_days)
    combined=None
    if full and not unassigned and common==days and None not in (sp,brand,sd):
        combined=sp+brand+sd
    return dict(sp_spend=sp,brand_spend=brand,sd_spend=sd,portfolio_spend=combined,
                days=days,coverage=coverage,coverage_days=common,full_scope=full,unassigned=unassigned)
