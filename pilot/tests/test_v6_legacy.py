"""Offline source fixtures and transactional PostgreSQL acceptance for M1."""
from contextlib import closing
from decimal import Decimal
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest

import v6_legacy as legacy

STORE, SID = "GOTONOVO-US", 6508
TEST_DSN = os.getenv("RUIYI_V6_INTEGRATION_DSN") or os.getenv("RUIYI_WAREHOUSE_INTEGRATION_DSN")


def create(path, ddl, rows=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(ddl)
        for query, values in rows:
            db.execute(query, values)


def fixtures(root):
    """Six intentionally small V5 stores; no connection to live files."""
    scope = {"store_id": STORE, "sid": SID, "range_start": "2026-12-05", "closed_through": "2026-12-06"}
    create(root / "annual-evidence/operations.sqlite", """
        CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE daily(day TEXT PRIMARY KEY,facts TEXT,parents TEXT);
        CREATE TABLE terms(day TEXT,word TEXT,cost INTEGER);
        CREATE TABLE parts(day TEXT,campaign TEXT);
        CREATE TABLE links(day TEXT,campaign TEXT);
        CREATE TABLE activity(day TEXT,campaign TEXT);
        INSERT INTO daily VALUES('2026-12-06','{}','{}'),('2026-12-05','{}','{}');
        INSERT INTO terms VALUES('2026-12-05','gold shower head',19900),
                                ('2026-12-05','gold shower head',19900);
    """, [("INSERT INTO meta VALUES ('scope',?)", (json.dumps(scope),))])
    create(root / "asin-profiles/profiles.sqlite3", """
        CREATE TABLE asin_profiles(store_id TEXT,child_asin TEXT,rank_keywords_json TEXT,
                       PRIMARY KEY(store_id,child_asin)) WITHOUT ROWID;
        CREATE TABLE workbench_term_reviews(store TEXT,term TEXT,PRIMARY KEY(store,term)) WITHOUT ROWID;
        CREATE TABLE cfg_business_rules(store_id TEXT PRIMARY KEY,settings_json TEXT);
        INSERT INTO asin_profiles VALUES('GOTONOVO-US','B000000001','["喷头","gold"]');
        INSERT INTO workbench_term_reviews VALUES('GOTONOVO-US','shower valve kit');
        INSERT INTO cfg_business_rules VALUES('GOTONOVO-US','{"ai_model_config":{"provider":"rules"}}');
    """)
    create(root / "search-terms/search-terms.sqlite3", """
        CREATE TABLE search_term_daily(store_id TEXT,report_date TEXT,term_id TEXT,ad_orders INTEGER,
                   spend INTEGER,PRIMARY KEY(store_id,report_date,term_id)) WITHOUT ROWID;
        CREATE TABLE search_term_marks(store_id TEXT,term_id TEXT,ops_status TEXT,PRIMARY KEY(store_id,term_id));
        CREATE TABLE search_term_lingxing_stores(store_id TEXT PRIMARY KEY,sid INTEGER);
        CREATE TABLE search_term_lingxing_keys(term_id TEXT PRIMARY KEY);
        CREATE TABLE search_term_lingxing_days(report_date TEXT PRIMARY KEY);
        INSERT INTO search_term_daily VALUES('GOTONOVO-US','2026-12-06','9223372036854775808',NULL,272300);
        INSERT INTO search_term_marks VALUES('GOTONOVO-US','9223372036854775808','TO_SCALE');
    """)
    create(root / "xiyou-ranks/ranks.sqlite3", """
        CREATE TABLE rank_snapshots(keyword TEXT,snapshot_date TEXT,total_rank INTEGER,
                                  PRIMARY KEY(keyword,snapshot_date));
        INSERT INTO rank_snapshots VALUES ('Gold Shower Head','2026-12-04',1);
    """)
    create(root / "backfill/queue.sqlite3", """
        CREATE TABLE jobs(id TEXT PRIMARY KEY,start_date TEXT,end_date TEXT,status TEXT,pending_dates TEXT);
        CREATE TABLE requests(id TEXT PRIMARY KEY);
        CREATE TABLE worker(singleton INTEGER PRIMARY KEY);
        CREATE TABLE scheduled_day(business_date TEXT PRIMARY KEY);
        CREATE TABLE scheduler(singleton INTEGER PRIMARY KEY);
        CREATE TABLE job_failure_event(job_id TEXT,attempt INTEGER,PRIMARY KEY(job_id,attempt));
        CREATE TABLE job_failure_alert(job_id TEXT PRIMARY KEY);
        INSERT INTO jobs VALUES('j','2026-12-01','2026-12-06','running','["2026-12-06"]');
        INSERT INTO job_failure_event VALUES('j',1);
    """)
    create(root / "auth/accounts.sqlite3", """
        CREATE TABLE pilot_user(username TEXT PRIMARY KEY,role TEXT,salt BLOB,password_hash BLOB,
                                active INTEGER,failures INTEGER,locked_until INTEGER);
        CREATE TABLE pilot_session(id TEXT PRIMARY KEY,username TEXT);
        INSERT INTO pilot_session VALUES('discard-this-session','viewer1');
    """, [("INSERT INTO pilot_user VALUES (?,?,?,?,?,?,?)",
           ("viewer1", "viewer", b"x"*16, b"y"*32, 0, 4, 1780000100))])
    for relative in legacy.JSON_PATHS:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"sid":6508,"amount":1234567891234567.000123456789,"records":[1,2]}', encoding="utf8")
    (root / "annual-evidence/operations.before-v5.sqlite").write_bytes(b"archive-only")
    archive = root / "annual-evidence/year-window-test/daily/2026-12-05.json.gz"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"fixture-original-gzip")
    (archive.parent.parent / "manifest.json").write_bytes(b"{}")


