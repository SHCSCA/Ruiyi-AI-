"""Offline SP negative projection from independently validated PostgreSQL receipts."""
import argparse
from collections import defaultdict
from pathlib import Path
import shutil

from v6_bulk import read_page, require
from v6_store import connect, canonical


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('v6:negative-index',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf8"))


def project(db, store, batch, *, free_mib=2816):
    """A failed page aborts the whole snapshot. Never consume a partial cursor."""
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("v6.bulk:"+batch,))
        meta=db.execute("""SELECT expected_rows,page_count,manifest_sha256,receipts_sha256,
                     scope->>'profile_id',scope#>>'{filters,campaign_id}' FROM v6.bulk_batch
                     WHERE batch_id=%s AND store_id=%s AND state='checked' AND issue IS NULL FOR SHARE""",
                     (batch,store)).fetchone()
        require(meta and meta[0] and meta[1],"unverified_bulk")
        count,pages,manifest,receipts,account,campaign=meta
        seal=db.execute("""SELECT row_count,page_count,manifest_sha256,receipts_sha256
                         FROM v6.negative_seal WHERE batch_id=%s""",(batch,)).fetchone()
        if seal:
            require(seal==meta[:4],"negative_seal_changed")
            # Recompute from each original page. Metadata equality alone does
            # not prove that a cached group still contains the original rows.
        from v6_ad_field_census import Profile, installed, save
        census=Profile(53) if installed(db) else None
        n=0
        for page in range(1,pages+1):
            if page%20==1 and shutil.disk_usage(".").free<free_mib*1024**2:
                raise RuntimeError("storage_guard")
            rows=read_page(db,batch,page)
            groups=defaultdict(list)
            for r in rows:
                key=r[4:7]
                require(key[0]==account and (not campaign or campaign==key[1]) and key[1] and r[7],
                        "negative_identity_mismatch")
                groups[key].append([r[2],r[-1]])
                if census is not None:
                    census.add(r[-1])
            if groups and not seal:
                with db.cursor() as cur:
                    cur.executemany("""INSERT INTO v6.negative_index
                        (batch_id,page_no,profile_id,campaign_id,ad_group_id,entries)
                        VALUES (%s,%s,%s,%s,%s,%s::jsonb)""",
                        [(batch,page,*key,canonical(vals)) for key,vals in groups.items()])
            copies=db.execute("""SELECT profile_id,campaign_id,ad_group_id,entries FROM
                  v6.negative_index WHERE batch_id=%s AND page_no=%s""",(batch,page)).fetchall()
            require(len(copies)==len(groups) and all(groups.get(k[:3])==k[3] for k in copies),
                    "negative_entries_changed")
            n+=len(rows)
        require(n==count,"negative_total_mismatch")
        if not seal:
            db.execute("""INSERT INTO v6.negative_seal (batch_id,row_count,page_count,first_received_at,
                received_at,manifest_sha256,receipts_sha256) SELECT %s,%s,%s,min(observed_at),max(observed_at),
                %s,%s FROM v6.bulk_page WHERE batch_id=%s""",(batch,n,pages,manifest,receipts,batch))
        size=db.execute("""SELECT count(*) FROM v6.negative_snapshot
                         WHERE store_id=%s AND batch_id=%s""",(store,batch)).fetchone()[0]
        require(size==count,"negative_view_mismatch")
        if census is not None:
            sid=db.execute("SELECT sid FROM v6.dim_stores WHERE store_id=%s",(store,)).fetchone()[0]
            save(db,store,sid,"sealed",batch,census,count)
        return {"state":"replayed" if seal else "verified","batch":batch,"rows":n,"pages":pages}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--store",required=True)
    p.add_argument("--limit",type=int,default=100)
    p.add_argument("--max-rows",type=int,default=100000)
    args=p.parse_args()
    with connect() as db:
        install(db)
        items=db.execute("""SELECT b.batch_id FROM v6.bulk_complete b
                    LEFT JOIN v6.negative_seal s USING(batch_id)
                    WHERE b.store_id=%s AND s.batch_id IS NULL AND b.expected_rows<=%s
                    ORDER BY b.verified_at LIMIT %s""",(args.store,args.max_rows,args.limit)).fetchall()
        for (batch,) in items:
            print(canonical(project(db,args.store,batch)),flush=True)


if __name__=="__main__":
    main()
