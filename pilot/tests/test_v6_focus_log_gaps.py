"""No network, OS tasks, secrets or business connections."""
from contextlib import nullcontext,redirect_stdout
from dataclasses import replace
from datetime import date,timedelta
from io import StringIO
import gzip
import hashlib
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

import v6_focus_log_gaps as gaps
from v6_metrics import InvalidEvidence,bounds
from v6_release import days
from v6_store import canonical,digest,scope_of


bf,ads,live=gaps.backfill,gaps.ads,gaps.live
DAY=date(2026,12,20)
D=timedelta(days=1)
NOW=bounds(DAY)[0]+timedelta(hours=8,minutes=27)
STORE,SID,PROFILE="GOTONOVO-US",42,"992"
CTX=dict(store_id=STORE,sid=SID,scope_id=gaps.focus.data_scope(SID),stage="preview",release_kind="focus",
         release_id=gaps.focus.MIN_RELEASE,last=DAY,first=DAY-381*D,closed_through=DAY-D,
         published=NOW-timedelta(minutes=10))
FIRST,LAST=DAY-9*D,DAY-3*D
REQ=gaps.request(CTX,PROFILE,NOW,FIRST,LAST)
TEMPLATES={live._scope(j):j for j in gaps._jobs(1,SID,PROFILE,DAY)}
PIN=digest("reviewed")


def receipts(first,last):
    return {(day,ads.LOG,role):ads.Batch(day,ads.LOG,role)
            for day in days(first,last) for role in gaps.ROLES}


def verified(day,role,version=gaps.V3,**changes):
    when=bounds(day)[1]+timedelta(minutes=5)
    return replace(ads.Batch(day,ads.LOG,role,state="captured",batch_id=digest(str(day)+role),
                             scope_id=digest(role),source="response",received_at=when,first_received_at=when,
                             rows=1,contract_version=version),**changes)


