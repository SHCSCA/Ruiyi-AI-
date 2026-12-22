"""Bounded, offline PostgreSQL capture of Lingxing SP negatives (#53).

Read a committed spool only. Never contact Lingxing, acquire the collector's
file lock, modify the spool, or publish into the application warehouse.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import gzip
import hashlib
import os
from pathlib import Path
from uuid import UUID

import lx_collect as collector
import lx_contract as contract
from v6_ingest_spool import restore_job
from v6_metrics import InvalidEvidence, instant
from v6_store import canonical, check_store, connect, digest


def require(ok, reason):
    if not ok:
        raise InvalidEvidence(reason)


def _file(folder, name):
    f = folder / name
    require(not f.is_symlink() and f.is_file(), "missing_or_unsafe_file")
    return f


def _guard(folder):
    require(folder.is_dir() and not folder.is_symlink() and not folder.parent.is_symlink(),
            "missing_capture")
    for marker in ("invalid.json", "pending.json"):
        f = folder / marker
        require(not f.is_symlink() and not f.exists(), "rejected_or_pending_capture")


@dataclass(frozen=True)
class Source:
    folder: Path
    job: collector.Job
    manifest: dict
    manifest_hash: str
    first_hash: str
    size: int
    version: str
    store: str
    batch: str

    def unchanged(self):
        _guard(self.folder)
        require(digest(_file(self.folder, "manifest.json").read_bytes()) == self.manifest_hash,
                "capture_changed")


def source(folder, store, sid, version=contract.V3_VERSION):
    folder = Path(folder)
    _guard(folder)
    require(type(sid) is int and sid > 0 and store, "invalid_store")
    spec = contract.endpoint_contract(53, version)
    first = _file(folder, "0000001.receipt.json").read_bytes()
    meta = contract.strict_loads(first)
    require(meta["scope"]["endpoint_id"] == 53 and meta["contract_version"] == contract.VERSION,
            "unsupported_capture")
    job = restore_job(meta, sid)
    require(job.key == folder.name and job.path == spec["path"] and spec["status"] == "observed"
            and job.target_type in {"keyword", "target"}, "job_not_allowed")
    if job.campaign_id is not None:
        require(meta["request"].get("campaign_id") == job.campaign_id, "invalid_campaign_scope")
    raw = _file(folder, "manifest.json").read_bytes()
    m = contract.strict_loads(raw)
    size = meta["page_size"]
    require(type(size) is int and 1 <= size <= 1000 and type(m["pages"]) is int
            and 1 <= m["pages"] <= 9_999_999 and type(m["records"]) is int
            and type(m["total"]) is int and 0 <= m["records"] <= m["total"]
            and m["total"] == meta["total"], "invalid_counts")
    status = "partial" if m["records"] < m["total"] else ("complete" if m["total"] else "empty")
    expected = dict(scope_key=job.key, scope=job.scope, pages=m["pages"], records=m["records"],
                    total=m["total"], status=status, failure=None,
                    pagination_complete=status != "partial", publishable=False)
    require(canonical(m) == canonical(expected), "manifest_not_usable")
    if status != "partial":
        _file(folder, "receipt.json")
    else:
        require(not (folder / "receipt.json").exists(), "conflicting_completion_marker")
    require(not (folder / f"{m['pages'] + 1:07}.receipt.json").exists(), "manifest_truncated")
    # Adding a suffix does not change the batch ID. Another observation of
    # the same target_type has a different first receipt and stays separate.
    batch = digest(canonical(["sp53/1", store, sid, job.key, digest(first), version]))
    return Source(folder, job, m, digest(raw), digest(first), size, version, store, batch)


@dataclass(frozen=True)
class Wire:
    meta: dict
    compressed: bytes
    raw: bytes
    previous_count: int
    next_cursor: str | None
    identities: list[UUID]
    issues: list[dict]

    @property
    def blocked(self):
        return any(i["blocking"] for i in self.issues)


def _notice(src, no):
    data = _file(src.folder, f"{no:07}.receipt.json").read_bytes()
    m = contract.strict_loads(data)
    require(data == collector._encode(m), "receipt_encoding_changed")
    if no == 1:
        require(digest(data) == src.first_hash, "first_receipt_changed")
    return m


def read_wire(src, no, through, cursor):
    """Reconstruct the signed-off request and check the raw response, one page at a time."""
    src.unchanged()
    require(1 <= no <= src.manifest["pages"], "page_out_of_range")
    m = _notice(src, no)
    zipped = _file(src.folder, f"{no:07}.json.gz").read_bytes()
    raw = gzip.decompress(zipped)
    payload = collector._safe_body(raw)
    require("nextToken" not in payload and payload.get("total") == src.manifest["total"],
            "unexpected_pagination")
    p = collector._Progress()
    # Per-page scope and identity checks use exactly the collector's semantics.
    # Cross-page cursor and key uniqueness are independently enforced in PG.
    p.page, p.count, p.cursor, p.expected = no - 1, through, cursor, src.manifest["total"]
    params = src.job.request(src.size, no, through, cursor)
    expected = collector._receipt(src.job, params, collector._validate_observed(m["observed"]),
                                  p, payload, raw, src.size)
    require(canonical(m) == canonical(expected), "page_evidence_mismatch")
    if no < src.manifest["pages"]:
        require(p.status == "partial", "premature_end")
    else:
        require(p.count == src.manifest["records"] and p.status == src.manifest["status"],
                "last_page_mismatch")
    rows = collector.business_rows(53, payload)
    require(len(p.keys) == len(rows), "identity_count_mismatch")
    review = contract.inspect_rows(53, rows, version=src.version) if rows else {"issues": []}
    issues = review["issues"]
    # Keep the original spelling. Only use normalized values to detect
    # contradictions between the separate keyword/target collection filters.
    for row_no, row in enumerate(rows, 1):
        kind = str(row.get("negative_type", "")).replace("_", "").replace("-", "").casefold()
        if kind in {"negativekeyword", "negativeasin", "negativebrand", "negativetarget"} and (
            (kind == "negativekeyword") != (src.job.target_type == "keyword")
        ):
            issues.append(dict(code="wrong_target_scope", path="negative_type", blocking=True,
                               first_row=row_no, count=1))
            break
    return Wire(m, zipped, raw, through, payload.get("next_token") or None,
                [UUID(bytes=h) for h in sorted(p.keys)], issues)


def _cursor_digest(value):
    return digest(value) if value else None


def _verify_registry(db, src):
    check_store(db, src.store, src.job.sid)
    for version in {contract.VERSION, src.version}:
        ep = canonical(contract.endpoint_contract(53, version))
        registered = db.execute("""SELECT endpoint, definition, definition_hash FROM v6.sys_contract
                                   WHERE version=%s AND endpoint_id=53""", (version,)).fetchone()
        require(registered and registered[0] == src.job.path and canonical(registered[1]) == ep
                and registered[2] == digest(ep), "contract_not_registered_or_changed")


def _open_batch(db, src):
    _verify_registry(db, src)
    values = (src.store, src.job.sid, src.job.key, canonical(src.job.scope), contract.VERSION,
              src.version, src.first_hash, src.manifest["total"], src.size)
    with db.transaction():
        db.execute("""INSERT INTO v6.bulk_batch
            (batch_id,store_id,sid,scope_id,scope,collector_version,contract_version,
             first_receipt_sha256,expected_rows,page_size)
            VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s) ON CONFLICT (batch_id) DO NOTHING""",
                   (src.batch, *values))
        prior = db.execute("""SELECT store_id,sid,scope_id,scope,collector_version,contract_version,
            first_receipt_sha256,expected_rows,page_size,page_count,received_rows,state,
            manifest_sha256,receipts_sha256,issue FROM v6.bulk_batch WHERE batch_id=%s FOR UPDATE""",
                           (src.batch,)).fetchone()
        require(prior and (*prior[:3], canonical(prior[3]), *prior[4:9]) == values,
                "wrong_batch_origin")
        pages, rows, state, manifest_sha, receipts_sha, issue = prior[9:]
        require(pages <= src.manifest["pages"] and rows <= src.manifest["records"],
                "capture_truncated")
        require(state != "quarantine", "batch_quarantined")
        if state != "partial":
            require(manifest_sha == src.manifest_hash and pages == src.manifest["pages"]
                    and rows == src.manifest["records"]
                    and receipts_sha == _file_digest(_file(src.folder, "receipt.json")),
                    "completed_source_changed")
        return pages, rows, state, issue


def _file_digest(path):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(256 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _values(wire):
    m = wire.meta
    return (instant(m["observed"]), canonical(m), digest(collector._encode(m)), m["records"],
            m["records_through_page"], m["sha256"], hashlib.sha256(wire.compressed).digest(),
            wire.compressed, _cursor_digest(wire.next_cursor), wire.identities, canonical(wire.issues))


def _stage(db, src, wire, *, replay):
    no = wire.meta["page"]
    expected = _values(wire)
    with db.transaction():
        if not replay:
            db.execute("""INSERT INTO v6.bulk_page
               (batch_id,page_no,observed_at,receipt,receipt_sha256,row_count,through_count,body_sha256,
                gzip_sha256,body_gzip,next_cursor_sha256,identities,field_issues)
               VALUES (%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s::uuid[],%s::jsonb)""",
                       (src.batch, no, *expected))
        saved = db.execute("""SELECT observed_at,receipt,receipt_sha256,row_count,through_count,body_sha256,
                   gzip_sha256,body_gzip,next_cursor_sha256,identities,field_issues
               FROM v6.bulk_page WHERE batch_id=%s AND page_no=%s""", (src.batch, no)).fetchone()
        require(saved and (saved[0], canonical(saved[1]), *saved[2:-1], canonical(saved[-1])) == expected
                and gzip.decompress(saved[7]) == wire.raw, "page_readback_mismatch")
        if not replay:
            issue = "field_contract_failed" if wire.blocked else None
            updated = db.execute("""UPDATE v6.bulk_batch SET page_count=%s, received_rows=%s,
                  issue=coalesce(issue,%s)
                WHERE batch_id=%s AND state='partial' AND page_count=%s AND received_rows=%s
                RETURNING page_count,received_rows""",
                (no, wire.meta["records_through_page"], issue, src.batch, no - 1,
                 wire.previous_count)).fetchone()
            require(updated == (no, wire.meta["records_through_page"]), "checkpoint_mismatch")
        src.unchanged()


def _anchor(db, src, no):
    """Recheck the committed predecessor and recover its cursor, never its raw token in metadata."""
    if no == 0:
        return 0, None
    row = db.execute("""SELECT receipt,receipt_sha256,through_count,body_sha256,gzip_sha256,
        body_gzip,next_cursor_sha256,identities FROM v6.bulk_page
        WHERE batch_id=%s AND page_no=%s""", (src.batch, no)).fetchone()
    m = _notice(src, no)
    require(row and canonical(row[0]) == canonical(m) and row[1] == digest(collector._encode(m))
            and row[2] == m["records_through_page"] and row[3] == m["sha256"]
            and row[4] == hashlib.sha256(row[5]).digest()
            and row[5] == _file(src.folder, f"{no:07}.json.gz").read_bytes(), "anchor_mismatch")
    raw = gzip.decompress(row[5])
    require(digest(raw) == m["sha256"], "anchor_body_mismatch")
    payload = collector._safe_body(raw)
    identities = set()
    rows = collector.business_rows(53, payload)
    collector._check_scopes(src.job, rows)
    collector._check_keys(53, rows, identities)
    token = payload.get("next_token") or None
    require([UUID(bytes=h) for h in sorted(identities)] == row[7] and token
            and _cursor_digest(token) == row[6] and m["status"] == "partial", "invalid_anchor")
    return row[2], token


def _aggregate_digest(db, src):
    """Compare PG receipts against the collector's final array without loading it."""
    h = hashlib.sha256(b"[")
    through, count, previous = 0, 0, None
    status = src.manifest["status"]
    with db.cursor(name="bulk_seal_pages") as stream:
        stream.itersize = 64
        stream.execute("""SELECT page_no,receipt,receipt_sha256,next_cursor_sha256,
                           gzip_sha256=sha256(body_gzip), observed_at
                           FROM v6.bulk_page WHERE batch_id=%s ORDER BY page_no""", (src.batch,))
        for count, (no, m, sha, cursor, zipped_ok, observed) in enumerate(stream, 1):
            through += m["records"]
            last = count == src.manifest["pages"]
            require(no == count and zipped_ok and sha == digest(collector._encode(m))
                    and m["scope_key"] == src.job.key and m["total"] == src.manifest["total"]
                    and m["request"].get("campaign_id") == src.job.campaign_id
                    and m["records_through_page"] == through and instant(m["observed"]) == observed
                    and m["request"].get("cursor_sha256") == previous and (last or cursor)
                    and m["status"] == (status if last else "partial"), "stored_chain_mismatch")
            previous = cursor
            if no > 1:
                h.update(b",")
            h.update(collector._encode({**m, "capture_state": status}))
    h.update(b"]")
    require(count == src.manifest["pages"] and through == src.manifest["total"]
            and h.hexdigest() == _file_digest(_file(src.folder, "receipt.json")),
            "final_receipt_mismatch")
    return h.hexdigest()


