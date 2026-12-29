"""W4 operating reports on synthetic values only. No database, HTTP or external calls."""
import csv
import io
import json
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from starlette.datastructures import QueryParams

import v6_focus as focus
from asin_profiles import Profile
import w4_access
import w4_facts as facts
import w4_keywords as writes
import w4_products as reports


DAY = date(2026, 12, 12)
DELTA = timedelta(days=1)
RELEASE = focus.MIN_RELEASE + 7
PARENT = min(focus.PARENTS)
CHILDREN = sorted(focus.members(PARENT))


def row(**changes):
    data = dict.fromkeys(facts.KEYS, None)
    data.update(sales=D("100.00"), spend=D("10"), ad_sales=D("40"), orders=2,
                units=3, impressions=200, clicks=10, ad_orders=1, ad_units=2,
                natural_orders=1, sessions=5, page_views=9, stock=20, dos=17,
                acos=D("0.25"), roas=D("4"), cpc=D("1"))
    return {**data, **changes}


def request(**params):
    return SimpleNamespace(query_params=QueryParams(params))


def access():
    return SimpleNamespace(principal=SimpleNamespace(username="fixture"), auth_version=4,
                           parents=frozenset([PARENT]), mode="ALL_PILOT",
                           permits_product=lambda child: child in CHILDREN)


def family():
    sample = object.__new__(facts.Facts)
    sample.ctx = dict(first=DAY-15*DELTA, last=DAY, release_id=RELEASE,
                      manifest_sha256="b"*64, sid=101, scope_id="a"*64, batches={DAY:"c"*64})
    sample.first = sample.end = DAY
    sample.groups = {PARENT: CHILDREN.copy()}
    sample.parents = {PARENT: ("shower", 3)}
    sample.children = CHILDREN.copy()
    sample.saved = {}
    sample.titles = {}
    sample.rule_version = 2
    sample.proofs = {}
    sample.rows = {c: {DAY-i*DELTA: row() for i in range(16)} for c in CHILDREN}
    return sample


