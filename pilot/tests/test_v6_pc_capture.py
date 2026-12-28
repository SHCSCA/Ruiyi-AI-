"""Exercise the PC command and real page validator without SSH, network or a database."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from io import StringIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import v6_lingxing_read as lx
import v6_pc_capture as pc
from v6_metrics import InvalidEvidence
from v6_store import canonical, digest

DAY = date(2026,11,1)
AT = datetime(2026,11,2,7,59,59,tzinfo=timezone.utc)  # 23:59:59 PT after fallback
SHOP, SID, PROFILE = SCOPE = ("GOTONOVO-US", 49, "92")
CONTEXT = dict(store_id=SHOP, sid=SID, stage="preview")


class MemoryPG:
    """Retain the command's COPY inputs and model independent nested rollback."""
    autocommit = True
    lock = True
    day = DAY
    at = AT
    mutate = staticmethod(lambda rows: rows)

    def __init__(self):
        self.info = SimpleNamespace(dbname="ruiyi", user="ruiyi_pc_app", transaction_status=0)
        self.copies = {"ad_capture":[], "ad_page":[], "ad_row":[]}
        self.reads = []
        self.roster = []
        self.roster_reads = []

    @contextmanager
    def transaction(self):
        old = {name: len(rows) for name,rows in self.copies.items()}
        status = self.info.transaction_status
        self.info.transaction_status = 2
        try:
            yield
        except BaseException:
            for name,length in old.items():
                del self.copies[name][length:]
            raise
        finally:
            self.info.transaction_status = status

    def cursor(self):
        return self

    @contextmanager
    def copy(self, sql):
        name = sql.split("lx_source.")[1].split("(")[0].strip()
        yield SimpleNamespace(write_row=self.copies[name].append)

    def execute(self, sql, args=None):
        if sql == pc._LOCK:
            return SimpleNamespace(fetchone=lambda:(self.lock,))
        if sql == pc._DAY:
            return SimpleNamespace(fetchone=lambda:(self.day,))
        if sql == pc._ROSTER:
            self.roster_reads.append(args)
            return iter(self.roster)
        if "INSERT INTO lx_source.ad_page" in sql:
            self.copies["ad_page"].append(args)
            return
        if "WITH pages AS MATERIALIZED" in sql:
            key = args[1]
            return SimpleNamespace(fetchone=lambda:(
                sum(a[1]==key for a in self.copies["ad_page"]),
                sum(a[1]==key for a in self.copies["ad_row"]), 0))
        if sql != pc._READBACK:
            raise AssertionError("unexpected database statement")
        self.reads.append(args)
        store, sid, profile, key, tool, filters, start, end, pages, total = args
        [batch] = [row for row in self.copies["ad_capture"] if row[3]==key]
        if batch[:8] != (store,sid,profile,key,tool,start,end,filters) or batch[9:11] != (total,pages):
            raise AssertionError("readback scope mismatch")
        result = []
        for _,cid,oid,page,n in self.copies["ad_page"]:
            if cid != key:
                continue
            rows = [row for row in self.copies["ad_row"] if row[1:4]==(key,oid,page)]
            for _,_,_,_,_,identity,campaign,_,raw in rows:
                obj=json.loads(raw)
                result.append((page,n,self.at,True,identity,campaign,obj.get("campaign_id"),
                               obj.get("is_apply_time"),obj.get("sponsored_type")))
            if not rows:
                result.append((page,0,self.at,True,None,None,None,None,None))
        return SimpleNamespace(fetchall=lambda:self.mutate(result))


