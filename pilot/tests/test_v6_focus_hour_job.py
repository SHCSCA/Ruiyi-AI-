"""Authority, calendar, receipt and retry checks for the group-only host lane."""
from contextlib import nullcontext
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import v6_focus_hour_job as job
from v6_metrics import InvalidEvidence
from test_v6_focus_group_hours import LIVE, AT, PIN, PROFILE, SHOP, SID, CID, raw


class HourlyHost(TestCase):
    def setUp(self):
        self.ctx=dict(store_id=SHOP,sid=SID,release_id=PIN,last=LIVE,published=AT,
                      batches={LIVE-timedelta(days=i):str(i) for i in range(4)})
        self.db=MagicMock()
        self.reader=MagicMock()
        self.db.execute.return_value.fetchone.return_value=(True,)
        self.enterContext(patch.object(job.ads,'_session',return_value=(self.ctx,PROFILE)))
        self.enterContext(patch.object(job,'bound',return_value=(SHOP,SID,PROFILE)))
        self.current=self.enterContext(patch.object(job,'current',return_value=self.ctx))
        self.enterContext(patch('w3_ad_clock.advertising',side_effect=lambda db,ctx:ctx))
        self.enterContext(patch.object(job.live,'_lock'))
        self.clock=self.enterContext(patch.object(job.live,'_now',return_value=AT))
        self.auth=self.enterContext(patch.object(job.live,'approved',return_value={'old':'not a campaign list'}))
        self.storage=self.enterContext(patch.object(job.live.Policy,'guard'))
        self.queue=self.enterContext(patch.object(job.queue,'status',return_value=None))
        self.discover=self.enterContext(patch.object(job,'discover',return_value=(int(CID),)))
        self.connect=self.enterContext(patch.object(job.primary,'connect',return_value=nullcontext(MagicMock())))
        self.authorize=self.enterContext(patch.object(job._HourlyLane,'authorize'))
        self.capture=self.enterContext(patch.object(job._HourlyLane,'capture',
                  return_value={'status':'captured','rows':24}))

    def test_three_days_only_and_ids_come_from_their_own_reports(self):
        self.discover.side_effect=[tuple(range(1,52)),(),(8,)]
        data=job.run(self.db,self.reader,collect=True)
        self.assertEqual(data['attempted'],3)
        self.assertEqual([c.args[3] for c in self.discover.call_args_list],
                         [LIVE-timedelta(days=i) for i in (0,1,2)])
        calls=[c.args[0] for c in self.capture.call_args_list]
        self.assertEqual([c.job.campaign_ids for c in calls],[tuple(range(1,51)),(51,),(8,)])
        self.assertEqual([c.age for c in calls],[0,0,2])
        self.assertTrue(all(c.job.endpoint_id==27 and c.job.profile_id==PROFILE for c in calls))
        self.assertEqual(data['counts']['no_eligible_campaign'],1)
        self.connect.assert_called_once_with(SID)

    def test_dry_run_and_empty_scope_never_open_remote_session(self):
        self.assertEqual(job.run(self.db,self.reader)['counts'],{'due':3})
        policy=self.auth.call_args.args[2]
        self.assertEqual((policy.max_db_mib,policy.min_free_mib),(23054,4629))
        self.discover.return_value=()
        self.assertEqual(job.run(self.db,self.reader,collect=True)['attempted'],0)
        self.connect.assert_not_called()
        self.capture.assert_not_called()

    def test_wrong_day_wrong_binding_or_unregistered_contract_is_withheld(self):
        for bad in (3,-1,True,'1'):
            with self.assertRaises(InvalidEvidence):job._jobs(self.ctx,PROFILE,LIVE,bad,(15,))
        for ids in ((0,), (True,), ('12',), (2,2), (12,5)):
            with self.assertRaises(InvalidEvidence):job._jobs(self.ctx,PROFILE,LIVE,0,ids)
        self.clock.return_value=AT+timedelta(days=1)
        with self.assertRaisesRegex(InvalidEvidence,'awaiting_today_release'):
            job.run(self.db,self.reader,collect=True)
        self.clock.return_value=AT
        self.auth.return_value={}
        with self.assertRaisesRegex(InvalidEvidence,'unverified_hour_contract'):
            job.run(self.db,self.reader,collect=True)
        self.auth.return_value={'ok':True}
        self.current.side_effect=[self.ctx,dict(self.ctx,release_id=PIN+1)]
        with self.assertRaisesRegex(InvalidEvidence,'hour_binding_changed'):
            job.run(self.db,self.reader,collect=True)
        self.discover.assert_not_called()
        self.connect.assert_not_called()

    def test_idempotence_rechecks_the_committed_batch_and_never_replays_a_conflict(self):
        self.queue.return_value={'status':'captured','batch_id':'already'}
        def coverage(db,ctx,templates,first,last,now,expected):
            self.assertEqual(expected,'already')
            return {(first,next(iter(templates))):{0:'intraday_only',1:'captured',2:'conflict'}[(LIVE-first).days]}
        with patch.object(job.ads.backfill,'_coverage',side_effect=coverage):
            report=job.run(self.db,self.reader,collect=True)
        self.assertEqual(report['counts'],{'retained':2,'blocked':1})
        self.assertEqual(report['status'],'incomplete')
        self.connect.assert_not_called()

    def test_limit_failure_preserves_unattempted_items(self):
        self.capture.return_value={'status':'retry','reason':'rate_limit'}
        report=job.run(self.db,self.reader,collect=True)
        self.assertEqual(report['counts'],{'retry':1,'deferred':2})
        self.capture.assert_called_once()

    def test_a_repaired_d2_uses_its_review_without_reopening_failed_queue_entry(self):
        self.queue.side_effect=[None,None,dict(status="failed",reason="validation")]
        with patch("w12_hours.reviewed",return_value=1) as review:
            out=job.run(self.db,self.reader)
            review.assert_called_once()
        self.assertEqual(out["items"][-1]["reason"],"reviewed_isolation")
        self.assertEqual(out["items"][-1]["status"],"retained")
        self.capture.assert_not_called()
        self.connect.assert_not_called()

    def test_no_retarget_and_validate_rows_inside_the_writers_transaction(self):
        now,policy,plans,_=job._prepare(self.db,self.ctx,PROFILE,self.reader)
        lane=job._HourlyLane(self.db,self.ctx,policy,now,100,plans)
        item=plans[0][0]
        lane._check_item(item)
        other=job._jobs(self.ctx,PROFILE,LIVE,0,(9999,))[0]
        with self.assertRaises(InvalidEvidence):
            lane._check_item(job.ads._Item(other,job.ads._task(SHOP,other,now,0),0,'due'))
        result={'state':'captured','status':'captured','batch':'first','rows':1}
        with patch.object(job.ads._Lane,'_commit',return_value=result):
            self.db.execute.return_value=[(1,raw(day=LIVE))]
            self.assertEqual(lane._commit(None,item.job,[]),result)
            for patch_row in (dict(cost=Decimal('-1')),dict(hour=24),dict(group_id='44'),
                              dict(profile_id=1),dict(campaign_id=9999),dict(impressions=None)):
                self.db.execute.return_value=[(1,raw(day=LIVE,**patch_row))]
                with self.assertRaisesRegex(InvalidEvidence,'invalid_hourly_receipt'):
                    lane._commit(None,item.job,[])

    def test_recovered_slot_runs_the_same_group_hour_checks_before_handoff(self):
        self.clock.return_value=AT+timedelta(hours=1)
        now,policy,plans,_=job._prepare(self.db,self.ctx,PROFILE,self.reader)
        lane=job._HourlyLane(self.db,self.ctx,policy,now,100,plans)
        fresh=plans[0][0]
        old=job.ads._task(SHOP,fresh.job,AT,0)
        self.queue.return_value=dict(status="retry",phase="intraday",report_date=LIVE,
                                     batch_id=None,slot=old.slot)
        result=dict(status="captured",state="captured",batch="old",rows=2)
        lease=SimpleNamespace(page=1,total=2,offset=2)
        with patch.object(job.ads,"_claim",return_value=lease), \
             patch.object(job.live,"_receive",return_value=[SimpleNamespace(observed=AT)]) as receive, \
             patch.object(job.live,"_complete",return_value=result):
            for bad in (raw(day=LIVE,clicks=7),raw(h=2,day=LIVE,cost=Decimal("-3"))):
                self.db.execute.return_value=[(1,raw(day=LIVE)),(2,bad)]
                with self.assertRaisesRegex(job.ads._PriorPending,"prior_receipt_unverified"):
                    lane._previous(fresh,old.task_key)
            self.db.execute.return_value=[(1,raw(day=LIVE)),(2,raw(h=2,day=LIVE))]
            lane._previous(fresh,old.task_key)
            self.assertEqual(receive.call_count,3)
            receive.assert_called_with(self.db,lease,fresh.job,policy)
            self.connect.assert_not_called()

    def test_missing_snapshots_are_tracked_separately_from_zero_eligible_campaigns(self):
        def no_snapshot(db,ctx,profile,day,*,audit):
            audit.update(reason="same_day_snapshot_unavailable")
            return ()
        self.discover.side_effect=no_snapshot
        result=job.run(self.db,self.reader,collect=True)
        self.assertEqual(result["status"],"missing_evidence")
        self.assertEqual(len(result["missing_evidence"]),3)
        self.connect.assert_not_called()
        self.discover.side_effect=None
        self.discover.return_value=()
        self.assertEqual(job.run(self.db,self.reader,collect=True)["status"],"complete")

    def test_cli_rejects_dates_profiles_and_campaigns(self):
        for args in ([],['--rolling','--today'],['--profile','1'],['--campaign','1']):
            self.assertEqual(job.main(args),2)
        self.connect.assert_not_called()
