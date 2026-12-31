"""Rank/price projections are immutable and selected through the approved combination."""
from datetime import timedelta
from w4_filters import days

_BID="""
 SELECT b.keyword,b.status,b.cpc,b.min_bid,b.max_bid,b.aba,b.weekly,b.difficulty,b.period_start,
        b.period_end,b.observed_at,b.observed_at<transaction_timestamp()-interval '4 hours'
   FROM w5.publish_manifest m JOIN w5.publish_day d ON d.store_id=m.store_id
      AND d.release_id=m.release_id AND d.domain='xiyou' AND d.pacific_date=m.last_day
   JOIN w5.keyword_bid b ON b.store_id=d.store_id AND b.sid=d.sid AND b.marketplace=d.marketplace
      AND b.batch_id=d.batch_id
  WHERE m.store_id=%s AND m.release_id=current_setting('w5.release',true)::bigint
     AND b.keyword=ANY(%s::text[])
"""
_OBS="""
 SELECT r.keyword,r.pacific_date,r.status,r.organic,r.advertising,r.observed_at,
        r.organic_page,r.organic_page_rank,r.ad_page,r.ad_page_rank{extra}
   FROM w5.publish_day d JOIN w5.keyword_rank r ON d.store_id=r.store_id AND d.sid=r.sid
     AND d.marketplace=r.marketplace AND r.pacific_date=d.pacific_date AND r.batch_id=d.batch_id
   {provenance}
  WHERE d.store_id=%s AND d.release_id=%s AND d.domain='xiyou' AND r.child_asin=%s
    AND r.keyword=ANY(%s::text[]) AND d.pacific_date BETWEEN %s AND %s
"""


def bids(db,store,words):
    terms=sorted({w.strip().casefold() for w in words if w and len(w)<=160 and w.isprintable()})
    if not terms or store!="GOTONOVO-US":
        return {}
    db.execute("SELECT set_config('w5.keywords',%s,true)",(chr(31).join(terms),))
    return {w:dict(status=status,cpc=value,low=low,high=high,aba=aba,weekly=weekly,difficulty=diff,
                   period_start=first,period_end=last,observed_at=at,stale=old)
            for w,status,value,low,high,aba,weekly,diff,first,last,at,old in db.execute(_BID,(store,terms))}


_JOIN="""LEFT JOIN w5.keyword_rank_query q
        ON (q.store_id,q.sid,q.marketplace,q.parent_asin,q.child_asin,q.keyword,q.pacific_date,q.batch_id)=
           (r.store_id,r.sid,r.marketplace,r.parent_asin,r.child_asin,r.keyword,r.pacific_date,r.batch_id)"""


def history(db,ctx,asin,words,*,movements=False):
    last=ctx["closed_through"]
    first=last-timedelta(days=29)
    normalized={w:w.strip().lower() for w in words}
    data={w:{d:dict(day=d,status="unobserved",organic=None,advertising=None,observed_at=None,query_at=None,
                   organic_page=None,organic_page_rank=None,ad_page=None,ad_page_rank=None)
             for d in days(first,last)} for w in set(normalized.values())}
    if words:
        db.execute("SELECT set_config('w5.selected_child',%s,true)",(asin,))
        args=(ctx["store_id"],ctx.get("base_id",ctx["release_id"]),asin,list(data),first,last)
        extended=db.execute("SELECT to_regclass('w5.keyword_rank_query') IS NOT NULL").fetchone()==(True,)
        query=_OBS.format(extra=",q.query_at,q.origin" if extended else "",
                          provenance=_JOIN if extended else "")
        for w,d,status,natural,ad,at,op,opr,ap,apr,*meta in db.execute(query,args):
            origin=meta[1] if meta else None
            queried=meta[0] if origin else at
            if movements:
                from v6_metrics import PT
                if origin in ("repair","trend","legacy","retained") or at.astimezone(PT).date()!=d+timedelta(days=1):
                    continue
            # Historic W20 negatives lack an explicit confirmation signal.
            if status=="unranked":
                status="unobserved"
            data[w][d]=dict(day=d,status=status,organic=natural,advertising=ad,observed_at=at,
                            query_at=queried,organic_page=op,organic_page_rank=opr,ad_page=ap,ad_page_rank=apr)
    return {key:data[term] for key,term in normalized.items()}


def histories(db,ctx,bindings,*,movements=False):
    """Read each authorized child in the caller's single role-filtered release snapshot."""
    return {asin:history(db,ctx,asin,words,movements=movements) for asin,words in bindings.items()}
