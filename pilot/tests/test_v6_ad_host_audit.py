"""Read-only, fake snapshot tests. No service or actual customer data is required."""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import unittest

import v6_ad_host_audit as audit
from v6_data_routes import public
from v6_metrics import InvalidEvidence


STORE = "GOTONOVO-US"
SCOPE = (STORE, 8999988888, "912345678949")
CTX = {"store_id":STORE, "sid":SCOPE[1], "stage":"preview"}
SECOND = timedelta(seconds=1)
MINUTE = 60*SECOND
HOUR = 60*MINUTE
DAY = 24*HOUR
CUT = datetime(2026,12,16,0,25,tzinfo=timezone.utc)
TODAY = datetime(2026,12,15).date()


def batch(day=TODAY, stamp=CUT+MINUTE, n=45, *, recovered=False, seal=None):
    return (day,stamp,stamp+SECOND,seal or stamp+2*SECOND,n,1,n,1,n,1,1,recovered)


def run(stamp=CUT+MINUTE, day=TODAY, phase="hour", error=None):
    if error:
        return (day,phase,stamp,None,stamp+MINUTE,error,stamp+2*MINUTE,None,None,None,None,False)
    return (day,phase,stamp,stamp+SECOND,stamp+2*SECOND,None,None,198,55,11,7,True)


class Snapshot:
    def __init__(self):
        self.info=SimpleNamespace(dbname="ruiyi")
        self.clock=(CUT+3*MINUTE,True,True)
        self.heartbeat=(1,CUT+2*MINUTE)
        self.locks=[(n+1,1,int(n<2),int(n<2)) for n in range(6)]
        self.runs=[run()]
        self.feeds={name:[batch(TODAY-i*DAY,n=10+i) for i in range(3)] for name in audit._FEEDS}
        self.calls=[]

    def execute(self,sql,params=()):
        self.calls.append((sql,params))
        if "FROM lx_source.binding" in sql:
            return SimpleNamespace(fetchall=lambda:[SCOPE])
        if sql==audit._CLOCK:
            return SimpleNamespace(fetchone=lambda:self.clock)
        if sql==audit._LOCKS:
            return SimpleNamespace(fetchall=lambda:self.locks)
        if sql==audit._BEAT:
            return SimpleNamespace(fetchone=lambda:self.heartbeat)
        if sql==audit._RUNS:
            return SimpleNamespace(fetchall=lambda:self.runs)
        for k in self.feeds:
            if sql==audit._batch_sql(k):
                return SimpleNamespace(fetchall=lambda:self.feeds[k])
        raise AssertionError("unexpected query")


