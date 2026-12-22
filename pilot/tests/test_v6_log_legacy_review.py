"""Offline replay of the exact V1 population, staged V3 checks and atomic visibility."""
from collections import Counter
from contextlib import contextmanager,nullcontext,redirect_stdout
from datetime import timedelta
import gzip
import hashlib
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

import v6_log_legacy_review as review
from v6_metrics import InvalidEvidence,bounds
from v6_store import Page,canonical,digest,scope_of


span,queue,gaps,live=review.span,review.queue,review.gaps,review.live
D=timedelta(days=1)
FIRST,LAST=review.FIRST,review.LAST
TODAY=LAST+15*D
STAMP=bounds(LAST)[1]+D
NOW=bounds(TODAY)[0]+timedelta(minutes=12)
SCOPE=("GOTONOVO-US",42,"5678")
STORE,SID,PROFILE=SCOPE
CTX=dict(store_id=STORE,sid=SID,stage="preview",release_id=101,scope_id=digest("test"),
         first=TODAY-365*D,last=TODAY,published=NOW-timedelta(hours=1),closed_through=TODAY-D)
JOBS={j.operate_type:j for j in span.jobs(SID,PROFILE,FIRST,LAST)}
REQ=gaps.request(CTX,PROFILE,NOW,FIRST,LAST,seconds=280,cutoff_minute=20)
PIN=digest("approval")


def operation(role,day,index=0):
    oid=10000+index
    code="BUDGET_AMOUNT" if role=="campaigns" else "BID_AMOUNT"
    r=dict(profile_id=int(PROFILE),campaign_id=oid,ad_group_id=None if role=="campaigns" else oid+1,
           function_name="WebPage",change_type="update",object_id=oid,operate_type=role,sponsored_type="sp",
           operate_time=str(day)+" 13:00:51",user_name="hidden-operator",
           operate_before=[dict(code=code,value="25.00")],operate_after=[dict(code=code,value="11.00")])
    if role.startswith("negative"):
        r.update(change_type="create",operate_before=[],operate_after=[dict(code="NAME",value="faucet")])
    return r


def fixtures():
    records=[]
    rows={}
    for (lo,hi,kind,state,role),(size,total,count) in review.EXPECTED.items():
        bid=digest(role+kind+state)
        query=dict(JOBS[role].filters,start_date=str(lo),end_date=str(hi))
        doc=scope_of(span.ads.LOG,query)
        records.append((bid,digest(canonical(doc)),doc,lo,hi,kind,state,size,total,count,review.V1,
                        "USD",STAMP,STAMP,["partial_rows"] if state=="partial" else []))
        rows[bid]=[]
        for page in range(count):
            offset=page*1000
            request=dict(query,length=1000,offset=offset)
            data=[operation(role,lo+(i%((hi-lo).days+1))*D,i) for i in range(offset,min(size,offset+1000))]
            raw=canonical(data if kind=="extracted" else dict(code=0,total=total,data=data)).encode()
            compressed=gzip.compress(raw,mtime=0)
            rows[bid].append((lo,hi,count,doc,kind,page+1,request,digest(canonical(request)),STAMP,
                              len(data),total,digest(raw),compressed,hashlib.sha256(compressed).digest()))
    return records,rows


def page(job,rows):
    body=canonical(dict(code=0,total=len(rows),data=rows)).encode()
    notice=review.collect._receipt(job,job.request(1000,1,0,None),NOW.isoformat(),span._Progress(),
                                   review.collect._safe_body(body),body,1000)
    return Page.parse(dict(notice,capture_state=notice["status"]),body)


def staged(role,rows):
    job=JOBS[role]
    task=review.task(CTX,job)
    n=len(rows)
    owned=queue.Lease(task.store_id,task.endpoint,task.scope_id,task.report_date,task.phase,task.slot,
                      "lease",NOW+timedelta(seconds=300),1,"run",1,n,n)
    return job,owned,[page(job,rows)]


