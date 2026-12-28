"""Compact, version-bound W4 keyword observations. No supplier calls."""
from datetime import timedelta
from v6_release import require


def watermark(db,ctx):
    row=db.execute("""SELECT max(slot), count(*),max(recorded_at)
        FROM w4.xiyou_cost WHERE store_id=%s AND marketplace=%s AND recorded_at<=transaction_timestamp()""",
        (ctx["store_id"],ctx["marketplace"])).fetchone()
    return row[0],list(map(str,row))


def project(db,ctx):
    store=ctx["store_id"]
    batch=ctx["rank_key"]
    if db.execute("""SELECT 1 FROM w5.publish_day WHERE domain='xiyou' AND store_id=%s
        AND batch_id=%s AND release_id<>%s LIMIT 1""",(store,batch,ctx["publish_id"])).fetchone():
        return {"reused":True}
    params=dict(store=store,sid=ctx["sid"],market=ctx["marketplace"],cutoff=ctx["rank_cutoff"],
                head=ctx["publish_id"],batch=batch,scope=ctx["scope_version"],
                first=ctx["closed_through"]-timedelta(days=29),last=ctx["closed_through"])
    n=db.execute("""
        WITH people AS (
            SELECT parent_asin,child_asin FROM w5.sys_scope_rule WHERE store_id=%(store)s AND active
            AND sid=%(sid)s AND marketplace=%(market)s AND scope_version=%(scope)s
        ), old AS (
          SELECT DISTINCT ON (r.child_asin,r.keyword,r.snapshot_date,r.rank_type)
                 p.parent_asin,r.child_asin,r.keyword,r.snapshot_date,r.rank_type,r.total_rank,r.observed_at
            FROM v6.dwd_rank_observation r JOIN people p USING(child_asin)
            WHERE store_id=%(store)s AND marketplace=%(market)s
            AND r.snapshot_date BETWEEN %(first)s AND %(last)s
            AND EXISTS (SELECT FROM v6.sys_term_seed WHERE store_id=%(store)s AND sid=%(sid)s
                         AND sources->>'ranks' IS NOT NULL)
            ORDER BY r.child_asin,r.keyword,r.snapshot_date,r.rank_type,r.observed_at DESC
        ), fresh AS (
          SELECT DISTINCT ON (r.child_asin,r.keyword,r.report_day)
                 p.parent_asin,r.child_asin,r.keyword,r.report_day,r.observed_at,r.status,r.organic,r.advertising
            FROM w4.xiyou_keyword_rank_cache r JOIN people p USING(child_asin)
            WHERE r.store_id=%(store)s AND r.marketplace=%(market)s AND r.slot<=%(cutoff)s
              AND r.report_day BETWEEN %(first)s AND %(last)s
            ORDER BY r.child_asin,r.keyword,r.report_day,r.slot DESC
        ), merged AS (
          SELECT * FROM fresh
          UNION ALL
          SELECT parent_asin,child_asin,keyword,snapshot_date,max(observed_at),'ranked',
                 max(total_rank) FILTER (WHERE rank_type='organic'),
                 max(total_rank) FILTER (WHERE rank_type='advertising')
            FROM old o WHERE NOT EXISTS (SELECT 1 FROM fresh f
             WHERE (f.child_asin,f.keyword,f.report_day)=(o.child_asin,o.keyword,o.snapshot_date))
            AND total_rank IS NOT NULL GROUP BY 1,2,3,4
        ) INSERT INTO w5.keyword_rank
          (store_id,sid,marketplace,parent_asin,child_asin,keyword,pacific_date,batch_id,observed_at,
           status,organic,advertising,data_version)
          SELECT %(store)s,%(sid)s,%(market)s,parent_asin,child_asin,keyword,report_day,
                 %(batch)s,observed_at,status,organic,advertising,%(head)s FROM merged
    """,params).rowcount
    bids=db.execute("""INSERT INTO w5.keyword_bid(store_id,sid,marketplace,keyword,batch_id,status,cpc,
                      min_bid,max_bid,aba,weekly,difficulty,period_start,period_end,observed_at,data_version)
        SELECT DISTINCT ON(keyword) store_id,%(sid)s,marketplace,keyword,%(batch)s,status,cpc,min_bid,
               max_bid,aba,weekly,difficulty,period_start,period_end,observed_at,%(head)s
          FROM w4.xiyou_keyword_bid_cache WHERE store_id=%(store)s AND marketplace=%(market)s
           AND slot<=%(cutoff)s ORDER BY keyword,slot DESC""",params).rowcount
    return dict(ranks=n,bids=bids)
