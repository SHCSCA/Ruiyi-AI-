"""M1 immutable, read-verified snapshots of the pilot's V5 legacy data.

Apply v6_legacy.sql once with the other v6 migrations. On the data host:
    python v6_legacy.py inventory --root /var/lib/ruiyi-pilot --include-pg
    python v6_legacy.py migrate --root /var/lib/ruiyi-pilot --include-pg
    python v6_legacy.py verify --batch <id> [--check-archives]

Write DSN: RUIYI_V6_DSN. Source connections are read-only, repeatable read.
--include-pg uses RUIYI_LEGACY_DSN (default: target database, public only).
--include-ads uses RUIYI_LEGACY_ADS_DSN; --include-xiyou uses RUIYI_XIYOU_CACHE_DSN.
No credentials in arguments or receipts. Quarantine and missing inputs are
committed as evidence and reported with exit 2. Exit 1 rolls back the batch.
This command never switches the live release, restores sessions, runs old
queue entries, or combines overlapping V5 and V6 amounts.

One batch pins one version per source. Replay of a known source verifies its
stored rows without copying them again. Restore by selecting the previous
verified batch ID, never by picking each table's latest timestamp. Freeze
old writes before the final migration as there is no distributed DB snapshot.
"""
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from typing import Callable, Iterable

VERSION = "v6.legacy.1"
SCHEMA = Path(__file__).with_name("v6_legacy.sql")
# Empty tables created lazily are distinguished from missing mandatory sources.
SQLITE = {
    "annual-evidence/operations.sqlite": ("meta", "daily", "terms", "parts", "links", "activity"),
    "asin-profiles/profiles.sqlite3": ("asin_profiles", "parent_categories", "cfg_business_rules",
                                     "workbench_term_reviews"),
    "auth/accounts.sqlite3": ("pilot_user", "pilot_session"),
    "backfill/queue.sqlite3": ("jobs", "requests", "worker", "scheduled_day", "scheduler",
                               "job_failure_event", "job_failure_alert"),
    "search-terms/search-terms.sqlite3": ("search_term_daily", "search_term_marks",
                                         "search_term_lingxing_stores", "search_term_lingxing_keys",
                                         "search_term_lingxing_days"),
    "xiyou-ranks/ranks.sqlite3": ("rank_snapshots",),
}
LAZY = {"parent_categories", "cfg_business_rules", "workbench_term_reviews"}
JSON_PATHS = (
    "annual-evidence/today-observation.json", "annual-evidence/ad-group-names.json",
    "warehouse-source/scope.json", "warehouse-source/listing.json", "warehouse-source/listing-images.json",
    "asin-profiles/rank-keyword-candidates.json",
)
# Only the current documents and status receipts go here. The full annual
# request archives are imported by the API replay pipeline, not duplicated.
JSON_PATTERNS = (
    "annual-evidence/year-*/scope.json",
    "annual-evidence/year-*/audit/sales-audit.json",
    "annual-evidence/year-*/*-status.json", "annual-evidence/year-*/product-identities.json",
    "annual-evidence/year-*/mcp-evidence-summary.json",
    "lingxing-status/*.json", "local-intake/*/receipt.json", "local-intake/*/snapshot-association.json",
    "asin-matrix/current.json", "overview/current.json", "campaigns/current.json",
)
ARCHIVES = (
    "annual-evidence/year-*/manifest.json", "annual-evidence/year-*/**/*.gz",
    "annual-evidence/.operations-*.sqlite", "annual-evidence/operations.before-*.sqlite",
    "evidence/xiyou-ranks.sqlite3", "annual-evidence/.current-*.json",
    "warehouse-source-scope-v*/*.json", "operating-report-inputs-scope-v*/**/*.json",
    "evidence/**/*.json", "evidence/**/*.json.gz", "design-review/ads.json",
)
PG_WAREHOUSE = (
    "dwd_store_scope", "dwd_load_day", "dwd_ads_daily", "dwd_promoted_groups", "dwd_campaign_daily",
    "dwd_search_term_daily", "dwd_ads_snapshot_manifest", "dwd_ads_snapshot", "dwd_store_sales_daily",
    "sys_sync_audit_log", "sys_sync_audit_alert", "sys_sync_weekly_audit_log", "sys_sync_weekly_audit_alert",
    "sys_user_preferences", "dwd_campaign_workbench", "dwd_operating_report_publication", "dwd_operating_day",
    "dwd_fba_inventory_snapshot", "sys_pilot_inspection", "dwd_child_sales_receipt", "dwd_sales_listing",
)
PG_GROUPS = {
    "warehouse": ("public", PG_WAREHOUSE),
    "ads": ("public", ("pilot_ads_daily",)),
    "xiyou": ("ruiyi_xiyou_pilot", ("cache_xiyou_keyword_intel", "quota_days", "sys_mcp_usage_log")),
}
ACCOUNT = ("username", "role", "salt", "password_hash", "active", "failures", "locked_until")
DAYS = ("report_date", "day", "business_date", "snapshot_date", "inventory_date", "end_date")
GAPS = {"missing", "partial", "unsupported"}
HEX = re.compile("[a-f0-9]{64}")
PROTECTED = re.compile(
    r"(?:password|passphrase|passwd|pwd|secret|accesskey|apikey|privatekey|signingkey|"
    r"appkey|clientkey|authorization|cookie|session(?:id)?|(?:access|refresh|bearer|id)?token|"
    r"credentials?|passhash|passwordhash|dsn)$", re.I)
