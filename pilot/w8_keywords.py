"""Family rollups and single-child histories. Only released rows visible to this principal."""
from collections import defaultdict
from datetime import timedelta
import re

from fastapi import APIRouter,Request
from asin_profiles import Profile
from v6_data_routes import response
from w3_identity import STORE
from w4_access import deny,snapshot
from w4_ads_common import safe,total
from w4_facts import FINISHES
from w4_filters import check,days
from w5_directory import members,profiles
from w5_rank_read import bids,histories

router=APIRouter(prefix="/api/v2/products")
DAY=timedelta(days=1)


def eligible(rows):
    """Compare only the report date on screen. Older ranks have their own date."""
    return rows[-1]


def rollup(points):
    if not points:
        return None
    metrics=total(points)
    return dict(spend=metrics["spend"],clicks=metrics["clicks"],orders=metrics["orders"],
                acos=metrics["acos"],coverage_days=len({p["day"] for p in points}),window=7)


def performance(db,ctx,bindings):
    """A term counts only on dates where its entire group belongs to this child."""
    found=defaultdict(list)
    if not bindings or not any(bindings.values()):
        return {}
    start=max(ctx["first"],ctx["closed_through"]-29*DAY)
    query="""SELECT g.asins[1],d.pacific_date,t.term,t.spend,t.clicks,t.orders[2],t.sales[2]
       FROM w5.publish_day d JOIN w5.dm_ad_group_daily g
         USING(store_id,sid,marketplace,pacific_date,batch_id)
       JOIN w5.dm_search_term_daily t
         USING(store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id)
       WHERE d.store_id=%s AND d.release_id=%s AND d.domain='ads' AND d.pacific_date BETWEEN %s AND %s
         AND cardinality(g.asins)=1 AND g.asins[1]=ANY(%s::text[]) AND g.asins[1]=ANY(g.active_asins)
         AND t.target_kind<>'masked_product' AND lower(btrim(t.term))=ANY(%s::text[])"""
    search=sorted({w for values in bindings.values() for w in values})
    for c,d,word,cost,clicks,orders,sales in db.execute(query,(STORE,ctx.get("base_id",ctx["release_id"]),start,
            ctx["closed_through"],list(bindings),search)):
        term=word.strip().lower()
        if term in bindings.get(c,()):
            found[c,term,d].append(dict(spend=cost,clicks=clicks,orders=orders,sales=sales))
    return {key:dict(total(entries),day=key[-1]) for key,entries in found.items()}


def word_detail(asin,term,trail,ad,quote):
    trail=sorted((dict(row) for row in trail),key=lambda r:r["day"])
    for r in trail:
        r.setdefault("query_at",r.get("observed_at"))
        if r["status"]=="unobserved" and r.get("observed_at") is None and r["query_at"] is None:
            r["status"]="not_queried"
        p=ad.get((asin,term,r["day"]),{})
        r.update({k:p.get(k) for k in ("spend","clicks","orders")})
    latest=eligible(trail)
    delta={}
    for k in ("organic","advertising"):
        a,b=trail[-1][k],trail[-2][k]
        delta[k]=b-a if a is not None and b is not None else None
    points=[ad[asin,term,r["day"]] for r in trail[-7:] if (asin,term,r["day"]) in ad]
    return dict(term=term,history=trail,latest=latest,delta=delta,quote=quote,seven=rollup(points),
                last_query_at=max((r["query_at"] for r in trail if r["query_at"]),default=None),
                last_ranked_day=max((r["day"] for r in trail if r["status"]=="ranked" and
                                     (r["organic"] or r["advertising"])),default=None))


def winner(rows,kind):
    page="organic" if kind=="organic" else "ad"
    def paged(row):
        r=row["latest"]
        return r.get(page+"_page") and r.get(page+"_page_rank")
    scored=[i for i in rows if i["latest"][kind] is not None or paged(i)]
    if not scored:
        return None
    # Compare like with like. An actual page pair also works when total rank is absent.
    if all(paged(i) for i in scored):
        best=min(scored,key=lambda i:(i["latest"][page+"_page"],i["latest"][page+"_page_rank"],i["child_asin"]))
    elif all(i["latest"][kind] is not None for i in scored):
        best=min(scored,key=lambda i:(i["latest"][kind],i["child_asin"]))
    else:
        return None
    r=best["latest"]
    return dict(child_asin=best["child_asin"],finish=best["finish"],rank=r[kind],
                page=r.get(page+"_page"),page_rank=r.get(page+"_page_rank"),day=r["day"])


