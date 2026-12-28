"""PostgreSQL user preferences, explicit legacy review replay and version-bound daily review."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
import re

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from asin_matrix_routes import require_same_origin
from matrix_preferences import Columns, PREF_KEY
from pilot_auth import INSPECTION_PATH
from v6_context import binding, current, enabled
from v6_metrics import InvalidEvidence, PT, instant
from v6_read import overview
from v6_release import checked, manifest_hash, matched, projection
from v6_store import canonical, connect, digest
from warehouse import WarehouseUnavailable

router = APIRouter()
HEX = re.compile("[a-f0-9]{64}")
OLD_PREF = "public.sys_user_preferences"
OLD_REVIEW = "public.sys_pilot_inspection"
SCOPE = "verified_product_daily"
DAY = timedelta(days=1)


def require(condition, code):
    if not condition:
        raise InvalidEvidence(code)


@contextmanager
def database():
    try:
        require(enabled(), "pg_backend_not_enabled")
        with connect() as db:
            yield db
    except InvalidEvidence:
        raise
    except Exception:
        raise WarehouseUnavailable("用户设置或巡检存储暂不可用") from None


def install(db):
    with db.transaction():
        binding(db)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('v6:preferences-schema',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf-8"))


def active_scope(username, store):
    with database() as db:
        ctx = binding(db, store)
        require(bool(username), "missing_principal")
        return username, ctx["store_id"], PREF_KEY


def saved(db, scope):
    user, store, key = scope
    require(bool(user) and key == PREF_KEY and binding(db, store)["store_id"] == store,
            "invalid_preference_scope")
    row = db.execute("""SELECT pref_value,revision,updated_at FROM v6.sys_user_preferences
                        WHERE user_id=%s AND store_id=%s AND pref_key=%s""", scope).fetchone()
    if row is not None:
        Columns.model_validate(row[0])
    return row


def _save(db, scope, value, revision, *, stamp=None, source=None):
    # A seed cannot supersede a user edit. Only newly accepted revisions enter history.
    if scope[2] == PREF_KEY:
        Columns.model_validate(value)
    require(isinstance(value, list) and type(revision) is int and revision > 0, "invalid_preference")
    conflict = "DO NOTHING" if source else """DO UPDATE SET pref_value=excluded.pref_value,
        revision=excluded.revision,updated_at=excluded.updated_at
        WHERE pref.revision=excluded.revision-1"""
    row = db.execute(f"""INSERT INTO v6.sys_user_preferences AS pref
            (user_id,store_id,pref_key,pref_value,revision,updated_at)
            VALUES (%s,%s,%s,%s::jsonb,%s,coalesce(%s::timestamptz,clock_timestamp()))
            ON CONFLICT (user_id,store_id,pref_key) {conflict}
            RETURNING pref_value,revision,updated_at""", (*scope, canonical(value), revision, stamp)).fetchone()
    if row:
        require(row[0] == value and row[1] == revision, "preference_readback_mismatch")
        db.execute("""INSERT INTO v6.sys_preference_revision
            (user_id,store_id,pref_key,pref_value,revision,updated_at,source_batch)
            VALUES (%s,%s,%s,%s::jsonb,%s,%s,%s)""", (*scope, canonical(value), revision, row[2], source))
    return row


def update(db, scope, columns, expected):
    """Caller owns the transaction. Serialize the initial insert as well as changes."""
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
               (canonical(["v6-preference", *scope]),))
    old = saved(db, scope)
    version = old[1] if old else 0
    if expected is not None and expected != version:
        return old, 412
    if old and old[0] == columns:
        return old, 200
    changed = _save(db, scope, columns, version + 1)
    if changed is None:  # A concurrent explicit import won the first insert.
        return saved(db, scope), 412
    return changed, 200


def _sources(db, ctx, batch):
    """Read only the two selected source payloads. Check the whole manifest by identity."""
    import v6_legacy as legacy
    store, sid = ctx["store_id"], ctx["sid"]
    require(HEX.fullmatch(batch), "invalid_legacy_batch")
    owner = db.execute("""SELECT store_id,sid,mapping_version FROM v6.legacy_batch
                          WHERE batch_id=%s AND verified_at IS NOT NULL""", (batch,)).fetchone()
    require(owner == (store, sid, legacy.VERSION), "legacy_scope_mismatch")
    manifest = db.execute("""
        SELECT s.source_id,s.origin,s.source_kind,s.disposition,s.descriptor::text,s.content_sha256,
               s.row_count,s.loaded_count,s.rejected_count,s.excluded_count,s.first_day,s.last_day
        FROM v6.legacy_manifest m JOIN v6.legacy_source s USING (source_id,store_id,origin)
        WHERE m.batch_id=%s AND m.store_id=%s ORDER BY s.origin""", (batch, store)).fetchall()
    receipts, selected = [], {}
    for source_id, origin, kind, state, desc, sha, n, loaded, rejected, excluded, first, last in manifest:
        r = legacy.Receipt(origin, kind, state, legacy.parse_json(desc), sha, n, loaded, rejected, excluded,
                           str(first) if first else None, str(last) if last else None)
        require(r.identity(store, sid) == source_id, "legacy_source_identity")
        receipts.append(r)
        if origin in (OLD_PREF, OLD_REVIEW):
            require(kind == "postgres" and state == "loaded" and loaded == n and
                    not rejected and not excluded and r.descriptor.get("scope") == "store",
                    "incomplete_legacy_source")
            selected[origin] = (source_id, r)
    require(legacy.snapshot_id(receipts, store, sid) == batch and selected.keys() == {OLD_PREF, OLD_REVIEW},
            "legacy_manifest_mismatch")
    for origin, (source_id, receipt) in selected.items():
        rows = db.execute("""SELECT ordinal,source_key::text,business_day,raw_payload::text,row_sha256
                             FROM v6.legacy_row WHERE source_id=%s ORDER BY ordinal""", (source_id,)).fetchall()
        items = []
        for i, (ordinal, key, day, raw, sha) in enumerate(rows, 1):
            payload = legacy.parse_json(raw)
            item = legacy.convert(payload, receipt.descriptor["pk"], store, sid, origin.split(".")[-1])
            require(ordinal == i and not item.reason and payload.get("store_id") == store and
                    item.key == legacy.parse_json(key) and item.day == (str(day) if day else None)
                    and sha == item.sha, "legacy_row_mismatch")
            items.append(item)
        src = legacy.Source(origin, "postgres", receipt.descriptor, receipt.row_count)
        require(legacy.summarize(src, items) == receipt, "legacy_source_digest")
        yield origin, source_id, [item.payload for item in items]


def _pilot_row(row):
    inspection, report = (date.fromisoformat(row[k]) for k in ("inspection_date", "report_date"))
    pub, evidence = row["publication_sha256"], row["evidence"]
    require(inspection - DAY == report and HEX.fullmatch(pub) and row["operator_id"] and
            isinstance(evidence, dict) and evidence.get("publication_sha256", pub) == pub, "invalid_pilot_review")
    return inspection, report, pub, row["operator_id"], instant(row["completed_at"]), canonical(evidence)


def import_snapshot(db, batch, store=None):
    with db.transaction():
        ctx = binding(db, store)
        store = ctx["store_id"]
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("v6-pref-import:" + store,))
        output = {}
        for origin, source_id, rows in _sources(db, ctx, batch):
            seen, inserted = set(), 0
            for n, row in enumerate(rows, 1):
                if origin == OLD_PREF:
                    key = row["user_id"], store, row["pref_key"]
                    require(all(isinstance(k, str) and k.strip() for k in key), "invalid_preference_owner")
                    saved_row = _save(db, key, row["pref_value"], row["revision"],
                                      stamp=instant(row["updated_at"]), source=batch)
                else:
                    data = _pilot_row(row)
                    key = data[0]
                    saved_row = db.execute("""INSERT INTO v6.legacy_pilot_inspection
                        (batch_id,store_id,source_id,ordinal,inspection_date,report_date,publication_sha256,
                         operator_id,completed_at,evidence) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
                        ON CONFLICT (batch_id,store_id,inspection_date) DO NOTHING RETURNING ordinal""",
                        (batch, store, source_id, n, *data)).fetchone()
                    stored = db.execute("""SELECT source_id,ordinal,report_date,publication_sha256,
                              operator_id,completed_at,evidence FROM v6.legacy_pilot_inspection
                              WHERE batch_id=%s AND store_id=%s AND inspection_date=%s""",
                              (batch, store, key)).fetchone()
                    require(stored == (source_id, n, *data[1:-1], row["evidence"]), "pilot_readback_mismatch")
                require(key not in seen, "duplicate_snapshot_key")
                seen.add(key)
                inserted += int(saved_row is not None)
            output[origin] = {"inserted": inserted, "retained": len(rows) - inserted}
        return output


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    store_id: str = Field(min_length=1, max_length=64)
    release_id: int = Field(strict=True, gt=0)
    revision: str = Field(pattern="^[a-f0-9]{64}$")


def _json(status, *, code=200, **fields):
    return Response(canonical({"status": status, **fields}), status_code=code, media_type="application/json",
                    headers={"Cache-Control": "no-store"})


def _today(db):
    return db.execute("SELECT (clock_timestamp() AT TIME ZONE %s)::date", (PT.key,)).fetchone()[0]


def _selection(ctx, today, release_id):
    require(ctx["stage"] == "verified", "awaiting_verified_release")
    require(ctx["release_id"] == release_id, "release_changed")
    report = today - DAY
    require(ctx.get("closed_through") and ctx["closed_through"] >= report and report in ctx["batches"],
            "awaiting_closed_day")
    return report, ctx["batches"][report]


def _verified(db, ctx, today, day, bid, metrics):
    store, scope = ctx["store_id"], ctx["scope_id"]
    manifest = manifest_hash("verified", store, scope, ctx["batches"])
    meta = metrics["meta"]
    require((meta["store"], meta["scope_id"], meta["release_id"], meta["stage"],
             meta["start"], meta["end"], meta["manifest_sha256"]) ==
            (store, scope, ctx["release_id"], "verified", str(day), str(day), manifest),
            "release_changed")
    source = checked(db, store, scope, {day: bid}, inspection=ctx)[day]
    require(source[1] == "response" and source[0].astimezone(PT).date() > day,
            "awaiting_closed_response")
    projection(db, store, scope, day, bid, source)
    checks = matched(db, store, scope, {day: bid}, full_only=True, inspection=ctx)
    require(checks and metrics["total"]["observed_days"] == 1, "missing_exact_control")
    data = {"evidence_scope": SCOPE, "store_id": store, "scope_id": scope, "release_id": ctx["release_id"],
            "inspection_date": str(today), "report_date": str(day), "batch_id": bid,
            "manifest_sha256": manifest, "check_ids": sorted(checks), "dictionary": meta["dictionary"],
            "captured_at": meta["captured_at"], "source_updated_at": meta["source_updated_at"],
            "currency": meta["currency"], "timezone": meta["timezone"], "metrics": metrics["total"],
            "full_coverage": False, "unverified_checks": ["brief", "search_terms", "negative_handoff"]}
    return data, digest(canonical(data))


def review(db, store, release_id, *, can_record=False, actor=None, expected=None):
    """Review yesterday's exact verified product metrics. Other evidence remains ungraded."""
    ctx = current(db, store)
    today = _today(db)
    require(ctx["stage"] == "verified", "awaiting_verified_release")
    if release_id is None:
        return {"status": "explicit_release_required", "store_id": ctx["store_id"],
                "release_id": ctx["release_id"], "inspection_date": str(today),
                "can_record": False, "full_coverage": False}
    day, bid = _selection(ctx, today, release_id)
    store, scope = ctx["store_id"], ctx["scope_id"]
    # overview opens its own read-only transaction on the same autocommit connection.
    data = overview(db, store, scope, release_id, day, day, grain="period", stage="verified")
    with db.transaction():
        if actor is not None:
            require(can_record and actor and expected, "operator_required")
            # The same key as v6_release.append prevents concurrent head changes on acknowledgement.
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                       (canonical(["v6-release", store, scope, "verified"]),))
        latest = current(db, store)
        require(_today(db) == today and _selection(latest, today, release_id) == (day, bid), "release_changed")
        evidence, revision = _verified(db, latest, today, day, bid, data)
        if actor is not None:
            require(expected == revision, "evidence_changed")
            db.execute("""INSERT INTO v6.sys_daily_inspection
                (store_id,scope_id,release_id,batch_id,inspection_date,report_date,
                 evidence_scope,revision,evidence,operator_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
                ON CONFLICT(store_id,scope_id,release_id,report_date) DO NOTHING""",
                (store, scope, release_id, bid, today, day, SCOPE, revision, canonical(evidence), actor))
        row = db.execute("""SELECT operator_id,completed_at,revision,evidence
                             FROM v6.sys_daily_inspection
                             WHERE store_id=%s AND scope_id=%s AND release_id=%s AND report_date=%s""",
                         (store, scope, release_id, day)).fetchone()
        if row:
            require(row[2] == revision and row[3] == evidence, "review_evidence_changed")
        require(actor is None or row is not None, "missing_review_readback")
        require(_today(db) == today, "inspection_day_changed")
    return {"status": "product_review_recorded" if row else "product_review_available",
            "store_id": store, "release_id": release_id, "inspection_date": str(today), "report_date": str(day),
            "evidence_scope": SCOPE, "evidence": evidence, "revision": revision,
            "can_record": can_record and row is None, "full_coverage": False, "qualified_dates": None,
            "record": {"operator_id": row[0], "completed_at": row[1].astimezone(PT).isoformat()} if row else None}