class Measures(TestCase):
    def test_weighted_ratios_and_period_end_inventory(self):
        value = facts.metrics([row(), row(ad_sales=D("160"), spend=D("18"), clicks=30, stock=14)])
        self.assertEqual(value["acos"], D("14.00"))
        self.assertEqual(value["cpc"], D("0.70"))
        self.assertEqual(value["roas"], D("7.14"))
        self.assertEqual(value["ctr"], D("10.00"))
        self.assertEqual(value["natural_share"], D("50.00"))
        self.assertEqual(value["stock"], 14)

    def test_source_ratio_kept_even_when_impossible_to_derive(self):
        original = row(acos=D("1.237"), ad_sales=0, cpc=None)
        single = facts.metrics([original], direct=True)
        self.assertEqual(single["acos"], D("123.7"))
        self.assertIsNone(single["cpc"])
        self.assertIsNone(facts.metrics([original])["acos"])

    def test_missing_is_not_zero_and_does_not_reuse_an_earlier_stock(self):
        value = facts.metrics([row(clicks=None), row(clicks=0, stock=None, spend=0)])
        self.assertIsNone(value["clicks"])
        self.assertIsNone(value["cpc"])
        self.assertIsNone(value["stock"])
        self.assertEqual(value["spend"], 10)
        self.assertIsNone(facts.metrics([])["orders"])

    def test_parent_native_totals_require_exact_daily_control(self):
        f = family()
        missing = f.aggregate(DAY, DAY, parent=PARENT)
        self.assertIsNone(missing["sessions"])
        self.assertIsNone(missing["page_views"])
        self.assertEqual(missing["sales"], 100*len(CHILDREN))
        control = facts.control([f.rows[c][DAY] for c in CHILDREN])
        f.proofs[PARENT,DAY] = (len(CHILDREN), 7, 11, control)
        verified = f.aggregate(DAY, DAY, parent=PARENT)
        self.assertEqual((verified["sessions"], verified["page_views"]), (7, 11))
        self.assertIsNone(f.aggregate(DAY-DELTA, DAY, parent=PARENT)["sessions"])
        f.rows[CHILDREN[0]][DAY]["spend"] += D(".01")
        self.assertIsNone(f.aggregate(DAY, DAY, parent=PARENT)["sessions"])

    def test_subtotal_does_not_reveal_parent_visits_and_child_remains_independent(self):
        f = family()
        control = facts.control([f.rows[c][DAY] for c in CHILDREN])
        f.proofs[PARENT,DAY] = (len(CHILDREN), 12, 99, control)
        f.groups[PARENT] = CHILDREN[:1]
        subtotal = f.item(PARENT)
        self.assertTrue(subtotal["subtotal"])
        self.assertIsNone(subtotal["metrics"]["sessions"])
        self.assertEqual(subtotal["metrics"]["sales"], 100)
        self.assertEqual(f.item(PARENT, CHILDREN[0])["metrics"]["sessions"], 5)

    def test_calendar_buckets_respect_week_and_month_boundaries(self):
        first = date(2026, 11, 29)  # Sunday
        last = date(2026, 12, 2)
        self.assertEqual(reports._series(first,last,"week"), [[first,first],[first+DELTA,last]])
        self.assertEqual(reports._series(first,last,"month"), [[first,first+DELTA],[first+2*DELTA,last]])
        self.assertEqual(len(reports._series(first,last,"day")), 4)

    def test_comparisons_use_prior_span_and_eliminate_zero_bases(self):
        self.assertEqual(reports.previous(DAY,DAY,"t2"), (DAY-DELTA,DAY-DELTA))
        self.assertEqual(reports.previous(DAY-DELTA,DAY,"t2"), (DAY-3*DELTA,DAY-2*DELTA))
        f = family()
        baseline = reports.baseline(f,DAY-DELTA,DAY,"avg7")
        self.assertEqual(baseline["sales"], 200*len(CHILDREN))
        self.assertEqual(baseline["acos"], 25)
        self.assertIsNone(baseline["stock"])
        delta = reports.change(row(sales=125), row(spend=0, clicks=None))
        self.assertEqual(delta["sales"], 25)
        self.assertIsNone(delta["spend"])
        self.assertIsNone(delta["clicks"])

    def test_percentage_points_including_zero_base_while_multiples_stay_relative(self):
        keys={"acos","tacos","ctr","cvr","volume_cvr","ad_cvr","natural_share"}
        current=row(**dict.fromkeys(keys,D("17.43")),roas=D("5"),cpc=D("2.50"),sales=D("2.00"))
        base=row(**dict.fromkeys(keys,D("16.45")),roas=D("4"),cpc=D("2"),sales=D("0"))
        delta=reports.change(current,base)
        for k in keys:
            self.assertEqual(delta[k],D(".98"))
        self.assertEqual((delta["roas"],delta["cpc"],delta["sales"]),(25,25,None))
        self.assertEqual(reports.change(row(ctr=2),row(ctr=0))["ctr"],2)
        self.assertEqual(reports.change(row(ctr=0),row(ctr=2))["ctr"],-2)
        self.assertIsNone(reports.change(row(cvr=3),row(cvr=None))["cvr"])
        self.assertIsNone(reports.change(row(acos=0,ad_sales=0),row())["acos"])


