"""PostgreSQL-only adapters for manual term state and historical Xiyou rank observations."""
from __future__ import annotations

import argparse
from datetime import date, timezone
import re

from core import StorageError
import v6_context as context
from v6_metrics import InvalidEvidence, PT, instant
from v6_store import canonical, connect, digest

ORIGINS = {
    "review": "asin-profiles/profiles.sqlite3#workbench_term_reviews",
    "ops": "search-terms/search-terms.sqlite3#search_term_marks",
    "ranks": "xiyou-ranks/ranks.sqlite3#rank_snapshots",
    "review_keys": "annual-evidence/operations.sqlite#terms",
    "ops_keys": "search-terms/search-terms.sqlite3#search_term_daily",
}
HEX = re.compile(r"[0-9a-f]{64}")
ASIN = re.compile(r"[A-Z0-9]{10}")
POSITIONS = {"organic": {"or"}, "advertising": {"sp", "sb", "sbv"}}
STATUSES = {"UNMARKED", "REVIEWED", "TO_NEGATE", "TO_SCALE"}
RANK_FIELDS = ("marketplace", "child_asin", "keyword", "rank_type", "snapshot_date",
               "observed_at", "total_rank", "position", "page_rank")
# Bind these server-side only when the matching business release reader exists.
# No client-provided import names, SQL or callbacks.
search_reader = None
coverage_reader = None
identity_reader = None


class RevisionConflict(Exception):
    pass


class TermInput(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise InvalidEvidence(code)


def actor(request):
    from fastapi import HTTPException
    principal = getattr(request.state, "principal", None)
    if getattr(principal, "role", None) not in {"operator", "admin"} or not getattr(principal, "username", None):
        raise HTTPException(403, "当前账号无权修改搜索词标记")
    return principal.username


def runtime(operation, *args, **kwargs):
    """Preserve explicit input/conflict messages. Never disclose PG diagnostics."""
    try:
        with connect() as db:
            return operation(db, *args, **kwargs)
    except (TermInput, RevisionConflict, StorageError):
        raise
    except Exception:
        raise StorageError("搜索词或排名历史尚未就绪，请核对店铺、数据批次和数据库状态") from None


def _date(value):
    if type(value) is date:
        return value
    parsed = date.fromisoformat(value)
    require(parsed.isoformat() == value, "invalid_date")
    return parsed


def _word(value):
    require(type(value) is str and value.strip() and not any(ord(c) < 32 for c in value),
            "invalid_rank_keyword")
    return value.strip().lower()


def rank_tuple(row):
    market, child, word, kind, day, seen, rank, position, page = row
    require(market == "US" and type(child) is str and ASIN.fullmatch(child) and kind in POSITIONS,
            "invalid_rank_identity")
    if rank is None:
        require(position is None and page is None, "invalid_unranked_observation")
    else:
        require(type(rank) is int and rank > 0 and position in POSITIONS[kind]
                and (page is None or type(page) is int and page > 0), "invalid_rank_values")
    return (market, child, _word(word), kind, _date(day), instant(seen).astimezone(timezone.utc),
            rank, position, page)


def _rank_write(db, store, rows, batch=None):
    """Bulk insert immutable observations. Never silently choose between conflicting ties."""
    count = 0
    pending = []
    def flush():
        if not pending:
            return 0
        # Input exists only for this statement. Validate conflicts against an
        # existing timestamp as well as duplicate timestamps within the batch.
        payload = canonical(pending)
        inputs = """SELECT * FROM jsonb_to_recordset(%s::jsonb) AS r(
           marketplace text,child_asin text,keyword text,rank_type text,snapshot_date date,
           observed_at timestamptz,total_rank integer,position text,page_rank integer)"""
        n = db.execute(f"""WITH incoming AS ({inputs})
            INSERT INTO v6.dwd_rank_observation (store_id,marketplace,child_asin,keyword,rank_type,
                snapshot_date,observed_at,total_rank,position,page_rank,legacy_batch)
            SELECT %s,i.*,%s FROM incoming i ON CONFLICT DO NOTHING""",
                       (payload, store, batch)).rowcount
        verified = db.execute(f"""WITH incoming AS ({inputs})
            SELECT count(*) FROM incoming i JOIN v6.dwd_rank_observation r
                USING(marketplace,child_asin,keyword,rank_type,snapshot_date,observed_at)
            WHERE r.store_id=%s AND (i.total_rank,i.position,i.page_rank)
                            IS NOT DISTINCT FROM (r.total_rank,r.position,r.page_rank)""",
                              (payload, store)).fetchone()
        require(verified == (len(pending),), "conflicting_rank_observation")
        pending.clear()
        return n

    for row in rows:
        record = dict(zip(RANK_FIELDS, rank_tuple(row), strict=True))
        for k in ("snapshot_date", "observed_at"):
            record[k] = record[k].isoformat()
        pending.append(record)
        if len(pending) == 500:
            count += flush()
    return count + flush()


def _lock(db, store):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("terms:" + store,))


