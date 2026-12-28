"""Preserve evidence for a rejected SP negative page and seal that run against projection."""
from pathlib import Path
import gzip
import hashlib

from lx_contract import strict_loads
from lx_collect import _safe_body
from v6_store import canonical, digest
from v6_bulk import require, source


def reject_drift(db, folder, rejected, store, sid):
    src=source(Path(folder),store,sid)
    root=Path(rejected)
    require(root.name==src.job.key,"wrong_capture")
    meta=strict_loads((root/"invalid.json").read_bytes())
    number=meta["page"]
    require(meta["scope_key"]==src.job.key and meta["reason"]=="total_drift" and
            meta["body_retained"] and number==src.manifest["pages"]+1,"rejection_not_proven")
    original=(root/f"{number:07}.rejected.json.gz").read_bytes()
    raw=gzip.decompress(original)
    total=_safe_body(raw)["total"]
    require(meta["sha256"]==digest(raw) and type(total) is int and total>=0 and
            total!=src.manifest["total"],"rejected_body_mismatch")
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("v6.bulk:"+src.batch,))
        db.execute("""CREATE TABLE IF NOT EXISTS v6.bulk_rejection (
            batch_id text PRIMARY KEY REFERENCES v6.bulk_batch,
            page_no integer NOT NULL,observed_at timestamptz NOT NULL,reason text NOT NULL,
            actual_total bigint NOT NULL, body_sha256 text NOT NULL, body_gzip bytea NOT NULL,
            compressed_sha256 bytea NOT NULL CHECK(compressed_sha256=sha256(body_gzip)))""")
        r=db.execute("""UPDATE v6.bulk_batch SET state='quarantine',issue='total_drift'
            WHERE batch_id=%s AND state IN ('partial','quarantine') AND page_count=%s
              AND received_rows=%s AND expected_rows=%s AND (issue IS NULL OR issue='total_drift')""",
            (src.batch,number-1,src.manifest["records"],src.manifest["total"]))
        require(r.rowcount==1,"partial_prefix_required")
        db.execute("""INSERT INTO v6.bulk_rejection VALUES (%s,%s,%s,'total_drift',%s,%s,%s,%s)
                      ON CONFLICT(batch_id) DO NOTHING""",
                    (src.batch,number,meta["observed"],total,digest(raw),original,hashlib.sha256(original).digest()))
        saved=db.execute("""SELECT actual_total,page_no,body_gzip FROM v6.bulk_rejection
                            WHERE batch_id=%s""",(src.batch,)).fetchone()
        require(saved==(total,number,original),"rejection_readback_mismatch")
    return {"state":"quarantine","batch_id":src.batch,"prefix":src.manifest["records"],
            "page":number,"expected":src.manifest["total"],"actual":total,"reason":meta["reason"]}