CREDENTIAL = re.compile(
    r"(?i)(?:\bBearer\s+[^\s]+|-----BEGIN (?:\w+ )?PRIVATE KEY-----|"
    r"\b\w+://[^/\s:@]+:[^/\s@]+@|(?:^|[?&\s])(?:password|api[_-]?key|access_token|"
    r"refresh_token|app_secret|x-amz-signature|secret|authorization)\s*[=:]\s*\S+)")


class LegacyError(ValueError):
    """Only constant codes from this module may be included in receipts."""


def require(ok, code):
    if not ok:
        raise LegacyError(code)


def parse_json(value):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "duplicate_json_key")
        return result

    def invalid(_):
        raise LegacyError("non_finite")

    return json.loads(value, parse_float=Decimal, object_pairs_hook=unique, parse_constant=invalid)


def canonical(value):
    """Stable JSON numbers, without routing monetary values through binary floats."""
    if isinstance(value, (Decimal, float)):
        n = Decimal(str(value))
        require(n.is_finite(), "non_finite")
        require(-16383 <= n.as_tuple().exponent and n.adjusted() < 131072, "numeric_range")
        return format(abs(n) if not n else n, "f")
    if isinstance(value, dict):
        return "{" + ",".join(canonical(k) + ":" + canonical(value[k]) for k in sorted(value)) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(map(canonical, value)) + "]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def validate_data(value, depth=0):
    require(depth < 80, "nesting_limit")
    if isinstance(value, dict):
        for k, v in value.items():
            require(not PROTECTED.search(re.sub("[^a-zA-Z]", "", k)) and "\x00" not in k, "protected_field")
            if k.lower() == "key" and ("provider" in value or "model" in value):
                raise LegacyError("protected_field")
            validate_data(v, depth + 1)
    elif isinstance(value, list):
        for item in value:
            validate_data(item, depth + 1)
    elif isinstance(value, str):
        require("\x00" not in value, "nul_character")
        require(not CREDENTIAL.search(value), "protected_value")
        text = value.strip()
        if text.startswith(("{", "[")) and text.endswith(("}", "]")):
            try:
                nested = parse_json(text)
            except json.JSONDecodeError:
                # Malformed embedded config must not leak into a raw payload.
                require(not re.search("password|secret|api.?key|token|cookie|authorization", text, re.I),
                        "protected_value")
            else:
                validate_data(nested, depth + 1)
    elif isinstance(value, bytes):
        raise LegacyError("unexpected_binary")


def business_day(row):
    for key in DAYS:
        value = row.get(key)
        if value is not None:
            try:
                require(isinstance(value, str) and len(value) == 10, "invalid_day")
                return date.fromisoformat(value).isoformat()
            except ValueError:
                raise LegacyError("invalid_day") from None
    return None