def _check_extent(src):
    """Reject unacknowledged suffixes or orphaned bodies, including gaps beyond N+1."""
    count = bodies = 0
    with os.scandir(src.folder) as entries:
        for entry in entries:
            name = entry.name
            if not name.endswith((".receipt.json", ".json.gz")):
                continue
            no = name[:7]
            require(no.isascii() and no.isdigit() and 1 <= int(no) <= src.manifest["pages"]
                    and name in {no + ".receipt.json", no + ".json.gz"}
                    and entry.is_file(follow_symlinks=False), "unexpected_spool_file")
            if name.endswith(".receipt.json"):
                count += 1
            else:
                bodies += 1
    require(count == bodies == src.manifest["pages"], "incomplete_spool")


def _seal(db, src):
    """Only the terminal transaction can make a snapshot readable."""
    src.unchanged()
    require(src.manifest["status"] in ("complete", "empty"), "capture_incomplete")
    _check_extent(src)
    with db.transaction():
        # One sort, allowed to spill. No million-key Python set, WAL-heavy
        # per-row index or session-persistent temporary table.
        db.execute("SET LOCAL work_mem='16MB'")
        db.execute("SET LOCAL max_parallel_workers_per_gather=0")
        db.execute("SET LOCAL enable_hashagg=off")
        aggregate = _aggregate_digest(db, src)
        duplicate = db.execute("""SELECT 1 FROM v6.bulk_page p
                  CROSS JOIN LATERAL unnest(p.identities) AS k(identity_key)
                  WHERE p.batch_id=%s GROUP BY k.identity_key HAVING count(*)>1 LIMIT 1""",
                               (src.batch,)).fetchone()
        issue = "duplicate_identity" if duplicate else None
        src.unchanged()
        _check_extent(src)
        result = db.execute("""UPDATE v6.bulk_batch SET
            state=CASE WHEN issue IS NOT NULL OR %s::text IS NOT NULL THEN 'quarantine'
                       WHEN received_rows=0 THEN 'empty' ELSE 'checked' END,
            issue=coalesce(issue,%s),manifest_sha256=%s,receipts_sha256=%s, verified_at=clock_timestamp()
            WHERE batch_id=%s AND state='partial' AND page_count=%s AND received_rows=expected_rows
            RETURNING state,issue""",
            (issue, issue, src.manifest_hash, aggregate, src.batch, src.manifest["pages"])).fetchone()
        require(result, "seal_checkpoint_mismatch")
        return result


