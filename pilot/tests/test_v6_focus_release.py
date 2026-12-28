"""The four-parent business clock and evidence must not expand a selected scope."""
from datetime import datetime,timedelta,timezone
from unittest import TestCase
from unittest.mock import MagicMock,patch
from decimal import Decimal
import v6_focus as focus
import v6_focus_release as pub
from v6_metrics import PT, InvalidEvidence
from v6_store import digest
from v6_release import days,manifest_hash


class Manifest(TestCase):
    def setUp(self):
        self.today=pub.EFFECTIVE+2*pub.DAY
        self.store="GOTONOVO-US"
        self.scope=focus.data_scope(51)
        self.ctx=dict(store_id=self.store,sid=51,stage="preview")
        self.old={d:digest(str(d)) for d in days(pub.FIRST,pub.EFFECTIVE-pub.DAY)}
        self.live={d:digest(str(d)) for d in days(pub.EFFECTIVE,self.today)}
        self.all={**self.old,**self.live}
        at=datetime.combine(self.today,datetime.min.time(),tzinfo=PT)+timedelta(hours=1)
        self.record=[focus.MIN_RELEASE,self.store,51,self.scope,pub.FIRST,pub.EFFECTIVE,self.today,at,
                     at+timedelta(minutes=1),{str(d):k for d,k in self.all.items()},
                     manifest_hash("preview",self.store,self.scope,self.all),pub.ANCHOR_ID,None]

    def test_one_day_one_identity_preserve_history_and_roll(self):
        fresh=pub._next(self.old,pub.FIRST,self.today,self.live)
        self.assertEqual(fresh,self.all)
        tomorrow=self.today+pub.DAY
        updates={d:digest("new"+str(d)) for d in days(tomorrow-2*pub.DAY,tomorrow)}
        revised=pub._next(fresh,pub.FIRST,tomorrow,updates)
        self.assertEqual({d:v for d,v in revised.items() if d<min(updates)},
                         {d:v for d,v in fresh.items() if d<min(updates)})
        self.assertEqual({d:revised[d] for d in updates},updates)
        self.assertEqual(pub._next(revised,pub.FIRST,tomorrow,updates),revised)
        self.assertEqual(fresh,self.all)

    def test_reject_incomplete_calendar_and_mixed_dates(self):
        for change in ({}, {**self.live,self.today:next(iter(self.old.values()))},
                       {**self.live,pub.FIRST:digest("extra")},dict(list(self.live.items())[:2])):
            with self.assertRaises(InvalidEvidence):
                pub._next(self.old,pub.FIRST,self.today,change)
        damaged=dict(self.old)
        del damaged[pub.FIRST]
        with self.assertRaises(InvalidEvidence):pub._next(damaged,pub.FIRST,self.today,self.live)
        bad=self.today+2*pub.DAY
        with self.assertRaises(InvalidEvidence):
            pub._next(self.all,pub.FIRST,bad,{d:digest(str(d)) for d in days(self.today,bad)})

    def test_one_missed_day_can_only_be_recovered_by_a_complete_new_three_day_round(self):
        later=self.today+2*pub.DAY
        fresh={d:digest("fresh"+str(d)) for d in days(self.today,later)}
        saved=self.all.copy()
        result=pub._next(self.all,pub.FIRST,later,fresh)
        self.assertEqual(result,{**saved,**fresh})
        self.assertEqual(list(result),days(pub.FIRST,later))
        self.assertEqual(self.all,saved)
        self.assertEqual(pub._next(result,pub.FIRST,later,fresh),result)
        for d in fresh:
            with self.assertRaisesRegex(InvalidEvidence,"incomplete_focus_round"):
                pub._next(saved,pub.FIRST,later,{k:v for k,v in fresh.items() if k!=d})
            with self.assertRaisesRegex(InvalidEvidence,"stale_focus_close"):
                pub._next(saved,pub.FIRST,later,{**fresh,d:saved[self.today]})
        for offset in (3,4,10):
            later=self.today+offset*pub.DAY
            current={d:digest("now"+str(d)) for d in days(later-2*pub.DAY,later)}
            with self.assertRaisesRegex(InvalidEvidence,"focus_backfill_required"):
                pub._next(saved,pub.FIRST,later,current)

    def test_recovery_does_not_promote_old_intraday_original_or_incomplete_child_list(self):
        db=MagicMock()
        now=self.record[7]+2*pub.DAY
        for seen,n in ((self.record[7],28),(now-timedelta(hours=1),28),(now,27)):
            with patch.object(pub.capture,"project_receipt",return_value=(seen,list(range(n)),"lingxing-mcp")), \
                 self.assertRaisesRegex(InvalidEvidence,"stale_focus_round"):
                pub._materialize(db,(self.store,51,"333"),now,self.today,digest("original"),self.scope)
        db.execute.assert_not_called()

    def _recovery(self):
        previous=pub._checked(self.ctx,self.record)
        today=self.today+2*pub.DAY
        clock=datetime.combine(today,datetime.min.time(),tzinfo=PT)+timedelta(minutes=22)
        now=clock.astimezone(timezone.utc)
        current=days(self.today,today)
        receipts={d:(digest("fresh"+str(d)),now-timedelta(seconds=i)) for i,d in enumerate(current,1)}
        updated={**previous["batches"],**{d:r[0] for d,r in receipts.items()}}
        result=dict(previous,batches=updated,release_id=previous["release_id"]+1,last=today,
                    product_received_at=receipts[today][1],published=now+timedelta(seconds=1))
        db=MagicMock()
        db.info.transaction_status=pub.TransactionStatus.IDLE
        db.execute.return_value.fetchone.side_effect=[(True,),(result["release_id"],)]
        rows=[(d,bid,stamp,None,"lingxing_mcp",pub.capture.PRODUCT_ASIN,51,"USD","checked",
               now,d,d,True,28,28) for d,(bid,stamp) in receipts.items()]
        db.execute.return_value.fetchall.side_effect=[rows,[(d,28,28,True) for d in current]]
        self.enterContext(patch.object(focus,"independent",return_value=False))
        self.enterContext(patch.object(pub,"_capacity"))
        self.enterContext(patch.object(pub,"bound",return_value=(self.store,51,"333")))
        self.enterContext(patch.object(pub,"head",side_effect=[previous,result]))
        self.enterContext(patch.object(pub.capture,"_service"))
        self.enterContext(patch.object(pub.capture,"_context",return_value=self.ctx))
        self.enterContext(patch.object(pub.capture,"_latest",side_effect=lambda db,s,d:receipts.get(d)))
        self.timer=self.enterContext(patch.object(pub.capture,"_clock",side_effect=[now,now,result["published"]]))
        self.materialize=self.enterContext(patch.object(pub,"_materialize",
            side_effect=lambda db,s,t,d,key,scope:receipts[d][1]))
        return db,receipts,result

    def test_publish_replays_all_three_and_checks_the_post_close_rows(self):
        db,receipts,result=self._recovery()
        status=pub.publish(db)
        self.assertEqual((status["status"],status["new_days"]),("published",3))
        self.assertEqual([(c.args[3],c.args[4]) for c in self.materialize.call_args_list],
                         [(d,v[0]) for d,v in receipts.items()])
        self.assertEqual(db.execute.return_value.fetchall.call_count,2)
        self.assertNotIn(self.all[self.today],result["batches"].values())

    def test_missing_or_mixed_hour_receipts_block_before_projection(self):
        db,receipts,result=self._recovery()
        key,stamp=receipts[self.today]
        for bad in (None,(key,stamp-timedelta(hours=1)),(key,stamp+timedelta(minutes=1))):
            db.execute.return_value.fetchone.side_effect=[(True,)]
            pub.head.side_effect=[pub._checked(self.ctx,self.record)]
            self.timer.side_effect=[stamp+timedelta(seconds=1)]
            receipts[self.today]=bad
            with self.assertRaisesRegex(InvalidEvidence,"incomplete_focus_round"):
                pub.publish(db)
        self.materialize.assert_not_called()

    def test_hour_change_during_final_verification_aborts_transaction(self):
        db,_,result=self._recovery()
        end=result["published"]
        self.timer.side_effect=[end-timedelta(seconds=1),end,end+timedelta(hours=1)]
        with self.assertRaisesRegex(InvalidEvidence,"focus_hour_changed"):
            pub.publish(db)
        self.assertIs(db.transaction.return_value.__exit__.call_args.args[0],InvalidEvidence)

    def test_head_requires_real_binding_and_exact_immutable_proof(self):
        self.assertEqual(pub._checked(self.ctx,self.record)["batches"],self.all)
        future=MagicMock()
        future.execute.return_value.fetchone.return_value=(None,*self.record[1:])
        with self.assertRaises(InvalidEvidence):
            pub.head(future,self.ctx,allow_empty=True)
        sql=future.execute.call_args.args[0]
        self.assertIn("CASE WHEN published_at<=statement_timestamp()",sql)
        self.assertNotIn("AND published_at<=",sql)
        for i,v in [(0,567),(1,"foreign"),(2,99),(3,digest("foreign")),(4,pub.FIRST-pub.DAY),
                    (5,pub.EFFECTIVE+pub.DAY),(7,self.record[7]-pub.DAY),(8,self.record[8]+pub.DAY),
                    (9,{}),(10,digest("changed")),(11,999),(12,focus.MIN_RELEASE)]:
            row=self.record.copy();row[i]=v
            with self.subTest(column=i),self.assertRaises(InvalidEvidence):pub._checked(self.ctx,row)
        db=MagicMock()
        with self.assertRaises(InvalidEvidence):pub.head(db,self.ctx,564)
        db.execute.assert_not_called()

    def test_scope_routing_is_explicit(self):
        import v6_context
        db=MagicMock()
        with patch.object(v6_context,"binding",return_value=self.ctx),patch.object(focus,"independent",return_value=True),patch.object(v6_context,"head") as old:
            db.execute.return_value.fetchone.return_value=tuple(self.record)
            out=v6_context.current(db)
            self.assertEqual(out["scope_id"],self.scope)
            self.assertEqual(focus.tables(out).facts,"v6.focus_product_daily")
            db.execute.return_value.fetchone.return_value=None
            with self.assertRaises(InvalidEvidence):v6_context.current(db)
            old.assert_not_called()

    def test_hosted_reports_cannot_queue_a_legacy_refresh(self):
        from v6_ad_host import _refresh
        from v6_log_supplement import _product_calendar
        db=MagicMock(closed=False)
        db.execute.return_value.fetchone.return_value=(True,)
        with patch("v6_intraday_refresh.tick",side_effect=AssertionError("old scope called")) as old:
            self.assertEqual(_refresh(db,None),("focus_managed",None))
            old.assert_not_called()
        with patch("v6_log_supplement.current",return_value=self.ctx),patch.object(pub,"head",return_value={"last":self.today}) as new:
            self.assertEqual(_product_calendar(db),{"last":self.today})
            new.assert_called_once_with(db,self.ctx)
            new.side_effect=InvalidEvidence("invalid_focus_manifest")
            with self.assertRaises(InvalidEvidence):_product_calendar(db)
