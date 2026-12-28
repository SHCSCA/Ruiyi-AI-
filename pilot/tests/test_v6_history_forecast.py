"""Offline inputs only. The forecast neither opens a DB nor runs a worker."""
from datetime import date,datetime,timedelta
import json
from unittest import TestCase
from unittest.mock import MagicMock,patch

import v6_history_forecast as h
from v6_metrics import PT,InvalidEvidence


DAY=timedelta(days=1)
TODAY=date(2026,12,16)
FIRST=TODAY-365*DAY
LAST=TODAY-DAY
NOW=datetime(2026,12,16,9,30,tzinfo=PT)
SCOPE=("GOTONOVO-US",8312,"9387745046")
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],release_id=555,stage="preview",closed_through=LAST)
MIB=2**20


class Forecast(TestCase):
    def setUp(self):
        self.cells={key:[dict(day=LAST-i*DAY,state="ready") for i in range(365)]
                    for key in ("product","sp","brand","terms")}
        self.annual=dict(CTX,first=FIRST,last=LAST,timezone=PT.key,checked_at=NOW,expected=365,
                         feeds=[dict(key=k,days=v) for k,v in self.cells.items()])
        self.plan=dict(ctx=CTX,scope=SCOPE,now=NOW,pending=[],blocked=[],expired=[],unknown=[],
                       delayed=[],log={})
        self.sizes=dict(database_bytes=12000*MIB,recovery_limit_bytes=14926*MIB,report_limit_bytes=15950*MIB,
                        disk_reserve_bytes=4500*MIB,first=str(FIRST),last=str(LAST),
                        as_of=NOW.isoformat(),relations={
                         "term_batch":dict(total_bytes=1000,population=10),
                         "term_item":dict(total_bytes=1500,population=100)},
                        feeds={key:dict(days=[]) for key in ("sp","brand","terms")})
        self.originals={}
        for key,n in (("sp",1000),("brand",100),("terms",2000)):
            self.sample(key,30,n)

    def sample(self,key,age,n,state="counted"):
        self.sizes["feeds"][key]["days"].append(dict(day=str(TODAY-age*DAY),state=state,
                    estimated=dict(total_bytes=n) if n is not None else None))

    def mark(self,key,age,state="missing",task="pending",original=None):
        day=TODAY-age*DAY
        self.cells[key][age-1]["state"]=state
        if task=="retry":
            when=NOW+timedelta(minutes=5)
            self.plan["delayed"].append(when)
            self.plan["log"][day,key]=dict(state="retry",retry_at=when,reason="private")
        elif task:
            self.plan[task].append((day,key))
        if original:
            kind,rows=original
            counts=self.originals.setdefault(kind,dict(rows=0,days=0,dates=[]))
            counts["days"]+=1
            counts["rows"]+=rows
            counts["dates"].append(str(day))

    def read(self,free=8500*MIB):
        return h.forecast(self.annual,self.plan,self.sizes,self.originals,disk_free_bytes=free)

    def test_scopes_counts_and_daily_sample_reconcile(self):
        self.mark("sp",3)
        self.mark("sp",4,task="retry")
        self.mark("sp",5,state="held_conflict",task="blocked")
        self.mark("sp",6,task="unknown")
        self.mark("sp",7,state="partial")
        self.mark("sp",8,state="empty",task=None)
        self.mark("sp",9,state="invalid",task=None)
        self.mark("sp",10,state="outside",task=None)
        self.mark("sp",11,state="unavailable",task=None)
        self.mark("sp",12,state="intraday",task=None)
        self.mark("sp",1,state="pending",task=None)
        self.mark("sp",2,state="missing",task=None)
        self.mark("brand",365)
        self.mark("product",1,state="extracted",task=None)
        self.sample("sp",31,3000)
        self.sample("sp",32,70000,state="multiple")
        self.sample("sp",33,None,state="invalid")
        self.sample("sp",9,70000)
        report=self.read()
        source=report["feeds"]["sp"]
        self.assertEqual((source["verified_days"],source["new_days"],source["held_days"]),(354,2,1))
        self.assertEqual((source["unresolved_days"],source["outside_days"],source["rolling_days"]),(5,1,2))
        self.assertEqual((source["planned_days"],source["retry_days"]),(2,1))
        self.assertEqual(source["states"]["empty"],1)
        self.assertEqual(report["product"]["verified_days"],364)
        self.assertEqual((source["sample_days"],source["mean_bytes"],source["p90_bytes"]),(2,2000,3000))
        self.assertEqual(report["scenarios"]["mean"]["estimated_bytes"],4100)
        self.assertEqual(report["scenarios"]["p90"]["estimated_bytes"],6100)
        self.assertEqual(report["scenarios"]["p90"]["database_after_bytes"],self.sizes["database_bytes"]+6100)
        self.assertEqual(report["scenarios"]["p90"]["disk_free_after_bytes"],8500*MIB-6100)
        self.assertEqual(report["scenarios"]["p90"]["state"],"below_limits")
        text=json.dumps(report,ensure_ascii=False)
        for value in (*map(str,SCOPE),"private","profile_id","receipt_id","raw_payload","capture_id"):
            self.assertNotIn(value,text)

    def test_verified_original_needs_only_new_projection_empty_evidence_is_not_a_term_seal(self):
        self.mark("terms",3)
        self.mark("terms",4,original=("recoverable",200))
        self.mark("terms",5,original=("recoverable_empty",0))
        self.mark("terms",6,original=("invalid",0))
        self.mark("terms",7,original=("conflict",0))
        self.mark("terms",8,original=("intraday_only",0))
        self.mark("terms",9,state="held_empty",task="blocked",original=("recoverable_empty",0))
        result=self.read()
        terms=result["feeds"]["terms"]
        self.assertEqual((terms["new_days"],terms["reusable_days"],terms["empty_original_days"]),(1,1,1))
        self.assertEqual((terms["held_days"],terms["unresolved_days"],terms["verified_days"]),(1,3,358))
        self.assertEqual(terms["projection_bytes"],3100)
        self.assertEqual(result["scenarios"]["mean"]["estimated_bytes"],5100)
        self.mark("terms",10,task="blocked",original=("recoverable",40))
        partial=self.read()
        self.assertIsNone(partial["feeds"]["terms"]["projection_bytes"])
        self.assertIsNone(partial["scenarios"]["mean"]["estimated_bytes"])
        self.assertEqual(partial["scenarios"]["mean"]["known_bytes"],2000)

    def test_unknown_data_is_never_assumed_to_cost_nothing(self):
        self.mark("sp",9)
        self.mark("brand",4)
        self.sizes["feeds"]["brand"]["days"]=[]
        data=self.read()
        self.assertIsNone(data["feeds"]["brand"]["mean_bytes"])
        self.assertIsNone(data["feeds"]["brand"]["scenarios"]["p90"]["new_bytes"])
        for estimate in data["scenarios"].values():
            self.assertEqual(estimate["known_bytes"],1000)
            self.assertEqual(estimate["state"],"unknown")
            self.assertIsNone(estimate["estimated_bytes"])
            self.assertIsNone(estimate["database_after_bytes"])
        self.sample("brand",7,50)
        data=self.read(None)
        self.assertEqual(data["scenarios"]["mean"]["estimated_bytes"],1050)
        self.assertEqual(data["scenarios"]["mean"]["state"],"unknown")
        self.assertIsNone(data["capacity"]["disk_remaining_bytes"])

    def test_exact_history_and_volume_thresholds_preserve_the_stricter_guard(self):
        self.mark("sp",3)
        gate=self.sizes["recovery_limit_bytes"]
        reserve=self.sizes["disk_reserve_bytes"]
        self.sizes["database_bytes"]=gate-1001
        self.assertEqual(self.read(reserve+1001)["scenarios"]["mean"]["state"],"below_limits")
        for free in (reserve-1,reserve,reserve+1000):
            self.assertEqual(self.read(free)["scenarios"]["mean"]["state"],"limit_reached")
        for used in (gate-1000,gate,gate+1):
            self.sizes["database_bytes"]=used
            data=self.read(None)
            self.assertEqual(data["capacity"]["recovery_remaining_bytes"],gate-used)
            self.assertEqual(data["scenarios"]["mean"]["state"],"limit_reached")

    def test_unreadable_queued_day_cannot_claim_zero_required_space(self):
        self.mark("brand",8,state="unavailable")
        result=self.read()
        feed=result["feeds"]["brand"]
        self.assertEqual((feed["new_days"],feed["unresolved_days"],feed["unconfirmed_demand_days"]),(0,1,1))
        for scenario in result["scenarios"].values():
            self.assertIsNone(scenario["estimated_bytes"])
            self.assertEqual((scenario["state"],scenario["known_bytes"]),("unknown",0))

    def test_reject_cross_release_midnight_duplicate_or_invalid_inputs(self):
        for free in (-1,True,0.5):
            with self.assertRaises(InvalidEvidence):
                self.read(free)
        for obj,change in ((self.annual,dict(release_id=0)),(self.plan,dict(now=NOW+DAY)),
                           (self.annual,dict(checked_at=NOW-DAY)),(self.sizes,dict(first=str(LAST))),
                           (self.cells["brand"][1],dict(day=LAST)),(self.cells["terms"][0],dict(state="guess"))):
            with patch.dict(obj,change), self.assertRaises(InvalidEvidence):
                self.read()
        self.mark("terms",6)
        self.mark("terms",6,task="unknown")
        with self.assertRaises(InvalidEvidence):
            self.read()

    def test_expired_day_does_not_compete_with_three_day_collection(self):
        self.annual["checked_at"]=self.plan["now"]=NOW+DAY
        self.sizes["as_of"]=(NOW+DAY).isoformat()
        self.mark("brand",365,task="expired")
        self.mark("brand",364)
        self.mark("brand",1,task=None)
        brand=self.read()["feeds"]["brand"]
        self.assertEqual((brand["expired_days"],brand["new_days"],brand["rolling_days"]),(1,1,1))

    def test_audit_uses_only_existing_readers_on_the_same_connection(self):
        db=MagicMock()
        with patch.object(h.footprint,"audit",return_value=self.sizes) as measure, \
             patch.object(h.coverage,"annual",return_value=self.annual) as reports, \
             patch.object(h.worker,"plan",return_value=self.plan) as queue, \
             patch.object(h.sources,"_unsealed_terms",return_value={}) as originals, \
             patch.object(h.worker,"run",side_effect=AssertionError("never run collection")):
            data=h.audit(db,CTX,SCOPE)
            self.assertEqual(data["release_id"],CTX["release_id"])
            db.execute.assert_not_called()
            measure.assert_called_once_with(db,CTX,SCOPE,FIRST,LAST)
            queue.assert_called_once_with(db,FIRST,LAST,("sp","brand","terms"))
            reports.assert_called_once_with(db,CTX)
            originals.assert_called_once_with(db,SCOPE,FIRST,LAST)
            self.plan["scope"]=("other",0,"wrong")
            with self.assertRaises(InvalidEvidence):
                h.audit(db,CTX,SCOPE)
            self.assertEqual(originals.call_count,1)
