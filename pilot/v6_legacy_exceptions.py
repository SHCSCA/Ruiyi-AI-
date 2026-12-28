"""Read-only review of quarantined search rows and count-only session exclusions.

Use the approved migration's --legacy-batch. An optional --frozen-terms
must be a standalone, offline copy of the original search-terms database.
This tool never selects a live release or issues an approval.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import timezone
import json
from pathlib import Path
import sqlite3

import v6_context
import v6_legacy as legacy
from v6_metrics import InvalidEvidence
from v6_store import connect


VERSION = "v6.legacy-exceptions.1"
TERM_FILE = "search-terms/search-terms.sqlite3"
TERM_TABLE = "search_term_daily"
TERMS = TERM_FILE + "#" + TERM_TABLE
SESSION = "auth/accounts.sqlite3#pilot_session"
TERM_KEY = ["store_id", "report_date", "term_id"]
SAFE_FAILURES = {
    "invalid_options", "read_only_required", "store_not_authorized", "pg_backend_not_enabled",
    "invalid_read_stage", "unregistered_scope", "batch_not_in_scope", "source_identity_mismatch",
    "manifest_mismatch", "count_mismatch", "unexpected_destination", "invalid_term_source",
    "session_exclusion_mismatch", "source_count_mismatch", "source_digest_mismatch",
    "term_owner_mismatch", "ordinal_mismatch", "payload_mismatch", "orphan_quarantine",
    "invalid_quarantine",
}


def _check(condition, code):
    if not condition:
        raise legacy.LegacyError(code)


def _ref(batch, kind, *parts):
    # Tie the review token to one snapshot. Do not expose a reusable raw row
    # fingerprint, source id, batch id, store name, sid, path or payload.
    return legacy.digest([VERSION, batch, kind, *parts])[:32]


def _manifest(db, ctx, batch):
    store, sid = ctx["store_id"], ctx["sid"]
    bound = db.execute("""SELECT 1 FROM v6.legacy_batch
        WHERE batch_id=%s AND store_id=%s AND sid=%s AND mapping_version=%s""",
        (batch, store, sid, legacy.VERSION)).fetchone()
    _check(bound == (1,), "batch_not_in_scope")
    rows = db.execute("""
        SELECT s.source_id,s.origin,s.source_kind,s.disposition,s.descriptor::text,s.content_sha256,
               s.row_count,s.loaded_count,s.rejected_count,s.excluded_count,s.first_day,s.last_day,
               (SELECT count(*) FROM v6.legacy_row r WHERE r.source_id=s.source_id),
               (SELECT count(*) FROM v6.legacy_account a WHERE a.source_id=s.source_id),
               (SELECT count(*) FROM v6.legacy_quarantine q WHERE q.source_id=s.source_id)
          FROM v6.legacy_manifest m JOIN v6.legacy_source s USING(source_id,store_id,origin)
         WHERE m.batch_id=%s AND m.store_id=%s""", (batch, store))
    receipts = {}
    counts = Counter()
    for key, origin, kind, state, desc, sha, n, loaded, rejected, skipped, first, last, data, accounts, errors in rows:
        r = legacy.Receipt(origin, kind, state, legacy.parse_json(desc), sha, n, loaded, rejected, skipped,
                           str(first) if first else None, str(last) if last else None)
        _check(key == r.identity(store, sid), "source_identity_mismatch")
        _check(origin not in receipts, "manifest_mismatch")
        _check(n == loaded + rejected + skipped and min(loaded, rejected, skipped) >= 0
               and errors == rejected and data + accounts == loaded, "count_mismatch")
        _check(not (data if origin == "auth/accounts.sqlite3#pilot_user" else accounts),
               "unexpected_destination")
        receipts[origin] = r
        counts.update(reported=n, loaded=loaded, quarantined=rejected, excluded=skipped,
                      partial_sources=int(state == "partial"), missing_sources=int(state == "missing"),
                      unsupported_sources=int(state == "unsupported"))
    _check(receipts and legacy.snapshot_id(receipts.values(), store, sid) == batch, "manifest_mismatch")
    return receipts, dict(counts, sources=len(receipts))


def _terms(db, ctx, receipt):
    """Recompute accepted row digests plus ordered quarantine locators and reasons."""
    store, sid = ctx["store_id"], ctx["sid"]
    _check(receipt.source_kind == "sqlite" and receipt.excluded_count == 0
           and receipt.disposition == ("partial" if receipt.rejected_count else "loaded")
           and receipt.descriptor.get("pk") == TERM_KEY, "invalid_term_source")
    key = receipt.identity(store, sid)
    quarantine = {}

    def checked():
        for ordinal, item in enumerate(legacy.stored_items(db, key, receipt), 1):
            if item.reason is not None:
                _check(item.reason and item.payload is None and legacy.HEX.fullmatch(item.sha),
                       "invalid_quarantine")
                quarantine[ordinal] = (item.sha, item.reason)
            else:
                row = item.payload
                _check(isinstance(row, dict) and row.get("store_id") == store
                       and row.get("store", store) == store and str(row.get("sid", sid)) == str(sid)
                       and set(item.key) == set(TERM_KEY)
                       and all(item.key[k] is not None and item.key[k] == row.get(k) for k in TERM_KEY)
                       and item.day == row["report_date"], "term_owner_mismatch")
            yield item

    source = legacy.Source(TERMS, "sqlite", receipt.descriptor, receipt.row_count,
                           disposition=receipt.disposition)
    _check(legacy.summarize(source, checked()) == receipt, "source_digest_mismatch")
    return quarantine


def _sessions(receipt):
    # There never was an ordinal, credential, expiration date or session hash
    # in this snapshot. Verify only the sealed count and the empty item stream.
    source = legacy.Source(SESSION, "sqlite", {}, receipt.row_count, disposition="excluded_sessions")
    _check(legacy.summarize(source, ()) == receipt, "session_exclusion_mismatch")
    return receipt.excluded_count


def _frozen_terms(path, ctx, receipt, quarantine):
    """Optional independent replay. Never open an account database or a live data root."""
    if path is None:
        return {"status": "pending", "reason": "frozen_copy_not_supplied"}, set()
    store, sid = ctx["store_id"], ctx["sid"]
    try:
        file = Path(path).absolute()
        if not file.exists():
            return {"status": "missing", "reason": "frozen_copy_missing"}, set()
        if (not file.is_file() or file.resolve(strict=True) != file
                or any(Path(str(file) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))):
            return {"status": "pending", "reason": "standalone_copy_required"}, set()
        owners, matched = set(), set()
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            db.execute("BEGIN")
            tables = {r[1]: r[2] for r in db.execute("PRAGMA main.table_list")}
            if tables.get(TERM_TABLE) != "table" or "pilot_session" in tables or "pilot_user" in tables:
                return {"status": "pending", "reason": "unexpected_copy_schema"}, set()
            source = legacy.sqlite_table(db, TERM_FILE, TERM_TABLE, store, sid)
            if source.descriptor["pk"] != TERM_KEY:
                return {"status": "pending", "reason": "unexpected_copy_schema"}, set()

            def original():
                cursor = db.execute("""SELECT * FROM main.search_term_daily
                                       ORDER BY store_id,report_date,term_id""")
                names = [col[0] for col in cursor.description]
                for ordinal, fields in enumerate(cursor, 1):
                    row = dict(zip(names, fields))
                    item = legacy.convert(row, TERM_KEY, store, sid, TERM_TABLE)
                    if quarantine.get(ordinal) == (item.sha, item.reason):
                        matched.add(ordinal)
                        owner = row.get("store_id")
                        if (item.reason == "store_mismatch" and isinstance(owner, str) and owner.strip()
                                and owner.strip().casefold() != store.strip().casefold()):
                            owners.add(ordinal)
                    yield item

            # Early receipts authenticated each reason in the ordered digest
            # but omitted the redundant rejected_reasons summary.
            if receipt.disposition == "partial" and "rejected_reasons" not in receipt.descriptor:
                source.disposition = "partial"
            replay = legacy.summarize(source, original())
        if replay != receipt or len(matched) != len(quarantine):
            return {"status": "pending", "reason": "frozen_copy_mismatch",
                    "matching_locators": len(matched)}, set()
        return {"status": "confirmed", "reason": "whole_source_matches",
                "matching_locators": len(matched)}, owners
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError, RecursionError):
        return {"status": "pending", "reason": "frozen_copy_unreadable"}, set()


def _missing(receipt):
    return receipt is None or receipt.disposition == "missing"


def _review(db, ctx, batch, frozen_terms):
    receipts, counts = _manifest(db, ctx, batch)
    search, sessions = receipts.get(TERMS), receipts.get(SESSION)
    items = []
    terms = {"status": "missing"}
    excluded = {"status": "missing"}
    mismatches = skipped = 0
    if not _missing(search):
        quarantine = _terms(db, ctx, search)
        frozen, distinct = _frozen_terms(frozen_terms, ctx, search, quarantine)
        terms = dict(status="confirmed", disposition=search.disposition, reported=search.row_count,
                     loaded=search.loaded_count, quarantined=search.rejected_count,
                     ordered_digest="confirmed", loaded_store_keys="confirmed", frozen_copy=frozen)
        for ordinal, (sha, reason) in sorted(quarantine.items()):
            mismatch = reason == "store_mismatch"
            mismatches += int(mismatch)
            items.append(dict(kind="daily_search", ordinal=ordinal, count=1,
                              review_ref=_ref(batch, "term", ordinal, sha),
                              reason="store_mismatch" if mismatch else "other_rejection",
                              destination="quarantine_locator_only", pg_record="confirmed",
                              original_row=frozen["status"],
                              distinct_store_key="confirmed" if ordinal in distinct else "pending",
                              review="pending", action="verify_owner_and_retention"))
    if not _missing(sessions):
        skipped = _sessions(sessions)
        excluded = dict(status="confirmed", reported=sessions.row_count, excluded=skipped,
                        stored_rows=0, evidence="count_only")
        if skipped:
            items.append(dict(kind="legacy_session", ordinal=None, count=skipped,
                              review_ref=_ref(batch, "count_only", skipped),
                              reason="excluded_sessions", destination="not_migrated",
                              pg_record="confirmed", original_row="not_collected",
                              revocation="pending", review="pending", action="verify_revocation_and_rotation"))
    counts.update(store_mismatch=mismatches, other_rejections=counts["quarantined"] - mismatches,
                  other_exclusions=counts["excluded"] - skipped,
                  itemized=sum(i["count"] for i in items),
                  outside_review=counts["quarantined"] - terms.get("quarantined", 0) + counts["excluded"] - skipped)
    # The comparison is with the observed M1 handover, not a policy allowing
    # these rows or a replacement for the full readiness assessment.
    same_counts = (mismatches == 7 and skipped == 1 and counts["quarantined"] == 7
                   and counts["excluded"] == 1 and counts["partial_sources"] == 1)
    _check(counts["itemized"] + counts["outside_review"] ==
           counts["quarantined"] + counts["excluded"], "count_mismatch")
    return dict(schema=VERSION, decision="hold", human_review="pending", stage=ctx["stage"],
                snapshot_ref=_ref(batch, "snapshot"), manifest="confirmed", counts=counts,
                matches_handover_exception_counts=same_counts, search_terms=terms,
                sessions=excluded, items=items)


def inspect(db, batch, frozen_terms=None):
    _check(isinstance(batch, str) and legacy.HEX.fullmatch(batch), "invalid_options")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute("SET LOCAL statement_timeout = '120s'")
        now, locked, isolation = db.execute("""SELECT transaction_timestamp(),
            current_setting('transaction_read_only'),current_setting('transaction_isolation')""").fetchone()
        _check(locked == "on" and isolation == "repeatable read", "read_only_required")
        result = _review(db, v6_context.binding(db), batch, frozen_terms)
        result["checked_at"] = now.astimezone(timezone.utc).isoformat(timespec="seconds")
        return result


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise legacy.LegacyError("invalid_options")


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--legacy-batch", required=True)
    parser.add_argument("--frozen-terms", type=Path)
    try:
        args = parser.parse_args(argv)
        _check(legacy.HEX.fullmatch(args.legacy_batch), "invalid_options")
        with connect() as db:
            report = inspect(db, args.legacy_batch, args.frozen_terms)
        print(json.dumps(report, sort_keys=True, separators=(",", ":")))
        return 2
    except Exception as exc:
        reason = str(exc) if isinstance(exc, (legacy.LegacyError, InvalidEvidence)) else ""
        print(json.dumps({"decision": "hold", "reason": reason if reason in SAFE_FAILURES else "review_unavailable"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