class LegacyInputs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        fixtures(self.root)

    def scan(self):
        result = {}
        for src in legacy.file_sources(self.root, STORE, SID):
            items = tuple(src.rows())
            result[src.origin] = legacy.summarize(src, items), items
        return result

    def test_source_keys_dates_precise_numbers_and_account_boundaries(self):
        data = self.scan()
        receipts = [r for r, _ in data.values()]
        report = legacy.result(receipts, STORE, SID, "inventory")
        self.assertEqual(report["gaps"], [])
        self.assertNotIn("discard-this-session", repr(data))
        self.assertNotIn("viewer1", repr(report))
        self.assertEqual(report["counts"]["excluded_count"], 1)
        self.assertEqual(report["archives"]["v6.ods_archive"]["files"], 2)
        self.assertEqual(report["archives"]["retained_file"]["bytes"], len(b"archive-only"))
        terms, rows = data["annual-evidence/operations.sqlite#terms"]
        self.assertEqual(terms.descriptor["money_scale"], 10000)
        self.assertEqual([r.key["__source_rowid"] for r in rows], [1, 2])
        self.assertEqual(rows[0].payload, rows[1].payload)
        self.assertNotEqual(rows[0].sha, rows[1].sha)
        _, rows = data["search-terms/search-terms.sqlite3#search_term_daily"]
        self.assertEqual(rows[0].key["term_id"], "9223372036854775808")
        self.assertIsNone(rows[0].payload["ad_orders"])
        self.assertEqual(rows[0].payload["spend"], 272300)
        jobs, rows = data["backfill/queue.sqlite3#jobs"]
        self.assertEqual((jobs.first_day, jobs.last_day), ("2026-12-01", "2026-12-06"))
        self.assertEqual(json.loads(rows[0].payload["pending_dates"]), ["2026-12-06"])
        _, rows = data["auth/accounts.sqlite3#pilot_user"]
        self.assertEqual(rows[0].payload["locked_until"], 1780000100)
        self.assertIs(rows[0].payload["active"], False)
        _, rows = data["annual-evidence/today-observation.json"]
        self.assertEqual(rows[0].payload["amount"], Decimal("1234567891234567.000123456789"))
        self.assertEqual(report["batch_id"], legacy.snapshot_id(list(reversed(receipts)), STORE, SID))

    def test_gaps_invalid_store_and_secrets_do_not_become_business_records(self):
        create(self.root / "annual-evidence/operations.sqlite", "DELETE FROM daily WHERE day='2026-12-06';")
        create(self.root / "asin-profiles/profiles.sqlite3", """
            INSERT INTO workbench_term_reviews VALUES('ANOTHER-STORE','foreign');
            UPDATE cfg_business_rules SET settings_json='{"ai_model_config":{"apiKey":"do-not-copy"}}';
        """)
        path = self.root / "annual-evidence/ad-group-names.json"
        path.write_text('{"a":1,"a":2}', encoding="utf8")
        data = self.scan()
        report = legacy.result([r for r, _ in data.values()], STORE, SID, "inventory")
        self.assertEqual(report["counts"]["rejected_count"], 3)
        self.assertEqual(len(report["gaps"]), 4)
        self.assertEqual(data["annual-evidence/operations.sqlite#daily"][0].descriptor["missing_days"],
                         ["2026-12-06"])
        self.assertEqual(data["annual-evidence/ad-group-names.json"][1][0].reason, "duplicate_json_key")
        self.assertNotIn("do-not-copy", repr(data))
        self.assertNotIn("foreign", repr(data))

    def test_counts_order_and_precision_affect_the_fingerprint(self):
        r = legacy.Item.accepted({"row": 1}, {"a": Decimal("1.00000000000000000001")}, None)
        other = legacy.Item.accepted({"row": 1}, {"a": Decimal("1.00000000000000000002")}, None)
        self.assertNotEqual(r.sha, other.sha)
        src = legacy.Source("file", "json", {}, 2)
        with self.assertRaisesRegex(legacy.LegacyError, "source_count"):
            legacy.summarize(src, (r,))
        x, y = legacy.summarize(src, (r, other)), legacy.summarize(src, (other, r))
        self.assertNotEqual(x.identity(STORE, SID), y.identity(STORE, SID))
        self.assertNotEqual(x.identity(STORE, SID), x.identity(STORE, SID + 1))
        with self.assertRaisesRegex(legacy.LegacyError, "manifest_ambiguous"):
            legacy.snapshot_id([x, x], STORE, SID)

    def test_missing_input_does_not_get_created(self):
        with tempfile.TemporaryDirectory() as root:
            data = list(legacy.file_sources(Path(root), STORE, SID))
            self.assertTrue(all(r.disposition == "missing" for r in data))
            self.assertEqual(list(Path(root).iterdir()), [])


