"""Build and read exact, immutable-release product windows in a PostgreSQL preview test database."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, timedelta
import os
from pathlib import Path
import re

from lx_contract import strict_loads
import v6_context
from v6_metrics import InvalidEvidence
import v6_read as read
from v6_store import canonical, connect, digest

LAYOUT = "product-directory-amount-desc-v1"
BLOCK = 50
MAX_ITEMS = 50000


def _require(check, code="invalid_product_projection"):
    if not check:
        raise InvalidEvidence(code)


def _test(name):
    return (isinstance(name, str) and len(name) <= 63 and
            re.fullmatch(r"(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)", name) is not None)


def eligible(filters, search, sort, descending):
    return (search == "" and sort == "amount" and descending is True and not filters.parents
            and not filters.children and not filters.skus and not filters.unassigned
            and not filters.include_unassigned and filters.category in (None, "ALL"))


@dataclass(frozen=True)
class Binding:
    key: str
    fields: tuple
    batches: tuple

    @classmethod
    def from_release(cls, release, level, reference):
        meta = release.meta
        _require(level in read._GROUP and meta["stage"] == "preview" and
                 (reference is None or level == "child" and release.start < release.end))
        fields = (release.store, release.scope, release.release_id, meta["stage"],
                  meta["manifest_sha256"], release.start, release.end, level, reference,
                  meta["dictionary"], LAYOUT)
        days = sorted((str(day), bid) for day, bid in release.batches.items())
        batches = tuple(bid for _, bid in days) + ((reference,) if reference else ())
        key = digest(canonical([[str(f) if type(f) is date else f for f in fields],
                                release.sid, meta["currency"], meta["timezone"], BLOCK, days]))
        return cls(key, fields, batches)

    def revision(self, db):
        # A corrected receipt, changed source timestamp, or dump/restore invalidates the old window.
        # Values from the immutable fact and ODS layers are never updated by this module.
        rows = db.execute("""SELECT batch_id,xmin::text,received_rows,expected_rows
             FROM v6.sys_batch WHERE store_id=%s AND scope_id=%s AND batch_id=ANY(%s::text[])
             AND state='checked' AND verified_at IS NOT NULL ORDER BY batch_id COLLATE "C" """,
             (*self.fields[:2], list(self.batches))).fetchall()
        _require([r[0] for r in rows] == sorted(self.batches), "projection_batch_mismatch")
        return digest(canonical(rows))


def _root(key, revision, total, hashes):
    return digest(canonical([key, revision, total, hashes]))


def _encode(rows, labels):
    blocks, seen = [], set()
    for offset in range(0, len(rows), BLOCK):
        block = []
        for i, row in enumerate(rows[offset:offset+BLOCK], offset+1):
            key = row["group_key"]
            _require(row["position"] == i and key not in seen and key in labels, "projection_key_mismatch")
            seen.add(key)
            block.append([row, labels[key]])
        blocks.append(canonical(block))
    _require(seen == labels.keys(), "projection_label_mismatch")
    return blocks


def _slice(total, page, size, hashes, records):
    lo, hi = (page-1)*size, min(page*size, total)
    first, stop = lo//BLOCK, (hi+BLOCK-1)//BLOCK
    _require(0 < total <= MAX_ITEMS and len(hashes) == (total+BLOCK-1)//BLOCK)
    if lo >= hi:
        _require(not records)
        return total, [], {}
    _require([n for n, _ in records] == list(range(first, stop)))
    rows, labels = [], {}
    for n, body in records:
        _require(digest(body) == hashes[n])
        block = strict_loads(body)
        _require(isinstance(block, list) and len(block) == min(BLOCK, total-n*BLOCK))
        for index, (row, label) in enumerate(block, n*BLOCK):
            if lo <= index < hi:
                key = row["group_key"]
                _require(row["position"] == index+1 and key not in labels and isinstance(label, dict))
                rows.append(row)
                labels[key] = label
    _require(len(rows) == max(0, hi-lo))
    return total, rows, labels


def _load(db, binding, page, size):
    header = db.execute("""
        SELECT item_count,block_hashes,root_sha256,store_id,scope_id,release_id,stage,manifest_sha256,
               first_day,last_day,level,reference_batch,dictionary_version,layout_version
          FROM v6.dws_product_window WHERE projection_id=%s""", (binding.key,)).fetchone()
    if header is None:
        return None
    total, hashes, root = header[:3]
    _require(header[3:] == binding.fields)
    _require(root == _root(binding.key, binding.revision(db), total, hashes))
    lo, hi = (page-1)*size, min(total, page*size)
    records = [] if lo >= hi else db.execute("""
        SELECT block_no,payload FROM v6.dws_product_window_block
         WHERE projection_id=%s AND block_no BETWEEN %s AND %s ORDER BY block_no""",
        (binding.key, lo//BLOCK, (hi-1)//BLOCK)).fetchall()
    return _slice(total, page, size, hashes, records)


def lookup(db, release, filters, level, page, size, search, sort, descending, reference):
    """Only derivative failures may fall back. Source release validation stays outside the savepoint."""
    if (release.meta["stage"] != "preview" or not eligible(filters, search, sort, descending)
            or not _test(db.info.dbname)):
        return None
    binding = Binding.from_release(release, level, reference)
    try:
        with db.transaction():
            return _load(db, binding, page, size)
    except (ValueError, TypeError, KeyError, IndexError):
        return None
    except Exception as exc:
        if getattr(exc, "sqlstate", None) in ("42P01", "42703", "42501", "3F000"):
            return None
        raise


def _guard(db):
    _require(_test(db.info.dbname) and 180000 <= db.info.server_version < 190000
             and db.execute("SELECT current_database()").fetchone() == (db.info.dbname,),
             "pg18_test_database_required")
    ctx = v6_context.binding(db)
    _require(ctx["stage"] == "preview", "preview_required")
    return ctx


def install(db):
    with db.transaction():
        _guard(db)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('v6:product-window-schema',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf-8"))
    return {"status": "installed", "layout": LAYOUT}


def _materialize(db, release, level, reference):
    binding = Binding.from_release(release, level, reference)
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (binding.key,))
    revision = binding.revision(db)
    filters = read.Filters.parse(None, None, None, False)
    total, rows = read._page(db, release, filters, level, 1, MAX_ITEMS, "", "amount", True, reference)
    _require(0 < total <= MAX_ITEMS and len(rows) == total, "projection_size_or_count_mismatch")
    labels = read._labels(db, release, filters, level, [r["group_key"] for r in rows])
    for row in rows:
        read._metrics(row, release.start, release.end, level == "child",
                      reference=reference, control=row.get("control"))
    blocks = _encode(rows, labels)
    hashes = [digest(body) for body in blocks]
    root = _root(binding.key, revision, total, hashes)
    db.execute("""INSERT INTO v6.dws_product_window
        (projection_id,store_id,scope_id,release_id,stage,manifest_sha256,first_day,last_day,
         level,reference_batch,dictionary_version,layout_version,item_count,block_hashes,root_sha256)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(projection_id) DO UPDATE SET
            item_count=excluded.item_count,block_hashes=excluded.block_hashes,
            root_sha256=excluded.root_sha256,built_at=clock_timestamp()""",
        (binding.key, *binding.fields, total, hashes, root))
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO v6.dws_product_window_block(projection_id,block_no,payload)
            VALUES (%s,%s,%s) ON CONFLICT(projection_id,block_no)
            DO UPDATE SET payload=excluded.payload""",
            [(binding.key, n, body) for n, body in enumerate(blocks)])
    # Compare the entire ordered, decimal-preserving read-back before committing either level.
    saved = _load(db, binding, 1, total)
    _require(saved is not None and saved[0] == total and _encode(*saved[1:]) == blocks,
             "projection_readback_mismatch")
    return dict(level=level, total=total, blocks=len(blocks), projection_id=binding.key,
                content_sha256=digest(canonical(hashes)), period_control=reference is not None)


