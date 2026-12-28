"""Synthetic SP requests and a mock restricted queue. No external calls."""
from contextlib import nullcontext,redirect_stdout
from datetime import date,timedelta
import gzip
import hashlib
from io import StringIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

import v6_log_identity_review as review
from v6_metrics import InvalidEvidence,bounds
from v6_store import canonical,digest


span,gaps,queue,live=review.span,review.gaps,review.queue,review.live
D=timedelta(days=1)
DAY=date(2026,12,20)
FIRST,LAST=date(2026,11,2),date(2026,11,8)
NOW=bounds(DAY)[0]+timedelta(hours=3,minutes=1)
STORE,SID,PROFILE=SCOPE=("GOTONOVO-US",42,"7291012739")
CTX=dict(store_id=STORE,sid=SID,scope_id=digest("focus"),stage="preview",release_id=101,
         first=DAY-365*D,last=DAY,closed_through=DAY-D,published=NOW-timedelta(minutes=3))
ROLE="negativeKeywords"
JOB=next(j for j in span.jobs(SID,PROFILE,FIRST,LAST) if j.operate_type==ROLE)
SOURCE=span.task(CTX,JOB)
RUN="99384150-60ca-4274-baf9-33341dc4495e"
ARGS=(FIRST,LAST,ROLE,80,5)


def record(**override):
    return dict(dict(profile_id=int(PROFILE),campaign_id=9912349943,operate_type=ROLE,sponsored_type="sp",
                     user_name="private operator",object_name="private keyword",operate_time=str(LAST)+" 09:02:03"),
                **override)


def envelope(*rows):
    return dict(code=0,total=5000,data=list(rows))


class Classify(TestCase):
    def test_allowlisted_enums_only_and_no_values_leave_the_report(self):
        rows=[record(),record(operate_type="negativeTargets"),record(operate_type="negativeKeyWords"),
              record(operate_type="private extension"),record(operate_type=None),
              record(currency_code="EUR"),record(currency_code=[])]
        rows[0].pop("operate_type")
        summary,allowed=review.analyze(JOB,envelope(*rows),NOW)
        self.assertTrue(allowed)
        self.assertEqual(summary["rows"],7)
        self.assertEqual(summary["fields"]["operate_type"],dict(missing=1,enum_negativeTargets=1,
                         enum_negativeKeyWords=1,other_string=1,null=1,match=2))
        self.assertEqual(summary["fields"]["currency_code"],dict(enum_EUR=1,array=1,missing=5))
        self.assertEqual(summary["outcomes"],{"invalid_span_identity":7})
        for text in ("private",PROFILE,"9912349943",str(LAST)):
            self.assertNotIn(text,canonical(summary))

    def test_foreign_account_or_unverified_channel_not_staged(self):
        missing=record()
        del missing["profile_id"]
        rows=[record(profile_id=39),record(profileId="38"),record(sid=987654),
              record(profile_id=None),record(profile_id=True),record(profile_id="0"),missing,
              record(sponsored_type="sb")]
        summary,allowed=review.analyze(JOB,envelope(*rows),NOW)
        self.assertFalse(allowed)
        self.assertEqual(summary["different_account_rows"],3)
        self.assertEqual(summary["unconfirmed_account_rows"],4)
        self.assertEqual(summary["fields"]["profile_id"]["zero"],1)
        self.assertEqual(summary["fields"]["sponsored_type"]["enum_sb"],1)
        self.assertNotIn("987654",canonical(summary))
        for changed in [dict(profile_id=11),dict(sid="999"),dict(sponsored_type="sd")]:
            summary,allowed=review.analyze(JOB,dict(envelope(record()),**changed),NOW)
            self.assertFalse(allowed)

    def test_days_and_ambiguity_are_shown_without_adjustment(self):
        rows=[record(operate_time="2026-11-01 01:20:00"),record(operate_time="2026-11-09 08:12:11"),
              record(report_date=str(FIRST)),record(operate_time=[]),record()]
        stats,_=review.analyze(JOB,envelope(*rows),NOW)
        self.assertEqual(stats["fields"]["operate_time"],
                         dict(within_range=2,array=1,ambiguous_pacific_time=1,outside_range=1))
        self.assertEqual(stats["outside_range_rows"],1)
        self.assertEqual(stats["outcomes"]["outside_sp_log_span"],2)
        self.assertEqual(stats["outcomes"]["accepted_by_identity_check"],1)


