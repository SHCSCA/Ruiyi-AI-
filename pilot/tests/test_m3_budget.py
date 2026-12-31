"""W19 local two-sample replay, negative authorization and interval tests. No DB or vendor calls."""
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import HTTPException
from starlette.datastructures import QueryParams

from m1_db import READ
from m1_policy import route
from m1_read import listing
from m1_rule import DAY, PT, UTC
from m3_budget_evidence import attach, explain, ranking, schedule_note, scores

START = datetime(2026, 12, 30, 17, 6, 28, tzinfo=PT)
END = START + timedelta(hours=1, seconds=1)
D = START.date()


def reading(a, b, c, d):
    return START, Decimal(a), Decimal(b), END, Decimal(c), Decimal(d)


class BudgetProof(TestCase):
    def test_w19_observations_before_the_third_hour(self):
        # Dec 30, 17:06:28 -> 18:06:29 PT. These identifiers are one-way aliases.
        cases = [
            ("CC3C8ED", "5.66", "5", "5.66", "2", "budget_drop", "0.00", "283.0%"),
            ("C28B988", "9.30", "10", "11.16", "10", "spend_rising", "1.86", "111.6%"),
            ("CFACFE6", "9.30", "10", "10.85", "10", "spend_rising", "1.55", "108.5%"),
            ("C692CED", "10.94", "10", "10.94", "10", "spend_flat", "0.00", "109.4%"),
            ("C4B6DCE", "11.29", "10", "11.29", "10", "spend_flat", "0.00", "112.9%"),
            ("CA35E1E", "17.29", "15", "17.29", "15", "spend_flat", "0.00", "115.3%"),
        ]
        for key, a, b, c, d, cause, delta, pct in cases:
            with self.subTest(key=key):
                result = explain(reading(a, b, c, d))
                self.assertEqual((result["cause_type"], result["spend_delta"], result["curr"]["ratio"]),
                                 (cause, delta, pct))
                self.assertEqual(result["prev"]["at"], "2026-12-30T17:06:28-08:00")
                self.assertEqual(result["curr"]["at"], "2026-12-30T18:06:29-08:00")
                self.assertEqual(result["window_label"], "近 1 小时")
                if key == "CC3C8ED":
                    self.assertEqual(result["prev"]["ratio"], "113.2%")
                    self.assertEqual(result["budget_delta"], "-3.00")
                    self.assertIn("花费未增加", result["verdict_title"])
                    self.assertIn("$5.00", result["verdict_body"])
                    self.assertNotIn("加速", str(result))

    def test_independent_amounts_and_exact_subcent_difference(self):
        result = explain(reading("1.000000001", "2", "1.000000002", "2.01"))
        self.assertEqual(result["spend_delta"], "0.000000001")
        self.assertEqual(result["budget_delta"], "0.01")
        self.assertEqual(result["cause_type"], "spend_rising")
        self.assertIn("+$0.000000001", result["verdict_title"])
        self.assertEqual(explain(reading("1", "5", "1.5", "2"))["cause_type"], "both")
        self.assertEqual(explain(reading("1", "5", ".96", "2"))["cause_type"], "budget_drop")

    def test_uncovered_or_corrected_amount_is_not_called_flat(self):
        for pair in [reading("2", "2", "1", "2"), reading("2", "2", "2", "3")]:
            self.assertEqual(explain(pair)["cause_type"], "incomplete")
            self.assertNotIn("停止增长", str(explain(pair)))

    def test_missing_unusable_or_same_observation(self):
        for pair in [None, (), (START, 5, 2), (START, 5, 2, START, 6, 2),
                     (END, 5, 2, START, 6, 2), (START, 5, 2, END + DAY, 6, 2),
                     (START, 5, 2, END.replace(tzinfo=None), 6, 2),
                     (START, 5, None, END, 6, 2), (START, 5, 2, END, 6, 0),
                     (START, 5, 2, END, -1, 2), (START, 5, 2, END, "NaN", 2)]:
            result = explain(pair)
            self.assertEqual(result["cause_type"], "incomplete")
            self.assertIsNone(result["spend_delta"])
            self.assertIsNone(result["curr"])

    def test_actual_gap_label_even_when_pt_clock_repeats(self):
        result = explain((START, 1, 2, END + timedelta(hours=1), 1, 2))
        self.assertEqual(result["window_label"], "两次观测间")
        self.assertNotIn("近 1 小时", result["verdict_title"])
        first = datetime(2026, 11, 1, 8, 30, tzinfo=UTC)
        result = explain((first, 1, 2, first + timedelta(hours=1), 2, 2))
        self.assertEqual(result["window_label"], "近 1 小时")
        self.assertTrue(result["prev"]["at"].endswith("-07:00"))
        self.assertTrue(result["curr"]["at"].endswith("-08:00"))


def actor(authorized=True):
    access = SimpleNamespace(parents={"A"}, scope_version=123, allows=lambda p: authorized and p == "ads:read")
    return SimpleNamespace(db=Mock(), ctx={}, caps={READ}, access=access, now=END)


def item(parents=("A",)):
    return dict(public_id="b" * 32, day=str(D), category="budget", rule="spend", parents=list(parents),
                scene=dict(ad_type="SP", campaign_id="711"))