def legacy_history(db, batch, store, page, size):
    ctx = binding(db, store)
    require(HEX.fullmatch(batch) and type(page) is int and page > 0 and type(size) is int and
            1 <= size <= 200, "invalid_legacy_window")
    rows = db.execute("""
        WITH records AS (
          SELECT inspection_date,report_date,operator_id,completed_at,publication_sha256,evidence,ordinal
          FROM v6.legacy_pilot_inspection
          WHERE store_id=%s AND batch_id=%s AND evidence_scope='legacy_pilot'
        ), selected AS (SELECT * FROM records ORDER BY inspection_date DESC LIMIT %s OFFSET %s)
        SELECT t.n,r.* FROM (SELECT count(*) AS n FROM records) t
        LEFT JOIN selected r ON true ORDER BY r.inspection_date DESC""",
        (ctx["store_id"], batch, size, (page - 1) * size)).fetchall()
    fields = ("daily_sha256", "brief_sha256", "brief_status", "negative_revision", "negative_ready",
              "negative_withheld", "negative_csv_sha256")
    items = [{"inspection_date": str(day), "report_date": str(report), "operator_id": operator,
              "completed_at": stamp.astimezone(PT).isoformat(), "publication_sha256": publication,
              "source_ordinal": ordinal, "evidence": {k: evidence.get(k) for k in fields}}
             for _, day, report, operator, stamp, publication, evidence, ordinal in rows if day]
    return {"status": "historical_pilot" if rows[0][0] else "no_legacy_inspections", "store_id": ctx["store_id"],
            "batch_id": batch, "evidence_scope": "legacy_pilot", "can_record": False, "full_coverage": False,
            "page": page, "page_size": size, "total": rows[0][0], "items": items}