class Source:
    campaigns = 81
    bad_bid = False
    repeat = False
    day = DAY

    def __init__(self):
        self.calls = []

    def fetch(self, tool, params, profile):
        if profile!=PROFILE or params["report_date"]!=f"{self.day} - {self.day}":
            raise AssertionError("unbound request")
        self.calls.append((tool,params))
        page = params["page"]
        if tool==lx.CAMPAIGN:
            total=self.campaigns
            rows=[dict(profile_id=PROFILE,store_country="US",store_name=SHOP,
                       campaign_id=str(i+1),sponsored_type="sp",is_apply_time=True)
                  for i in range(200*(page-1), min(200*page,total))]
            if rows:
                rows.insert(0,{"summary":True})
        elif tool==lx.LOG:
            if params["operate_type"]==["budget"]:
                rows=[dict(id="100" if self.repeat and i==0 else "1"+cid,
                           campaignId=cid, from_source="分时策略") for i,cid in enumerate(params["campaign_id"])]
            else:
                if self.bad_bid:
                    raise RuntimeError("confidential diagnostic")
                rows=[dict(id="300",campaignId="9999",from_source="网页操作")]
            for item in rows:
                item.update(log_type="api_log",local_time=str(self.day)+" 12:00:05")
            total=len(rows)
        else:
            raise AssertionError("non-report tool")
        body=dict(code=1,success=True,recordsFiltered=total,data=rows)
        return canonical({"data":body}).encode(), body


def snapshot(day, pages, hours=1, **extra):
    query=lx.request(lx.CAMPAIGN,PROFILE,day,day,ads_strategy=["TimingTactics"],**extra)
    del query['page']
    first=pc.bounds(day)[0]+timedelta(hours=hours)
    trail=[]
    rows=[]
    for page,ids in enumerate(pages,1):
        at=first+timedelta(seconds=page-1)
        attrs=dict(query=dict(query,page=page),at=at.isoformat())
        sha=digest(canonical(ids))
        oid=digest(canonical([SHOP,"lingxing-mcp",lx.CAMPAIGN,sha,attrs]))
        trail.append([at.isoformat(),sha])
        items=[[cid,digest(canonical([cid]))] for cid in ids]
        rows.append((page,len(items),oid,at,sha,attrs,True,items))
    batch=digest(canonical([*SCOPE,lx.CAMPAIGN,query,trail]))
    total=sum(map(len,pages))
    return [[batch,query,len(pages),total,first,at,"checked" if total else "empty",*row] for row in rows]