def build(db, release_id, start=None, end=None):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        _guard(db)
        _require(type(release_id) is int and 0 < release_id < 2**63, "release_id_required")
        ctx = v6_context.current(db, release_id=release_id)
        _require((start is None) == (end is None), "both_dates_required")
        if end is None:
            end = ctx["closed_through"]
            _require(end is not None, "closed_day_required")
            start = max(ctx["first"], end-timedelta(days=29))
        release = read._release(db, ctx["store_id"], ctx["scope_id"], release_id, start, end, ctx["stage"])
        span = release.start, release.end
        ref = read._references(db, release, [span]).get(span)
        levels = [_materialize(db, release, "parent", None), _materialize(db, release, "child", ref)]
    return dict(status="built", stage="preview", release_id=release_id, first=str(start), last=str(end),
                manifest_sha256=release.meta["manifest_sha256"], layout=LAYOUT, windows=levels)


def _target(name):
    _require(_test(name), "test_database_required")
    if name == "v6_benchmark_test":
        from v6_benchmark import Target, lane
        return Target.parse(name).dsn, lane(name)
    from psycopg.conninfo import conninfo_to_dict
    dsn = os.environ.get("RUIYI_V6_DSN", "").strip()
    _require(dsn and conninfo_to_dict(dsn).get("dbname") == name, "test_dsn_mismatch")
    return dsn, nullcontext()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    setup = sub.add_parser("install")
    setup.add_argument("--database", required=True)
    bake = sub.add_parser("build")
    bake.add_argument("--database", required=True)
    bake.add_argument("--release-id", type=int, required=True)
    bake.add_argument("--start", type=date.fromisoformat)
    bake.add_argument("--end", type=date.fromisoformat)
    args = parser.parse_args(argv)
    try:
        dsn, lane = _target(args.database)
        with lane, connect(dsn) as db:
            _require(db.info.dbname == args.database, "test_dsn_mismatch")
            result = install(db) if args.action == "install" else build(db, args.release_id, args.start, args.end)
    except Exception as exc:
        code = str(exc) if isinstance(exc, InvalidEvidence) else "projection_failed"
        print(canonical(dict(status="blocked", reason=code if re.fullmatch("[a-z0-9_]+", code) else "invalid_evidence")))
        return 2
    print(canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