def ingest(db, folder, store, sid, *, version=contract.V3_VERSION, max_pages=None, start_page=None):
    """Commit at most max_pages independent pages, resuming at the verified checkpoint.

    Specify start_page to audit an earlier range. No caller may skip a gap.
    Replaying a completed snapshot rechecks all pages unless explicitly bounded.
    """
    require(db.autocommit and db.info.transaction_status == 0, "idle_autocommit_required")
    for limit in (max_pages, start_page):
        require(limit is None or type(limit) is int and limit > 0, "invalid_page_range")
    src = source(folder, store, sid, version)
    lock = ("v6.bulk:" + src.batch,)
    taken = db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))", lock).fetchone()
    require(taken and taken[0], "bulk_job_busy")
    try:
        pages, rows, state, issue = _open_batch(db, src)
        available = src.manifest["pages"]
        first = start_page or (min(pages + 1, available) if state == "partial" else 1)
        require(first <= min(pages + 1, available), "cannot_skip_pages")
        end = min(available, first + max_pages - 1) if max_pages else available
        through, token = _anchor(db, src, first - 1)
        if first == pages + 1:
            require(through == rows, "resume_count_mismatch")
        added = 0
        for no in range(first, end + 1):
            wire = read_wire(src, no, through, token)
            replay = no <= pages
            _stage(db, src, wire, replay=replay)
            through, token = wire.meta["records_through_page"], wire.next_cursor
            if not replay:
                pages, rows = no, through
                added += 1
                if wire.blocked:
                    issue = "field_contract_failed"
        src.unchanged()
        if pages == end == available and state == "partial" and src.manifest["pagination_complete"]:
            state, issue = _seal(db, src)
        return {"batch": src.batch, "state": state, "issue": issue, "pages": pages,
                "rows": rows, "expected": src.manifest["total"], "added_pages": added,
                "checked_from": first, "checked_through": end, "version": version}
    finally:
        db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", lock)


