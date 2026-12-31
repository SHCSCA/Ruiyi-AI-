"""Offline only: synthetic daily observations, slot decisions and charge boundaries."""
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import v6_focus as focus
import w4_cache_job as job
import w4_rank_window as window
import w8_rank_backfill as backfill
from xiyou_rank_history import CheckError, daily_status, parse_daily_ranks


ASIN, SECOND = sorted(focus.CHILDREN)[:2]
WORD, OTHER = "synthetic fixture", "other fixture"
DAY = date(2027, 1, 7)
ONE = timedelta(days=1)
SLOT = datetime(2027, 1, 8, 8, tzinfo=timezone.utc)
FOUR = timedelta(hours=4)
NOON = SLOT + 3 * FOUR
NOW = NOON + timedelta(minutes=41)


def point(day, kind="or", total=55, page=2, within=7):
    return dict(rankTime=str(day) + "T16:10:00-08:00", position=kind, totalRank=total,
                page=page, pageRank=within)


def document(day, *points, cost=1):
    return dict(status=200, cost_credits=cost, data=dict(
        queryPeriod=dict(startDate=str(day), endDate=str(day)), total=1,
        list=[dict(country="US", searchTerm=WORD, ranks=list(points))]))


def parse(day, *points):
    return parse_daily_ranks([document(day, *points)], [WORD], day, NOW.isoformat())[WORD]


class Facts(TestCase):
    def test_two_controlled_dates_are_parseable_but_not_automatically_retried(self):
        d = date(2026, 12, 28)
        e = d + ONE
        for day, early, late, expected in (
                (d, [], [point(d, total=68, within=20)], (68, None, 2, 20, None, None)),
                (e, [point(e, "other")], [point(e), point(e, "sp", 5, 3, 5)], (55, 5, 2, 7, 3, 5))):
            self.assertEqual(daily_status(parse(day, *early)), "unobserved")
            obs = parse(day, *late)
            self.assertEqual(daily_status(obs), "ranked")
            self.assertEqual(backfill.columns(obs["rows"]), expected)
            self.assertEqual(obs["observed_at"], NOW.isoformat())
            self.assertFalse(window.due(day, NOON))
            self.assertFalse(window.due(day, NOON, review=True))
        # Neither historical day may compete with a current day already observed.
        self.assertIsNone(window.History(positive={e + ONE}).choose(e + ONE, NOON))

    def test_an_empty_or_unsupported_result_is_never_proof_of_absence(self):
        for entries in ([], [point(DAY, "other")], [point(DAY, total=0)],
                        [point(DAY - ONE)], [dict(point(DAY), rankTime=str(DAY)+"T13:00:00")]):
            obs = parse(DAY, *entries)
            self.assertEqual(daily_status(obs), "unobserved")
            self.assertEqual(obs["rows"], [])
        with self.assertRaises(CheckError):
            parse(DAY, dict(point(DAY), rankTime="bad"))
        self.assertEqual(daily_status(parse(DAY, point(DAY, page=None))), "ranked")

    def test_writes_keep_real_time_and_no_invented_numbers(self):
        db = Mock()
        db.transaction.side_effect = nullcontext
        job.write(db, NOW, 1, [WORD, OTHER], asin=ASIN, day=DAY, payload=document(DAY))
        job.write(db, NOW, 2, [WORD], asin=SECOND, day=DAY, failed_cost=None)
        rows = [call.args[1] for call in db.execute.call_args_list if call.args[0] == backfill.INSERT_CACHE]
        self.assertEqual([r[5] for r in rows], ["unobserved", "unobserved", "failed"])
        for row in rows:
            self.assertEqual(row[4], DAY)
            self.assertEqual(row[6:], (None, None, NOW, None, None, None, None))


