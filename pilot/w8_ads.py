"""Name resolution and keyword shortcuts limited to visible, published group-days."""
from collections import defaultdict
from types import SimpleNamespace

from w4_ads_common import safe,total
from w4_ads_scope import params,pinned
from w4_filters import invalid
from w5_directory import profiles
from w5_rank_read import history


def names(s):
    """Prefer the newest verified label in the requested range, not an unrelated current group."""
    if not s.links:
        return {}
    campaigns=sorted({c for _,c,_ in s.links})
    args=dict(params(s),campaigns=campaigns)
    sql=pinned("dm_ad_group_daily","a.campaign_id,a.group_id,a.name",
               "AND a.campaign_id=ANY(%(campaigns)s::text[])")
    query=f"""SELECT g.pacific_date,g.campaign_id,g.group_id,g.name,c.name FROM ({sql}) g
        JOIN w5.publish_day d ON d.store_id=%(store)s AND d.domain='ads'
        AND d.release_id=%(release)s AND d.pacific_date=g.pacific_date
        AND d.sid=%(sid)s AND d.marketplace=%(market)s
        LEFT JOIN w5.dm_campaign_daily c ON c.store_id=d.store_id AND c.sid=d.sid
        AND c.marketplace=d.marketplace AND c.pacific_date=d.pacific_date AND c.batch_id=d.batch_id
        AND c.campaign_id=g.campaign_id ORDER BY g.pacific_date DESC"""
    found={}
    for d,c,g,group,campaign in s.db.execute(query,args):
        if (d,c,g) not in s.links:
            continue
        record=found.setdefault((c,g),dict(campaign_name=None,group_name=None))
        for field,text in (("campaign_name",campaign),("group_name",group)):
            clean=s.clean(text)
            if not record[field] and clean and not clean.strip().isdecimal():
                record[field]=clean
    from w9_ads_read import current_names
    current_names(s,found)
    return found


def attach(s,output):
    if not output:
        return
    index=names(s) if "store_id" in s.ctx else {}
    unique={row["asins"][0] for row in output if len(row["asins"])==1}
    allowed=unique and "keywords:write" in getattr(s.access,"permissions",())
    existing=profiles(s.db,s.scope[0],list(unique)) if allowed else {}
    for row in output:
        k=(row["campaign_id"],row["group_id"])
        row.update(index.get(k,dict(campaign_name=None,group_name=None)))
        child=row["asins"][0] if len(row["asins"])==1 else None
        row.update(child_asin=child,monitored=False,keyword_count=0,profile_revision=None)
        if allowed and child and not row.get("masked_product"):
            profile,rev=existing.get(child,(None,0))
            configured=profile.rank_keywords or [] if profile else []
            row.update(monitored=row["term"].strip().lower() in configured,
                       keyword_count=len(configured),profile_revision=rev)


def targeting_ranks(s,cid,gid,terms):
    children={a for (_,c,g),v in s.links.items() if c==cid and g==gid for a in v.members}
    if not terms or len(children)!=1:
        return {}
    child,=children
    ranks=history(s.db,s.ctx,child,terms)
    return {term:next((r for r in reversed(list(series.values()))
                       if r["status"] not in ("unobserved","failed")),None) for term,series in ranks.items()}


def top_group(s):
    cid=s.q.get("campaign_id")
    needle=s.q.get("term","").strip().lower()
    keys=set()
    matching={}
    if needle:
        if len(needle)>160:
            invalid()
        sql=pinned("dm_search_term_daily","a.campaign_id,a.group_id,a.term","AND a.target_kind<>'masked_product' AND lower(btrim(a.term))=%(needle)s")
        for day,c,g,term in s.db.execute(sql,dict(params(s),needle=needle)):
            if (day,c,g) in s.links and s.clean(term)==term:
                keys.add((c,g))
                matching[c,g]=term
    sums=defaultdict(list)
    for (_,c,g),link in s.links.items():
        if (not cid or cid==c) and (not needle or (c,g) in keys):
            sums[c,g].append(link.facts)
    spend={k:total(v)["spend"] for k,v in sums.items()}
    if not spend:
        return None
    c,g=min(spend,key=lambda k:(spend[k] is None,-(spend[k] or 0),k))
    labels=names(s).get((c,g),dict(group_name=None,campaign_name=None))
    return dict(campaign_id=c,group_id=g,term=matching.get((c,g)),spend=spend[c,g],**labels)


def evidence_names(request,ctx,scope,day,rows):
    if not rows:
        return
    from w5_runtime import web,set_scope
    from w3_identity import STORE
    # The evidence reader is administrator-only. Bind to the audit's own source version and date.
    access=request.state.access
    with web() as db:
        set_scope(db,access)
        version=db.execute("""SELECT release_id,catalog_id FROM w5.publish_manifest
             LEFT JOIN w5.ad_catalog_release USING(store_id,sid,marketplace,release_id)
             WHERE store_id=%s AND source_release_id=%s AND published_at<=transaction_timestamp()
             ORDER BY release_id DESC LIMIT 1""",(STORE,ctx["release_id"])).fetchone()
        if not version or ctx.get("ad_release_id",version[0])!=version[0]:
            return
        db.execute("SELECT set_config('w5.release',%s,true)",(str(version[0]),))
        data=dict(store_id=STORE,sid=scope[1],marketplace="US",release_id=version[0],catalog_id=version[1])
        keys={(day,r["campaign_id"],r["group_id"]) for r in rows}
        allowed=access.parents|{c for p,c in access.roster if p in access.parents}
        s=SimpleNamespace(db=db,ctx=data,dates=[day],window=7,links=keys,access=access,allowed=allowed,
                          clean=lambda t:safe(t,scope[2],allowed))
        resolved=names(s)
        for r in rows:
            r.update(resolved.get((r["campaign_id"],r["group_id"]),{}))
