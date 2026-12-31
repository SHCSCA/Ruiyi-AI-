"""Pure checks only: immutable projection, report semantics, and late-rank alert isolation."""
from datetime import date,datetime,timedelta,timezone
from itertools import permutations
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,Mock,patch

import m1_source_daily as m1
import w5_rank_project as project
import w5_rank_read as reader
import w8_keywords as keywords

DAY=timedelta(days=1)
CLOSED=date(2026,12,29)
AT=datetime(2026,12,30,8,41,tzinfo=timezone.utc)
P,A,W="B000000001","B000000002","test daily"
CTX=dict(store_id="GOTONOVO-US",marketplace="US",sid=42,scope_version=1,
         release_id=1500000002,base_id=1500000001,closed_through=CLOSED)


def observed(n,organic=None,ad=None,*,state="ranked",origin="rolling"):
    seen=AT+timedelta(hours=4*n)
    a,b,c=organic or (None,)*3
    d,e,f=ad or (None,)*3
    return project.Observation(seen,state,a,d,b,c,e,f,origin,seen.replace(minute=0),n)


class CoherentRanks(TestCase):
    def test_real_examples_two_distinct_report_days(self):
        for day,initial,values in [
                (CLOSED-DAY,"unobserved",((68,2,20),None)),
                (CLOSED,"unranked",((55,2,7),(5,3,5)))]:
            prior=observed(0,state=initial,origin="daily")
            late=observed(4,*values,origin="repair")
            picked,latest=project.select([prior,late])
            self.assertIs(picked,late)
            self.assertEqual((picked.organic,picked.op,picked.opr),values[0])
            self.assertEqual((picked.advertising,picked.ap,picked.apr),values[1] or (None,)*3)
            self.assertGreater(latest.at.astimezone(m1.PT).date(),day)

    def test_later_empty_failed_and_early_unranked_never_replace_positive(self):
        good=observed(0,(55,2,7),(5,3,5))
        for state in ("unranked","unobserved","failed"):
            late=observed(1,state=state)
            self.assertEqual(project.select([late,good]),(good,late))
            self.assertEqual(project.select([late])[0].status,"failed" if state=="failed" else "unobserved")

    def test_incomparable_channels_stay_separate_in_every_input_order(self):
        first=observed(0,(68,2,20))
        ad=observed(1,None,(5,3,5))
        no_page=observed(2,(55,None,None),(5,3,5))
        for rows in permutations([first,ad,no_page]):
            selected,last=project.select(rows)
            self.assertIs(selected,first)
            self.assertIsNone(selected.advertising)
            self.assertIs(last,no_page)
        self.assertIs(project.select([first,ad],ad[:8])[0],ad)

    def test_protect_an_intermediate_complete_record_before_a_new_partial(self):
        old=observed(0,(68,2,20))
        both=observed(1,(55,2,7),(5,3,5))
        later=observed(2,(11,1,11))
        self.assertIs(project.select([old,both,later])[0],both)
        self.assertIs(project.select([old,both,later],old[:8])[0],both)
        complete=observed(3,(10,1,10),(6,3,6))
        self.assertIs(project.select([old,both,later,complete],both[:8])[0],complete)

    def test_legacy_fallback_with_a_later_blank_retains_only_proven_channel(self):
        legacy=observed(-2,(42,None,None),origin="legacy")
        failure=observed(0,state="unobserved")
        ad=observed(1,None,(18,3,1))
        self.assertEqual(project.select([legacy]),(legacy,None))
        self.assertEqual(project.select([ad,legacy,failure]),(legacy,ad))
        complete=observed(3,(55,2,7),(5,3,5))
        self.assertEqual(project.select([legacy,complete]),(complete,complete))

    def test_respect_newer_complete_channels_at_a_tie_and_reject_malformed(self):
        a=observed(0,(44,2,4))
        b=observed(0,(41,2,1),(5,3,5))
        self.assertIs(project.select([a,b])[0],b)
        bad=observed(1,(50,3,None))
        self.assertIs(project.select([a,bad])[0],a)

    def test_receipt_and_selected_rank_have_independent_source_references(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        chosen=observed(0,(55,2,7),(5,3,5))
        latest=observed(1,state="failed")
        args=dict(store=CTX["store_id"],sid=42,market="US",batch="x",head=3)
        with patch.object(project,"_previous",return_value={}),patch.object(
                project,"_inputs",return_value={(P,A,W,CLOSED):[chosen,latest]}):
            self.assertEqual(project._publish(db,args,True,True),1)
        insert,sidecar=cur.executemany.call_args_list
        self.assertEqual(insert.args[1][0][8:16],chosen[:8])
        at,ref,origin,positive=sidecar.args[1][0][8:]
        self.assertEqual((at,origin),(latest.at,chosen.origin))
        self.assertEqual(len(ref),32)
        self.assertNotEqual(ref,positive)

    def test_new_committed_attempt_changes_batch_even_inside_the_same_slot(self):
        db=Mock()
        cost=Mock(fetchone=lambda:(AT,10,AT))
        present=Mock(fetchone=lambda:(True,True))
        db.execute.side_effect=[cost,present,Mock(fetchall=lambda:[]),
                                cost,present,Mock(fetchall=lambda:[(AT,1,A,W,CLOSED,"repair",1,"ok",AT,AT,"ranked")])]
        slot,first=project.watermark(db,CTX)
        again,second=project.watermark(db,CTX)
        self.assertEqual(slot,again)
        self.assertNotEqual(first,second)
        self.assertNotIn(W,str(second))

    def test_signed_prior_is_retained_only_when_exactly_scoped_and_not_live(self):
        good=observed(0,(55,2,7),(5,3,5))
        prior=project.Published(good[:8],"older",AT,b"q"*32,b"r"*32)
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        parent=(P,A,W,CLOSED)
        foreign=("other",A,W,CLOSED)
        args=dict(store=CTX["store_id"],sid=42,market="US",batch="x",head=3)
        with patch.object(project,"_previous",return_value={parent:prior}),patch.object(
                project,"_inputs",return_value={foreign:[observed(1,state="unranked")]}):
            self.assertEqual(project._publish(db,args,True,True),2)
        rows={r[3]:r for r in cur.executemany.call_args_list[0].args[1]}
        metadata={r[3]:r for r in cur.executemany.call_args_list[1].args[1]}
        self.assertEqual(rows[P][8:16],good[:8])
        self.assertEqual(rows["other"][9],"unobserved")
        self.assertEqual(metadata[P][-4:],(AT,b"q"*32,"retained",b"r"*32))
        self.assertIn("q.origin NOT IN ('daily','rolling')",m1._rank_source_guard(True,True))

    def test_old_synthetic_pair_does_not_recombine_two_legacy_instants(self):
        first=observed(0,(55,None,None),origin="legacy")
        next_one=observed(1,None,(5,None,None),origin="legacy")
        mixed=next_one._replace(organic=55)
        signed=project.Published(mixed[:8],"prior",None,None,None)
        chosen,attempt=project._choose([first,next_one],signed)
        self.assertIs(chosen,first)
        self.assertIsNone(chosen.advertising)
        self.assertIsNone(attempt)

    def test_tracked_rows_require_cost_for_exact_word_slot_day_and_ordinal(self):
        sql=project._daily(True)
        for guard in ("a.store_id,a.marketplace,a.child_asin,a.keyword,a.slot",
                      "a.report_day=r.report_day","c.ordinal=a.ordinal","c.operation='rank'",
                      "r.observed_at>=a.slot","c.result=CASE"):
            self.assertIn(guard,sql)
        self.assertNotIn("xiyou_rank_attempt",project._daily(False))


class ReadSemantics(TestCase):
    def trail(self,rows,extended=True,*,movements=False):
        db=Mock()
        db.execute.side_effect=[None,Mock(fetchone=lambda:(extended,)),rows]
        result=reader.history(db,CTX,A,[W],movements=movements)
        query,args=db.execute.call_args.args
        self.assertEqual(args[1],CTX["base_id"])
        self.assertEqual("w5.keyword_rank_query" in query,extended)
        return keywords.word_detail(A,W,result[W].values(),{},None)

    def test_empty_gaps_early_negative_real_failure_and_last_success(self):
        item=self.trail([(W,CLOSED-2*DAY,"ranked",68,None,AT,2,20,None,None,AT,"daily"),
                         (W,CLOSED-DAY,"failed",None,None,AT,None,None,None,None,AT,"rolling"),
                         (W,CLOSED,"unranked",None,None,AT,None,None,None,None,AT+DAY,"daily")])
        self.assertEqual(len(item["history"]),30)
        self.assertEqual([r["status"] for r in item["history"][-4:]],
                         ["not_queried","ranked","failed","unobserved"])
        self.assertEqual(item["latest"]["day"],CLOSED)
        self.assertIsNone(item["latest"]["organic"])
        self.assertIsNone(item["delta"]["organic"])
        self.assertEqual(item["last_query_at"],AT+DAY)
        self.assertEqual(item["last_ranked_day"],CLOSED-2*DAY)

    def test_protected_rank_not_timestamped_as_the_latest_failed_request(self):
        item=self.trail([(W,CLOSED,"ranked",55,5,AT,2,7,3,5,AT+DAY,"rolling")])
        self.assertEqual(item["latest"]["observed_at"],AT)
        self.assertEqual(item["last_query_at"],AT+DAY)
        self.assertEqual(item["last_ranked_day"],CLOSED)

    def test_w20_without_sidecar_marks_an_unproven_negative_pending(self):
        item=self.trail([(W,CLOSED,"unranked",None,None,AT,None,None,None,None)],False)
        self.assertEqual(item["latest"]["status"],"unobserved")
        self.assertEqual(item["last_query_at"],AT)
        self.assertIsNone(item["last_ranked_day"])

    def test_integrated_overview_excludes_repairs_even_at_d_plus_one(self):
        for origin,at in (("repair",AT),("rolling",AT+DAY),("trend",AT)):
            r=(W,CLOSED,"ranked",55,5,at,2,7,3,5,at,origin)
            self.assertEqual(self.trail([r])["last_ranked_day"],CLOSED)
            self.assertIsNone(self.trail([r],movements=True)["last_ranked_day"])


class AlertIsolation(TestCase):
    def test_rank_daily_proof_guard_excludes_wrong_receipt_and_repairs(self):
        guard=m1._rank_source_guard(True,True)
        self.assertIn("x.lane<>'rolling'",guard)
        self.assertIn("y.ordinal",guard)
        self.assertIn("x.report_day<>r.report_day",guard)
        self.assertIn("q.origin NOT IN ('daily','rolling')",guard)
        self.assertEqual(m1._rank_source_guard(False,False),"")

    def test_true_next_pacific_date_only_even_at_dst_boundaries(self):
        for d in (CLOSED,date(2026,3,7),date(2026,10,31)):
            start=datetime.combine(d+DAY,datetime.min.time(),m1.PT).astimezone(timezone.utc)
            end=datetime.combine(d+2*DAY,datetime.min.time(),m1.PT).astimezone(timezone.utc)
            self.assertTrue(m1._live_rank(d,start))
            self.assertTrue(m1._live_rank(d,end-timedelta(microseconds=1)))
            self.assertFalse(m1._live_rank(d,start-timedelta(microseconds=1)))
            self.assertFalse(m1._live_rank(d,end))

    def test_historical_query_never_forges_a_day_plus_one_comparison(self):
        db=Mock()
        db.execute.side_effect=[Mock(fetchone=lambda:(True,)),Mock(fetchone=lambda:(True,True)),
            [(CLOSED-DAY,A,W,AT,1,6,None,None),(CLOSED,A,W,AT,2,7,3,5)]]
        seen={}
        session=SimpleNamespace(db=db,args=dict(rank_cut=AT),closed=CLOSED,roster={A:P},watch={A:[W]},
                     put=lambda kind,key,day,data:seen.update({day:data["rows"]}))
        m1.rank_days(session)
        self.assertEqual(len(seen),30)
        self.assertEqual(seen[CLOSED-DAY],[])
        self.assertEqual(len(seen[CLOSED]),1)