class Selection(TestCase):
    def test_calendar_day_and_winter_summer_windows(self):
        for d, winter_or_summer in (
                (date(2027, 1, 7), 0), (date(2027, 7, 7), 1),
                (date(2027, 3, 13), 0), (date(2027, 11, 6), 1)):
            t = datetime.combine(d + ONE, SLOT.timetz())
            self.assertEqual(t.astimezone(window.PT).hour, winter_or_summer)
            self.assertFalse(window.due(d, t - FOUR))
            self.assertTrue(window.due(d, t))
            self.assertTrue(window.due(d, t + FOUR, review=True))
            with patch.object(window, "REVIEW_HOUR_PT", window.STABLE_CANDIDATE[1]):
                self.assertFalse(window.due(d, t + 2 * FOUR, review=True))
                self.assertTrue(window.due(d, t + 3 * FOUR, review=True))
        with patch.object(window, "FIRST_HOUR_PT", 8):
            self.assertFalse(window.due(DAY, SLOT + FOUR))
            self.assertTrue(window.due(DAY, SLOT + 2 * FOUR))
            self.assertTrue(window.due(DAY - ONE, SLOT))

    def test_attempt_limit_includes_old_negatives_failures_and_unknown_reservations(self):
        prior = {DAY - ONE, DAY - 2 * ONE}
        history = window.History(positive=prior)
        self.assertEqual(history.choose(DAY, SLOT), (DAY, True))
        history.claims.add((DAY, SLOT))
        self.assertIsNone(history.choose(DAY, NOON))  # Crash, no completion: hold for review.
        history.cache.add((DAY, SLOT))
        self.assertEqual(history.choose(DAY, SLOT + FOUR), (DAY, False))
        with patch.object(window, "REVIEW_HOUR_PT", 12):
            self.assertIsNone(history.choose(DAY, SLOT + FOUR))
        self.assertEqual(history.choose(DAY, NOON), (DAY, False))
        history.cache.add((DAY, NOON))
        self.assertIsNone(history.choose(DAY, NOON + FOUR))
        history.cache.remove((DAY, NOON))
        history.positive.add(DAY)
        self.assertIsNone(history.choose(DAY, NOON))

    def test_one_slot_one_day_even_if_existing_row_is_outside_window(self):
        for field in ("cache", "claims"):
            facts = window.History()
            getattr(facts, field).add((DAY - 3 * ONE, SLOT))
            self.assertIsNone(facts.choose(DAY, SLOT))
            self.assertEqual(facts.choose(DAY, SLOT + FOUR), (DAY, True))

    def test_oldest_gap_first_and_merge_by_child_and_report_day(self):
        old = DAY - 2 * ONE
        facts = window.History(positive={DAY})
        self.assertEqual(facts.choose(DAY, SLOT), (old, False))
        facts.positive.add(old)
        self.assertEqual(facts.choose(DAY, SLOT), (DAY - ONE, False))
        batches = {}
        window.enqueue(batches, DAY, ASIN, WORD, first=True)
        window.enqueue(batches, DAY, ASIN, OTHER, first=False)
        window.enqueue(batches, old, SECOND, WORD, first=False)
        self.assertEqual(window.ordered(batches, 1)[0], (DAY, ASIN, [WORD, OTHER]))
        self.assertEqual(window.ordered(batches, 2)[0], (old, SECOND, [WORD]))


class Ledger:
    """Read fixture, restricted to the SQL shape of the rolling planner."""
    def __init__(self):
        self.cache = []
        self.claims = []
        self.positive = []
        self.reserved = [(WORD,), (OTHER,)]

    def execute(self, sql, args=None):
        if "to_regclass" in sql:
            return Mock(fetchone=lambda: (True,))
        if "set_config" in sql:
            return
        if "xiyou_rank_backfill" in sql:
            return self.reserved
        assert args["first"] == DAY - 2 * ONE and args["last"] == DAY and args["asin"] == ASIN
        if "xiyou_keyword_rank_cache" in sql:
            return self.cache
        if "xiyou_rank_attempt" in sql:
            return self.claims
        if "xiyou_rank_trend_days" in sql:
            return self.positive
        raise AssertionError(sql)


class Planner(TestCase):
    def test_legacy_unranked_and_failed_get_one_review_never_another_trend_call(self):
        watch = {ASIN: [WORD, OTHER]}
        for state in ("unobserved", "unranked", "failed"):
            db = Ledger()
            db.cache = [(WORD, DAY, SLOT, state), (OTHER, DAY, SLOT, "ranked")]
            db.positive = [(w, DAY - i * ONE) for w in watch[ASIN] for i in (1, 2)]
            with patch.object(window, "REVIEW_HOUR_PT", 12):
                self.assertEqual(window.plan(db, watch, DAY, SLOT + FOUR), ([], {}))
            self.assertEqual(window.ordered(window.plan(db, watch, DAY, SLOT + FOUR)[1], 1),
                             [(DAY, ASIN, [WORD])])
            pending, batches = backfill.missing(db, watch, DAY, slot=NOON)
            self.assertEqual(pending, [])
            self.assertEqual(window.ordered(batches, 1), [(DAY, ASIN, [WORD])])
            db.claims = [(WORD, DAY, NOON, True)]
            self.assertEqual(window.plan(db, watch, DAY, NOON + FOUR), ([], {}))
            db.cache.append((WORD, DAY, NOON, "failed"))
            self.assertEqual(window.plan(db, watch, DAY, NOON + FOUR), ([], {}))

    def test_one_word_per_slot_and_no_late_trend_for_known_terms(self):
        db = Ledger()
        db.reserved = [(WORD,)]
        db.cache = [(WORD, DAY, SLOT, "ranked")]
        pending, jobs = window.plan(db, {ASIN: [WORD, OTHER]}, DAY, NOON)
        self.assertEqual(pending, [(ASIN, OTHER)])
        self.assertEqual(window.ordered(jobs, 10), [(DAY - 2*ONE, ASIN, [WORD])])
        db.claims.append((WORD, DAY - ONE, NOON, True))
        self.assertEqual(window.plan(db, {ASIN: [WORD]}, DAY, NOON), ([], {}))

    def test_one_indeterminate_charge_does_not_block_other_words(self):
        db = Ledger()
        db.cache = [(WORD, DAY, SLOT, "failed"), (OTHER, DAY, SLOT, "unobserved")]
        db.claims = [(WORD, DAY, SLOT, True), (OTHER, DAY, SLOT, False)]
        db.positive = [(w, DAY - i * ONE) for w in (WORD, OTHER) for i in (1, 2)]
        _, jobs = window.plan(db, {ASIN: [WORD, OTHER]}, DAY, NOON)
        self.assertEqual(window.ordered(jobs, 1), [(DAY, ASIN, [OTHER])])


