"""Transaction tests for archiving unpublishable historical evidence."""
from contextlib import nullcontext
import json
from unittest import TestCase,skipUnless
from unittest.mock import patch

import v6_incomplete_history as hold
from v6_metrics import InvalidEvidence
from v6_gap_attempts import install,record
from test_v6_zero_spend_control import detail
import test_v6_report_gaps as base


@skipUnless(base.DSN,"Requires a disposable PG")
class IncompletePG(TestCase):
    def setUp(self):
        fx=base.OneDay()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.db,self.day=fx.db,fx.day
        install(self.db)
        self.enterContext(patch.object(hold,"current",hold.gaps.current))
        self.enterContext(patch.object(hold,"snapshot",return_value=nullcontext()))
        self.enterContext(patch.object(hold,"_reserved",return_value=None))
        self.enterContext(patch.object(hold.gaps,"ad_days",return_value={self.day:{"state":"missing"}}))
        self.reader=self.enterContext(patch.object(hold,"CheckedReader"))

    def prepare(self,feed):
        record(self.db,base.SCOPE,self.day,feed,"started","collecting")
        record(self.db,base.SCOPE,self.day,feed,"held","incomplete_recovery_summary")
        body=json.loads(detail(feed)[0])
        body["data"]["data"][0]["sales"]=None
        body["data"]["data"][0]["orders"]="-"
        del body["data"]["data"][0]["spends"]
        self.reader.return_value=base.reader((json.dumps(body).encode(),body["data"]))

    def counts(self):
        return self.db.execute("""select (select count(*) from lx_source.receipt),
           (select count(*) from lx_source.report_recovery_attempt),
           (select count(*) from lx_source.product_day_batch),(select count(*) from lx_source.brand_day_batch)
        """).fetchone()

    def test_manifest_round_trip_does_not_create_batches_or_repeat_requests(self):
        for feed in ("sp","brand"):
            with self.subTest(feed=feed),self.db.transaction(force_rollback=True):
                self.prepare(feed)
                query=lambda submit:hold._review(self.db,self.day,feed,submit)
                self.assertEqual(query(False)["source"],"missing")
                initial=query(True)
                self.assertEqual(self.counts(),(1,2,0,0))
                self.assertEqual(initial["detail_values"]["sales"],1)
                self.assertEqual(initial["source"],"new")
                self.assertEqual(initial["summary_states"]["sales"],"null")
                self.assertEqual(initial["summary_states"]["orders"],"placeholder")
                self.assertEqual(initial["summary_states"]["spends"],"missing")
                self.assertEqual(query(True),dict(initial,source="archive"))
                self.assertEqual(query(False),dict(initial,source="archive"))
                self.db.execute("update lx_source.receipt set attrs=attrs||'{\"pages\":2}'::jsonb")
                with self.assertRaises(InvalidEvidence):
                    query(True)
                self.reader.return_value.fetch.assert_called_once()

    def test_only_specific_holds_and_failure_rolls_back(self):
        with self.assertRaisesRegex(InvalidEvidence,"held_incomplete"):
            hold._review(self.db,self.day,"sp",True)
        self.prepare("sp")
        with patch.object(hold,"_reserved",return_value="hourly_priority"):
            with self.assertRaisesRegex(InvalidEvidence,"live_priority"):
                hold._review(self.db,self.day,"sp",True)
        self.reader.return_value.fetch.assert_not_called()
        with patch.object(hold,"_stored",side_effect=[None,None,InvalidEvidence("readback_failed")]):
            with self.assertRaisesRegex(InvalidEvidence,"readback_failed"):
                hold._review(self.db,self.day,"sp",True)
        self.assertEqual(self.counts(),(0,2,0,0))
        record(self.db,base.SCOPE,self.day,"sp","started","collecting")
        with self.assertRaisesRegex(InvalidEvidence,"held_incomplete"):
            hold._review(self.db,self.day,"sp",True)