class HostedEvidence(unittest.TestCase):
    def setUp(self):
        self.db=Snapshot()

    def read(self,cut=CUT,scope=SCOPE,ctx=CTX):
        return public(audit.audit(self.db,ctx,scope,cut))

    def test_services_locks_heartbeat_counts_and_safe_surface(self):
        self.db.locks[4]=(5,1,1,1)
        data=self.read(CUT.isoformat())
        self.assertTrue(data["services"]["timing"]["exclusive"])
        self.assertTrue(data["services"]["reports"]["exclusive"])
        self.assertTrue(data["timing"]["effective_heartbeat"])
        self.assertEqual(data["transaction_locks"],dict(timing="idle",terms="idle",sp="held",brand="idle"))
        self.assertEqual(data["timing"]["current_hour"],"new")
        self.assertEqual(data["timing"]["latest_run"]["bid_events"],11)
        self.assertEqual(data["switched_at"],"2026-12-15T16:25:00-08:00")
        self.assertEqual(set(data["reports"]),{"sp","terms","brand"})
        for report in data["reports"].values():
            self.assertEqual((report["confirmed_this_hour"],report["new_batches"],report["new_rows"]),(3,3,33))
            self.assertEqual([d["day"] for d in report["days"]],["2026-12-15","2026-12-14","2026-12-13"])
        for secret in (*map(str,SCOPE),"ruiyi","profile","run_id","capture_id","pid","username","credential"):
            self.assertNotIn(secret,json.dumps(data))
        for sql,_ in self.db.calls:
            self.assertRegex(sql.strip().upper(),r"^(SELECT|WITH)\b")
            self.assertNotRegex(sql.lower(),r"\b(insert|update|delete|copy|alter|drop|grant|set|pg_try_advisory_lock)\b")
        names,apps=next(p for s,p in self.db.calls if s==audit._LOCKS)
        self.assertEqual(names[:2],["ruiyi:gotonovo-us:ads-host:timing","ruiyi:gotonovo-us:ads-host:reports"])
        self.assertEqual(apps[:2],["ruiyi-ads-timing","ruiyi-ads-reports"])
        for key in self.db.feeds:
            params=next(p for s,p in self.db.calls if s==audit._batch_sql(key))
            self.assertEqual(params,(*SCOPE,TODAY-2*DAY,TODAY,CUT.replace(minute=0)))

    def test_stale_duplicate_or_unowned_heartbeat_is_not_accepted(self):
        for beat in [(0,None),(2,CUT),(1,CUT-SECOND),(1,CUT+4*MINUTE)]:
            self.db.heartbeat=beat
            self.assertFalse(self.read()["timing"]["effective_heartbeat"])
        self.db.heartbeat=(1,CUT+SECOND)
        self.db.clock=(CUT+7*MINUTE,True,True)
        self.assertFalse(self.read()["timing"]["effective_heartbeat"])
        self.db.clock=(CUT+2*MINUTE,True,True)
        for observed in [(1,0,0,0),(1,2,1,1),(1,1,1,0),(1,1,0,0)]:
            self.db.locks[0]=observed
            data=self.read()
            self.assertFalse(data["timing"]["effective_heartbeat"])
            self.assertTrue(data["timing"]["heartbeat_fresh"])
            self.assertFalse(data["services"]["timing"]["exclusive"])
        self.db.locks[2]=(3,1,1,0)
        self.assertEqual(self.read()["transaction_locks"]["timing"],"unexpected_holder")

    def test_previous_same_hour_crossing_and_empty_are_not_new_rows(self):
        self.db.runs=[run(CUT-4*MINUTE)]
        self.db.feeds["terms"]=[batch(stamp=CUT-4*MINUTE,n=0),batch(TODAY-DAY,CUT-SECOND)]
        self.db.feeds["brand"]=[batch(stamp=CUT-HOUR)]
        data=self.read()
        self.assertEqual(data["timing"]["current_hour"],"already_confirmed")
        self.assertEqual(data["timing"]["confirmed_since_switch"],0)
        terms=data["reports"]["terms"]
        self.assertEqual([d["state"] for d in terms["days"]],["already_confirmed","crossing","missing"])
        self.assertEqual([d["rows"] for d in terms["days"]],[0,45,None])
        self.assertEqual((terms["new_batches"],terms["crossing_batches"],terms["confirmed_this_hour"]),(0,1,1))
        self.assertEqual(data["reports"]["brand"]["days"][0]["state"],"older_hour")

    def test_pt_day_window_and_duplicate_detection_including_pre_switch_slot(self):
        self.db.feeds["sp"]=[batch(stamp=CUT-3*MINUTE),batch(),batch(TODAY-3*DAY),batch(TODAY+DAY)]
        # Missing projected row or broken page table cannot become a confirmed hour.
        self.db.feeds["terms"]=[(*batch()[:6],44,1,45,1,1,None)]
        self.db.feeds["brand"]=[(*batch()[:-2],2,False)]
        data=self.read()["reports"]
        self.assertEqual(data["sp"]["duplicates"],1)
        self.assertEqual(data["sp"]["wrong_day"],2)
        self.assertEqual(data["sp"]["new_batches"],3)
        for name in ("brand","terms"):
            self.assertEqual(data[name]["days"][0]["state"],"invalid")
            self.assertEqual(data[name]["confirmed_this_hour"],0)
            self.assertEqual(data[name]["invalid"],1)
        self.assertEqual(data["terms"]["days"][0]["rows"],44)

    def test_marked_history_and_unmarked_terms_never_fill_the_live_window(self):
        historic=TODAY-16*DAY
        self.assertEqual(str(historic),"2026-11-29")
        for key,feed in self.db.feeds.items():
            feed.append(batch(historic,n=97,recovered=True if key!="terms" else None))
        data=self.read()["reports"]
        for key,report in data.items():
            self.assertEqual((report["new_batches"],report["new_rows"],report["confirmed_this_hour"]),(3,33,3))
            self.assertEqual((report["wrong_day"],report["duplicates"],report["invalid"]),(0,0,0))
            terms=key=="terms"
            self.assertFalse(report["recovered" if terms else "historical_candidates"])
            only,=report["historical_candidates" if terms else "recovered"]
            self.assertEqual((only["day"],only["row_count"],only["page_count"]),("2026-11-29",97,1))
            self.assertEqual(only["received_at"],"2026-12-15T16:26:01-08:00")
            self.assertEqual(only["state"],"candidate" if terms else "recovered")
            self.assertTrue(only["after_switch"])
            self.assertFalse(only["late_seal"])
            for word in ("capture_id","profile_id","store_id","manifest","receipt_id","confirmed"):
                self.assertNotIn(word,json.dumps(only))
        self.assertNotIn("b.recovered",audit._batch_sql("terms"))
        for key in ("sp","brand"):
            self.assertIn("b.recovered",audit._batch_sql(key))

    def test_historical_boundaries_late_original_and_current_late_seal(self):
        self.db.feeds["terms"]=[
            batch(TODAY-16*DAY,CUT-15*DAY,seal=CUT+MINUTE),
            batch(TODAY-3*DAY,CUT-5*MINUTE,seal=CUT-4*MINUTE),
            batch(TODAY-4*DAY,CUT-2*MINUTE,seal=CUT+MINUTE),
            batch(TODAY,CUT-MINUTE,seal=CUT+MINUTE),
            batch(TODAY-365*DAY),batch(TODAY-3*DAY)]
        report=self.read()["reports"]["terms"]
        candidates=report["historical_candidates"]
        self.assertEqual([r["day"] for r in candidates],
                         [str(TODAY-i*DAY) for i in (16,4,365,3)])
        self.assertEqual([r["late_seal"] for r in candidates],[True,True,False,False])
        self.assertEqual([r["after_switch"] for r in candidates],[False,False,True,True])
        self.assertEqual((report["new_batches"],report["new_rows"],report["confirmed_this_hour"]),(0,0,0))
        self.assertEqual(report["days"][0]["state"],"crossing")
        self.assertEqual(report["crossing_batches"],1)
        self.assertEqual((report["wrong_day"],report["invalid"],report["duplicates"]),(0,0,1))
        self.assertTrue(candidates[-1]["duplicate"])

    def test_invalid_history_and_out_of_range_report_dates_remain_visible(self):
        self.db.feeds["sp"]=[batch(TODAY-2*DAY,recovered=True),batch(TODAY-366*DAY,recovered=True),
                             batch(TODAY-4*DAY,n=0,recovered=True),batch(TODAY-3*DAY),
                             batch(TODAY-365*DAY,recovered=True)]
        damage=batch(TODAY-9*DAY,recovered=True)
        self.db.feeds["brand"]=[(*damage[:6],44,*damage[7:])]
        self.db.feeds["terms"]=[batch(TODAY-366*DAY),batch(TODAY+DAY),batch(TODAY-6*DAY,n=0)]
        reports=self.read()["reports"]
        sp=reports["sp"]
        self.assertEqual((sp["wrong_day"],sp["invalid"],sp["confirmed_this_hour"]),(3,4,0))
        self.assertEqual([x["state"] for x in sp["recovered"]],["invalid"]*3+["recovered"])
        self.assertEqual(reports["brand"]["invalid"],1)
        self.assertEqual(reports["brand"]["recovered"][0]["actual_rows"],44)
        self.assertEqual(reports["brand"]["recovered"][0]["state"],"invalid")
        self.assertEqual((reports["terms"]["wrong_day"],reports["terms"]["invalid"]),(2,3))
        self.assertEqual(reports["terms"]["historical_candidates"][0]["state"],"invalid")

    def test_new_rolling_seal_stays_rolling_after_the_date_advances(self):
        self.db.clock=(CUT+6*DAY,True,True)
        self.db.feeds["terms"]=[batch(TODAY-2*DAY)]
        data=self.read()["reports"]["terms"]
        self.assertEqual(data["new_batches"],1)
        self.assertEqual(data["historical_candidates"],[])
        self.assertEqual(data["confirmed_this_hour"],0)
        self.assertEqual(data["wrong_day"],0)

    def test_history_classification_uses_pacific_calendar_and_rejects_cross_midnight_pages(self):
        # Same UTC date, different Pacific business dates.
        cut=datetime(2026,12,15,7,55,tzinfo=timezone.utc)
        first=cut+4*MINUTE
        last=first+2*MINUTE
        self.db.clock=(last+MINUTE,True,True)
        mixed=batch(TODAY-8*DAY,stamp=first,recovered=True)
        self.db.feeds["brand"]=[(*mixed[:2],last,last+SECOND,*mixed[4:])]
        self.db.feeds["terms"]=[batch(TODAY-3*DAY,stamp=first)]
        data=self.read(cut)["reports"]
        self.assertEqual(data["brand"]["wrong_day"],1)
        self.assertEqual(data["brand"]["invalid"],1)
        self.assertEqual(data["brand"]["recovered"][0]["state"],"invalid")
        self.assertEqual(data["terms"]["historical_candidates"],[])
        self.assertEqual(data["terms"]["new_batches"],1)

    def test_refresh_and_close_are_separate_from_hourly_runs_and_error_safe(self):
        self.db.runs=[run(CUT-MINUTE),run(CUT,phase="refresh"),run(CUT+10*SECOND,TODAY-DAY,"close"),
                      run(CUT+20*SECOND),run(CUT+25*SECOND,TODAY-3*DAY,"close"),
                      run(CUT+30*SECOND,error="SECRET remote failure")]
        data=self.read()["timing"]
        self.assertEqual((data["duplicates"],data["wrong_day"],data["errors_since_switch"]),(1,1,1))
        self.assertEqual((data["closes_since_switch"],data["refreshes_since_switch"]),(1,1))
        self.assertEqual(data["latest_error"]["reason"],"unknown")
        self.assertNotIn("SECRET",json.dumps(data))
        self.assertEqual(data["latest_run"]["status"],"error")
        self.assertEqual(data["latest_success"]["status"],"confirmed")
        self.db.runs=[(*run()[:-1],False)]
        self.assertEqual(self.read()["timing"]["current_hour"],"missing")

    def test_dst_repeated_pacific_hour_is_not_a_duplicate(self):
        first=datetime(2026,11,1,8,30,tzinfo=timezone.utc)
        second=first+HOUR
        day=first.date()
        self.db.clock=(second+5*MINUTE,True,True)
        self.db.heartbeat=(1,second+2*MINUTE)
        self.db.runs=[run(first,day),run(second,day)]
        self.db.feeds={k:[batch(day,first),batch(day,second)] for k in self.db.feeds}
        data=self.read(first-MINUTE)
        self.assertEqual(data["timing"]["duplicates"],0)
        self.assertEqual(data["reports"]["terms"]["duplicates"],0)
        self.assertEqual(data["reports"]["sp"]["days"][0]["new_batches"],2)
        self.assertTrue(data["reports"]["sp"]["days"][0]["received_at"].endswith("-08:00"))

    def test_scope_snapshot_and_clock_guards_redact_exceptions(self):
        for options in (dict(cut=CUT+HOUR),dict(cut=CUT.replace(tzinfo=None)),dict(cut="not-a-date"),
                        dict(scope=(STORE,1,"999")),dict(ctx={**CTX,"stage":"verified"})):
            with self.assertRaisesRegex(InvalidEvidence,"^ad_host_audit_unavailable$"):
                self.read(**options)
        for flags in [(False,True),(True,False)]:
            self.db.clock=(CUT,*flags)
            with self.assertRaisesRegex(InvalidEvidence,"^ad_host_audit_unavailable$"):
                self.read()
        def fail(*args):
            raise RuntimeError("sensitive driver details")
        self.db.execute=fail
        with self.assertRaisesRegex(InvalidEvidence,"^ad_host_audit_unavailable$"):
            self.read()
