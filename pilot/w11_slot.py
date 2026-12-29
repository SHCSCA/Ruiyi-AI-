"""One atomic mutable D0 in front of the immutable, fully approved W5 calendar."""
from datetime import timedelta
from decimal import localcontext
import os

from v6_store import canonical
from v6_release import require
from v6_metrics import PT


def enabled():
    return os.environ.get("RUIYI_INTRADAY_SLOT")=="1"


def public_id(db,store,base_id):
    # A later regular publication can itself be the public version. Its immutable
    # calendar remains the source of all non-D0 pins and the advertising cutoff.
    row=db.execute("""SELECT h.release_id FROM w5.intraday_head h
          JOIN w5.publish_manifest m USING(store_id,sid,scope_version)
          WHERE h.store_id=%s AND m.release_id=%s AND m.head AND h.pacific_date=m.last_day""",
          (store,base_id)).fetchone()
    return max(base_id,row[0]) if row else base_id


def bind(db,ctx):
    """Called in the same repeatable-read snapshot as authorization, caching and data reads."""
    row=db.execute("""SELECT pacific_date,batch_id,observed_at,release_id,base_id,sid,scope_version,
                   observed_at<=transaction_timestamp()
                   FROM w5.intraday_head WHERE store_id=%s""",(ctx["store_id"],)).fetchone()
    if not row or row[0]<ctx["last"]:
        return
    day,key,at,version,base,sid,scope_version,timely=row
    require(timely and day==ctx["last"] and sid==ctx["sid"] and scope_version==ctx["scope_version"]
            and base<=ctx["release_id"] and at.astimezone(PT).date()==day,"intraday_binding")
    ctx.update(base_id=ctx["release_id"],release_id=max(version,ctx["release_id"]),slot_key=key,
               published=max(at,ctx["published"]),data_version=max(version,ctx["data_version"]))


def overlay(sql):
    # Called only for a range containing a verified D0 key. Both sides use the
    # same column order, row-level policies and exact (date,batch) lookup.
    for immutable,live in (("dm_child_daily","intraday_child"),("dm_parent_daily","intraday_parent"),
                           ("product_store_day","intraday_store")):
        sql=sql.replace("w5."+immutable,
            f"(SELECT * FROM w5.{immutable} UNION ALL SELECT * FROM w5.{live})")
    return sql


def _upsert(table,columns,select,conflict):
    fields=columns.split(",")
    update=",".join(f"{key}=excluded.{key}" for key in fields if key not in conflict.split(","))
    return f"""INSERT INTO w5.intraday_{table} ({columns})
        SELECT * FROM ({select}) facts WHERE true
        ON CONFLICT ({conflict}) DO UPDATE SET {update},updated_at_utc=clock_timestamp()"""


def _project(db,params):
    from w5_product_project import CHILD_SELECT,EXTRACT
    from w5_product_sql import ADD,IDENTITY,FIELDS,summed
    child=f"""WITH child_rows AS (
        SELECT %(store)s::text AS store_id,%(sid)s::bigint AS sid,%(day)s::date AS day,%(key)s::text AS bid,
               f.*,{EXTRACT}
          FROM jsonb_populate_recordset(NULL::v6.focus_item,%(rows)s::jsonb) f
          JOIN w5.sys_scope_rule s USING (parent_asin,child_asin)
         WHERE s.active AND s.store_id=%(store)s AND s.sid=%(sid)s AND s.marketplace='US'
           AND s.scope_version=%(scope_version)s)
        {CHILD_SELECT}"""
    columns=IDENTITY+","+FIELDS+",data_version"
    require(db.execute(_upsert("child",columns,child,"store_id,child_asin"),params).rowcount==28,
            "intraday_children")
    summary=IDENTITY+","+",".join(ADD)
    group=f"""SELECT store_id,sid,marketplace,pacific_date,batch_id,parent_asin,''::text,count(*),
                {summed("d",ADD)},%(version)s::bigint FROM w5.intraday_child d
                WHERE store_id=%(store)s AND batch_id=%(key)s AND pacific_date=%(day)s
                GROUP BY store_id,sid,marketplace,pacific_date,batch_id,parent_asin"""
    require(db.execute(_upsert("parent",summary+",data_version",group,"store_id,parent_asin"),
                       params).rowcount==4,"intraday_parents")
    total=f"""SELECT store_id,sid,marketplace,pacific_date,batch_id,''::text,''::text,sum(child_count),
                {summed("d",ADD)},array_agg(parent_asin ORDER BY parent_asin),%(version)s::bigint
                FROM w5.intraday_parent d WHERE store_id=%(store)s AND batch_id=%(key)s AND pacific_date=%(day)s
                GROUP BY store_id,sid,marketplace,pacific_date,batch_id"""
    require(db.execute(_upsert("store",summary+",parents,data_version",total,"store_id"),params).rowcount==1,
            "intraday_totals")