class Intake(TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.db.transaction.side_effect = nullcontext
        self.source = Mock()
        self.source.ranks.side_effect = lambda a, words, day: document(day, point(day))
        self.source.bids.side_effect = lambda terms: dict(cost_credits=len(terms), data=dict(total=0, list=[]))
        self.watch = {ASIN: [WORD], SECOND: [WORD]}
        self.daily = {}
        window.enqueue(self.daily, DAY, ASIN, WORD, first=True)
        window.enqueue(self.daily, DAY - 2 * ONE, SECOND, WORD, first=False)
        self.planner = self.enterContext(patch.object(backfill, "missing", return_value=([], self.daily)))
        self.clock = self.enterContext(patch.object(job, "datetime", **{"now.return_value": NOW}))
        self.claim = self.enterContext(patch.object(job, "reserve_daily", return_value=True))
        self.write = self.enterContext(patch.object(job, "write", wraps=job.write))

    def collect(self, left):
        return job.collect(self.db, self.source, NOON, DAY, self.watch, [], left)

    def test_aged_day_and_latest_keep_independent_receipts_before_unchanged_bid(self):
        self.assertEqual(self.collect(3), "complete")
        self.assertEqual([c.args[2:] for c in self.claim.call_args_list],
                         [(0, SECOND, [WORD], DAY - 2 * ONE), (1, ASIN, [WORD], DAY)])
        self.assertEqual([c.args for c in self.source.ranks.call_args_list],
                         [(SECOND, [WORD], DAY - 2 * ONE), (ASIN, [WORD], DAY)])
        self.assertEqual([(c.args[2], c.kwargs["day"]) for c in self.write.call_args_list],
                         [(0, DAY - 2 * ONE), (1, DAY), (2, None)])
        self.source.bids.assert_called_once_with([WORD])
        self.source.trends.assert_not_called()

    def test_primary_survives_one_credit_and_competing_new_trend(self):
        self.planner.return_value = ([(SECOND, OTHER)], self.daily)
        self.assertEqual(self.collect(1), "budget_or_slot_end")
        self.source.trends.assert_not_called()
        self.source.ranks.assert_called_once_with(ASIN, [WORD], DAY)
        self.source.bids.assert_not_called()

    def test_lost_claim_does_not_charge_and_slot_rollover_halts_before_request(self):
        self.claim.return_value = False
        self.assertEqual(self.collect(1), "complete")
        self.source.ranks.assert_not_called()
        self.source.bids.assert_called_once_with([WORD])
        self.claim.return_value = True
        self.clock.now.side_effect = [NOW, NOW + FOUR]
        self.assertEqual(self.collect(3), "budget_or_slot_end")
        self.source.ranks.assert_not_called()
        self.source.bids.assert_called_once_with([WORD])

    def test_daily_overprice_and_unknown_cost_stop_the_slot(self):
        self.source.ranks.side_effect = None
        self.source.ranks.return_value = document(DAY, cost=2)
        self.assertEqual(self.collect(10), "pricing_changed")
        self.source.ranks.assert_called_once()
        self.assertEqual(self.write.call_args.kwargs["failed_cost"], 2)
        self.source.ranks.side_effect = TimeoutError()
        self.assertEqual(self.collect(10), "source_error")
        self.assertEqual(self.source.ranks.call_count, 2)
        self.assertIsNone(self.write.call_args.kwargs["failed_cost"])
        self.source.bids.assert_not_called()

    def test_busy_worker_does_not_even_open_provider(self):
        db = Mock(autocommit=True)
        with (patch.object(job.focus, "require_private_roster"), patch.object(job.focus, "independent", return_value=True),
              patch.object(job, "worker_lock", return_value=nullcontext(False)), patch.object(job, "Source") as supplier):
            self.assertEqual(job.run(db), "already_claimed")
            supplier.assert_not_called()