def _source(db, ctx, domain):
    row = db.execute("""SELECT sources FROM v6.sys_term_seed WHERE store_id=%s AND sid=%s""",
                     (ctx["store_id"], ctx["sid"])).fetchone()
    require(row and row[0].get(domain), "domain_not_initialized")
    return row[0]


def _verified_origin(db, domain, receipt, store, sid):
    import v6_legacy as legacy

    partial = receipt.disposition == "partial"
    require(receipt.source_kind == "sqlite" and receipt.origin == ORIGINS[domain]
            and receipt.excluded_count == 0, "incomplete_legacy_source")
    if partial:
        require(domain == "ops_keys" and receipt.loaded_count > 0 and receipt.rejected_count > 0
                and receipt.row_count == receipt.loaded_count + receipt.rejected_count
                and ("rejected_reasons" not in receipt.descriptor or
                     receipt.descriptor["rejected_reasons"] == {"store_mismatch": receipt.rejected_count}),
                "incomplete_legacy_source")
    else:
        require(receipt.row_count == receipt.loaded_count and receipt.rejected_count == 0
                and (receipt.disposition == "loaded" or domain == "review" and
                     receipt.disposition == "uninitialized" and not receipt.row_count),
                "incomplete_legacy_source")
    key = receipt.identity(store, sid)

    def checked():
        # stored_items merges legacy_row and legacy_quarantine by ordinal.
        # summarize replays each [ordinal, row_sha256, reason] against the
        # sealed source digest, including the rejected positions.
        for item in legacy.stored_items(db, key, receipt):
            if item.reason is not None:
                require(partial and item.reason == "store_mismatch" and HEX.fullmatch(item.sha)
                        and item.payload is None, "unexpected_term_quarantine")
            elif domain == "ops_keys":
                require(item.payload.get("store_id") == store
                        and item.key.get("store_id", store) == store
                        and str(item.payload.get("sid", sid)) == str(sid), "term_owner_mismatch")
            yield item

    source = legacy.Source(receipt.origin, "sqlite", receipt.descriptor, receipt.row_count,
                           disposition=receipt.disposition)
    require(legacy.summarize(source, checked()) == receipt, "legacy_digest_mismatch")
    return key


def _legacy_sources(db, ctx, batch):
    # Verify the inventory including omitted sources. Stream only the selected
    # five origins, never inspect authentication, model secrets or other domains.
    import v6_legacy as legacy
    store, sid = ctx["store_id"], ctx["sid"]
    info = db.execute("SELECT store_id,sid,mapping_version FROM v6.legacy_batch WHERE batch_id=%s",
                      (batch,)).fetchone()
    require(info == (store, sid, legacy.VERSION), "legacy_scope_mismatch")
    records = db.execute("""SELECT s.source_id,s.origin,s.source_kind,s.disposition,s.descriptor::text,
            s.content_sha256,s.row_count,s.loaded_count,s.rejected_count,s.excluded_count,s.first_day,s.last_day
            FROM v6.legacy_manifest m JOIN v6.legacy_source s USING(source_id,store_id,origin)
            WHERE m.batch_id=%s AND m.store_id=%s""", (batch, store)).fetchall()
    receipts = {}
    for key, origin, kind, state, desc, sha, count, loaded, rejected, excluded, first, last in records:
        receipt = legacy.Receipt(origin, kind, state, legacy.parse_json(desc), sha, count, loaded,
                                 rejected, excluded, str(first) if first else None, str(last) if last else None)
        require(receipt.identity(store, sid) == key, "legacy_source_identity")
        receipts[origin] = receipt
    require(legacy.snapshot_id(receipts.values(), store, sid) == batch, "legacy_manifest_mismatch")
    selected = {}
    for domain, origin in ORIGINS.items():
        receipt = receipts.get(origin)
        if not receipt or receipt.disposition == "missing":
            continue
        selected[domain] = _verified_origin(db, domain, receipt, store, sid)
    require(any(d in selected for d in ("review", "ops", "ranks")), "no_term_sources")
    daily = receipts[ORIGINS["ops_keys"]] if "ops_keys" in selected else None
    return selected, daily.rejected_count if daily else 0


