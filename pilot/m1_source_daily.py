"""Day windows from immutable, published rows. No display-derived zeroes or inherited prices."""
from collections import defaultdict
import re

from m1_rule import DAY, PT


def channel_days(w):
    # Include cold, release-pinned campaign days needed by the earliest 30-day replay window.
    coverage = defaultdict(dict)
    coverage_sql = """SELECT pacific_date,ad_type,complete FROM w5.ad_channel_coverage
                       WHERE store_id=%(store)s AND catalog_id=%(catalog)s
                         AND pacific_date BETWEEN %(closed)s::date-46 AND %(closed)s"""
    source = """SELECT f.store_id,f.catalog_id,f.parents,f.ad_type,f.campaign_id,f.group_id,
                 f.pacific_date,f.child_asin,f.impressions,f.clicks,f.spend,f.orders,f.sales,
                 f.parents=d.parents AS owner_ok
          FROM w5.ad_channel_day f
          JOIN w5.ad_directory d USING(store_id,catalog_id,ad_type,campaign_id,group_id)
          JOIN w5.ad_channel_coverage k USING(store_id,catalog_id,ad_type,pacific_date)
          WHERE k.complete"""
    if w.db.execute("SELECT to_regclass('w5.ad_history_daily') IS NOT NULL").fetchone()[0]:
        coverage_sql += """ UNION ALL SELECT pacific_date,ad_type,true FROM w5.ad_history_bound
                       WHERE store_id=%(store)s AND catalog_id=%(catalog)s
                         AND pacific_date BETWEEN %(closed)s::date-46 AND %(closed)s"""
        source += """ UNION ALL SELECT store_id,catalog_id,parents,ad_type,campaign_id,group_id,
                     pacific_date,child_asin,impressions,clicks,spend,orders,sales,true
                     FROM w5.ad_history_daily"""
    for d, kind, complete in w.db.execute(coverage_sql, w.args):
        coverage[d][kind] = bool(complete and coverage[d].get(kind, True))
    rows = defaultdict(dict)
    invalid = defaultdict(set)
    query = f"""WITH facts AS ({source}), aggregated AS (
       SELECT pacific_date,campaign_id,ad_type,parents,
         CASE WHEN count(impressions)=count(*) THEN sum(impressions) END AS impressions,
         CASE WHEN count(clicks)=count(*) THEN sum(clicks) END AS clicks,sum(spend) AS spend,
         CASE WHEN count(orders[n])=count(*) THEN sum(orders[n]) END AS orders,
         CASE WHEN count(sales[n])=count(*) THEN sum(sales[n]) END AS sales,
         bool_and(owner_ok) AND min(least(impressions,clicks,spend,orders[n],sales[n]))>=0 AS valid
       FROM facts CROSS JOIN LATERAL (SELECT CASE WHEN ad_type IN ('SB','SBV') THEN 3 ELSE 2 END AS n) ix
       WHERE store_id=%(store)s AND catalog_id=%(catalog)s
         AND pacific_date BETWEEN %(closed)s::date-46 AND %(closed)s
         AND (ad_type='SD' OR (group_id='' AND child_asin=''))
       GROUP BY 1,2,3,4)
       SELECT * FROM aggregated ORDER BY 1,2"""
    for d, cid, ad, parents, views, clicks, spend, orders, sales, valid in w.db.execute(query, w.args):
        if cid not in w.head or w.head[cid]["ad_type"] != ad:
            invalid[d].add(cid)
            continue
        if not parents or not set(parents) <= set(w.parents):
            raise RuntimeError("unverified_past_roster")
        if cid in rows[d] or not valid:
            invalid[d].add(cid)
            continue
        rows[d][cid] = [int(views) if views is not None else None, int(clicks) if clicks is not None else None,
                        spend, int(orders) if orders is not None else None, sales, parents]
    isolated = defaultdict(set)
    for d, cid in w.db.execute("""SELECT DISTINCT p.pacific_date,campaign_id
          FROM w5.publish_day p JOIN w5.ad_group_hour_issue i
               USING(store_id,sid,marketplace,pacific_date,batch_id)
          WHERE p.store_id=%(store)s AND p.release_id=%(release)s AND p.domain='ads'
            AND p.pacific_date=%(day)s""", w.args):
        isolated[d].add(cid)
    for offset in range(47):
        d = w.closed - offset*DAY
        w.put("daily", "campaigns", d, dict(rows=rows[d], coverage=coverage[d],
                                            invalid=sorted(invalid[d])))
    if w.day > w.closed:
        w.put("isolation", "campaigns", w.day, dict(isolated=sorted(isolated[w.day])))


def _live_rank(day,observed):
    """Only an observation taken the next Pacific day can enter a live comparison."""
    return observed.astimezone(PT).date()==day+DAY


