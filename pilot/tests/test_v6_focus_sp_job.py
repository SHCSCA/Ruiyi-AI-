"""Finite pilot job on a synthetic archive. Never use a real reader or host."""
from contextlib import nullcontext,redirect_stdout
from datetime import timedelta
from decimal import Decimal
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import MagicMock,patch,call

import test_v6_focus_sp_receipt as fixtures
import v6_focus_sp_job as job
from v6_metrics import InvalidEvidence,bounds
from v6_store import digest


SCOPE=fixtures.SCOPE
TODAY=fixtures.DAY
DAY=timedelta(days=1)
LAST=TODAY-3*DAY
FIRST=TODAY-5*DAY
CHILD=fixtures.CHILD
OTHER=fixtures.OTHER
RELEASE=job.focus.MIN_RELEASE
COST=fixtures.COST


class FinitePass(TestCase):
    def setUp(self):
        case=self.fixture=fixtures.FocusSPReceipt()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.db=case.db
        self.db.now=fixtures.NOW.replace(minute=32)
        self.ctx=case.ctx
        self.members={}
        self.prices={}
        self.seed(FIRST,LAST)
        self.bound=self.enterContext(patch.object(job,"bound",return_value=SCOPE))
        self.pin=self.enterContext(patch.object(job,"current",return_value=self.ctx))
        self.account=self.enterContext(patch.object(job,"_selected",return_value={}))
        self.products=self.enterContext(patch.object(job,"_members",return_value=(self.members,self.prices)))
        self.quiet=self.enterContext(patch.object(job,"_reserved",return_value=None))
        self.capacity=self.enterContext(patch.object(job,"_capacity"))
        self.reader=self.enterContext(patch.object(job,"Reader",return_value=case.reader))
        self.enterContext(patch("v6_history_requests._transport",side_effect=lambda *a:a[-1]()))
        self.pause=MagicMock()
        self.messages=[]

    def seed(self,first,last):
        self.ctx.update(first=first,last=TODAY,closed_through=TODAY-DAY,release_id=RELEASE)
        self.members.clear()
        self.prices.clear()
        for i in range((last-first).days+1):
            day=first+i*DAY
            batch=digest("day/"+str(day))
            self.ctx["batches"][day]=batch
            for p in job.focus.PARENTS:
                for c in job.focus.members(p):
                    self.members[day,c]=p
                    self.prices[day,c]=(batch,bounds(day)[1],Decimal(0))
        # The fixture's individual acquisition uses the same pinned child row.
        if first<=LAST<=last:
            self.ctx["batches"][LAST]=fixtures.BATCH
            for child in job.focus.CHILDREN:
                self.prices[LAST,child]=(fixtures.BATCH,bounds(LAST)[1],Decimal(0))

    def positive(self,day=LAST,child=CHILD,cost=COST):
        self.prices[day,child]=(*self.prices[day,child][:2],cost)
        return day,child

    def collect(self,write=True):
        return job.run(self.db,RELEASE,write=write,pause=self.pause,emit=self.messages.append)

    def test_plan_keeps_the_pinned_positive_gaps_and_account_precedence(self):
        self.seed(TODAY-365*DAY,LAST)
        earliest=self.positive(TODAY-365*DAY)
        a=self.positive()
        b=self.positive(LAST,OTHER)
        self.positive(FIRST)
        self.account.return_value={FIRST:dict(status="pending")}
        scope,today,queue,info=job.plan(self.db,RELEASE)
        self.assertEqual((scope,today),(SCOPE,TODAY))
        self.assertEqual(queue,[*sorted((a,b)),earliest])
        self.assertEqual((info["remaining"],info["store_days"],info["verified"]),(3,1,0))
        self.assertEqual((info["first"],info["last"]),(str(TODAY-365*DAY),str(LAST)))
        self.pin.assert_called_once_with(self.db,release_id=RELEASE)
        self.assertEqual(self.products.call_args.args[-2:],(TODAY-365*DAY,LAST))
        self.assertEqual(self.products.call_args.args[2].ad_type,"SP")
        self.assertEqual(self.products.call_args.args[2].profile_id,SCOPE[2])
        self.assertEqual(self.collect(write=False)["status"],"planned")
        self.reader.assert_not_called()
        self.assertEqual(self.db.writes,[])
        self.assertFalse(self.db.active)

    def test_older_pinned_version_does_not_expand_the_last_two_correction_days(self):
        first=TODAY-8*DAY
        last=TODAY-6*DAY
        self.seed(first,last)
        self.ctx.update(last=TODAY-3*DAY,closed_through=TODAY-4*DAY)
        self.assertEqual(self.positive(last),(last,CHILD))
        result=self.collect(write=False)
        self.assertEqual((result["first"],result["last"],result["remaining"]),(str(first),str(last),1))
        self.reader.assert_not_called()

    def test_zero_cost_never_requests_and_missing_or_wrong_membership_never_qualifies(self):
        self.assertEqual(self.collect()["status"],"complete")
        self.assertFalse(self.db.reads)
        self.positive(cost=None)
        with self.assertRaisesRegex(InvalidEvidence,"missing_focus_sp_membership"):
            self.collect()
        self.positive()
        self.members[LAST,CHILD]=fixtures.WRONG
        with self.assertRaisesRegex(InvalidEvidence,"missing_focus_sp_membership"):
            self.collect()
        self.members.pop((LAST,CHILD))
        with self.assertRaisesRegex(InvalidEvidence,"missing_focus_sp_membership"):
            self.collect()
        self.reader.assert_not_called()
        self.assertFalse(self.db.active)

    def test_only_one_exact_original_and_real_post_commit_replay(self):
        self.positive()
        with patch.object(job,"capture",wraps=job.capture) as observe:
            result=self.collect()
            self.assertEqual(observe.call_count,1)
            self.assertEqual(observe.call_args.args,(self.db,LAST,CHILD))
            self.assertEqual(observe.call_args.kwargs["release_id"],RELEASE)
        self.assertEqual((result["status"],result["created"],result["verified"],result["remaining"]),
                         ("complete",1,1,0))
        self.assertEqual(self.pin.call_count,2)
        self.assertEqual(len(self.db.ledger),1)
        self.fixture.reader._tool.assert_called_once()
        self.assertEqual(self.fixture.reader._tool.call_args.args[1]["params"]["search_text"],CHILD)
        self.fixture.reader.fetch.assert_not_called()
        self.assertEqual([r["status"] for r in self.messages],["started","collecting"])
        self.assertFalse(any(x in str([self.messages,result]) for x in (CHILD,SCOPE[2],"private fixture")))
        second=self.collect()
        self.assertEqual((second["status"],second["verified"],second["remaining"]),("complete",1,0))
        self.reader.assert_called_once()
        self.fixture.reader._tool.assert_called_once()
        self.assertFalse(self.db.active)
        self.db.timely=False
        with self.assertRaises(InvalidEvidence):
            self.collect()
        self.reader.assert_called_once()

    def test_first_or_previously_saved_difference_stops_without_a_second_fetch(self):
        self.positive(cost=Decimal("1.24"))
        self.fixture.prices[LAST,CHILD]=self.prices[LAST,CHILD]
        self.positive(FIRST,OTHER)
        result=self.collect()
        self.assertEqual((result["status"],result["processed"],result["remaining"]),("review",1,1))
        self.assertEqual(result["day"],str(LAST))
        self.assertFalse(self.db.active)
        self.fixture.reader._tool.assert_called_once()
        self.pause.assert_not_called()
        prior=self.collect()
        self.assertEqual((prior["status"],prior["verified"],prior["different"],prior["remaining"]),
                         ("review",1,1,1))
        self.reader.assert_called_once()
        self.fixture.reader._tool.assert_called_once()
        # An account-wide observation takes precedence even over an existing
        # targeted discrepancy. The targeted original is retained for audit.
        self.account.return_value={LAST:dict(status="empty")}
        plan=self.collect(write=False)
        self.assertEqual((plan["status"],plan["different"],plan["remaining"]),("planned",0,1))
        self.assertEqual(len(self.db.ledger),1)

    def test_attempted_but_absent_after_commit_is_not_completion(self):
        self.positive()
        mock=dict(day=str(LAST),child=CHILD,parent=fixtures.PARENT,rows=1,status="matched",created=True)
        with patch.object(job,"capture",return_value=mock):
            result=self.collect()
        self.assertEqual((result["status"],result["remaining"],result["verified"]),("review",1,0))
        self.assertFalse(self.db.active)

    def test_missing_detail_is_reviewable_without_skipping_the_next_day_or_a_scope_error(self):
        self.positive()
        self.positive(FIRST)
        mock=dict(day=str(FIRST),child=CHILD,parent=fixtures.PARENT,rows=1,status="matched",created=True)
        with patch.object(job,"capture",side_effect=[InvalidEvidence("missing_product_measure"),mock]) as collect:
            state=self.collect()
        self.assertEqual((collect.call_count,state["status"],state["created"]),(2,"review",1))
        self.assertEqual(self.messages[1]["reason"],"missing_product_measure")
        self.assertEqual(self.messages[1]["remaining"],2)
        with patch.object(job,"capture",side_effect=InvalidEvidence("invalid_focus_sp_scope")) as collect:
            with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_sp_scope"):
                self.collect()
        self.assertEqual(collect.call_count,1)

    def test_next_release_is_permitted_only_for_an_unchanged_product_batch(self):
        self.positive()
        newer=dict(self.ctx,release_id=RELEASE+1,batches=dict(self.ctx["batches"]))
        newer["batches"][LAST]=digest("moved")
        def current(db,release_id=None):
            self.assertIn(release_id,(None,RELEASE))
            return newer if release_id is None else self.ctx
        with patch("v6_context.current",side_effect=current):
            with self.assertRaisesRegex(InvalidEvidence,"focus_sp_control_changed"):
                self.collect()
            self.fixture.reader._tool.assert_not_called()
            self.assertFalse(self.db.writes)
            newer["batches"][LAST]=self.ctx["batches"][LAST]
            self.assertEqual(self.collect()["status"],"complete")
        self.fixture.reader._tool.assert_called_once()

    def test_post_commit_calendar_or_scope_change_is_not_success(self):
        self.positive()
        start=job.plan(self.db,RELEASE)
        complete=dict(start[3],remaining=0,verified=1)
        result=dict(day=str(LAST),child=CHILD,parent=fixtures.PARENT,rows=1,status="matched",created=True)
        for scope,today,info in ((SCOPE,TODAY+DAY,complete),((*SCOPE[:2],"1"),TODAY,complete),
                                 (SCOPE,TODAY,dict(complete,first=str(FIRST+DAY))),
                                 (SCOPE,TODAY,dict(complete,last=str(LAST+DAY)))):
            with patch.object(job,"capture",return_value=result), \
                 patch.object(job,"plan",side_effect=[start,(scope,today,[],info)]), \
                 self.assertRaisesRegex(InvalidEvidence,"focus_sp_window_changed"):
                self.collect()
            self.assertFalse(self.db.active)

    def test_missing_permissions_and_busy_lock_prohibit_work(self):
        self.positive()
        self.db.allowed=False
        with self.assertRaisesRegex(InvalidEvidence,"not_focus_host_session"):
            self.collect()
        self.db.allowed=True
        self.db.blocked=True
        with self.assertRaisesRegex(InvalidEvidence,"already_running"):
            self.collect()
        self.db.blocked=False
        self.fixture.independent.return_value=False
        with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_sp_binding"):
            self.collect()
        self.fixture.independent.return_value=True
        for change in (dict(store_id="foreign"),dict(stage="verified"),dict(release_id=RELEASE+1),
                       dict(scope_id="not-same"),dict(release_kind="legacy")):
            with self.subTest(change=change),patch.dict(self.ctx,change),self.assertRaises(InvalidEvidence):
                self.collect()
        with self.assertRaises(InvalidEvidence):
            self.collect(write=1)
        self.account.assert_not_called()
        self.reader.assert_not_called()
        self.assertFalse(self.db.active)

    def test_collector_busy_between_contract_and_action_waits_without_refetch(self):
        self.positive()
        self.quiet.side_effect=[None,None,None,"collector_busy","timing_priority",None]
        result=self.collect()
        self.assertEqual(result["status"],"complete")
        self.assertEqual(self.pause.call_args_list,[call(15),call(15)])
        self.fixture.reader._tool.assert_called_once()
        self.assertEqual(len(self.db.ledger),1)

    def test_priority_change_after_single_response_does_not_discard_it(self):
        self.positive()
        raw=self.fixture.reader._tool.return_value
        def arrive(*args):
            self.quiet.return_value="collector_busy"
            return raw
        self.fixture.reader._tool.side_effect=arrive
        self.assertEqual(self.collect()["verified"],1)
        self.fixture.reader._tool.assert_called_once()
        self.pause.assert_not_called()
        self.assertEqual(len(self.db.ledger),1)

    def test_priority_windows_and_bounded_retries_use_the_pacific_clock(self):
        clock=bounds(TODAY)[0]+timedelta(hours=13)
        stamps=[clock+timedelta(minutes=x) for x in (18,19,25,26,53,54,59,60)]
        self.quiet.side_effect=["collector_busy",None,None,"timing_priority","hourly_priority",None,None,None]
        with patch.object(job,"_clock",side_effect=stamps):
            job._available(self.db,SCOPE,TODAY,self.pause)
        self.assertEqual(self.pause.call_args_list,[call(15)]*7)
        self.assertEqual(self.capacity.call_count,len(stamps))
        self.quiet.side_effect=None
        self.quiet.return_value="timing_priority"
        self.pause.reset_mock()
        with self.assertRaisesRegex(InvalidEvidence,"focus_sp_slot_unavailable"):
            job._available(self.db,SCOPE,TODAY,self.pause)
        self.assertEqual(self.pause.call_count,80)
        self.reader.assert_not_called()

    def test_deny_or_day_change_stops_instead_of_retrying(self):
        self.positive()
        self.quiet.return_value="services_unavailable"
        with self.assertRaisesRegex(InvalidEvidence,"focus_sp_service_not_ready"):
            self.collect()
        self.quiet.return_value=None
        self.capacity.side_effect=InvalidEvidence("history_near_capacity")
        with self.assertRaisesRegex(InvalidEvidence,"history_near_capacity"):
            self.collect()
        self.capacity.side_effect=None
        with patch.object(job,"_clock",return_value=fixtures.NOW+DAY),self.assertRaisesRegex(
                InvalidEvidence,"business_day_changed"):
            job._available(self.db,SCOPE,TODAY,self.pause)
        self.reader.assert_not_called()
        self.pause.assert_not_called()
        self.assertFalse(self.db.active)


