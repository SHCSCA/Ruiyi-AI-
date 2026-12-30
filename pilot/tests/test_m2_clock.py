"""Deterministic business clock boundaries. No clock patch, database, or delivery transport."""
from datetime import date, datetime, time, timedelta
from unittest import TestCase

from m2_common import BJ, PT, UTC, active, at, day, live, quiet, quiet_until
from m2_queue import MORNING, fresh, p0_valid, spare


SECOND = timedelta(seconds=1)
DATE = date(2026, 12, 31)
NEXT = date(2027, 1, 1)
NIGHT = ("22:00", "08:00")


class BeijingClock(TestCase):
    def test_quota_follows_beijing_midnight_not_utc_or_pacific(self):
        midnight = datetime(2026, 12, 31, 16, tzinfo=UTC)
        self.assertEqual(at(NEXT, "00:00"), midnight)
        for tz in (UTC, PT, BJ):
            with self.subTest(tz=tz):
                self.assertEqual(day((midnight-SECOND).astimezone(tz)), DATE)
                self.assertEqual(day(midnight.astimezone(tz)), NEXT)
        self.assertEqual(day(datetime(2027, 1, 1, tzinfo=PT)), NEXT)
        self.assertEqual(day(datetime(2027, 1, 1, tzinfo=UTC)), NEXT)

    def test_channel_quiet_is_start_inclusive_end_exclusive(self):
        start = at(DATE, "22:00")
        stop = at(NEXT, "08:00")
        for instant, expected in (
            (start-SECOND, start-SECOND), (start, stop), (start+SECOND, stop),
            (at(NEXT, "00:00"), stop), (stop-SECOND, stop), (stop, stop), (stop+SECOND, stop+SECOND),
        ):
            with self.subTest(instant=instant):
                self.assertEqual(quiet_until(instant.astimezone(UTC), [NIGHT]), expected)

    def test_personal_and_channel_union_walks_chained_overlaps(self):
        channel = dict(quiet_start=time(22), quiet_end=time(8))
        personal = [("08:30", "09:15"), ("07:30", "08:30"), ("21:00", "23:00")]
        begin = at(DATE, "21:00")
        due = at(NEXT, "09:15")
        for ranges in (personal, list(reversed(personal))):
            self.assertEqual(quiet(channel, {"quiet": ranges}, begin), due)
            self.assertEqual(quiet(channel, {"quiet": ranges}, at(NEXT, "08:00")), due)
            self.assertEqual(quiet(channel, {"quiet": ranges}, begin-SECOND), begin-SECOND)
            self.assertEqual(quiet(channel, {"quiet": ranges}, due), due)

    def test_disjoint_windows_preserve_open_minutes(self):
        ranges = [NIGHT, ("08:01", "09:00")]
        self.assertEqual(quiet_until(at(NEXT, "07:59"), ranges), at(NEXT, "08:00"))
        self.assertEqual(quiet_until(at(NEXT, "08:00"), ranges), at(NEXT, "08:00"))
        self.assertEqual(quiet_until(at(NEXT, "08:01"), ranges), at(NEXT, "09:00"))

    def test_full_day_silence_is_bounded_and_fails_closed(self):
        now = at(DATE, "23:00")
        for ranges in ([NIGHT, ("08:00", "22:00")], [("07:00", "07:00")]):
            self.assertEqual(quiet_until(now, ranges), now+timedelta(days=1))

    def test_heartbeat_and_mode_intersection(self):
        t = at(NEXT, "08:30")
        ch = dict(host_ready=True, host_mode="SELF", mode="SELF", heartbeat=t, capacity_state=0)
        self.assertTrue(active(ch, t+180*SECOND))
        self.assertFalse(live(ch, t+181*SECOND))
        self.assertFalse(live(ch, t-6*SECOND))
        self.assertFalse(active(dict(ch, mode="GROUP"), t))
        self.assertFalse(active(dict(ch, host_mode="OFF"), t))
        self.assertFalse(live(dict(ch, capacity_state=2), t))
        self.assertFalse(live(dict(ch, host_ready=False), t))