# Offline parameterized source for INSERT ... SELECT into a chosen partition.
# Keep this separate from the application. There is no extension or stored
# function to enable, and the decompressed value is not retained as another ODS.
ROWS_SQL = """
WITH input AS (SELECT %s::bytea AS raw),
page AS (
    SELECT p.batch_id,p.page_no,p.observed_at,p.row_count,
           convert_from(i.raw,'UTF8')::jsonb->'data' AS items
    FROM v6.bulk_complete b JOIN v6.bulk_page p USING (batch_id) CROSS JOIN input i
    WHERE b.batch_id=%s AND p.page_no=%s AND p.page_no BETWEEN 1 AND b.page_count
      AND p.body_sha256=encode(sha256(i.raw),'hex') AND p.gzip_sha256=sha256(p.body_gzip)
)
SELECT page.batch_id,page.page_no,x.row_no,page.observed_at,
       x.item->>'profile_id' AS profile_id,x.item->>'campaign_id' AS campaign_id,
       x.item->>'ad_group_id' AS ad_group_id,x.item->>'target_id' AS target_id,
       x.item->>'negative_type' AS negative_type,x.item->>'negative_text' AS negative_text,
       x.item->>'negative_match_type' AS negative_match_type,x.item->>'state' AS state,
       x.item AS raw_payload
FROM page CROSS JOIN LATERAL jsonb_array_elements(page.items) WITH ORDINALITY AS x(item,row_no)
WHERE jsonb_array_length(page.items)=page.row_count
ORDER BY x.row_no
"""


