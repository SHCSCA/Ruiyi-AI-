"""Synthetic F113 boundary. No group, term text or account amounts are fetched."""
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

from lx_collect_routes import Job
from lx_contract import V3_VERSION
import v6_coverage_terms as terms
import v6_product_coverage as coverage
from v6_data_routes import public
from v6_historical_evidence import HOLDS
from v6_metrics import VERSION, bounds
from v6_release import manifest_hash
from v6_store import canonical, digest, scope_of


SHOP, SID, PROFILE = SCOPE = ("GOTONOVO-US", 37, "82125348961291876")
DAY = date(2026, 12, 21)
CLOSED = DAY - timedelta(days=1)
PUBLISHED = bounds(DAY)[0] + timedelta(minutes=20)
THROUGH = PUBLISHED + timedelta(minutes=3, seconds=14)
PARENT = "B0QA000018"
V3 = VERSION + "+" + V3_VERSION


def receipt(day, kind, seconds):
    job = Job(10 if kind else 6, SID, str(day), PROFILE, target_type=kind)
    scope = dict(scope_of(job.path, job.filters), profile_id=PROFILE)
    return (day, job.path, digest(str(day)+kind), digest(canonical(scope)), scope,
            PUBLISHED-timedelta(seconds=seconds), job.request(1000, 1, 0, None))


def ref(row):
    day, endpoint, batch, signature, _, at, _ = row
    return terms.ads.Batch(day,endpoint,"","empty",batch,signature,at,V3,"response",rows=0,first_received_at=at)


