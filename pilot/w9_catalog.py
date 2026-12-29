"""Append-only catalog intake and release pinning, restricted to the projector owner."""
from datetime import date,timedelta
from decimal import Decimal
from pathlib import Path
import re

from psycopg import sql
from v6_release import require
from v6_store import canonical,digest
from w3_identity import STORE

HERE=Path(__file__).parent
CHANNELS=("SP","SB","SBV","SD")
BRAND=("SB","SBV")


def migrate(db):
    source=(HERE/"w5_schema.sql").read_text("utf8")
    db.execute("SET LOCAL lock_timeout='3s'")
    db.execute(source[source.index("-- W9:"):])
    db.execute((HERE/"w9_ads.sql").read_text("utf8"))
    db.execute((HERE/"w9_history.sql").read_text("utf8"))


def previous(db):
    if not db.execute("SELECT to_regclass('w5.ad_catalog_receipt') IS NOT NULL").fetchone()[0]:
        return None
    row=db.execute("""SELECT evidence FROM w5.ad_catalog_receipt WHERE store_id=%s
      ORDER BY through_day DESC,verified_at DESC LIMIT 1""",(STORE,)).fetchone()
    return row[0] if row else None


def latest(db,ctx):
    if not db.execute("SELECT to_regclass('w5.ad_catalog_receipt') IS NOT NULL").fetchone()[0]:
        return None
    row=db.execute("""SELECT catalog_id FROM w5.ad_catalog_receipt
        WHERE store_id=%s AND sid=%s AND marketplace='US' AND scope_version=%s
          AND through_day<=%s AND verified_at<=transaction_timestamp()
        ORDER BY through_day DESC,verified_at DESC LIMIT 1""",
        (ctx["store_id"],ctx["sid"],ctx["scope_version"],ctx["last"])).fetchone()
    return row[0] if row else None


def pin(db,store,sid,release,key):
    row=db.execute("""INSERT INTO w5.ad_catalog_release(store_id,sid,marketplace,release_id,catalog_id)
        SELECT m.store_id,m.sid,m.marketplace,m.release_id,r.catalog_id
        FROM w5.publish_manifest m JOIN w5.ad_catalog_receipt r USING(store_id,sid,marketplace,scope_version)
        WHERE m.store_id=%s AND m.sid=%s AND m.release_id=%s AND r.catalog_id=%s
          AND r.through_day<=m.last_day RETURNING catalog_id""",(store,sid,release,key)).fetchone()
    require(row==(key,),"invalid_catalog_binding")


def amount(n):
    if n is None:
        return None
    require(type(n) in (str,int,Decimal),"inexact_input")
    value=Decimal(n)
    require(value.is_finite() and 0<=value<Decimal("1e20"),"invalid_amount")
    return value


def identity(value):
    require(isinstance(value,str) and re.fullmatch("[1-9][0-9]{0,30}",value),"invalid_ad_identity")
    return value


def directory(item,owners,mapping):
    kind=item["ad_type"]
    cid=identity(item["campaign_id"])
    parents=sorted(set(item["parents"]))
    require(kind in CHANNELS and parents and set(parents)<=set(owners.values()),"invalid_ad_parent")
    pid=item["portfolio_id"]
    if pid:
        require(pid in mapping and mapping[pid] in parents,"foreign_portfolio")
    children=set(item["asins"])
    if kind in BRAND:
        require(not children and not item["groups"],"brand_allocation_forbidden")
    else:
        require(children and children<=owners.keys() and {owners[c] for c in children}==set(parents)
                and set().union(*(set(g["asins"]) for g in item["groups"]))==children,"incomplete_directory")
    rows=[]
    for obj in [item,*item["groups"]]:
        gid=identity(obj["group_id"]) if obj is not item else ""
        require((not gid or obj["asins"]) and obj["status"] in ("ENABLED","PAUSED","ARCHIVED"),
                "invalid_directory_status")
        rows.append((parents,kind,cid,gid,sorted(obj["asins"]),date.fromisoformat(item["observed_day"]),
            obj.get("name"),obj["status"],item.get("method"),amount(item.get("daily_budget")),
            item.get("template"),amount(item.get("base_budget")),amount(obj.get("default_bid")),
            pid,item.get("portfolio_name")))
    return rows