class OneShot(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.side_effect=self.query
        self.original=[(RUN,NOW-2*D,NOW-D,2)]
        self.prior=[]
        self.pages=[]
        self.history=False
        self.entity=record(operate_type="negativeTargets")
        self.payload=envelope(self.entity)
        self.session=self.enterContext(patch.object(live,"api_session",side_effect=self.open_session))
        self.api=MagicMock()
        self.api.authenticate.return_value="synthetic"
        self.api.clock.return_value=NOW.timestamp()
        self.api._request_once.side_effect=lambda send,*args:send()
        self.enterContext(patch.object(review.collect,"require_ad_host"))
        self.enterContext(patch.object(gaps,"connection",return_value=nullcontext((self.db,SCOPE))))
        self.enterContext(patch.object(gaps,"_session",return_value=(CTX,PROFILE)))
        self.enterContext(patch.object(gaps,"bound",return_value=SCOPE))
        self.enterContext(patch.object(span,"bound",return_value=SCOPE))
        self.enterContext(patch.object(live,"_now",return_value=NOW))
        self.enterContext(patch.object(live,"_authorize"))
        self.enterContext(patch.object(live.Policy,"guard"))
        self.lock=self.enterContext(patch.object(live,"_lock"))
        self.opts=self.enterContext(patch.object(gaps,"connection_options",return_value={}))
        self.items=[SimpleNamespace(job=SimpleNamespace(operate_type=ROLE),state="missing") for _ in range(7)]
        self.report=dict(storage="ready",unavailable_ids=[],unapproved_variants={},plan_sha256=digest("plan"))
        self.enterContext(patch.object(review.fill,"plan",return_value=(CTX,self.items,self.report)))
        self.enqueue=self.enterContext(patch.object(queue,"enqueue",side_effect=self.new_task))
        self.claim=self.enterContext(patch.object(queue,"claim",side_effect=self.own))
        self.enterContext(patch.object(queue,"renew"))
        self.reserve=self.enterContext(patch.object(queue,"reserve",return_value=0))
        self.stage=self.enterContext(patch.object(live,"_stage",side_effect=self.keep))
        self.terminal=self.enterContext(patch.object(queue,"fail",side_effect=self.stop))
        self.enterContext(patch.object(span,"complete",side_effect=AssertionError("business write")))
        self.enterContext(patch.object(span,"ingest",side_effect=AssertionError("business write")))
        self.enterContext(patch.object(queue,"resume",side_effect=AssertionError("gate reset")))

    def query(self,q,args=()):
        c=MagicMock()
        if q.startswith(review._ORIGINAL):
            self.assertEqual(args,(STORE,SOURCE.endpoint,SOURCE.scope_id,FIRST,SOURCE.slot,SOURCE.task_key))
            c.fetchall.return_value=self.original
        elif q==review._SEEN:
            self.assertNotEqual(args[2],SOURCE.scope_id)
            c.fetchall.return_value=self.prior
        elif q==review._PAGE:
            self.assertEqual(args,(STORE,self.diagnostic.task_key))
            c.fetchall.return_value=self.pages
        elif "SELECT EXISTS" in q:
            c.fetchone.return_value=(self.history,)
        elif "SELECT q.task_key" in q:
            return [(SOURCE.task_key,)]
        elif not q.startswith("SET TRANSACTION"):
            self.fail("unexpected SQL or mutation")
        return c

    def new_task(self,db,task):
        self.assertEqual((task.phase,task.report_date,task.endpoint),("intraday",DAY,SOURCE.endpoint))
        self.assertNotIn(task.scope_id,(SOURCE.scope_id,live._scope(JOB)))
        self.diagnostic=task
        return task.task_key

    def own(self,db,worker,**kwargs):
        task=self.diagnostic
        self.assertEqual((kwargs["task_key"],kwargs["phase"]),(task.task_key,"intraday"))
        return queue.Lease(STORE,task.endpoint,task.scope_id,DAY,task.phase,task.slot,
                           "lease",NOW+D,1,"diagnostic-run",0,0,None)

    def open_session(self,**options):
        def send(url,**kw):
            self.assertEqual(url,review.collect.API_ORIGIN+JOB.path)
            self.assertEqual(kw["json"],JOB.request(1000,1,0,None))
            options["permit"]()
            return SimpleNamespace(content=canonical(self.payload).encode(),status_code=200)
        self.api.transport.post.side_effect=send
        return nullcontext(self.api)

    def keep(self,db,lease,meta,raw):
        self.assertEqual(meta["purpose"],review._MARK)
        self.assertEqual(lease.task_key,self.diagnostic.task_key)
        self.assertNotIn("private",canonical(meta))
        self.assertEqual(raw,canonical(self.payload).encode())
        body=gzip.compress(raw,mtime=0)
        self.pages=[(1,len(self.payload["data"]),self.payload["total"],digest(raw),NOW,meta,body,
                     hashlib.sha256(body).digest(),lease.run_id)]

    def stop(self,db,lease,reason,**kwargs):
        self.assertEqual(lease.task_key,self.diagnostic.task_key)
        self.assertEqual(kwargs["max_attempts"],1)
        n=len(self.pages)
        self.prior=[(lease.task_key,DAY,lease.slot,lease.run_id,"failed",reason,1,n,n,
                     self.payload["total"] if n else None,None,"intraday",NOW,True,1)]
        return "failed"

    def plan(self):
        return review.execute(*ARGS)["plan_sha256"]

    def test_bound_first_page_isolated_and_verified_then_read_without_network(self):
        pin=self.plan()
        self.lock.assert_not_called()
        self.claim.assert_not_called()
        self.opts.assert_not_called()
        result=review.execute(*ARGS,pin=pin)
        self.assertEqual((result["status"],result["requests"],result["retained"]),("inspected",1,True))
        self.assertEqual(result["summary"]["fields"]["operate_type"],dict(enum_negativeTargets=1))
        self.assertNotIn(RUN,canonical(result))
        self.assertNotIn("private",canonical(result))
        self.stage.assert_called_once()
        self.assertEqual(self.plan(),pin)
        cached=review.execute(*ARGS,pin=pin)
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["requests"],0)
        self.assertEqual(cached["summary"],result["summary"])
        self.reserve.assert_called_once()
        self.claim.assert_called_once()
        self.api.transport.post.assert_called_once()
        self.api.request.assert_not_called()

    def test_wrong_pin_original_call_count_changed_run_and_published_history_block_inspection(self):
        pin=self.plan()
        for change in ([],[(RUN,NOW-2*D,NOW-D,1)],[("changed-run",NOW-2*D,NOW-D,2)]):
            with patch.object(self,"original",change),self.assertRaises(InvalidEvidence):
                review.execute(*ARGS,pin=pin)
        with patch.object(self,"history",True),self.assertRaises(InvalidEvidence):
            review.execute(*ARGS,pin=pin)
        with self.assertRaisesRegex(InvalidEvidence,"replan_required"):
            review.execute(*ARGS,pin=digest("different"))
        self.session.assert_not_called()
        self.enqueue.assert_not_called()
        for marker in ("q.attempt=2","q.status='failed'","q.last_error='validation'","q.page_no=0",
                       "q.next_offset=0","q.expected_rows IS NULL","q.last_batch IS NULL",
                       "v6.sys_product_inflight","v6.sys_capture_page","sys_capture_fence"):
            self.assertIn(marker,review._ORIGINAL)

    def test_foreign_profile_exposes_counts_only_and_uses_up_the_diagnostic_slot(self):
        pin=self.plan()
        self.entity["profile_id"]=123456789
        result=review.execute(*ARGS,pin=pin)
        self.assertFalse(result["retained"])
        self.assertEqual(result["summary"]["different_account_rows"],1)
        self.assertNotIn("123456789",canonical(result))
        self.stage.assert_not_called()
        with self.assertRaisesRegex(InvalidEvidence,"identity_review_exhausted"):
            review.execute(*ARGS,pin=pin)
        self.api.transport.post.assert_called_once()

    def test_altered_inflight_digest_never_triggers_replacement_request(self):
        pin=self.plan()
        review.execute(*ARGS,pin=pin)
        self.pages[0]=(*self.pages[0][:-1],b"bad")
        with self.assertRaisesRegex(InvalidEvidence,"identity_page_corrupt"):
            review.execute(*ARGS,pin=pin)
        self.api.transport.post.assert_called_once()

    def test_declined_lease_or_illegal_time_never_gets_a_token(self):
        pin=self.plan()
        self.claim.side_effect=lambda *a,**kw:None
        with self.assertRaisesRegex(InvalidEvidence,"identity_task_busy"):
            review.execute(*ARGS,pin=pin)
        live._now.return_value=NOW.replace(minute=6)
        with self.assertRaisesRegex(InvalidEvidence,"outside_history_slot"):
            review.execute(*ARGS,pin=pin)
        self.session.assert_not_called()

    def test_one_rate_limited_page_sets_the_endpoint_cooldown_without_automatic_second_post(self):
        pin=self.plan()
        def deny(send,*args):
            send()
            raise review.collect.RateLimitError("private response")
        self.api._request_once.side_effect=deny
        with self.assertRaises(review.collect.RateLimitError):
            review.execute(*ARGS,pin=pin)
        self.api.transport.post.assert_called_once()
        self.terminal.assert_called_once()
        self.assertEqual(self.terminal.call_args.args[2],"rate_limit")
        self.assertEqual(self.terminal.call_args.kwargs["retry_after"],60)
        self.stage.assert_not_called()

    def test_cli_no_error_body_and_no_uncontrolled_flags(self):
        stream=StringIO()
        args=["--plan",str(FIRST),str(LAST),ROLE,"80","5"]
        with redirect_stdout(stream),patch.object(review,"execute",side_effect=RuntimeError("private payload")) as execute:
            for bad in (args+["--all"],["--inspect",*args[1:]],args[:3]+["portfolios",*args[4:]]):
                self.assertEqual(review.main(bad),2)
            execute.assert_not_called()
            self.assertEqual(review.main(args),3)
            self.assertNotIn("private",stream.getvalue())
