"""Synthetic isolated product cohort. Requires a separate socket-only test cluster."""
from w5_product_project import _STORE,base_args,windows
from w5_product_sql import ADD,IDENTITY,summed

_INPUT="""
WITH roster AS MATERIALIZED (
    SELECT parent_asin,child_asin,row_number() OVER (ORDER BY child_asin) AS i
      FROM w5.sys_scope_rule WHERE store_id=%(store)s AND marketplace=%(market)s AND sid=%(sid)s AND active
        AND scope_version=%(scope_version)s
), frames AS (
    SELECT day, bid, p.parent_asin,p.child_asin,
           ((m.day-%(first)s::date)*89+p.i*29+%(seed)s) AS z
      FROM unnest(%(dates)s::date[],%(keys)s::text[]) m(day,bid)
      CROSS JOIN roster p
), calculated AS (
    SELECT *, ((z%%39)+1)*1.37 AS amount,(z%%53)*0.03 AS cost,(z%%37)*0.85 AS revenue,
           z%%4 AS units,z%%36 AS clicks,(z%%1024)+80 AS impressions
      FROM frames
)
"""
_CHILD=_INPUT+f"""
INSERT INTO w5.dm_child_daily ({IDENTITY},{','.join(ADD)},sessions,page_views,dos,
      acos,tacos,roas,ctr,cpc,ad_cvr,volume_cvr,cvr,title,has_image,data_version)
SELECT %(store)s,%(sid)s,%(market)s,day,bid,parent_asin,child_asin,1,
       amount,cost,revenue,units,units+1,impressions,clicks,units%%2,units%%2,units-units%%2,20+units,
       clicks+1,clicks+10,25,round(cost/nullif(revenue,0),5),round(cost/amount,5),round(revenue/nullif(cost,0),5),
       round(clicks::numeric/impressions,5),round(cost/nullif(clicks,0),5),
       round((units%%2)::numeric/nullif(clicks,0),5),round((units+1)::numeric/(clicks+1),5),
       round(units::numeric/(clicks+1),5),'Fixture '||child_asin,false,%(version)s
FROM calculated ORDER BY day,parent_asin,child_asin
"""
_PARENT=f"""
INSERT INTO w5.dm_parent_daily ({IDENTITY},{','.join(ADD)},sessions,page_views,data_version)
SELECT %(store)s,%(sid)s,%(market)s,pacific_date,batch_id,parent_asin,'',count(*),
       {summed('d',ADD)},sum(sessions),sum(page_views),%(version)s
FROM w5.dm_child_daily d WHERE d.store_id=%(store)s AND d.sid=%(sid)s AND d.marketplace=%(market)s
GROUP BY pacific_date,batch_id,parent_asin
"""


def populate(db,ctx):
    name,port,network=db.execute("SELECT current_database(),current_setting('port')::int,inet_server_addr()").fetchone()
    if not name.startswith("test_") or port in (5432,55471) or network is not None:
        raise RuntimeError("separate W5 fixture socket required")
    params=dict(base_args(ctx),seed=ctx.get("seed",20261228))
    pins=dict(db.execute("""SELECT pacific_date,batch_id FROM w5.publish_day
       WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace=%(market)s AND domain='product'
       AND release_id=%(version)s ORDER BY pacific_date""",params))
    if len(pins)!=365 or db.execute("SELECT count(*) FROM w5.dm_child_daily").fetchone()!=(0,):
        raise RuntimeError("empty 365-day fixture required")
    params.update(dates=sorted(pins),keys=[pins[d] for d in sorted(pins)])
    children=db.execute(_CHILD,params).rowcount
    parents=db.execute(_PARENT,params).rowcount
    store_days=db.execute(_STORE,params).rowcount
    if (children,parents,store_days)!=(2080*365,520*365,365):
        raise RuntimeError("incorrect product fixture cardinality")
    for table in ("dm_child_daily","dm_parent_daily","product_store_day"):
        db.execute("ANALYZE w5."+table)
    count=windows(db,params,pins)
    db.execute("ANALYZE w5.product_window")
    return dict(child_days=children,parent_days=parents,store_days=store_days,hot_rows=count)