class ReportLocks(TestCase):
    def setUp(self):
        self.sample, self.actor = family(), access()
        self.base = dict(start_date=str(DAY), end_date=str(DAY), release_id=str(RELEASE), page_size="20")
        self.enterContext(patch.object(reports,"snapshot",side_effect=lambda *_:nullcontext(
            (None,self.sample.ctx,self.actor))))
        self.enterContext(patch.object(reports,"Facts",return_value=self.sample))

    def test_trend_keeps_exact_range_through_today_and_reads_only_prior_span(self):
        sample=self.sample
        sample.ctx["closed_through"]=DAY-DELTA
        sample.alerts={}
        sample.highlights=[]
        self.enterContext(patch.object(reports.w8_keywords,"moves",return_value=[]))
        for n in (1,7):
            sample.first=DAY-(n-1)*DELTA
            for flag in ({},{"include_today":"0"},{"include_today":"1"}):
                params=dict(self.base,start_date=str(sample.first),**flag)
                trend=json.loads(reports.trend(request(**params)).body)
                self.assertEqual(len(trend["items"]),n)
                self.assertEqual((trend["items"][0]["day"],trend["items"][-1]["day"]),
                                 (str(sample.first),str(DAY)))
                self.assertNotIn("year_ago",trend)
                self.assertEqual(reports.Facts.call_args.args[-2],[(sample.first-n*DELTA,sample.first-DELTA)])
                self.assertEqual(D(trend["summary"]["sales"]),n*len(CHILDREN)*100)

    def test_presets_are_not_extended_by_intraday_and_share_the_same_days_as_the_ledger(self):
        today=date(2026,12,28)
        for start,end,n in ((today,today,1),(today-DELTA,today-DELTA,1),(date(2026,12,22),today,7),
                (date(2026,11,29),today,30),(date(2026,12,1),today,28),
                (date(2026,11,1),date(2026,11,30),30),(date(2026,1,1),today,362),
                (date(2025,12,29),today,365)):
            ctx=dict(first=date(2025,12,29),last=today,closed_through=today-DELTA)
            q=dict(start_date=str(start),end_date=str(end))
            self.assertEqual(reports.period(q,ctx),(start,end))
            self.assertEqual(len(reports._series(start,end,"day")),n)

    def test_same_day_ledger_and_matrix_csv_keep_separate_columns(self):
        for handler,header in ((reports.ledger,"美西起始日"),(reports.matrix,"开始日")):
            with self.subTest(handler=handler.__name__):
                data = json.loads(handler(request(**self.base)).body)
                output = handler(request(**self.base,export="csv",query_id=data["query_id"]))
                table = list(csv.DictReader(io.StringIO(output.body.decode("utf-8-sig"))))
                self.assertEqual(table[0][header], str(DAY))
                self.assertEqual(D(table[0]["销售额"]), 100*len(CHILDREN))
                self.assertEqual(D(table[0]["广告花费"]), D(data["summary"]["spend"]))
                self.assertEqual(table[0]["Sessions"], "")
                if handler is reports.ledger:
                    self.assertIn("变化百分点 ACOS%",table[0])
                    self.assertIn("变化率% ROAS",table[0])
                if handler is reports.matrix:
                    self.assertEqual(len(table), len(CHILDREN)+1)
                    self.assertEqual({r["子 ASIN"] for r in table[1:]}, set(CHILDREN))
                    self.assertTrue(all(r["Sessions"]=="5" for r in table[1:]))

    def test_r19_blocks_unpinned_or_changed_requests(self):
        pin = json.loads(reports.matrix(request(**self.base)).body)["query_id"]
        for change in (dict(export="csv"),dict(page="2"),dict(query_id=pin,page="2",view="child"),
                       dict(query_id=pin,export="csv",q="changed"),dict(query_id=pin,min_spend="2")):
            with self.subTest(change=change), self.assertRaises(HTTPException) as conflict:
                reports.matrix(request(**self.base,**change))
            self.assertEqual(conflict.exception.status_code,409)

    def test_r19_binds_release_authority_settings_and_output_type(self):
        pin = json.loads(reports.matrix(request(**self.base)).body)["query_id"]
        previous = request(**self.base,export="csv",query_id=pin)
        with self.assertRaises(HTTPException) as mismatch:
            reports.ledger(previous)
        self.assertEqual(mismatch.exception.status_code,409)
        for owner,field in ((self.sample,"rule_version"), (self.actor,"auth_version")):
            old = getattr(owner,field)
            setattr(owner,field,old+1)
            with self.assertRaises(HTTPException) as conflict:
                reports.matrix(previous)
            self.assertEqual(conflict.exception.status_code,409)
            setattr(owner,field,old)
        self.sample.ctx["release_id"] += 1
        with self.assertRaises(HTTPException) as conflict:
            reports.matrix(previous)
        self.assertEqual(conflict.exception.status_code,409)


