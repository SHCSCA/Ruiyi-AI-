"""Compare pinned evidence, including a refused revision, through an isolated PG queue."""
from datetime import date, timedelta
from unittest import TestCase, skipUnless
from unittest.mock import MagicMock, patch

from test_v6_store import DSN, SID, STORE, item, page
from v6_data_routes import _closed_coverage, _compare_day, _recheck_days, revision_days, _rolling_window
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds
from v6_reconcile import DAILY_FIELDS, compare_repeated_day
from v6_release import append, head, install as install_release, product_scope
from v6_store import connect, ingest, install
import v6_queue as queue
import v6_preview_rechecks as rolling

DAY=timedelta(days=1)
SCOPE=product_scope(SID)


class Calendar(TestCase):
    def test_single_carry_and_verdict_are_distinct(self):
        day=date(2026,11,2)
        start=bounds(day)[0]
        ctx=dict(first=day-6*DAY,closed_through=day-DAY,published=start+timedelta(hours=2),
                 store_id=STORE,scope_id=SCOPE,stage="preview",sid=SID,release_id=6,
                 local_closed_days=tuple(day-n*DAY for n in (1,2,3,4)))
        def entry(age,native,observed,verdict=None):
            return (day-age*DAY,native,False,observed,None,None,verdict,None,None,None,5,"manual",1)
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[
            entry(1,True,start+timedelta(minutes=2)),
            entry(2,True,bounds(day-2*DAY)[1]-timedelta(seconds=2)),
            entry(3,True,start,'different'),entry(4,None,start),
            entry(5,False,start),entry(6,True,start)]
        data=_recheck_days(db,ctx)["items"]
        self.assertEqual([x["status"] for x in data[:6]],
                         ["single","carried","conflict","unavailable","extracted","unconfirmed"])
        self.assertTrue(all(r["fields"] is None and r["children"] is None for r in data[:6]))

    def test_window_age_is_pinned_to_publication_not_wall_time(self):
        day=date(2026,11,2)
        start=bounds(day)[0]
        ctx=dict(first=day-30*DAY,closed_through=day-DAY,published=start+timedelta(hours=1),
                 store_id=STORE,scope_id=SCOPE,stage="preview",sid=SID,release_id=4,
                 local_closed_days=(day-8*DAY,day-2*DAY,day-DAY))
        db=MagicMock()
        rows=[(day,start),(day-DAY,start),(day-2*DAY,bounds(day-2*DAY)[0]),
              (day-8*DAY,bounds(day-7*DAY)[0])]
        db.execute.return_value.fetchall.return_value=rows
        checks=[dict(first=day-n*DAY,last=day-DAY,status="pending") for n in (1,7,30)]
        data=_rolling_window(db,ctx,checks)
        self.assertEqual(data["service_day"],day)
        self.assertEqual(data["first"],day-2*DAY)
        self.assertEqual(data["fixed_through"],day-3*DAY)
        self.assertEqual(data["recent_single_receipts"],[day-2*DAY,day-DAY])
        self.assertEqual([r['single_receipt_days'] for r in checks],[1,2,3])
        self.assertEqual([r['carried_days'] for r in checks],[0,1,1])
        checks[1]['status']='different'
        db.execute.return_value.fetchall.return_value=rows[:2]
        _rolling_window(db,ctx,checks)
        self.assertEqual([r['status'] for r in checks],['pending','different','invalid'])

    def test_fresh_requires_both_receipts_on_the_publication_day(self):
        day=date(2026,11,1)  # long day
        first=day-4*DAY
        start=bounds(day)[0]
        ctx=dict(first=first,closed_through=day-DAY,published=start+timedelta(hours=24,minutes=30),
                 store_id=STORE,scope_id=SCOPE,stage="preview",sid=SID,release_id=4)
        def evidence(age,a,b,status):
            return (day-age*DAY,True,status=="matched",start+a*DAY,start+b*DAY,ctx["published"],
                    status,"12",list(DAILY_FIELDS),"check",3,"replay",None)
        db=MagicMock()
        rows=db.execute.return_value.fetchall
        rows.return_value=[evidence(4,-1,-1,"matched"),evidence(3,0,0,"different"),
                           evidence(2,-1,0,"matched"),evidence(1,0,0,"matched")]
        result=_recheck_days(db,ctx)
        self.assertEqual([x["status"] for x in result["items"][:5]],
                         ["fresh","earlier","conflict","earlier","outside"])
        self.assertEqual(result["service_day"],day)
        self.assertEqual(len(result["items"]),60)
        self.assertIsNone(result["items"][2]["fields"])
        self.assertIsNone(result["items"][2]["children"])
        rows.return_value.pop()
        with self.assertRaisesRegex(InvalidEvidence,"incomplete_recheck_inventory"):
            _recheck_days(db,ctx)

    def test_old_revision_review_never_conflates_missing_clicks_with_zero(self):
        db=MagicMock()
        day=date(2026,12,12)
        ctx=dict(first=day,closed_through=day,published=bounds(day)[1]+DAY,store_id=STORE,
                 scope_id=SCOPE,stage="preview",sid=SID,release_id=8,batches={day:"released"})
        db.execute.return_value.fetchone.return_value=("released","repeat",None,None,list(DAILY_FIELDS[:12]),"2")
        base=dict.fromkeys(DAILY_FIELDS,0)
        with patch("v6_reconcile.daily_rows",side_effect=[
                {"A":dict(base,impressions=12),"B":dict(base,clicks=None)},
                {"A":dict(base,impressions=11),"B":base}]):
            result=_compare_day(db,ctx,day)
            self.assertTrue(result["same_original"])
            self.assertEqual(result["changed_children"],2)
            changes={d["field"]:d for d in result["differences"]}
            self.assertEqual(changes["impressions"]["delta"],-1)
            self.assertIsNone(changes["clicks"]["delta"])
            self.assertEqual(changes["clicks"]["missing"],1)
        with self.assertRaisesRegex(InvalidEvidence,"outside_release_scope"):
            _compare_day(db,ctx,day+DAY)
        with self.assertRaisesRegex(InvalidEvidence,"missing_exact_control"):
            _compare_day(db,dict(ctx,batches={day:"alternative"}),day)

    @skipUnless(DSN,"isolated PG required")
    def test_two_rolling_phases_change_one_day_at_a_time(self):
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            install(db,STORE,SID)
            queue.install(db)
            install_release(db)
            now=db.execute("SELECT clock_timestamp()").fetchone()[0]
            slot=(now-timedelta(minutes=4)).replace(microsecond=0)
            dates=[slot.astimezone(PT).date()-age*DAY for age in (14,15)]
            def sample(day,seconds,clicks):
                value=dict(item("B012345678"),clicks=clicks)
                stamp=(slot+timedelta(seconds=seconds)).isoformat()
                return ingest(db,STORE,SID,[page([value],day=str(day),at=stamp)])["batch"]
            def pair(day,start,clicks):
                a,b=(sample(day,start+offset,clicks) for offset in (0,1))
                check=compare_repeated_day(db,STORE,a,b)
                self.assertEqual(check["outcome"],"matched")
                return a
            def info(r):
                return dict(r,store_id=STORE,scope_id=SCOPE,sid=SID)
            first=append(db,STORE,SCOPE,{day:pair(day,-20,5) for day in dates})
            pinned=_recheck_days(db,info(first))
            self.assertEqual(_closed_coverage(db,info(first)),dict(days=2,native=2,matched=2))
            previous=first
            for phase,day in zip(("rolling14","rolling60"),dates):
                task=queue.Task(STORE,PERFORMANCE,SCOPE,day,phase,slot)
                queue.enqueue(db,task)
                lease=queue.claim(db,"fixture",store_id=STORE,endpoint=PERFORMANCE,
                                  scope_id=SCOPE,task_key=task.task_key)
                self.assertIsNotNone(lease)
                bid=pair(day,10,6)
                current=append(db,STORE,SCOPE,{day:bid},lease=lease)
                self.assertEqual(queue.status(db,STORE,task.task_key)["status"],"checked")
                self.assertEqual(current["batches"],{**previous["batches"],day:bid})
                rolling.verify(db,info(previous),info(current),task,dict(
                    release=current["release_id"],phase=phase,stage="preview",new_batch=bid))
                self.assertEqual(_recheck_days(db,info(first)),pinned)
                result=_recheck_days(db,info(current))
                row=next(r for r in result["items"] if r["day"]==day)
                self.assertEqual((row["reason"],row["changed_fields"],row["fields"]),(phase,1,18))
                self.assertEqual(revision_days(db,info(current))[0]["metrics"]["spend"]["delta"],"0.00")
                detail=_compare_day(db,info(current),day)
                self.assertEqual(detail["differences"],[])
                self.assertEqual([x["source"] for x in detail["receipts"]],["previous","selected","reference"])
                self.assertEqual([x["clicks"] for x in detail["receipts"]],[5,6,6])
                invalid=sample(day,30,7)
                self.assertEqual(compare_repeated_day(db,STORE,bid,invalid)["outcome"],"different")
                self.assertEqual(_recheck_days(db,info(current)),result)
                self.assertEqual(head(db,STORE,SCOPE),current)
                previous=current