def _rank_source_guard(tracked,queries):
    # No source reservation exists for W20 daily slots. Once a reservation
    # exists for this exact slot and word, another RPC cannot stand in for it.
    return ("""
           AND NOT EXISTS (SELECT FROM w4.xiyou_rank_attempt x
              WHERE (x.store_id,x.marketplace,x.slot,x.child_asin,x.keyword)=
                    (r.store_id,r.marketplace,r.slot,r.child_asin,r.keyword)
                AND (x.lane<>'rolling' OR x.report_day<>r.report_day OR
                     NOT EXISTS(SELECT FROM w4.xiyou_cost y
                      WHERE (y.store_id,y.marketplace,y.slot,y.ordinal)=
                            (x.store_id,x.marketplace,x.slot,x.ordinal)
                        AND y.operation='rank' AND y.result='ok' AND y.credits IN (0,1))))""" if tracked else "") + ("""
           AND NOT EXISTS (SELECT FROM w5.keyword_rank_query q
              WHERE (q.store_id,q.batch_id,q.child_asin,q.keyword,q.pacific_date)=
                    (k.store_id,k.batch_id,k.child_asin,k.keyword,k.pacific_date)
                AND q.origin NOT IN ('daily','rolling'))""" if queries else "")


def rank_days(w):
    """A rank must match the actual daily cache row, not a trend import sharing its last date."""
    if w.args["rank_cut"] is None or not any(w.watch.values()):
        return
    if w.db.execute("SELECT to_regclass('w4.xiyou_keyword_rank_cache') IS NOT NULL").fetchone() != (True,):
        return
    from w5_rank_project import _features
    guard=_rank_source_guard(*_features(w.db))
    rows = defaultdict(list)
    query = """SELECT DISTINCT k.pacific_date,k.child_asin,k.keyword,k.observed_at,k.organic_page,
                  k.organic_page_rank,k.ad_page,k.ad_page_rank
          FROM w5.publish_day p JOIN w5.keyword_rank k USING(store_id,sid,marketplace,pacific_date,batch_id)
          JOIN w4.xiyou_keyword_rank_cache r
            ON r.store_id=k.store_id AND r.marketplace=k.marketplace AND r.keyword=k.keyword
              AND r.child_asin=k.child_asin AND r.report_day=k.pacific_date
              AND r.observed_at=k.observed_at AND r.status=k.status
              AND (r.organic,r.advertising) IS NOT DISTINCT FROM (k.organic,k.advertising)
              AND (r.organic_page,r.organic_page_rank,r.ad_page,r.ad_page_rank)
                    IS NOT DISTINCT FROM (k.organic_page,k.organic_page_rank,k.ad_page,k.ad_page_rank)
         WHERE p.store_id=%(store)s AND p.domain='xiyou' AND p.release_id=%(release)s
           AND k.pacific_date BETWEEN %(closed)s::date-29 AND %(closed)s
           AND k.status='ranked' AND r.slot<=%(rank_cut)s
           AND NOT EXISTS(SELECT FROM w4.xiyou_rank_backfill b
              WHERE (b.store_id,b.marketplace,b.slot,b.child_asin,b.keyword)
                  =(r.store_id,r.marketplace,r.slot,r.child_asin,r.keyword) AND b.through_day=r.report_day)
           AND EXISTS(SELECT FROM w4.xiyou_cost c
              WHERE (c.store_id,c.marketplace,c.slot)=(r.store_id,r.marketplace,r.slot)
                AND c.operation='rank' AND c.result='ok')
         """ + guard + " ORDER BY 1,2,3"
    for d, child, word, observed, op, opr, ap, apr in w.db.execute(query, w.args):
        if child not in w.roster or word not in w.watch.get(child, ()):
            continue
        if not _live_rank(d,observed):
            continue
        rows[d].append([child, w.roster[child], word, op, opr, ap, apr, str(observed)])
    for offset in range(30):
        d = w.closed - offset*DAY
        w.put("ranks", "daily", d, dict(rows=rows[d]))


def _members(w):
    allowed = defaultdict(dict)
    for day, c, g, parents, asins, active in w.db.execute("""
           SELECT x.pacific_date,x.campaign_id,x.group_id,x.parents,x.asins,x.active_asins
           FROM w5.term_group_proof x JOIN w5.term_day_proof t
                    USING(store_id,sid,marketplace,release_id,pacific_date)
           WHERE x.store_id=%(store)s AND x.release_id=%(release)s AND t.complete
             AND x.pacific_date BETWEEN %(closed)s::date-42 AND %(closed)s""", w.args):
        if active and set(active) <= set(asins) <= w.roster.keys() and {w.roster[a] for a in asins} == set(parents):
            allowed[day][c+"/"+g] = [sorted(parents), sorted(asins)]
    return allowed


