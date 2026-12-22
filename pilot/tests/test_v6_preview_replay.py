"""Synthetic native receipts only. No live clients, DSN or persisted business data."""
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import v6_preview_replay as replay
import v6_release as releases
from v6_metrics import ADDITIVE, InvalidEvidence, PERFORMANCE, PT
from v6_store import CONTRACT, canonical, digest


DAY = timedelta(days=1)
TODAY = date(2026, 12, 14)
PREV = TODAY - DAY
NOW = datetime(2026, 12, 14, 8, 30, tzinfo=timezone.utc)  # 00:30 Pacific
STORE, SID = "fixture", 17
SCOPE = releases.product_scope(SID)


def context(through, live=False, release=12):
    last = through + int(live) * DAY
    batches = {last-i*DAY: f"prior-{i}" for i in range(10)}
    return dict(store_id=STORE, sid=SID, scope_id=SCOPE, stage="preview",
                release_id=release, published=NOW, closed_through=through,
                last=last, intraday=live, batches=batches)


def receipt(day, *minutes):
    """One distinct child per page. PostgreSQL returns UTC, capture identity uses PT."""
    rows, identity = [], []
    for offset, minutes_ago in enumerate(minutes):
        stamp = NOW - timedelta(minutes=minutes_ago)
        request = dict(sid=str(SID), currency_code="USD", summary_field="asin",
                       stat_scope="ALL", is_recently_enum=False, offset=offset, length=1,
                       start_date=str(day), end_date=str(day))
        item = dict.fromkeys(ADDITIVE, 0) | dict(
            asins=[dict(sid=SID, asin=f"C{offset}")], sids=[SID], currency_code="USD",
            parent_asins=[dict(sid=SID, parent_asin="P")], spend="2.015", ads_sp_cost="2.015",
            acos=1, tacos=1, roas=0)
        raw = canonical(dict(code=0, data=dict(total=len(minutes), list=[item]))).encode()
        zipped = gzip.compress(raw, mtime=0)
        rows.append([offset+1, request, stamp, 1, len(minutes), digest(raw), zipped,
                     hashlib.sha256(zipped).digest()])
        identity.append([request, stamp.astimezone(PT).isoformat(), digest(raw), len(minutes), None])
    bid = digest(canonical([STORE, PERFORMANCE, SCOPE, CONTRACT, identity]))
    return bid, ([max(row[2] for row in rows), len(rows), len(rows), CONTRACT], rows)


