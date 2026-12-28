"""Read-only decisions using the cost check's real channel and projection logic."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_v6_ad_cost_check as fixture
import v6_intraday_check as check
from v6_metrics import InvalidEvidence, PT
from v6_store import digest


UTC=timezone.utc
SECOND=timedelta(seconds=1)
HOUR=timedelta(hours=1)
DAY=timedelta(days=1)
SCOPE=(fixture.STORE,fixture.SID,fixture.sp.PROFILE)
D=Decimal


class IntradayCheck(unittest.TestCase):
    def setUp(self):
        self.case=fixture.CostCheck("test_day_scope_amounts_and_times")
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.db=self.case.db
        self.ctx=self.case.ctx
        self.guard=True
        self.reads=[]
        self.seals={}
        base_query=self.db.execute.side_effect
        def execute(sql,args=None):
            self.reads.append((sql,args))
            if sql==check._SNAPSHOT:
                return SimpleNamespace(fetchone=lambda:(self.guard,))
            if sql==check._CLOCK:
                return SimpleNamespace(fetchone=lambda:(self.finished,))
            for key,t in check._TABLES.items():
                if "FROM lx_source."+t in sql:
                    self.assertEqual(args,(*SCOPE,self.day))
                    self.assertIn("ORDER BY last_seen DESC,sealed_at DESC,capture_id DESC LIMIT 2",sql)
                    return SimpleNamespace(fetchall=lambda:self.seals[key])
            return base_query(sql,args)
        self.db.execute.side_effect=execute
        self.setup_day(fixture.AT)
        self.enterContext(patch.object(check.costs,"connect",side_effect=AssertionError("no new connection")))

    def setup_day(self,at):
        self.at=at
        self.day=at.astimezone(PT).date()
        self.now=self.finished=at+20*SECOND
        self.ctx.update(first=self.day,last=self.day,closed_through=self.day-DAY,intraday=True,
                        published=at+2*SECOND,batches={self.day:fixture.BATCH})
        self.case.product[1:3]=[at,at+SECOND]
        self.case.sp.clear()
        self.case.brands.clear()
        self.report("sp",at+4*SECOND)
        self.report("brand",at+6*SECOND)

    def report(self,key,stamp):
        cap=digest("private-synthetic-"+key)
        batch=dict(fixture.sp.seal(self.day,3,live=True),capture_id=cap,first_seen=stamp,last_seen=stamp)
        if key=="sp":
            self.case.sp[self.day]=batch
        else:
            self.case.brands[self.day]=batch
            self.case.campaigns=[(cap,*row[1:]) for row in self.case.campaigns]
        self.seals[key]=[(cap,stamp,stamp,stamp+SECOND,"checked",3)]

    def read(self,**overrides):
        return check.inspect_today(self.db,overrides.get("ctx",self.ctx),overrides.get("scope",SCOPE),
                                   overrides.get("now",self.now))

    def match(self):
        self.case.product[9:]=[D("1141.4700"),D("100"),D("48.79"),None]

    def test_different_channels_use_the_pinned_store_day_and_no_new_connection(self):
        out=self.read()
        self.assertEqual((out["status"],out["day"],out["product_at"]),("mismatch",self.day,self.at))
        self.assertEqual(out["different_channels"],["SP","SB","SBV"])
        self.assertEqual([r["difference"] for r in out["channels"]],[D("-221.11"),D("-73.13"),D("12.88")])
        self.assertTrue(all(isinstance(r["report_cost"],D) for r in out["channels"]))
        self.assertEqual(set(out["reports"]),{"sp","brand"})
        for key,rows in self.seals.items():
            self.assertEqual(out["reports"][key],dict(capture_id=rows[0][0],last_seen=rows[0][2]))
        self.case.ctx_read.assert_called_once_with(self.db,SCOPE[0])
        self.case.binding.assert_called_once_with(self.db)
        for select in (self.case.selected,self.case.brand_read):
            select.assert_called_once_with(self.db,self.ctx,SCOPE[2],self.day,self.day)
        for sql,_ in self.reads:
            self.assertRegex(sql.strip(),r"^(WITH|SELECT)\b")
            self.assertNotRegex(sql.lower(),r"\b(update|insert|delete|alter|grant|truncate|call|copy|advisory)\b")
        self.assertEqual(self.reads[-1][0],check._CLOCK)

    def test_equal_and_opposite_gaps_remain_distinct_and_no_sd_dependency(self):
        self.match()
        self.assertEqual(self.read()["status"],"matched")
        self.case.product[9]+=D("0.000001")
        self.case.product[10]-=D("0.000001")
        out=self.read()
        self.assertEqual(out["status"],"mismatch")
        self.assertEqual(out["different_channels"],["SP","SB"])
        self.assertEqual(sum(r["difference"] for r in out["channels"]),D(0))
        self.match()
        self.case.ads[-1]=self.case.product[9]=D("0.00")
        self.case.product[12]=D("999.99")
        self.assertEqual(self.read()["status"],"matched")

    def test_earlier_ad_capture_still_detects_a_real_same_hour_difference(self):
        self.setup_day(fixture.AT+10*SECOND)
        for key in ("sp","brand"):
            for lag in (-SECOND,timedelta(0)):
                self.report(key,self.at+lag)
                self.assertEqual(self.read()["reason"],"report_not_newer")
                self.assertEqual(self.read()["status"],"mismatch")
            self.report(key,self.at+3*SECOND)
        self.match()
        self.report("brand",self.at-SECOND)
        self.assertEqual(self.read()["status"],"matched")
        self.case.product[9]+=D("1")
        self.assertEqual(self.read()["status"],"mismatch")
        self.case.product[11]+=D("1")
        self.assertEqual(self.read()["status"],"mismatch")

    def test_current_hour_latest_seal_required_including_both_fall_back_hours(self):
        self.report("sp",self.at-SECOND)
        self.assertEqual(self.read()["reason"],"stale_report")
        self.setup_day(datetime(2026,11,1,9,12,tzinfo=UTC))
        first=(self.at-HOUR).astimezone(PT)
        second=self.at.astimezone(PT)
        self.assertEqual(first.hour,second.hour)
        self.assertNotEqual(first.utcoffset(),second.utcoffset())
        self.report("brand",first)
        self.assertEqual(self.read(now=self.now.astimezone(PT))["reason"],"stale_report")
        self.report("brand",self.at+3*SECOND)
        self.assertEqual(self.read()["status"],"mismatch")
        self.finished=self.now+HOUR
        self.assertEqual(self.read()["reason"],"hour_changed")
        self.assertEqual(self.read(now=self.finished)["reason"],"stale_product")
        self.setup_day(datetime(2026,3,8,10,0,tzinfo=UTC))
        self.report("sp",self.at-SECOND)
        self.assertEqual(self.read()["reason"],"stale_report")

    def test_midnight_and_rollover_do_not_reuse_the_previous_release(self):
        self.setup_day(datetime(2026,12,16,7,58,tzinfo=UTC))
        self.finished=datetime(2026,12,16,8,tzinfo=UTC)
        self.assertEqual(self.read()["reason"],"hour_changed")
        out=self.read(now=self.finished)
        self.assertEqual((out["status"],out["day"],out["reason"]),("waiting",self.day+DAY,"awaiting_today"))
        self.assertIsNone(out["product_at"])
        self.assertEqual(out["channels"],[])
        self.assertEqual(out["reports"],{})

    def test_pending_partial_empty_unknown_or_missing_is_not_a_match(self):
        d=self.day
        sp,brand=fixture.sp,fixture.brand
        for key,payload in [
            ("sp",None),("brand",None),
            ("sp",sp.seal(d,0,live=True)),
            ("sp",sp.pending(d,sp.identity(),live=True)),
            ("brand",sp.pending(d,brand.entity(),live=True)),
            ("sp",sp.partial(d,sp.conversion(),sp.priced(child=None,cost="920.36"))),
            ("brand",brand.partial(d,brand.exposure(),brand.priced("82")))]:
            self.setup_day(fixture.AT)
            selected=self.case.sp if key=="sp" else self.case.brands
            selected.clear()
            if payload:
                selected[d]=dict(payload,first_seen=self.at+SECOND,last_seen=self.at+SECOND)
            out=self.read()
            self.assertEqual((out["status"],out["reason"]),("waiting","incomplete_reports"))
            self.assertEqual(out["reports"],{})
        self.setup_day(fixture.AT)
        self.case.product[9]=None
        self.assertEqual(self.read()["status"],"waiting")
        self.case.product[9]=D(0)
        self.case.campaigns[-1]=(self.seals["brand"][0][0],*brand.row(d,"3",kind="MIXED",cost="0.01",ordinal=4)[1:])
        self.assertEqual(self.read()["channels"][1]["status"],"unsplit")

    def test_reject_scope_version_transaction_wrong_day_and_future_time(self):
        for patch_values in ({"stage":"verified"},{"sid":0},{"store_id":"OTHER"},{"scope_id":"x"},
                             {"release_id":888},{"batches":{self.day:digest("wrong")}}):
            with self.assertRaises(InvalidEvidence):
                self.read(ctx={**self.ctx,**patch_values})
        with self.assertRaises(InvalidEvidence):
            self.read(scope=(*SCOPE[:2],"88"))
        with self.assertRaises(InvalidEvidence):
            self.read(now=self.now.replace(tzinfo=None))
        self.guard=False
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.guard=True
        self.db.info.dbname="other"
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.db.info.dbname=check.DATABASE
        self.report("sp",self.now+SECOND)
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.setup_day(fixture.AT)
        self.case.product[1]=self.at-DAY
        with self.assertRaises(InvalidEvidence):
            self.read()

    def test_reject_unsealed_ambiguous_or_malformed_report_and_product_evidence(self):
        original=deepcopy(self.seals)
        for key in self.seals:
            row=original[key][0]
            for changed in ([],[row,row],[(row[0],row[1],row[2],self.now+SECOND,*row[4:])],
                            [(*row[:4],"empty",0)],[(row[0],self.at,self.at,row[3],*row[4:])]):
                self.seals[key]=changed
                with self.assertRaises(InvalidEvidence):
                    self.read()
            self.seals[key]=original[key]
        self.case.product[8]=False
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.case.product[8]=True
        self.case.ads[1]=1
        with self.assertRaises(InvalidEvidence):
            self.read()