class MorningClock(TestCase):
    def setUp(self):
        self.start = at(NEXT, MORNING)
        self.channel = dict(brief_enabled=True, daily_limit=10, enabled_at=self.start-SECOND)

    def test_brief_time_and_daily_reservation(self):
        self.assertEqual(self.start.astimezone(UTC), datetime(2027, 1, 1, 0, 30, tzinfo=UTC))
        for kind in ("p0", "digest", "test"):
            for state in (None, {"status":"waiting"}, {"status":"queued"}):
                with self.subTest(kind=kind, state=state):
                    self.assertEqual(spare(self.start, self.channel, state, kind), 9)
                    self.assertEqual(spare(at(NEXT, "10:00"), self.channel, state, kind), 9)
                    self.assertEqual(spare(at(NEXT, "10:00")+SECOND, self.channel, state, kind), 10)
        self.assertEqual(spare(self.start, self.channel, None, "brief"), 10)
        self.assertEqual(spare(self.start, dict(self.channel, daily_limit=1), None, "test"), 0)

    def test_no_early_brief_on_late_enable_or_settled_booking(self):
        for ch in (dict(self.channel, brief_enabled=False), dict(self.channel, enabled_at=self.start),
                   dict(self.channel, enabled_at=self.start+SECOND)):
            self.assertEqual(spare(self.start+SECOND, ch, None, "p0"), 10)
        for result in ("accepted", "unknown", "cancelled", "suppressed"):
            self.assertEqual(spare(self.start, self.channel, {"status":result}, "p0"), 10)
        # Today's late opt-in becomes eligible at the following Beijing midnight.
        late = dict(self.channel, enabled_at=self.start+SECOND)
        self.assertEqual(spare(at(date(2027, 1, 2), "00:00"), late, None, "test"), 9)

    def test_latest_evaluated_closed_day_and_check_time_required(self):
        evidence = dict(last="2026-12-31", closed="2026-12-30", evaluated="2026-12-30",
                        checked=at(NEXT, "07:15").astimezone(UTC).isoformat())
        self.assertTrue(fresh(evidence, self.start))
        for changes in (
            dict(last="2027-01-01"), dict(closed="2026-12-31", evaluated="2026-12-31"),
            dict(evaluated="2026-12-29"), dict(evaluated=None), dict(checked=None),
            dict(checked=(at(NEXT, "07:15")-SECOND).isoformat()),
            dict(checked=(self.start+6*SECOND).isoformat()),
        ):
            with self.subTest(changes=changes):
                self.assertFalse(fresh(dict(evidence, **changes), self.start))
        self.assertTrue(fresh(dict(evidence, checked=(self.start+5*SECOND).isoformat()), self.start))

    def test_morning_after_short_and_long_pacific_days(self):
        for beijing, last, closed in (
            (date(2026, 3, 10), "2026-03-09", "2026-03-08"),
            (date(2026, 11, 3), "2026-11-02", "2026-11-01"),
        ):
            t = at(beijing, MORNING).astimezone(UTC)
            proof = dict(last=last, closed=closed, evaluated=closed, checked=t.isoformat())
            self.assertTrue(fresh(proof, t))
            self.assertFalse(fresh(dict(proof, evaluated=last), t))


class PacificClock(TestCase):
    def test_only_intraday_business_dates_expire_at_pacific_midnight(self):
        for d, first, next_day, hours in (
            (date(2026, 3, 8), datetime(2026, 3, 8, 8, tzinfo=UTC),
             datetime(2026, 3, 9, 7, tzinfo=UTC), 23),
            (date(2026, 11, 1), datetime(2026, 11, 1, 7, tzinfo=UTC),
             datetime(2026, 11, 2, 8, tzinfo=UTC), 25),
        ):
            self.assertEqual(next_day-first, timedelta(hours=hours))
            self.assertEqual(first.astimezone(PT).date(), d)
            for rule in ("spend", "zero"):
                fact = dict(rule=rule, day=str(d))
                with self.subTest(day=d, rule=rule):
                    self.assertFalse(p0_valid(fact, first-SECOND))
                    self.assertTrue(p0_valid(fact, first))
                    self.assertTrue(p0_valid(fact, next_day-SECOND))
                    self.assertFalse(p0_valid(fact, next_day))
                    self.assertTrue(p0_valid(dict(fact, day=d+timedelta(days=1)), next_day))
            self.assertTrue(p0_valid(dict(rule="pause", day=d), next_day))

    def test_repeated_pacific_hour_does_not_reset_daily_quota(self):
        start = datetime(2026, 11, 1, 8, 30, tzinfo=UTC)
        repeats = [(start+timedelta(hours=h)).astimezone(PT) for h in (0,1)]
        self.assertEqual([t.fold for t in repeats], [0,1])
        self.assertEqual([t.hour for t in repeats], [1,1])
        self.assertEqual({day(t) for t in repeats}, {date(2026, 11, 1)})
        for moment in repeats:
            self.assertTrue(p0_valid(dict(rule="zero", day="2026-11-01"), moment))

    def test_beijing_midnight_does_not_cancel_pacific_same_day(self):
        midnight = at(NEXT, "00:00")
        fact = dict(rule="spend", day=DATE)
        self.assertTrue(p0_valid(fact, midnight-SECOND))
        self.assertTrue(p0_valid(fact, midnight))
        self.assertTrue(p0_valid(fact, at(NEXT, "15:59:59")))
        self.assertFalse(p0_valid(fact, at(NEXT, "16:00")))
