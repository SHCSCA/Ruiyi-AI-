"""The SP group-day observations endpoint, with synthetic hourly source rows only."""
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import QueryParams

from test_v6_focus_group_hours import (
    CHILD, CID, DAY, FOREIGN, GID, OTHER_CID, OTHER_GID, PARAMS, PARENT, PIN, PROFILE,
    SHOP, SIBLING, SID,
)
from v6_ad_routes import Batch, PRODUCT
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import manifest_hash
from v6_store import digest
import v6_focus as focus
import v6_group_observations as view


PATH = "/api/v2/ads/focus-group-observations"
HOUR = timedelta(hours=1)
LAYERS = ("campaign", "group", "products", "keywords", "targets")
PRIVATE = "InternalPerson"


def parts(hour):
    base = dict(profile_id=int(PROFILE), campaign_id=int(CID), state="ENABLED", serving_status="DELIVERING",
                user_name=PRIVATE, user_email="private@example.org", remark="internal-note",
                raw_payload={"unrelated": "internal-only"}, campaign_name="hidden-name")
    group = dict(base, ad_group_id=int(GID))
    config = {
        48: dict(base, daily_budget=Decimal("20.00"), bidding=dict(strategy="autoForSales", adjustments=[
            dict(predicate="placementTop", percentage=0),
            dict(predicate="PLACEMENT_REST_OF_SEARCH", percentage=25),
            dict(predicate="placementProductPage", percentage=10)])),
        49: dict(group, default_bid=Decimal("0.76")),
        50: dict(group, asin=CHILD, ad_id=9007199254740993, sku="private-sku"),
        51: dict(group, keyword_id=811, keyword_text="black faucet", match_type="EXACT", bid=0),
        52: dict(group, target_id=912, expression_type="AUTO", expression=[dict(type="closeMatch")],
                 bid=Decimal("0.38"), state="paused", serving_status="CAMPAIGN_PAUSED"),
    }
    return {ep: [(raw, hour+timedelta(minutes=ep-47, seconds=17, microseconds=123456))]
            for ep, raw in config.items()}


