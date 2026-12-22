"""Campaign-only supplement through the existing SP gates. No network or database."""
from datetime import timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

import test_v6_focus_settings as adapter
import test_v6_focus_timing as fixture
import v6_focus_settings as settings
import v6_focus_timing as timing
from v6_metrics import bounds
from v6_store import digest


DAY=adapter.PRIOR
LO,HI=bounds(DAY)
H=timedelta(hours=1)
SEC=timedelta(seconds=1)
SCOPE,CID,GID=adapter.SCOPE,adapter.CID,adapter.GID


class StandaloneTiming(TestCase):
    def setUp(self):
        self.case=adapter.Settings()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.enterContext(patch.multiple(fixture,SCOPE=SCOPE,CID=CID,GID=GID))
        self.ctx=self.case.ctx
        self.ctx.update(effective_day=DAY)
        self.guard=self.enterContext(patch.object(timing.campaigns,"require_focus_group",return_value=SCOPE[2]))
        self.installed=True
        self.pages=fixture.round_rows(LO+3*H)[1]
        last=self.pages[-1]
        self.ref=(DAY,last[9],last[10],last[0],last[10]+SEC,adapter.RELEASE-1,LO+H)
        self.runs=[]
        self.original=self.case.execute
        self.sql=self.enterContext(patch.object(self.case,"execute",side_effect=self.query))

    def query(self,sql,args=None):
        if sql=="SELECT clock_timestamp()":
            return SimpleNamespace(fetchone=lambda:(HI+timedelta(days=2),))
        if sql==timing._INSTALLED:
            return SimpleNamespace(fetchone=lambda:(self.installed,))
        if sql==timing._SUPPLEMENT_DAY:
            self.assertEqual(args,(self.ctx["scope_id"],*SCOPE,DAY,DAY,self.ctx["release_id"],
                                   self.ctx["published"],CID))
            for condition in ("s.release_id<%s","s.verified_at<=%s","a.campaign_id=%s","t.capture_id=s.capture_id"):
                self.assertIn(condition,sql)
            return SimpleNamespace(fetchall=lambda:[self.ref] if self.ref else [])
        if sql==settings._TEMPLATE_DAY:
            return SimpleNamespace(fetchall=lambda:[])
        if sql==timing.pulse._HOUR_PAGES:
            return iter(r for records,_ in self.runs for r in records)
        if sql==timing._OBSERVATIONS:
            self.assertIn("a.raw_payload=(p.body",sql)
            self.assertIn("sha256(r.content)",sql)
            self.assertEqual(args[:-1],(*SCOPE,fixture.CAMPAIGN,DAY,DAY,LO,HI,SCOPE[0],CID))
            if self.ref and args[-1]==[self.ref[3]]:
                return iter(self.pages)
            return iter(p for _,pages in self.runs for p in pages if p[0] in args[-1])
        return self.original(sql,args)

    def read(self):
        return timing.read(self.case,self.ctx,SCOPE[2],CID,GID,DAY)

    def test_single_snapshot_has_no_hour_or_log_credit_and_preserves_the_campaign_page_time(self):
        data=self.read()
        self.assertEqual((data["status"],data["covered_hours"],data["observed_hours"]),("partial",0,0))
        self.assertEqual(data["expected_hours"],24)
        row,=data["observations"]
        self.assertEqual((row["page"],row["phase"],row["is_open_hour"]),(2,"snapshot",False))
        self.assertEqual(row["observed_at"],"2026-12-19T03:00:02-08:00")
        self.assertEqual(row["templates"][0]["base_bid"],"0.33")
        for private in ("receipt_id",self.ref[1],self.ref[3],SCOPE[2],fixture.template()["uuid"],"raw_payload"):
            self.assertNotIn(private,str(data))
        self.ctx["published"]=LO+3*H+30*SEC
        data=self.read()
        self.assertEqual((data["expected_hours"],data["covered_hours"]),(3,0))
        self.assertTrue(data["observations"][0]["is_open_hour"])

    def test_setting_request_checks_the_same_day_and_original_without_synthesizing_a_rule(self):
        pin=self.case.payload()["evidence_id"]
        reply=self.case.payload(include_timing=1,evidence_id=pin)
        binding=reply["timing_binding"]
        self.assertEqual((binding["phase"],binding["status"],binding["source"]),("snapshot","partial","lingxing-mcp"))
        self.assertIsNone(binding["rule_definition"])
        self.assertEqual(binding["received_at"],self.read()["observations"][0]["observed_at"])
        self.assertEqual(binding["templates"],self.read()["observations"][0]["templates"])
        self.assertNotIn(self.ref[1],str(binding))
        self.assertEqual(self.case.get(include_timing=1,evidence_id=digest("stale")).status_code,409)
        self.installed=False
        self.assertIsNone(self.case.payload(include_timing=1,evidence_id=pin)["timing_binding"])

    def test_wrong_version_day_or_unverified_capture_never_reaches_the_campaign(self):
        ref=self.ref
        for index,invalid in ((0,adapter.DAY),(1,digest("other page")),(2,LO),(3,digest("other capture")),
                              (4,self.ctx["published"]+SEC),(4,HI),(5,adapter.RELEASE),(5,adapter.RELEASE+1),
                              (6,ref[2]+SEC)):
            self.ref=(*ref[:index],invalid,*ref[index+1:])
            with self.subTest(index=index):
                self.assertEqual(self.read()["observations"],[])
        self.ref=ref
        self.ctx["manifest_sha256"]=digest("other version")
        self.assertEqual(self.read()["observations"],[])

    def test_every_page_is_required_and_corrupt_sibling_data_never_grants_access(self):
        original=self.pages
        for column,value in ((13,False),(9,digest("wrong receipt")),(2,3),(3,401),(8,201),
                             (1,dict(original[0][1],campaign_id=[CID])),(12,{}),(14,[[CID,digest("x")]])):
            p=original[0]
            self.pages=[(*p[:column],value,*p[column+1:]),original[1]]
            with self.subTest(column=column):
                self.assertEqual(self.read()["observations"],[])
        for pages in (original[:1],original[1:],original+original[:1],original[::-1]):
            self.pages=pages
            self.assertEqual(self.read()["observations"],[])

    def test_complete_runs_keep_original_slots_and_old_environment_needs_no_supplement(self):
        self.runs=[fixture.round_rows(LO)]
        evidence=self.read()
        self.assertEqual([x["phase"] for x in evidence["observations"]],["snapshot","hour"])
        self.assertEqual((evidence["observed_hours"],evidence["covered_hours"]),(1,1))
        self.runs.append(fixture.round_rows(LO+3*H+SEC*30))
        good=self.read()
        self.assertEqual([x["phase"] for x in good["observations"]],["hour","hour"])
        self.installed=False
        self.sql.reset_mock()
        self.assertEqual(self.read(),good)
        self.assertFalse(any(c.args[0]==timing._SUPPLEMENT_DAY for c in self.sql.call_args_list))

    def test_authorization_precedes_supplement_reads(self):
        self.guard.side_effect=HTTPException(403)
        with self.assertRaises(HTTPException):
            self.read()
        self.sql.assert_not_called()
        self.guard.assert_called_once_with(self.case,self.ctx,SCOPE[2],CID,GID,DAY,DAY,
                                          ad_type="SP",campaign_wide=True)
