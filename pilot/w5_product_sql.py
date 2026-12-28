"""Typed, bounded product queries. Only the projection writer imports the INSERT builders."""
from hashlib import sha256

IDENTITY="store_id,sid,marketplace,pacific_date,batch_id,parent_asin,child_asin,child_count"
BASE=("sales","spend","ad_sales","orders","units","impressions","clicks","ad_orders","ad_units","natural_orders")
ADD=(*BASE,"stock")
PERIOD=(*BASE,"sessions","page_views")
DIRECT=("acos","tacos","roas","ctr","cpc","ad_cvr","volume_cvr","cvr")
ALL=(*PERIOD,"stock","dos",*DIRECT,"title","has_image")
FIELDS=",".join(ALL)


def day_key(first,batches):
    # A stitched result depends on each exact day, not just on dates at either end.
    return sha256((str(first)+":"+":".join(batches)).encode("utf8")).hexdigest()


def summed(alias,cols):
    # Missing data must propagate, including the case of a single missing day in a long period.
    return ",".join(f"CASE WHEN count({alias}.{k})=count(*) THEN sum({alias}.{k}) END AS {k}" for k in cols)


def daily(kind):
    return f"""
       SELECT d.parent_asin,d.child_asin,d.child_count,d.pacific_date,{','.join('d.'+k for k in ALL)}
         FROM unnest(%(dates)s::date[],%(keys)s::text[]) AS m(day,bid)
         CROSS JOIN LATERAL (
            SELECT f.* FROM w5.dm_{kind}_daily f
             WHERE f.store_id=%(store)s AND f.pacific_date=m.day AND f.batch_id=m.bid
               AND f.sid=%(sid)s AND f.marketplace=%(market)s {{scope}} OFFSET 0
         ) d"""


def aggregate(kind,scope=""):
    # Point-in-time inventory always uses the right end, even if the value is missing.
    columns=summed("z",PERIOD)
    return f"""
    SELECT parent_asin,child_asin,max(child_count) AS child_count,{columns},
           max(stock) FILTER(WHERE pacific_date=%(b)s) AS stock,
           max(dos) FILTER(WHERE pacific_date=%(b)s) AS dos,
           {','.join('NULL::numeric AS '+k for k in DIRECT)},
           max(title) FILTER(WHERE pacific_date=%(b)s) AS title,
           bool_or(has_image) FILTER(WHERE pacific_date=%(b)s) AS has_image
      FROM ({daily(kind).format(scope=scope)}) z
     GROUP BY parent_asin,child_asin HAVING count(*)=%(span)s
    """


def _window(kind):
    return f"""
    INSERT INTO w5.product_window ({IDENTITY},{FIELDS},first_day,data_version)
    SELECT %(store)s,%(sid)s,%(market)s,%(b)s,%(signature)s,w.*,%(a)s,%(version)s
    FROM ({aggregate(kind)}) w
    """


WINDOW={kind:_window(kind) for kind in ("parent","child")}

PINS="""
    SELECT pacific_date,batch_id FROM w5.publish_day
     WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace=%(market)s
       AND release_id=%(release)s AND domain='product'
       AND pacific_date BETWEEN %(first)s AND %(last)s ORDER BY pacific_date
"""

STORE_DAYS=f"""
    SELECT w.day,d.child_count,{','.join('d.'+k for k in PERIOD)},d.stock
      FROM unnest(%(dates)s::date[],%(keys)s::text[]) AS w(day,bid)
      JOIN w5.product_store_day d ON d.store_id=%(store)s
       AND d.sid=%(sid)s AND d.marketplace=%(market)s AND d.pacific_date=w.day AND d.batch_id=w.bid
     ORDER BY w.day
"""


def period_source(kind,span,hot,restricted):
    assert kind in ("parent","child")
    mask=" AND f.parent_asin=ANY(%(parents)s::text[])" if restricted else ""
    if span==1:
        return f"""SELECT parent_asin,child_asin,child_count,{FIELDS} FROM w5.dm_{kind}_daily f
            WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace=%(market)s
              AND pacific_date=%(b)s AND batch_id=%(signature)s {mask}"""
    if hot:
        compare="=" if kind=="parent" else "<>"
        return f"""SELECT parent_asin,child_asin,child_count,{FIELDS} FROM w5.product_window f
            WHERE store_id=%(store)s AND sid=%(sid)s AND marketplace=%(market)s
              AND pacific_date=%(b)s AND first_day=%(a)s AND batch_id=%(signature)s
              AND child_asin{compare}'' {mask}"""
    return aggregate(kind,mask)