class SPLogs(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.return_value.fetchall.return_value=[]
        self.approved=dict(TEMPLATES)
        for ad in ("sb","sd"):
            for j in TEMPLATES.values():
                other=replace(j,sponsored_type=ad)
                self.approved[live._scope(other)]=other
        self.refs=receipts(FIRST,LAST)
        self.enterContext(patch.object(gaps.focus,"independent",return_value=True))
        self.enterContext(patch.object(gaps,"bound",return_value=(STORE,SID,PROFILE)))
        self.contracts={gaps.V2:gaps.endpoint_contract(1,gaps.V2_VERSION),
                        gaps.V3:gaps.endpoint_contract(1,gaps.V3_VERSION)}
        self.original=gaps._dictionary
        self.enterContext(patch.object(gaps,"_dictionary",return_value=self.contracts))
        self.replay=self.enterContext(patch.object(gaps,"_replay"))
        self.pick=self.enterContext(patch.object(ads,"select_batches",return_value=self.refs))
        self.enterContext(patch.object(bf.v6_context,"current",return_value=CTX))
        self.enterContext(patch.object(bf.v6_context,"binding",return_value=CTX))
        self.enterContext(patch.object(live,"_now",return_value=NOW))
        self.enterContext(patch.object(live,"approved",return_value=self.approved))
        self.enterContext(patch.object(live,"_authorize"))
        self.enterContext(patch.object(live,"windows_ad_capture",return_value=False))
        self.enterContext(patch.object(live.Policy,"guard"))

    def plan(self,req=REQ):
        return bf.plan(self.db,req)

    def day(self,day,version=gaps.V3):
        for role in gaps.ROLES:
            self.refs[day,ads.LOG,role]=verified(day,role,version)

    def test_365_closed_day_boundary_max_seven_dates_and_fixed_storage(self):
        req=gaps.request(CTX,PROFILE,NOW,DAY-365*D,DAY-359*D)
        self.assertEqual((req.max_jobs,req.max_requests,req.policy.ads),(49,147,(1,)))
        self.assertEqual((req.policy.storage_path,req.policy.min_free_mib,req.policy.max_db_mib),
                         ("/data",gaps.DATA_RESERVE_MIB,gaps.HISTORY_LIMIT_MIB))
        self.assertTrue(req.sp_logs_only)
        for a,b in ((DAY-366*D,DAY-365*D),(FIRST-D,LAST),(LAST,DAY-2*D),(LAST,FIRST)):
            with self.subTest(first=a,last=b),self.assertRaises(InvalidEvidence):
                gaps.request(CTX,PROFILE,NOW,a,b)
        for wrong in ((1,4),(4,),(48,)):
            with self.assertRaises(InvalidEvidence):
                replace(req,policy=replace(req.policy,ads=wrong))
        chunks=list(gaps.ranges(DAY-365*D,LAST))
        self.assertEqual([d for a,b in chunks for d in days(a,b)],days(DAY-365*D,LAST))
        self.assertTrue(all(0<=(b-a).days<7 for a,b in chunks))

    def test_exact_sp_seven_and_no_authorization_expansion(self):
        self.assertEqual(len(self.approved),21)
        _,items,report=self.plan()
        self.assertEqual(report["unapproved_variants"],{})
        self.assertEqual((len(items),report["eligible"],report["total_scopes"]),(49,49,49))
        self.assertEqual({(item.job.endpoint_id,item.job.sponsored_type) for item in items},{(1,"sp")})
        self.assertEqual(set(report["endpoints"]["1"]["approved_logs"]),{"sp/"+t for t in gaps.ROLES})
        self.assertTrue(all(x.job.filters["log_source"]=="all" and
                            x.job.filters["start_date"]==x.job.filters["end_date"]==x.job.report_date for x in items))
        self.assertEqual(self.pick.call_args.args[1]["published"],NOW)
        self.assertEqual(self.pick.call_args.args[2:],(FIRST,LAST,PROFILE,[ads.LOG]))
        self.approved.pop(next(iter(TEMPLATES)))
        with self.assertRaisesRegex(InvalidEvidence,"unapproved_sp_log_scope"):
            self.plan()

    def test_missing_lookup_is_not_permission_to_collect(self):
        self.refs.pop((FIRST,ads.LOG,"campaigns"))
        with self.assertRaisesRegex(InvalidEvidence,"missing_sp_log_proof"):
            self.plan()
        with patch.object(gaps,"bound",return_value=(STORE,SID,"999")):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_history_binding"):
                self.plan()

    def test_homogeneous_old_receipts_preserved_only_real_gaps_selected(self):
        self.day(FIRST,gaps.V2)
        self.day(FIRST+D)
        self.refs[FIRST+D,ads.LOG,"adGroups"]=verified(FIRST+D,"adGroups",state="empty",rows=0)
        self.refs[FIRST+2*D,ads.LOG,"adGroups"]=verified(FIRST+2*D,"adGroups",state="empty",rows=0)
        _,items,report=self.plan()
        self.assertEqual(report["states"],{"missing":34,"captured":13,"empty":2})
        self.assertFalse(any(x.state in bf.DUE and x.key.report_date<=FIRST+D for x in items))
        self.assertEqual(self.replay.call_count,15)
        self.assertFalse(gaps._compatible(self.contracts))
        self.assertTrue(gaps._compatible({gaps.V2:{"a":1},gaps.V3:{"a":1,"v2_status":"observed"}}))

    def test_v1_fragments_incomplete_v2_and_mixed_versions_go_to_review(self):
        for role in gaps.ROLES[:5]:
            self.refs[FIRST,ads.LOG,role]=verified(FIRST,role,"legacy+lx-ads/1.0.0")
        self.refs[FIRST+D,ads.LOG,"adGroups"]=verified(FIRST+D,"adGroups",gaps.V2)
        self.day(FIRST+2*D)
        self.refs[FIRST+2*D,ads.LOG,"campaigns"]=verified(FIRST+2*D,"campaigns",gaps.V2)
        _,items,report=self.plan()
        self.assertEqual(report["eligible"],28)
        self.assertTrue(all(x.state.startswith("review") for x in items if x.key.report_date<=FIRST+2*D))

    def test_unverified_receipts_do_not_authorize_a_repull_or_partial_sibling_calls(self):
        for n,changes in enumerate((dict(source="extracted"),dict(state="intraday_only"),dict(state="conflict"),
                                    dict(state="unprojected"),dict(state="missing",reason="empty_profile_unproven"),
                                    dict(rows=0),dict(reason="invalid"))):
            d=FIRST+n*D
            self.refs[d,ads.LOG,"campaigns"]=verified(d,"campaigns",**changes)
        _,items,report=self.plan()
        self.assertEqual(report["eligible"],0)
        self.assertTrue(all(x.state not in bf.DUE for x in items))
        self.replay.assert_not_called()

    def test_replay_failure_and_pending_live_queue_are_not_missing(self):
        self.day(FIRST)
        self.replay.side_effect=InvalidEvidence("invalid_original")
        scheduled=next(iter(TEMPLATES))
        self.db.execute.return_value.fetchall.return_value=[(scheduled,LAST)]
        _,items,report=self.plan()
        self.assertEqual(report["states"]["review_receipt"],7)
        self.assertEqual(report["states"]["scheduled"],1)
        self.assertEqual(report["eligible"],41)

    def test_pin_covers_actual_receipt_identity_cutoff_and_limits(self):
        key=(FIRST,ads.LOG,"keywords")
        self.refs[key]=verified(FIRST,"keywords")
        pin=self.plan()[2]["plan_sha256"]
        self.assertNotEqual(pin,self.plan(replace(REQ,cutoff_minute=58))[2]["plan_sha256"])
        self.assertNotEqual(pin,self.plan(replace(REQ,max_seconds=690))[2]["plan_sha256"])
        self.refs[key]=replace(self.refs[key],batch_id=digest("replacement"))
        self.assertNotEqual(pin,self.plan()[2]["plan_sha256"])
        with patch.object(live,"_lock") as lock,patch.object(bf.Lane,"capture") as capture:
            opts=MagicMock()
            args=SimpleNamespace(action="run",connector="relay",plan_sha256=pin)
            with self.assertRaisesRegex(InvalidEvidence,"replan_required"):
                bf._execute(self.db,REQ,args,host_options=opts)
            lock.assert_called_once()
            opts.assert_not_called()
            capture.assert_not_called()

    def test_time_budget_includes_final_transport_guard_and_rate_floor(self):
        recovery=gaps.request(CTX,PROFILE,NOW,LAST-D,LAST,seconds=220,cutoff_minute=5)
        start=NOW.replace(hour=7,minute=0,second=25,microsecond=0)
        gaps.check_slot(recovery,start,14)
        for t in (start.replace(second=46),start.replace(minute=6),start.astimezone(gaps.PT).replace(hour=0)):
            with self.assertRaisesRegex(InvalidEvidence,"outside_history_slot"):
                gaps.check_slot(recovery,t,14)
        with self.assertRaisesRegex(InvalidEvidence,"invalid_history_budget"):
            gaps.request(CTX,PROFILE,NOW,LAST-D,LAST,seconds=266,cutoff_minute=5)
        early=gaps.request(CTX,PROFILE,NOW,LAST-D,LAST,seconds=155,cutoff_minute=20)
        gaps.check_slot(early,NOW.replace(minute=13),14)
        for minute in (6,11,17,20,21,22,26):
            with self.subTest(early=minute),self.assertRaisesRegex(InvalidEvidence,"outside_history_slot"):
                gaps.check_slot(early,NOW.replace(minute=minute),14)
        req=gaps.request(CTX,PROFILE,NOW,LAST-D,LAST,seconds=130)
        gaps.check_slot(req,NOW.replace(minute=56),14)
        for clock in (NOW.replace(minute=25),NOW.replace(minute=56,second=16),NOW.replace(minute=59)):
            with self.assertRaisesRegex(InvalidEvidence,"outside_history_slot"):
                gaps.check_slot(req,clock,14)
        with self.assertRaisesRegex(InvalidEvidence,"invalid_history_budget"):
            gaps.check_slot(replace(req,max_seconds=122),NOW,14)
        with self.assertRaisesRegex(InvalidEvidence,"outside_history_slot"):
            gaps.check_slot(replace(req,cutoff_minute=58),NOW.replace(minute=56),14)
        with self.assertRaises(InvalidEvidence):
            replace(req,cutoff_minute=60)

    def test_only_pinned_missing_sp_runs_with_shared_budget_and_never_calls_recover(self):
        for d in days(FIRST,LAST):
            self.day(d)
        self.refs[LAST,ads.LOG,"keywords"]=ads.Batch(LAST,ads.LOG,"keywords")
        args=SimpleNamespace(action="plan",connector="relay")
        options=MagicMock(return_value={})
        with patch.object(live,"_lock") as lock,patch.object(bf.Lane,"capture",return_value={"status":"empty"}) as cap:
            report,rc=bf._execute(self.db,REQ,args,host_options=options)
            lock.assert_not_called()
            options.assert_not_called()
            self.assertEqual((rc,report["eligible"]),(0,1))
            args.action,args.plan_sha256="run",report["plan_sha256"]
            result,rc=bf._execute(self.db,REQ,args,host_options=options)
            self.assertEqual((rc,result["attempted"],result["publication"]),(0,1,False))
            lock.assert_called_once()
            options.assert_called_once()
            item=cap.call_args.args[0]
            self.assertEqual((item.job.sponsored_type,item.job.operate_type,item.key.report_date),("sp","keywords",LAST))
            args.action="recover"
            with self.assertRaises(InvalidEvidence):
                bf._execute(self.db,REQ,args,host_options=options)

    def test_dictionary_checks_both_hash_and_document(self):
        records=[(v,ads.LOG,digest(canonical(spec)),spec) for v,spec in
                 [(gaps.V2_VERSION,self.contracts[gaps.V2]),(gaps.V3_VERSION,self.contracts[gaps.V3])]]
        self.db.execute.return_value=records
        self.assertEqual(self.original(self.db),self.contracts)
        self.db.execute.return_value=[(*records[0][:3],{}),records[1]]
        self.assertEqual(set(self.original(self.db)),{gaps.V3})
        self.db.execute.return_value=[records[0]]
        with self.assertRaisesRegex(InvalidEvidence,"ad_contract_mismatch"):
            self.original(self.db)

    def test_command_only_allows_controlled_dates_budget_and_digest(self):
        self.enterContext(redirect_stdout(StringIO()))
        args=["--plan",str(FIRST),str(LAST)]
        with patch.object(gaps,"window",return_value={"returncode":0}) as run:
            for bad in (args+["--profile","42"],args+["--seconds","30","--seconds","20"],
                        ["--fill",str(FIRST),str(LAST)],args+["--ads","1"]):
                self.assertEqual(gaps.main(bad),2)
            run.assert_not_called()
            self.assertEqual(gaps.main(["--fill",str(FIRST),str(LAST),PIN,
                                       "--seconds","130","--cutoff-minute","59"]),0)
            run.assert_called_once_with(FIRST,LAST,pin=PIN,seconds=130,cutoff_minute=59)
        with patch.object(gaps,"connection",return_value=nullcontext((self.db,(STORE,SID,PROFILE)))), \
             patch.object(gaps,"_session",return_value=(CTX,PROFILE)), \
             patch.dict(gaps.environ,RUIYI_FOCUS_OPENAPI="relay"),patch.object(bf,"_execute") as execute:
            with self.assertRaises(InvalidEvidence):
                gaps.window(FIRST,LAST,pin="not a digest")
            live._now.return_value=NOW.replace(minute=22)
            with self.assertRaisesRegex(InvalidEvidence,"outside_history_slot"):
                gaps.window(FIRST,LAST,pin=PIN)
            execute.assert_not_called()


class Replay(TestCase):
    def test_historical_wire_hash_raw_row_and_every_projected_field_are_required(self):
        db=MagicMock()
        job=next(gaps._jobs(1,SID,PROFILE,FIRST))
        query=job.request(1000,1,0,None)
        scope=dict(scope_of(ads.LOG,query),profile_id=PROFILE)
        ref=verified(FIRST,"campaigns",gaps.V2,scope_id=live._scope(job))
        row=dict(profile_id=PROFILE,sponsored_type="sp",campaign_id="17",ad_group_id=None,
                 operate_type="campaigns",function_name="WebPage",object_id="17",change_type="update",
                 operate_time=str(FIRST)+" 08:09:10",
                 operate_before=[dict(code="BUDGET_AMOUNT",value="8.00"),dict(code="PLACEMENT_TOP",value="10")],
                 operate_after=[dict(code="BUDGET_AMOUNT",value="7.00"),dict(code="PLACEMENT_TOP",value="20")])
        raw=canonical(dict(code=0,data=[row],total=1)).encode()
        body=gzip.compress(raw)
        cursor=db.cursor.return_value.__enter__.return_value
        cursor.__iter__.return_value=[(1,1,canonical(row),ref.received_at)]
        def execute(sql,args):
            cur=MagicMock()
            if "FROM v6.dwd_ad_operation_timeline d" in sql:
                cur.fetchone.return_value=(FIRST,FIRST,1,scope,gaps.V2,2)
            elif "FROM v6.sys_batch b JOIN v6.ods_response" in sql:
                checksum=hashlib.sha256(body).digest() if issue!="body" else b"bad"
                cur.fetchall.return_value=[(FIRST,FIRST,1,scope,"response",1,query,digest(canonical(query)),
                                            ref.received_at,1,1,digest(raw),body,checksum)]
            elif "FULL JOIN actual" in sql:
                cur.fetchone.return_value=(1,int(issue=="raw"))
            elif "FROM expected e" in sql:
                self.assertIn("BUDGET_CHANGE",args[0])
                self.assertIn("PLACEMENT_ADJUST",args[0])
                cur.fetchone.return_value=(1,1) if issue=="projected" else None
            else:
                self.fail("unexpected SQL or mutation")
            return cur
        db.execute.side_effect=execute
        for issue in ("body","raw","projected",None):
            state=gaps._grade(db,CTX,PROFILE,ref,{gaps.V2:{}},{})
            self.assertEqual(state,"review_receipt" if issue else "captured")

    def test_finishing_after_deadline_cannot_commit_the_expired_round(self):
        db=MagicMock()
        job=next(gaps._jobs(1,SID,PROFILE,FIRST))
        task=bf.task(CTX,job)
        lease=bf.queue.Lease(task.store_id,task.endpoint,task.scope_id,task.report_date,task.phase,
                             task.slot,"lease",NOW+timedelta(hours=1),1,"run",1,1,1)
        budget=bf.Budget(REQ)
        lane=bf.Lane(db,CTX,REQ.policy,{"grant":MagicMock()},budget)
        def completed(*args):
            budget.deadline=0
            return {"status":"captured"}
        with patch.object(live,"_authorize"),patch.object(live.Policy,"guard"), \
             patch.object(bf.queue,"enqueue"),patch.object(bf.queue,"claim",return_value=lease), \
             patch.object(bf,"_receive",return_value=["saved"]),patch.object(bf,"_complete",side_effect=completed), \
             patch.object(bf.queue,"fail",return_value="retry") as fail:
            result=lane.capture(bf.Item(job,task,"resume"))
        self.assertEqual(result,dict(status="retry",reason="budget"))
        self.assertEqual(fail.call_args.args[2],"incomplete")