@unittest.skipUnless(TEST_DSN, "requires an isolated PostgreSQL test DSN")
class LegacyPostgres(unittest.TestCase):
    def test_verified_replay_revision_quarantine_and_tamper_detection(self):
        import psycopg
        with tempfile.TemporaryDirectory() as temp, closing(psycopg.connect(TEST_DSN)) as db:
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            root = Path(temp)
            fixtures(root)
            db.execute(legacy.SCHEMA.read_text(encoding="utf8"))

            def load():
                return legacy.migrate(db, legacy.file_sources(root, STORE, SID), STORE, SID)

            v1 = load()
            self.assertFalse(v1["gaps"])
            self.assertEqual(v1["counts"]["excluded_count"], 1)
            v2 = load()
            self.assertEqual(v2["reused_sources"], v1["source_count"])
            self.assertEqual(v1["batch_id"], v2["batch_id"])
            account = db.execute("""
                SELECT username,role,salt,password_hash,locked_until,active,failures
                  FROM v6.legacy_account a JOIN v6.legacy_manifest m USING (source_id)
                 WHERE m.batch_id=%s
            """, (v1["batch_id"],)).fetchone()
            self.assertEqual(account, ("viewer1", "viewer", b"x"*16, b"y"*32, 1780000100, False, 4))
            rows = db.execute("""
                SELECT r.raw_payload::text FROM v6.legacy_row r
                JOIN v6.legacy_manifest m USING (source_id) WHERE m.batch_id=%s
            """, (v1["batch_id"],)).fetchall()
            self.assertNotIn("password_hash", repr(rows))
            self.assertNotIn("discard-this-session", repr(rows))
            self.assertIn("1234567891234567.000123456789", repr(rows))
            create(root / "search-terms/search-terms.sqlite3", """
                UPDATE search_term_marks SET ops_status='REVIEWED';
            """)
            (root / "warehouse-source/listing.json").write_text('{"secret":"discard"}', encoding="utf8")
            v3 = load()
            self.assertEqual(v3["counts"]["rejected_count"], 1)
            self.assertEqual(v3["reused_sources"], v3["source_count"] - 2)
            self.assertNotEqual(v3["batch_id"], v1["batch_id"])
            prior = legacy.verify(db, v1["batch_id"], STORE, SID)
            self.assertEqual(prior["counts"], v1["counts"])
            db.execute("""
                UPDATE v6.legacy_row SET raw_payload='{}'::jsonb
                  WHERE source_id IN (SELECT source_id FROM v6.legacy_manifest
                     WHERE batch_id=%s AND origin='search-terms/search-terms.sqlite3#search_term_marks')
            """, (v3["batch_id"],))
            with self.assertRaisesRegex(legacy.LegacyError, "payload_mismatch"):
                legacy.verify(db, v3["batch_id"], STORE, SID)
            db.rollback()

    def test_public_pg_store_filter_and_legacy_key_recovery(self):
        import psycopg
        with closing(psycopg.connect(TEST_DSN)) as db:
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            db.execute(Path(legacy.SCHEMA).with_name("warehouse.sql").read_text(encoding="utf8"))
            db.execute(legacy.SCHEMA.read_text(encoding="utf8"))
            tag = "fixture-" + hashlib.sha256(os.urandom(20)).hexdigest()[:16]
            sid = int.from_bytes(os.urandom(6), "big") + 1
            db.execute("INSERT INTO public.dwd_store_scope VALUES (%s,%s,%s)", (tag, sid, "a" * 64))
            db.execute("""
                INSERT INTO public.dwd_store_sales_daily VALUES (%s,'2026-12-06',546.1234,11,now())
            """, (tag,))
            source = legacy.pg_table(db, "public", "dwd_store_sales_daily", tag, sid)
            self.assertEqual(source.count, 1)
            self.assertEqual(source.descriptor["pk"], ["store_id", "report_date"])
            item, = source.rows()
            self.assertEqual(item.payload["total_sales"], Decimal("546.1234"))
            self.assertEqual(item.day, "2026-12-06")
            # The real importer uses distinct source and COPY connections. Keep
            # this synthetic fixture in one rollback-only transaction.
            source.rows = lambda: (item,)
            report = legacy.migrate(db, [source], tag, sid)
            self.assertEqual(report["counts"]["loaded_count"], 1)
            db.rollback()