@dataclass(frozen=True)
class Item:
    key: dict
    payload: object
    day: str | None
    sha: str
    reason: str | None = None

    @classmethod
    def accepted(cls, key, payload, day):
        return cls(key, payload, day, digest([key, payload, day]))

    @classmethod
    def rejected(cls, raw_sha, reason):
        return cls({}, None, None, raw_sha, reason)


def input_hash(value):
    """A locator for quarantine, never the untrusted raw input itself."""
    def byte_value(blob):
        if isinstance(blob, bytes):
            return {"bytes_sha256": hashlib.sha256(blob).hexdigest()}
        return str(blob)

    return hashlib.sha256(json.dumps(value, sort_keys=True, default=byte_value).encode()).hexdigest()


def account(row):
    require(set(row) == set(ACCOUNT), "account_schema")
    require(row["role"] in ("admin", "operator", "viewer") and
            re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,63}", row["username"] or ""), "account_identity")
    require(isinstance(row["salt"], bytes) and len(row["salt"]) == 16 and
            isinstance(row["password_hash"], bytes) and len(row["password_hash"]) == 32, "account_hash")
    require(row["active"] in (0, 1) and all(type(row[k]) is int and row[k] >= 0
                                           for k in ("failures", "locked_until")), "account_status")
    return {**row, "salt": row["salt"].hex(), "password_hash": row["password_hash"].hex(),
            "active": bool(row["active"])}


def convert(row, pk, store, sid, table):
    try:
        key = {k: row[k] for k in pk}
        require(key and None not in key.values(), "null_key")
        if table == "pilot_user":
            return Item.accepted(key, account(row), None)
        validate_data(row)
        require(row.get("store_id", store) == store and row.get("store", store) == store and
                str(row.get("sid", sid)) == str(sid), "store_mismatch")
        # SQLite's rowid is lineage for deliberately keyless tables. It must
        # not appear as a made-up business field in the restored payload.
        values = {k: v for k, v in row.items() if k != "__source_rowid"}
        for k in ("settings_json", "rank_keywords_json", "pending_dates", "failed_sources"):
            if values.get(k) is not None:
                validate_data(parse_json(values[k]))
        return Item.accepted(key, values, business_day(values))
    except LegacyError as e:
        return Item.rejected(input_hash(row), str(e))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return Item.rejected(input_hash(row), "invalid_input")


@dataclass
class Source:
    origin: str
    kind: str
    descriptor: dict
    count: int = 0
    rows: Callable[[], Iterable[Item]] = tuple
    disposition: str = "loaded"


@dataclass
class Receipt:
    origin: str
    source_kind: str
    disposition: str
    descriptor: dict
    content_sha256: str
    row_count: int
    loaded_count: int
    rejected_count: int
    excluded_count: int
    first_day: str | None
    last_day: str | None

    def identity(self, store, sid):
        return digest([VERSION, store, sid, asdict(self)])


def summarize(src, items):
    h = hashlib.sha256()
    loaded = rejected = 0
    reasons = defaultdict(int)
    first = last = None
    for number, item in enumerate(items, 1):
        h.update(canonical([number, item.sha, item.reason]).encode("utf8"))
        if item.reason:
            rejected += 1
            reasons[item.reason] += 1
        else:
            loaded += 1
        if item.day:
            start = item.day
            if isinstance(item.payload, dict) and item.payload.get("end_date") == item.day:
                start = item.payload.get("start_date") or item.day
                require(isinstance(start, str) and start <= item.day and
                        business_day({"day": start}) == start, "invalid_range")
            first = min(first or start, start)
            last = max(last or item.day, item.day)
    excluded = src.count if src.disposition in ("excluded_sessions", "unsupported") else 0
    require(loaded + rejected + excluded == src.count, "source_count_mismatch")
    descriptor = dict(src.descriptor)
    # Early frozen receipts omitted this summary. Preserve that serialization
    # on readback only. Every reason still participates in the ordinal digest.
    if reasons and (src.disposition != "partial" or "rejected_reasons" in src.descriptor):
        descriptor["rejected_reasons"] = dict(reasons)
    return Receipt(src.origin, src.kind, "partial" if rejected else src.disposition, descriptor,
                   h.hexdigest(), src.count, loaded, rejected, excluded, first, last)