def projections(book,owners,mapping):
    require(len(mapping)==4 and set(mapping.values())==set(owners.values()) and len(owners)==28,
            "unapproved_trial_map")
    cut=date.fromisoformat(book["through"])
    authorized={cut-timedelta(days=i) for i in range(31)}
    by_key={}
    directory_rows=[]
    for item in book["campaigns"]:
        for r in directory(item,owners,mapping):
            require(r[5]<=cut and r[1:4] not in by_key,"duplicate_or_future_setting")
            by_key[r[1:4]]=r
            directory_rows.append(r)
    seals={(i["ad_type"],date.fromisoformat(i["day"])):i["status"]=="complete" for i in book["coverage"]}
    require(set(seals)=={(k,d) for k in CHANNELS for d in authorized},"calendar_not_covered")
    facts=[]
    for item in book["days"]:
        k,c,g=item["ad_type"],item["campaign_id"],item.get("group_id") or ""
        d=date.fromisoformat(item["day"])
        row=by_key[k,c,g]
        child=item.get("child_asin") or ""
        require(seals.get((k,d)) and (k=="SD" and child in row[4] and g
                or k!="SD" and not child and not g),"unapproved_ad_fact")
        require(len(item["orders"])==len(item["sales"])==4,"invalid_attribution")
        if k in BRAND:
            require(all(item[m][i] is None for i in (0,1,3) for m in ("orders","sales")),"brand_window")
        facts.append((row[0],k,c,g,d,child,item["impressions"],item["clicks"],amount(item["spend"]),
                      item["orders"],[amount(v) for v in item["sales"]]))
    portfolios=[]
    for x in book["portfolio_sp"]:
        pid=x["portfolio_id"]
        d=date.fromisoformat(x["day"])
        require(pid in mapping and seals.get(("SP",d)),"invalid_portfolio_amount")
        portfolios.append(([mapping[pid]],pid,d,amount(x["spend"])))
    events=[]
    for e in book.get("events",[]):
        k,c=e["ad_type"],e["campaign_id"]
        require(k in (*BRAND,"SD"),"not_a_channel_event")
        row=by_key[k,c,""]
        events.append((row[0],k,c,"",e["day"],e["at"],e["key"],e["kind"],e["action"],e["source"],
                       e.get("before"),e.get("after")))
    historical=[]
    for c,g,a,days in book.get("membership",[]):
        group=by_key["SP",c,g]
        require(a in group[4] and a in owners,"historical_member_mismatch")
        historical.append((group[0],c,g,a,[date.fromisoformat(d) for d in days]))
    return dict(ad_directory=directory_rows,ad_channel_day=facts,ad_channel_event=events,ad_membership=historical,
                ad_channel_coverage=[(*k,v) for k,v in seals.items()],ad_portfolio_day=portfolios)


def stage(db,book,*,restore_scope=None):
    """Called under a single owner transaction for both live and disposable installations."""
    import v6_focus as focus
    require(int(db.info.transaction_status)!=0,"transaction_required")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended('w9:catalog',0))")
    sid,version,last=db.execute("""SELECT sid,scope_version,last_day FROM w5.publish_manifest
                WHERE store_id=%s AND marketplace='US' AND head""",(STORE,)).fetchone()
    members=dict(db.execute("""SELECT child_asin,parent_asin FROM w5.sys_scope_rule
       WHERE store_id=%s AND sid=%s AND marketplace='US' AND scope_version=%s AND active""",
       (STORE,sid,version)).fetchall())
    require(members=={a:p for p in focus.PARENTS for a in focus.members(p)} and
            date.fromisoformat(book["through"])<=last,"pilot_binding")
    mapping=book["mapping"]
    require(len(mapping)==4 and all(identity(pid) for pid in mapping)
            and set(book["evidence"]["portfolios"])==mapping.keys(),"unverified_portfolio")
    require(book["evidence"]["receipts"] and all(re.fullmatch("[a-f0-9]{64}",s["proof"])
        for s in book["evidence"]["receipts"]),"unverified_source")
    tables=projections(book,members,mapping)
    from w9_history import retain,bind
    if restore_scope:
        from w9_history import signature
        require(restore_scope[:2]==(STORE,sid) and signature(restore_scope,focus.data_scope(sid),mapping)
                ==book["evidence"]["scope"],"invalid_history_binding")
    history=retain(db,book,sid,version,members,restore_scope=restore_scope)
    book=dict(book,history=history)
    key=digest(canonical([STORE,sid,version,book]))
    if db.execute("""INSERT INTO w5.ad_catalog_receipt(store_id,sid,marketplace,scope_version,
        catalog_id,through_day,evidence) VALUES(%s,%s,'US',%s,%s,%s,%s::jsonb)
        ON CONFLICT DO NOTHING RETURNING catalog_id""",
        (STORE,sid,version,key,book["through"],canonical(book))).fetchone():
        with db.cursor() as cur:
            for name,rows in tables.items():
                if rows:
                    with cur.copy(sql.SQL("COPY w5.{} FROM STDIN").format(sql.Identifier(name))) as stream:
                        for row in rows:
                            stream.write_row((STORE,key,*row))
    bind(db,key,history)
    return key