class EmptyAccounts(TestCase):
    def setUp(self):
        self.enterContext(patch.object(terms.focus,"active",return_value=True))
        self.enterContext(patch.object(terms.focus,"independent",return_value=True))
        self.enterContext(patch.object(coverage,"bound",return_value=SCOPE))
        self.enterContext(patch.object(terms.archive,"_scope",return_value=SCOPE))
        self.groups = self.enterContext(patch.object(terms.sources,"choose",return_value={}))
        self.native = self.enterContext(patch.object(terms.ads,"select_batches",side_effect=AssertionError("group facts")))
        self.mcp = self.enterContext(patch.object(terms.mcp,"_period",side_effect=AssertionError("term query")))
        self.enterContext(patch("v6_coverage_promotion.daily",side_effect=lambda *a,**k:self.promoted))
        self.enterContext(patch("v6_product_terms.prepare",side_effect=lambda *a,**k:self.products))
        self.enterContext(patch("v6_focus_channels_ads.read",return_value={}))
        self.ctx=dict(store_id=SHOP,sid=SID,scope_id=terms.focus.data_scope(SID),stage="preview",release_kind="focus",
                      first=CLOSED,last=DAY,closed_through=CLOSED,published=PUBLISHED,release_id=1000000113,
                      batches={d:digest("product"+str(d)) for d in (CLOSED,DAY)})
        self.ctx["manifest_sha256"]=manifest_hash("preview",SHOP,self.ctx["scope_id"],self.ctx["batches"])
        self.setup_period()

    def setup_period(self, parent=PARENT, child=None, dates=(DAY,)):
        ids=dict(parent_asin=parent,child_asin=child,category="ALL")
        n=1 if child else len(terms.focus.members(parent))
        self.data=dict(store_id=SHOP,release_id=self.ctx["release_id"],published_at=PUBLISHED,stage="preview",
            release_kind="focus",currency="USD",timezone="America/Los_Angeles",**ids,
            start_date=dates[0],end_date=dates[-1],child_count=n,expected_days=len(dates),last_closed=CLOSED,
            days=[dict(day=d,child_count=n,received_at=PUBLISHED,intraday=d==DAY,
                       channels={"SP":{"cost":Decimal("0.00")}}) for d in dates])
        self.products=dict(product={**ids,"campaign_id":None,"ad_group_id":None,"unassigned":False},
                           refs={},links={},blocked_days=set(),group_roster={},supplemental={})
        self.promoted={}
        self.meta=[]
        self.queries=[]
        self.archive_queries=[]
        for d in dates:
            product=receipt(d,"",91)
            self.meta.extend((product,receipt(d,"keyword",57),receipt(d,"target",26)))
            self.products["refs"][d]=ref(product)
            self.promoted[d]=dict(source="openapi",received_at=product[5],status="intraday" if d==DAY else "empty",
                                  rows=0,children=n,compared=0,different=0,positive_missing=0,
                                  product_cost=Decimal("0.00"),comparable_cost=None,report_cost=None)

    def transaction(self):
        return nullcontext()

    def execute(self,sql,args=None):
        if sql=="SELECT transaction_timestamp()":
            return SimpleNamespace(fetchone=lambda:(THROUGH,))
        if sql==HOLDS:
            self.assertEqual(args,(*SCOPE,self.data["start_date"],self.data["end_date"],PUBLISHED))
            self.archive_queries.append(args)
            return []  # No held historical files in this account fixture.
        self.assertEqual(sql,coverage._EMPTY_RECEIPTS)
        self.queries.append(args)
        self.assertEqual(args[:2],SCOPE[:2])
        self.assertEqual(args[2],[terms.ads.PRODUCT,terms.ads.QUERY])
        self.assertEqual(args[4:],(PUBLISHED,PUBLISHED,PROFILE,V3))
        self.assertNotIn("raw_payload",sql)
        self.assertNotIn("dwd_ad_search_term_daily",sql)
        self.assertNotIn("query_raw",sql)
        self.assertLess(sql.index("row_number() OVER"),sql.index("b.state='empty'"))
        for part in ("b.prior IS DISTINCT FROM b.received_at","b.source_kind='response'","b.page_count=1",
                     "b.expected_rows=0","p.total=0","p.observed_at=b.received_at","b.received_at<=b.verified_at",
                     "b.issues->'blocking'","NOT EXISTS (SELECT 1 FROM v6.ods_record"):
            self.assertIn(part,sql)
        return [row for row in self.meta if row[0] in args[3]]

    def read(self):
        before=len(self.archive_queries)
        result=public(coverage.read(self,self.ctx,self.data))
        self.assertEqual(len(self.archive_queries),before+1)
        self.assertEqual(result["archived_exceptions"],[])
        return result

    def test_f113_all_four_parents_show_both_empty_receipts_without_group_metrics(self):
        for parent,n in terms.focus.PAIRS.items():
            self.setup_period(parent)
            result=self.read()
            self.assertEqual(result["child_count"],len(n))
            card=result["days"][0]
            self.assertTrue(card["promotion"]["account_empty"])
            self.assertEqual(card["promotion"]["status"],"intraday")
            self.assertIsNone(card["promotion"]["report_cost"])
            self.assertIsNone(card["promotion"]["difference"])
            t=card["terms"]
            self.assertEqual((t["source"],t["received_at"],t["linked"],t["rows"],t["empty"],t["missing"]),
                             (None,None,0,None,0,0))
            self.assertEqual(t["account_receipt"],dict(source="openapi",state="empty",intraday=True,
                    keyword_received_at="2026-12-21T00:19:03-08:00",target_received_at="2026-12-21T00:19:34-08:00",
                    received_at="2026-12-21T00:19:34-08:00"))
            self.assertEqual(len(self.queries),1)
            self.assertEqual(self.groups.call_args.args[2],{})
            for raw in (PROFILE,self.meta[1][2],self.meta[2][2],"batch_id","scope_id","query_raw","account_rows"):
                self.assertNotIn(raw,str(result))
        self.native.assert_not_called()
        self.mcp.assert_not_called()

    def test_closed_and_intraday_can_be_checked_in_one_set_and_pin_private_sources(self):
        self.setup_period(parent=PARENT,child="B0QA000014",dates=(CLOSED,DAY))
        result=self.read()
        self.assertEqual(len(self.queries),1)
        self.assertEqual(self.queries[0][3],[CLOSED,DAY])
        self.assertEqual([d["terms"]["account_receipt"]["intraday"] for d in result["days"]],[False,True])
        self.assertEqual(self.read()["evidence_id"],result["evidence_id"])
        row=list(self.meta[-1]);row[2]=digest("replacement");self.meta[-1]=tuple(row)
        updated=self.read()
        self.assertNotEqual(updated["evidence_id"],result["evidence_id"])
        self.assertEqual(updated["days"],result["days"])

    def test_unknown_or_nonempty_shard_never_yields_account_term_evidence(self):
        for change in ("keyword","target","signature","other-date","cursor","after-publication","same-batch","scope"):
            with self.subTest(change=change):
                self.setup_period()
                row=list(self.meta[-1])
                if change in ("keyword","target"):
                    self.meta.pop(1 if change=="keyword" else 2)
                else:
                    if change=="signature":row[3]=digest("wrong")
                    if change=="other-date":row[6]["report_date"]=str(CLOSED)
                    if change=="cursor":row[6]["offset"]=0
                    if change=="after-publication":row[5]=PUBLISHED+timedelta(seconds=1)
                    if change=="same-batch":row[2]=self.meta[1][2]
                    if change=="scope":row[4]["profile_id"]="14"
                    self.meta[-1]=tuple(row)
                card=self.read()["days"][0]
                self.assertNotIn("account_receipt",card["terms"])
                self.assertTrue(card["promotion"]["account_empty"])
                self.assertIsNone(card["terms"]["rows"])

    def test_zero_subtotal_is_not_proof_of_empty_promotion(self):
        for patch_ref in (dict(source="extracted"),dict(rows=2,state="captured"),dict(contract_version="old"),
                          dict(scope_id=digest("other")),dict(batch_id=digest("different"))):
            self.setup_period()
            self.products["refs"][DAY]=replace(self.products["refs"][DAY],**patch_ref)
            card=self.read()["days"][0]
            self.assertNotIn("account_empty",card["promotion"])
            self.assertNotIn("account_receipt",card["terms"])
        self.setup_period()
        self.meta.pop(0)
        self.assertNotIn("account_receipt",self.read()["days"][0]["terms"])
        self.setup_period()
        self.products["blocked_days"].add(DAY)
        self.assertNotIn("account_receipt",self.read()["days"][0]["terms"])
        self.assertFalse(self.queries)

    def test_wrong_product_or_missing_authorization_never_reads_receipts(self):
        self.products["product"]["parent_asin"]="B0QA000032"
        with self.assertRaises(HTTPException):
            self.read()
        self.assertFalse(self.queries)
        self.assertFalse(self.archive_queries)
        self.setup_period(parent="B0ZZZZZZZZ")
        with self.assertRaises(HTTPException):
            self.read()
        self.assertFalse(self.queries)
        self.assertFalse(self.archive_queries)