def read_page(db, batch_id, page_no):
    """Unpack one verified page for offline projection. Never print business values."""
    require(type(page_no) is int and page_no > 0, "invalid_page")
    with db.transaction():
        page = db.execute("""SELECT p.body_gzip,p.gzip_sha256,p.body_sha256,p.row_count
                       FROM v6.bulk_complete b JOIN v6.bulk_page p USING (batch_id)
                       WHERE b.batch_id=%s AND p.page_no=%s AND p.page_no<=b.page_count""",
                          (batch_id, page_no)).fetchone()
        require(page and hashlib.sha256(page[0]).digest() == page[1], "unavailable_page")
        raw = gzip.decompress(page[0])
        require(digest(raw) == page[2], "corrupt_page")
        rows = db.execute(ROWS_SQL, (raw, batch_id, page_no)).fetchall()
        origin = collector.business_rows(53, collector._safe_body(raw))
        require(len(rows) == len(origin) == page[3] and all(
            row[2] == i and canonical(row[-1]) == canonical(origin[i-1])
            for i, row in enumerate(rows, 1)), "projection_readback_mismatch")
        return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", required=True, type=Path)
    parser.add_argument("--store", required=True)
    parser.add_argument("--sid", required=True, type=int)
    parser.add_argument("--version", default=contract.V3_VERSION)
    parser.add_argument("--max-pages", type=int)
    parser.add_argument("--start-page", type=int)
    args = parser.parse_args()
    try:
        with connect() as db:
            result = ingest(db, args.folder, args.store, args.sid, version=args.version,
                            max_pages=args.max_pages, start_page=args.start_page)
    except Exception as exc:
        # No backend diagnostics, cursor material, raw values or file names.
        reason = str(exc) if isinstance(exc, (InvalidEvidence, collector.CaptureError)) else type(exc).__name__
        print(canonical({"state": "refused", "reason": reason}))
        return 2
    print(canonical(result))
    return 0 if result["state"] in {"checked", "empty"} else 3 if result["state"] == "partial" else 2


if __name__ == "__main__":
    raise SystemExit(main())
