"""Measure ODS payload sharing in an empty, rollback-only PostgreSQL lab.

Call run(source, target, batches) inside v6_read.snapshot(source). Both variants
retain every ordinal and decoded value. Original pages, DWD rows and releases are
unchanged in this experiment and are excluded from both byte counts.
"""
from __future__ import annotations

import hashlib
import re

from psycopg.pq import TransactionStatus

from v6_deployment import DATABASE, STORE
from v6_metrics import PERFORMANCE
from v6_release import product_scope, require
from v6_store import canonical, digest


_HEX = re.compile(r"[0-9a-f]{64}")
_LAB = re.compile(r"test_ry46_[A-Za-z0-9_]+")
_FIELDS = "batch_id,page_no,row_no,raw_payload,nested_json"
_ORDER = " ORDER BY page_no,row_no"


def _guard(source, target):
    require(source is not target and source.info.transaction_status == TransactionStatus.INTRANS
            and source.info.dbname == DATABASE, "read_only_snapshot_required")
    require(source.execute("""SELECT pg_catalog.current_database()=%s
          AND pg_catalog.current_setting('port')='5432'
          AND pg_catalog.current_setting('transaction_read_only')='on'
          AND pg_catalog.current_setting('transaction_isolation') IN ('repeatable read','serializable')
          AND pg_catalog.current_setting('server_encoding')='UTF8'""", (DATABASE,)).fetchone() == (True,),
            "read_only_snapshot_required")
    info = target.info
    require(info.transaction_status == TransactionStatus.IDLE and isinstance(info.dbname, str)
            and _LAB.fullmatch(info.dbname) and info.port == 55582
            and isinstance(info.host, str) and info.host.startswith("/") and "," not in info.host,
            "isolated_storage_lab_required")


def _empty_target(db):
    db.execute("SET LOCAL search_path=pg_catalog")
    require(db.execute("""SELECT current_database()=%s AND current_setting('port')='55582'
            AND inet_server_addr() IS NULL AND inet_client_addr() IS NULL
            AND current_setting('listen_addresses')='' AND current_setting('unix_socket_directories')=%s
            AND current_setting('transaction_read_only')='off' AND current_setting('server_encoding')='UTF8'
            AND current_setting('session_replication_role')='origin'""",
                       (db.info.dbname, db.info.host)).fetchone() == (True,), "isolated_storage_lab_required")
    require(db.execute("""SELECT
            NOT EXISTS (SELECT FROM pg_namespace WHERE nspname !~ '^pg_'
                        AND nspname NOT IN ('public','information_schema'))
        AND NOT EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)
        AND NOT EXISTS (SELECT FROM pg_proc WHERE pronamespace='public'::regnamespace)
        AND NOT EXISTS (SELECT FROM pg_type WHERE typnamespace='public'::regnamespace)
        AND NOT EXISTS (SELECT FROM pg_extension WHERE extname<>'plpgsql')
        AND NOT EXISTS (SELECT FROM pg_event_trigger)
        AND NOT EXISTS (SELECT FROM pg_largeobject_metadata)
        AND NOT EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database()
                         AND pid<>pg_backend_pid())""").fetchone() == (True,), "empty_exclusive_lab_required")


def _selection(source, batches):
    require(isinstance(batches, (list, tuple)) and batches
            and all(isinstance(k, str) and _HEX.fullmatch(k) for k in batches)
            and len(set(batches)) == len(batches), "invalid_storage_selection")
    rows = source.execute("""SELECT batch_id,store_id,sid,scope_id,first_day,received_rows,page_count,scope
        FROM v6.sys_batch WHERE batch_id=ANY(%s::text[]) AND endpoint=%s
          AND first_day=last_day AND state='checked' AND source_kind='response'
          AND currency='USD' AND received_rows=expected_rows AND received_rows>0 AND page_count>0
          AND issues->'blocking'='[]'::jsonb AND received_at<=verified_at AND verified_at<=clock_timestamp()
        ORDER BY first_day,received_at,batch_id""", (list(batches), PERFORMANCE)).fetchall()
    require(len(rows) == len(batches) and {r[0] for r in rows} == set(batches), "missing_checked_daily_batch")
    store, sid, scope = rows[0][1:4]
    require(store.lower() == STORE and type(sid) is int and sid > 0 and product_scope(sid) == scope
            and all(r[1:4] == (store,sid,scope) and digest(canonical(r[7])) == scope for r in rows),
            "inconsistent_product_scope")
    require((rows[-1][4] - rows[0][4]).days + 1 == len({r[4] for r in rows}), "nonconsecutive_product_days")
    return rows


# Hash a length-framed, typed tuple. No delimiter ambiguity or cross-day sharing.
# The payload is PostgreSQL's complete JSONB value, independent of the projected
# business columns. JSONB binary COPY also preserves numeric scale on readback.
_KEY = "sha256(record_send(ROW(store_id,sid,scope_id,report_date,raw_payload)))"
_SCHEMA = f"""
CREATE SCHEMA lab;
REVOKE ALL ON SCHEMA lab FROM PUBLIC;
CREATE TABLE lab.original (
    batch_id text NOT NULL, page_no integer NOT NULL, row_no integer NOT NULL CHECK(row_no>0),
    raw_payload jsonb NOT NULL, nested_json jsonb NOT NULL DEFAULT '{{}}',
    PRIMARY KEY(batch_id,page_no,row_no));
CREATE TABLE lab.payload (
    fingerprint bytea PRIMARY KEY, store_id text NOT NULL, sid bigint NOT NULL,
    scope_id text NOT NULL, report_date date NOT NULL, raw_payload jsonb NOT NULL,
    CHECK(fingerprint={_KEY}));
CREATE TABLE lab.ordinal (
    batch_id text NOT NULL, page_no integer NOT NULL, row_no integer NOT NULL CHECK(row_no>0),
    fingerprint bytea NOT NULL REFERENCES lab.payload(fingerprint),
    nested_json jsonb NOT NULL DEFAULT '{{}}', PRIMARY KEY(batch_id,page_no,row_no))
"""