class GroupObservationsRoute(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus, "active", return_value=True))
        self.independent = self.enterContext(patch.object(focus, "independent", return_value=True))
        self.info = SimpleNamespace(dbname=view.DATABASE)
        self.enterContext(patch.object(view.settings, "bound", return_value=(SHOP, SID, PROFILE)))
        self.links = self.enterContext(patch.object(view.settings, "focus_links", side_effect=self.roster))
        self.members = ([CHILD, SIBLING], [CHILD])
        self.group_only = False
        self.snapshots = 0
        self.pin = digest("private source proof")
        self.logs=self.enterContext(patch.object(view.ledger,"read",
                                                 side_effect=lambda db,ctx,scope,cid,days:
                                                 {d:view.ledger._blank("missing") for d in days}))
        self.scenario()
        self.connect = self.enterContext(patch.object(view, "connect", return_value=nullcontext(self)))
        self.current = self.enterContext(patch.object(view, "current", return_value=self.ctx))
        self.source = self.enterContext(patch.object(view.slots, "read_slots", side_effect=self.read_slots))
        app = FastAPI()
        app.include_router(view.router)
        self.http = self.enterContext(TestClient(app))

    def scenario(self, day=DAY, *, live_hour=None):
        self.day = day
        lo, hi = bounds(day)
        live = live_hour is not None
        last = day if live else day+timedelta(days=1)
        cutoff = (lo+live_hour*HOUR if live else hi)+timedelta(minutes=10)
        scope = focus.data_scope(SID)
        batches = {d: digest(str(d)) for d in (day, last)}
        self.ctx = dict(store_id=SHOP, stage="preview", sid=SID, scope_id=scope, release_kind="focus",
                        release_id=PIN, first=day, last=last, closed_through=last-timedelta(days=1),
                        published=cutoff, batches=batches, intraday=True,
                        manifest_sha256=manifest_hash("preview", SHOP, scope, batches))
        self.series = [(lo+i*HOUR, parts(lo+i*HOUR)) for i in range(live_hour+1 if live else (hi-lo)//HOUR)]
        if hasattr(self, "current"):
            self.current.return_value = self.ctx

    def transaction(self):
        return nullcontext()

    def execute(self, sql):
        self.assertIn("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY", sql)
        self.snapshots += 1

    def roster(self, db, ctx, profile, days, q, *, campaign_wide):
        self.assertEqual((db, ctx, profile, list(days)), (self, self.ctx, PROFILE, [self.day]))
        at = ctx["published"]-timedelta(seconds=1)
        ref = Batch(self.day, PRODUCT, "", "captured", digest("report"), digest("scope"),
                    at, "v3", "response", None, 2, at)
        links = {} if campaign_wide and self.group_only else {(self.day, CID, GID): self.members}
        return links, {self.day: ref}, {}

    def read_slots(self, db, ctx, q):
        # Keep the actual whole-campaign authorization. Replace only the
        # physical acquisition of the five sets of source rows.
        view.slots._authorize(db, ctx, q)
        return self.pin, self.series

    def get(self, **options):
        args = dict(PARAMS, start_date=str(self.day), end_date=str(self.day))
        args.update(options)
        return self.http.get(PATH, params={k: v for k, v in args.items() if v is not None})

    def data(self, **options):
        result = self.get(**options)
        self.assertEqual(result.status_code, 200, result.text[:280])
        self.assertEqual(result.headers.get("cache-control"), "no-store")
        for hidden in (PRIVATE, "private@example.org", "private-sku", "internal-note", "internal-only",
                       "hidden-name", "raw_payload", "user_name", "profileId", self.pin, self.ctx["manifest_sha256"]):
            self.assertNotIn(hidden, result.text)
        return result.json()

    def test_pinned_read_exact_public_fields_and_per_page_timestamps(self):
        self.assertTrue(focus.permits(PATH, QueryParams(PARAMS)))
        result = self.data(category="shower")
        self.assertEqual(self.snapshots, 1)
        self.current.assert_called_once_with(self, SHOP, release_id=PIN)
        self.assertTrue(self.links.call_args.kwargs["campaign_wide"])
        self.assertEqual(self.links.call_args.args[-1].category, "shower")
        self.assertEqual(set(result), set(PARAMS) | {"category", "stage", "published_at", "timezone",
                         "basis", "source", "currency", "status", "slots", "evidence_id","budget_log"})
        self.assertEqual({k: result[k] for k in PARAMS}, PARAMS)
        self.assertEqual([result[k] for k in ("basis", "source", "currency", "timezone", "stage", "status",
                         "published_at", "category")], ["group_settings", "lingxing-openapi", "USD",
                         PT.key, "preview", "ready", "2026-12-21T00:10:00-08:00", "shower"])
        self.assertRegex(result["evidence_id"], "^[a-f0-9]{64}$")
        self.assertEqual(len(result["slots"]), 24)
        first = result["slots"][0]
        self.assertEqual(set(first), {"start", *LAYERS})
        self.assertEqual(first["start"], "2026-12-20T00:00:00-08:00")
        for minute, (name, obj, fields) in enumerate((
                ("campaign", CID, dict(budget="20.00", strategy="autoForSales",
                       placements=dict(top="0", rest="25", product="10", business=None))),
                ("group", GID, dict(bid="0.76")),
                ("products", "9007199254740993", dict(asin=CHILD)),
                ("keywords", "811", dict(bid="0", text="black faucet", match="exact")),
                ("targets", "912", dict(bid="0.38", text="closeMatch", match="auto"))), 1):
            self.assertEqual(first[name], [dict(id=obj, at=f"2026-12-20T00:0{minute}:17-08:00",
                state="paused" if name == "targets" else "enabled",
                serving="CAMPAIGN_PAUSED" if name == "targets" else "DELIVERING", **fields)])
        self.assertEqual(result, self.data(category="shower"))
        self.pin = digest("different original")
        self.assertNotEqual(result["evidence_id"], self.data(category="shower")["evidence_id"])
        self.assertIsNone(self.data(parent_asin=None)["parent_asin"])
        self.assertIsNone(self.data(child_asin=None)["child_asin"])

    def test_same_campaign_log_is_independent_of_configuration_availability(self):
        self.logs.side_effect=None
        self.logs.return_value={DAY:dict(status="received",received_at="2026-12-21T00:02:30-08:00",events=[
            dict(at="2026-12-20T06:04:16-08:00",origin="schedule",before="1",after="20",changed=True,
                 raw_payload=PRIVATE)])}
        first=self.data()
        self.logs.assert_called_once_with(self,self.ctx,(SHOP,SID,PROFILE),CID,{DAY})
        self.assertEqual(first["budget_log"]["events"][0]["after"],"20")
        self.logs.side_effect=InvalidEvidence("bad log")
        later=self.data()
        self.assertEqual(later["budget_log"],view.ledger._blank("unverified"))
        self.assertEqual(later["slots"],first["slots"])
        self.assertNotEqual(first["evidence_id"],later["evidence_id"])
        self.logs.reset_mock()
        for _,r in self.series:
            r.pop(50)
        self.assertIsNone(self.data()["budget_log"])
        self.logs.assert_not_called()

    def test_slot_identity_is_the_instant_even_on_a_repeated_pacific_hour(self):
        for day, n in ((date(2026, 3, 8), 23), (date(2026, 11, 1), 25)):
            self.scenario(day)
            data = self.data()
            starts = [s["start"] for s in data["slots"]]
            self.assertEqual(data["status"], "ready")
            self.assertEqual(len(set(starts)), n)
            self.assertEqual(starts, [h.astimezone(PT).isoformat() for h, _ in self.series])
            if n == 23:
                self.assertFalse(any("T02:" in stamp for stamp in starts))
            else:
                self.assertEqual(starts[1:3], ["2026-11-01T01:00:00-07:00", "2026-11-01T01:00:00-08:00"])
                self.assertEqual([r["products"][0]["at"] for r in data["slots"][1:3]],
                                 ["2026-11-01T01:03:17-07:00", "2026-11-01T01:03:17-08:00"])

    def test_only_hours_and_rows_visible_at_publication_may_be_returned(self):
        self.scenario(live_hour=2)
        rows = self.data()["slots"]
        self.assertEqual([r["start"][11:13] for r in rows], ["00", "01", "02"])
        last = self.series[-1][1]
        last[51] = [(last[51][0][0], self.ctx["published"]+timedelta(microseconds=1))]
        last[49] = self.series[-2][1][49]
        data = self.data()
        self.assertEqual(data["status"], "partial")
        self.assertIsNone(data["slots"][-1]["keywords"])
        self.assertIsNone(data["slots"][-1]["group"])
        self.assertTrue(data["slots"][-1]["targets"])
        for malformed in (self.series[:-1], self.series[::-1], [self.series[0], *self.series[:2]],
                          self.series+[(self.series[-1][0]+HOUR, {})]):
            self.source.side_effect = None
            self.source.return_value = (self.pin, malformed)
            self.assertEqual(self.get().status_code, 503)

    def test_old_release_cannot_see_later_occurrence_of_the_same_wall_hour(self):
        fall = date(2026, 11, 1)
        self.scenario(fall, live_hour=1)
        self.ctx["release_id"] = PIN-1
        early = self.data(release_id=PIN-1)
        self.current.assert_called_once_with(self, SHOP, release_id=PIN-1)
        self.assertEqual(early["published_at"], "2026-11-01T01:10:00-07:00")
        self.assertEqual(len(early["slots"]), 2)
        self.scenario(fall, live_hour=2)
        self.series[2][1][50][0][0].update(state="paused")
        late = self.data()
        self.assertEqual(late["published_at"], "2026-11-01T01:10:00-08:00")
        self.assertEqual(len(late["slots"]), 3)
        self.assertEqual(late["slots"][:2], early["slots"])
        self.assertEqual(late["slots"][-1]["products"][0]["state"], "paused")
        self.assertNotEqual(early["evidence_id"], late["evidence_id"])

    def test_missing_invalid_or_wrong_product_receipt_withholds_all_five_layers(self):
        for _, raw in self.series:
            del raw[50]
        self.series[1][1][50] = []
        for i, change in enumerate((dict(asin=FOREIGN), dict(profile_id=1), dict(campaign_id=OTHER_CID),
                                    dict(ad_group_id=OTHER_GID)), 2):
            hour, raw = self.series[i]
            row, at = parts(hour)[50][0]
            raw[50] = [(dict(row, **change), at)]
        data = self.data()
        self.assertEqual(data["status"], "unavailable")
        for slot in data["slots"]:
            self.assertEqual([slot[k] for k in LAYERS], [None]*5)
        hour, raw = self.series[-1]
        raw[50] = parts(hour)[50]
        raw[51] = []
        del raw[52]
        data = self.data()
        self.assertEqual(data["status"], "partial")
        self.assertEqual(data["slots"][-1]["keywords"], [])
        self.assertIsNone(data["slots"][-1]["targets"])
        self.assertTrue(data["slots"][-1]["group"])

    def test_unverified_values_never_become_zero_or_public_personnel_fields(self):
        raw = self.series[0][1]
        raw[48][0][0].update(daily_budget=0, bidding=dict(strategy="hidden-name", adjustments=[]))
        raw[49][0][0].update(default_bid=None, state="hidden-name", serving_status=None)
        raw[51][0][0].update(keyword_text=PRIVATE, match_type="unknown")
        raw[52][0][0].update(expression=[dict(type="manual", value="private@example.org")])
        self.series[1][1][51] *= 2
        self.series[2][1][48][0][0]["bidding"]["adjustments"].append(dict(predicate="PLACEMENT_TOP", percentage=70))
        data = self.data()
        first = data["slots"][0]
        self.assertEqual(first["campaign"][0]["budget"], "0")
        self.assertIsNone(first["campaign"][0]["strategy"])
        self.assertEqual(set(first["campaign"][0]["placements"].values()), {None})
        for key in ("bid", "serving", "state"):
            self.assertIsNone(first["group"][0][key])
        self.assertIsNone(first["keywords"][0]["match"])
        for name in ("keywords", "targets"):
            self.assertIsNone(first[name][0]["text"])
        self.assertIsNone(data["slots"][1]["keywords"])
        self.assertIsNone(data["slots"][2]["campaign"])

    def test_unsupported_unpinned_cross_day_and_duplicate_requests_never_connect(self):
        for change in (dict(release_id=None), dict(release_id="0"+str(PIN)), dict(ad_type="SD"), dict(extra=1),
                       dict(start_date="20261220", end_date="20261220"), dict(end_date="2026-12-21"),
                       dict(profile_id="1.2"), dict(ad_group_id=None), dict(campaign_id="0"),
                       dict(category="foreign"), dict(parent_asin=""), dict(window=7), dict(group_id=GID)):
            with self.subTest(change=change):
                self.assertEqual(self.get(**change).status_code, 422)
        for k, v in dict(PARAMS, category="ALL").items():
            self.assertEqual(self.get(**{k: [v, v]}).status_code, 422, k)
        for change in (dict(store_id="other"), dict(release_id=79), dict(child_asin=FOREIGN),
                       dict(parent_asin=None, child_asin=None)):
            self.assertEqual(self.get(**change).status_code, 403)
        self.independent.return_value = False
        self.assertEqual(self.get().status_code, 403)
        self.assertFalse(focus.permits(PATH, QueryParams(PARAMS)))
        self.assertEqual(self.http.post(PATH, params=PARAMS).status_code, 405)
        self.connect.assert_not_called()

    def test_wrong_profile_group_only_and_outside_sibling_are_not_campaign_authority(self):
        self.assertEqual(self.get(profile_id="17").status_code, 403)
        self.assertEqual(self.get(campaign_id=OTHER_CID).status_code, 403)
        self.assertEqual(self.get(ad_group_id=OTHER_GID).status_code, 403)
        self.group_only = True
        self.assertEqual(self.get().status_code, 403)
        self.group_only = False
        for members in (([FOREIGN, CHILD], [CHILD]), ([CHILD, SIBLING], [SIBLING]), ([CHILD], [])):
            self.members = members
            self.assertEqual(self.get().status_code, 403)
        self.members = ([CHILD], [CHILD])
        self.assertEqual(self.get(start_date="2026-12-19", end_date="2026-12-19").status_code, 403)

    def test_missing_or_wrong_release_has_no_fallback_to_another_snapshot(self):
        for reason, status in (("focus_release_unavailable", 409), ("release_unavailable", 409),
                               ("store_not_authorized", 403), (PRIVATE, 503)):
            self.current.side_effect = InvalidEvidence(reason)
            reply = self.get()
            self.assertEqual(reply.status_code, status)
            self.assertNotIn(reason, reply.text)
        self.current.side_effect = None
        self.assertEqual(self.get(release_id=PIN-1).status_code, 503)
        self.info.dbname = "other"
        self.assertEqual(self.get().status_code, 503)
        self.source.assert_not_called()