def directory(db,ctx,access,parent):
    children=members(access,parent)
    if not children:
        deny("matrix:read")
    settings=profiles(db,STORE,sorted(children))
    names=children|access.parents
    titles={c:safe(t,None,names) for c,t in db.execute("""SELECT child_asin,title FROM w5.dm_child_daily
       JOIN w5.publish_day USING(store_id,sid,marketplace,pacific_date,batch_id)
       WHERE store_id=%s AND release_id=%s AND domain='product' AND pacific_date=%s AND parent_asin=%s
       AND child_asin=ANY(%s::text[])""",(STORE,ctx.get("base_id",ctx["release_id"]),ctx["closed_through"],parent,sorted(children)))}
    result=[]
    for child in sorted(children):
        profile,rev=settings.get(child,(Profile(),0))
        name=titles.get(child)
        finish=next((k for k,pattern in FINISHES if re.search(pattern,name or "",re.I)),None)
        result.append(dict(child_asin=child,title=name,finish=finish,revision=rev,
                           target_acos=profile.target_acos,keywords=profile.rank_keywords or []))
    return result


def family(db,ctx,access,parent):
    children=directory(db,ctx,access,parent)
    bindings={r["child_asin"]:r["keywords"] for r in children if r["keywords"]}
    all_words=sorted({w for words in bindings.values() for w in words})
    ranks=histories(db,ctx,bindings)
    quotes=bids(db,STORE,all_words)
    ad=performance(db,ctx,bindings) if access.allows("terms:read") else {}
    by_word=defaultdict(list)
    for entry in children:
        child=entry["child_asin"]
        for term in entry["keywords"]:
            item=word_detail(child,term,ranks[child][term].values(),ad,None)
            by_word[term].append(dict(item,child_asin=child,finish=entry["finish"]))
    cutoff=ctx["closed_through"]-6*DAY
    points=defaultdict(list)
    for (_,term,d),p in ad.items():
        if d>=cutoff:
            points[term].append(p)
    def latest(w,field):
        return max((i[field] for i in by_word[w] if i[field]),default=None)
    items=[dict(term=w,organic=winner(by_word[w],"organic"),advertising=winner(by_word[w],"advertising"),
                last_query_at=latest(w,"last_query_at"),last_ranked_day=latest(w,"last_ranked_day"),
                quote=quotes.get(w.casefold()),seven=rollup(points[w]),children=by_word[w]) for w in all_words]
    return dict(parent_asin=parent,release_id=ctx["release_id"],through=ctx["closed_through"],
                next_day=ctx["closed_through"]+DAY,children=children,items=items)


@router.get("/parents/{parent_asin}/core-keywords")
def parent_keywords(request:Request,parent_asin:str):
    check(request,{"release_id"})
    with snapshot(request,"matrix:read") as (db,ctx,access):
        if parent_asin not in access.parents:
            deny("matrix:read")
        return response(family(db,ctx,access,parent_asin))


def annotate(db,ctx,access,items):
    keys={r["parent_asin"] for r in items}
    allowed={c for p,c in access.roster if p in keys}
    if not allowed:
        return
    words=defaultdict(set)
    for c,terms in db.execute("""SELECT child_asin,rank_keywords FROM w5.profiles
        WHERE store_id=%s AND child_asin=ANY(%s::text[])""",(STORE,sorted(allowed))):
        words[c].update(terms or [])
    for p,c in access.roster:
        if p in keys:
            words[p].update(words[c])
    for row in items:
        for entry in [row,*row.get("children",[])]:
            entry["keyword_count"]=len(words[entry["child_asin"] or entry["parent_asin"]])


def moves(db,ctx,access,parents):
    if not access.allows("matrix:read") or not parents:
        return []
    owner={c:p for p,c in access.roster if p in parents}
    requested={c:words for c,words in db.execute("""SELECT child_asin,rank_keywords FROM w5.profiles
        WHERE store_id=%s AND child_asin=ANY(%s::text[]) AND cardinality(rank_keywords)>0""",(STORE,list(owner)))}
    pairs=histories(db,ctx,requested,movements=True)
    day=ctx["closed_through"]
    result=[]
    for c,terms in pairs.items():
        for word,series in terms.items():
            for field,label in (("organic","自然位"),("ad","广告位")):
                a,b=series[day-DAY],series[day]
                first,last=a.get(field+"_page"),b.get(field+"_page")
                if not first or not last or not (a.get(field+"_page_rank") and b.get(field+"_page_rank")):
                    continue
                if (first==1)!=(last==1):
                    result.append(dict(parent_asin=owner[c],child_asin=c,term=word,channel=label,
                                       previous=first,page=last,page_rank=b[field+"_page_rank"],day=day))
    return sorted(result,key=lambda r:(r["page"]==1,r["child_asin"],r["term"]))[:12]