def safe_path(root, relative):
    require(not Path(relative).is_absolute() and ".." not in Path(relative).parts, "invalid_path")
    path = root / relative
    require(path.resolve() == path.absolute(), "symlink_input")
    return path


def file_sources(root, store, sid):
    root = Path(root).resolve(strict=True)
    require(root.is_dir(), "invalid_root")
    for relative, names in SQLITE.items():
        path = safe_path(root, relative)
        if not path.is_file():
            yield Source(relative, "sqlite", {}, disposition="missing")
            continue
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
            db.execute("PRAGMA query_only = ON")
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("BEGIN")
            actual = {r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if relative == "annual-evidence/operations.sqlite":
                require("meta" in actual, "annual_metadata_missing")
                scope = db.execute("SELECT value FROM meta WHERE key='scope'").fetchone()
                require(scope, "annual_scope_missing")
                data = parse_json(scope[0])
                require(data["store_id"] == store and str(data["sid"]) == str(sid), "annual_scope_mismatch")
            for name in sorted(set(names) | actual):
                if name not in names:
                    # Do not read unknown tables, nor expose their contents.
                    yield Source(relative + "#unknown-" + digest(name)[:16], "sqlite", {}, disposition="unsupported")
                elif name not in actual:
                    tag = "uninitialized" if name in LAZY else "missing"
                    yield Source(relative + "#" + name, "sqlite", {}, disposition=tag)
                else:
                    source = sqlite_table(db, relative, name, store, sid)
                    if name == "daily":
                        check_calendar(db, source, data)
                    yield source
    paths = set(JSON_PATHS)
    for pattern in JSON_PATTERNS:
        paths.update(path.relative_to(root).as_posix() for path in root.glob(pattern))
    for relative in sorted(paths):
        yield document(safe_path(root, relative), relative, store, sid)
    backups = {path.relative_to(root).as_posix() for pattern in ARCHIVES for path in root.glob(pattern)}
    for relative in sorted(backups - paths):
        path = safe_path(root, relative)
        sha = hashlib.sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(1024 * 1024), b""):
                sha.update(block)
        target = "v6.ods_archive" if relative.startswith("annual-evidence/year-") else "retained_file"
        yield Source(relative, "archive", {"sha256": sha.hexdigest(), "bytes": path.stat().st_size,
                                           "target": target}, disposition="archive_only")


def check_calendar(db, source, scope):
    """A valid SQLite file can still be missing an entire business day."""
    first = date.fromisoformat(scope["range_start"])
    last = date.fromisoformat(scope["closed_through"])
    require(first <= last, "invalid_annual_range")
    expected = {str(first + timedelta(days=i)) for i in range((last - first).days + 1)}
    actual = {v for v, in db.execute("SELECT day FROM daily")}
    source.descriptor.update(expected_rows=len(expected), missing_days=sorted(expected - actual),
                             unexpected_count=len(actual - expected))
    if expected != actual or source.count != len(expected):
        source.disposition = "partial"


def sqlite_table(db, relative, table, store, sid):
    require(table in SQLITE[relative], "unsupported_table")
    name = relative + "#" + table
    count = db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
    if table == "pilot_session":
        return Source(name, "sqlite", {}, count, disposition="excluded_sessions")
    infos = list(db.execute(f'PRAGMA table_info("{table}")'))
    columns = [r[1] for r in infos]
    require(all(re.fullmatch("[a-z][a-z0-9_]*", c) for c in columns), "invalid_column")
    keys = [r[1] for r in sorted(infos, key=lambda c: c[5]) if r[5]]
    descriptor = {"columns": {r[1]: r[2] for r in infos}, "pk": keys or ["__source_rowid"]}
    if table in ("terms", "parts", "activity", "search_term_daily"):
        descriptor["money_scale"] = 10000
    if table == "pilot_user":
        require(set(columns) == set(ACCOUNT), "account_schema")
        descriptor["password_algorithm"] = "pbkdf2_sha256"
        descriptor["iterations"] = 600000
    order = ",".join(f'"{k}"' for k in keys) if keys else "rowid"
    select = "*" if keys else "rowid AS __source_rowid, *"

    def read():
        cursor = db.execute(f'SELECT {select} FROM "{table}" ORDER BY {order}')
        attrs = [d[0] for d in cursor.description]
        for row in cursor:
            yield convert(dict(zip(attrs, row)), descriptor["pk"], store, sid, table)

    return Source(name, "sqlite", descriptor, count, read)


