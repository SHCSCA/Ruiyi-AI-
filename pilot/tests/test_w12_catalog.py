"""Hot/cold boundaries, exact clocks and manager-facing receipt semantics. Offline only."""
from datetime import date,timedelta
from unittest import TestCase
from unittest.mock import Mock,patch

from lx_collect_routes import SETTINGS
from v6_metrics import InvalidEvidence,bounds
from v6_schedule import _scope
from v6_store import digest,canonical
from w3_ad_clock import advertising
import w3_monitor_schedule as monitor
from w5_publish import capture_clock,audit_marker,maps
import w9_history as history
from w9_ads_read import _sources


DAY=timedelta(days=1)
TODAY=date(2026,12,29)
AT=bounds(TODAY)[0]+timedelta(minutes=40)
AD=AT+timedelta(hours=1)
SCOPE=("GOTONOVO-US",1234,"789")
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],scope_id="scope",release_id=1000000010,
         manifest_sha256="a"*64,published=AT,last=TODAY,closed_through=TODAY-DAY,first=TODAY-365*DAY)


class AdsClock(TestCase):
    def test_cutoff_cannot_cross_midnight_go_back_or_leak_into_another_source(self):
        for day in (TODAY,date(2026,3,8),date(2026,11,1)):
            first,end=bounds(day)
            ctx=dict(CTX,last=day,published=first)
            cutoff=end-timedelta(microseconds=1)
            self.assertEqual(capture_clock(ctx,cutoff,first),cutoff)
            self.assertIsNone(capture_clock(ctx,end,cutoff))
            self.assertIsNone(capture_clock(ctx,first,cutoff))
            self.assertIsNone(capture_clock(ctx,first-timedelta(seconds=1),None))
        db=Mock()
        for row in (None,(1,AT-DAY,AD),(1,AD,AT),(1,AD+DAY,AD+DAY)):
            db.execute.return_value.fetchone.return_value=row
            with self.assertRaises(InvalidEvidence):
                advertising(db,CTX)
        db.execute.return_value.fetchone.return_value=(1500000042,AD,AD)
        value=advertising(db,CTX)
        self.assertEqual((value["published"],value["product_published"],CTX["published"]),(AD,AT,AT))
        query,args=db.execute.call_args.args
        self.assertIn("source_release_id=%s",query)
        self.assertIn("product_digest=%s",query)
        self.assertIn("head OR",query)
        self.assertEqual(args[3:6],(CTX["release_id"],CTX["manifest_sha256"],AT))
        db.execute.return_value.fetchone.return_value=None
        self.assertEqual(advertising(db,CTX,historical=True)["published"],AT)

    def test_ad_input_marker_includes_102_but_ignores_clock_ticks(self):
        db=Mock()
        db.execute.return_value.fetchone.side_effect=[
            (5,"one"),(0,None),(False,), (5,"one"),(0,None),(False,),
            (5,"one"),(1,"two"),(False,), (6,"three"),(1,"two"),(False,)]
        original=audit_marker(db,CTX)
        self.assertEqual(original,audit_marker(db,dict(CTX,published=AD)))
        refused=audit_marker(db,dict(CTX,published=AD))
        self.assertNotEqual(original,refused)
        self.assertNotEqual(refused,audit_marker(db,dict(CTX,published=AD)))

    def test_only_current_ad_key_changes_for_rejections_and_xiyou_is_independent(self):
        import w5_publish as p
        dates=[TODAY-i*DAY for i in range(366)]
        ctx=dict(CTX,batches={d:digest(str(d)) for d in dates},ad_cutoff=AD)
        seen=[]
        def ads(db,ad):
            seen.append((ad["product_published"],ad["published"]))
            ad["ad_catalog_id"]="book"
            return {d:digest("ad"+str(d)) for d in dates}
        with patch.object(p,"_scope",return_value="roster"),patch.object(p,"_proofs",return_value={}), \
             patch("w5_ads_project.fingerprints",side_effect=ads), \
             patch.object(p,"audit_marker",side_effect=["one","one","refused","refused"]), \
             patch.object(p,"_keywords",side_effect=[(AT,"r1")]*3+[(AD,"r2")]):
            before,old=maps(None,ctx)
            ctx["ad_cutoff"]+=timedelta(minutes=5)
            stable,_=maps(None,ctx)
            passed,new=maps(None,ctx)
            rank,after=maps(None,ctx)
        self.assertEqual(before,stable)
        self.assertNotEqual(before,passed)
        self.assertNotEqual(rank,passed)
        self.assertEqual([(part,d) for part in old for d in dates if old[part][d]!=new[part][d]],[("ads",TODAY)])
        self.assertEqual([part for part in new if new[part]!=after[part]],["xiyou"])
        self.assertEqual(seen[0],(AT,AD))
        self.assertEqual(ctx["published"],AT)


