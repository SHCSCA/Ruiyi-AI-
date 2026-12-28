"""Synthetic originals only. Reject all SQL except reads and snapshot setup."""
from collections import Counter
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from lx_contract import endpoint_contract
import v6_log_fold_archive as archive
from v6_metrics import InvalidEvidence
from v6_store import canonical, digest
from test_v6_log_fold_prefix import JOB, TASK, row
from test_v6_log_span_retry import CTX, NOW, D, SECOND, SID, PROFILE, RUN, SCOPE, prefix


CURRENT = "b3ba5720-29ec-4ecc-98af-b46ad2686584"
CTX = dict(CTX, scope_id=archive.focus.data_scope(SID), release_kind="focus", release_id=1000000130)
POLICY = archive.live.Policy(PROFILE, (1,))
STATUS = archive.TransactionStatus
COUNTS = [1105, 1100, 1068, 1060, 1039, 1064, 1283]


class Archive(TestCase):
    @classmethod
    def setUpClass(cls):
        rows = []
        for offset, count in enumerate(COUNTS):
            day = archive.FIRST + offset * D
            for i in range(count):
                hour = "01" if offset == 6 and i < 6 else "09"
                rows.append(row(len(rows), stamp=f"{day} {hour}:18:00"))
        cls.old = prefix(JOB, rows[:6000], 7719)
        # A different row order is acceptable if every old occurrence survives.
        rows[0], rows[-1] = rows[-1], rows[0]
        with patch("test_v6_log_span_retry.NOW", NOW + D):
            cls.new = prefix(JOB, rows, 7719)

    def setUp(self):
        self.db = SimpleNamespace(info=SimpleNamespace(transaction_status=STATUS.IDLE),
                                  execute=self.query, transaction=nullcontext)
        self.keys = TASK.store_id, TASK.task_key
        self.calls = [r[4] - 2*SECOND for r in self.old] + [self.old[-1][4] + SECOND] + [
            r[4] - 2*SECOND for r in self.new]
        self.pages = {RUN: list(self.old), CURRENT: list(self.new)}
        self.layout = [(run, i, offset, n, at, meta["observed"])
                       for run, group in self.pages.items()
                       for i, offset, n, _, at, meta, _, _ in group]
        self.checkpoint = (CURRENT, self.new[-1][4] + SECOND, 2, 8, 7719, 7719)
        self.queries = []
        self.scope = self.enterContext(patch.object(archive.span, "bound", return_value=SCOPE))
        self.grant = self.enterContext(patch.object(archive.live, "ad_authorized", return_value=True))
        self.current = self.enterContext(patch.object(archive.v6_context, "current", return_value=CTX))
        self.enterContext(patch.object(archive.focus, "independent", return_value=True))
        self.enterContext(patch.object(archive.live, "_now", return_value=NOW))
        for module, name in ((archive.collect, "_fetch"), (archive.live, "api_session"),
                             (archive.span, "complete"), (archive.partial, "restart")):
            self.enterContext(patch.object(module, name, side_effect=AssertionError("unexpected write or network")))
        self.collision = False

    def query(self, sql, args=()):
        self.queries.append(sql)
        def result(values):
            return SimpleNamespace(fetchall=lambda: values, fetchone=lambda: values[0] if values else None)
        if sql == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY":
            return None
        self.assertTrue(sql.lstrip().startswith("SELECT "), "Only reads are allowed")
        if sql.startswith(archive._CHECKPOINT):
            self.assertEqual(args, (*self.keys, TASK.endpoint, TASK.scope_id, TASK.report_date, TASK.slot))
            return result([self.checkpoint] if self.checkpoint else [])
        if sql == archive._LAYOUT:
            self.assertEqual(args, self.keys)
            return result(self.layout)
        if sql == archive._CALLS:
            self.assertEqual(args, self.keys)
            return result([(v, TASK.endpoint) for v in self.calls])
        if sql == archive.partial._PAGES or sql == archive.replay._PAGES:
            self.assertEqual(args[:2], self.keys)
            return iter(self.pages[args[2]])
        if "FROM v6.sys_capture_request" in sql:
            if "BETWEEN" in sql:
                self.assertEqual(args, (TASK.store_id, TASK.endpoint, TASK.task_key, TASK.slot, self.calls[6]))
                return [(v,) for v in self.calls[:7]]
            self.assertEqual(args, (*self.keys, TASK.endpoint))
            return [(v,) for v in self.calls]
        if "FROM v6.sys_batch" in sql:
            self.assertEqual(args[3:6], (archive.LAST, archive.FIRST, "campaigns"))
            return result([(self.collision,)])
        if "FROM v6.sys_contract" in sql:
            spec = endpoint_contract(1, archive.V3_VERSION)
            return [(archive.V3_VERSION, TASK.endpoint, digest(canonical(spec)), spec)]
        if "transaction_isolation" in sql:
            return result([("repeatable read",)])
        raise AssertionError("Unexpected query")

    def verify(self, *, lock=False):
        return archive.verify_archive(self.db, CTX, PROFILE, POLICY, lock=lock)

    def test_every_original_read_back_no_writes_no_timestamp_invention(self):
        proof = self.verify()
        self.assertEqual((proof.task, proof.run, proof.updated), (TASK, CURRENT, self.checkpoint[1]))
        self.assertEqual([len(p.data) for p in proof.pages], [1000] * 7 + [719])
        self.assertEqual(proof.summary, dict(rows=7719, prefix_rows=6000, ambiguous=6, publication=False,
                         days={str(archive.FIRST + i*D): n for i, n in enumerate(COUNTS)},
                         ambiguous_days={"2026-11-01": 6}))
        self.assertTrue(all(not p.extracted and p.meta["capture_state"] == "complete" for p in proof.pages))
        self.assertEqual(proof.pages[6].data[436]["operate_time"], "2026-11-01 01:18:00")
        self.assertRegex(proof.pin, "^[0-9a-f]{64}$")
        self.assertNotIn("operate_after", repr(proof))
        self.assertNotIn("FOR UPDATE", " ".join(self.queries))
        self.assertIn("REPEATABLE READ READ ONLY", self.queries[0])

    def test_witness_sensitive_to_both_runs_but_not_to_publication(self):
        self.db.info.transaction_status = STATUS.INTRANS
        old = archive.partial.Prefix(RUN, self.calls[6], 6, 6000, 7719, digest("old"), Counter({"a":6000}))
        with patch.object(archive.partial, "_read", return_value=old) as previous, \
                patch.object(archive.replay, "_wire", return_value=((), digest("fresh"))) as current, \
                patch.object(archive, "_summary", return_value={"rows":7719}):
            initial = self.verify().pin
            self.assertEqual(initial, self.verify(lock=True).pin)
            self.assertTrue(any(sql.endswith(" FOR UPDATE OF q,f NOWAIT") for sql in self.queries))
            other = dict(CTX, release_id=CTX["release_id"] + 1)
            self.current.return_value = other
            self.assertEqual(initial, archive.verify_archive(self.db, other, PROFILE, POLICY).pin)
            self.current.return_value = CTX
            previous.return_value = replace(old, signature=digest("other"))
            self.assertNotEqual(initial, self.verify().pin)
            previous.return_value = old
            current.return_value = (), digest("changed")
            self.assertNotEqual(initial, self.verify().pin)

    def test_no_loose_binding_or_concurrent_archive_ownership(self):
        with self.assertRaisesRegex(InvalidEvidence, "invalid_fold_transaction"):
            self.verify(lock=True)
        for ctx, profile, policy in ((dict(CTX, release_id=23), PROFILE, POLICY),
                                     (CTX, PROFILE, replace(POLICY, ads=(1,6))),
                                     (CTX, PROFILE, replace(POLICY, max_pages=7)),
                                     (CTX, "14", POLICY)):
            with self.assertRaisesRegex(InvalidEvidence, "invalid_history_binding"):
                archive.verify_archive(self.db, ctx, profile, policy)
        self.grant.return_value = False
        with self.assertRaisesRegex(InvalidEvidence, "ad_profile_not_authorized"):
            self.verify()
        self.grant.return_value = True
        self.collision = True
        with self.assertRaisesRegex(InvalidEvidence, "sp_log_span_already_observed"):
            self.verify()
        self.collision = False
        self.scope.return_value = (*SCOPE[:2], "99")
        with self.assertRaisesRegex(InvalidEvidence, "unapproved_lease"):
            self.verify()

    def test_wrong_attempt_fence_count_and_page_ownership(self):
        checkpoint = self.checkpoint
        for edit in [None, (*checkpoint[:2], 1, *checkpoint[3:]), (*checkpoint[:3], 7, 7000, 7719),
                     (RUN, *checkpoint[1:])]:
            self.checkpoint = edit
            with self.assertRaises(InvalidEvidence):
                self.verify()
        self.checkpoint = checkpoint
        layout = self.layout
        for edit in [layout[:13], layout + layout[:1], [*layout[:5], (CURRENT, *layout[5][1:]), *layout[6:]],
                     [*layout[:-1], (CURRENT, 8, 7718, *layout[-1][3:])]]:
            self.layout = edit
            with self.assertRaisesRegex(InvalidEvidence, "invalid_partial_chain"):
                self.verify()

    def test_exact_request_history_and_old_digest_required(self):
        calls = self.calls
        for edit in [calls[:6] + calls[7:], calls + [NOW], calls[:7] + [calls[6]] + calls[8:],
                     calls[:7] + [self.new[0][4]] + calls[8:]]:
            self.calls = edit
            with self.assertRaisesRegex(InvalidEvidence, "invalid_request_history"):
                self.verify()
        self.calls = calls
        self.pages[RUN][0] = (*self.old[0][:-1], b"0" * 32)
        with self.assertRaisesRegex(InvalidEvidence,"invalid_partial_digest"):
            self.verify()

    def test_second_run_digest_required(self):
        self.pages[CURRENT][0] = (*self.new[0][:-1], b"0" * 32)
        with patch.object(archive.partial, "_read"), patch.object(archive.fold, "eligible", return_value=True):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_compressed_digest"):
                self.verify()

    def test_occurrences_day_multiplicity_and_six_folds_are_exact(self):
        old = SimpleNamespace(updated=self.calls[6], events=Counter({"same":2}))
        pages = [SimpleNamespace(path=("data",), extracted=False, observed=NOW, data=range(len_))
                 for len_ in [1000]*7 + [719]]
        valid = [dict(JOB.scope), archive.FIRST, archive.LAST, 7719, "captured", {"blocking":[]}]
        with patch.object(archive, "inspect_batch", return_value=valid), \
                patch.object(archive.live, "_scope", return_value=digest(canonical(valid[0]))), \
                patch.object(archive.fold, "_observations") as inspect:
            seen = Counter({"same":2, "rest":7717})
            days = Counter(archive._DAILY)
            fold = Counter({archive.LAST:6})
            for observations in [(Counter({"same":1, "rest":7718}),days,fold),
                                 (seen,days + Counter({archive.FIRST:1}),fold),
                                 (seen,days,Counter({archive.LAST:5})),
                                 (seen,days,Counter({archive.FIRST:6}))]:
                inspect.return_value = observations
                with self.assertRaises(InvalidEvidence):
                    archive._summary(JOB, old, pages)
            pages[0].extracted = True
            with self.assertRaisesRegex(InvalidEvidence,"invalid_span_receipt"):
                archive._summary(JOB, old, pages)
