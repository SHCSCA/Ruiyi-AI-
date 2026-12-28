"""Profile/settings storage tests with no connection to a live database."""
from contextlib import nullcontext
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
import asin_matrix_routes as routes
import asin_profiles as asin
import business_rules as business
from core import StorageError
import v6_legacy as legacy
from v6_metrics import InvalidEvidence
import v6_profiles as pg

STORE = "DEMO-US"
SID = 123
CHILD = "B000000001"
PARENT = "P000000001"
NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)
CTX = {"store_id": STORE, "sid": SID, "scope_id": "scope", "stage": "verified", "release_id": 1,
       "first": date(2026, 12, 1), "last": date(2026, 12, 10)}


class PGMode(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"RUIYI_STORAGE_BACKEND": "v6_pg",
                                                 "RUIYI_V6_STORE": STORE, "RUIYI_ASIN_PROFILE_DB": "disabled"}))
        self.sqlite = self.enterContext(patch("sqlite3.connect", side_effect=AssertionError("SQLite forbidden")))

    def tearDown(self):
        self.sqlite.assert_not_called()

    def test_original_entry_points_skip_paths(self):
        path = MagicMock()
        self.assertIsNone(asin.profile_path())
        with patch.object(pg, "profiles", return_value={CHILD: asin.Profile()}) as read:
            self.assertIn(CHILD, asin.load_profiles(path, STORE))
            read.assert_called_once_with(STORE)
        with patch.object(pg, "categories", return_value={PARENT: "shower"}):
            self.assertEqual(asin.parent_categories(path, STORE), {PARENT: "shower"})
        with patch.object(pg, "rules", return_value=business.RulesState(business.defaults({}))):
            self.assertEqual(business.current_rules(STORE).revision, 0)
        self.assertFalse(path.mock_calls)
        with patch.object(pg, "connect", side_effect=OSError("do not disclose")):
            with self.assertRaises(StorageError) as err:
                business.current_rules(STORE)
            self.assertNotIn("do not disclose", str(err.exception))

    def test_authority_and_no_legacy_rank_or_image_lookup(self):
        principal = SimpleNamespace(username="alice", role="operator")
        request = SimpleNamespace(state=SimpleNamespace(principal=principal))
        self.assertEqual(pg.actor(request), "alice")
        with self.assertRaises(HTTPException):
            pg.actor(request, admin=True)
        principal.role = "viewer"
        with self.assertRaises(HTTPException):
            pg.actor(request)
        with patch.object(routes, "snapshot_path", side_effect=AssertionError("old ranks")):
            result = routes.top_ranks(STORE, CHILD, ["example"], NOW.date())
        self.assertFalse(result["refresh_available"])
        self.assertEqual(result["status"], "awaiting_snapshots")

    def test_store_id_and_object_ownership_are_checked(self):
        db = MagicMock()
        with self.assertRaisesRegex(InvalidEvidence, "store_not_authorized"):
            pg._account(db, "OTHER-US")
        db.execute.return_value.fetchall.return_value = [(CHILD,)]
        with patch.object(pg, "current", return_value=CTX):
            with self.assertRaisesRegex(InvalidEvidence, "product_not_in_release"):
                pg._owns(db, STORE, "child", [CHILD, "B000000002"], 1)
        statement, args = db.execute.call_args.args
        self.assertIn("b.state='checked'", statement)
        self.assertEqual(args[:4], (1, STORE, CTX["scope_id"], SID))

    def test_profile_acknowledgement_binds_committed_child_and_selected_publication(self):
        acting = SimpleNamespace(username="alice", role="operator")
        request = SimpleNamespace(headers={"content-type":"application/json","if-match":'"3"'},
                                  state=SimpleNamespace(principal=acting))
        child = SimpleNamespace(child_asin=CHILD, rank_keywords=[])
        matrix = SimpleNamespace(store_id=STORE,release_id=18,_saved={},category_return_rates={})
        updated = asin.Profile(variant_role="DRIVER", target_acos="22.50")
        with (patch.object(routes,"require_same_origin"),
              patch.object(routes,"scoped_matrix",return_value=("ready",matrix)),
              patch.object(routes,"selected_family",return_value=(object(),child)),
              patch.object(routes,"save_profile",return_value=(updated,4)) as save,
              patch.object(routes,"current_rules",return_value=business.RulesState(business.defaults({}))),
              patch.object(routes,"family_view",return_value=({CHILD:{"target_acos":"22.50"}},{}))):
            reply = routes.edit_profile(CHILD,routes.ProfilePatch(target_acos="22.50"),request,STORE,release_id=18)
        self.assertEqual(reply.headers["cache-control"],"no-store")
        payload=json.loads(reply.body)
        self.assertEqual((payload["status"],payload["store_id"],payload["release_id"]),("saved",STORE,18))
        self.assertEqual((payload["profile"]["child_asin"],payload["profile"]["profile_revision"]),(CHILD,4))
        self.assertEqual(save.call_args.kwargs,dict(actor="alice",release_id=18,expected=3))

    def test_partial_profile_update_preserves_other_fields_and_explicit_empty(self):
        db = MagicMock()
        original = asin.Profile(variant_role="DRIVER", target_acos="32.20", rank_keywords=["blue"])
        with (patch.object(pg, "_connection", return_value=nullcontext(db)),
              patch.object(pg, "_account", return_value=STORE), patch.object(pg, "_owns"),
              patch.object(pg, "_profiles", return_value={CHILD: (original, 3)}),
              patch.object(pg, "_put") as write):
            saved, revision = asin.save_profile(None, STORE, CHILD, asin.ProfilePatch(rank_keywords=[]),
                                                actor="alice", expected=3, release_id=1)
            self.assertEqual((revision, saved.rank_keywords, saved.variant_role), (4, [], "DRIVER"))
            self.assertEqual(saved.target_acos, Decimal("32.20"))
            self.assertEqual(write.call_args.args[-2:], (4, "alice"))
            with self.assertRaises(business.RulesConflict):
                pg.save_profile(STORE, CHILD, asin.ProfilePatch(target_acos=None), "alice", expected=2)
            self.assertEqual(write.call_count, 1)

    def test_rule_revision_and_old_client_provider(self):
        db = MagicMock()
        previous = business.defaults({})
        previous.ai_model_config.provider = "openai"
        changes = business.BusinessRules.model_validate(previous.model_dump(exclude={"ai_model_config"}))
        with (patch.object(pg, "_connection", return_value=nullcontext(db)),
              patch.object(pg, "_account", return_value=STORE),
              patch.object(pg, "_rules", return_value=business.RulesState(previous, 3)),
              patch.object(pg, "_put", return_value=(4, NOW)) as write):
            state = business.save_rules(None, STORE, changes, 3, actor="alice")
            self.assertEqual(state.values.ai_model_config.provider, "openai")
            self.assertEqual(state.revision, 4)
            with self.assertRaises(business.RulesConflict):
                business.save_rules(None, STORE, changes, 2, actor="alice")
            self.assertEqual(write.call_count, 1)

    def test_parent_clear_tombstone_and_revision_history(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (2, NOW)
        pg._put(db, STORE, "parent", PARENT, None, 2, "alice")
        current, history = db.execute.call_args_list
        self.assertIn("v6.dim_parent_categories", current.args[0])
        self.assertIsNone(current.args[1][2])
        self.assertIn("v6.sys_profile_history", history.args[0])
        self.assertEqual(history.args[1][:4], (STORE, "parent", PARENT, 2))
        self.assertEqual(json.loads(history.args[1][4]), {"category": None})
        self.assertEqual(history.args[1][5], "alice")
        change = asin.CategoryChange(parent_asins=[f"P{i:09d}" for i in range(501)], category=None)
        self.assertEqual(len(change.parent_asins), 501)

    def test_directory_reads_all_pages_and_pins_release(self):
        with patch.object(pg, "products", side_effect=[
            {"items": [{"group_key": "a"}], "total": 2},
            {"items": [{"group_key": "b"}], "total": 2},
        ]) as query:
            rows = list(pg._all(None, CTX, CTX["first"], CTX["last"], "parent"))
        self.assertEqual([r["group_key"] for r in rows], ["a", "b"])
        self.assertEqual(query.call_args.kwargs["page"], 2)
        self.assertEqual(query.call_args.args[3], 1)

    def test_matrix_page_uses_one_category_snapshot_for_selection_and_labels(self):
        db = MagicMock()
        with (patch.object(pg, "_connection", return_value=nullcontext(db)),
              patch.object(pg, "current", return_value=CTX),
              patch.object(pg, "products", return_value={"items": [], "total": 0}),
              patch.object(pg, "_profiles", return_value={}),
              patch.object(pg, "_categories", return_value={})):
            matrix, count = pg.matrix_page(STORE, CTX["first"], CTX["last"], 1, "shower", "",
                                           "spend_desc", 1, 25)
        self.assertEqual((matrix.parents, count), ([], 0))
        self.assertEqual(matrix.category_basis, "current_parent_configuration")
        db.transaction.assert_called_once()
        self.assertIn("REPEATABLE READ, READ ONLY", db.execute.call_args.args[0])

    def test_mixed_child_detail_keeps_assignment_dates_and_each_family_only_its_sales(self):
        other = "P000000002"
        spans = [dict(parent_asin=PARENT, start_date="2026-12-01", end_date="2026-12-06"),
                 dict(parent_asin=other, start_date="2026-12-07", end_date="2026-12-10")]

        def item(parent, amount, days, history):
            return {"group_key": "parent:" + parent if parent else "child:" + CHILD,
                    "parent_asin":parent, "child_asin":CHILD, "child_count":1, "title":None,
                    "assignment":"assigned" if parent else "mixed", "parent_asins":[s["parent_asin"] for s in history],
                    "assignment_history": history,"seller_skus": [], "captured_at":NOW.isoformat(),
                    "small_image_url":None,"source_updated_at":None,"observed_days":days,"expected_days":10,
                    "display":{"acos": None, "tacos": 0, "roas": None},
                    "sources":{"acos":"zero_denominator","tacos":"ratio_of_sums","roas":"zero_denominator"},
                    "values":{"amount":Decimal(amount), "spend":0, "ad_sales_amount":0, "clicks":0,
                              "ad_direct_sales_amount":None, "ad_order_quantity":0, "ads_sales_volume_quantity":0}}

        first = item(PARENT, "10.0000001", 6, spans[:1])
        second = item(other, "20.0000002", 4, spans[1:])
        child = item(None, "30.0000003", 10, spans)
        for code, expected in [("shower", "shower"), ("tub", "mixed")]:
            with (patch.object(pg,"_all",side_effect=[[first,second],[child],[first],[second]]),
                  patch.object(pg,"_profiles",return_value={}),
                  patch.object(pg,"_categories",return_value={PARENT:("shower",1),other:(code,3)})):
                matrix = pg._directory(None,CTX,CTX["first"],CTX["last"])
            family, detail = routes.selected_family(matrix, CHILD)
            self.assertIsNone(family.parent_asin)
            self.assertEqual(family.category, expected)
            self.assertEqual(detail.assignment_history[-1]["category_revision"], 3)
            self.assertEqual(detail.assignment_history[-1]["category"], code)
            self.assertEqual(detail.advertising.total_sales, "30.0000003")
            pieces = [p.children[0].advertising for p in matrix.parents]
            self.assertEqual([a.observed_days for a in pieces], [6, 4])
            self.assertEqual(sum(Decimal(a.total_sales) for a in pieces), Decimal(detail.advertising.total_sales))

    def test_catalog_handles_missing_parent_and_preserves_keyword_state(self):
        data = {"group_key": "unassigned:" + CHILD, "child_count": 1, "parent_asin": None,
                "child_asin": CHILD, "title": None, "seller_skus": [], "small_image_url": None,
                "captured_at": NOW.isoformat(), "source_updated_at": None, "parent_asins": [None],
                "assignment": "unassigned", "display": {"acos": None, "tacos": None, "roas": None},
                "sources": dict.fromkeys(("acos", "tacos", "roas"), "zero_denominator"),
                "values": {"amount": Decimal("10"), "spend": 0, "ad_sales_amount": 0, "clicks": 0,
                           "ad_direct_sales_amount": None, "ad_order_quantity": 0, "ads_sales_volume_quantity": 0}}
        with (patch.object(pg, "_all", side_effect=[[data], [{**data, "group_key": "child:" + CHILD}]]),
              patch.object(pg, "_profiles", return_value={CHILD: (asin.Profile(rank_keywords=[]), 2)}),
              patch.object(pg, "_categories", return_value={}),
              patch.object(routes, "candidates_for", side_effect=AssertionError("legacy candidates"))):
            catalog = pg._directory(None, CTX, CTX["first"], CTX["last"])
            with (patch.object(routes, "scoped_matrix", return_value=("ready", catalog)),
                  patch.object(routes, "current_rules", return_value=business.RulesState(business.defaults({})))):
                result = json.loads(routes.child_detail(CHILD, STORE).body)
        self.assertIsNone(result["profile"]["parent_asin"])
        self.assertTrue(result["profile"]["keywords_configured"])
        self.assertEqual(result["profile"]["rank_keyword_count"], 0)
        self.assertEqual(result["profile"]["profile_revision"], 2)
        self.assertTrue(result["profile_editable"])
        self.assertIsNone(result["keyword_candidates"])


class Import(unittest.TestCase):
    def test_conversion_units_absence_and_explicit_clear(self):
        row = {"store_id": STORE, "child_asin": CHILD, "variant_role": "NORMAL",
               "target_acos_bp": 3255, "return_reserve_bp": 0}
        _, saved, rev, _ = pg._legacy_value("asin_profiles", row, STORE)
        self.assertEqual((saved.target_acos, saved.return_reserve_rate, rev), (Decimal("32.55"), 0, 1))
        self.assertIsNone(saved.rank_keywords)
        row["rank_keywords_json"] = "[]"
        self.assertEqual(pg._legacy_value("asin_profiles", row, STORE)[1].rank_keywords, [])
        with self.assertRaisesRegex(InvalidEvidence, "legacy_store_mismatch"):
            pg._legacy_value("asin_profiles", row, "OTHER")

    def test_explicit_manifest_verification_and_safe_replay(self):
        item = legacy.Item.accepted({"store_id": STORE, "child_asin": CHILD},
                                   {"store_id": STORE, "child_asin": CHILD, "variant_role": "DRIVER"}, None)
        receipts = []
        for table in pg._LEGACY:
            rows = [item] if table == "asin_profiles" else []
            source = legacy.Source(pg._PREFIX + table, "sqlite", {}, len(rows),
                                   disposition="loaded" if rows else "uninitialized")
            receipts.append(legacy.summarize(source, rows))
        batch = legacy.snapshot_id(receipts, STORE, SID)
        records = [(r.identity(STORE, SID), r.origin, r.source_kind, r.disposition, "{}", r.content_sha256,
                    r.row_count, r.loaded_count, 0, 0, None, None) for r in receipts]
        db = MagicMock()
        fingerprint = [item.sha]

        def execute(sql, args=()):
            cursor = MagicMock()
            if "legacy_batch" in sql:
                cursor.fetchone.return_value = (legacy.VERSION,)
            elif "legacy_manifest" in sql:
                cursor.fetchall.return_value = records
            elif "legacy_row" in sql:
                cursor.fetchall.return_value = ([(1, json.dumps(item.key), None, json.dumps(item.payload), fingerprint[0])]
                                                if args[0] == records[0][0] else [])
            elif "INSERT INTO v6.dim_asin_profiles" in sql:
                self.assertIn("DO NOTHING", sql)
                cursor.fetchone.return_value = None
            else:
                self.assertIn("pg_advisory_xact_lock", sql)
            return cursor

        db.execute.side_effect = execute
        with patch.object(pg, "binding", return_value=CTX):
            output = pg.import_snapshot(db, batch, STORE)
            self.assertEqual(output["asin_profiles"], {"inserted": 0, "retained": 1})
            with self.assertRaisesRegex(InvalidEvidence, "legacy_manifest_mismatch"):
                pg.import_snapshot(db, "0" * 64, STORE)
            fingerprint[0] = "0" * 64
            with self.assertRaisesRegex(InvalidEvidence, "legacy_profile_row_mismatch"):
                pg.import_snapshot(db, batch, STORE)


if __name__ == "__main__":
    unittest.main()
