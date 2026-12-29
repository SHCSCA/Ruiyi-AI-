"""Revised product batches, immutable attempts and the historical correction window."""
from contextlib import nullcontext, redirect_stdout
from datetime import date, timedelta
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import test_w8_parent as fixture
import v6_focus_recheck_december as repair
import v6_focus_recheck_november as november
import v6_focus_recheck_pacing as pacing
from v6_metrics import InvalidEvidence
from v6_store import digest
import w8_parent_journal as journal
import w8_parent_sync as sync


class Claims(TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(sync,"STATE",self.folder))
        self.day=fixture.END
        self.ctx=fixture.context()
        self.db=MagicMock()
        self.db.execute.return_value.fetchall.return_value=fixture.controls(self.ctx)

    def test_definitive_mismatch_holds_current_request_and_reopens_new_batch_only(self):
        packet=fixture.sample()
        packet[0]["ad_sales_amount"]+=1
        packet[1]["spend"]-=2
        meta=sync.prepare(self.db,self.ctx,self.day)
        with self.assertRaisesRegex(InvalidEvidence, "parent_control_difference") as error:
            sync.validate(meta,fixture.raw(packet),fixture.TIME)
        differences=error.exception.differences
        self.assertEqual({(r["field"],r["delta"]) for r in differences},
                         {("ad_sales_amount","1"),("spend","-2")})
        path=sync.marker(self.ctx,self.day)
        journal.claim(path)
        journal.finish(self.folder,self.ctx,self.day,str(error.exception),monotonic(),
                       sha=digest("response"),details=differences)
        self.assertEqual(journal.classify(self.db,self.folder,self.ctx,[self.day]),
                         {self.day:"parent_control_difference"})
        changed=dict(self.ctx,batches={self.day:digest("changed")})
        self.assertEqual(journal.classify(self.db,self.folder,changed,[self.day]),{})
        self.assertTrue(path.is_file())
        with self.assertRaises(FileExistsError):
            journal.claim(path)
        log,=self.folder.glob("parent-*.jsonl")
        record=json.loads(log.read_text("utf8"))
        self.assertEqual(record["source_release_id"],self.ctx["release_id"])
        self.assertEqual(record["differences"],differences)
        self.assertIn("elapsed_ms",record)

    def test_legacy_attempt_needs_a_matching_committed_receipt_or_bound_failure(self):
        self.ctx["release_id"]=journal.LEGACY_RELEASE+10
        day=min(journal.LEGACY_DAYS)
        batches={str(d):digest("old/"+str(d)) for d in journal.LEGACY_DAYS}
        path=journal.path_for(self.folder,self.ctx,day,batches[str(day)])
        path.write_bytes(journal.OLD)
        self.db.execute.return_value.fetchone.return_value=(batches,)
        self.assertEqual(journal.classify(self.db,self.folder,self.ctx,[day]),{})
        self.db.execute.return_value.fetchone.return_value=None
        self.assertEqual(journal.classify(self.db,self.folder,self.ctx,[day]),{day:"network_unknown"})
        self.db.execute.return_value.__iter__.return_value=[(day,batches[str(day)])]
        self.assertEqual(journal.classify(self.db,self.folder,self.ctx,[day]),{})

    def test_unknown_and_rate_limited_attempts_do_not_retry_across_product_batches(self):
        for i,exc,status in ((0,TimeoutError(),"network_unknown"),
                             (1,sync.RateLimitError("secret response"),"rate_limited")):
            day=self.day-i*sync.DAY
            self.db.execute.return_value.fetchall.return_value=fixture.controls(self.ctx,day)
            api=Mock()
            api.authenticate.return_value="synthetic"
            api._request_once.side_effect=lambda send,*_:send()

            def connect(sid,permit):
                def dispatch(*a,**kwargs):
                    permit()
                    raise exc
                api.transport.post.side_effect=dispatch
                return nullcontext(api)

            report=dict(requests=0,accepted=[],withheld=[])
            with patch.object(sync.primary,"connect",side_effect=connect),patch.object(sync,"guard"), \
                 patch.object(sync,"ticket",return_value=nullcontext()),self.assertRaises(type(exc)):
                sync.collect(self.db,fixture.SCOPE,self.ctx,[day],report)
            api.transport.post.assert_called_once()
            self.assertEqual(report["requests"],1)
            self.assertEqual(journal._status(sync.marker(self.ctx,day)),status)
            next_ctx=dict(self.ctx,batches={day:digest("revised")})
            self.assertEqual(journal.classify(self.db,self.folder,next_ctx,[day]),{day:status})

    def test_november_repair_scope_and_daily_coverage_are_independent(self):
        day=date(2026,11,2)
        revised=dict(self.ctx,parent_revisions=(day,),batches={**self.ctx["batches"],day:digest("nov")})
        self.db.execute.return_value.fetchall.return_value=fixture.controls(revised,day)
        self.assertEqual(sync.prepare(self.db,revised,day)["date"],str(day))
        with self.assertRaisesRegex(InvalidEvidence,"outside_parent_window"):
            sync.prepare(self.db,dict(revised,parent_revisions=()),day)
        report={}
        sync.coverage(revised,[day],report)
        self.assertEqual((report["verified"],report["november_verified"],report["november_expected"]),(120,0,4))
        sync.coverage(revised,[],report)
        self.assertEqual((report["verified"],report["november_verified"]),(120,4))
        with patch.object(sync.primary,"connect") as connect, self.assertRaises(InvalidEvidence):
            sync.collect(self.db,fixture.SCOPE,revised,list(revised["batches"]),report)
        connect.assert_not_called()

    def test_persisted_gate_spans_utc_midnight_and_both_callers(self):
        midnight=1767225600.0
        for i in range(6):
            stamp=midnight-22+2*i
            for delay in (0,.2):
                pacing.append(pacing._path(self.folder,stamp),dict(id=str(i),at=stamp+delay))
        self.assertAlmostEqual(pacing._remaining(self.folder,midnight),38.45,places=5)
        self.assertEqual(pacing._remaining(self.folder,midnight+39),0)
        self.assertEqual(pacing.wait_for([1,9.5],10),.75)
        with self.assertRaises(InvalidEvidence):
            pacing.wait_for([11],10)

    def test_ticket_leaves_one_durable_permit_even_on_a_transport_exception(self):
        with self.assertRaises(TimeoutError),pacing.ticket(self.folder,required=True):
            raise TimeoutError()
        rows=[json.loads(line) for f in sorted(self.folder.glob("quota-*.jsonl"))
              for line in f.read_text("utf8").splitlines()]
        self.assertEqual([r["phase"] for r in rows],["start","finish"])
        self.assertEqual(rows[0]["id"],rows[1]["id"])

    def test_thirty_days_plus_period_respect_every_rolling_minute(self):
        now=[1767225590.0]
        def clock():
            return now[0]
        def advance(delay):
            now[0]+=delay
        calls=[]
        waited=0
        with patch.multiple(pacing.time,time=clock,monotonic=clock,sleep=advance):
            for _ in range(31):
                with pacing.ticket(self.folder,required=True) as ms:
                    waited+=ms
                    calls.append(clock())
                    advance(1.5)
        self.assertTrue(all(b-a>=1.1 for a,b in zip(calls,calls[1:])))
        self.assertTrue(all(b-a>60 for a,b in zip(calls,calls[6:])))
        self.assertGreaterEqual(waited,255000)

    def test_exact_november_calendar_and_no_relaxation_past_sixty_days(self):
        self.assertEqual((november.DATES[0],november.DATES[-1],len(november.DATES)),
                         (date(2026,11,1),date(2026,11,30),30))
        self.assertEqual(november.main(["--apply","2026-11-02"]),2)
        prior=dict(first=date(2025,12,31),closed_through=date(2026,12,30),scope_id="pilot")
        expected=({},prior,{},"pin")
        start=fixture.TIME.replace(day=31)
        self.db.execute.return_value.fetchone.side_effect=[(False,),(False,)]
        with patch.object(repair.review,"_plan",return_value=expected),patch.object(repair.review,"_capacity"), \
             patch.object(repair.review.publication,"_verify_dates"):
            self.assertEqual(repair._pin(self.db,fixture.SCOPE,start.date(),start,dates=november.DATES),expected)
            with self.assertRaisesRegex(InvalidEvidence,"recheck_missing_close"):
                repair._pin(self.db,fixture.SCOPE,start.date()+timedelta(days=1),start,dates=november.DATES)

    def test_even_consistent_provider_totals_must_match_the_approved_november_control(self):
        approved=dict(amount="25693.30", volume="466", order_items="343",
                      spend="4194.23", ad_sales_amount="14559.87")
        november.confirm_control(dict(lingxing=approved))
        for key in approved:
            actual={**approved,key:"0"}
            out=StringIO()
            with patch.object(repair.review.job,"host_connection",return_value=nullcontext(None)), \
                 redirect_stdout(out):
                code=repair.invoke(["--apply"],lambda _:november.confirm_control(
                    dict(lingxing=dict(actual,private="hidden"),control_sha256="hidden")))
            self.assertEqual(code,3)
            self.assertEqual(json.loads(out.getvalue()),dict(status="withheld",
                             reason="november_spec_difference",lingxing=actual))
