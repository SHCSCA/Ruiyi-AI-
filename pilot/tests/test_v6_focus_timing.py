"""Synthetic page ledger for single-day pilot SP observations. No DB or network."""
from copy import deepcopy
from datetime import date,timedelta,timezone
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

from fastapi import HTTPException
from psycopg import ProgrammingError

from test_v6_timing_routes import template
from v6_metrics import bounds
import v6_focus_timing as view
from v6_lingxing_read import request,CAMPAIGN,LOG
from v6_store import canonical,digest


DAY=date(2026,12,15)
H=timedelta(hours=1)
SECOND=timedelta(seconds=1)
SCOPE=("GOTONOVO-US",17,"991122334455")
CID="93000000000013"
GID="901"
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",release_id=1000000001)
SIBLING="71"
FIELDS=dict(channel="sp",state="enabled",serving_status="CAMPAIGN_STATUS_ENABLED",
            service_status="CAMPAIGN_STATUS_ENABLED",budget="10.00",daily_budget="10.00",
            budget_type="daily",base="5.00",templates=[template()],top=30,product=10,rest=None,
            adjustments=[dict(predicate="placementTop",percentage=30),
                         dict(predicate="placementProductPage",percentage=10),
                         dict(predicate="placementRestOfSearch",percentage=0),
                         dict(predicate="siteAmazonBusiness",percentage=5)])


def round_rows(at,*,phase="hour",fields=None,day=None,present=True,error=None,nonce="a"):
    day=day or at.astimezone(view.PT).date()
    fields=deepcopy(fields or FIELDS)
    roster=[[SIBLING],[CID]] if present else [[SIBLING]]
    ids=sum(roster,[])
    received=at+(len(roster)+2)*SECOND
    key=str(at)+phase+nonce
    header=(key,day,phase,at,received,received+SECOND,len(ids),1,0,0,len(roster)+2,error,None)
    results=[]
    snapshots=[]
    since=at
    for order,(tool,counts,extra) in enumerate((
        (CAMPAIGN,[len(v) for v in roster],dict(ads_strategy=["TimingTactics"])),
        (LOG,[0],dict(operate_type=["budget"],module_name=["TimingTactics"],campaign_id=ids)),
        (LOG,[0],dict(operate_type=["bid"]))),1):
        pages=[]
        trace=[]
        for page_no,count in enumerate(counts,1):
            since+=SECOND
            stamp=since.astimezone(timezone.utc).isoformat()
            query=request(tool,SCOPE[2],day,day,page=page_no,**extra)
            filters={k:v for k,v in query.items() if k!="page"}
            sha=digest(canonical([key,order,page_no]))
            attrs=dict(at=stamp,query=query)
            oid=digest(canonical([SCOPE[0],"lingxing-mcp",tool,sha,attrs]))
            pages.append((page_no,count,oid,since,sha,attrs))
            trace.append([stamp,sha])
        capture=digest(canonical([*SCOPE,tool,filters,trace]))
        lo,hi=pages[0][3],pages[-1][3]
        for p,no,oid,seen,sha,attrs in pages:
            results.append((*header,order,capture,tool,filters,sum(counts),len(pages),lo,hi,
                            p,no,oid,seen,sha,attrs["at"],True))
            if tool!=CAMPAIGN:
                continue
            names=[[v,digest(canonical([v]))] for v in roster[p-1]]
            target=CID in roster[p-1]
            snapshots.append((capture,filters,len(pages),sum(counts),lo,hi,"checked",
                              p,no,oid,seen,sha,attrs,True,names,2 if target else None,fields if target else None))
    return results,snapshots