def document(path, relative, store, sid):
    if not path.is_file():
        return Source(relative, "json", {}, disposition="missing")
    raw = path.read_bytes()
    raw_sha = hashlib.sha256(raw).hexdigest()
    descriptor = {"sha256": raw_sha, "bytes": len(raw), "unit": "document"}
    try:
        doc = parse_json(raw)
        require(isinstance(doc, (dict, list)), "invalid_document")
        validate_data(doc)
        if isinstance(doc, dict):
            require(doc.get("store_id", store) == store and str(doc.get("sid", sid)) == str(sid),
                    "store_mismatch")
            day = business_day(doc)
            if isinstance(doc.get("records"), list):
                descriptor["record_count"] = len(doc["records"])
        else:
            day = None
            descriptor["record_count"] = len(doc)
        item = Item.accepted({"path": relative}, doc, day)
    except LegacyError as exc:
        item = Item.rejected(raw_sha, str(exc))
    except (TypeError, ValueError, RecursionError):
        item = Item.rejected(raw_sha, "invalid_document")
    return Source(relative, "json", descriptor, 1, lambda: (item,))


def pg_table(db, schema, table, store, sid):
    """Only the fixed V5 relations are eligible. Never scan an unrelated public table."""
    require(any(schema == ns and table in names for ns, names in PG_GROUPS.values()), "unknown_relation")
    relation = f"{schema}.{table}"
    info = db.execute("""
        SELECT a.attname, pg_catalog.format_type(a.atttypid,a.atttypmod),
               array_position(i.indkey::smallint[],a.attnum) AS primary_position
          FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON c.relnamespace=n.oid
          JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid
          LEFT JOIN pg_catalog.pg_index i ON i.indrelid=c.oid AND i.indisprimary
         WHERE n.nspname=%s AND c.relname=%s AND c.relkind IN ('r','p')
           AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum
    """, (schema, table)).fetchall()
    if not info:
        return Source(relation, "postgres", {}, disposition="missing")
    columns = {name: typ for name, typ, _ in info}
    require(all(re.fullmatch("[a-z][a-z0-9_]*", name) for name in columns), "invalid_column")
    keys = [name for pos, name in sorted((pos, name) for name, _, pos in info if pos is not None)]
    require(keys, "missing_primary_key")
    shared = schema == "ruiyi_xiyou_pilot"
    require(shared or "store_id" in columns, "store_key_missing")
    clause, params = ("", ()) if shared else (" WHERE store_id=%s", (store,))
    count = db.execute(f"SELECT count(*) FROM {relation}" + clause, params).fetchone()[0]
    order = ",".join(f't."{k}"' for k in keys)
    query = f"SELECT to_jsonb(t)::text FROM {relation} t{clause} ORDER BY {order}"

    def read():
        with db.cursor(name="v6_legacy_input") as cursor:
            cursor.itersize = 256
            cursor.execute(query, params)
            for text, in cursor:
                yield convert(parse_json(text), keys, store, sid, table)

    descriptor = {"columns": columns, "pk": keys, "scope": "shared_cache" if shared else "store"}
    return Source(relation, "postgres", descriptor, count, read)


def postgres_sources(group, dsn, store, sid):
    import psycopg
    require(dsn, "missing_source_dsn")
    schema, names = PG_GROUPS[group]
    with psycopg.connect(dsn) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        db.execute("SET LOCAL DateStyle = 'ISO, YMD'")
        db.execute("SET LOCAL search_path = pg_catalog")
        for name in names:
            yield pg_table(db, schema, name, store, sid)


