"""Version-bound W4 keyword history. Never combine channels across observations."""
from collections import defaultdict
from datetime import timedelta, timezone
from hashlib import sha256
import json
from typing import NamedTuple


DAY = timedelta(days=1)


def _features(db):
    return db.execute("""SELECT to_regclass('w4.xiyou_rank_attempt') IS NOT NULL,
              to_regclass('w5.keyword_rank_query') IS NOT NULL""").fetchone()


def watermark(db,ctx):
    store,market,end=ctx["store_id"],ctx["marketplace"],ctx["closed_through"]
    row=db.execute("""SELECT max(slot),count(*),max(recorded_at)
        FROM w4.xiyou_cost WHERE store_id=%s AND marketplace=%s AND recorded_at<=transaction_timestamp()""",
        (store,market)).fetchone()
    tracked,queries=_features(db)
    marker=["coherent-2",str(end),tracked,queries,*map(str,row)]
    # The same four-hour slot can receive additional, independently committed repairs.
    # A reservation without its cost and cache does not constitute an observation.
    if tracked:
        refs=db.execute("""SELECT a.slot,a.ordinal,a.child_asin,a.keyword,a.report_day,a.lane,a.attempt,
                c.result,c.recorded_at,r.observed_at,r.status
            FROM w4.xiyou_rank_attempt a JOIN w4.xiyou_keyword_rank_cache r
              USING(store_id,marketplace,slot,child_asin,keyword,report_day)
            JOIN w4.xiyou_cost c USING(store_id,marketplace,slot,ordinal)
           WHERE a.store_id=%s AND a.marketplace=%s AND a.report_day BETWEEN %s AND %s
             AND c.operation='rank' AND c.recorded_at<=transaction_timestamp()
           ORDER BY a.slot,a.ordinal,a.child_asin COLLATE "C",a.keyword COLLATE "C" """,
                        (store,market,end-29*DAY,end)).fetchall()
        marker.append(_hash(refs).hex())
    return row[0],marker


def _hash(values):
    def wire(v):
        if hasattr(v,"astimezone"):
            return v.astimezone(timezone.utc).isoformat()
        return str(v)
    return sha256(json.dumps(values,separators=(",",":"),default=wire).encode()).digest()


class Observation(NamedTuple):
    at: object
    status: str
    organic: int | None
    advertising: int | None
    op: int | None
    opr: int | None
    ap: int | None
    apr: int | None
    origin: str
    slot: object
    ordinal: int | None

    @property
    def mask(self):
        # A page/position pair is an indivisible fact in addition to the channel total.
        if self.status!="ranked":
            return 0
        mask=0
        for bit,total,page,within in ((1,self.organic,self.op,self.opr),(4,self.advertising,self.ap,self.apr)):
            if total and total>0:
                mask|=bit
            if page is not None or within is not None:
                if not (mask&bit and page and page>0 and within and within>0):
                    return 0
                mask|=bit*2
        return mask


def select(rows,previous=None):
    """Return a complete winning observation and the latest actual query separately.

    Incomparable partial observations never overwrite one another. Preserve the
    previously published positive if still evidenced, including at the upgrade boundary.
    """
    def order(r):
        return (r.at, r.mask.bit_count(), bool(r.organic), r.origin, r.slot or r.at,
                r.ordinal if r.ordinal is not None else -1)
    latest=max((r for r in rows if r.origin not in ("legacy","retained")),key=order,default=None)
    ranked=sorted((r for r in rows if r.mask),key=order,reverse=True)
    selected=next((r for r in ranked if r[:8]==previous),None)
    if not selected and ranked:
        # First valid observation establishes the protected channels. At a tie,
        # prefer the richest record and then the natural channel.
        earliest=ranked[-1].at
        selected=next(r for r in ranked if r.at==earliest)
    if selected:
        for r in reversed(ranked):
            if r.mask & selected.mask == selected.mask and (r.at>=selected.at or r.mask!=selected.mask):
                selected=r
    elif latest:
        selected=latest._replace(status="failed" if latest.status=="failed" else "unobserved",
                                 organic=None,advertising=None,op=None,opr=None,ap=None,apr=None)
    return selected,latest


_DAILY="""
 SELECT p.parent_asin,r.child_asin,r.keyword,r.report_day,r.observed_at,r.status,
        r.organic,r.advertising,r.organic_page,r.organic_page_rank,r.ad_page,r.ad_page_rank,
        {origin},r.slot,{ordinal}
   FROM w4.xiyou_keyword_rank_cache r JOIN people p USING(child_asin)
   {joins}
  WHERE r.store_id=%(store)s AND r.marketplace=%(market)s AND r.slot<=%(cutoff)s
    AND r.report_day BETWEEN %(first)s AND %(last)s AND r.observed_at<=transaction_timestamp()
    {proof}
    AND NOT EXISTS (SELECT FROM w4.xiyou_rank_backfill b
      WHERE (b.store_id,b.marketplace,b.child_asin,b.keyword,b.slot,b.through_day)=
            (r.store_id,r.marketplace,r.child_asin,r.keyword,r.slot,r.report_day)
        AND EXISTS (SELECT FROM w4.xiyou_rank_trend_days t
          WHERE (t.store_id,t.marketplace,t.child_asin,t.keyword,t.report_day,t.observed_at)=
                (r.store_id,r.marketplace,r.child_asin,r.keyword,r.report_day,r.observed_at)))
"""