class Timing(TestCase):
    def setUp(self):
        self.guard=self.enterContext(patch.object(view.campaigns,"require_focus_group",return_value=SCOPE[2]))
        self.enabled=self.enterContext(patch.object(view.focus,"active",return_value=True))
        self.db=MagicMock()
        self.db.info.dbname=view.DATABASE

    def read(self,*runs,day=DAY,now=None,fail=False):
        lo,hi=bounds(day)
        now=now or hi+SECOND
        def execute(sql,args=None):
            if "clock_timestamp()" in sql:
                return SimpleNamespace(fetchone=lambda:(now,))
            if sql==view.pulse._HOUR_PAGES:
                self.assertEqual(args,(*SCOPE,day,day,lo,hi,now))
                return iter(r for run,_ in runs for r in run)
            if sql==view._OBSERVATIONS:
                if fail:
                    raise ProgrammingError("private detail")
                self.assertEqual(args[:-1],(*SCOPE,CAMPAIGN,day,day,lo,hi,SCOPE[0],CID))
                self.assertIn("a.raw_payload=(p.body",sql)
                self.assertIn("a.campaign_id=%s",sql)
                return iter(p for _,pages in runs for p in pages if p[0] in args[-1])
            raise AssertionError(sql)
        self.db.execute.side_effect=execute
        return view.read(self.db,CTX,SCOPE[2],CID,GID,day)

    def test_scoped_template_and_true_page_clock_with_no_other_activity(self):
        lo,_=bounds(DAY)
        run=round_rows(lo+H-2*SECOND)
        data=self.read(run)
        self.guard.assert_called_once_with(self.db,CTX,SCOPE[2],CID,GID,DAY,DAY,ad_type="SP",campaign_wide=True)
        self.assertEqual((data["status"],data["expected_hours"],data["covered_hours"],data["observed_hours"]),
                         ("partial",24,1,1))
        self.assertEqual((data["campaign_id"],data["group_id"],data["basis"]),(CID,GID,"campaign_snapshot"))
        obs,=data["observations"]
        self.assertEqual((obs["phase"],obs["page"],obs["row"],obs["observed_at"]),
                         ("hour",2,2,"2026-12-15T01:00:00-08:00"))
        self.assertEqual((obs["campaign_state"],obs["serving_status"]),("enabled","CAMPAIGN_STATUS_ENABLED"))
        self.assertEqual(obs["placements"],dict(top="30",product="10",rest="0",business="5"))
        self.assertEqual((obs["daily_budget"],obs["budget"],obs["base_budget"]),("10.00","10.00","5.00"))
        spec,=obs["templates"]
        self.assertEqual(spec["name"],"工作时段")
        self.assertEqual(spec["template_type"],2)
        self.assertEqual((spec["start_date"],spec["end_date"]),("2026-11-01 00:00:00","2026-12-31 23:59:59"))
        text=json.dumps(data)
        for secret in [SCOPE[0],SCOPE[2],template()["uuid"],"profile_id","campaign_count","receipt_id",
                       "base_bid","base_top_percentage","adjustments","callback","periods","raw_payload"]:
            self.assertNotIn(secret,text)

    def test_latest_refresh_only_and_open_slot_not_counted(self):
        lo,_=bounds(DAY)
        state=dict(FIELDS,state="paused",serving_status="CAMPAIGN_PAUSED",service_status=None)
        data=self.read(round_rows(lo+30*60*SECOND,phase="refresh",fields=state),round_rows(lo),
                       round_rows(lo+H),now=lo+H+300*SECOND)
        self.assertEqual((data["status"],data["expected_hours"],data["covered_hours"],data["observed_hours"]),
                         ("ready",1,1,1))
        self.assertEqual([v["is_open_hour"] for v in data["observations"]],[True,False])
        self.assertEqual([v["phase"] for v in data["observations"]],["hour","refresh"])
        self.assertEqual(data["observations"][-1]["campaign_state"],"paused")
        empty=self.read(round_rows(lo),round_rows(lo+30*SECOND,phase="refresh",present=False))
        self.assertEqual((empty["status"],empty["observations"],empty["observed_hours"]),("no_record",[],0))
        conflicting=self.read(round_rows(lo),round_rows(lo,fields=state,nonce="b"))
        self.assertEqual(conflicting["status"],"unavailable")

    def test_23_and_25_hour_days_preserve_both_pacific_fold_offsets(self):
        for day,hours in [(date(2026,3,8),23),(date(2026,11,1),25)]:
            lo,hi=bounds(day)
            runs=[round_rows(lo+i*H) for i in range(hours)]
            data=self.read(*runs,day=day,now=hi)
            self.assertEqual((data["expected_hours"],data["covered_hours"],data["observed_hours"]),(hours,)*3)
            self.assertEqual(data["status"],"ready")
            stamps=[x["observed_at"] for x in data["observations"]]
            if hours==25:
                self.assertIn("2026-11-01T01:00:02-07:00",stamps)
                self.assertIn("2026-11-01T01:00:02-08:00",stamps)
            else:
                self.assertFalse(any("T02:" in t for t in stamps))

    def test_partial_metadata_and_private_fields_never_manufacture_rules(self):
        lo,_=bounds(DAY)
        fields=dict(FIELDS,templates=[template(name="https://private.invalid",value="40")],
                    budget="23.00",daily_budget=None,service_status="stranger",serving_status="hidden",
                    top=40,rest=None,adjustments=[dict(predicate="placementTop",percentage=0)])
        observation,=self.read(round_rows(lo,fields=fields))["observations"]
        self.assertEqual(observation["budget"],"23.00")
        for k in ("daily_budget","serving_status","base_budget"):
            self.assertIsNone(observation[k])
        self.assertIsNone(observation["placements"]["top"])
        self.assertIsNone(observation["placements"]["rest"])
        self.assertIsNone(observation["templates"][0]["name"])
        self.assertIsNone(observation["templates"][0]["base_budget"])
        fields["templates"]=[template(name="B0Z1234567 未授权"),template(uid="other",name="另一个",value="17")]
        data=self.read(round_rows(lo,fields=fields))
        self.assertNotIn("B0Z1234567",str(data))
        self.assertIsNone(data["observations"][0]["base_budget"])
        fields["templates"]=[]
        data=self.read(round_rows(lo,fields=fields),now=lo+H)
        self.assertEqual((data["status"],data["observations"][0]["templates"]),("partial",[]))

    def test_cross_midnight_close_wrong_channel_and_bad_proof_are_not_evidence(self):
        lo,hi=bounds(DAY)
        self.assertEqual(self.read()["status"],"unavailable")
        bad=[round_rows(lo,phase="close"),round_rows(lo,error="bad"),round_rows(hi-2*SECOND),
             round_rows(lo,fields=dict(FIELDS,channel="sb")),round_rows(lo,day=date(2026,12,14))]
        for column,value in [(13,False),(10,lo),(14,[[CID,"bad"]]),(15,0),(12,{}),(3,9)]:
            example=round_rows(lo)
            record=list(example[1][-1])
            record[column]=value
            example[1][-1]=tuple(record)
            bad.append(example)
        for run in bad:
            data=self.read(run)
            self.assertEqual((data["status"],data["observations"]),("unavailable",[]))
        malformed=round_rows(lo)
        malformed[0][-1]=(*malformed[0][-1][:-1],False)
        self.assertEqual(self.read(malformed)["status"],"unavailable")
        good=round_rows(lo+H)
        self.assertEqual(self.read(malformed,good)["covered_hours"],1)

    def test_denied_scope_before_reads_and_damaged_optional_query_is_isolated(self):
        lo,_=bounds(DAY)
        self.enabled.return_value=False
        with self.assertRaises(HTTPException):
            self.read()
        self.enabled.return_value=True
        self.guard.side_effect=HTTPException(403)
        with self.assertRaises(HTTPException):
            self.read()
        self.db.execute.assert_not_called()
        self.guard.side_effect=None
        outcome=self.read(round_rows(lo),fail=True)
        self.assertEqual((outcome["status"],outcome["observations"]),("unavailable",[]))
        self.assertNotIn("private",str(outcome))
        self.assertTrue(self.db.transaction.return_value.__exit__.called)
