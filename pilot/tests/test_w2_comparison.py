"""No allocation, no imputed term rows, and explicit missing observation windows."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
import subprocess
from unittest import TestCase

from v6_historical_evidence import snapshot_gaps
from v6_metrics import PT
from v6_sp_reconciliation import pair, references


def side(sales, orders, impressions=99):
    return dict(status="ready", values=dict(sales=D(sales),orders=orders,units=orders,
                impressions=impressions,cost=D("4.74"),clicks=2))


EMPTY = dict(status="empty", values=None, rows=0)


class CrossReport(TestCase):
    def test_unlinked_unknown_shared_and_known_zero(self):
        product=side("117.42",2)
        row=dict(linked=False,product=product,terms=EMPTY,shared=False,difference={})
        self.assertIsNone(pair(row))
        row.update(linked=True,shared=True,difference=dict.fromkeys(product["values"]))
        note=pair(row)
        self.assertEqual(note["status"],"empty_terms")
        self.assertTrue(note["shared"])
        self.assertFalse(note["allocation_allowed"])
        self.assertEqual(note["differing_fields"],[])
        row.update(terms=side("0",0),difference=dict(sales=D("117.42"),orders=2,units=2,
                   cost=D(0),clicks=0,impressions=51))
        self.assertEqual(pair(row)["differing_fields"],["sales","orders","units"])
        row["difference"].update(sales=D(0),orders=0,units=0)
        self.assertEqual(pair(row)["status"],"matched")
        self.assertFalse(pair(row)["impressions_comparable"])

    def test_keyword_report_does_not_fill_a_missing_search_term(self):
        reports=dict(group=side("0",0),product=side("0",0),keyword=side("96.50",2),
                     target=EMPTY,keyword_terms=side("0",0,137),target_terms=EMPTY)
        result=references(reports)
        self.assertFalse(result["allocation_allowed"])
        self.assertEqual([(r["source"],r["field"],r["delta"]) for r in result["issues"]],
                         [("keyword","sales",D("96.50")),("keyword","orders",2),("keyword","units",2)])
        self.assertIsNone(reports["target_terms"]["values"])
        self.assertEqual(reports["keyword_terms"]["values"]["sales"],D(0))
        reports["product"]["values"]["sales"]=None
        self.assertNotIn("sales",[item["field"] for item in references(reports)["issues"]])

    def test_missing_13_hours_and_empty_targets_not_blended_with_open_hour(self):
        first=datetime(2026,12,15,tzinfo=PT)
        def hour(n):
            ok=not (3<=n<16 or n==17)
            return dict(start=(first+timedelta(hours=n)).isoformat(),
                        products=[1] if ok else None,campaign=[1] if ok else None,
                        group=[1] if ok else None,keywords=[] if ok else None,targets=[] if ok else None)
        gaps=snapshot_gaps([hour(i) for i in range(18)],first+timedelta(hours=17,minutes=4))
        self.assertEqual(gaps,[dict(start="2026-12-15T03:00:00-08:00",end="2026-12-15T16:00:00-08:00",
                         hours=13,layers=["products","campaign","group","keywords","targets"])])

    def test_pacific_fold_keeps_both_instants(self):
        first=datetime(2026,11,1,8,tzinfo=timezone.utc)
        both=[dict(start=(first+timedelta(hours=i)).astimezone(PT).isoformat(),
                   campaign=[1],group=[1],products=[1],keywords=None,targets=[]) for i in range(2)]
        gap,=snapshot_gaps(both,first+timedelta(hours=2))
        self.assertEqual((gap["hours"],gap["layers"]),(2,["keywords"]))
        self.assertEqual(gap["start"],"2026-11-01T01:00:00-07:00")
        self.assertEqual(gap["end"],"2026-11-01T02:00:00-08:00")

    def test_browser_filter_and_export_keep_raw_exposure_separate(self):
        script=Path(__file__).with_name("group_compare90.cjs")
        result=subprocess.run(["node",str(script)],cwd=script.parents[1],capture_output=True,
                              timeout=45,encoding="utf8")
        self.assertEqual(result.returncode,0,result.stderr[:1600])