def snapshot_id(receipts, store, sid):
    entries = sorted((r.origin, r.identity(store, sid)) for r in receipts)
    require(entries and len(entries) == len(set(k for k, _ in entries)), "manifest_ambiguous")
    return digest([VERSION, store, sid, entries])


def result(receipts, store, sid, mode, reused=0):
    archives = defaultdict(lambda: {"files": 0, "bytes": 0})
    for r in receipts:
        if r.source_kind == "archive":
            entry = archives[r.descriptor["target"]]
            entry["files"] += 1
            entry["bytes"] += r.descriptor["bytes"]
    gaps = [r.origin for r in receipts if r.disposition in GAPS]
    return {
        "mode": mode, "batch_id": snapshot_id(receipts, store, sid), "store_id": store, "sid": sid,
        "mapping_version": VERSION, "source_count": len(receipts), "reused_sources": reused,
        "scope": sorted(set(r.source_kind if r.source_kind != "postgres"
                            else r.origin.split(".", 1)[0] for r in receipts)),
        "counts": {k: sum(getattr(r, k) for r in receipts) for k in
                   ("row_count", "loaded_count", "rejected_count", "excluded_count")},
        "gaps": sorted(gaps), "archives": dict(archives),
        "sources": [{**{k: v for k, v in asdict(r).items() if k != "descriptor"},
                     **{k: v for k, v in r.descriptor.items()
                        if k in ("target", "bytes", "sha256", "expected_rows", "missing_days",
                                 "unexpected_count", "record_count", "rejected_reasons")}}
                    for r in sorted(receipts, key=lambda r: r.origin)],
    }


def save_source(db, store, sid, source, receipt):
    source_id = receipt.identity(store, sid)
    created = db.execute("""
        INSERT INTO v6.legacy_source
            (source_id,store_id,origin,source_kind,disposition,descriptor,content_sha256,
             row_count,loaded_count,rejected_count,excluded_count,first_day,last_day)
        VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT (source_id) DO NOTHING RETURNING source_id
    """, (source_id, store, receipt.origin, receipt.source_kind, receipt.disposition,
          canonical(receipt.descriptor), receipt.content_sha256, receipt.row_count,
          receipt.loaded_count, receipt.rejected_count, receipt.excluded_count,
          receipt.first_day, receipt.last_day)).fetchone()
    if not created or receipt.excluded_count or not receipt.row_count:
        return bool(created)
    auth = receipt.origin == "auth/accounts.sqlite3#pilot_user"
    if auth:
        sql = """COPY v6.legacy_account (source_id,ordinal,username,role,salt,password_hash,
                  active,failures,locked_until,row_sha256) FROM STDIN"""
    else:
        sql = """COPY v6.legacy_row (source_id,ordinal,source_key,business_day,raw_payload,row_sha256)
                 FROM STDIN"""
    # The first pass hashed the read-only transaction. A second pass only for
    # changed sources avoids staging another full annual index on the host.
    rejected = []
    with db.cursor() as cursor:
        with cursor.copy(sql) as stream:
            for index, item in enumerate(source.rows(), 1):
                if item.reason:
                    rejected.append((source_id, index, item.reason, item.sha))
                elif auth:
                    fields = [bytes.fromhex(item.payload[k]) if k in ("salt", "password_hash")
                              else item.payload[k] for k in ACCOUNT]
                    stream.write_row((source_id, index, *fields, item.sha))
                else:
                    stream.write_row((source_id, index, canonical(item.key), item.day,
                                      canonical(item.payload), item.sha))
        if rejected:
            with cursor.copy("""COPY v6.legacy_quarantine
                                (source_id,ordinal,reason,row_sha256) FROM STDIN""") as stream:
                for row in rejected:
                    stream.write_row(row)
    return True


