"""Read sealed #53 original rows in source order, with bounded page-local memory.

Consume the iterator to exhaustion inside one consistent PG snapshot before
publishing any statistics. A late page or final receipt failure invalidates
the whole batch. No upstream access, spool dependency or database mutation.
"""
from collections import defaultdict
from decimal import Decimal
import gzip
import hashlib
import re
from types import SimpleNamespace
from uuid import UUID

from v6_bulk import _cursor_digest, _verify_registry, collector, contract, require, restore_job
from v6_metrics import InvalidEvidence, instant
from v6_store import canonical, digest


_HEADER = """
    SELECT b.scope_id,b.scope,b.collector_version,b.contract_version,b.first_receipt_sha256,
           b.page_size,b.page_count,b.manifest_sha256,b.receipts_sha256,
           s.first_received_at,s.received_at
      FROM v6.bulk_batch b
      JOIN v6.bulk_complete c USING (batch_id)
      JOIN v6.negative_seal s USING (batch_id)
     WHERE b.store_id=%s AND b.sid=%s AND b.batch_id=%s AND b.endpoint_id=53
       AND b.state='checked' AND b.issue IS NULL AND b.verified_at IS NOT NULL
       AND b.received_rows=b.expected_rows AND b.expected_rows=%s AND b.expected_rows=s.row_count
       AND b.page_count=s.page_count AND b.manifest_sha256=s.manifest_sha256
       AND b.receipts_sha256=s.receipts_sha256 AND b.verified_at<=s.verified_at
"""
_PAGE = """
    SELECT observed_at,receipt,receipt_sha256,row_count,through_count,body_sha256,
           gzip_sha256,body_gzip,next_cursor_sha256,identities,field_issues
      FROM v6.bulk_page WHERE batch_id=%s AND page_no=%s
"""
_GROUPS = """
    SELECT profile_id,campaign_id,ad_group_id,entries
      FROM v6.negative_index WHERE batch_id=%s AND page_no=%s
"""


