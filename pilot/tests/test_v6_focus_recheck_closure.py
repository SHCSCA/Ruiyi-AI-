"""W11 review, interval-specific OpenAPI proof and atomic PG repair."""
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import os
from unittest import TestCase
from unittest.mock import Mock, patch

import test_v6_focus_openapi as fixture
from test_v6_focus_recheck_rules import projection
import test_v6_recheck_retry_pg as pg
import v6_focus_openapi as api
import v6_focus_recheck as review
import v6_focus_recheck_december as december
import v6_focus_calendar as calendar
import w3_monitor_schedule as monitor
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical


START = datetime(2026, 12, 29, 18, 35, tzinfo=PT)
TODAY = START.date()
DAY = timedelta(days=1)


class Closure(TestCase):
    def test_recheck_control_has_no_provider_retries(self):
        client = Mock()
        client._request_once.side_effect = review.primary.RateLimitError("redacted")
        with patch.dict(os.environ, RUIYI_FOCUS_OPENAPI="relay"), \
             patch.object(review.primary, "connect", return_value=nullcontext(client)), \
             review.primary.session():
            reader = review.primary.current_primary()
            reader.single_attempt = True
            with self.assertRaisesRegex(InvalidEvidence, "openapi_rate_limited"):
                reader.read_period(fixture.SID, december.FIRST, december.LAST, Mock())
        self.assertEqual(client._request_once.call_count, 1)

    def test_period_control_accepts_only_exact_bound_dates_and_roster(self):
        first, last = december.FIRST, december.LAST
        params = api.period_query(fixture.SID, first, last)
        doc = fixture.document()
        doc["data"].update(start_date=str(first), end_date=str(last), report_date=f"{first} - {last}")
        raw = canonical(doc).encode()
        self.assertEqual(params, dict(api.query(fixture.SID, first), end_date=str(last)))
        facts, rows = api.period_decode(fixture.SCOPE, first, last, params, raw)
        self.assertEqual(set(facts), review.focus.CHILDREN)
        self.assertEqual(len(rows), 28)
        with self.assertRaises(InvalidEvidence):
            api.decode(fixture.SCOPE, first, params, raw)
        for bad in (dict(search_value=[]), dict(search_value=params["search_value"][:-1]),
                    dict(sid="1"), dict(end_date=str(first)), dict(summary_field="parent_asin")):
            with self.assertRaises(InvalidEvidence):
                api.period_decode(fixture.SCOPE, first, last, dict(params, **bad), raw)
        doc["data"]["list"][-1]["endDate"] = str(first)
        with self.assertRaises(InvalidEvidence):
            api.period_decode(fixture.SCOPE, first, last, params, canonical(doc).encode())

    def test_no_money_change_has_no_writes_or_publication(self):
        day = TODAY - DAY
        prior = dict(first=TODAY-60*DAY, last=TODAY, batches={day: "previous"}, scope_id="scope",
                     release_id=11, published=START-DAY, product_received_at=START-DAY)
        before = projection()
        for extra in ({}, {"clicks": 7, "impressions": 9, "ad_ctr": Decimal("0.5")}):
            after = deepcopy(before)
            after[0].update(extra)
            db = Mock()
            with patch.object(review.publication, "head", return_value=prior), \
                 patch.object(review.publication, "_verify_dates"), \
                 patch.object(review, "_rows", return_value=before), \
                 patch.object(api, "decode", return_value=({},after)), \
                 patch.object(review.cap, "receipt") as receipt, \
                 patch.object(review, "_new_manifest") as publish:
                result = review._apply(db, fixture.SCOPE, {}, prior, {day:1},
                    {day: review.Observation(START, b"fake")}, START, START)
            self.assertEqual(result["release_id"], 11)
            self.assertFalse(result["days"][0]["revised"])
            receipt.assert_not_called()
            publish.assert_not_called()
            db.execute.assert_not_called()

    def test_daily_tie_out_never_nets_children_or_rounds_individual_cells(self):
        daily = {d: projection() for d in december.DATES}
        actual = deepcopy(daily)
        self.assertEqual(december._compare_daily(daily, actual), dict(checked_cells=28*28*4, unequal_cells=0))
        first = actual[december.FIRST]
        first[0]["spend"] = Decimal("0.001")
        first[1]["spend"] = Decimal("-0.001")
        self.assertEqual(december._totals(first)["spend"], "0.00")
        with self.assertRaisesRegex(InvalidEvidence, "recheck_day_difference") as error:
            december._compare_daily(daily, actual)
        self.assertEqual(error.exception.evidence, dict(checked_cells=28*28*4, unequal_cells=2))
        self.assertEqual(december.main(["--apply", "another-date"]), 2)

    def test_early_clock_and_stale_day_withhold_without_an_rpc(self):
        for stamp in (START.replace(minute=9), START.replace(minute=48), START-DAY):
            with self.assertRaises(InvalidEvidence):
                december._pin(Mock(), fixture.SCOPE, stamp.date(), stamp)
        prior = dict(first=TODAY-60*DAY, closed_through=TODAY-DAY, scope_id="scope")
        db = Mock()
        db.execute.return_value.fetchone.side_effect = [(False,), (True,)]
        with patch.object(review, "_plan", return_value=({}, prior, {}, "pinned")), \
             patch.object(review, "_capacity"), patch.object(review.publication, "_verify_dates"), \
             self.assertRaisesRegex(InvalidEvidence, "recheck_same_hour"):
            december._pin(db, fixture.SCOPE, TODAY, START)

    def test_calendar_and_monitor_do_not_count_no_revision_as_a_receipt(self):
        db = Mock()
        db.execute.return_value.fetchall.return_value = []
        ctx = dict(store_id=fixture.SCOPE[0], sid=fixture.SID, scope_id="bound",
                   last=TODAY, first=TODAY-365*DAY, published=START, release_id=1, manifest_sha256="x",
                   batches={TODAY-i*DAY: f"{i:064x}" for i in range(366)})
        with patch.object(calendar, "_calendar_scope"):
            result = calendar.read(db, ctx)
            history = calendar.read_business(db, ctx, TODAY-DAY)
        self.assertEqual([row["checkpoint"] for row in result["items"]], [*range(1,15),30,60])
        self.assertEqual({row["status"] for row in result["items"]}, {"no_revision"})
        self.assertEqual(history["items"][0]["status"], "no_revision")
        self.assertEqual(history["items"][1]["status"], "scheduled")
        proof = monitor._proof(db, "focus-recheck", ctx, "", START)
        self.assertEqual(len(proof["expected"]), 16)
        self.assertEqual(proof["received"], [])
        proof = monitor._proof(db, "focus-product", ctx, "", START)
        self.assertEqual(proof["expected"], [TODAY, TODAY-DAY])