def stored_items(db, source_id, receipt):
    """Verify all ordinals, including quarantines. Never trust stored hashes alone."""
    rejected = {n: Item.rejected(sha, reason) for n, sha, reason in db.execute(
        "SELECT ordinal,row_sha256,reason FROM v6.legacy_quarantine WHERE source_id=%s", (source_id,))}
    auth = receipt.origin == "auth/accounts.sqlite3#pilot_user"
    if auth:
        sql = """SELECT ordinal,username,role,salt,password_hash,active,failures,locked_until,row_sha256
                   FROM v6.legacy_account WHERE source_id=%s ORDER BY ordinal"""
        other = "v6.legacy_row"
    else:
        sql = """SELECT ordinal,source_key::text,business_day,raw_payload::text,row_sha256
                   FROM v6.legacy_row WHERE source_id=%s ORDER BY ordinal"""
        other = "v6.legacy_account"
    require(not db.execute(f"SELECT 1 FROM {other} WHERE source_id=%s LIMIT 1", (source_id,)).fetchone(),
            "unexpected_destination")
    with db.cursor(name="v6_legacy_output") as cursor:
        cursor.itersize = 256
        cursor.execute(sql, (source_id,))
        index = 1
        for row in cursor:
            while index in rejected:
                yield rejected.pop(index)
                index += 1
            require(row[0] == index, "ordinal_mismatch")
            if auth:
                payload = account(dict(zip(ACCOUNT, row[1:-1])))
                item = Item.accepted({"username": payload["username"]}, payload, None)
            else:
                item = Item.accepted(parse_json(row[1]), parse_json(row[3]), str(row[2]) if row[2] else None)
            require(item.sha == row[-1], "payload_mismatch")
            yield item
            index += 1
        while index in rejected:
            yield rejected.pop(index)
            index += 1
    require(not rejected, "orphan_quarantine")


def verify(db, batch_id, store, sid):
    with db.transaction():
        return _verify(db, batch_id, store, sid)


def _verify(db, batch_id, store, sid):
    require(HEX.fullmatch(batch_id), "invalid_batch")
    row = db.execute("SELECT store_id,sid,mapping_version FROM v6.legacy_batch WHERE batch_id=%s",
                     (batch_id,)).fetchone()
    require(row == (store, sid, VERSION), "batch_identity_mismatch")
    records = db.execute("""
        SELECT s.source_id,s.origin,s.source_kind,s.disposition,s.descriptor::text,s.content_sha256,
               s.row_count,s.loaded_count,s.rejected_count,s.excluded_count,s.first_day,s.last_day
          FROM v6.legacy_manifest m JOIN v6.legacy_source s USING (source_id,store_id,origin)
         WHERE m.batch_id=%s ORDER BY s.origin
    """, (batch_id,)).fetchall()
    receipts = []
    for key, origin, kind, state, descriptor, sha, count, loaded, rejected, excluded, first, last in records:
        receipt = Receipt(origin, kind, state, parse_json(descriptor), sha, count, loaded, rejected,
                          excluded, str(first) if first else None, str(last) if last else None)
        require(receipt.identity(store, sid) == key, "source_identity_mismatch")
        source = Source(origin, kind, receipt.descriptor, count, disposition=state)
        require(summarize(source, stored_items(db, key, receipt)) == receipt, "source_digest_mismatch")
        receipts.append(receipt)
    require(snapshot_id(receipts, store, sid) == batch_id, "manifest_mismatch")
    return result(receipts, store, sid, "verify")


def archive_links(db, batch_id, store):
    """Cross-check .gz bytes with the separate annual archive import.

    manifest.json is stored compressed in ODS, so its input SHA cannot be
    equated with the digest of the persisted gzip representation.
    """
    rows = db.execute("""
        SELECT s.origin, EXISTS (
            SELECT 1 FROM v6.ods_archive a
             WHERE a.store_id=s.store_id AND a.relative_path=s.origin
               AND a.sha256_hex=s.descriptor->>'sha256'
               AND octet_length(a.content_gzip)=(s.descriptor->>'bytes')::bigint
               AND encode(sha256(a.content_gzip),'hex')=a.sha256_hex
        ) AS exact
        FROM v6.legacy_manifest m JOIN v6.legacy_source s USING (source_id,store_id,origin)
        WHERE m.batch_id=%s AND m.store_id=%s AND s.source_kind='archive'
          AND s.descriptor->>'target'='v6.ods_archive' AND right(s.origin,3)='.gz'
        ORDER BY s.origin
    """, (batch_id, store)).fetchall()
    require(rows, "no_archive_inputs")
    return {"expected": len(rows), "matched": sum(int(ok) for _, ok in rows),
            "missing_or_mismatched": [name for name, ok in rows if not ok]}


