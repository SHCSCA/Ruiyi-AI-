from datetime import datetime, timedelta, timezone
from unittest import TestCase
from v6_campaign_coverage import summary
from v6_metrics import InvalidEvidence

START=datetime(2026,12,13,tzinfo=timezone.utc)
END=START+timedelta(hours=2)
ONE=("keyword","1","a","checked",7,START,START,END,7)
TWO=("keyword","2","b","empty",0,END,END,END,0)


class Coverage(TestCase):
    def test_original_nonempty_and_empty_both_count_but_do_not_cross_variants(self):
        d=summary(["1","2"],[ONE,TWO],START,END)
        self.assertTrue(d["keyword"]["roster_complete"])
        self.assertEqual(d["keyword"]["rows"],7)
        self.assertEqual(d["keyword"]["empty"],1)
        self.assertEqual(d["target"]["missing_or_invalid"],2)

    def test_missing_conflicting_foreign_and_bad_counts_block_completion(self):
        for sample in ([ONE],[ONE,TWO,TWO],[ONE,TWO,("keyword","4",*TWO[2:])],[(*ONE[:-1],6),TWO]):
            self.assertFalse(summary(["1","2"],sample,START,END)["keyword"]["roster_complete"])
        with self.assertRaises(InvalidEvidence):
            summary(["1","1"],[ONE],START,END)

    def test_newer_seal_cannot_be_borrowed(self):
        evidence=summary(["1"],[ONE],START,END-timedelta(seconds=1))
        self.assertEqual(evidence["keyword"]["confirmed_campaigns"],0)
        self.assertEqual(summary(["1"],[ONE],START+timedelta(seconds=1),END)["keyword"]["rows"],0)
