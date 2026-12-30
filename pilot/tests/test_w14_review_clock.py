"""The review calendar uses Pacific execution dates and the release's own publication clock."""
from datetime import date, datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import v6_focus_calendar as calendar
from v6_data_routes import public
from v6_metrics import PT


DAY = timedelta(days=1)
FIRST = date(2026, 12, 29)
BEIJING = ZoneInfo("Asia/Shanghai")


def context(stamp):
    last = stamp.astimezone(PT).date()
    return dict(store_id="fixture", sid=1, scope_id="scope", release_id=7, manifest_sha256="proof",
                published=stamp, last=last, first=last-365*DAY,
                batches={last-i*DAY:str(i) for i in range(366)})


class ReviewClock(TestCase):
    def setUp(self):
        self.db = Mock()
        self.enterContext(patch.object(calendar, "_calendar_scope"))
        self.ledger = self.enterContext(patch.object(calendar, "_ledger", return_value=[]))

    def test_beijing_date_rollover_preserves_the_execution_day_through_both_dst_changes(self):
        for run, expected in (
            (FIRST, "2026-12-29T15:00:00-08:00"),
            (date(2026, 12, 31), "2026-12-31T15:00:00-08:00"),
            (date(2027, 3, 13), "2027-03-13T15:00:00-08:00"),
            (date(2027, 3, 14), "2027-03-14T16:00:00-07:00"),
            (date(2027, 11, 6), "2027-11-06T16:00:00-07:00"),
            (date(2027, 11, 7), "2027-11-07T15:00:00-08:00"),
        ):
            with self.subTest(run=run):
                planned = calendar.planned_at(run)
                self.assertEqual(public(planned), expected)
                self.assertEqual(planned.date(), run)
                self.assertEqual(planned.astimezone(BEIJING).isoformat(), f"{run+DAY}T07:00:00+08:00")

    def test_release_before_and_at_due_time_in_both_calendar_views(self):
        for instant, age, past_due in (
            ("2026-12-28T18:35:00-08:00", 3, "pending"),
            ("2026-12-29T15:00:00-08:00", 1, "no_revision"),
            ("2027-03-14T16:00:00-07:00", 1, "no_revision"),
            ("2027-11-07T15:00:00-08:00", 1, "no_revision"),
        ):
            at = datetime.fromisoformat(instant).astimezone(timezone.utc)
            for delta, expected in ((-1, "scheduled"), (0, past_due), (1, past_due)):
                with self.subTest(instant=instant, delta=delta):
                    ctx = context(at + timedelta(seconds=delta))
                    by_run = calendar.read(self.db, ctx)
                    by_day = calendar.read_business(self.db, ctx, ctx["last"] - age*DAY)
                    item = next(r for r in by_day["items"] if r["checkpoint"] == age)
                    self.assertEqual(item["planned_at"], at)
                    self.assertEqual(item["run_day"], by_run["run_day"])
                    self.assertEqual(item["status"], expected)
                    self.assertEqual({r["status"] for r in by_run["items"]}, {expected})
                    self.assertIsNone(item["checked_at"])
                    self.assertIsNone(item["net"])

    def test_one_business_date_can_span_both_schedules(self):
        ctx = context(datetime(2026, 12, 29, 16, tzinfo=PT))
        day = date(2026, 12, 25)
        rows = calendar.read_business(self.db, ctx, day)["items"]
        items = {r["checkpoint"]:r for r in rows}
        self.assertEqual(public(items[3]["planned_at"]), "2026-12-28T18:35:00-08:00")
        self.assertEqual(public(items[4]["planned_at"]), "2026-12-29T15:00:00-08:00")
        self.assertEqual([items[k]["status"] for k in (3, 4, 5)], ["no_record", "no_revision", "scheduled"])
        self.assertNotIn(15, items)

    def test_published_receipt_keeps_its_actual_time(self):
        checked = datetime(2026, 12, 29, 19, 12, tzinfo=PT)
        ctx = context(checked + timedelta(minutes=1))
        day = FIRST - DAY
        self.ledger.return_value = [(FIRST, 1, day)]
        evidence = dict(checkpoint=1, day=day, checked_at=checked, status="revised")
        with patch.object(calendar, "_checked_item", return_value=evidence):
            by_run = calendar.read(self.db, ctx)["items"][0]
            by_day = calendar.read_business(self.db, ctx, day)["items"][0]
        self.assertEqual(by_run["checked_at"], checked)
        self.assertEqual(by_day["checked_at"], checked)
        self.assertEqual(public(by_day["planned_at"]), "2026-12-29T15:00:00-08:00")
        self.assertEqual(by_day["status"], "revised")
        self.assertNotIn("planned_at", by_run)