def migrate(db, sources, store, sid):
    """Insert and independently read back in a single transaction/savepoint."""
    receipts = []
    reused = set()
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("v6.legacy:" + store,))
        for source in sources:
            receipt = summarize(source, source.rows())
            if not save_source(db, store, sid, source, receipt):
                reused.add(receipt.origin)
            receipts.append(receipt)
        batch_id = snapshot_id(receipts, store, sid)
        new_batch = db.execute("""
            INSERT INTO v6.legacy_batch (batch_id,store_id,sid,mapping_version) VALUES (%s,%s,%s,%s)
            ON CONFLICT (batch_id) DO NOTHING RETURNING batch_id
        """, (batch_id, store, sid, VERSION)).fetchone()
        if new_batch:
            with db.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO v6.legacy_manifest (batch_id,store_id,origin,source_id)
                    VALUES (%s,%s,%s,%s)
                """, [(batch_id, store, r.origin, r.identity(store, sid)) for r in receipts])
        verified = verify(db, batch_id, store, sid)
    for source in verified["sources"]:
        source["reused"] = source["origin"] in reused
    return {**verified, "mode": "migrate", "reused_sources": len(reused),
            "reused_rows": sum(r.loaded_count for r in receipts if r.origin in reused)}


def sources_for(args, env):
    yield from file_sources(args.root, args.store, args.sid)
    for include, group, dsn in (
        (args.include_pg, "warehouse", env.get("RUIYI_LEGACY_DSN") or env.get("RUIYI_V6_DSN")),
        (args.include_ads, "ads", env.get("RUIYI_LEGACY_ADS_DSN")),
        (args.include_xiyou, "xiyou", env.get("RUIYI_XIYOU_CACHE_DSN")),
    ):
        if include:
            yield from postgres_sources(group, dsn, args.store, args.sid)


def run(args, env):
    require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", args.store) and args.sid > 0, "invalid_store")
    if args.action == "inventory":
        receipts = [summarize(src, src.rows()) for src in sources_for(args, env)]
        return result(receipts, args.store, args.sid, args.action)
    require(env.get("RUIYI_V6_DSN"), "missing_target_dsn")
    import psycopg
    with psycopg.connect(env["RUIYI_V6_DSN"]) as db:
        if args.action == "verify":
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            report = verify(db, args.batch, args.store, args.sid)
            if args.check_archives:
                report["archive_check"] = archive_links(db, args.batch, args.store)
                report["gaps"].extend(report["archive_check"]["missing_or_mismatched"])
            return report
        # Enforce the registered store/SID pair on the installed V6 schema.
        if db.execute("SELECT to_regclass('v6.dim_stores')").fetchone()[0]:
            registered = db.execute("SELECT sid FROM v6.dim_stores WHERE store_id=%s",
                                    (args.store,)).fetchone()
            require(registered == (args.sid,), "store_not_registered")
        with closing(sources_for(args, env)) as sources:
            return migrate(db, sources, args.store, args.sid)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    for action in ("inventory", "migrate", "verify"):
        p = subparsers.add_parser(action)
        p.add_argument("--store", default="GOTONOVO-US")
        p.add_argument("--sid", type=int, default=6508)
        if action == "verify":
            p.add_argument("--batch", required=True)
            p.add_argument("--check-archives", action="store_true")
        else:
            p.add_argument("--root", type=Path, required=True)
            p.add_argument("--include-pg", action="store_true")
            p.add_argument("--include-ads", action="store_true")
            p.add_argument("--include-xiyou", action="store_true")
    try:
        report = run(parser.parse_args(argv), os.environ)
    except Exception as exc:
        # SQLite/PG exceptions can contain SQL values, URLs and credential data.
        error = str(exc) if isinstance(exc, LegacyError) else type(exc).__name__
        print(json.dumps({"error": error, "published": False}), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    return 2 if report["gaps"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
