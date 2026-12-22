"""Pacific three-date planner and all-or-nothing single-receipt path."""
from contextlib import nullcontext
from datetime import datetime, timezone, timedelta
import os
import unittest
from unittest.mock import MagicMock, patch

import v6_recent_terms as terms
import v6_schedule as schedule
import v6_worker as worker
from v6_metrics import PT, InvalidEvidence, PERFORMANCE
from v6_release import product_scope
from v6_queue import Task


CTX=dict(store_id='GOTONOVO-US',sid=234,stage='preview',scope_id=product_scope(234))
NOW=datetime(2026,12,15,5,15,tzinfo=timezone.utc)
DAY=timedelta(days=1)
TODAY=NOW.astimezone(PT).date()
ENV={'RUIYI_V6_RECENT_DAYS':'3'}


class Recent(unittest.TestCase):
    def test_window_and_repeated_hour(self):
        for hour in (8,9):
            now=datetime(2026,11,1,hour,30,tzinfo=timezone.utc)
            self.assertEqual(now.astimezone(PT).hour,1)
            recent=schedule.recent_tasks(CTX,now)
            self.assertEqual([t.slot.hour for t in recent],[hour,hour])
            self.assertTrue(all(t.slot.second==1 for t in recent))
            self.assertEqual([str(x.report_date) for x in recent],['2026-10-31','2026-10-30'])
            self.assertTrue(all(x.phase=='manual' for x in recent))
        self.assertEqual([str(x.report_date) for x in schedule.recent_tasks(CTX,NOW)],
                         ['2026-12-13','2026-12-12'])

    def test_preflight_never_plans_old_reports_or_controls(self):
        with patch.dict(os.environ,ENV),patch.object(schedule,'_release',return_value={'release_id':73}), \
                patch('v6_local_close.validate_schedule'),patch.object(schedule,'historical',side_effect=AssertionError()), \
                patch('v6_periods.planned',side_effect=AssertionError()):
            _,past,_,report=schedule.schedule(None,CTX,schedule.Policy(interval=3600,history_days=3),NOW)
        self.assertEqual((past,report['period_controls'],report['slots']),([],0,{'intraday':1,'manual':2}))

    def test_midnight_distinguishes_close_history_and_hourly_correction(self):
        from v6_product_history import _task
        from v6_metrics import bounds
        for day in (TODAY,datetime(2026,3,9).date(),datetime(2026,11,2).date()):
            midnight=bounds(day)[0]
            latest,previous=schedule.recent_tasks(CTX,midnight)
            closed=Task(CTX['store_id'],PERFORMANCE,CTX['scope_id'],day-DAY,'close',midnight)
            history=_task(CTX,day-DAY)
            self.assertEqual(len({x.task_key for x in (latest,previous,closed,history)}),4)
            self.assertEqual(latest.slot,midnight+timedelta(seconds=2))
            self.assertEqual(schedule.recent_tasks(CTX,midnight+timedelta(minutes=59))[0],latest)

    def test_recovery_does_not_reread_a_receipt_in_this_hour(self):
        from v6_metrics import bounds
        midnight=bounds(TODAY)[0]
        db=MagicMock()
        prior={'last':TODAY,'batches':{TODAY-i*DAY:str(i) for i in range(3)}}
        db.execute.return_value.fetchall.return_value=[(TODAY,midnight+timedelta(seconds=12)),
            (TODAY-DAY,midnight+timedelta(seconds=1)),(TODAY-2*DAY,midnight)]
        with patch('v6_local_close.validate_schedule'),patch('v6_queue.enqueue') as push, \
                patch.object(schedule,'run_once',return_value={'status':'idle'}) as run:
            result=schedule.recent_once(db,CTX,schedule.Policy(interval=3600,history_days=3),{},
                                        prior,midnight+timedelta(minutes=5))
        self.assertEqual(result,{'status':'idle'})
        push.assert_not_called()
        run.assert_called_once_with(db,CTX,phase_filter='intraday')

    def test_downtime_only_enqueues_next_missing_neighbour(self):
        db=MagicMock()
        policy=schedule.Policy(interval=3600,history_days=3)
        for n in (2,3,4):
            prior={'last':TODAY-n*DAY,'batches':{TODAY-n*DAY:'retained'}}
            with patch('v6_local_close.validate_schedule'),patch('v6_queue.enqueue',return_value='job') as push, \
                    patch.object(schedule,'run_once',return_value={'status':'checked'}) as run:
                if n==4:
                    with self.assertRaisesRegex(InvalidEvidence,'missing_intraday_day'):
                        schedule.recent_once(db,CTX,policy,{},prior,NOW)
                    push.assert_not_called()
                    run.assert_not_called()
                else:
                    self.assertEqual(schedule.recent_once(db,CTX,policy,{},prior,NOW),{'status':'checked'})
                    self.assertEqual(push.call_count,1)
                    self.assertEqual(push.call_args.args[1].report_date,prior['last']+DAY)
                    run.assert_called_once_with(db,CTX,task='job',phase_filter='manual')
        db.execute.assert_not_called()

    def test_only_current_slot_missing_receipt_can_be_claimed(self):
        db=MagicMock()
        prior={'last':TODAY,'batches':{TODAY-i*DAY:str(i) for i in range(70)}}
        db.execute.return_value.fetchall.return_value=[(TODAY,NOW),(TODAY-DAY,NOW),(TODAY-2*DAY,NOW-timedelta(hours=1))]
        with patch('v6_local_close.validate_schedule'),patch('v6_queue.enqueue',return_value='slot') as push, \
                patch.object(schedule,'run_once',side_effect=[{'status':'idle'},{'status':'checked'}]) as run:
            result=schedule.recent_once(db,CTX,schedule.Policy(interval=3600,history_days=3),{},prior,NOW)
        self.assertEqual(result,{'status':'checked'})
        self.assertEqual(push.call_count,1)
        self.assertEqual(push.call_args.args[1].report_date,TODAY-2*DAY)
        self.assertEqual(run.call_args.kwargs,dict(task='slot',phase_filter='manual'))

    def test_worker_only_one_call_and_transaction_rolls_back(self):
        db=MagicMock()
        lease=schedule.recent_tasks(CTX,NOW)[0]
        db.execute.return_value.fetchone.return_value=(NOW,)
        lease=MagicMock(wraps=lease,phase='manual',report_date=lease.report_date,task_key='task',
                        endpoint=PERFORMANCE,slot=lease.slot)
        with patch.dict(os.environ,ENV),patch('v6_local_close.validate_schedule'), \
                patch.object(worker.queue,'claim',return_value=lease),patch.object(worker.queue,'assert_owner'), \
                patch.object(worker.queue,'fail'),patch.object(worker,'api_session',return_value=nullcontext(MagicMock())), \
                patch.object(worker,'resume_or_capture',return_value=['one']) as fetch, \
                patch.object(worker,'stream',side_effect=AssertionError('second request')), \
                patch.object(worker,'ingest',return_value={'state':'checked','batch':'b','scope':CTX['scope_id']}) as save, \
                patch.object(worker,'append',side_effect=InvalidEvidence('bad_projection')), \
                patch.object(worker,'readback',return_value={'status':'failed'}):
            result=worker.run_once(db,CTX,connector='relay',egress='test')
        self.assertEqual(result['failed_at'],'publish')
        self.assertEqual(fetch.call_count,1)
        self.assertEqual(save.call_count,1)
        self.assertIs(db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)

    def test_search_term_calendar_and_hourly_dedupe(self):
        filled={}
        for i in range(3):
            self.assertEqual(terms.next_date(NOW,filled),TODAY-i*DAY)
            filled[TODAY-i*DAY]=NOW
        self.assertIsNone(terms.next_date(NOW,filled))
        self.assertEqual(terms.next_date(NOW+timedelta(hours=1),filled),TODAY)
        self.assertIsNone(terms.next_date(datetime(2026,12,15,7,59,tzinfo=timezone.utc),{}))

    def test_reports_retry_independently_within_three_days(self):
        db=MagicMock(closed=False)
        success={'status':'committed'}
        with patch.object(terms,'tick',side_effect=[success]*3) as term, \
                patch('v6_mcp_product.tick',side_effect=[InvalidEvidence('duplicate_ad'),success,success]) as product, \
                patch('v6_mcp_brand.tick',side_effect=[success]*3) as brands:
            self.assertEqual(terms.cycle(db,pause=lambda n:None),300)
        for job in (term,product,brands):
            self.assertEqual([x.kwargs['age'] for x in job.call_args_list],[0,1,2])
        self.assertIsNone(terms.next_date(NOW,{TODAY-DAY:NOW},age=1))
        self.assertEqual(terms.next_date(NOW,{},age=2),TODAY-2*DAY)
        for value in (True,-1,3):
            with self.assertRaises(InvalidEvidence):
                terms.next_date(NOW,{},age=value)

    def test_no_product_or_term_writes_after_capacity_signal(self):
        with patch.object(terms,'tick',return_value={'status':'capacity'}) as term, \
                patch('v6_mcp_product.tick') as product:
            self.assertEqual(terms.cycle(MagicMock()),90)
        term.assert_called_once()
        product.assert_not_called()

    def test_actual_sp_and_brand_pending_receipts_allow_logs_after_pt_midnight(self):
        import test_v6_pending_capture as fixture
        now=datetime(2026,12,16,8,12,tzinfo=timezone.utc)
        today=now.astimezone(PT).date()
        self.enterContext(patch.object(fixture,"NOW",now))
        f=fixture.PendingTick()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.today=today
        f.sealed={today-DAY:now,today-2*DAY:now}
        for module in fixture.REPORTS:
            # Exercise real parsing and dispatch to the pending archive. The
            # two previous dates have already been received this UTC hour.
            api=fixture.reader(fixture.envelope([fixture.record(module)]))
            self.enterContext(patch.object(module,"Reader",return_value=api))
        with patch.object(terms,"tick",return_value={"status":"idle"}):
            result=terms.cycle_result(f.db,pause=lambda _:self.fail("nothing was committed"))
        self.assertEqual(result.states,("idle","pending","pending")+("idle",)*6)
        self.assertIs(result.allow_operations,True)
        self.assertEqual(result.delay,300)
        self.assertEqual(f.pending.save.call_count,2)
        self.assertTrue(all(c.args[2]==today for c in f.pending.save.call_args_list))
        f.writer.assert_not_called()

    def test_only_a_complete_healthy_cycle_allows_the_log_supplement(self):
        idle={"status":"idle"}
        committed={"status":"committed"}
        pending={"status":"pending","partial":True}
        for bad in ({"status":"failed"},{"status":"busy"},{"status":"capacity"},
                    {"status":"rate_limit"},{"status":"unexpected"},{"status":False},
                    {},None,InvalidEvidence("provider_denied"),TimeoutError()):
            with self.subTest(bad=bad),patch.object(terms,"tick",return_value=idle), \
                    patch("v6_mcp_product.tick",side_effect=[pending,idle,idle]), \
                    patch("v6_mcp_brand.tick",side_effect=[committed,idle,bad]):
                delays=[]
                result=terms.cycle_result(MagicMock(closed=False),pause=delays.append)
                self.assertFalse(result.allow_operations)
                self.assertEqual(result.delay,90 if bad=={"status":"capacity"} else 300)
                self.assertEqual(delays,[3])
        with patch.object(terms,"tick",return_value=idle), \
                patch("v6_mcp_product.tick",return_value=idle), \
                patch("v6_mcp_brand.tick",return_value=committed):
            delays=[]
            result=terms.cycle_result(MagicMock(),pause=delays.append)
            self.assertTrue(result.allow_operations)
            self.assertEqual((result.delay,delays),(90,[3,3,3]))
            self.assertIs(type(terms.cycle(MagicMock(),pause=lambda _:None)),int)

    def test_first_throttle_skips_later_feeds_dates_and_supplement(self):
        for at in range(9):
            with self.subTest(at=at):
                calls=[]
                def run(db,*,age):
                    calls.append(age)
                    if len(calls)==at+1:
                        raise InvalidEvidence("mcp_rate_limited")
                    return {"status":"committed"}
                with patch.object(terms,"tick",run),patch("v6_mcp_product.tick",run), \
                        patch("v6_mcp_brand.tick",run):
                    delays=[]
                    result=terms.cycle_result(MagicMock(closed=False),pause=delays.append)
                self.assertEqual(calls,[i//3 for i in range(at+1)])
                self.assertEqual(delays,[3]*at)
                self.assertEqual(result.states,("committed",)*at+("rate_limited",))
                self.assertEqual(result.delay,300)
                self.assertFalse(result.allow_operations)

    def test_capacity_short_circuit_and_disconnected_session_never_admit_logs(self):
        with patch.object(terms,"tick",return_value={"status":"capacity"}), \
                patch("v6_mcp_product.tick") as product:
            result=terms.cycle_result(MagicMock())
            self.assertEqual((result.states,result.delay,result.allow_operations),(("capacity",),90,False))
            product.assert_not_called()
        with patch.object(terms,"tick",side_effect=RuntimeError("disconnected")),self.assertRaises(RuntimeError):
            terms.cycle_result(MagicMock(closed=True))

    def test_reject_out_of_range_before_network(self):
        api=MagicMock()
        reader=terms.ReadDay.__new__(terms.ReadDay)
        reader.db,reader.today,reader.day,reader.profile,reader.reader=None,TODAY,TODAY-3*DAY,'123',api
        with self.assertRaises(InvalidEvidence):
            reader.fetch(terms.TERM,{'report_date':'2026-12-11 - 2026-12-11'},'123')
        api.fetch.assert_not_called()