def _serve(operation, *args, **kwargs):
    try:
        with database() as db:
            return _json(**operation(db, *args, **kwargs))
    except InvalidEvidence as exc:
        return _json(str(exc), code=409, can_record=False, full_coverage=False)
    except WarehouseUnavailable:
        return _json("data_unavailable", code=503, can_record=False, full_coverage=False)


@router.get(INSPECTION_PATH)
def inspection_status(request: Request, store_id: str | None = None, release_id: int | None = None):
    principal = getattr(request.state, "principal", None)
    if principal is None:
        return _json("login_required", code=401)
    return _serve(review, store_id, release_id, can_record=principal.role in ("operator", "admin"))


@router.post(INSPECTION_PATH)
def record_inspection(values: ReviewInput, request: Request):
    require_same_origin(request)
    principal = getattr(request.state, "principal", None)
    if getattr(principal, "role", None) not in ("operator", "admin"):
        return _json("operator_required", code=403)
    return _serve(review, values.store_id, values.release_id, can_record=True,
                  actor=principal.username, expected=values.revision)


@router.get(INSPECTION_PATH + "/legacy")
def inspection_replay(request: Request, batch_id: str, store_id: str | None = None,
                      page: int = Query(1, ge=1), page_size: int = Query(30, ge=1, le=200)):
    if getattr(request.state, "principal", None) is None:
        return _json("login_required", code=401)
    return _serve(legacy_history, batch_id, store_id, page, page_size)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    load = commands.add_parser("import")
    load.add_argument("--batch", required=True)
    load.add_argument("--store")
    args = parser.parse_args(argv)
    try:
        with database() as db:
            if args.command == "init":
                install(db)
                result = {"status": "ready"}
            else:
                result = import_snapshot(db, args.batch, args.store)
    except (InvalidEvidence, WarehouseUnavailable):
        parser.exit(2, "请检查 PG 绑定、迁移表和旧仓库快照完整性。\n")
    print(canonical(result))


if __name__ == "__main__":
    main()