class Rows(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


class Preview:
    """Return only the synthetic receipts addressed by the caller."""
    def __init__(self, name, ctx):
        self.info = SimpleNamespace(dbname=name)
        self.ctx, self.clock = ctx, NOW
        self.data, self.controls = {}, {}
        self.sql, self.tx = [], []
        self.locked, self.verified, self.row_errors = True, False, 0

    def add(self, day, *minutes):
        bid, data = receipt(day, *minutes)
        self.data[bid] = data
        self.ctx["batches"][day] = bid
        return bid

    def close(self, day, a=(22, 20), b=(15, 13)):
        first, second = self.add(day, *a), self.add(day, *b)
        self.controls[day] = (first, second, "matched", NOW-timedelta(minutes=10))
        return first, second

    @contextmanager
    def transaction(self):
        try:
            yield
        except Exception:
            self.tx.append("rollback")
            raise
        else:
            self.tx.append("commit")

    def execute(self, sql, args=()):
        sql = " ".join(sql.split())
        self.sql.append((sql, args))
        if sql.startswith(("SET TRANSACTION", "SELECT pg_advisory_xact_lock")):
            return Rows()
        if sql.startswith(("SELECT transaction_timestamp()", "SELECT clock_timestamp()")):
            return Rows([(self.clock,)])
        if "pg_try_advisory_xact_lock" in sql:
            return Rows([(self.locked,)])
        if "v6.sys_release_proof" in sql:
            return Rows([(self.verified,)])
        if "v6.sys_reconciliation" in sql:
            return Rows([self.controls[args[2]]]) if args[2] in self.controls else Rows()
        if "v6.sys_batch" in sql:
            meta, _ = self.data[args[0]]
            return Rows([meta[:1] if sql.startswith("SELECT received_at FROM") else meta])
        if "v6.ods_response" in sql:
            rows = self.data[args[0]][1]
            if "observed_at" in sql:
                return Rows(rows)
            return Rows((r[0], r[1], r[5], r[6], r[3]) for r in rows)
        if "v6.ods_record" in sql:
            return Rows([(1, self.row_errors)])
        raise AssertionError(sql)


class PreviewReplay(unittest.TestCase):
    def setUp(self):
        self.src = Preview("observer_test", context(PREV, release=4))
        self.dst = Preview("history_test", context(PREV-DAY, live=True))
        self.first, self.second = self.src.close(PREV)
        self.current = self.enterContext(patch.object(replay, "current", side_effect=lambda db: db.ctx))
        self.ingest = self.enterContext(patch.object(replay, "ingest", side_effect=self.copy))
        self.compare = self.enterContext(patch.object(replay, "compare_repeated_day",
                                                       return_value={"outcome": "matched"}))

    def copy(self, db, store, sid, pages):
        self.assertEqual((db, store, sid), (self.dst, STORE, SID))
        identity = [[p.meta["request"], p.observed.isoformat(), digest(p.body), p.meta["total"], None]
                    for p in pages]
        return dict(batch=digest(canonical([store, PERFORMANCE, SCOPE, CONTRACT, identity])),
                    state="checked")

    def advance(self):
        return replay.advance(self.src, self.dst, expected_release=12)

    def test_preview_only_matching_inputs_and_calendar(self):
        for update, reason in [
            ({"stage": "verified"}, "incompatible_previews"),
            ({"store_id": "elsewhere"}, "incompatible_previews"),
            ({"sid": SID+1}, "incompatible_previews"),
            ({"scope_id": "other"}, "incompatible_previews"),
            ({"last": TODAY+DAY}, "preview_clock_mismatch"),
            ({"closed_through": PREV-DAY}, "calendar_out_of_range"),
            ({"closed_through": None}, "calendar_out_of_range"),
            ({"batches": {}}, "observer_date_gap"),
        ]:
            with self.subTest(update=update), self.assertRaisesRegex(InvalidEvidence, reason):
                replay._selected(self.src.ctx | update, self.dst.ctx, NOW)
        self.src.info.dbname = self.dst.info.dbname
        with self.assertRaisesRegex(InvalidEvidence, "same_preview"):
            self.advance()
        self.current.assert_not_called()

    def test_pacific_midnight_and_bounded_ordered_catchup(self):
        src = context(PREV, live=True)
        dst = context(PREV-7*DAY)
        self.assertEqual(replay._selected(src, dst, NOW),
                         [(PREV-i*DAY, True) for i in reversed(range(7))]+[(TODAY, False)])
        with self.assertRaisesRegex(InvalidEvidence, "explicit_larger_replay_required"):
            replay._selected(src, context(PREV-8*DAY), NOW)
        with self.assertRaisesRegex(InvalidEvidence, "preview_clock_mismatch"):
            replay._selected(src, dst, NOW-timedelta(minutes=31))
        self.assertEqual(replay._selected(src, dst, NOW-timedelta(minutes=30))[-1], (TODAY, False))
        # Yesterday's intraday must never be appended as today's live receipt.
        self.assertEqual(replay._selected(context(PREV-DAY, True), dst, NOW)[-1], (PREV-DAY, True))

    def test_wait_or_no_change_does_not_write(self):
        for src in (context(PREV), context(PREV-DAY), context(PREV-DAY, True)):
            self.assertIsNone(replay._selected(src, context(PREV), NOW))
        self.src.ctx = context(PREV-DAY, True)
        self.assertEqual(self.advance()["status"], "waiting_for_observer")
        self.src.ctx = context(PREV, True)
        self.src.add(TODAY, 5)
        self.dst.ctx = self.src.ctx | dict(release_id=12)
        self.assertEqual(self.advance()["status"], "unchanged")
        self.assertEqual(self.dst.sql, [])
        self.ingest.assert_not_called()

    def test_close_alone_replaces_prior_intraday_using_exact_two_receipts(self):
        updates = {PREV: self.second}
        with patch.object(replay, "append", return_value=dict(
                release_id=13, batches=self.dst.ctx["batches"] | updates)) as publish:
            result = self.advance()
        self.assertEqual(result, dict(status="replayed", source_release=4, release=13,
                                     closed=True, observed=None))
        self.assertIn("REPEATABLE READ, READ ONLY", self.src.sql[0][0])
        self.assertTrue(all(q.startswith(("SELECT", "WITH", "SET TRANSACTION")) for q, _ in self.src.sql))
        self.assertEqual(self.ingest.call_count, 2)
        self.compare.assert_called_once_with(self.dst, STORE, self.second, self.first)
        publish.assert_called_once_with(self.dst, STORE, SCOPE, updates, stage="preview")
        self.assertEqual(self.dst.tx, ["commit"])

    def test_catch_up_two_closed_days_then_today_in_one_publication(self):
        self.dst.ctx = context(PREV-2*DAY, True)
        self.src.ctx.update(intraday=True, last=TODAY)
        _, old = self.src.close(PREV-DAY)
        live = self.src.add(TODAY, 6, 5)
        expected = {PREV-DAY: old, PREV: self.second, TODAY: live}
        with patch.object(replay, "append", return_value=dict(
                release_id=25, batches=self.dst.ctx["batches"] | expected)) as publish:
            result = self.advance()
        self.assertEqual(list(publish.call_args.args[3].items()), list(expected.items()))
        self.assertEqual(result["observed"], "2026-12-14T00:25:00-08:00")
        self.assertEqual((self.ingest.call_count, self.compare.call_count, publish.call_count), (5, 2, 1))

    def test_every_page_must_be_after_close_and_observations_disjoint(self):
        for a, b in [((31, 29), (15, 13)), ((25, 23), (31, 15)),
                     ((25, 20), (22, 15)), ((25, 20), (20, 15))]:
            with self.subTest(a=a, b=b), self.assertRaisesRegex(InvalidEvidence, "unproven_independent_close"):
                self.src.close(PREV, a, b)
                self.advance()
        self.src.ctx = context(PREV, True)
        self.src.add(TODAY, 31, 20)
        self.dst.ctx = context(PREV)
        with self.assertRaisesRegex(InvalidEvidence, "unexpected_live_capture"):
            self.advance()
        self.ingest.assert_not_called()

    def test_missing_contradicted_or_identical_control_is_rejected_before_copy(self):
        original = self.src.controls.pop(PREV)
        with self.assertRaisesRegex(InvalidEvidence, "unproven_observer_close"):
            self.advance()
        for left, verdict in [(self.first, "different"), (None, "matched"), (self.second, "matched")]:
            self.src.controls[PREV] = (left, self.second, verdict, original[3])
            with self.subTest(left=left, verdict=verdict), self.assertRaisesRegex(
                    InvalidEvidence, "unproven_observer_close"):
                self.advance()
        sql, args = next((q, a) for q, a in self.src.sql if "v6.sys_reconciliation" in q)
        self.assertIn("ORDER BY checked_at DESC,check_id DESC LIMIT 1", sql)
        self.assertNotIn("outcome='matched'", sql)
        self.assertEqual(args, (STORE, SCOPE, PREV, PREV, self.second, NOW))
        self.ingest.assert_not_called()

    def test_damaged_pages_wrong_scope_old_contract_and_changed_batch_identity(self):
        for index, value, reason in [
            (7, b"x"*32, "preview_page_mismatch"),
            (5, "0"*64, "body_digest_mismatch"),
            (0, 3, "preview_page_mismatch"),
            (4, 3, "preview_page_mismatch"),
            (2, NOW-timedelta(minutes=23), "preview_identity_mismatch"),
        ]:
            with self.subTest(field=index), self.assertRaisesRegex(InvalidEvidence, reason):
                self.src.data[self.first] = receipt(PREV, 22, 20)[1]
                self.src.data[self.first][1][0][index] = value
                self.advance()
        self.src.data[self.first] = receipt(PREV, 22, 20)[1]
        self.src.data[self.first][0][3] = "retired-version"
        with self.assertRaisesRegex(InvalidEvidence, "incomplete_preview_receipt"):
            self.advance()
        self.src.data[self.first] = receipt(PREV-DAY, 22, 20)[1]
        with self.assertRaisesRegex(InvalidEvidence, "preview_scope_mismatch"):
            self.advance()
        self.src.row_errors = 1
        with self.assertRaisesRegex(InvalidEvidence, "row_readback_mismatch"):
            self.advance()
        self.ingest.assert_not_called()

    def test_recheck_destination_version_lane_lock_and_midnight_before_copy(self):
        with self.assertRaisesRegex(InvalidEvidence, "preview_head_changed"):
            replay.advance(self.src, self.dst, expected_release=11)
        self.assertFalse(self.src.sql)
        for attr, value, reason in [("locked", False, "preview_head_changed"),
                                    ("verified", True, "mixed_stages"),
                                    ("clock", NOW+DAY, "preview_clock_mismatch")]:
            with self.subTest(attr=attr), patch.object(self.dst, attr, value), self.assertRaisesRegex(
                    InvalidEvidence, reason):
                self.advance()
        self.current.side_effect = [self.dst.ctx, self.src.ctx, self.dst.ctx | {"release_id": 13}]
        with self.assertRaisesRegex(InvalidEvidence, "preview_head_changed"):
            self.advance()
        self.ingest.assert_not_called()
        self.assertEqual(self.dst.tx, ["rollback"]*4)

    def test_observer_head_clock_must_match_pt_day_and_not_be_in_the_future(self):
        for live, minutes in ((True, -1), (True, 31), (False, 31)):
            self.src.ctx = context(PREV, live)
            self.src.add(self.src.ctx["last"], minutes)
            with self.subTest(live=live, minutes=minutes), self.assertRaisesRegex(
                    InvalidEvidence, "invalid_observer_clock"):
                self.advance()
        self.ingest.assert_not_called()
        self.assertFalse(self.dst.sql)

    def test_older_or_tied_live_observation_cannot_replace_a_newer_destination(self):
        # Keep the real append stale-batch guard. Only its database lookups are simulated.
        self.src.ctx = context(PREV, True)
        self.dst.ctx = context(PREV, True)
        for minutes in (5, 10):
            bid = self.src.add(TODAY, minutes)
            stamps = [self.src.data[bid][0][0], NOW-timedelta(minutes=5)]
            checked = [{TODAY: (stamp, "response", 1, 1)} for stamp in stamps]
            with self.subTest(minutes=minutes), patch.object(releases, "head", return_value=self.dst.ctx), \
                    patch.object(releases, "checked", side_effect=checked), self.assertRaisesRegex(
                        InvalidEvidence, "stale_batch"):
                self.advance()
            self.assertEqual(self.dst.tx[-1], "rollback")
        self.compare.assert_not_called()

    def test_copy_local_disagreement_and_wrong_manifest_all_abort_the_transaction(self):
        with patch.object(replay, "append", return_value=dict(release_id=13, batches={})) as publish:
            self.ingest.side_effect = lambda *_: dict(batch="wrong", state="checked")
            with self.assertRaisesRegex(InvalidEvidence, "invalid_preview_copy"):
                self.advance()
            self.ingest.side_effect = self.copy
            self.compare.return_value = dict(outcome="different")
            with self.assertRaisesRegex(InvalidEvidence, "close_replay_mismatch"):
                self.advance()
            publish.assert_not_called()
            self.compare.return_value = dict(outcome="matched")
            with self.assertRaisesRegex(InvalidEvidence, "preview_readback_failed"):
                self.advance()
        self.assertEqual(self.dst.tx, ["rollback"]*3)
