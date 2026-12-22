"""Synthetic PT rollover checks. No server, network, scheduler or credentials."""
from datetime import date,datetime,timedelta,timezone
from unittest import TestCase
from unittest.mock import MagicMock,Mock,patch

import test_v6_focus_api_ads as fixture
import v6_ad_backfill as backfill
import v6_ad_routes as ads
import v6_focus_api_ads as lane
import v6_focus_capture as capture
import v6_focus_job as job
import v6_focus_log_gaps as gaps
import v6_focus_release as release
import v6_history_worker as history
from v6_metrics import PT,InvalidEvidence,bounds
from v6_store import digest


DAY=timedelta(days=1)
TODAY=date(2026,12,21)
MIDNIGHT=bounds(TODAY)[0]
SCOPE=(fixture.SHOP,fixture.SID,fixture.PROFILE)
BEIJING=timezone(timedelta(hours=8))


def stamp(hour,minute,second=0):
    return datetime(2026,12,21,hour,minute,second,tzinfo=BEIJING).astimezone(timezone.utc)


class Rollover(TestCase):
    def test_live_tasks_separate_intraday_first_close_and_final_revision(self):
        self.assertEqual(MIDNIGHT,stamp(16,0))
        for day in (TODAY,date(2026,3,9),date(2026,11,2)):
            first=day-2*DAY
            job6,=lane._jobs(6,SCOPE[1],SCOPE[2],first)
            last_live=lane._task(SCOPE[0],job6,bounds(first)[1]-timedelta(seconds=1),0)
            close=lane._task(SCOPE[0],job6,bounds(day-DAY)[0]+timedelta(minutes=6),1)
            revision=lane._task(SCOPE[0],job6,bounds(day)[0]+timedelta(minutes=6),2)
            self.assertEqual(len({x.task_key for x in (last_live,close,revision)}),3)
            self.assertEqual(revision.slot,bounds(day)[0]+timedelta(seconds=5))
            self.assertEqual(lane._task(SCOPE[0],job6,bounds(day)[1]-timedelta(seconds=1),2),revision)
            self.assertLess(last_live.slot,close.slot)
            self.assertLess(close.slot,revision.slot)

    def test_d2_freshness_checks_first_page_even_when_last_page_seen_after_midnight(self):
        day=TODAY-2*DAY
        j,=lane._jobs(6,SCOPE[1],SCOPE[2],day)
        scope=lane.live._scope(j)
        db=MagicMock()
        limit=MIDNIGHT+timedelta(minutes=6)
        for state in ("captured","empty"):
            ref=ads.Batch(day,j.path,"",state=state,batch_id=digest("prior"),scope_id=scope,
                          received_at=limit,source="response",rows=int(state=="captured"))
            with patch.object(ads,"select_batches",return_value={(day,j.path,""):ref}):
                def grade(seen):
                    db.execute.return_value=[(ref.batch_id,seen,limit)]
                    return backfill._coverage(db,fixture.CTX,{scope:j},day,day,limit,fresh_since=MIDNIGHT)[day,scope]
                self.assertEqual(grade(MIDNIGHT-timedelta(microseconds=1)),"revision_due")
                self.assertEqual(grade(MIDNIGHT),state)
                self.assertEqual(grade(limit+timedelta(seconds=1)),"conflict")

    def test_hour_and_day_changes_stop_product_transport_and_preserve_frozen_prefix(self):
        before=MIDNIGHT-timedelta(seconds=1)
        window=job._Round(Mock(),SCOPE,before,None,job.time.monotonic())
        with patch.object(job,"_clock",return_value=MIDNIGHT),patch.object(job.v6_primary,"current_primary") as api:
            with self.assertRaisesRegex(job._Deferred,"focus_hour_changed"):
                window.product_check(SCOPE[1],TODAY-DAY,[])
            api.assert_not_called()
        days=release.days(release.FIRST,TODAY-DAY)
        old={d:digest(str(d)) for d in days}
        new={d:digest("new/"+str(d)) for d in release.days(TODAY-2*DAY,TODAY)}
        result=release._next(old,release.FIRST,TODAY,new)
        self.assertEqual(result,{**old,**new})
        self.assertEqual(result[TODAY-3*DAY],old[TODAY-3*DAY])
        with self.assertRaisesRegex(InvalidEvidence,"stale_focus_close"):
            release._next(old,release.FIRST,TODAY,{**new,TODAY-DAY:old[TODAY-DAY]})

    def test_actual_product_slot_fences_at_2153_and_2200(self):
        for start,seconds,ok in ((stamp(21,49),299,True),(stamp(21,49),300,False),
                                 (stamp(21,51,15),164,True),(stamp(21,51,15),165,False),
                                 (stamp(21,53,59),0,True),(stamp(22,0),0,False),
                                 (MIDNIGHT,0,False),(stamp(16,22),0,True)):
            when=start+timedelta(seconds=seconds)
            with self.subTest(when=when),patch.object(job,"_clock",return_value=when):
                window=job._Round(Mock(),SCOPE,start,None,job.time.monotonic())
                if ok:
                    window._before_rpc()
                else:
                    with self.assertRaisesRegex(job._Deferred,"wait_expired"):
                        window._before_rpc()
        self.assertEqual(history._reserved(Mock(),dict(now=stamp(22,0))),"hourly_priority")

    def test_first_five_minutes_exclude_pt_midnight_and_require_transport_margin(self):
        begin,end=TODAY-360*DAY,TODAY-354*DAY
        ctx=dict(first=TODAY-365*DAY,last=TODAY,closed_through=TODAY-DAY,published=MIDNIGHT)
        req=gaps.request(ctx,SCOPE[2],stamp(18,0),begin,end,seconds=152,cutoff_minute=5)
        for when in (stamp(17,0,10),stamp(18,0,10),stamp(19,0,10),stamp(20,1,53)):
            gaps.check_slot(req,when,7)
        for when in (stamp(16,0,10),stamp(20,1,54),stamp(20,5)):
            with self.assertRaisesRegex(InvalidEvidence,"outside_history_slot"):
                gaps.check_slot(req,when,7)
        with self.assertRaisesRegex(InvalidEvidence,"outside_focus_history"):
            gaps.request(dict(ctx,last=TODAY-DAY),SCOPE[2],MIDNIGHT,begin,end,seconds=152,cutoff_minute=5)

    def test_same_hour_reuses_three_product_receipts_without_ad_only_republish(self):
        now=stamp(21,49)
        prior=stamp(21,22)
        db=MagicMock()
        db.info.transaction_status=release.TransactionStatus.IDLE
        db.execute.return_value.fetchone.return_value=(True,)
        full={d:digest(str(d)) for d in release.days(release.FIRST,TODAY)}
        old=dict(last=TODAY,batches=full,release_id=1000000117,product_received_at=prior,
                 published=prior+timedelta(seconds=3))
        latest=lambda db,scope,d:(full[d],prior)
        monitor=Mock()
        with patch.object(capture,"_clock",return_value=now) as clock,patch.object(capture,"_service"),\
             patch.object(capture,"_context",return_value=dict(published=prior)),\
             patch.object(capture,"_latest",side_effect=latest),patch.object(capture,"_result",return_value="archive"),\
             patch.object(release,"bound",return_value=SCOPE),patch.object(release,"head",return_value=old),\
             patch.object(release,"_capacity"),patch.object(release.focus,"independent",return_value=False),\
             patch.object(release,"_verify_dates"),patch.object(release,"_materialize") as project:
            for day in release.days(TODAY-2*DAY,TODAY):
                self.assertEqual(capture._collect(db,SCOPE,day,monitor),"archive")
            monitor.product_check.assert_not_called()
            self.assertEqual(release.publish(db),dict(status="preserved",release_id=old["release_id"],recovered_days=0))
            clock.return_value=stamp(22,0)
            with self.assertRaisesRegex(InvalidEvidence,"incomplete_focus_round"):
                release.publish(db)
            project.assert_not_called()