def _seed_state(db, store, domain, source, batch):
    review = domain == "review"
    key, owner = ("term", "store") if review else ("term_id", "store_id")
    with db.cursor(name="term_seed_marks") as cursor:
        cursor.execute("""SELECT raw_payload FROM v6.legacy_row
                          WHERE source_id=%s ORDER BY ordinal""", (source,))
        seen = {}
        unmapped = 0
        for (row,) in cursor:
            token = row.get(key)
            status = None if review else row["ops_status"]
            require(row.get(owner) == store and type(token) is str and token.strip()
                    and token not in seen and (review or status in STATUSES), "invalid_legacy_mark")
            if not HEX.fullmatch(token):
                # Earlier databases can contain an opaque number or the raw
                # text. Preserve these only in legacy_row until mapped explicitly.
                unmapped += 1
                continue
            seen[token] = (True if review else None, status)
            db.execute("""INSERT INTO v6.dwd_term_change
                          (store_id,channel,term_hash,revision,reviewed,ops_status,updated_by,legacy_batch)
                          VALUES (%s,%s,%s,1,%s,%s,'legacy',%s)
                          ON CONFLICT(store_id,channel,term_hash,revision) DO NOTHING""",
                       (store, domain, token, True if review else None, status, batch))
    if seen:
        verified = db.execute("""SELECT term_hash,reviewed,ops_status,legacy_batch FROM v6.dwd_term_change
                     WHERE store_id=%s AND channel=%s AND term_hash=ANY(%s) AND revision=1""",
                              (store, domain, sorted(seen))).fetchall()
        require(len(verified) == len(seen)
                and all(key in seen and (origin != batch or (r, s) == seen[key])
                        for key, r, s, origin in verified), "mark_readback_mismatch")
    return {"recognized": len(seen), "unmapped": unmapped}


def seed(db, batch_id, store=None):
    """Pin explicitly chosen legacy sources. A replay cannot overwrite a human decision."""
    require(type(batch_id) is str and HEX.fullmatch(batch_id), "invalid_legacy_batch")
    outer = db.info.transaction_status == 0
    with db.transaction():
        if outer:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        ctx = context.binding(db, store)
        store = ctx["store_id"]
        _lock(db, store)
        sources, excluded = _legacy_sources(db, ctx, batch_id)
        old = db.execute("""SELECT s.legacy_batch,s.sources,old.verified_at,new.verified_at
            FROM v6.sys_term_seed s JOIN v6.legacy_batch old ON old.batch_id=s.legacy_batch
            JOIN v6.legacy_batch new ON new.batch_id=%s WHERE s.store_id=%s""",
                         (batch_id, store)).fetchone()
        if old and old[0] != batch_id:
            require(old[2] < old[3] and set(old[1]) <= sources.keys(), "legacy_seed_regression")
        counts = {}
        for channel in ("review", "ops"):
            if channel in sources:
                counts[channel] = _seed_state(db, store, channel, sources[channel], batch_id)
        if "ranks" in sources:
            with db.cursor(name="term_seed_ranks") as cur:
                cur.execute("SELECT raw_payload FROM v6.legacy_row WHERE source_id=%s ORDER BY ordinal",
                            (sources["ranks"],))
                rows = (tuple(row[k] for k in RANK_FIELDS) for (row,) in cur)
                counts["rank_versions_added"] = _rank_write(db, store, rows, batch_id)
        db.execute("""INSERT INTO v6.sys_term_seed (store_id,sid,legacy_batch,sources)
                  VALUES (%s,%s,%s,%s::jsonb) ON CONFLICT (store_id) DO UPDATE
                  SET legacy_batch=excluded.legacy_batch,sources=excluded.sources,imported_at=clock_timestamp()
                  WHERE v6.sys_term_seed.legacy_batch<>excluded.legacy_batch""",
                   (store, ctx["sid"], batch_id, canonical(sources)))
        require(db.execute("SELECT sid,legacy_batch,sources FROM v6.sys_term_seed WHERE store_id=%s",
                           (store,)).fetchone() == (ctx["sid"], batch_id, sources), "seed_readback")
        return {"batch": batch_id, "domains": sorted(sources), "ops_keys_store_mismatch_excluded": excluded, **counts}