class Inventory(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records,cls.rows=fixtures()

    def setUp(self):
        self.db=MagicMock()
        self.input=list(self.records)
        self.db.execute.side_effect=self.query
        self.enterContext(patch.object(review,"bound",return_value=SCOPE))
        self.force_bad=False

    def query(self,q,args):
        c=MagicMock()
        if q==review._INVENTORY:
            c.fetchall.return_value=self.input
        elif q==review._PAGES:
            c.fetchall.return_value=self.rows[args[3]]
        elif "FULL JOIN actual" in q:
            c.fetchone.return_value=(self.rows[args[2]][args[3]-1][9],int(self.force_bad))
        else:
            self.fail("preflight attempted an unapproved query")
        return c

    def read(self):
        return review._inventory(self.db,CTX,PROFILE,NOW)

    def test_exact_legacy_population_replayed_and_overlapping_samples_not_added(self):
        proof=self.read()
        self.assertEqual(sum(c.total() for c in proof.events.values()),6824)
        self.assertEqual(sum(sum(d.values()) for d in proof.counts.values()),6824)
        self.assertEqual(proof.counts[str(LAST)],dict(zip(review.ROLES,[482,11,19,21,598])))
        self.assertEqual(len(proof.counts),7)
        self.assertNotIn("hidden-operator",canonical(proof.counts))
        self.assertRegex(proof.witness,"^[0-9a-f]{64}$")

    def test_no_extra_scope_version_profile_or_partial_permitted(self):
        self.input.append(self.input[0])
        with self.assertRaisesRegex(InvalidEvidence,"unexpected_log_inventory"):
            self.read()
        self.input.pop()
        first=self.records[0]
        for index,value in ((10,gaps.V3),(7,15),(5,"response"),(2,dict(first[2],profile_id=PROFILE)),
                            (14,["pagination_gap"]),(6,"partial"),(13,NOW+D)):
            self.input[0]=(*first[:index],value,*first[index+1:])
            with self.subTest(index=index),self.assertRaises(InvalidEvidence):
                self.read()
        self.input[0]=first
        self.force_bad=True
        with self.assertRaisesRegex(InvalidEvidence,"row_readback_mismatch"):
            self.read()

    def test_known_event_has_to_survive_on_same_day_role_and_with_multiplicity(self):
        old=operation("campaigns",FIRST)
        proof=review.Evidence(PIN,{(FIRST,"campaigns"):Counter({digest(canonical(old)):2})},{})
        saved={role:staged(role,[]) for role in span.ROLES}
        for candidate in ([old],[old,operation("campaigns",LAST)],
                          [old,dict(old,operate_after=[dict(code="BUDGET_AMOUNT",value="12.00")])]):
            saved["campaigns"]=staged("campaigns",candidate)
            with self.assertRaisesRegex(InvalidEvidence,"legacy_events_missing"):
                review._match(proof,saved)
        saved["campaigns"]=staged("campaigns",[old,old])
        review._match(proof,saved)
        saved.pop("targets")
        with self.assertRaisesRegex(InvalidEvidence,"incomplete_log_set"):
            review._match(proof,saved)


class AtomicRepair(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.db.transaction.side_effect=self.tx
        self.changes=[]
        self.fail_at=None
        self.proof=review.Evidence(PIN,{}, {})
        self.enterContext(patch.object(gaps,"connection_options",return_value={}))
        self.enterContext(patch.object(review,"bound",return_value=SCOPE))
        self.enterContext(patch.object(live,"_authorize"))
        self.enterContext(patch.object(live.Policy,"guard"))
        self.enterContext(patch.object(live,"_now",return_value=NOW))
        self.enterContext(patch.object(review.fill.v6_context,"current",return_value=CTX))
        self.inventory=self.enterContext(patch.object(review,"_inventory",return_value=self.proof))
        self.enterContext(patch.object(queue,"assert_owner",side_effect=lambda db,l:l))
        self.enterContext(patch.object(review,"ingest",side_effect=self.ingest))
        self.enterContext(patch.object(review.facts,"project",return_value=dict(
                               status="projected",source_rows=1,projected_rows=1)))
        self.enterContext(patch.object(span,"_readback",return_value={"scope":"span"}))
        self.enterContext(patch.object(live,"_cleanup",side_effect=lambda *a:self.changes.append("clean")))
        self.enterContext(patch.object(queue,"_update",side_effect=lambda *a:self.changes.append("finish")))
        self.refs={(d,role):SimpleNamespace(batch_id=digest(role),state="captured",source="response",
                   contract_version=gaps.V3,first_received_at=NOW) for role in span.ROLES for d in review.DATES}
        self.enterContext(patch.object(span.ads,"select_batches",return_value=self.refs))
        self.lane=review.ReviewLane(self.db,CTX,REQ)
        self.lane.saved={role:staged(role,[operation(role,FIRST)]) for role in span.ROLES}

    @contextmanager
    def tx(self):
        prior=self.changes.copy()
        try:
            yield
        except BaseException:
            self.changes[:]=prior
            raise

    def ingest(self,db,shop,sid,pages,version):
        role=pages[0].data[0]["operate_type"]
        self.changes.append("new:"+role)
        if role==self.fail_at:
            raise InvalidEvidence("invalid_span_projection")
        return dict(batch=digest(role),scope=live._scope(JOBS[role]),endpoint=span.ads.LOG,state="captured",
                    first=str(FIRST),last=str(LAST),rows=1)

    def test_all_roles_committed_or_all_rollback(self):
        self.fail_at=span.ROLES[-1]
        with self.assertRaisesRegex(InvalidEvidence,"invalid_span_projection"):
            self.lane.finalize(self.proof)
        self.assertEqual(self.changes,[])
        self.fail_at=None
        live._now.side_effect=[NOW,NOW+timedelta(seconds=1)]
        result=self.lane.finalize(self.proof)
        self.assertEqual(set(result),set(span.ROLES))
        self.assertEqual((self.changes.count("finish"),self.changes.count("clean")),(7,7))

    def test_missing_day_newer_publisher_changed_evidence_or_deadline_rolls_back(self):
        self.refs.pop((FIRST,"campaigns"))
        with self.assertRaisesRegex(InvalidEvidence,"incomplete_log_set"):
            self.lane.finalize(self.proof)
        self.assertEqual(self.changes,[])
        self.inventory.return_value=review.Evidence(digest("changed"),{}, {})
        with self.assertRaisesRegex(InvalidEvidence,"changed_legacy_evidence"):
            self.lane.finalize(self.proof)
        self.db.execute.return_value.fetchone.return_value=(False,)
        with self.assertRaisesRegex(InvalidEvidence,"focus_publisher_busy"):
            self.lane.finalize(self.proof)
        self.lane.stop.deadline=0
        with self.assertRaises(review.fill.LimitReached):
            self.lane.finalize(self.proof)
        self.assertEqual(self.changes,[])

    def test_staging_replays_complete_receipt_without_fetch(self):
        job,lease,pages=self.lane.saved["campaigns"]
        entry=dict(pages[0].meta)
        entry.pop("capture_state")
        with patch.object(live,"_restore",return_value=iter([(entry,pages[0].body)])), \
             patch.object(review.collect,"_fetch") as fetch:
            result=self.lane.receive(self.db,CTX,lease,job,REQ.policy)
            self.assertEqual(result,pages)
            fetch.assert_not_called()
        with patch.object(queue,"fail",return_value="retry") as retry:
            self.lane.release_staged()
            self.assertEqual(retry.call_count,7)
            self.assertTrue(all(c.args[2]=="incomplete" for c in retry.call_args_list))

    def test_pending_foreign_window_blocks_legacy_mode(self):
        self.db.execute.return_value=[(digest("foreign"),)]
        with self.assertRaisesRegex(InvalidEvidence,"overlapping_log_window"):
            review._queue(self.db,CTX,REQ,NOW)

    def test_plan_no_transport_and_wrong_pin_or_late_start_never_dispatch(self):
        with patch.object(gaps,"connection",return_value=nullcontext((self.db,SCOPE))), \
             patch.object(gaps,"_session",return_value=(CTX,PROFILE)),patch.object(live,"_lock") as lock, \
             patch.object(review,"_plan",return_value=(self.proof,[],dict(status="planned",plan_sha256=PIN))), \
             patch.object(review,"ReviewLane") as lane:
            self.assertEqual(review.execute(280,20)["status"],"planned")
            lock.assert_not_called()
            with self.assertRaisesRegex(InvalidEvidence,"replan_required"):
                review.execute(280,20,pin=digest("stale"))
            live._now.return_value=NOW.replace(minute=16)
            with self.assertRaisesRegex(InvalidEvidence,"outside_history_slot"):
                review.execute(280,20,pin=PIN)
            lane.assert_not_called()

    def test_fixed_cli_only(self):
        self.enterContext(redirect_stdout(StringIO()))
        with patch.object(review,"execute",return_value={"status":"planned"}) as run:
            for bad in ([],["--plan","2026-11-30","2026-12-06"],["--fill","280","20"],
                        ["--plan","280","20",PIN],["--repair","280","20"]):
                self.assertEqual(review.main(bad),2)
            run.assert_not_called()
            self.assertEqual(review.main(["--plan","280","20"]),0)
            self.assertEqual(review.main(["--fill","280","20",PIN]),0)