class AdDeadline(TestCase):
    def test_first_hour_has_time_for_two_closes_without_overlapping_publication(self):
        import v6_api_ads_host as host
        for date_of in (fixture.DAY,fixture.DAY-100*DAY):
            midnight=lane.bounds(date_of)[0]
            self.assertEqual(host._rolling_seconds(midnight+timedelta(minutes=6)),780)
            self.assertEqual(host._rolling_seconds(midnight+timedelta(minutes=6,seconds=53)),727)
            self.assertEqual(host._rolling_seconds(midnight+timedelta(minutes=66)),660)

    def setUp(self):
        self.f=fixture.FocusApiAds()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def test_d2_active_timeout_requires_proof_before_reopening_the_same_manual_slot(self):
        f=self.f
        requested=fixture.DAY-2*DAY
        f.state[requested,6]="revision_due"
        f.state[requested,4]="revision_due"
        f.api.transport.post.return_value.content=f.page(day=requested)
        with patch.object(lane.live,"_receive",side_effect=lane._Expired("time_budget")):
            result=lane.run(f.db,f.api,ids=(6,4),ages=(2,),max_jobs=2,max_seconds=660)
        self.assertEqual(result["status"],"incomplete")
        self.assertEqual([x["status"] for x in result["items"]],["failed","deferred"])
        self.assertEqual(f.fail.call_args.kwargs["max_attempts"],1)
        self.assertEqual(f.fail.call_args.args[2],"timeout")
        self.assertEqual(f.claim.call_count,1)
        f.finished.assert_not_called()
        f.ingest.assert_not_called()
        f.status.side_effect=lambda db,shop,key:dict(status="failed",reason="timeout") if key in f.tasks else None
        outcome=lane.plan(f.db,ids=(6,4),ages=(2,))
        self.assertEqual([x["status"] for x in outcome["items"]],["blocked","due"])

    def test_closed_timeout_allows_no_page_or_complete_replay_only(self):
        f=self.f
        when=fixture.NOW
        day=fixture.DAY-2*DAY
        f.state[day,6]="revision_due"
        job=next(lane._jobs(6,fixture.SID,fixture.PROFILE,day))
        task=lane._task(fixture.SHOP,job,when,2)
        prior=dict(status="failed",reason="timeout",attempt=1,phase="manual",report_date=day,
                   slot=task.slot,batch_id=None,lease_until=None,paused=False,not_before=when,gate_until=None,
                   page=1,offset=2,total=2)
        f.status.return_value=prior
        for edit in [dict(attempt=3),dict(attempt=2,page=0,offset=0,total=None),dict(reason="validation"),dict(offset=1),dict(paused=True),
                     dict(slot=when),dict(batch_id="a"*64),dict(gate_until=when+DAY)]:
            f.status.return_value=dict(prior,**edit)
            self.assertEqual(lane.plan(f.db,ids=(6,),ages=(2,))["counts"],{"blocked":1})
        for edit in ({},dict(page=0,offset=0,total=None),dict(attempt=2,page=1,offset=0,total=0)):
            f.status.return_value=dict(prior,**edit)
            self.assertEqual(lane.plan(f.db,ids=(6,),ages=(2,))["counts"],{"due":1})
        f.status.return_value=prior
        with patch.object(lane,"_reopen_timeout",side_effect=lane._Unavailable()) as reopen:
            result=lane.run(f.db,f.api,ids=(6,),ages=(2,))
            reopen.assert_called_once_with(f.db,task)
            self.assertEqual(result["items"][0]["status"],"waiting")
            f.api.authenticate.assert_not_called()
        f.state[day,6]="captured"
        self.assertEqual(lane.plan(f.db,ids=(6,),ages=(2,))["counts"],{"retained":1})

    def test_provider_error_exposes_only_numeric_protocol_codes(self):
        f=self.f
        for code in ("provider_30101","http_400","provider_30101 body"):
            with patch.object(lane.live,"_receive",side_effect=lane.live.collect.CaptureError(code)):
                item=f.one()["items"][0]
                self.assertEqual(item.get("provider_status"),None if " " in code else code)

    def test_unconfirmed_close_is_never_replaced_by_another_network_request(self):
        self.f.covered.side_effect=InvalidEvidence("incomplete_ad_projection")
        answer=lane.plan(self.f.db,ids=(6,),ages=(1,2))
        self.assertEqual([x["reason"] for x in answer["items"]],["closed_evidence_unverified"]*2)
        self.f.claim.assert_not_called()
        self.f.api.transport.post.assert_not_called()

    def test_one_normal_capture_classifies_the_final_log_response_without_reissuing(self):
        import json
        f=self.f
        f.api.transport.post.return_value.status_code=200
        f.api.transport.post.return_value.content=json.dumps(dict(
            code=102,message="操作日志不支持查询当天数据",request_id="hidden-source-token"
        ),ensure_ascii=False).encode()
        def denied(send,**options):
            send()
            raise lane.live.collect.ProbeError("private error text")
        f.api.request.side_effect=denied
        result=lane.run(f.db,f.api,ids=(1,),ages=(0,),max_jobs=1)
        self.assertEqual(result["items"][0]["log_note"],dict(reason="today_excluded",source="message"))
        self.assertEqual(result["items"][0]["provider_status"],"provider_102")
        self.assertEqual(f.api.transport.post.call_count,1)
        self.assertNotIn("hidden-source-token",str(result))
        self.assertNotIn("private error text",str(result))
        f.ingest.assert_not_called()