def legacy_identity(channel, payload):
    """Recompute the two original wire hashes without normalizing the word or owners."""
    if channel == "review":
        fields = ("campaign", "grp", "word", "match", "owners", "outside")
    elif channel == "ops":
        fields = ("campaign_id", "ad_group_id", "target_asin", "match_type", "keyword")
    else:
        raise InvalidEvidence("invalid_mark_channel")
    return digest(canonical([payload[k] for k in fields]))


def _authorize(db, ctx, sources, channel, tokens, first, last):
    if (first is None) != (last is None):
        raise TermInput("开始和结束日期必须同时提供")
    if first is not None:
        first, last = _date(first), _date(last)
        if first > last:
            raise TermInput("日期顺序无效")
    if identity_reader:
        allowed = set(identity_reader(db, ctx, channel, tokens, first, last))
    else:
        source = sources.get(channel + "_keys")
        require(source, "missing_identity_source")
        column = "term" if channel == "review" else "term_id"
        # The key must exist in the selected store and time range, and must
        # reconstruct from the original identity. No word-only fallback.
        rows = db.execute("""WITH keyed AS (
               SELECT raw_payload,ordinal,raw_payload->>%s::text AS term FROM v6.legacy_row
               WHERE source_id=%s AND (%s::date IS NULL OR business_day BETWEEN %s AND %s)
            ) SELECT DISTINCT ON (term) raw_payload FROM keyed WHERE term=ANY(%s)
              ORDER BY term,ordinal""", (column, source, first, first, last, tokens))
        allowed = set()
        for (payload,) in rows:
            require(legacy_identity(channel, payload) == payload[column]
                    and payload.get("store_id", ctx["store_id"]) == ctx["store_id"],
                    "term_identity_mismatch")
            allowed.add(payload[column])
    if not set(tokens) <= allowed:
        raise TermInput("搜索词不属于该店铺和日期范围，或尚未核对原始标识")


def _states(db, store, channel, tokens=None):
    sql = """SELECT term_hash,revision,reviewed,ops_status FROM v6.term_current
             WHERE store_id=%s AND channel=%s"""
    params = [store, channel]
    if tokens is not None:
        sql += " AND term_hash=ANY(%s)"
        params.append(list(tokens))
    return {k: (revision, reviewed if channel == "review" else status)
            for k, revision, reviewed, status in db.execute(sql, params)}


def review_keys(db, store=None):
    with db.transaction():
        ctx = context.binding(db, store)
        _source(db, ctx, "review")
        return [k for k, (_, value) in _states(db, ctx["store_id"], "review").items() if value]


