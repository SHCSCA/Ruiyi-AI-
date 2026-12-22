"""Batch template evidence for already authorized SP campaign rows, entirely offline."""
from copy import deepcopy
from datetime import date,timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

from psycopg import ProgrammingError

import test_v6_focus_timing as fixture
from test_v6_timing_routes import template
import v6_focus_timing as view
from v6_metrics import bounds
from v6_release import manifest_hash
from v6_store import digest


DAY=fixture.DAY
CID,SIBLING,SCOPE=fixture.CID,fixture.SIBLING,fixture.SCOPE
LO,HI=bounds(DAY)
H,SEC=timedelta(hours=1),timedelta(seconds=1)
VERSION=view.focus.MIN_RELEASE+20


class DirectoryTiming(TestCase):
    def setUp(self):
        self.enterContext(patch.object(view.focus,"independent",return_value=True))
        self.db=MagicMock()
        self.db.info.dbname=view.DATABASE
        self.db.execute.side_effect=self.query
        self.ctx=dict(fixture.CTX,release_kind="focus",effective_day=DAY,first=DAY,last=DAY,
                      release_id=VERSION,scope_id=view.focus.data_scope(SCOPE[1]),published=HI,
                      batches={DAY:digest("product")})
        self.ctx["manifest_sha256"]=manifest_hash("preview",SCOPE[0],self.ctx["scope_id"],self.ctx["batches"])
        self.runs=[]
        self.rows={}
        self.refs=[]
        self.ids={CID,SIBLING}
        self.installed=True
        self.fail=False
        self.now=HI+H
        self.requests=[]

    def query(self,sql,args=None):
        if sql=="SELECT clock_timestamp()":
            return SimpleNamespace(fetchone=lambda:(self.now,))
        if sql==view._INSTALLED:
            return SimpleNamespace(fetchone=lambda:(self.installed,))
        if sql==view.pulse._HOUR_PAGES:
            self.assertEqual(args,(*SCOPE,DAY,DAY,LO,HI,self.ctx["published"]))
            return iter(row for run in self.runs for row in run)
        if sql==view._DIRECTORY_SUPPLEMENT:
            self.assertEqual(args,(self.ctx["scope_id"],*SCOPE,DAY,VERSION,self.ctx["published"]))
            for field in ("s.release_id<%s","s.verified_at<=%s","m.last_day=s.report_day",
                          "c.capture_id=s.capture_id","t.capture_id=s.capture_id"):
                self.assertIn(field,sql)
            return SimpleNamespace(fetchall=lambda:self.refs)
        if sql==view._DIRECTORY_PAGES:
            if self.fail:
                raise ProgrammingError("private query")
            self.assertIn("a.raw_payload=(p.body",sql)
            self.assertIn("a.campaign_id=ANY(%s::text[])",sql)
            self.assertEqual(args[:-2],(*SCOPE,view.CAMPAIGN,DAY,DAY,LO,HI,SCOPE[0]))
            self.assertEqual(args[-2],sorted(self.ids))
            self.requests.append(args[-1])
            return iter((*page[:-1],[r for r in page[-1] if r[0] in args[-2]]) for page in self.rows[args[-1]])
        raise AssertionError(sql)

    def add(self,at,*,supplement=False,**kwargs):
        run,pages=fixture.round_rows(at,**kwargs)
        capture=pages[0][0]
        if supplement:
            first,last=pages[0][4:6]
            self.refs.append((DAY,capture,last+2*SEC,VERSION-1,LO,first,last,last+SEC))
        else:
            self.runs.append(run)
        rows=[]
        for page in pages:
            identity=page[14][0][0]
            fields=deepcopy(page[-1] or fixture.FIELDS)
            if identity==SIBLING:
                fields.update(serving_status="CAMPAIGN_OUT_OF_BUDGET",service_status=None)
            rows.append((*page[:15],[[identity,page[-2] or 1,fields]]))
        self.rows[capture]=rows
        return rows

    def read(self):
        return view.directory_templates(self.db,self.ctx,SCOPE,DAY,self.ids)

    def bindings(self):
        return view.directory_bindings(self.db,self.ctx,SCOPE,DAY,self.ids)

    def test_single_template_binding_identity_and_observed_fields_are_row_scoped(self):
        pages=self.add(LO+H,supplement=True)
        first,second=(p[-1][0][2] for p in pages)
        first.update(name="广告甲",daily_budget="1.00",budget="1")
        second.update(campaign_name="广告乙",daily_budget=None,budget="3.05")
        result=self.bindings()
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.db.execute.call_count,5)
        key=result[CID]["template_key"]
        self.assertRegex(key,r"^[0-9a-f]{64}$")
        self.assertEqual(result[CID],dict(
            template_key=key,name="工作时段",campaign_name="广告乙",base_budget="5.00",daily_budget="3.05",
            observed_at="2026-12-15T01:00:02-08:00",serving_status="CAMPAIGN_STATUS_ENABLED",phase="snapshot",
            start_date="2026-11-01 00:00:00",end_date="2026-12-31 23:59:59",timezone="America/Los_Angeles",
            template_fields=dict(base_value_type=1,range_type=1,base_strategy=0,base_bid="0.33",
                                  base_top_percentage="32",base_product_page_percentage="21",
                                  base_rest_search_percentage=None),
            template_type=2,status=1,is_valid=1))
        self.assertEqual(result[SIBLING]["daily_budget"],"1.00")
        self.assertEqual(result[SIBLING]["observed_at"],"2026-12-15T01:00:01-08:00")
        self.assertEqual(result[SIBLING]["campaign_name"],"广告甲")
        self.assertEqual(result[SIBLING]["template_key"],key)
        first["templates"]=[template(name="模板改名")]
        self.assertEqual(self.bindings()[SIBLING]["template_key"],key)
        first["templates"]=[template(uid="a-different-template")]
        self.assertNotEqual(self.bindings()[SIBLING]["template_key"],key)
        observation=dict(view._snapshot(SCOPE,CID,second),phase="snapshot",observed_at=result[CID]["observed_at"])
        self.assertNotEqual(view._binding((*SCOPE[:2],"45"),second,observation,
                                          view._directory_card(observation))["template_key"],key)
        self.assertNotIn("template_key",self.read()[CID])

    def test_hourly_binding_never_repairs_contradictory_or_invalid_amounts(self):
        pages=self.add(LO+H)
        fields=pages[1][-1][0][2]
        for daily,amount,expected in (("1.20","1.2","1.20"),(None,"1.00","1.00"),("",0,"0"),
                                      ("0.00",None,"0.00"),("1.00","10",None),("broken","1",None),
                                      ("3","--",None),(None,None,None)):
            fields.update(daily_budget=daily,budget=amount)
            row=self.bindings()[CID]
            self.assertEqual(row["daily_budget"],expected)
            self.assertEqual((row["phase"],row["base_budget"]),("hour","5.00"))
        fields.update(budget_type="lifetime")
        self.assertNotIn(CID,self.bindings())
        self.add(LO+2*H,present=False,phase="refresh")
        self.assertEqual(set(self.bindings()),{SIBLING})

    def test_corrupt_campaign_and_template_labels_never_disclose_sensitive_fields(self):
        self.enterContext(patch.object(view.focus,"active",return_value=True))
        pages=self.add(LO+H,supplement=True)
        fields=pages[1][-1][0][2]
        fields.update(operator_name="PrivateAgent",campaign_name="PrivateAgent 曾经编辑",
                      daily_budget=None,budget=SCOPE[2])
        fields["templates"]=[template(name="PrivateAgent 模板")]
        row=self.bindings()[CID]
        self.assertIsNone(row["campaign_name"])
        self.assertIsNone(row["name"])
        self.assertIsNone(row["daily_budget"])
        for text in (template()["uuid"],SCOPE[2],"https://private.invalid","<script>","PrivateAgent"):
            fields.update(name=text,campaign_name=None)
            fields["templates"]=[template(name=text)]
            row=self.bindings()[CID]
            self.assertIsNone(row["campaign_name"])
            self.assertIsNone(row["name"])
            self.assertNotIn(text,str(row))
        fields.update(name="广告 B0ZZZZZZZZ",campaign_name=None)
        fields["templates"]=[template(name="分时 B0ZZZZZZZZ")]
        row=self.bindings()[CID]
        self.assertNotIn("B0ZZZZZZZZ",str(row))
        self.assertIn("[受限商品]",row["campaign_name"])
        fields.update(name="广告",campaign_name="另一条")
        self.assertIsNone(self.bindings()[CID]["campaign_name"])
        self.ids={SIBLING}
        self.assertEqual(set(self.bindings()),{SIBLING})

    def test_supplement_two_page_observations_one_query_exact_time_no_group_or_template_data(self):
        self.add(LO+H-2*SEC,supplement=True)
        data=self.read()
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.db.execute.call_count,5)
        self.assertEqual(data[CID],dict(phase="snapshot",source="lingxing-mcp",base_budget="5.00",
            observed_at="2026-12-15T01:00:00-08:00",serving_status="CAMPAIGN_STATUS_ENABLED"))
        self.assertEqual(data[SIBLING]["serving_status"],"CAMPAIGN_OUT_OF_BUDGET")
        self.assertEqual(data[SIBLING]["observed_at"],"2026-12-15T00:59:59-08:00")
        self.ids={CID}
        self.assertEqual(self.read(),{CID:data[CID]})
        self.ids={str(i) for i in range(1,201)}
        self.assertEqual(self.read(),{SIBLING:data[SIBLING]})
        self.assertEqual(len(self.requests),3)

    def test_latest_report_cannot_revive_missing_or_damaged_observation(self):
        self.add(LO+H)
        latest=self.add(LO+2*H,phase="refresh",present=False)
        self.assertEqual(set(self.read()),{SIBLING})
        self.assertEqual(self.read()[SIBLING]["phase"],"refresh")
        self.assertEqual(set(self.requests),{latest[0][0]})
        self.runs[-1][-1]=(*self.runs[-1][-1][:-1],False)
        self.assertEqual(self.read(),{})

    def test_hour_precedes_supplement_in_its_slot_and_later_supplement_can_replace_prior_hour(self):
        self.add(LO+H)
        self.add(LO+2*H,supplement=True)
        self.assertEqual(self.read()[CID]["phase"],"snapshot")
        self.add(LO+2*H-SEC*2)
        self.assertEqual(self.read()[CID]["phase"],"hour")
        self.installed=False
        self.assertEqual(self.read()[CID]["phase"],"hour")
        self.add(LO+2*H-SEC*2,nonce="conflict")
        self.assertEqual(self.read(),{})

    def test_unknown_or_conflicting_template_cannot_use_an_older_value_or_hide_peer(self):
        self.add(LO)
        pages=self.add(LO+H,supplement=True)
        for delta in (dict(channel="hsa"),dict(state="paused"),dict(budget_type="lifetime"),
                      dict(templates=[]),dict(templates=[template(),template(uid="other")]),
                      dict(templates=[template(type=1)]),dict(templates=[template(status=0)]),
                      dict(templates=[template(is_valid=0)]),dict(templates=[template(value=None)]),
                      dict(templates=[template(timezone="UTC")]),dict(templates=[template(value="8")]),
                      dict(templates=[template(effective_time={"from":"2026-12-15 03:00:00",
                                                               "to":"2026-12-20 22:00:00"})])):
            pages[1][-1][0][2]=dict(fixture.FIELDS,**delta)
            with self.subTest(fields=delta):
                self.assertEqual(set(self.read()),{SIBLING})
        pages[1][-1][0][2]=dict(fixture.FIELDS,service_status="CAMPAIGN_PAUSED")
        self.assertIsNone(self.read()[CID]["serving_status"])

    def test_all_page_hashes_ordinals_and_duplicates_are_mandatory(self):
        rows=self.add(LO+H,supplement=True)
        self.ids={CID}
        original=deepcopy(rows)
        for index,bad in ((0,digest("other")),(3,9),(4,LO),(7,3),(9,digest("other")),
                          (12,{}),(13,False),(14,[[SIBLING,"bad"]])):
            p=original[0]
            rows[0]=(*p[:index],bad,*p[index+1:])
            with self.subTest(index=index):
                self.assertEqual(self.read(),{})
        rows[:]=deepcopy(original)
        rows[1][-1].append(deepcopy(rows[1][-1][0]))
        self.assertEqual(self.read(),{})
        rows[:]=deepcopy(original)
        rows[1][-1][0][1]=4
        self.assertEqual(self.read(),{})
        rows[:]=original[1:]
        self.assertEqual(self.read(),{})

    def test_reject_wrong_version_store_day_or_cutoff_and_archive_db_error(self):
        self.add(LO+H,supplement=True)
        ref=self.refs[0]
        for i,bad in ((0,DAY-timedelta(days=1)),(2,HI),(3,VERSION),(4,HI),(5,LO),(7,HI)):
            self.refs[0]=(*ref[:i],bad,*ref[i+1:])
            self.assertEqual(self.read(),{})
        self.refs[0]=ref
        self.fail=True
        self.assertEqual(self.read(),{})
        self.fail=False
        self.ctx["published"]=LO+H
        self.assertEqual(self.read(),{})
        self.ctx["published"]=HI+2*H
        self.assertEqual(self.read(),{})
        self.ctx["published"]=HI
        self.db.execute.reset_mock()
        for ids in ({SCOPE[2]},set(),{CID,"0"},[CID],{str(i) for i in range(1,202)}):
            self.assertEqual(view.directory_templates(self.db,self.ctx,SCOPE,DAY,ids),{})
        self.ctx["manifest_sha256"]=digest("forged")
        self.assertEqual(self.read(),{})
        self.db.execute.assert_not_called()
