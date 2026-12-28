"""The optional first family reuses the page selection and existing expansion."""
from contextlib import nullcontext
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
import os
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import asin_matrix_routes as routes
import business_rules
import v6_profiles as pg
import v6_read as read
from v6_metrics import InvalidEvidence
from test_v6_matrix_scope import A, B, C, CTX, FIRST, LAST, P, Q, STORE, PATH, fixture


def child(asin, parent=P, start=FIRST):
    row = fixture()
    row.update(group_key="child:"+asin, child_asin=asin, parent_asin=parent, parent_asins=[parent],
               assignment="assigned" if parent else "unassigned", observed_days=(LAST-start).days+1,
               assignment_history=[dict(parent_asin=parent, start_date=str(start), end_date=str(LAST))],
               seller_skus=[asin+"-1", asin+"-2"])
    return row


def parent(asin=P, n=2):
    return dict(fixture(), group_key="parent:"+asin, child_asin=None, parent_asin=asin,
                parent_asins=[asin], child_count=n)


class FirstFamily(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, RUIYI_STORAGE_BACKEND="v6_pg"))
        self.db = MagicMock()
        self.conn = self.enterContext(patch.object(pg, "_connection", side_effect=lambda:nullcontext(self.db)))
        self.current = self.enterContext(patch.object(pg, "current", return_value=CTX))
        self.profiles = self.enterContext(patch.object(pg, "_profiles", return_value={
            A:(pg.Profile(target_acos="20", variant_role="DRIVER", rank_keywords=["private-keyword"]), 4)}))
        self.categories = self.enterContext(patch.object(pg, "_categories", return_value={
            P:("shower", 7), Q:("faucet", 3)}))
        self.rules = self.enterContext(patch.object(pg, "_rules", return_value=business_rules.RulesState(
            business_rules.defaults({"shower": 5}))))
        self.page = [parent(), parent(Q, 1)]
        self.children = [child(B, start=LAST), child(A)]
        self.children[0]["values"].update(spend=Decimal("2.015001"), ads_sp_cost=Decimal("2.015001"))

        def products(db, store, scope, release, start, end, **kwargs):
            self.assertIs(read._READ_CONNECTION.get(), self.db)
            self.assertIs(db, self.db)
            self.assertEqual((store, scope, release, start, end, kwargs["stage"]),
                             (STORE, CTX["scope_id"], 41, FIRST, LAST, "preview"))
            if kwargs["level"] == "parent":
                rows = self.page
                if kwargs.get("parent_asin"):
                    rows = [r for r in rows if r["parent_asin"] == kwargs["parent_asin"]]
            else:
                rows = self.children
            return {"items":rows, "total":len(rows)}

        self.query = self.enterContext(patch.object(pg, "products", side_effect=products))
        app = FastAPI()
        app.include_router(routes.router)
        self.client = self.enterContext(TestClient(app))

    def request(self, **change):
        params = dict(store_id=STORE, release_id=41, start_date=FIRST, end_date=LAST,
                      page=1, page_size=25, summary_only=True, sort_by="sales_desc")
        params.update(change)
        return self.client.get(PATH, params={k:v for k,v in params.items() if v is not None})

    def read(self, **change):
        response = self.request(**change)
        self.assertEqual(response.status_code, 200, response.text[:200])
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("private-keyword", response.text)
        return response.json()

    def test_published_pacific_day_controls_rolling_dates_even_after_replay(self):
        # 06:30 UTC on the next calendar date is still 23:30 PDT.
        when=datetime.combine(LAST+timedelta(days=1),time(6,30),tzinfo=timezone.utc)
        self.current.return_value=dict(CTX,local_closed_days=(),published=when)
        initial=self.read(first_family=True)
        self.assertEqual(initial["advertising_provisional_dates"],
                         [str(FIRST),str(FIRST+timedelta(days=1)),str(LAST)])
        self.current.return_value=dict(CTX,local_closed_days=(),published=when+timedelta(hours=1))
        self.assertEqual(self.read()["advertising_provisional_dates"],
                         [str(FIRST+timedelta(days=1)),str(LAST)])

    def test_target_filter_explains_the_same_child_verdict_in_family_flat_and_csv(self):
        from test_v6_matrix_scope import csv_rows
        # The family has 13% ACOS. Only its first child exceeds a current
        # target. A zero denominator must not turn a direct 100% into a hit.
        self.page = [parent(n=3)]
        self.page[0]["values"].update(spend=Decimal(130), ad_sales_amount=Decimal(1000))
        self.page[0]["display"]["acos"] = 13
        self.children = [child(A), child(B), child(C)]
        for record, spend, sales, pct in zip(self.children, (40,90,0), (100,900,0), (40,10,100)):
            record["values"].update(spend=Decimal(spend), ad_sales_amount=Decimal(sales))
            record["display"]["acos"] = pct
        self.children[2]["sources"]["acos"] = "lingxing"
        self.profiles.return_value = {key:(pg.Profile(target_acos="30"), 1) for key in (A,B,C)}
        query = dict(alert_filter="OVER_ACOS")
        family, = self.read(**query)["parents"]
        self.assertEqual(Decimal(family["advertising"]["acos_pct"]), 13)
        self.assertEqual([c["over_target_acos"] for c in family["children"]], [True,False,None])
        def export(**params):
            result = self.request(page=None, export="csv", **params)
            self.assertEqual(result.status_code, 200)
            return csv_rows(result.content)
        rows = export(**query)
        self.assertEqual([(r["子 ASIN"], r["子体 ACOS 是否超当前目标"]) for r in rows],
                         [(A,"是"), (B,"否"), (C,"未判定")])
        self.assertEqual({(r["子体当前目标 ACOS%"],r["当前目标来源"]) for r in rows}, {("30.00","单品设置")})
        self.assertEqual([r["ACOS%"] for r in rows], ["40.00","10.00","100.00"])
        self.assertEqual([r["子 ASIN"] for r in export(**query,view="child")], [A])
        self.assertNotIn("子体当前目标 ACOS%", export()[0])
        del self.profiles.return_value[B]
        sibling = export(**query)[1]
        self.assertEqual((sibling["子体当前目标 ACOS%"], sibling["当前目标来源"],
                          sibling["子体 ACOS 是否超当前目标"]), ("", "", "未判定"))

    def test_export_dates_follow_published_day_and_only_the_rows_actual_membership(self):
        from test_v6_matrix_scope import csv_rows
        self.page=[parent()]
        when=datetime.combine(LAST+timedelta(days=1),time(6,30),tzinfo=timezone.utc)
        self.current.return_value=dict(CTX,local_closed_days=(),published=when)
        def exported():
            response=self.request(page=None,export="csv")
            self.assertEqual(response.status_code,200)
            return {r["子 ASIN"]:r for r in csv_rows(response.content)}
        live,rolling="本行盘中暂定日（美西）","本行可回补的已结束日（美西）"
        rows=exported()
        self.assertEqual((rows[A][live],rows[B][live]),(str(LAST),str(LAST)))
        self.assertEqual(rows[A][rolling],f"{FIRST} | {FIRST+timedelta(days=1)}")
        self.assertEqual(rows[B][rolling],"")
        self.current.return_value=dict(CTX,local_closed_days=(),published=when+timedelta(hours=1))
        rows=exported()
        self.assertEqual((rows[B][live],rows[B][rolling]),("",str(LAST)))

    def test_only_leading_family_uses_the_same_snapshot_and_manual_expansion(self):
        scope = dict(search="OLD-SKU", category="shower", has_spend=True, spend_min="2.01")
        data = self.read(**scope, first_family=True)
        self.assertTrue(data["summary_only"])
        self.assertEqual((data["release_id"], data["total"]), (41, 2))
        lead, tail = data["parents"]
        self.assertEqual((lead["group_key"], lead["category_revision"]), ("parent:"+P, 7))
        self.assertEqual(tail["children"], [])
        a, b = lead["children"]
        self.assertEqual([a["child_asin"], b["child_asin"]], [A, B])
        self.assertEqual(a["seller_skus"], [A+"-1", A+"-2"])
        self.assertEqual((a["profile_revision"], a["variant_role"], a["target_acos"]), (4, "DRIVER", "20.00"))
        self.assertTrue(a["keywords_configured"])
        self.assertEqual((a["rank_keyword_count"], b["rank_keyword_count"]), (1, 0))
        self.assertNotIn("rank_keywords", a)
        self.assertNotIn("rank_keywords", b)
        self.assertTrue(lead["over_target_acos"])
        self.assertEqual(b["return_reserve_source"], "category")
        self.assertEqual(b["advertising"]["ads_sp_cost"], "2.015001")
        self.assertEqual(b["assignment_history"], [dict(parent_asin=P, category="shower",
            category_revision=7, start_date=str(LAST), end_date=str(LAST))])
        self.assertEqual(b["advertising"]["observed_days"], 1)
        self.conn.assert_called_once()
        self.db.transaction.assert_called_once()
        self.current.assert_called_once_with(self.db, STORE, release_id=41)
        self.categories.assert_called_once_with(self.db, STORE)
        self.profiles.assert_called_once_with(self.db, STORE, [B,A])
        self.rules.assert_called_once()
        listed, expanded = [c.kwargs for c in self.query.call_args_list]
        self.assertEqual((listed["level"], listed["search"], listed["category"]), ("parent","OLD-SKU","shower"))
        self.assertEqual(listed["limits"], {"has_spend":True,"spend_min":Decimal("2.01")})
        self.assertEqual(expanded["level"], "child")
        self.assertEqual(expanded["parent_asin"], [P])
        self.assertFalse({"limits","category","search"} & set(expanded))
        plain = self.read(**scope)
        self.assertTrue(all(not r["children"] for r in plain["parents"]))
        self.assertEqual(plain["parents"][1], tail)
        manual = self.read(**scope, family_key="parent:"+P)
        self.assertFalse(manual["summary_only"])
        self.assertEqual(manual["parents"], [lead])

    def test_unassigned_expansion_is_restricted_to_the_selected_asin_and_days(self):
        self.page = [dict(child(C, None), group_key="unassigned:"+C)]
        self.children = [child(C, None, LAST)]
        top, = self.read(first_family=True, unassigned=True)["parents"]
        kw = self.query.call_args.kwargs
        self.assertTrue(kw["unassigned"])
        self.assertEqual(kw["child_asin"], [C])
        self.assertNotIn("parent_asin", kw)
        self.assertIsNone(top["parent_asin"])
        self.assertEqual(top["children"][0]["advertising"]["observed_days"], 1)
        self.assertEqual(self.read(family_key="unassigned:"+C)["parents"], [top])

    def test_large_and_empty_pages_keep_the_lazy_path(self):
        self.page = [parent(n=51), parent(Q, 1)]
        self.assertEqual(self.read(first_family=True), self.read())
        self.page = []
        self.assertEqual(self.read(first_family=True)["parents"], [])
        self.assertEqual([c.kwargs["level"] for c in self.query.call_args_list], ["parent"]*3)
        self.profiles.assert_not_called()
        self.rules.assert_not_called()
        self.page = [parent(n=50)]
        self.children = [child(f"B{i:09d}") for i in range(50)]
        self.assertEqual(len(self.read(first_family=True)["parents"][0]["children"]), 50)

    def test_first_family_never_relaxes_membership_checks(self):
        self.children = [child(A)]
        with self.assertRaisesRegex(InvalidEvidence, "directory_membership_mismatch"):
            self.read(first_family=True)
        self.children = [child(A), child(B,Q)]
        with self.assertRaisesRegex(InvalidEvidence, "directory_membership_mismatch"):
            self.read(first_family=True)

    def test_non_summary_paths_keep_the_original_result(self):
        self.page = [parent()]
        for options in (dict(family_key="parent:"+P), dict(view="child"), dict(page=None),
                        dict(summary_only=False), dict(alert_filter="OVER_ACOS"), dict(stage="MATURE")):
            with self.subTest(options=options):
                normal = self.read(**options)
                self.assertFalse(normal["summary_only"])
                self.assertEqual(normal, self.read(**options, first_family=True))
        self.assertEqual(self.request(page=None, export="csv", first_family=True).content,
                         self.request(page=None, export="csv").content)
        self.assertEqual(self.request(first_family="wrong").status_code, 422)
        with patch.object(routes, "pg_enabled", return_value=False):
            self.assertEqual(self.request(first_family=True, summary_only=False, sort_by="spend_desc").status_code, 422)
