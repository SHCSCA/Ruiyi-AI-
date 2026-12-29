"""Offline projection from a verified publication. Never imported by the web reader."""
from datetime import timedelta

from v6_release import require
from w5_product_sql import ADD, FIELDS, IDENTITY, WINDOW, day_key, summed

DAY=timedelta(days=1)

EXTRACT="""
        coalesce(f.raw_payload#>>'{_matrix_v1,cvr}',f.raw_payload->>'cvr') AS rate_value,
        coalesce(f.raw_payload#>>'{_matrix_v1,afn_fulfillable_quantity}',
                 f.raw_payload->>'afn_fulfillable_quantity') AS inventory_value,
        coalesce(f.raw_payload#>>'{_matrix_v1,available_days}',f.raw_payload->>'available_days') AS dos_value
"""
_SOURCE="""
WITH wanted AS (
    SELECT * FROM unnest(%(dates)s::date[],%(source)s::text[],%(keys)s::text[]) m(day,original,bid)
), allowed AS MATERIALIZED (
    SELECT parent_asin,child_asin FROM w5.sys_scope_rule
     WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace=%(market)s
       AND scope_version=%(scope_version)s AND active
), child_rows AS (
    SELECT m.day, m.bid, f.*,
        """+EXTRACT+"""
    FROM wanted m CROSS JOIN LATERAL (
        SELECT f.* FROM v6.focus_product_daily f
         WHERE f.store_id=%(store)s AND f.scope_id=%(scope)s AND f.sid=%(sid)s
           AND f.report_date=m.day AND f.batch_id=m.original
           AND f.report_date BETWEEN %(first)s AND %(last)s AND f.captured_at<=%(cutoff)s
           AND f.currency_code='USD' AND f.source_scope='asin' OFFSET 0
    ) f JOIN allowed a USING(parent_asin,child_asin)
)
"""
_NUMBER=r"""CASE WHEN {key} ~ '^[+]?[0-9]+([.][0-9]*)?([eE][-+]?[0-9]{{1,2}})?$'
                 AND length({key})<=60 THEN {key}::numeric END"""
_STOCK=_NUMBER.format(key="inventory_value")
CHILD_SELECT=f"""
SELECT store_id,sid,%(market)s,day,bid,parent_asin,child_asin,1,
       amount,spend,ad_sales_amount,order_items,volume,impressions,clicks,ad_order_quantity,
       ads_sales_volume_quantity,natural_orders,sessions_total,page_views_total,
       CASE WHEN {_STOCK} = trunc({_STOCK}) AND {_STOCK}<9223372036854775808 THEN {_STOCK}::bigint END,
       {_NUMBER.format(key="dos_value")},
       acos,tacos,roas,ad_ctr,ad_cpc,ad_cvr,volume_cvr,{_NUMBER.format(key="rate_value")},
       left(coalesce(nullif(raw_payload->>'item_name',''),raw_payload->>'local_name'),280),
       coalesce(raw_payload->>'small_image_url' ~
         '^https://((m[.]media-amazon[.]com|images-na[.]ssl-images-amazon[.]com)/images/|image[.]distributetop[.]com/lingxing-erp/)',false),
       %(version)s
FROM child_rows
"""
_INSERT_CHILD=_SOURCE+f"""
INSERT INTO w5.dm_child_daily ({IDENTITY},{FIELDS},data_version)
"""+CHILD_SELECT
_PARENT=f"""
WITH wanted AS (
    SELECT * FROM unnest(%(dates)s::date[],%(source)s::text[],%(keys)s::text[]) m(day,original,bid)
), members AS MATERIALIZED (
    SELECT c.pacific_date,c.batch_id,c.parent_asin,w.original,count(*) AS n,
      encode(sha256(convert_to('['||string_agg(to_json(c.child_asin)::text,',' ORDER BY c.child_asin COLLATE "C")||']',
                               'UTF8')),'hex') AS member_hash,
      {summed("c",ADD)}
      FROM wanted w JOIN w5.dm_child_daily c ON c.pacific_date=w.day AND c.batch_id=w.bid
       AND c.store_id=%(store)s AND c.sid=%(sid)s AND c.marketplace=%(market)s
     GROUP BY c.pacific_date,c.batch_id,c.parent_asin,w.original
)
INSERT INTO w5.dm_parent_daily ({IDENTITY},{','.join(ADD)},sessions,page_views,data_version)
SELECT %(store)s,%(sid)s,%(market)s,m.pacific_date,m.batch_id,m.parent_asin,'',m.n,
       {','.join('m.'+col for col in ADD)}, p.sessions_total,p.page_views_total,%(version)s
FROM members m LEFT JOIN w4.parent_traffic_day p
  ON p.store_id=%(store)s AND p.sid=%(sid)s AND p.scope_id=%(scope)s AND p.report_date=m.pacific_date
 AND p.child_batch=m.original AND p.anchor_release<=%(source_id)s AND p.parent_asin=m.parent_asin
 AND p.child_count=m.n AND p.member_sha256=m.member_hash
 AND (p.order_items,p.volume,p.amount,p.spend,p.ad_sales_amount)=(m.orders,m.units,m.sales,m.spend,m.ad_sales)
"""
_STORE=f"""
WITH days AS (SELECT * FROM unnest(%(dates)s::date[],%(keys)s::text[]) m(day,bid))
INSERT INTO w5.product_store_day ({IDENTITY},{','.join(ADD)},sessions,page_views,parents,data_version)
SELECT %(store)s,%(sid)s,%(market)s,p.pacific_date,p.batch_id,'','',sum(p.child_count),
       {summed('p',(*ADD,'sessions','page_views'))},
       array_agg(p.parent_asin ORDER BY p.parent_asin), %(version)s
FROM days m JOIN w5.dm_parent_daily p ON p.pacific_date=m.day AND p.batch_id=m.bid
 AND p.store_id=%(store)s AND p.sid=%(sid)s AND p.marketplace=%(market)s
GROUP BY p.pacific_date,p.batch_id
"""