def _daily(tracked):
    if not tracked:
        return _DAILY.format(origin="'daily'::text",ordinal="NULL::int",joins="",proof="")
    return _DAILY.format(origin="coalesce(a.lane,'daily')",ordinal="a.ordinal",joins="""
        LEFT JOIN w4.xiyou_rank_attempt a ON
             (a.store_id,a.marketplace,a.child_asin,a.keyword,a.slot)=
             (r.store_id,r.marketplace,r.child_asin,r.keyword,r.slot)
        LEFT JOIN w4.xiyou_cost c ON c.store_id=a.store_id AND c.marketplace=a.marketplace
             AND c.slot=a.slot AND c.ordinal=a.ordinal AND c.operation='rank'""",proof="""
        AND (a.slot IS NULL OR (a.report_day=r.report_day AND c.recorded_at<=transaction_timestamp()
             AND c.result=CASE WHEN r.status='failed' THEN 'failed' ELSE 'ok' END
             AND (r.status='failed' OR c.credits IN (0,1))
             AND r.observed_at>=a.slot AND r.observed_at<a.slot+interval '4 hours'))""")


def _inputs(db,params,tracked):
    # Legacy facts are eligible only within one timestamp and import, never maxima
    # of independent channel revisions. A legacy total cannot supply a page number.
    stmt="""WITH people AS (
        SELECT parent_asin,child_asin FROM w5.sys_scope_rule WHERE store_id=%(store)s AND active
          AND sid=%(sid)s AND marketplace=%(market)s AND scope_version=%(scope)s
    ) """+_daily(tracked)+"""
    UNION ALL
    SELECT p.parent_asin,r.child_asin,r.keyword,r.report_day,r.observed_at,r.status,
           r.organic,r.advertising,r.organic_page,r.organic_page_rank,r.ad_page,r.ad_page_rank,
           'trend',b.slot,b.ordinal
      FROM w4.xiyou_rank_trend_days r JOIN people p USING(child_asin)
      JOIN w4.xiyou_rank_backfill b USING(store_id,marketplace,child_asin,keyword)
      JOIN w4.xiyou_cost c USING(store_id,marketplace,slot,ordinal)
     WHERE r.store_id=%(store)s AND r.marketplace=%(market)s AND b.slot<=%(cutoff)s
       AND c.operation='rank' AND c.result='ok' AND c.recorded_at<=transaction_timestamp()
       AND r.report_day BETWEEN b.through_day-29 AND b.through_day
       AND r.report_day BETWEEN %(first)s AND %(last)s AND r.observed_at<=transaction_timestamp()
    UNION ALL
    SELECT p.parent_asin,r.child_asin,r.keyword,r.snapshot_date,r.observed_at,'ranked',
           max(r.total_rank) FILTER (WHERE r.rank_type='organic'),
           max(r.total_rank) FILTER (WHERE r.rank_type='advertising'),
           NULL::int,NULL::int,NULL::int,NULL::int,'legacy',NULL::timestamptz,NULL::int
      FROM v6.dwd_rank_observation r JOIN people p USING(child_asin)
     WHERE r.store_id=%(store)s AND r.marketplace=%(market)s AND r.total_rank>0
       AND r.snapshot_date BETWEEN %(first)s AND %(last)s AND r.observed_at<=transaction_timestamp()
       AND EXISTS (SELECT FROM v6.sys_term_seed WHERE store_id=%(store)s AND sid=%(sid)s
                     AND sources->>'ranks' IS NOT NULL)
     GROUP BY 1,2,3,4,5,coalesce(to_jsonb(r)->>'legacy_batch',r.rank_type)
    """
    grouped=defaultdict(list)
    for parent,child,word,day,*source in db.execute(stmt,params):
        grouped[parent,child,word,day].append(Observation(*source))
    return grouped


