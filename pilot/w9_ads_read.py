"""Read only immutable release-pinned metadata, campaign and SD product observations."""
from collections import defaultdict
from fastapi import HTTPException

from w4_ads_common import total,sorted_rows,invalid,scope_day,result
from w4_ads_scope import params,amounts

BRANDS=("SB","SBV")
TYPES=("SP",*BRANDS,"SD")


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
        return bool(parents.intersection(row["parents"]))
    return bool(s.selected.intersection(row["asins"]))


def extra(s):
    if not s.ctx.get("catalog_id") or not s.selected:
        return
    requested=s.q.get("ad_type","ALL")
    channels=BRANDS if requested=="BRAND" else (*BRANDS,"SD") if requested=="ALL" else (requested,)
    if not set(channels).intersection((*BRANDS,"SD")):
        return
    book=directory(s)
    args=dict(catalog_args(s),kinds=list(channels))
    items=defaultdict(list)
    for k,c,g,day,child,*fields in s.db.execute("""SELECT ad_type,campaign_id,group_id,pacific_date,child_asin,
             impressions,clicks,spend,orders[CASE WHEN ad_type='SD' THEN %(part)s::int ELSE 3 END],
             sales[CASE WHEN ad_type='SD' THEN %(part)s::int ELSE 3 END]
        FROM w5.ad_channel_day WHERE store_id=%(store)s AND catalog_id=%(book)s AND ad_type=ANY(%(kinds)s::text[])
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
                (ctx["store_id"],ctx["release_id"])).fetchone() else []
    actual={k for k, in db.execute("""SELECT DISTINCT ad_type FROM w5.ad_directory
               WHERE store_id=%s AND catalog_id=%s""",(ctx["store_id"],ctx["catalog_id"]))}
    return [k for k in TYPES if k in actual and (k=="SP" or access.allows("ads:read"))]


def reference(db,ctx,access,parents,first,last,query):
    if not ctx.get("catalog_id") or not parents or not access.allows("ads:read") or query.get("child_asin"):
        return None
    args=dict(store=ctx["store_id"],book=ctx["catalog_id"],parents=sorted(parents),first=first,last=last)
    observed=db.execute("""SELECT a.ad_type,sum(a.spend),bool_and(d.portfolio_id IS NOT NULL)
       FROM w5.ad_channel_day a JOIN w5.ad_directory d USING(store_id,catalog_id,ad_type,campaign_id,group_id)
       WHERE a.store_id=%(store)s AND a.catalog_id=%(book)s AND a.ad_type IN ('SB','SBV','SD')
         AND a.pacific_date BETWEEN %(first)s AND %(last)s AND a.parents && %(parents)s::text[]
       GROUP BY a.ad_type""",args).fetchall()
    brand=sum(v for k,v,_ in observed if k in BRANDS)
    if brand<=0:
        return None
    days=(last-first).days+1
    complete=dict(db.execute("""SELECT ad_type,count(*) FROM w5.ad_channel_coverage
        WHERE store_id=%(store)s AND catalog_id=%(book)s AND pacific_date BETWEEN %(first)s AND %(last)s
        AND complete GROUP BY ad_type""",args).fetchall())
    count=min(complete.get(k,0) for k in BRANDS)
    combined=None
    if (access.unrestricted and set(parents)==access.parents and all(ok for _,_,ok in observed)
            and all(complete.get(k)==days for k in TYPES)):
        sp,n=db.execute("""SELECT sum(spend),count(*) FROM w5.ad_portfolio_day WHERE store_id=%(store)s
            AND catalog_id=%(book)s AND pacific_date BETWEEN %(first)s AND %(last)s""",args).fetchone()
        if n==days*4:
            combined=sp+sum(v for _,v,_ in observed)
    return dict(brand_spend=brand,portfolio_spend=combined,days=days,coverage_days=count)