def _negatives(w):
    groups = defaultdict(dict)
    # An enabled list only proves absence when both the campaign and group were visible.
    for d, c, g, parents, wide in w.db.execute("""SELECT p.pacific_date,g.campaign_id,g.group_id,
                   g.parents,g.campaign_parents FROM w5.publish_day p
              JOIN w5.dm_ad_group_daily g USING(store_id,sid,marketplace,pacific_date,batch_id)
          WHERE p.store_id=%(store)s AND p.release_id=%(release)s AND p.domain='ads'
            AND p.pacific_date BETWEEN %(closed)s::date-29 AND %(closed)s
            AND g.negative_complete AND cardinality(g.campaign_parents)>0""", w.args):
        if set(parents) <= set(wide) <= set(w.parents):
            groups[d][c+"/"+g] = [sorted(wide), []]
    for d, c, g, label, match in w.db.execute("""SELECT p.pacific_date,n.campaign_id,n.group_id,
                n.label,n.match_type FROM w5.publish_day p
              JOIN w5.ad_negative_day n USING(store_id,sid,marketplace,pacific_date,batch_id)
             WHERE p.store_id=%(store)s AND p.release_id=%(release)s AND p.domain='ads'
               AND p.pacific_date BETWEEN %(closed)s::date-29 AND %(closed)s
               AND n.kind='否定关键词' ORDER BY 1,2,3,4,5""", w.args):
        group = groups[d].get(c+"/"+g)
        if group:
            if not label or match not in ("精准否定", "词组否定") or "受限商品" in label:
                groups[d].pop(c+"/"+g)
            else:
                group[1].append([match, label])
    return groups


def term_days(w):
    from w12_term_scope import MASKED
    members = _members(w)
    negatives = _negatives(w)
    complete = {d for d, in w.db.execute("""SELECT pacific_date FROM w5.term_day_proof
                   WHERE store_id=%(store)s AND release_id=%(release)s AND complete
                     AND pacific_date BETWEEN %(closed)s::date-42 AND %(closed)s""", w.args)}
    reported = defaultdict(set)
    for d,c,g in w.db.execute("""SELECT p.pacific_date,g.campaign_id,g.group_id FROM w5.publish_day p
              JOIN w5.dm_ad_group_daily g USING(store_id,sid,marketplace,pacific_date,batch_id)
              WHERE p.store_id=%(store)s AND p.release_id=%(release)s AND p.domain='ads'
                AND p.pacific_date BETWEEN %(closed)s::date-42 AND %(closed)s""",w.args):
        reported[d].add(c+"/"+g)
    rows = defaultdict(list)
    # Full published-history first appearance at exact raw spelling and case.
    sql = """WITH sliced AS (
        SELECT t.campaign_id,t.group_id,t.term,t.pacific_date,t.clicks,t.spend,
               t.orders[2] AS orders,t.sales[2] AS sales
          FROM w5.publish_day p
          JOIN w5.dm_search_term_daily t USING(store_id,sid,marketplace,pacific_date,batch_id)
          JOIN w5.dm_ad_group_daily g USING(store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id)
          JOIN w5.term_group_proof x USING(store_id,sid,marketplace,pacific_date,release_id,campaign_id,group_id)
         WHERE p.store_id=%(store)s AND p.release_id=%(release)s AND p.domain='ads'
           AND t.target_kind<>'masked_product' AND t.term<>%(mask)s
           AND g.asins <@ %(children)s::text[] AND g.active_asins <@ g.asins
           AND x.asins <@ %(children)s::text[] AND cardinality(x.active_asins)>0
      ), totals AS (
        SELECT campaign_id,group_id,term,pacific_date,
          min(pacific_date) OVER(PARTITION BY campaign_id,group_id,term) AS first_day,
          CASE WHEN count(clicks)=count(*) AND min(clicks)>=0 THEN sum(clicks) END AS clicks,
          CASE WHEN count(spend)=count(*) AND min(spend)>=0 THEN sum(spend) END AS spend,
          CASE WHEN count(orders)=count(*) AND min(orders)>=0 THEN sum(orders) END AS orders,
          CASE WHEN count(sales)=count(*) AND min(sales)>=0 THEN sum(sales) END AS sales
        FROM sliced GROUP BY 1,2,3,4)
      SELECT * FROM totals WHERE pacific_date BETWEEN %(closed)s::date-42 AND %(closed)s
      ORDER BY 4,1,2,3"""
    for c, g, term, day, first, clicks, spend, orders, sales in w.db.execute(
            sql, dict(w.args, children=sorted(w.roster), mask=MASKED)):
        if not term or "受限商品" in term or re.search(r"(?i)\bb[0-9][a-z0-9]{8}\b", term):
            continue
        if c+"/"+g not in members[day]:
            continue
        if clicks is None or orders is None or min(clicks, orders) < 0:
            clicks = orders = None
        else:
            clicks, orders = int(clicks), int(orders)
        rows[day].append([c, g, term, str(first), clicks, spend, orders, sales])
    for offset in range(43):
        day = w.closed - offset*DAY
        w.put("terms", "groups", day, dict(rows=rows[day], members=members[day], negatives=negatives[day],
                                           complete=day in complete, reported=sorted(reported[day])))