def _previous(db,params,queries):
    # Only a positive in the current, signed W5 calendar for this exact scope may
    # survive loss of an upstream archive. It never becomes a fresh daily receipt.
    extra=",q.query_at,q.query_ref,q.source_ref" if queries else ",NULL,NULL,NULL"
    join="""LEFT JOIN w5.keyword_rank_query q
           ON (q.store_id,q.sid,q.marketplace,q.parent_asin,q.child_asin,q.keyword,q.pacific_date,q.batch_id)=
              (k.store_id,k.sid,k.marketplace,k.parent_asin,k.child_asin,k.keyword,k.pacific_date,k.batch_id)
         """ if queries else ""
    stmt=f"""
        SELECT k.parent_asin,k.child_asin,k.keyword,k.pacific_date,k.observed_at,k.status,
               k.organic,k.advertising,k.organic_page,k.organic_page_rank,k.ad_page,k.ad_page_rank,k.batch_id{extra}
          FROM w5.publish_manifest m JOIN w5.publish_day d USING(store_id,sid,marketplace,release_id)
          JOIN w5.keyword_rank k USING(store_id,sid,marketplace,pacific_date,batch_id)
          {join}
         WHERE m.store_id=%(store)s AND m.sid=%(sid)s AND m.marketplace=%(market)s
           AND m.scope_version=%(scope)s AND m.head AND d.domain='xiyou'
           AND m.published_at<=transaction_timestamp() AND k.observed_at<=transaction_timestamp()
           AND k.status='ranked' AND k.pacific_date BETWEEN %(first)s AND %(last)s
           AND EXISTS(SELECT FROM w5.sys_scope_rule a WHERE a.active
               AND (a.store_id,a.sid,a.marketplace,a.scope_version,a.parent_asin,a.child_asin)=
                   (m.store_id,m.sid,m.marketplace,m.scope_version,k.parent_asin,k.child_asin))"""
    return {tuple(row[:4]):Published(tuple(row[4:12]),*row[12:]) for row in db.execute(stmt,params)}


class Published(NamedTuple):
    values: tuple
    batch: str
    query_at: object
    query_ref: bytes | None
    source_ref: bytes | None


def _choose(values,prior):
    baseline=None
    if prior:
        baseline=prior.values
        if not any(r[:8]==baseline for r in values):
            # A legacy fallback could once merge two different observation times.
            # When the raw rows expose that conflict, never re-issue the synthetic pair.
            old=Observation(*baseline,"retained",None,None)
            mixed=old.mask==5 and any(v.origin=="legacy" for v in values)
            if old.mask and not mixed:
                values=[*values,old]
    return select(values,baseline)


def _publish(db,params,tracked,queries):
    prior=_previous(db,params,queries)
    ranks,extra=[],[]
    incoming=_inputs(db,params,tracked)
    for key in sorted(incoming.keys() | prior.keys()):
        previous=prior.get(key)
        chosen,attempt=_choose(incoming.get(key,[]),previous)
        if not chosen:
            continue
        base=(params["store"],params["sid"],params["market"],*key,params["batch"])
        ranks.append((*base,*chosen[:8],params["head"]))
        if queries:
            ref=_hash((base[:7],chosen))
            if chosen.origin=="retained":
                ref=previous.source_ref or _hash((base[:7],previous.batch,chosen))
            last=_hash((base[:7],attempt)) if attempt else None
            at=attempt.at if attempt else None
            if previous and previous.query_at and (not at or previous.query_at>at):
                at,last=previous.query_at,previous.query_ref
            extra.append((*base,at,last,chosen.origin,ref))
    with db.cursor() as cur:
        if ranks:
            cur.executemany("""INSERT INTO w5.keyword_rank
                  (store_id,sid,marketplace,parent_asin,child_asin,keyword,pacific_date,batch_id,
                   observed_at,status,organic,advertising,organic_page,organic_page_rank,
                   ad_page,ad_page_rank,data_version)
                 VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",ranks)
        if extra:
            cur.executemany("""INSERT INTO w5.keyword_rank_query
                  (store_id,sid,marketplace,parent_asin,child_asin,keyword,pacific_date,batch_id,
                   query_at,query_ref,origin,source_ref)
                 VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",extra)
    return len(ranks)


def project(db,ctx):
    store=ctx["store_id"]
    batch=ctx["rank_key"]
    if db.execute("""SELECT 1 FROM w5.publish_day WHERE domain='xiyou' AND store_id=%s
        AND batch_id=%s AND release_id<>%s LIMIT 1""",(store,batch,ctx["publish_id"])).fetchone():
        return {"reused":True}
    params=dict(store=store,sid=ctx["sid"],market=ctx["marketplace"],cutoff=ctx["rank_cutoff"],
                head=ctx["publish_id"],batch=batch,scope=ctx["scope_version"],
                first=ctx["closed_through"]-timedelta(days=29),last=ctx["closed_through"])
    tracked,queries=_features(db)
    n=_publish(db,params,tracked,queries)
    bids=db.execute("""INSERT INTO w5.keyword_bid(store_id,sid,marketplace,keyword,batch_id,status,cpc,
                      min_bid,max_bid,aba,weekly,difficulty,period_start,period_end,observed_at,data_version)
        SELECT DISTINCT ON(keyword) store_id,%(sid)s,marketplace,keyword,%(batch)s,status,cpc,min_bid,
               max_bid,aba,weekly,difficulty,period_start,period_end,observed_at,%(head)s
          FROM w4.xiyou_keyword_bid_cache WHERE store_id=%(store)s AND marketplace=%(market)s
           AND slot<=%(cutoff)s ORDER BY keyword,slot DESC""",params).rowcount
    return dict(ranks=n,bids=bids)