def _stream(db, query, bid, sink=None):
    h = hashlib.sha256()
    with db.cursor() as cursor, cursor.copy(
            f"COPY ({query}{_ORDER}) TO STDOUT (FORMAT BINARY)", (bid,)) as reader:
        for block in reader:
            h.update(block)
            if sink is not None:
                sink.write(block)
    return h.digest()


def _batch(source, target, meta):
    bid, store, sid, scope, day, count, pages, _ = meta
    query = f"SELECT {_FIELDS} FROM lab.original WHERE batch_id=%s"
    with target.cursor() as cursor, cursor.copy(
            f"COPY lab.original ({_FIELDS}) FROM STDIN (FORMAT BINARY)") as sink:
        expected = _stream(source, query.replace("lab.original", "v6.ods_record"), bid, sink)
    positions = target.execute("""SELECT page_no,min(row_no),max(row_no),count(*)
             FROM lab.original WHERE batch_id=%s GROUP BY page_no ORDER BY page_no""", (bid,)).fetchall()
    require(len(positions) == pages and sum(p[3] for p in positions) == count
            and all(no == i and first == 1 and last == n for i,(no,first,last,n) in enumerate(positions,1)),
            "invalid_product_ordinals")
    # A conflict only avoids another payload write. The exact COPY readback
    # below must still attest every original field, including unknown keys.
    material = """SELECT %s::text AS store_id,%s::bigint AS sid,%s::text AS scope_id,
                %s::date AS report_date,a.* FROM lab.original a WHERE batch_id=%s"""
    args = (store, sid, scope, day, bid)
    added = target.execute(f"""INSERT INTO lab.payload
            SELECT {_KEY},store_id,sid,scope_id,report_date,raw_payload FROM ({material}) m
            ORDER BY page_no,row_no ON CONFLICT(fingerprint) DO NOTHING""", args).rowcount
    n = target.execute(f"""INSERT INTO lab.ordinal
            SELECT batch_id,page_no,row_no,{_KEY},nested_json FROM ({material}) m
            ORDER BY page_no,row_no""", args).rowcount
    require(n == count and 0 <= added <= count, "product_reference_count_mismatch")
    valid = target.execute(f"""SELECT count(*) FROM lab.ordinal o JOIN lab.payload p USING(fingerprint)
            WHERE store_id=%s AND sid=%s AND scope_id=%s AND report_date=%s AND batch_id=%s
              AND fingerprint={_KEY}""", args).fetchone()
    require(valid == (count,), "invalid_product_fingerprint")
    restored = f"""SELECT {_FIELDS} FROM lab.ordinal JOIN lab.payload USING(fingerprint) WHERE batch_id=%s"""
    require(_stream(target, query, bid) == expected == _stream(target, restored, bid),
            "product_storage_readback_mismatch")
    return added


def _measure(db, table):
    total, indexes = db.execute("""SELECT pg_total_relation_size(%s::regclass),
                             pg_indexes_size(%s::regclass)""", (table,table)).fetchone()
    require(total >= indexes > 0, "invalid_lab_size")
    return {"total_bytes":total, "primary_index_bytes":indexes}


def run(source, target, batches):
    """Return aggregate measurements only. Never commit either connection."""
    _guard(source, target)
    chosen = _selection(source, batches)
    by_day = {}
    with target.transaction(force_rollback=True):
        _empty_target(target)
        target.execute(_SCHEMA)
        for meta in chosen:
            added = _batch(source, target, meta)
            day = by_day.setdefault(meta[4].isoformat(), dict(batches=0, rows=0, unique_payloads=0))
            day["batches"] += 1
            day["rows"] += meta[5]
            day["unique_payloads"] += added
        rows = sum(d["rows"] for d in by_day.values())
        unique = sum(d["unique_payloads"] for d in by_day.values())
        require(target.execute("""SELECT (SELECT count(*) FROM lab.original),
                 (SELECT count(*) FROM lab.ordinal),(SELECT count(*) FROM lab.payload)""").fetchone()
                == (rows, rows, unique) and 0 < unique <= rows, "lab_count_mismatch")
        sizes = {name:_measure(target, "lab."+name) for name in ("original","payload","ordinal")}
        a = sizes["original"]["total_bytes"]
        b = sizes["payload"]["total_bytes"] + sizes["ordinal"]["total_bytes"]
        result = dict(batches=len(chosen), days=by_day, rows=rows, unique_payloads=unique,
                      reused_rows=rows-unique, original_bytes=a, shared_bytes=b, saved_bytes=a-b,
                      saved_pct=round(100*(a-b)/a,4), relations=sizes, readback_exact=True)
    return result
