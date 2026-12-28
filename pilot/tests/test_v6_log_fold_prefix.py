"""Synthetic SP #1 Pacific fold verification, no network and no PG connection."""
from collections import Counter
from dataclasses import replace
from datetime import timedelta
import gzip
import hashlib
from unittest import TestCase
from unittest.mock import MagicMock, patch

import v6_log_fold_prefix as review
from v6_metrics import InvalidEvidence, bounds
from v6_store import canonical, digest, Page
from test_v6_log_span_retry import CTX, NOW, SID, PROFILE, RUN, SECOND, prefix


span, queue = review.span, review.queue
FIRST, LAST = review.FIRST, review.LAST
JOB = span.jobs(SID, PROFILE, FIRST, LAST)[0]
TASK = span.task(CTX, JOB)
LEASE = queue.Lease(TASK.store_id, TASK.endpoint, TASK.scope_id, FIRST, "manual", TASK.slot,
                    "test-lease", NOW + timedelta(minutes=5), 2, "new-run", 0, 0, None)
POLICY = review.live.Policy(PROFILE, (1,))


def row(index=0, stamp="2026-11-01 01:30:00", **extra):
    return dict(dict(sid=SID, profile_id=int(PROFILE), campaign_id=10000+index,
                      ad_group_id=None, object_id=10000+index, operate_type="campaigns",
                      sponsored_type="sp", operate_time=stamp, function_name="WebPage",
                      change_type="update", operate_before=[dict(code="BUDGET_AMOUNT", value="1.00")],
                      operate_after=[dict(code="BUDGET_AMOUNT", value="2.00")]), **extra)


class WallClock(TestCase):
    def test_only_repeat_without_offset_is_ambiguous(self):
        for suffix in ("-07:00", "-08:00"):
            r = row(stamp="2026-11-01T01:30:00"+suffix)
            self.assertEqual(review.inspect_row(JOB, r, NOW), (LAST, False))
        for stamp in ("2026-11-01 01:00:00", "2026-11-01T01:59:59.999999"):
            r = row(stamp=stamp)
            before = canonical(r)
            self.assertEqual(review.inspect_row(JOB, r, NOW), (LAST, True))
            self.assertEqual(canonical(r), before)
            with self.assertRaisesRegex(InvalidEvidence, "ambiguous_pacific_time"):
                span._operation(JOB, r, NOW)
        self.assertEqual(review.inspect_row(JOB, row(stamp="2026-11-01 02:00:00"), NOW), (LAST, False))
        self.assertEqual(review.inspect_row(JOB, row(stamp="2026-11-01T07:00:00Z"), NOW), (LAST, False))
        self.assertEqual(review.inspect_row(JOB, row(stamp="2026-11-02T07:59:59Z"), NOW), (LAST, False))

    def test_bad_identity_day_clock_gap_or_scope_cannot_be_promoted(self):
        for override in (dict(profile_id=33), dict(profileId="9"), dict(sid=33),
                         dict(sponsored_type="sb"), dict(operate_type="negativeKeywords"),
                         dict(currency_code="EUR"), dict(report_date=str(FIRST)), dict(operate_time=None),
                         dict(operate_time="2026-11-01T01:00:00Z",report_date=str(LAST)),
                         dict(operate_time="2026-11-02T08:00:00Z"),
                         dict(operate_time="2026-11-01 01:60:00"), dict(operate_time="2026-03-08 02:15:00")):
            with self.subTest(override=override), self.assertRaises(InvalidEvidence):
                review.inspect_row(JOB, row(**override), NOW)
        for job in (replace(JOB,operate_type="adGroups"),replace(JOB,report_date="2026-10-27")):
            with self.assertRaises(InvalidEvidence):
                review.inspect_row(job, row(), NOW)
        for stamp in (NOW.replace(tzinfo=None), bounds(LAST)[1]-SECOND):
            with self.assertRaises(InvalidEvidence):
                review.inspect_row(JOB, row(), stamp)