def amounts(rows):
    import v6_focus as focus
    require(len(rows)==28 and {r["child_asin"] for r in rows}==focus.CHILDREN and
            all(r["child_asin"] in focus.members(r["parent_asin"]) for r in rows),"focus_members_incomplete")
    fields=("amount","spend","ad_sales_amount","order_items","volume")
    require(all(r[f] is not None for r in rows for f in fields),"intraday_missing_amount")
    with localcontext() as precision:
        precision.prec=100
        return tuple(sum(r[f] for r in rows) for f in fields)


def advance(db,scope,ctx,day,at,raw,root):
    """Caller holds the worker, publication and W5 locks. No receipt, day-map or window inserts."""
    from v6_focus_openapi import decode,query
    from w11_archive import store
    _,rows=decode(scope,day,query(scope[1],day),raw)
    expected=amounts(rows)
    require(day==at.astimezone(PT).date()==ctx["last"] and ctx["closed_through"]==day-timedelta(days=1)
            and ctx["product_received_at"]<at and ctx["published"]<=at,"invalid_intraday_calendar")
    base,rule,first,last,signature=db.execute("""SELECT release_id,scope_version,first_day,last_day,product_digest
        FROM w5.publish_manifest WHERE store_id=%s AND sid=%s AND head AND marketplace='US'
          AND source_release_id=%s AND scope_id=%s FOR UPDATE""",(*scope[:2],ctx["release_id"],ctx["scope_id"])).fetchone()
    require(last==day and signature==ctx["manifest_sha256"] and (last-first).days==365,
            "projection_pending")
    prior=db.execute("""SELECT pacific_date,batch_id,observed_at,release_id,member_count
          FROM w5.intraday_head WHERE store_id=%s FOR UPDATE""",(scope[0],)).fetchone()
    if prior:
        require(prior[0]<=day and prior[2]<at,"intraday_replay")
        if prior[0]<day:
            require(db.execute("""SELECT last_member,member_count FROM v6.focus_day_close
                   WHERE store_id=%s AND report_date=%s""",(scope[0],prior[0])).fetchone()==(prior[1],prior[4]),
                    "awaiting_daily_close")
    chain=prior if prior and prior[0]==day else None
    version=1+max(base,prior[3] if prior else 0)
    n=1+(chain[4] if chain else 0)
    key=store(root,scope,day,at,version,base,chain[1] if chain else None,raw)
    params=dict(store=scope[0],sid=scope[1],market="US",day=day,key=key,version=version,
                scope_version=rule,rows=canonical(rows))
    _project(db,params)
    require(db.execute("""SELECT sales,spend,ad_sales,orders,units FROM w5.intraday_store
           WHERE store_id=%s AND pacific_date=%s AND batch_id=%s AND data_version=%s""",
           (scope[0],day,key,version)).fetchone()==expected,"intraday_readback_difference")
    db.execute("""INSERT INTO w5.intraday_head(store_id,sid,scope_version,pacific_date,batch_id,
            observed_at,release_id,base_id,member_count) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(store_id) DO UPDATE SET sid=excluded.sid,scope_version=excluded.scope_version,
            pacific_date=excluded.pacific_date,batch_id=excluded.batch_id,observed_at=excluded.observed_at,
            release_id=excluded.release_id,base_id=excluded.base_id,member_count=excluded.member_count""",
            (*scope[:2],rule,day,key,at,version,base,n))
    require(public_id(db,scope[0],base)==version,"intraday_projection_mismatch")
    return dict(release_id=version,published_at=at)


def promote(db,scope,prior,day,at,raw):
    from w10_product import _active,_ready
    from w11_archive import ROOT
    from w5_publish import fixed
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        fixed(db)
        current=_active(db,scope,day)
        require(current["release_id"]==prior["release_id"] and current["manifest_sha256"]==prior["manifest_sha256"],
                "focus_input_changed")
        result=advance(db,scope,current,day,at,raw,ROOT)
        _ready(db,scope,day,at)
        return result
