"""Retain completed W9 days outside the active 31-day collection window. No network transport."""
from collections import defaultdict
from datetime import date, datetime, timedelta
import re

from v6_metrics import PT
from v6_release import require
from v6_store import canonical, digest
from w3_identity import STORE

DAY=timedelta(days=1)
ENDPOINT={"SP":3,"SB":11,"SBV":11,"SD":21}
HEX=re.compile("[a-f0-9]{64}")


def verified(book,key,sid,version):
    require(digest(canonical([STORE,sid,version,book]))==key,"unverified_catalog_checksum")
    return book


def signature(scope,scope_id,mapping):
    return digest(canonical([list(scope),scope_id,mapping]))


def sealed(receipt,kind,day):
    """A pre-close snapshot is never promoted to a final day by aging."""
    if not receipt or receipt.get("day")!=str(day) or receipt.get("endpoint")!=ENDPOINT[kind]:
        return False
    at=datetime.fromisoformat(receipt["observed_at"])
    return bool(at.utcoffset() is not None and at.astimezone(PT).date()>day and
        receipt.get("source") in ("openapi","v6") and HEX.fullmatch(receipt["proof"])
        and receipt["body_sha256"] and all(HEX.fullmatch(h) for h in receipt["body_sha256"]))


def persist(db,key,day,kind,receipt,origin,facts,sp):
    require(sealed(receipt,kind,day),"unverified_closed_channel")
    require((len(sp)==4 and len({p[1] for p in sp})==4) if kind=="SP" else not sp,"invalid_aged_portfolios")
    checksum=digest(canonical([key,str(day),kind,receipt,origin,facts,sp]))
    seq=db.execute("""INSERT INTO w5.ad_history_seal
          (store_id,scope_key,pacific_date,ad_type,source_catalog,receipt,evidence_sha256)
          VALUES(%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING seq""",
          (STORE,key,day,kind,origin,canonical(receipt),checksum)).fetchone()[0]
    with db.cursor() as cur:
        if facts:
            cur.executemany("""INSERT INTO w5.ad_history_fact
                (seq,parents,campaign_id,group_id,child_asin,impressions,clicks,spend,orders,sales,portfolio_id)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",[(seq,*r) for r in facts])
        if sp:
            cur.executemany("""INSERT INTO w5.ad_history_sp(seq,parents,portfolio_id,spend)
                VALUES(%s,%s,%s,%s)""",[(seq,*r) for r in sp])
    read=db.execute("""SELECT (SELECT count(*) FROM w5.ad_history_fact WHERE seq=%s),
                    (SELECT count(*) FROM w5.ad_history_sp WHERE seq=%s)""",(seq,seq)).fetchone()
    require(read==(len(facts),len(sp)),"history_projection_incomplete")


def _parts(book,owners,mapping):
    """Project the original authorized directory, never today's campaign ownership."""
    from w9_catalog import projections
    tables=projections(book,owners,mapping)
    ids={(r[1],r[2],r[3]):r[-2] for r in tables["ad_directory"]}
    data,totals=defaultdict(list),defaultdict(list)
    for parents,k,c,g,d,child,*measures in tables["ad_channel_day"]:
        data[d,k].append((parents,c,g,child,*measures,ids[k,c,g]))
    for parents,pid,d,spend in tables["ad_portfolio_day"]:
        totals[d].append((parents,pid,spend))
    coverage={(d,k) for k,d,ok in tables["ad_channel_coverage"] if ok}
    proofs={(row["day"],row["endpoint"]):row for row in book["evidence"]["receipts"]}
    return coverage,data,totals,proofs


def _prior(db,sid,version,key,first,last,mapping,owners):
    # Find previously complete source ids first. Never replay an entire year of hourly catalogs.
    rows=db.execute("""SELECT DISTINCT ON (v.pacific_date,v.ad_type)
               v.pacific_date,v.ad_type,r.catalog_id
          FROM w5.ad_channel_coverage v JOIN w5.ad_catalog_receipt r USING(store_id,catalog_id)
          LEFT JOIN w5.ad_history_pin prior USING(store_id,catalog_id)
         WHERE v.store_id=%s AND r.sid=%s AND r.marketplace='US' AND r.scope_version=%s
           AND v.complete AND v.pacific_date BETWEEN %s AND %s
           AND r.through_day BETWEEN v.pacific_date+1 AND v.pacific_date+30
           AND r.verified_at<=transaction_timestamp()
           AND coalesce(prior.scope_key,r.evidence#>>'{evidence,scope}')=%s
           AND NOT EXISTS (SELECT FROM w5.ad_history_seal s WHERE s.store_id=v.store_id
                   AND s.scope_key=%s AND s.pacific_date=v.pacific_date AND s.ad_type=v.ad_type)
         ORDER BY v.pacific_date,v.ad_type,r.through_day DESC,r.verified_at DESC,r.catalog_id""",
         (STORE,sid,version,first,last,key,key)).fetchall()
    grouped=defaultdict(list)
    for day,kind,origin in rows:
        grouped[origin].append((day,kind))
    for origin,items in grouped.items():
        row=db.execute("""SELECT evidence FROM w5.ad_catalog_receipt
                       WHERE store_id=%s AND catalog_id=%s""",(STORE,origin)).fetchone()
        book=verified(row[0],origin,sid,version)
        require(book["mapping"]==mapping and book["evidence"]["scope"]==key,"archive_owner_mismatch")
        complete,facts,costs,proofs=_parts(book,owners,mapping)
        for day,kind in items:
            proof=proofs.get((str(day),ENDPOINT[kind]))
            require((day,kind) in complete,"invalid_catalog_coverage")
            persist(db,key,day,kind,proof,origin,facts[day,kind],costs[day] if kind=="SP" else [])


def _replay(db,scope,key,first,last,mapping,owners):
    """Use only already archived receipts, never contact the provider or extrapolate missing ownership."""
    import w9_source_archive as archive
    from w9_source_live import CONFIG
    from w9_ingest_catalog import build
    from w9_ingest_days import normalize
    from v6_data_routes import public
    if first>last:
        return
    sealed_days=set(db.execute("""SELECT pacific_date,ad_type FROM w5.ad_history_seal
        WHERE store_id=%s AND scope_key=%s AND pacific_date BETWEEN %s AND %s""",
        (STORE,key,first,last)).fetchall())
    cutoff=db.execute("SELECT transaction_timestamp()").fetchone()[0]
    selected=archive.select(db,scope,(3,11,19,21),first,last,cutoff)
    for (endpoint,day),batch in sorted(selected.items()):
        kinds=[k for k,i in ENDPOINT.items() if i==endpoint and (day,k) not in sealed_days]
        if not kinds:
            continue
        receipt=archive.pages(db,scope,endpoint,day,batch)
        if not receipt:
            continue
        proof=receipt.evidence()
        if not receipt.rows and endpoint!=3:
            # A verified empty native response has no unscoped campaign to attribute.
            if endpoint==21 and (19,day) in selected and selected[19,day].received:
                continue
            for k in kinds:
                persist(db,key,day,k,proof,None,[],[])
            continue
        # Non-empty rows and mixed SP portfolio controls require identical-day configuration.
        configs=archive.select(db,scope,CONFIG,day,day,cutoff)
        if not all((i,day) in configs for i in CONFIG):
            continue
        settings={i:archive.pages(db,scope,i,day,configs[i,day]) for i in CONFIG}
        directory=build(settings,mapping,scope[2])
        control=None
        if endpoint==21 and (19,day) in selected:
            control=archive.pages(db,scope,19,day,selected[19,day])
        rows,totals,ok=normalize(receipt,directory,mapping,control)
        if not ok:
            continue
        proof["settings"]=[item.proof for item in settings.values()]
        if control:
            proof["control"]=control.proof
        for kind in kinds:
            facts=[]
            for row in rows:
                if row["ad_type"]!=kind:
                    continue
                c=row["campaign_id"]
                obj=directory.campaigns[c]
                require(set(obj["parents"])<=set(owners.values()),"archive_scope")
                facts.append((obj["parents"],c,row["group_id"] or "",row["child_asin"] or "",
                        row["impressions"],row["clicks"],row["spend"],row["orders"],row["sales"],obj["portfolio_id"]))
            costs=[([mapping[p["portfolio_id"]]],p["portfolio_id"],p["spend"]) for p in totals]
            persist(db,key,day,kind,public(proof),None,facts,costs)


def retain(db,book,sid,version,owners,*,restore_scope=None):
    """Called under the exclusive catalog lock. No duplicate facts or recopying history per refresh."""
    end=date.fromisoformat(book["through"])
    key=book["evidence"]["scope"]
    require(HEX.fullmatch(key),"invalid_history_scope")
    first,last=end-364*DAY,end-31*DAY
    current=db.execute("""SELECT watermark FROM w5.ad_history_pin
         WHERE store_id=%s AND scope_key=%s AND last_day=%s ORDER BY watermark DESC LIMIT 1""",
         (STORE,key,last)).fetchone()
    if current is None or restore_scope:
        _prior(db,sid,version,key,first,last,book["mapping"],owners)
        if restore_scope:
            _replay(db,restore_scope,key,max(first,date(2026,11,1)),min(last,date(2026,12,31)),
                    book["mapping"],owners)
    watermark=db.execute("""SELECT coalesce(max(seq),0) FROM w5.ad_history_seal
        WHERE store_id=%s AND scope_key=%s AND pacific_date BETWEEN %s AND %s""",
        (STORE,key,first,last)).fetchone()[0]
    return dict(scope=key,first=str(first),last=str(last),watermark=watermark)


def bind(db,catalog,history):
    args=(STORE,catalog,history["scope"],history["first"],history["last"],history["watermark"])
    db.execute("""INSERT INTO w5.ad_history_pin(store_id,catalog_id,scope_key,first_day,last_day,watermark)
               VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",args)
    require(db.execute("""SELECT store_id,catalog_id,scope_key,first_day::text,last_day::text,watermark
               FROM w5.ad_history_pin WHERE store_id=%s AND catalog_id=%s""",
               (STORE,catalog)).fetchone()==args,"invalid_history_pin")