class WorkstationCapture(unittest.TestCase):
    def setUp(self):
        self.db, self.source = MemoryPG(), Source()
        self.reader=self.enterContext(patch.object(pc,"Reader",return_value=self.source))
        self.enterContext(patch.object(lx,"datetime",now=Mock(return_value=AT)))
        self.enterContext(patch.object(lx.time,"sleep"))
        self.enterContext(patch.object(lx,"receipt",side_effect=lambda db,store,origin,tool,t,content,attrs:
                                      (digest(content),True)))
        self.enterContext(patch.object(lx,"bound",return_value=SCOPE))
        self.scope=self.enterContext(patch.object(pc,"bound",return_value=SCOPE))
        self.enterContext(patch.object(pc,"binding",return_value=CONTEXT))

    def test_exact_capture_paged_roster_and_unscoped_bids(self):
        self.source.campaigns=201
        out=pc.observe(self.db)
        self.assertEqual(out,dict(day=str(DAY),status="committed",timezone="America/Los_Angeles",
                         last_received_at="2026-11-01T23:59:59-08:00",timing_campaigns=201,
                         timing_budget_events=201,budget_shards=6,bid_events=1,pages=9))
        reports=self.source.calls
        for i,(tool,params) in enumerate(reports[:2],1):
            self.assertEqual(tool,lx.CAMPAIGN)
            self.assertEqual(params,lx.request(lx.CAMPAIGN,PROFILE,DAY,DAY,
                                              ads_strategy=["TimingTactics"],page=i))
        roster=[]
        for tool,params in reports[2:-1]:
            self.assertEqual(tool,lx.LOG)
            self.assertEqual(params["module_name"],["TimingTactics"])
            self.assertEqual(params["operate_type"],["budget"])
            self.assertLessEqual(len(params["campaign_id"]),40)
            roster.extend(params["campaign_id"])
        self.assertEqual(sorted(roster),sorted(map(str,range(1,202))))
        self.assertEqual(reports[-1],(lx.LOG,lx.request(lx.LOG,PROFILE,DAY,DAY,operate_type=["bid"])))
        self.assertEqual([r[3] for r in self.db.reads],[r[3] for r in self.db.copies["ad_capture"]])
        self.assertEqual(len(set(r[3] for r in self.db.reads)),8)
        self.assertNotIn("capture_id",out)

    def test_default_capture_id_remains_private(self):
        out=lx.capture(self.db,self.source,lx.LOG,DAY,DAY,operate_type=["bid"])
        self.assertEqual(set(out),{"tool","rows","pages","at"})

    def test_empty_campaigns_never_issue_unbounded_budget_request(self):
        self.source.campaigns=0
        out=pc.observe(self.db)
        self.assertEqual((out["timing_campaigns"],out["budget_shards"],out["bid_events"]),(0,0,1))
        self.assertEqual([p.get("operate_type") for _,p in self.source.calls],[None,["bid"]])

    def test_no_network_if_busy_or_unbound(self):
        self.db.lock=False
        with self.assertRaisesRegex(InvalidEvidence,"capture_busy"):
            pc.observe(self.db)
        self.db.lock=True
        self.scope.return_value=(SHOP,77,PROFILE)
        with self.assertRaisesRegex(InvalidEvidence,"store_not_authorized"):
            pc.observe(self.db)
        self.db.info.dbname="wrong_test"
        with self.assertRaisesRegex(InvalidEvidence,"wrong_pc_connection"):
            pc.observe(self.db)
        self.reader.assert_not_called()

    def test_midnight_blocks_next_page_and_final_commit(self):
        for pages_before_midnight in (1,3):
            with self.subTest(pages=pages_before_midnight):
                self.source.campaigns=201 if pages_before_midnight==1 else 1
                self.source.calls.clear()
                with patch.object(pc,"_day",side_effect=[DAY]*(1+pages_before_midnight)+[DAY+timedelta(days=1)]):
                    with self.assertRaisesRegex(InvalidEvidence,"business_day_changed"):
                        pc.observe(self.db)
                self.assertEqual(len(self.source.calls),pages_before_midnight)
                self.assertFalse(any(self.db.copies.values()))

    def test_changed_binding_or_duplicate_across_shards_rolls_back(self):
        self.source.repeat=True
        with self.assertRaisesRegex(InvalidEvidence,"overlapping_budget_logs"):
            pc.observe(self.db)
        self.assertFalse(any(self.db.copies.values()))
        self.source.repeat=False
        self.scope.side_effect=[SCOPE,(SHOP,SID,"31")]
        with self.assertRaisesRegex(InvalidEvidence,"store_binding_changed"):
            pc.observe(self.db)
        self.assertFalse(any(self.db.copies.values()))

    def test_reject_malformed_receipt_before_budget_or_bid(self):
        for mutation in (lambda r:r[1:], lambda r:[(*r[0][:3],False,*r[0][4:]),*r[1:]],
                         lambda r:[(*r[0][:2],AT+timedelta(seconds=1),*r[0][3:]),*r[1:]],
                         lambda r:[(*r[0][:7],False,r[0][-1]),*r[1:]]):
            self.source.calls.clear()
            self.db.mutate=mutation
            with self.assertRaises(InvalidEvidence):
                pc.observe(self.db)
            self.assertEqual(len(self.source.calls),1)
            self.assertFalse(any(self.db.copies.values()))

    def test_no_parameter_overrides_no_raw_error_or_partial_results(self):
        with patch.object(pc,"direct") as direct,patch.object(pc,"connect") as connect:
            with redirect_stderr(StringIO()):
                self.assertEqual(pc.main(["today","--profile","77"]),2)
            direct.assert_not_called()
            connect.return_value.__enter__.return_value=self.db
            self.source.bad_bid=True
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(pc.main(["today"]),1)
            direct.assert_not_called()
            connect.assert_not_called()
            self.assertEqual(json.loads(output.getvalue()),dict(status="unavailable",reason="capture_unavailable"))
            self.assertFalse(any(self.db.copies.values()))

    def test_open_round_respects_caller_transaction_and_ordered_ids(self):
        with self.assertRaisesRegex(InvalidEvidence,'capture_transaction_required'):
            pc.collect_round(self.db,SCOPE,DAY)
        self.reader.assert_not_called()
        with self.assertRaisesRegex(RuntimeError,'caller abort'):
            with self.db.transaction():
                summary,ids=pc.collect_round(self.db,SCOPE,DAY)
                self.assertEqual(ids,[r[3] for r in self.db.copies["ad_capture"]])
                self.assertEqual(len(ids),5)
                self.assertNotIn("capture_id",summary)
                self.assertEqual(self.db.roster_reads,[])
                raise RuntimeError("caller abort")
        self.assertFalse(any(self.db.copies.values()))

    def test_close_uses_union_of_all_target_day_pages_before_fetching_logs(self):
        day=self.source.day=DAY-timedelta(days=1)
        self.db.roster=(snapshot(day,[[str(i) for i in range(1,201)],["201"]])+
                        snapshot(day,[["1","201","202"]],hours=20))
        with self.db.transaction():
            summary,ids=pc.collect_round(self.db,SCOPE,day,closing=True)
        self.assertEqual(self.db.roster_reads,[(*SCOPE,lx.CAMPAIGN,day,day,*pc.bounds(day))])
        self.assertEqual(summary,dict(day=str(day),status="committed",timezone="America/Los_Angeles",
                         last_received_at="2026-11-01T23:59:59-08:00",timing_campaigns=202,
                         timing_budget_events=202,budget_shards=6,bid_events=1,pages=7))
        self.assertEqual(ids,[r[3] for r in self.db.copies["ad_capture"]])
        self.assertEqual(len(set(ids)),7)
        self.assertTrue(all(tool==lx.LOG for tool,_ in self.source.calls))
        roster=[c for _,q in self.source.calls[:-1] for c in q['campaign_id']]
        self.assertEqual(roster,sorted(map(str,range(1,203))))
        self.assertEqual(self.source.calls[-1],(lx.LOG,lx.request(lx.LOG,PROFILE,day,day,operate_type=["bid"])))

    def test_missing_or_unreliable_roster_fails_before_reader(self):
        day=DAY-timedelta(days=1)
        for rows in [[],snapshot(day,[[]])]:
            self.db.roster=rows
            with self.db.transaction(), self.assertRaisesRegex(InvalidEvidence,'missing_timing_roster'):
                pc.collect_round(self.db,SCOPE,day,closing=True)
        for rows in [snapshot(day,[["1"]],hours=25),snapshot(day,[["1"],["1"]]),
                     snapshot(day,[["1"],["2"]])[:1],snapshot(day,[["bad-id"]])]:
            self.db.roster=rows
            with self.db.transaction(), self.assertRaisesRegex(InvalidEvidence,'invalid_timing_roster'):
                pc.collect_round(self.db,SCOPE,day,closing=True)
        for field,wrong in [(0,'other'),(1,{}),(2,2),(3,55),(6,'empty'),(7,2),(8,22),
                            (9,'wrong_receipt'),(11,'wrong_hash'),(12,{}),(13,False),
                            (14,[['2','bad-key']])]:
            self.db.roster=snapshot(day,[["1"]])
            self.db.roster[0][field]=wrong
            with self.subTest(index=field), self.db.transaction(), self.assertRaisesRegex(
                    InvalidEvidence,'invalid_timing_roster'):
                pc.collect_round(self.db,SCOPE,day,closing=True)
        self.reader.assert_not_called()
        self.assertFalse(any(self.db.copies.values()))

    def test_close_date_range_and_scope(self):
        old=DAY-timedelta(days=3)
        for day,close in [(DAY,True),(DAY+timedelta(days=1),True),(old,True),
                          (DAY-timedelta(days=1),False),(AT,True),(DAY,0)]:
            with self.db.transaction(), self.assertRaisesRegex(InvalidEvidence,'invalid_report_date'):
                pc.collect_round(self.db,SCOPE,day,closing=close)
        for scope in [('another',SID,PROFILE),(SHOP,999,PROFILE),(SHOP,SID,"93")]:
            with self.db.transaction(), self.assertRaisesRegex(InvalidEvidence,'store_binding_changed'):
                pc.collect_round(self.db,scope,DAY)
        self.assertFalse(self.db.roster_reads)
        self.reader.assert_not_called()
        since=self.source.day=DAY-timedelta(days=2)
        self.db.roster=snapshot(since,[["1"]])
        with self.db.transaction():
            self.assertEqual(pc.collect_round(self.db,SCOPE,since,closing=True)[0]["day"],str(since))

    def test_close_rolls_back_inner_savepoint_if_caller_handles_failure(self):
        day=self.source.day=DAY-timedelta(days=1)
        self.db.roster=snapshot(day,[["1","2"]])
        self.source.bad_bid=True
        with self.db.transaction():
            with self.assertRaisesRegex(RuntimeError,'confidential diagnostic'):
                pc.collect_round(self.db,SCOPE,day,closing=True)
            self.assertFalse(any(self.db.copies.values()))
        self.source.bad_bid=False
        for checks in (2,3,4):
            with self.subTest(checks=checks), self.db.transaction(), patch.object(
                    pc,"_day",side_effect=[DAY]*checks+[DAY+timedelta(days=1)]):
                with self.assertRaisesRegex(InvalidEvidence,'business_day_changed'):
                    pc.collect_round(self.db,SCOPE,day,closing=True)
                self.assertFalse(any(self.db.copies.values()))

    def test_close_fallback_day_includes_both_local_one_oclocks(self):
        # The report day is 25 hours long. The date of collection is independent.
        self.db.day=DAY+timedelta(days=1)
        self.db.at=pc.bounds(self.db.day)[0]+timedelta(seconds=2)
        self.db.roster=snapshot(DAY,[["10"]],1)+snapshot(DAY,[["11"]],2)+snapshot(DAY,[["12"]],24)
        self.assertEqual(self.db.roster[0][4].astimezone(pc.PT).hour,1)
        self.assertEqual(self.db.roster[1][4].astimezone(pc.PT).hour,1)
        self.assertEqual(self.db.roster[2][4].astimezone(pc.PT).hour,23)
        with self.db.transaction(),patch.object(lx,"datetime",now=Mock(return_value=self.db.at)):
            out,keys=pc.collect_round(self.db,SCOPE,DAY,closing=True)
            self.assertEqual(out["timing_campaigns"],3)
            self.assertEqual(keys,[r[3] for r in self.db.copies["ad_capture"]])
            self.assertEqual(self.source.calls[0][1]['campaign_id'],["10","11","12"])
            self.assertEqual(out["last_received_at"],"2026-11-02T00:00:02-08:00")

    def test_spring_forward_stops_at_actual_midnight_and_rejects_late_observation(self):
        target=self.source.day=date(2026,3,8)
        self.db.day=target+timedelta(days=1)
        start,end=pc.bounds(target)
        self.assertEqual(end-start,timedelta(hours=23))
        self.db.roster=snapshot(target,[["10"]],23)
        with self.db.transaction(), self.assertRaisesRegex(InvalidEvidence,"invalid_timing_roster"):
            pc.collect_round(self.db,SCOPE,target,closing=True)
        self.reader.assert_not_called()
        self.db.roster=snapshot(target,[["12"]],22)
        self.db.at=end
        with self.db.transaction(),patch.object(lx,"datetime",now=Mock(return_value=self.db.at)):
            out,_=pc.collect_round(self.db,SCOPE,target,closing=True)
            self.assertEqual(out['last_received_at'],"2026-03-09T00:00:00-07:00")
            self.assertEqual(self.db.roster_reads[-1][-2:],(start,end))
        self.db.roster=snapshot(target,[["13"]],21)
        self.db.at=end-timedelta(seconds=1)
        with self.db.transaction(),self.assertRaisesRegex(InvalidEvidence,'business_day_changed'):
            pc.collect_round(self.db,SCOPE,target,closing=True)
        self.assertEqual(len(self.db.copies["ad_capture"]),2)
