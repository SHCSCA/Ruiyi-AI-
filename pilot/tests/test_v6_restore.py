"""Restore guard units and one optional rollback-only isolated PostgreSQL catalog test."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import v6_restore as recovery


SOURCE = "ruiyi_source_test"
TARGET = "v6_restore_test"
TOC = b"""; Selected TOC Entries:
5; 2615 16444 SCHEMA - v6 service
8; 1255 16449 FUNCTION v6 ensure_month(text, date) service
10; 1259 16461 TABLE v6 dim_stores service
12; 0 16461 TABLE DATA v6 dim_stores service
20; 0 0 INDEX ATTACH v6 sales_idx service
"""


class RestoreGuards(unittest.TestCase):
    def test_test_only_never_accepts_source_alias_or_default_databases(self):
        recovery.check_names(SOURCE, TARGET)
        for a, b in [(SOURCE, SOURCE), ("prod", TARGET), (SOURCE, "postgres"),
                     (SOURCE, "host=example dbname=restore_test"), (SOURCE, "v6_restore_test\n")]:
            with self.subTest(names=(a, b)), self.assertRaises(recovery.Refused):
                recovery.check_names(a, b)

    def test_empty_database_means_more_than_an_absent_v6_schema(self):
        db = MagicMock()
        for occupied, schema in [(True, False), (False, True), (True, True)]:
            db.execute.return_value.fetchone.return_value = (occupied, schema)
            with self.assertRaisesRegex(recovery.Refused, "target_not_empty"):
                recovery.check_target(db)
        db.execute.return_value.fetchone.return_value = (False, False)
        recovery.check_target(db)
        with self.assertRaisesRegex(recovery.Refused, "unexpected_target_objects"):
            recovery.check_target(db, restored=True)

    def test_negative_guard_requires_known_source_and_all_four_triggers(self):
        from pathlib import Path
        src=Path(recovery.__file__).with_name("v6_negative_index.sql").read_text("utf-8").split("$guard$")[1]
        valid=(src,False,["search_path=pg_catalog"],"plpgsql",True)
        triggers=[(n,n+s,t) for n in ("negative_index","negative_seal")
                  for s,t in (("_append",7),("_immutable",58))]
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = valid
        db.execute.return_value.fetchall.return_value = triggers
        recovery.check_negative_guard(db)
        db.execute.return_value.fetchall.return_value = triggers[1:]
        with self.assertRaisesRegex(recovery.Refused,"missing_negative_trigger"):
            recovery.check_negative_guard(db)
        for row in (("changed",*valid[1:]),(src,True,*valid[2:])):
            db.execute.return_value.fetchone.return_value = row
            with self.assertRaisesRegex(recovery.Refused,"unrecognized_negative_guard"):
                recovery.check_negative_guard(db)

    def test_only_known_private_search_projection_is_supported(self):
        from pathlib import Path
        src=Path(recovery.__file__).with_name("v6_negative_search.sql").read_text("utf-8").split("$derive$")[1]
        db=MagicMock()
        valid=(src,False,["search_path=pg_catalog"],"plpgsql",True)
        db.execute.return_value.fetchone.return_value=valid
        db.execute.return_value.fetchall.return_value=[
            ("negative_terms_v1","negative_terms_derive_v1",23,"O",True,0,"")]
        recovery.check_search_guard(db)
        db.execute.return_value.fetchall.return_value=[]
        with self.assertRaisesRegex(recovery.Refused,"missing_negative_search_trigger"):
            recovery.check_search_guard(db)
        db.execute.return_value.fetchone.return_value=(src,True,*valid[2:])
        with self.assertRaisesRegex(recovery.Refused,"unrecognized_negative_search_guard"):
            recovery.check_search_guard(db)

    def test_queue_guard_cannot_be_partial_or_have_a_changed_execution_context(self):
        src = Path(recovery.__file__).with_name("v6_queue.sql").read_text("utf-8").split(
            "CREATE OR REPLACE FUNCTION v6.guard_product_queue_write() RETURNS trigger")[1].split("$$")[1]
        valid = (src, False, ["search_path=pg_catalog"], "plpgsql", True, True, True, True)
        tables = ("dim_stores", "sys_capture_checkpoint", "sys_capture_fence", "sys_capture_gate")
        triggers = [(table, table+"_queue_guard", 62, "O", True) for table in tables]
        db = MagicMock()
        cursor = db.execute.return_value
        cursor.fetchone.return_value, cursor.fetchall.return_value = None, []
        recovery.check_queue_guard(db)
        cursor.fetchall.return_value = triggers
        with self.assertRaisesRegex(recovery.Refused, "missing_queue_guard"):
            recovery.check_queue_guard(db)
        cursor.fetchone.return_value = valid
        recovery.check_queue_guard(db)
        for i, change in enumerate(("modified", True, ["search_path=public"], "sql",
                                    False, False, False, False)):
            cursor.fetchone.return_value = (*valid[:i], change, *valid[i+1:])
            with self.subTest(field=i), self.assertRaisesRegex(recovery.Refused, "unrecognized_queue_guard"):
                recovery.check_queue_guard(db)
        cursor.fetchone.return_value = valid
        for bad in (triggers[1:], triggers+[triggers[0]],
                    [(*triggers[0][:2], 63, "O", True), *triggers[1:]],
                    [(*triggers[0][:3], "D", True), *triggers[1:]],
                    [(*triggers[0][:4], False), *triggers[1:]]):
            cursor.fetchall.return_value = bad
            with self.subTest(trigger=bad[0]), self.assertRaisesRegex(recovery.Refused, "unexpected_queue_triggers"):
                recovery.check_queue_guard(db)

    @unittest.skipUnless(os.environ.get("RUIYI_V6_INTEGRATION_DSN"), "isolated PG required")
    def test_guarded_queue_is_managed_and_modified_guards_are_refused(self):
        import v6_queue
        import v6_store
        with v6_store.connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db:
            self.assertTrue(recovery.TEST_NAME.fullmatch(db.info.dbname))
            with db.transaction(force_rollback=True):
                v6_store.install(db, "restore-queue-fixture", 9632715)
                recovery.check_queue_guard(db)
                v6_queue.install(db)
                revision = recovery.check_managed(db)
                for mutation, reason in (
                    ("ALTER TABLE v6.dim_stores DISABLE TRIGGER dim_stores_queue_guard",
                     "unexpected_queue_triggers"),
                    ("GRANT EXECUTE ON FUNCTION v6.guard_product_queue_write() TO PUBLIC",
                     "unrecognized_queue_guard"),
                    ("ALTER FUNCTION v6.guard_product_queue_write() SET search_path=public",
                     "unrecognized_queue_guard"),
                ):
                    with self.subTest(reason=reason), db.transaction(force_rollback=True):
                        db.execute(mutation)
                        with self.assertRaisesRegex(recovery.Refused, reason):
                            recovery.check_managed(db)
                self.assertEqual(recovery.check_managed(db), revision)

    def test_no_cross_schema_entries_in_archive(self):
        recovery.validate_toc(TOC)
        for extra in (b"13; 1259 16462 TABLE public orders owner",
                      b"17; 1259 16463 TABLE v60 siblings owner",
                      b"19; 0 0 DATABASE - production owner"):
            with self.assertRaisesRegex(recovery.Refused, "unexpected_archive"):
                recovery.validate_toc(TOC + extra)
        with self.assertRaisesRegex(recovery.Refused, "missing_schema"):
            recovery.validate_toc(b"1; 0 0 TABLE v6 sample owner")

    def test_digest_is_sensitive_to_duplicates_and_same_count_replacements(self):
        def measure(items):
            return recovery.digest_rows((h,) for h in sorted(hashlib.sha256(i).digest() for i in items))

        once = measure([b"a", b"b"])
        self.assertEqual(once["rows"], 2)
        self.assertNotEqual(measure([b"a", b"a", b"b"]), once)
        altered = measure([b"a", b"c"])
        diff = recovery.compare({"tables": {"t": once, "u": once}}, {"tables": {"t": altered}})
        self.assertEqual(diff, {"changed": ["tables"], "mismatched_tables": ["t", "u"]})

    def test_preexisting_files_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "backup.dump"
            with recovery.private_file(path) as stream:
                stream.write(b"previous")
            with self.assertRaises(FileExistsError):
                recovery.private_file(path)
            self.assertEqual(path.read_bytes(), b"previous")

    def test_client_has_no_inherited_application_secrets_or_connection_override(self):
        info = SimpleNamespace(host="/run/postgresql", user="operator", port=5432, dbname=SOURCE)
        with patch.dict(os.environ, {"PGDATABASE": "other", "PGOPTIONS": "bad", "SECRET": "sample",
                                     "RUIYI_V6_DSN": "password=sample"}, clear=True):
            with recovery.client_env({"dbname": SOURCE}, info, True) as (env, fds):
                self.assertNotIn("sample", repr(env))
                self.assertEqual(env["PGDATABASE"], SOURCE)
                self.assertEqual(env["PGOPTIONS"], "-c default_transaction_read_only=on")
                self.assertFalse(fds)

    def test_failed_connection_does_not_log_libpq_message(self):
        stderr = io.StringIO()
        with (patch.object(recovery, "drill", side_effect=RuntimeError("credential")),
              contextlib.redirect_stderr(stderr)):
            result = recovery.main(["--archive", "a", "--receipt", "b"])
        self.assertEqual(result, 1)
        self.assertNotIn("credential", stderr.getvalue())

    def test_dump_and_restore_are_scoped_and_do_not_use_cleanup_flags(self):
        db = MagicMock()
        db.info = SimpleNamespace(host="/run/postgresql", port=5432, user="operator", dbname=SOURCE)
        db.execute.return_value.fetchone.return_value = ("snapshot-id",)
        calls = []

        def invoke(program, args, **kwargs):
            calls.append((program, args, kwargs["env"]))
            if program == "pg_dump":
                kwargs["stdout"].write(b"PGDMP-content")
            elif "--list" in args:
                return TOC
            else:
                self.assertEqual(kwargs["stdin"].read(), b"PGDMP-content")

        with (tempfile.TemporaryFile() as stream, patch.object(recovery, "invoke", invoke),
              patch.object(recovery, "check_target") as target, patch.dict(os.environ, {}, clear=True)):
            recovery.backup(db, {}, stream, ("pg_dump", "pg_restore"))
            db.info.dbname = TARGET
            recovery.restore(db, {}, stream, "pg_restore")
        self.assertEqual(target.call_count, 2)
        self.assertIn("--schema=v6", calls[0][1])
        self.assertIn("--snapshot=snapshot-id", calls[0][1])
        self.assertIn("--dbname=" + SOURCE, calls[0][1])
        self.assertIn("--dbname=" + TARGET, calls[-1][1])
        self.assertIn("--single-transaction", calls[-1][1])
        self.assertNotIn("--clean", calls[-1][1])
        self.assertNotIn("--create", calls[-1][1])

    def test_mismatch_creates_failed_receipt_not_a_success(self):
        source, target = MagicMock(), MagicMock()
        for item, name in ((source, SOURCE), (target, TARGET)):
            item.__enter__.return_value = item
            item.info.dbname = name
        before = {"tables": {"t": {"rows": 1, "sha256": "old"}}}
        after = {"tables": {"t": {"rows": 1, "sha256": "new"}}}
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(recovery, "settings", side_effect=[{"dbname": SOURCE}, {"dbname": TARGET}]),
              patch.object(recovery, "connect", side_effect=[source, target]),
              patch.object(recovery, "clients", return_value=("dump", "restore")),
              patch.object(recovery, "check_target"), patch.object(recovery, "check_managed"),
              patch.object(recovery, "backup", return_value={"bytes": 10}),
              patch.object(recovery, "restore"), patch.object(recovery, "manifest", side_effect=[before, after])):
            receipt = Path(tmp) / "receipt.json"
            with self.assertRaisesRegex(recovery.Refused, "manifest_mismatch"):
                recovery.drill(Path(tmp) / "copy.dump", receipt)
            result = json.loads(receipt.read_bytes())
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["mismatched_tables"], ["t"])
            source.execute.assert_called_once_with("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