def windows(db,base,keys):
    """Only a small set of frequently requested intervals is worth storing.
    Every other interval uses indexed rows of the very same daily facts.
    """
    inserted=0
    for offset in (0,1,2,3):
        last=base["last"]-DAY*offset
        for span in (7,30,365):
            first=last-DAY*(span-1)
            if first<base["first"]:
                continue
            dates=[first+DAY*i for i in range(span)]
            batches=[keys[d] for d in dates]
            args=dict(base,a=first,b=last,dates=dates,keys=batches,span=span,
                      signature=day_key(first,batches))
            ready=db.execute("""SELECT FROM w5.product_window WHERE store_id=%(store)s
                AND pacific_date=%(b)s AND first_day=%(a)s AND batch_id=%(signature)s LIMIT 1""",args).fetchone()
            if ready is not None:
                continue
            for kind in ("parent","child"):
                inserted+=db.execute(WINDOW[kind],args).rowcount
    return inserted


def base_args(ctx):
    return dict(store=ctx["store_id"],sid=ctx["sid"],market=ctx.get("marketplace","US"),
                scope_version=ctx.get("scope_version",1),
                first=ctx["first"],last=ctx["last"],version=ctx.get("publish_id",ctx["release_id"]))


def project(db,ctx):
    """Caller holds a store publication lock and transaction. Abort on an unexpected scope or gap."""
    base=base_args(ctx)
    keys=ctx["publish_days"]
    dates=[base["first"]+i*DAY for i in range((base["last"]-base["first"]).days+1)]
    expected=db.execute("""SELECT count(*),count(DISTINCT child_asin),count(DISTINCT parent_asin)
        FROM w5.sys_scope_rule WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace=%(market)s
         AND scope_version=%(scope_version)s AND active""",
        base).fetchone()
    require(expected[0]==expected[1]>0 and expected[2]>0,"invalid_scope_members")
    ready=dict(db.execute("""SELECT pacific_date,batch_id FROM w5.product_store_day
          WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace=%(market)s
            AND (pacific_date,batch_id) IN (SELECT * FROM unnest(%(dates)s::date[],%(keys)s::text[]))""",
        dict(base,dates=dates,keys=[keys[d] for d in dates])).fetchall())
    missing=[d for d in dates if d not in ready]
    counts=dict(days_written=len(missing),children=0,parents=0,days_reused=len(ready))
    for i in range(0,len(missing),31):
        chunk=missing[i:i+31]
        params=dict(base,dates=chunk,keys=[keys[d] for d in chunk],source=[ctx["batches"][d] for d in chunk],
                    source_id=ctx.get("source_release_id",ctx["release_id"]),
                    scope=ctx["scope_id"],cutoff=ctx["published"])
        children=db.execute(_INSERT_CHILD,params).rowcount
        require(children==len(chunk)*expected[1],"incomplete_product_children")
        parents=db.execute(_PARENT,params).rowcount
        require(parents==len(chunk)*expected[2],"incomplete_product_parents")
        require(db.execute(_STORE,params).rowcount==len(chunk),"incomplete_product_days")
        counts["parents"]+=parents
        counts["children"]+=children
    counts["window_rows"]=windows(db,base,keys)
    return counts
