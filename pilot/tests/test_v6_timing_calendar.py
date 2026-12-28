"""Clock transitions and evidence integrity with the real pulse verifier, no service or PG."""
from datetime import date, datetime, timedelta, timezone
import json
import unittest
from unittest.mock import MagicMock

from test_v6_ad_pulse import observed, SCOPE, CTX, H, DAY
import v6_ad_pulse as pulse
import v6_timing_calendar as timing
from v6_data_routes import public
from v6_metrics import InvalidEvidence, PT, bounds


class TimingCalendar(unittest.TestCase):
    def read(self,first,last,*runs,default=False):
        db=MagicMock()
        db.execute.return_value=iter([r for run in runs for r in run])
        now=bounds(last)[1]+timedelta(minutes=5)
        ctx=dict(CTX,closed_through=last)
        result=(timing.calendar(db,ctx,SCOPE,now=now.astimezone(PT)) if default else
                timing.calendar(db,ctx,SCOPE,first,last,now))
        db.execute.assert_called_once_with(pulse._HOUR_PAGES,(*SCOPE,first,last,bounds(first)[0],bounds(last)[1],now))
        self.assertEqual(set(result),{"day_count","days"})
        self.assertEqual(result["day_count"],(last-first).days+1)
        self.assertEqual([d["day"] for d in result["days"]],[last-i*DAY for i in range(result["day_count"])])
        for row in result["days"]:
            self.assertEqual(set(row),{"day","expected_hours","verified_hours","missing_hours","missing_pt"})
            self.assertEqual(row["verified_hours"]+row["missing_hours"],row["expected_hours"])
            self.assertEqual(row["missing_hours"],len(row["missing_pt"]))
            absolute=[datetime.fromisoformat(t).astimezone(timezone.utc) for t in row["missing_pt"]]
            self.assertEqual(absolute,sorted(set(absolute)))
            self.assertTrue(all(t.astimezone(PT).date()==row["day"] for t in absolute))
        return result["days"]

    def test_full_year_one_query_sparse_days_no_private_fields(self):
        last=date(2026,12,15)
        first=last-364*DAY
        days=self.read(first,last,observed(bounds(first)[0]),observed(bounds(last)[0]+H),default=True)
        self.assertEqual(len(days),365)
        self.assertEqual(sum(r["expected_hours"] for r in days),365*24)
        self.assertEqual(sum(r["verified_hours"] for r in days),2)
        self.assertTrue(all(row["verified_hours"]==0 for row in days[1:-1]))
        text=json.dumps(public(days))
        for secret in (SCOPE[0],'"'+SCOPE[2]+'"',"capture_id","profile_id","receipt_id","TimingTactics","run_id"):
            self.assertNotIn(secret,text)

    def test_dst_23_and_25_hours_have_exact_pacific_labels(self):
        spring=date(2026,3,8)
        row,=self.read(spring,spring)
        self.assertEqual((row["expected_hours"],row["missing_hours"]),(23,23))
        self.assertEqual(row["missing_pt"][1:3],["2026-03-08T01:00:00-08:00","2026-03-08T03:00:00-07:00"])
        fall=date(2026,11,1)
        start=bounds(fall)[0]
        row,=self.read(fall,fall)
        self.assertEqual(row["expected_hours"],25)
        self.assertEqual(row["missing_pt"][1:3],["2026-11-01T01:00:00-07:00","2026-11-01T01:00:00-08:00"])
        first=observed(start+H)
        refresh=observed(start+H+timedelta(minutes=30),"refresh")
        one,=self.read(fall,fall,first,refresh)
        self.assertEqual(one["verified_hours"],1)
        self.assertNotIn("2026-11-01T01:00:00-07:00",one["missing_pt"])
        self.assertIn("2026-11-01T01:00:00-08:00",one["missing_pt"])
        both,=self.read(fall,fall,first,refresh,observed(start+2*H,"refresh"))
        self.assertEqual(both["verified_hours"],2)
        full,=self.read(fall,fall,*(observed(start+i*H) for i in range(25)))
        self.assertEqual((full["verified_hours"],full["missing_hours"],full["missing_pt"]),(25,0,[]))

    def test_timing_recovery_and_refresh_do_not_fill_pause_or_cross_midnight(self):
        day=date(2026,12,15)
        lo,hi=bounds(day)
        runs=[observed(lo),observed(lo+H),observed(lo+2*H+timedelta(minutes=10)),
              observed(lo+16*H+timedelta(minutes=55),"refresh"),observed(lo+16*H),
              observed(hi-timedelta(seconds=1)),observed(hi,day=day),observed(lo+4*H,"close"),
              observed(lo+6*H,error="provider"),observed(lo+5*H,day=day-DAY),
              observed(lo+7*H,scope=(SCOPE[0],SCOPE[1],"100")),observed(lo+8*H)[:-1]]
        for i,(column,value) in enumerate(((-1,False),(-3,"0"*64),(-5,"1"*64),
                                          (-2,"damaged"),(14,"2"*64),(21,2)),9):
            bad=observed(lo+i*H)
            altered=list(bad[1])
            altered[column]=value
            bad[1]=tuple(altered)
            runs.append(bad)
        row,=self.read(day,day,*runs)
        self.assertEqual((row["expected_hours"],row["verified_hours"],row["missing_hours"]),(24,4,20))
        self.assertEqual(row["missing_pt"][0],"2026-12-15T03:00:00-08:00")
        self.assertEqual(row["missing_pt"][-1],"2026-12-15T23:00:00-08:00")
        self.assertNotIn("2026-12-15T16:00:00-08:00",row["missing_pt"])

    def test_bound_closed_range_only_and_query_failures_are_not_missing_hours(self):
        db=MagicMock()
        last=date(2026,12,15)
        now=bounds(last)[1]
        ctx=dict(CTX,closed_through=last)
        for start,stop in ((last+DAY,last),(last-365*DAY,last),(last,last+DAY)):
            with self.assertRaises(InvalidEvidence):
                timing.calendar(db,ctx,SCOPE,start,stop,now)
        for extra in (dict(sid=999),dict(store_id="other"),dict(stage="verified")):
            with self.assertRaises(InvalidEvidence):
                timing.calendar(db,dict(ctx,**extra),SCOPE,last,last,now)
        for clock in (now.replace(tzinfo=None),now-DAY):
            with self.assertRaises(InvalidEvidence):
                timing.calendar(db,ctx,SCOPE,last,last,clock)
        db.execute.assert_not_called()
        db.execute.side_effect=RuntimeError("no result")
        with self.assertRaises(RuntimeError):
            timing.calendar(db,ctx,SCOPE,last,last,now)
