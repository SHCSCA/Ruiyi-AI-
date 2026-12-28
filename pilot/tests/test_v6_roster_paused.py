"""Offline proof that campaign pause does not invalidate an active budget binding."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_v6_directory_timing as directory
from test_v6_directory_timing import CID, DAY, H, HI, LO, SCOPE, SEC, SIBLING
from test_v6_timing_routes import template
import v6_focus as focus
import v6_focus_timing as timing
import v6_timing_roster as roster
from v6_metrics import InvalidEvidence
from v6_release import manifest_hash
from v6_store import digest


PAUSED = "CAMPAIGN_PAUSED"
ENABLED = "CAMPAIGN_STATUS_ENABLED"
DEPLETED = "CAMPAIGN_OUT_OF_BUDGET"
LATER = DAY + timedelta(days=1)
MEMBERS = {cid: {("902", str(i), child)} for i, (cid, child) in
           enumerate(zip((CID, SIBLING), sorted(focus.CHILDREN)), 1)}


class PausedRoster(TestCase):
    def setUp(self):
        self.case = directory.DirectoryTiming()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.ctx, self.db = self.case.ctx, self.case.db
        self.enterContext(patch.object(roster, "bound", return_value=SCOPE))
        self.enterContext(patch.object(focus, "active", return_value=True))
        self.confirmed = self.enterContext(patch.object(roster, "confirmed", return_value=MEMBERS))
        self.reported = self.enterContext(patch.object(roster, "_reported", return_value=MEMBERS))
        self.db.execute.side_effect = self.query
        self.version(DAY)

    def version(self, day):
        keys = {d: digest(str(d)) for d in (DAY, day)}
        self.ctx.update(last=day, published=HI-SEC if day==DAY else HI, batches=keys,
                        manifest_sha256=manifest_hash("preview", SCOPE[0], self.ctx["scope_id"], keys))

    def query(self, sql, args=None):
        if sql == roster._LATEST.format(supplement=roster._SUPPLEMENT):
            self.assertLessEqual(args["first"], DAY)
            self.assertGreaterEqual(args["last"], DAY)
            self.assertEqual(args["cutoff"], self.ctx["published"])
            return SimpleNamespace(fetchone=lambda: (DAY,))
        if sql == roster._PRIOR.format(supplement=roster._SUPPLEMENT):
            self.assertEqual(args["last"], DAY)
            return SimpleNamespace(fetchall=lambda: [(DAY,)])
        return self.case.query(sql, args)

    def add(self, **options):
        pages = self.case.add(LO+H, **options)
        fields = pages[1][-1][0][2]
        fields.update(state="paused", serving_status=PAUSED, service_status=PAUSED, name="暂停活动")
        return fields

    def mixed(self, result):
        self.assertEqual((result["status"], result["observed_day"]), ("ready", DAY))
        spec, = result["templates"]
        self.assertEqual((spec["status"], spec["is_valid"]), (1, 1))
        self.assertEqual([c["campaign_id"] for c in spec["campaigns"]], sorted(MEMBERS))
        rows = {c["campaign_id"]: c for c in spec["campaigns"]}
        self.assertEqual(rows[CID]["serving_status"], PAUSED)
        self.assertEqual(rows[SIBLING]["serving_status"], DEPLETED)
        self.assertEqual(rows[CID]["base_budget"], "5.00")
        self.assertEqual(rows[CID]["observed_at"], "2026-12-15T01:00:02-08:00")
        self.assertNotIn("campaign_state", rows[CID])
        self.assertNotIn(template()["uuid"], str(result))
        self.assertNotIn(SCOPE[2], str(result))

    def test_current_hourly_roster_and_budget_cards_keep_witnessed_paused_binding(self):
        fields = self.add()
        observation = dict(timing._snapshot(SCOPE, CID, fields), phase="hour",
                           observed_at="2026-12-15T01:00:02-08:00")
        with self.assertRaises(InvalidEvidence):
            timing._directory_card(observation)
        cards=self.case.read()
        self.assertEqual(set(cards), {CID,SIBLING})
        self.assertEqual((cards[CID]["campaign_status"],cards[CID]["serving_status"]), ("PAUSED",PAUSED))
        self.mixed(roster.read(self.db, self.ctx))
        self.confirmed.assert_called_once_with(self.db, self.ctx, SCOPE, DAY)
        self.reported.assert_not_called()

    def test_selected_and_previous_day_use_that_days_own_authorized_supplement(self):
        self.add(supplement=True)
        self.version(LATER)
        self.confirmed.return_value = {}
        self.assertEqual(roster.read(self.db, self.ctx)["templates"], [])
        self.reported.assert_not_called()
        for query in (dict(observed_day=DAY), dict(before_day=LATER)):
            result = roster.read(self.db, self.ctx, **query)
            self.mixed(result)
            self.assertEqual(result["membership_basis"], "daily_product_report")
            self.assertEqual(result["requested_day"], DAY)
            self.assertTrue(all(c["phase"] == "snapshot" for c in result["templates"][0]["campaigns"]))
            self.reported.assert_called_with(self.db, self.ctx, SCOPE, DAY)
        self.assertEqual(self.case.read()[CID]["campaign_status"],"PAUSED")

    def test_pause_requires_explicit_consistent_source_fields_and_an_active_daily_template(self):
        fields = self.add()
        for delta in (dict(state=None), dict(state="archived"), dict(state="PAUSED"),
                      dict(serving_status=None), dict(serving_status=""), dict(serving_status="unknown"),
                      dict(serving_status=ENABLED, service_status=ENABLED),
                      dict(serving_status=DEPLETED, service_status=None), dict(service_status=ENABLED),
                      dict(service_status="unknown"), dict(channel="hsa"), dict(budget_type="lifetime"),
                      dict(templates=[]), dict(templates=[template(), template(uid="another")]),
                      dict(templates=[template(status=0)]), dict(templates=[template(is_valid=0)]),
                      dict(templates=[template(type=1)]), dict(templates=[template(timezone="UTC")]),
                      dict(templates=[template(value=None)]), dict(templates=[template(value="9")]),
                      dict(templates=[template(effective_time={"from":"2026-12-15 01:00:03",
                                                              "to":"2026-12-16 22:00:00"})])):
            with self.subTest(delta=delta), patch.dict(fields, delta):
                self.assertEqual(set(self.case.bindings()), {SIBLING})
        for alias in (None, "", PAUSED):
            with patch.dict(fields, service_status=alias):
                self.assertEqual(self.case.bindings()[CID]["serving_status"], PAUSED)
        for state, alias in ((ENABLED, PAUSED), (PAUSED, PAUSED)):
            with patch.dict(fields, state="enabled", serving_status=state, service_status=alias):
                self.assertIsNone(self.case.bindings()[CID]["serving_status"])
                self.assertIsNone(self.case.read()[CID]["serving_status"])

    def test_never_revive_paused_rows_without_latest_page_proof_or_day_authorization(self):
        self.add()
        self.confirmed.return_value = {SIBLING: MEMBERS[SIBLING]}
        self.case.ids = {SIBLING}
        only, = roster.read(self.db, self.ctx)["templates"][0]["campaigns"]
        self.assertEqual(only["campaign_id"], SIBLING)
        self.confirmed.return_value = MEMBERS
        self.case.ids = set(MEMBERS)
        self.case.add(LO+2*H, phase="refresh", present=False)
        self.assertEqual(set(self.case.bindings()), {SIBLING})
        self.case.runs[-1][-1] = (*self.case.runs[-1][-1][:-1], False)
        self.assertEqual(self.case.bindings(), {})

    def test_group_does_not_accept_an_unknown_delivery_state(self):
        self.add()
        rows = deepcopy(self.case.bindings())
        rows[CID]["serving_status"] = "unexpected"
        with self.assertRaises(InvalidEvidence):
            roster._group(rows, MEMBERS)