def change(db, channel, term_ids, value, actor, *, store=None, first=None, last=None, expected=None):
    tokens = list(term_ids)
    if (not tokens or not all(type(k) is str and HEX.fullmatch(k) for k in tokens)
            or len(set(tokens)) != len(tokens) or not (
                channel == "review" and type(value) is bool or channel == "ops" and value in STATUSES)):
        raise TermInput("搜索词标识或处理状态无效")
    if expected is not None and (set(expected) != set(tokens) or
                                 any(type(v) is not int or v < 0 for v in expected.values())):
        raise TermInput("搜索词修订号不完整或无效")
    require(type(actor) is str and actor.strip(), "missing_actor")
    with db.transaction():
        ctx = context.binding(db, store)
        store = ctx["store_id"]
        _lock(db, store)
        sources = _source(db, ctx, channel)
        _authorize(db, ctx, sources, channel, tokens, first, last)
        old = _states(db, store, channel, tokens)
        revisions = {}
        for key in tokens:
            revision, prior = old.get(key, (0, None))
            if expected is not None and expected[key] != revision:
                raise RevisionConflict()
            if prior != value:
                revision += 1
                db.execute("""INSERT INTO v6.dwd_term_change
                   (store_id,channel,term_hash,revision,reviewed,ops_status,updated_by)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (store, channel, key, revision, value if channel == "review" else None,
                     value if channel == "ops" else None, actor))
            revisions[key] = revision
        require(_states(db, store, channel, tokens) == {k: (r, value) for k, r in revisions.items()},
                "mark_readback_mismatch")
        return revisions


def search_rows(db, store, first, last, category, match_type, search, *, matrix=None, owned_only=False):
    with db.transaction():
        ctx = context.binding(db, store)
        _source(db, ctx, "ops")
        if not search_reader:
            raise StorageError("V6 搜索词明细尚未发布")
        rows = list(search_reader(db, ctx, first, last, category, match_type, search,
                                  matrix=matrix, owned_only=owned_only))
        statuses = _states(db, store, "ops", {row["term_id"] for row in rows})
        result = []
        for item in rows:
            require(item.get("store_id", store) == store and HEX.fullmatch(item["term_id"]), "term_scope")
            revision, status = statuses.get(item["term_id"], (0, "UNMARKED"))
            result.append({**item, "ops_status": status, "revision": revision})
        return result


def review_window(db, store, *args, **kwargs):
    with db.transaction():
        ctx = context.binding(db, store)
        _source(db, ctx, "ops")
        if not coverage_reader:
            raise StorageError("V6 搜索词覆盖尚未发布")
        if kwargs.get("verified_sid") is not None:
            require(str(kwargs["verified_sid"]) == str(ctx["sid"]), "wrong_term_sid")
        return coverage_reader(db, ctx, *args, **kwargs)


def write_batch(db, rows, store=None):
    with db.transaction():
        ctx = context.binding(db, store)
        _source(db, ctx, "ranks")
        return _rank_write(db, ctx["store_id"], rows)


def rank_records(db, bindings, end, baseline, *, store=None):
    wanted = [{"child": child, "word": _word(word)} for child, words in bindings.items() for word in words]
    with db.transaction():
        ctx = context.binding(db, store)
        _source(db, ctx, "ranks")
        records = {a: {} for a, words in bindings.items() if words}
        for child, word, kind, day, rank, position, page, observed in db.execute("""
            WITH wanted AS (SELECT DISTINCT child,word FROM jsonb_to_recordset(%s::jsonb)
                            AS pair(child text,word text))
            SELECT DISTINCT ON (r.child_asin,r.keyword,r.rank_type,r.snapshot_date)
                r.child_asin,r.keyword,r.rank_type,r.snapshot_date,r.total_rank,r.position,
                r.page_rank,r.observed_at
            FROM v6.dwd_rank_observation r JOIN wanted w ON w.child=r.child_asin AND w.word=r.keyword
            WHERE r.store_id=%s AND r.marketplace='US' AND r.snapshot_date IN (%s,%s)
            ORDER BY r.child_asin,r.keyword,r.rank_type,r.snapshot_date,r.observed_at DESC""",
                (canonical(wanted), ctx["store_id"], _date(end), _date(baseline))):
            records[child][word, kind, day.isoformat()] = (
                rank, position, page, observed.astimezone(timezone.utc).isoformat(timespec="microseconds"))
        return records


def latest_rank_records(db, asin, words, cutoff, *, store=None):
    with db.transaction():
        ctx = context.binding(db, store)
        _source(db, ctx, "ranks")
        result = {}
        for word, kind, day, rank in db.execute("""
            SELECT DISTINCT ON (keyword,rank_type) keyword,rank_type,snapshot_date,total_rank
            FROM v6.dwd_rank_observation WHERE store_id=%s AND marketplace='US' AND child_asin=%s
              AND keyword=ANY(%s) AND snapshot_date<=%s
            ORDER BY keyword,rank_type,snapshot_date DESC,observed_at DESC""",
                (ctx["store_id"], asin, [_word(w) for w in words], _date(cutoff))):
            result.setdefault(word, {})[kind] = dict(rank_date=day.isoformat(), rank=rank,
                                                       status="ranked" if rank is not None else "unranked")
        return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--batch", required=True)
    cli.add_argument("--store", required=True)
    args = cli.parse_args()
    try:
        with connect() as db:
            result = seed(db, args.batch, args.store)
    except Exception as exc:
        print(canonical({"state": "failed", "reason": type(exc).__name__}))
        return 2
    print(canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
