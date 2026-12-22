"""Offline DDL checks and rollback-only tests on an isolated local PostgreSQL."""
from datetime import timedelta
import os
from unittest import TestCase
from unittest.mock import MagicMock

from psycopg import errors

import v6_focus_recheck_schema as ledger
import v6_focus_schema as base
from v6_focus_openapi import query
from v6_metrics import InvalidEvidence, PERFORMANCE, bounds
from v6_release import manifest_hash
from v6_store import canonical, connect, digest
from test_v6_focus_schema import (
    ANCHOR_ID, ARCHIVE, LEGACY, NEW, OLD, OLD_AT, PAIRS, SCOPE, SECOND, SID, STORE,
    _fixtures, _target,
)


RUN = OLD + timedelta(days=8)
STAMP = bounds(RUN)[0] + timedelta(minutes=10)
CHILD = PAIRS[0][1]
CHANGES = {CHILD: ["amount", "seller_skus"]}
HASH = digest("test response")
INSERT = """INSERT INTO v6.focus_recheck
    (store_id,sid,scope_id,report_date,checkpoint,run_day,checked_at,
     prior_release_id,release_id,prior_batch_id,batch_id,source_sha256,changes)
    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)"""


def _origin(db, label, at, day=OLD, *, origin="lingxing-openapi", changes=None):
    key, fact = digest(label), digest("fact " + label)
    attrs = dict(kind="focus_product_capture_v1", day=str(day), source_kind="response",
                 original=None, query=query(SID, day))
    if changes:
        attrs.update(changes)
    db.execute("""INSERT INTO lx_source.receipt
           (store_id,receipt_id,origin,acquired_at,attrs,object_name,byte_sha256)
           VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s)""",
               (STORE, key, origin, at, canonical(attrs), PERFORMANCE, HASH))
    db.execute("""INSERT INTO v6.focus_origin
           (store_id,sid,scope_id,batch_id,report_date,receipt_id,fact_key,received_at,verified_at)
           VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
               (STORE, SID, SCOPE, key, day, key, fact, at, at + SECOND))
    return key


def _manifest(db, parent, old, index, *, scope=SCOPE):
    at = STAMP + index * 10 * SECOND
    tail = _origin(db, f"tail {index}", at, RUN)
    batches = {OLD:old, RUN:tail}
    signature = manifest_hash("preview", STORE, scope, batches)
    return db.execute("""INSERT INTO v6.focus_manifest
        (store_id,sid,scope_id,previous_id,legacy_release_id,first_day,effective_day,last_day,
         product_received_at,published_at,batches,manifest_sha256)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING release_id""",
        (STORE, SID, scope, parent, ANCHOR_ID, OLD, NEW, RUN, at, at + 2 * SECOND,
         canonical({str(d):k for d,k in batches.items()}), signature)).fetchone()[0]


def _selected(db, version, day=OLD):
    return [b for b, in db.execute("""SELECT batch_id FROM v6.focus_release_day
        WHERE release_id=%s AND store_id=%s AND scope_id=%s AND report_date=%s""",
        (version, STORE, SCOPE, day))]


def _entry(prior, version, batch, **overrides):
    values = dict(store_id=STORE, sid=SID, scope_id=SCOPE, report_date=OLD, checkpoint=8, run_day=RUN,
                  checked_at=STAMP + 4 * SECOND, prior_release_id=prior, release_id=version,
                  prior_batch_id=ARCHIVE, batch_id=batch, source_sha256=HASH, changes=CHANGES)
    values.update(overrides)
    values["changes"] = canonical(values["changes"])
    return tuple(values.values())


class Installation(TestCase):
    def test_reject_foreign_databases_and_role_substitution(self):
        db = MagicMock()
        for db.info.dbname, role in (("other", "ruiyi_pc_app"), ("ruiyi", None),
                                     ("ruiyi", "test_other"), ("test_qa", "public"),
                                     ("test_qa", 'test_qa"; SELECT 1; --')):
            with self.assertRaises(InvalidEvidence):
                ledger.install(db, role)
        db.execute.assert_not_called()

    def test_ddl_grants_are_checked_in_transaction(self):
        db = MagicMock()
        db.info.dbname = "ruiyi"
        db.execute.return_value.fetchone.side_effect = [
            (True,), (True,), (True, True, True, False)]
        with self.assertRaisesRegex(InvalidEvidence, "invalid_recheck_grants"):
            ledger.install(db)
        self.assertIs(db.transaction.return_value.__exit__.call_args.args[0], InvalidEvidence)
        ddl = ledger.schema()
        self.assertIn("CREATE OR REPLACE VIEW v6.focus_release_day", ddl)
        self.assertNotIn("DROP ", ddl)
        self.assertEqual(ddl.count("REFERENCES v6.focus_manifest"), 2)
        self.assertEqual(ddl.count("REFERENCES v6.focus_origin"), 2)
        self.assertIn("REVOKE ALL ON v6.focus_recheck FROM PUBLIC", ddl)
        self.assertIn("BEFORE UPDATE OR DELETE OR TRUNCATE", ddl)
        for _, child in PAIRS:
            self.assertIn(child, ddl)
        self.assertIn(PERFORMANCE, ddl)


class RollbackOnly(TestCase):
    def _validate(self, db):
        _fixtures(db)
        db.execute("ALTER TABLE lx_source.receipt ADD COLUMN object_name text, ADD COLUMN byte_sha256 text")
        base.install(db)
        db.execute("""INSERT INTO v6.focus_origin
            (store_id,sid,scope_id,batch_id,report_date,legacy_release_id,legacy_scope,received_at,verified_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (STORE,SID,SCOPE,ARCHIVE,OLD,ANCHOR_ID,LEGACY,OLD_AT,OLD_AT+SECOND))
        prior = _manifest(db, None, ARCHIVE, 0)
        stamp = STAMP + 4 * SECOND
        corrected = _origin(db, "changed", stamp)
        fact = digest("fact changed")
        with db.cursor() as cur:
            cur.executemany("""INSERT INTO v6.focus_item
                 (fact_key,row_no,child_asin,parent_asin,seller_skus,raw_payload,amount)
                 VALUES(%s,%s,%s,%s,%s,%s::jsonb,%s)""",
                 [(fact, n, c, p, [c,"new"] if c == CHILD else [c],
                   canonical({"_focus_row_sha256":digest(c)}), 20 if c == CHILD else 10)
                  for n,(p,c) in enumerate(PAIRS,1)])
        version = _manifest(db, prior, corrected, 1)
        self.assertEqual(_selected(db, prior), [ARCHIVE])
        self.assertEqual(_selected(db, version), [])
        acl = "SELECT oid,relowner,relacl::text FROM pg_class WHERE oid='v6.focus_release_day'::regclass"
        before = db.execute(acl).fetchone()
        self.assertEqual(ledger.install(db, role=None), {"status":"installed"})
        self.assertEqual(db.execute(acl).fetchone(), before)
        self.assertEqual(_selected(db, version), [])
        self.assertEqual(len(_selected(db, version, RUN)), 1)
        self.assertEqual(_selected(db, prior), [ARCHIVE])
        with self.assertRaisesRegex(InvalidEvidence, "unexpected_recheck_schema"):
            ledger.install(db, role=None)

        for change in ({}, [], {CHILD:[]}, {CHILD:["spend","spend"]}, {CHILD:"spend"},
                       {CHILD:["not_a_field"]}, {"B0ZZZZZZZZ":["spend"]}, {CHILD:[None]}):
            with self.subTest(change=change), self.assertRaises(errors.CheckViolation), db.transaction():
                db.execute(INSERT, _entry(prior,version,corrected,changes=change))
        for invalid in (dict(checkpoint=3),dict(checkpoint=4),dict(run_day=RUN-timedelta(days=1)),
                        dict(checked_at=stamp+SECOND),dict(sid=SID+1),dict(scope_id=digest("wrong")),
                        dict(prior_batch_id=corrected),dict(batch_id=ARCHIVE),dict(release_id=prior),
                        dict(source_sha256="bad"),dict(source_sha256=digest("other")),
                        dict(report_date=NEW),dict(prior_release_id=version)):
            values = dict(zip(("store_id","sid","scope_id","report_date","checkpoint","run_day",
                 "checked_at","prior_release_id","release_id","prior_batch_id","batch_id",
                 "source_sha256","changes"),_entry(prior,version,corrected)))
            values.update(invalid)
            with self.subTest(invalid=invalid), self.assertRaises(errors.CheckViolation), db.transaction():
                db.execute(INSERT, tuple(values.values()))

        for i, kwargs in enumerate((dict(origin="lingxing-mcp"), dict(changes={"day":str(NEW)}),
                        dict(changes={"query":query(SID+1,OLD)}),
                        dict(changes={"source_kind":"reference","original":corrected})), 2):
            invalid = _origin(db, f"invalid {i}", stamp, **kwargs)
            candidate = _manifest(db, prior, invalid, i)
            with self.assertRaises(errors.CheckViolation), db.transaction():
                db.execute(INSERT, _entry(prior,candidate,invalid))
            self.assertEqual(_selected(db,candidate), [])

        db.execute(INSERT, _entry(prior,version,corrected))
        self.assertEqual(_selected(db, prior), [ARCHIVE])
        self.assertEqual(_selected(db, version), [corrected])
        self.assertEqual(db.execute("""SELECT count(*),sum(d.amount) FROM v6.focus_release_day r
            JOIN v6.focus_product_daily d USING(store_id,scope_id,report_date,batch_id)
            WHERE r.release_id=%s AND r.report_date=%s""", (version, OLD)).fetchone(),(28,290))
        with self.assertRaises(errors.UniqueViolation), db.transaction():
            db.execute(INSERT, _entry(prior,version,corrected))
        # A later manifest must inherit this exact day's approval continuously.
        next_id = _manifest(db, version, corrected, 6)
        descendant = _manifest(db, next_id, corrected, 7)
        self.assertEqual(_selected(db,descendant), [corrected])
        fork = _manifest(db, prior, corrected, 8)
        self.assertEqual(_selected(db,fork), [])
        replaced = _manifest(db, descendant, ARCHIVE, 9)
        reused = _manifest(db, replaced, corrected, 10)
        self.assertEqual(_selected(db,reused), [])
        unapproved = _origin(db, "unapproved", STAMP + 70*SECOND)
        skipped = _manifest(db, descendant, unapproved, 11)
        with self.assertRaises(errors.CheckViolation), db.transaction():
            db.execute(INSERT,_entry(next_id,skipped,unapproved,prior_batch_id=corrected,
                                    checked_at=STAMP+70*SECOND,checkpoint=0))
        self.assertEqual(_selected(db, skipped), [])
        db.execute(INSERT, _entry(descendant,descendant,corrected,changes={},prior_batch_id=corrected,
                                 checked_at=STAMP+110*SECOND,checkpoint=0))
        self.assertEqual(_selected(db,descendant), [corrected])
        for statement in ("UPDATE v6.focus_recheck SET sid=sid","DELETE FROM v6.focus_recheck",
                          "TRUNCATE v6.focus_recheck"):
            with self.assertRaisesRegex(errors.RaiseException,"append-only"),db.transaction():
                db.execute(statement)
        self.assertEqual(db.execute("SELECT count(*) FROM v6.focus_recheck").fetchone(),(2,))

    def test_approved_chain_and_unchanged_legacy_selection(self):
        dsn = os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        name = _target(dsn)
        with connect(dsn) as db:
            self.assertEqual(db.execute("""SELECT current_database()=%s AND
                ((inet_server_addr() IS NULL AND inet_client_addr() IS NULL) OR
                 (inet_server_addr() IN ('127.0.0.1'::inet,'::1'::inet)
                  AND inet_client_addr() IN ('127.0.0.1'::inet,'::1'::inet)))""",(name,)).fetchone(),(True,))
            empty = "SELECT to_regnamespace('v6'),to_regnamespace('lx_source')"
            with db.transaction(force_rollback=True):
                self.assertEqual(db.execute(empty).fetchone(), (None,None))
                self._validate(db)
            self.assertEqual(db.execute(empty).fetchone(), (None,None))
