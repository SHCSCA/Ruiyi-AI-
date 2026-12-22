"""Synthetic two-day focus scope. Exercise product and group authorization together."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

from test_v6_focus_ad_scope import (CHILD,CID,DATES,FIRST,FOCUSED,GID,LAST,OUTSIDE,PARENT,PROFILE,
                                    SCOPE,seal,source)
import v6_campaigns as campaigns
import v6_mcp_terms as terms
import v6_product_terms as products
from v6_metrics import bounds
from v6_store import digest


def intraday(day):
    at=bounds(day)[0]+timedelta(minutes=40)
    return dict(seal(day),first_seen=at,last_seen=at)


class FocusLinkIntegrity(TestCase):
    def setUp(self):
        self.ctx=dict(FOCUSED,intraday=False,closed_through=LAST)
        self.db=SimpleNamespace(info=SimpleNamespace(dbname="ruiyi"),execute=self.execute)
        self.today=LAST+timedelta(days=1)
        self.refs={d:source(d) for d in DATES}
        self.reports={d:seal(d) for d in DATES}
        self.rows=[(d,CID,GID,True,[CHILD],[CHILD]) for d in DATES]
        self.scoped=[]
        self.listed=[]
        self.drills=[]
        self.term=("SP",CID,GID,"Exact term",1,1,FIRST,FIRST,"campaign","group",
                   100,2,Decimal("3.00"),1,Decimal(5),1,Decimal("1.5"),Decimal("60"),Decimal("1.67"))
        self.enterContext(patch("v6_focus.active",return_value=True))
        self.enterContext(patch("v6_lingxing_pg.bound",return_value=SCOPE))
        self.enterContext(patch.object(terms,"bound",return_value=SCOPE))
        self.enterContext(patch.object(products,"select_batches",side_effect=lambda db,ctx,a,b,*args:{
            (d,products.PRODUCT,""):v for d,v in self.refs.items() if a<=d<=b}))
        self.enterContext(patch("v6_mcp_product.selected",side_effect=lambda db,ctx,profile,a,b:{
            d:r for d,r in self.reports.items() if a<=d<=b}))
        self.enterContext(patch.object(terms,"_period",side_effect=lambda db,scope,dates:{
            d:(digest("terms"+str(d)),digest("manifest"+str(d)),bounds(d)[1],9,"ready") for d in dates}))

    def execute(self,sql,args=None):
        if sql==terms._SCHEMA:
            return SimpleNamespace(fetchone=lambda:(True,))
        if "clock_timestamp()" in sql:
            self.assertIn("America/Los_Angeles",sql)
            return SimpleNamespace(fetchone=lambda:(self.today,))
        if "WITH product_ads" in sql:
            self.scoped.append(args)
            dates={entry["day"] for k in ("native","mcp") for entry in json.loads(args.get(k,"[]"))}
            return [r for r in self.rows if str(r[0]) in dates and r[1]==args.get("campaign",r[1])
                    and r[2]==args.get("grp",r[2])]
        if "SELECT w.day,count(*)" in sql:
            keys=list(zip(args[0],args[2],args[3],strict=True))
            self.assertTrue(all(cid==CID and gid==GID for _,cid,gid in keys))
            return [(FIRST,1)] if (FIRST,CID,GID) in keys else []
        if "FROM aggregated WHERE" in sql:
            self.listed.append(args)
            rows=[(1,*self.term,[FIRST],["EXACT"],False)] if FIRST in args["days"] else [(0,None)]
            return SimpleNamespace(fetchall=lambda:rows)
        if sql==terms._DAILY:
            self.drills.append(args)
            return SimpleNamespace(fetchall=lambda:[(None,*self.term),(FIRST,*self.term)])
        raise AssertionError("unapproved SQL, target query or additional source")

    def read(self,*,first=FIRST,group=GID,campaign=CID,detail=None,pin=None,**filters):
        product=dict(parent_asin=PARENT,child_asin=CHILD,unassigned=False,category="ALL",
                     campaign_id=campaign,ad_group_id=group,search_mode="contains",**filters)
        return terms.read(self.db,self.ctx,first,LAST,ad_type="SP",campaign_id=campaign,group_id=group,
                          product=product,evidence_id=pin,term_id=detail,detail_date=LAST if detail else None)

    def guard(self):
        return campaigns.require_focus_group(self.db,self.ctx,PROFILE,CID,GID,FIRST,LAST)

    def denied(self,func):
        with self.assertRaises(HTTPException) as exc:
            func()
        self.assertEqual(exc.exception.status_code,403)

    def test_past_intraday_roster_never_proves_closed_terms_or_unlinked_targets(self):
        self.reports[LAST]=intraday(LAST)
        self.denied(self.guard)
        self.denied(lambda:self.read(first=LAST))
        report=self.read()
        self.assertEqual((report["status"],report["product"]["covered_days"]),("partial",1))
        self.assertEqual(self.listed[-1]["days"],[FIRST])
        card=report["days"][1]
        self.assertEqual((card["product_source"],card["product_status"],card["product_matched"]),
                         (None,"intraday_only",False))
        self.assertTrue(card["product_incomplete"])
        term,=report["items"]
        detail=self.read(detail=term["term_id"],pin=report["evidence_id"])
        self.assertEqual(self.drills[-1]["dates"],[FIRST])
        self.assertEqual((detail["targets"],detail["target_total"]),([],0))
        self.assertFalse(detail["items"][1]["linked"])
        self.assertIsNone(detail["items"][1]["metrics"])
        self.assertTrue(self.read(spend_min=0)["metric_filter_blocked"])
        self.assertEqual(self.read(spend_min=0,include_partial=True)["total"],1)

    def test_live_receipt_expires_at_real_pacific_midnight_even_with_a_pinned_release(self):
        self.reports[LAST]=intraday(LAST)
        self.today=LAST
        self.ctx.update(intraday=True,closed_through=FIRST,published=bounds(LAST)[0]+timedelta(hours=1))
        self.assertEqual(self.guard(),PROFILE)
        active=self.read()
        self.assertEqual(active["status"],"partial")
        self.assertTrue(active["days"][1]["product_intraday"])
        self.assertTrue(active["days"][1]["product_matched"])
        self.assertEqual(active["product"]["mcp_intraday_days"],1)
        self.today+=timedelta(days=1)
        self.denied(self.guard)
        with self.assertRaises(HTTPException) as changed:
            self.read(pin=active["evidence_id"])
        self.assertEqual(changed.exception.status_code,409)
        self.assertTrue(self.read()["days"][1]["product_incomplete"])

    def test_extracted_roster_requires_an_independent_complete_source(self):
        self.refs[LAST]=replace(source(LAST,"captured"),source="extracted")
        self.reports.pop(LAST)
        self.denied(self.guard)
        data=self.read()
        self.assertEqual(data["days"][1]["product_status"],"unprojected")
        self.assertEqual(data["product"]["covered_days"],1)
        self.assertTrue(data["days"][1]["product_incomplete"])
        self.reports[LAST]=intraday(LAST)
        self.denied(self.guard)
        self.reports[LAST]=seal(LAST)
        self.assertEqual(self.guard(),PROFILE)
        data=self.read()
        self.assertEqual(data["days"][1]["product_source"],"mcp")
        self.assertEqual(data["product"]["covered_days"],2)
        self.assertEqual(data["status"],"ready")
        self.assertNotIn("native",self.scoped[-1])

    def test_independent_closed_source_can_replace_stale_openapi_but_not_a_conflict(self):
        self.refs[LAST]=replace(source(LAST,"captured"),reason="intraday_as_of_release",
                                received_at=bounds(LAST)[0])
        self.reports.pop(LAST)
        self.denied(self.guard)
        self.reports[LAST]=seal(LAST)
        self.assertEqual(self.guard(),PROFILE)
        self.assertEqual(self.read()["days"][1]["product_source"],"mcp")
        self.refs[LAST]=source(LAST,"conflict")
        self.denied(self.guard)
        self.refs[LAST]=source(LAST,"captured")
        self.reports[LAST]=intraday(LAST)
        self.assertEqual(self.guard(),PROFILE)
        self.assertEqual(self.read()["days"][1]["product_source"],"openapi")

    def test_scope_veto_blocks_default_metric_filters_and_preserves_approved_days(self):
        for outside in (None,OUTSIDE):
            self.rows[1]=(LAST,CID,GID,False,[CHILD,outside],[CHILD])
            self.denied(self.guard)
            self.denied(lambda:self.read(first=LAST))
            result=self.read()
            self.assertEqual((result["status"],result["total"]),("partial",1))
            self.assertTrue(result["days"][1]["product_incomplete"])
            self.assertFalse(result["days"][1]["product_matched"])
            self.assertEqual(result["items"][0]["linked_dates"],[str(FIRST)])
            self.assertNotIn(OUTSIDE,str(result))
            self.assertTrue(self.read(orders_min=0)["metric_filter_blocked"])
            self.assertTrue(self.read(traffic="CLICKS_NO_ORDERS")["metric_filter_blocked"])

    def test_relevant_blocked_sibling_changes_signature_without_exposing_group_identity(self):
        healthy=self.read(group=None)
        self.rows.append((FIRST,CID,"99991",False,[CHILD,OUTSIDE],[CHILD]))
        changed=self.read(group=None)
        self.assertNotEqual(changed["evidence_id"],healthy["evidence_id"])
        self.assertEqual(changed["status"],"partial")
        self.assertTrue(changed["days"][0]["product_matched"])
        self.assertTrue(changed["days"][0]["product_incomplete"])
        self.assertEqual(changed["items"][0]["metrics"]["cost"],Decimal(3))
        self.assertNotIn(OUTSIDE,str(changed))
        self.assertNotIn("99991",str(changed["days"]))
        with self.assertRaises(HTTPException) as err:
            self.read(group=None,pin=healthy["evidence_id"])
        self.assertEqual(err.exception.status_code,409)
        self.assertEqual(self.read()["status"],"ready")

    def test_unrelated_groups_and_confirmed_empty_days_do_not_fake_gaps(self):
        self.rows=[self.rows[0],(FIRST,"400","901",False,[None,OUTSIDE],None)]
        self.reports[LAST]=dict(seal(LAST),row_count=0,active_rows=0)
        data=self.read(campaign=None,group=None,clicks_min=0)
        self.assertEqual((data["status"],data["total"]),("ready",1))
        self.assertFalse(any(d.get("product_incomplete") for d in data["days"]))
        self.assertEqual((data["product"]["covered_days"],data["product"]["matched_days"]),(2,1))
        self.assertEqual(data["days"][1]["product_status"],"empty")