class ScopeAndFilter(TestCase):
    def test_denied_or_mixed_campaign_never_read(self):
        for session, record in [(actor(False), item()), (actor(), item(("A", "B")))]:
            attach(session, [record])
            session.db.execute.assert_not_called()
            data = record["budget_evidence"]
            self.assertTrue(data["changes_restricted"])
            self.assertNotIn("mid_changes", data)
            self.assertNotIn("schedule_note", data)
            self.assertIsNone(data["prev"])

    def test_disabled_alert_capability_cannot_count_or_read(self):
        session = actor()
        session.caps.clear()
        counts = dict(pending=6)
        self.assertEqual(scores(session, "", [], counts), ([], [], []))
        self.assertEqual(counts["budget_rising"], 0)
        self.assertEqual(counts["budget_pending"], 0)
        session.db.execute.assert_not_called()

    def test_absent_proof_does_not_fabricate_observations_or_expose_internal_ids(self):
        session, record = actor(), item()
        session.db.execute.return_value = []
        with patch("m3_action_verify.budget_changes", return_value={}) as changes:
            attach(session, [record])
        self.assertEqual(record["budget_evidence"]["cause_type"], "incomplete")
        self.assertTrue(record["budget_evidence"]["changes_restricted"])
        self.assertEqual(changes.call_args.args[-1][record["public_id"]][-2:], (None, None))

    def test_same_incident_bound_to_both_sources_and_permitted_history(self):
        session, record = actor(), item()
        pid = record["public_id"]
        session.db.execute.side_effect = [[(pid, *reading(5, 8, 5, 6))], []]
        logs = [dict(in_gap=True, action="改预算", before="$8.00", after="$6.00")]
        result = {pid: dict(mid_changes=logs, scheduled=True)}
        with patch("m3_action_verify.budget_changes", return_value=result) as calls:
            attach(session, [record])
        observed = calls.call_args.args[-1][pid]
        self.assertEqual(observed, ("711", D, ["A"], START, END))
        self.assertEqual(session.db.execute.call_args_list[0].args[-1], ([pid], 123))
        self.assertEqual(record["budget_evidence"]["mid_changes"], logs)
        self.assertFalse(record["budget_evidence"]["changes_restricted"])
        self.assertIn("无法预判", record["budget_evidence"]["schedule_note"])

    def test_sort_and_rising_whitelist(self):
        path = "/api/v2/alerts/incidents"
        self.assertTrue(route("GET", path, QueryParams("sort=priority&rising_only=1")))
        for raw in ("sort=severity&sort=priority", "rising_only=0&rising_only=1", "amount=0"):
            self.assertFalse(route("GET", path, QueryParams(raw)))
        for raw in ("sort=urgent", "sort=", "rising_only=2", "rising_only=true",
                    "queue=followup&rising_only=1"):
            session = actor()
            with self.assertRaises(HTTPException) as raised:
                listing(session, QueryParams(raw))
            self.assertEqual(raised.exception.status_code, 422)
            session.db.execute.assert_not_called()

    def test_priority_applies_before_paging_and_only_pending(self):
        for queue, sort in [("growth", "priority"), ("pending", "severity"), ("closed", "priority")]:
            self.assertEqual(ranking(queue, sort, False, ([], [], [])), ("", "", "", []))
        join, filt, order, args = ranking("pending", "priority", True, (["a"], [Decimal(1)], [False]))
        self.assertIn("unnest", join)
        self.assertIn("delta>0", filt)
        self.assertIn("WHEN delta>0 THEN 0", order)
        self.assertEqual(args[0], ["a"])


def registered(day, first=1200, end=1260):
    return day, None, True, "5.00", None, None, [
        dict(mask=127, start=first, end=end, action="fixed", value="3.95")]


class Timing(TestCase):
    def test_no_prediction_without_registration(self):
        self.assertIn("尚未登记", schedule_note([], D, END, True))
        self.assertIn("无法预判", schedule_note([], D, END, True))
        self.assertEqual(schedule_note([], D, END, False), "暂无分时预算记录。")
        self.assertIn("多份", schedule_note([registered(D)] * 2, D, END, True))

    def test_expected_start_exit_and_exception_date(self):
        record = registered(D)
        self.assertIn("12-30 20:00 调整日预算至 $3.95", schedule_note([record], D, END, False))
        within = END.replace(hour=20)
        self.assertIn("12-30 21:00 恢复基准日预算 $5.00", schedule_note([record], D, within, True))
        record[-1].append(dict(date=str(D), mask=0, start=1170, end=1230, action="fixed", value="2.50"))
        self.assertIn("12-30 19:30 调整日预算至 $2.50", schedule_note([record], D, END, False))
        self.assertIn("按当日", schedule_note([record], D, END + DAY, False))

    def test_uncertain_dst_does_not_invent_a_transition(self):
        for month, day, minute in [(3, 8, 150), (11, 1, 90)]:
            local = datetime(2026, month, day, 0, 15, tzinfo=PT)
            plan = registered(local.date(), minute, minute + 20)
            self.assertIn("无法确定", schedule_note([plan], local.date(), local, True))