class PrefixReplay(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_rows = [row(i,stamp="2026-10-30 12:00:00") for i in range(6000)]
        # Two different events have the same repeated second. One event has
        # multiple modified fields. None of those details creates another row.
        new = cls.old_rows + [row(i,stamp="2026-11-01 12:00:00") for i in range(6000,7719)]
        new[6001] = row(6001)
        new[6010] = row(6010)
        new[6010]["operate_after"].append(dict(code="STATUS", value="enabled"))
        new[0],new[-1] = new[-1],new[0]
        cls.previous = prefix(JOB,cls.old_rows,7719)
        cls.latest = prefix(JOB,new,7719)
        cls.updated = cls.previous[-1][4]+3*SECOND
        cls.fresh = []
        progress = span._Progress()
        for no,_,__,___,____,meta,blob,_____ in cls.latest:
            stamp=NOW+no*SECOND
            raw=gzip.decompress(blob)
            notice=review.collect._receipt(JOB,meta["request"],stamp.isoformat(),progress,
                                           review.collect._safe_body(raw),raw,span._SIZE)
            cls.fresh.append((notice,raw))
        cls.pages=tuple(Page.parse(dict(m,capture_state="complete"),b) for m,b in cls.fresh)
        cls.current=replace(LEASE,page=8,offset=7719,total=7719)
        cls.complete=[]
        for n,(meta,raw) in enumerate(cls.fresh,1):
            blob=gzip.compress(raw,compresslevel=2,mtime=0)
            cls.complete.append((n,meta,blob,hashlib.sha256(blob).digest(),meta["sha256"]))
        cls.db=MagicMock()
        def query(sql,args):
            if sql==review.partial._PAGES:
                return cls.previous
            if "SELECT used_at FROM v6.sys_capture_request" in sql:
                return [(p[4]-2*SECOND,) for p in cls.previous]+[(cls.updated-SECOND,)]
            if "FROM v6.sys_product_inflight i JOIN" in sql and args==review.live._key(LEASE):
                return cls.complete
            raise AssertionError("unexpected database call")
        cls.db.execute.side_effect=query
        cls.old=review.partial._read(cls.db,LEASE,JOB,POLICY,RUN,cls.updated,6,6000,7719)

    def setUp(self):
        self.owner=self.enterContext(patch.object(queue,"assert_owner",return_value=self.current))
        self.restore=self.enterContext(patch.object(review.live,"_restore",wraps=review.live._restore))
        self.enterContext(patch.object(review.collect,"_fetch",side_effect=AssertionError("network")))
        self.enterContext(patch.object(span,"complete",side_effect=AssertionError("publication")))

    def verify(self,lease=LEASE):
        return review.verify(self.db,JOB,lease,POLICY,self.pages,self.old)

    def test_receipt_eight_pages_no_extra_rows_or_utc_invention(self):
        self.assertTrue(review.eligible(JOB,self.old))
        from v6_log_span_retry import RetryLane
        from types import SimpleNamespace
        lane=object.__new__(RetryLane)
        lane.approval=SimpleNamespace(prefix=self.old)
        lane.authorize=MagicMock()
        lane.fold_evidence=None
        lane.db,lane.lease,lane.policy=self.db,LEASE,POLICY
        wire=[(raw,meta["observed"]) for meta,raw in self.fresh]
        with patch.object(span,"_allowed"),patch.object(review.live.Policy,"guard"), \
             patch.object(review.live,"_stage") as stage, \
             patch.object(review.collect,"_fetch",side_effect=wire) as send:
            pages=lane.receive(self.db,CTX,LEASE,JOB,POLICY,object(),"synthetic")
        self.assertIsInstance(pages,span.FoldObservation)
        self.assertEqual(send.call_count,8)
        self.assertEqual([c.args[3]["offset"] for c in send.call_args_list],list(range(0,8000,1000)))
        self.assertEqual([hashlib.sha256(c.args[3]).digest() for c in stage.call_args_list],
                         [hashlib.sha256(raw).digest() for _,raw in self.fresh])
        with self.assertRaisesRegex(InvalidEvidence,"ambiguous_pacific_time"):
            lane.complete(self.db,CTX,LEASE,JOB,pages)
        out=lane.fold_evidence
        self.assertEqual((out["rows"],out["prefix_rows"],out["ambiguous"]),(7719,6000,2))
        self.assertEqual(out["days"]["2026-10-30"],6000)
        self.assertEqual(out["days"]["2026-11-01"],1719)
        self.assertEqual(out["ambiguous_days"],{"2026-11-01":2})
        self.assertEqual(len(out["days"]),7)
        self.assertIsNone(out["days"]["2026-10-26"])
        self.assertFalse(out["publication"])
        self.assertNotIn("01:30",canonical(out))
        self.assertEqual(self.owner.call_count,2)

    def test_retry_stages_every_verified_page_but_never_publishes_a_fold(self):
        from v6_log_span_retry import RetryLane,Plan
        io=MagicMock()
        delivery=iter((raw,meta["observed"]) for meta,raw in self.fresh)
        def api(*args):return next(delivery)
        lane=object.__new__(RetryLane)
        lane.policy=POLICY
        lane.approval=Plan(None,self.old.run,None,self.old.signature,0,self.old)
        lane.authorize=MagicMock()
        with patch.object(span,"_allowed"), patch.object(review.collect,"_fetch",side_effect=api), \
                patch.object(review.live.Policy,"guard"),patch.object(review.live,"_stage") as stage:
            outcome=lane.receive_impl(io,CTX,LEASE,JOB,POLICY,object(),"local-fixture")
            self.assertIsInstance(outcome,span.FoldObservation)
            self.assertEqual(stage.call_count,8)
        with self.assertRaisesRegex(InvalidEvidence,"ambiguous_pacific_time"):
            lane.complete_impl(self.db,CTX,LEASE,JOB,outcome)
        self.assertEqual(lane.fold_evidence["ambiguous"],2)
        self.assertFalse(lane.fold_evidence["publication"])
        span.complete.assert_not_called()

    def test_exact_attempt_and_prefix_only(self):
        self.assertFalse(review.eligible(JOB,None))
        for values in (dict(rows=5999),dict(pages=5),dict(total=7720),dict(events=Counter())):
            self.assertFalse(review.eligible(JOB,replace(self.old,**values)))
        for fields in (dict(attempt=1),dict(page=2),dict(run_id=RUN),dict(scope_id="f"*64)):
            with self.assertRaises(InvalidEvidence):
                self.verify(replace(LEASE,**fields))
        self.restore.assert_not_called()

    def test_no_missing_or_doubled_prefix_occurrences(self):
        dropped=self.old.events.copy()
        first, second=list(dropped)[:2]
        dropped[first]+=1
        del dropped[second]
        adjusted=replace(self.old,events=dropped)
        with patch.object(review.partial,"_read",return_value=adjusted), \
             patch.object(review,"_replay",return_value=self.pages), \
             self.assertRaisesRegex(InvalidEvidence,"partial_events_missing"):
            review.verify(self.db,JOB,LEASE,POLICY,self.pages,adjusted)

    def test_corrupt_or_incomplete_checkpoint(self):
        with patch.object(review.partial,"_read",return_value=self.old):
            self.owner.return_value=replace(self.current,page=7)
            with self.assertRaisesRegex(InvalidEvidence,"invalid_manual_checkpoint"):
                self.verify()
            self.owner.return_value=self.current
            bad=dict(self.fresh[0][0],page=2)
            self.restore.return_value=iter([(bad,self.fresh[0][1]),*self.fresh[1:]])
            with self.assertRaisesRegex(InvalidEvidence,"invalid_partial_chain"):
                self.verify()

    def test_in_memory_observation_cannot_replace_committed_content(self):
        page=self.pages[0]
        tampered=replace(page,data=[dict(page.data[0],campaign_id=8),*page.data[1:]])
        with patch.object(review.partial,"_read",return_value=self.old), \
             self.assertRaisesRegex(InvalidEvidence,"changed_manual_receipt"):
            review.verify(self.db,JOB,LEASE,POLICY,[tampered,*self.pages[1:]],self.old)

    def test_no_fold_cannot_use_date_only_route(self):
        data=self.old.events+Counter({(LAST,"supplement"):1719})
        with patch.object(review.partial,"_read",return_value=self.old), \
             patch.object(review,"_replay",return_value=self.pages), \
             patch.object(review,"_observations",return_value=(data,Counter({FIRST:7719}),Counter())), \
             self.assertRaisesRegex(InvalidEvidence,"ambiguous_pacific_time_required"):
            review.verify(self.db,JOB,LEASE,POLICY,self.pages,self.old)