class SettingsVersions(TestCase):
    def projected_query(self,sql,args):
        if "FROM w5.publish_manifest" in sql:
            self.assertEqual(args,(writes.STORE,))
            return SimpleNamespace(fetchone=lambda:(RELEASE,101,1))
        if "FROM w5.sys_scope_rule" in sql:
            self.assertEqual(args[:3],(writes.STORE,101,1))
            self.assertIn(args[3],(PARENT,*CHILDREN))
            return SimpleNamespace(fetchone=lambda:(1,))
        if "UPDATE w5.preference_version" in sql:
            self.assertEqual(args,(writes.STORE,))
            return SimpleNamespace(fetchone=lambda:(2,))
        if "FROM w3.rbac_user_safe" in sql:
            self.assertEqual(args,(writes.STORE,))
            return [("both",["faucet","tub"]),("gains",["faucet"]),("loses",["tub"]),("neither",["shower"])]
        self.fail("unrecognized settings query")

    def setUp(self):
        self.db, self.actor, self.req = MagicMock(), access(), request()
        self.db.execute.side_effect=self.projected_query
        self.enterContext(patch.object(writes,"connect",return_value=nullcontext(self.db)))
        self.auth = self.enterContext(patch.object(writes,"authorize",return_value=self.actor))
        self.enterContext(patch.object(writes.profiles,"_profiles",
            return_value={CHILDREN[0]:(Profile(target_acos=D("18.0")),7)}))
        self.enterContext(patch.object(writes.profiles,"_categories",return_value={PARENT:("tub",2)}))
        self.write = self.enterContext(patch.object(writes.profiles,"_put"))
        self.scopes = self.enterContext(patch.object(writes,"category_changed"))
        self.audit = self.enterContext(patch.object(writes,"audit"))

    def test_target_conflicts_before_any_write(self):
        for release,version in ((RELEASE-1,7),(RELEASE,6)):
            with self.assertRaises(HTTPException) as conflict:
                writes.edit(self.req,"target_acos",CHILDREN[0],
                            dict(release_id=release,revision=version,target_acos="22.00"))
            self.assertEqual(conflict.exception.status_code,409)
        self.write.assert_not_called()
        self.audit.assert_not_called()

    def test_target_updates_only_one_verified_child(self):
        response = writes.edit(self.req,"target_acos",CHILDREN[0],
                               dict(release_id=RELEASE,revision=7,target_acos="22.50"))
        self.assertEqual(json.loads(response.body)["revision"],8)
        self.auth.assert_called_once_with(self.db,self.req,"profile:write",lock=True)
        self.assertEqual(self.write.call_args.args[2:4],("child",CHILDREN[0]))
        self.assertEqual(self.write.call_args.args[4].target_acos,D("22.5"))
        self.scopes.assert_not_called()

    def test_category_revision_and_scope_invalidation(self):
        data = dict(release_id=RELEASE,revision=1,category="faucet")
        with self.assertRaises(HTTPException) as stale:
            writes.edit(self.req,"category",PARENT,data)
        self.assertEqual(stale.exception.status_code,409)
        self.scopes.assert_not_called()
        response = writes.edit(self.req,"category",PARENT,dict(data,revision=2))
        self.assertEqual(json.loads(response.body)["revision"],3)
        self.auth.assert_called_with(self.db,self.req,"category:write",lock=True)
        self.scopes.assert_called_once_with(self.db,writes.STORE,["gains","loses"])
        self.assertEqual(self.audit.call_args.kwargs["after"],dict(category="faucet",add=["gains"],remove=["loses"]))
        self.assertEqual(self.write.call_args.args[2:6],("parent",PARENT,"faucet",3))

    def test_unassigned_write_rejected(self):
        other = next(iter(focus.CHILDREN-set(CHILDREN)))
        with self.assertRaises(HTTPException) as bad:
            writes.edit(self.req,"target_acos",other,dict(release_id=RELEASE,revision=7,target_acos="22"))
        self.assertEqual(bad.exception.status_code,403)
        self.write.assert_not_called()
        self.assertEqual(w4_access.required("PUT",f"/api/v2/products/{other}/target-acos"),"profile:write")