def _same(a, b):
    """Python equality alone silently treats true, 1 and 1.0 as interchangeable."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys()==b.keys() and all(_same(v,b[k]) for k,v in a.items())
    if isinstance(a, list):
        return len(a)==len(b) and all(_same(x,y) for x,y in zip(a,b))
    if isinstance(a, Decimal):
        return a.is_finite() and a.as_tuple()==b.as_tuple()
    return a==b


def _origin(db, store, sid, batch, total):
    require(isinstance(store,str) and store.strip() and type(sid) is int and sid>0
            and isinstance(batch,str) and re.fullmatch("[0-9a-f]{64}",batch)
            and type(total) is int and total>0, "invalid_bulk_request")
    meta=db.execute(_HEADER,(store,sid,batch,total)).fetchone()
    require(meta,"unverified_bulk_seal")
    key,scope,collector_version,version,first,size,pages,manifest,receipts,lo,hi=meta
    require(collector_version==contract.VERSION and scope["endpoint_id"]==53 and scope["sid"]==sid
            and type(size) is int and 1<=size<=1000 and type(pages) is int
            and 1<=pages<=total<=size*pages and lo<=hi,"invalid_bulk_header")
    job=restore_job(dict(scope=scope,scope_key=key,observed=lo),sid)
    require(job.profile_id and job.target_type in {"keyword","target"} and _same(job.scope,scope)
            and digest(canonical(["sp53/1",store,sid,key,first,version]))==batch,"wrong_batch_origin")
    summary=dict(scope_key=key,scope=scope,pages=pages,records=total,total=total,status="complete",
                 failure=None,pagination_complete=True,publishable=False)
    require(digest(collector._encode(summary))==manifest,"bulk_manifest_mismatch")
    _verify_registry(db,SimpleNamespace(store=store,job=job,version=version))
    # Reuse the seal's PG uniqueness check. The server may spill to disk; never
    # build a set of every identity in process memory.
    duplicate=db.execute("""SELECT 1 FROM v6.bulk_page p
                 CROSS JOIN LATERAL unnest(p.identities) AS k(identity_key)
                 WHERE p.batch_id=%s GROUP BY k.identity_key HAVING count(*)>1 LIMIT 1""",(batch,)).fetchone()
    require(not duplicate,"duplicate_bulk_identity")
    return job,version,first,size,pages,receipts,lo,hi


def _verify_groups(db, job, batch, no, rows):
    # Match negative_index.project's nullable group identity and original 1-based
    # ordinal inside each group, including groups interleaved on the same page.
    groups=defaultdict(list)
    for n,row in enumerate(rows,1):
        profile=str(row["profile_id"])
        campaign=str(row["campaign_id"])
        group=None if row["ad_group_id"] is None else str(row["ad_group_id"])
        require(profile==job.profile_id and campaign and row["target_id"] is not None
                and (job.campaign_id is None or campaign==str(job.campaign_id)), "negative_identity_mismatch")
        kind=str(row["negative_type"]).replace("_","").replace("-","").casefold()
        if kind in {"negativekeyword","negativeasin","negativebrand","negativetarget"}:
            require((kind=="negativekeyword")== (job.target_type=="keyword"),"wrong_target_scope")
        groups[(profile,campaign,group)].append([n,row])
    for profile,campaign,group,entries in db.execute(_GROUPS,(batch,no)):
        original=groups.pop((profile,campaign,group),None)
        require(original and _same(original,entries),"negative_entries_changed")
    require(not groups,"negative_entries_missing")


def _read(db, store, sid, batch, total):
    job,version,first,size,pages,receipts,lo,hi=_origin(db,store,sid,batch,total)
    h=hashlib.sha256(b"[")
    through,cursor=0,None
    earliest,latest=hi,lo
    for no in range(1,pages+1):
        page=db.execute(_PAGE,(batch,no)).fetchone()
        require(page,"missing_bulk_page")
        stamp,m,sha,count,cumulative,body_sha,gzip_sha,zipped,token_hash,ids,issues=page
        require(hashlib.sha256(zipped).digest()==gzip_sha,"corrupt_bulk_gzip")
        raw=gzip.decompress(zipped)
        require(digest(raw)==body_sha,"corrupt_bulk_body")
        payload=collector._safe_body(raw)
        require("nextToken" not in payload and type(payload.get("total")) is int
                and payload["total"]==total,"bulk_total_drift")
        rows=collector.business_rows(53,payload)
        require(type(count) is int and type(cumulative) is int and 0<count==len(rows)<=size
                and cumulative==through+count and cumulative<=total,"bulk_page_count_mismatch")
        progress=collector._Progress()
        progress.page,progress.count,progress.expected,progress.cursor=no-1,through,total,cursor
        params=job.request(size,no,through,cursor)
        expected=collector._receipt(job,params,collector._validate_observed(m["observed"]),
                                    progress,payload,raw,size)
        cursor=payload.get("next_token") or None
        through=cumulative
        require(_same(m,expected) and stamp==instant(m["observed"]) and sha==digest(collector._encode(m))
                and (no>1 or sha==first) and token_hash==_cursor_digest(cursor)
                and progress.status==("complete" if no==pages else "partial"),"stored_chain_mismatch")
        require(ids==[UUID(bytes=k) for k in sorted(progress.keys)] and len(ids)==count,
                "bulk_identity_mismatch")
        report=contract.inspect_rows(53,rows,version=version)
        require(_same(report["issues"],issues) and not any(x["blocking"] for x in issues),
                "bulk_field_contract_failed")
        _verify_groups(db,job,batch,no,rows)
        earliest,latest=min(stamp,earliest),max(stamp,latest)
        if no>1:
            h.update(b",")
        h.update(collector._encode({**m,"capture_state":"complete"}))
        if no==pages:
            h.update(b"]")
            require(through==total and (earliest,latest)==(lo,hi) and h.hexdigest()==receipts,
                    "final_bulk_receipt_mismatch")
        yield from rows


def iter_sealed_rows(db, store_id, sid, batch_id, expected_rows):
    """Yield original business dictionaries only, or fail with a non-sensitive reason code."""
    try:
        yield from _read(db,store_id,sid,batch_id,expected_rows)
    except InvalidEvidence:
        raise
    except Exception:
        # Malformed JSON, decompression failures, capture errors and driver
        # diagnostics may contain provider values. Never pass those upstream.
        raise InvalidEvidence("invalid_bulk_evidence") from None