class Commands(TestCase):
    def test_reject_invalid_commands_before_host_or_feature_activation(self):
        with patch.object(job,"host_connection") as host,patch.object(job.focus,"enable") as enable:
            for bad in ([],["--plan"],["--missing-positive","564"],["--plan","0000000001"],
                        ["--plan",str(job.focus.MAX_RELEASE+1)],["--all",str(RELEASE)],
                        ["--missing-positive",str(RELEASE),"--force"]):
                self.assertEqual(job.main(bad),2)
            host.assert_not_called()
            enable.assert_not_called()

    def test_only_hosted_explicit_writes_and_no_error_text(self):
        db=object()
        with patch.object(job,"host_connection",return_value=nullcontext(db)) as host, \
             patch.object(job.focus,"enable") as enable,patch.object(job,"run") as run:
            for flag,status,code in (("--plan","planned",0),("--missing-positive","review",3),
                                     ("--missing-positive","complete",0)):
                run.return_value=dict(status=status)
                with redirect_stdout(StringIO()) as out:
                    self.assertEqual(job.main([flag,str(RELEASE)]),code)
                host.assert_called_with("check")
                enable.assert_called_with(independent=True)
                self.assertEqual(run.call_args.args,(db,RELEASE))
                self.assertIs(run.call_args.kwargs["write"],flag=="--missing-positive")
                self.assertEqual(json.loads(out.getvalue()),dict(status=status))
            run.side_effect=RuntimeError("private login value")
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(job.main(["--plan",str(RELEASE)]),3)
            self.assertEqual(json.loads(out.getvalue()),dict(status="stopped",reason="host_failure"))