class ClosurePG(TestCase):
    def test_migration_and_multi_day_repair_commit_together(self):
        case = pg.RecheckRetryPG()
        self.addCleanup(case.doCleanups)
        case.setUp()
        db = case.db
        migration = Path(review.__file__).with_name("w11_recheck.sql").read_text("utf-8")
        db.execute(migration)
        scheduled = tuple(case.today - age*DAY for age in range(28,0,-1))
        self.enterContext(patch.multiple(december, DATES=scheduled, FIRST=scheduled[0], LAST=scheduled[-1]))
        plan = review._plan(db, pg.SCOPE, case.today, None)
        start = review.cap._clock(db)
        observations, daily = {}, {}
        for day in scheduled:
            body = pg.packet(2 if day in (scheduled[0], scheduled[-2]) else 1)
            observations[day] = review.Observation(review.cap._clock(db), body)
            _, daily[day] = api.decode(pg.SCOPE, day, api.query(pg.SCOPE[1], day), body)
        window = Mock()
        window._clock.side_effect = lambda:review.cap._clock(db)
        totals = december._totals([row for rows in daily.values() for row in rows])
        args = (db, pg.SCOPE, start, window, plan, observations, daily)
        with self.assertRaisesRegex(InvalidEvidence, "recheck_period_difference"):
            december._apply(*args, dict(lingxing=dict(totals, spend="0.01")))
        case.check_ledger([])
        result = december._apply(*args, dict(lingxing=totals))
        self.assertEqual(result["after"], totals)
        self.assertEqual(result["checked_cells"], 3136)
        self.assertEqual(result["unequal_cells"], 0)
        self.assertEqual(db.execute("""SELECT count(*), count(DISTINCT release_id),
            count(DISTINCT prior_release_id) FROM v6.focus_recheck""").fetchone(), (2, 1, 1))
        self.assertEqual(db.execute("SELECT count(*) FROM v6.focus_manifest").fetchone(), (2,))
        self.assertEqual(db.execute("SELECT count(*) FROM lx_source.receipt").fetchone(), (62,))
        self.assertEqual(review.publication.head(db, case.legacy, case.original["release_id"]), case.original)


class NovemberPG(TestCase):
    def test_thirty_days_including_oldest_revisable_day_one_atomic_version(self):
        import v6_focus_recheck_november as november
        case=pg.RecheckRetryPG()
        self.addCleanup(case.doCleanups)
        case.setUp()
        db=case.db
        plan=review._plan(db,pg.SCOPE,case.today,None)
        start=review.cap._clock(db)
        dates=tuple(case.today-age*DAY for age in range(60,30,-1))
        observed,daily={},{}
        for day in dates:
            raw=pg.packet(2 if day in (dates[0],dates[-1]) else 1)
            observed[day]=review.Observation(review.cap._clock(db),raw)
            _,daily[day]=api.decode(pg.SCOPE,day,api.query(pg.SCOPE[1],day),raw)
        totals=december._totals([row for rows in daily.values() for row in rows],november.MEASURES)
        window=Mock()
        window._clock.side_effect=lambda:review.cap._clock(db)
        result=december._apply(db,pg.SCOPE,start,window,plan,observed,daily,dict(lingxing=totals),
                               dates=dates,measures=november.MEASURES,label=november.LABEL)
        self.assertEqual(result["checked_cells"],4200)
        self.assertEqual(result["unequal_cells"],0)
        self.assertEqual(result["catchup_days"],30)
        self.assertEqual(result["revised_dates"],[str(dates[0]),str(dates[-1])])
        self.assertEqual(result["after"],totals)
        self.assertEqual(db.execute("""SELECT count(*),count(DISTINCT release_id),
            count(DISTINCT prior_release_id) FROM v6.focus_recheck""").fetchone(),(2,1,1))
        self.assertEqual(db.execute("SELECT count(*) FROM lx_source.receipt").fetchone(),(62,))
