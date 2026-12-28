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
 SELECT r.keyword,r.pacific_date,r.status,r.organic,r.advertising,r.observed_at
   FROM w5.publish_day d JOIN w5.keyword_rank r ON d.store_id=r.store_id AND d.sid=r.sid
     AND d.marketplace=r.marketplace AND r.pacific_date=d.pacific_date AND r.batch_id=d.batch_id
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


def history(db,ctx,asin,words):
    last=ctx["closed_through"]
    first=last-timedelta(days=29)
    data={w:{d:dict(day=d,status="unobserved",organic=None,advertising=None,observed_at=None)
             for d in days(first,last)} for w in words}
    if words:
        db.execute("SELECT set_config('w5.selected_child',%s,true)",(asin,))
        args=(ctx["store_id"],ctx["release_id"],asin,words,first,last)
        for w,d,status,natural,ad,at in db.execute(_OBS,args):
            data[w][d]=dict(day=d,status=status,organic=natural,advertising=ad,observed_at=at)
    return data