class History(TestCase):
    def test_window_is_disjoint_and_no_supplier_is_needed_to_age_out(self):
        db=Mock()
        db.execute.return_value.fetchone.side_effect=[None,(99,)]
        book=dict(through=str(TODAY),mapping={},evidence={"scope":"a"*64})
        with patch.object(history,"_prior") as prior,patch.object(history,"_replay") as extra:
            result=history.retain(db,book,123,1,{})
        self.assertEqual(result["first"],str(TODAY-364*DAY))
        self.assertEqual(result["last"],str(TODAY-31*DAY))
        self.assertEqual(result["watermark"],99)
        prior.assert_called_once()
        extra.assert_not_called()

    def test_never_seal_intraday_or_untraceable_observations(self):
        stamp=bounds(TODAY)[1]
        receipt=dict(day=str(TODAY),endpoint=11,observed_at=stamp.isoformat(),proof="b"*64,
                     source="openapi",body_sha256=["c"*64])
        self.assertTrue(history.sealed(receipt,"SBV",TODAY))
        for change in ({"day":str(TODAY-DAY)},{"endpoint":3},{"source":"unknown"},{"body_sha256":[]},
                       {"observed_at":(stamp-timedelta(seconds=1)).isoformat()}):
            self.assertFalse(history.sealed(dict(receipt,**change),"SB",TODAY))
        signed=digest(canonical([SCOPE[0],SCOPE[1],3,receipt]))
        self.assertEqual(history.verified(receipt,signed,SCOPE[1],3),receipt)
        with self.assertRaises(InvalidEvidence):
            history.verified(dict(receipt,source="v6"),signed,SCOPE[1],3)

    def test_existing_read_path_is_usable_before_migration(self):
        db=Mock()
        ctx=dict(CTX,ad_cutoff=AD)
        db.execute.return_value.fetchone.return_value=(False,)
        self.assertNotIn("ad_history",_sources(db,ctx,TODAY-31*DAY)[0])
        db.execute.return_value.fetchone.return_value=(True,)
        self.assertNotIn("ad_history",_sources(db,ctx,TODAY-30*DAY)[0])
        self.assertTrue(all("ad_history" in sql for sql in _sources(db,ctx,TODAY-31*DAY)))


class Receiving(TestCase):
    def test_missing_one_of_seven_log_variants_keeps_the_day_partial(self):
        dates=[TODAY,TODAY-DAY,TODAY-2*DAY]
        rows=[(d,_scope(job),AD) for d in dates for e in monitor.IDS+monitor.REPORTS
              if d==TODAY or e not in SETTINGS for job in monitor._jobs(e,SCOPE[1],SCOPE[2],d)]
        self.assertEqual(len(rows),101)
        only=monitor._daily(rows[:1],dates,*SCOPE[1:])
        self.assertEqual((only["received"],only["received_at"]),([],AD))
        complete=monitor._daily(rows,dates,*SCOPE[1:])
        self.assertEqual(complete["received"],dates)
        key=_scope(next(monitor._jobs(1,SCOPE[1],SCOPE[2],TODAY)))
        partial=monitor._daily([r for r in rows if r[:2]!=(TODAY,key)],dates,*SCOPE[1:])
        self.assertEqual(partial["received"],dates[1:])
        self.assertEqual(partial["received_at"],AD)

    def test_schedule_ad_reads_are_bounded_without_changing_product_clock(self):
        db=Mock()
        db.execute.return_value.fetchall.return_value=[]
        ctx=dict(CTX,ad_cutoff=AD)
        monitor._proof(db,"openapi-ads",ctx,SCOPE[2],AD+timedelta(hours=1))
        self.assertEqual(db.execute.call_args.args[1]["clock"],AD)
        monitor._proof(db,"focus-product",ctx,SCOPE[2],AD+timedelta(hours=1))
        self.assertIn(AT,db.execute.call_args.args[1])
