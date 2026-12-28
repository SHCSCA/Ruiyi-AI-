"""Replay the actual focus publisher against synthetic immutable, local receipts."""
from contextlib import contextmanager,nullcontext
from copy import deepcopy
from datetime import date,timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import test_v6_focus_capture as fixture
import v6_focus as focus
import v6_focus_capture as capture
import v6_focus_job as job
import v6_focus_release as pub
from lx_contract import strict_loads
from v6_metrics import InvalidEvidence,PT,bounds
from v6_release import days,manifest_hash
from v6_store import canonical,digest


SHOP,SID,_=SCOPE=fixture.SCOPE
SCOPE_ID=focus.data_scope(SID)
OLD=pub.EFFECTIVE+2*pub.DAY
RID=focus.MIN_RELEASE
HOUR=timedelta(hours=1)
SECOND=timedelta(seconds=1)


class Ledger(fixture.DB):
    """Atomic manifest, item and origin tables. No PG or reader connection."""
    def __init__(self,lag=4):
        super().__init__()
        self.today=OLD+lag*pub.DAY
        self.now=bounds(self.today)[0]+timedelta(minutes=25)
        self.items,self.origins,self.manifests={},{},{}
        self.history={d:digest("old"+str(d)) for d in days(pub.FIRST,OLD)}
        original_at=bounds(OLD)[0]+HOUR
        origin=self.add(OLD,original_at)
        self.history[OLD]=origin
        self.manifests[RID]=(RID,SHOP,SID,SCOPE_ID,pub.FIRST,pub.EFFECTIVE,OLD,
            original_at,original_at+SECOND,{str(d):bid for d,bid in self.history.items()},
            manifest_hash("preview",SHOP,SCOPE_ID,self.history),pub.ANCHOR_ID,None)
        self.live={d:self.add(d,self.now-SECOND) for d in days(self.today-2*pub.DAY,self.today)}
        self.local={}
        for d in days(OLD,self.today-3*pub.DAY):
            # A real post-close observation can share a byte-identical
            # original from the prior day's hour; its own stamp is authoritative.
            self.local[d]=self.add(d,bounds(d)[1]+HOUR,original=origin if d==OLD else None)
        self.timely=True
        self.damage_day=None
        self.verified=[]
        self.checked=[]
        self.inserted=[]

    def add(self,day,at,*,doc=None,original=None):
        attrs=capture._attrs(SCOPE,day,fixture.CTX,at,original)
        name=capture._POINTER if original else capture.PRODUCT_ASIN
        body=fixture.encoded(dict(original=original) if original else doc or fixture.envelope())
        sha=digest(body)
        key=digest(canonical([SHOP,"lingxing-mcp",name,sha,attrs]))
        self.ledger[key]=("lingxing-mcp",name,at,body,sha,attrs)
        return key

    @contextmanager
    def transaction(self):
        before=deepcopy((self.items,self.origins,self.manifests))
        with super().transaction():
            try:
                yield
            except BaseException:
                self.items,self.origins,self.manifests=before
                raise

    def cursor(self):
        return nullcontext(self)

    def executemany(self,sql,values):
        assert sql.startswith("INSERT INTO v6.focus_item")
        for fact,ordinal,child,parent,skus,raw,*metrics in values:
            self.items.setdefault(fact,[]).append((ordinal,child,parent,skus,strict_loads(raw),*metrics))

    def execute(self,sql,args=None):
        def one(row):
            return SimpleNamespace(fetchone=lambda:row)
        def many(rows):
            return SimpleNamespace(fetchall=lambda:rows)
        if "pg_try_advisory_xact_lock" in sql:
            assert args==(pub.LOCK,)
            return one((True,))
        if "FROM v6.focus_manifest" in sql:
            return one(self.manifests[args[-1] or max(self.manifests)])
        if "SELECT receipt_id,acquired_at" in sql:
            self.checked.append(args[2])
        if "bool_and(acquired_at<=received_at" in sql:
            now,shop,keys=args
            assert now==self.now and shop==SHOP
            return one((sum(k in self.ledger for k in keys),self.timely))
        if sql.startswith("SELECT 1 FROM v6.focus_item"):
            return one((1,) if args[0] in self.items else None)
        if "FROM v6.focus_item WHERE fact_key" in sql:
            return many(self.items[args[0]])
        if "INSERT INTO v6.focus_origin" in sql:
            self.inserted.append(args[4])
            self.origins.setdefault(args[3],args)
            return
        if "FROM v6.focus_origin WHERE batch_id" in sql:
            return one(self.origins[args[0]])
        if "INSERT INTO v6.focus_manifest" in sql:
            shop,sid,scope,prior,anchor,first,effective,today,seen,raw,signature=args
            rid=max(self.manifests)+1
            self.manifests[rid]=(rid,shop,sid,scope,first,effective,today,seen,self.now,
                                 strict_loads(raw),signature,anchor,prior)
            return one((rid,))
        if "FROM v6.focus_release_day r JOIN v6.focus_batch" in sql:
            release,store,scope,start,end=args
            assert (store,scope)==(SHOP,SCOPE_ID)
            self.verified.append((start,end))
            rows=[]
            for d in days(start,end):
                key=self.manifests[release][9][str(d)]
                at=self.origins[key][-1]
                rows.append((d,key,at,None,"lingxing_mcp",capture.PRODUCT_ASIN,SID,"USD","checked",
                             self.now,d,d,True,28,28))
            return many(rows)
        if "FROM v6.focus_release_day r JOIN LATERAL" in sql:
            _,release,_,_,start,end,*_=args
            checks=[]
            for d in days(start,end):
                key=self.manifests[release][9][str(d)]
                rows=self.items[self.origins[key][-2]]
                checks.append((d,len(rows),len({x[1] for x in rows}),d!=self.damage_day))
            return many(checks)
        return super().execute(sql,args)


class FocusRecovery(TestCase):
    def setUp(self):
        self.enterContext(patch.object(capture,"os",SimpleNamespace(name="posix")))
        self.enterContext(patch.object(capture,"_scope",return_value=SCOPE))
        self.enterContext(patch.object(capture,"current",return_value=fixture.CTX))
        self.enterContext(patch.object(pub,"bound",return_value=SCOPE))
        self.enterContext(patch.object(pub,"_capacity"))
        self.enterContext(patch.object(focus,"independent",return_value=False))
        self.reader=self.enterContext(patch.object(capture,"Reader",side_effect=AssertionError("offline")))
        self.fetch=self.enterContext(patch.object(capture,"collect",side_effect=AssertionError("no collection")))

    def tearDown(self):
        self.reader.assert_not_called()
        self.fetch.assert_not_called()

    def refused(self,db,reason):
        before=deepcopy((db.ledger,db.items,db.origins,db.manifests))
        with self.assertRaisesRegex(InvalidEvidence,reason):
            pub.publish(db)
        self.assertEqual((db.ledger,db.items,db.origins,db.manifests),before)

    def test_intraday_tail_and_all_missing_dates_replay_without_touching_closed_days(self):
        for lag in (3,4,7):
            with self.subTest(lag=lag):
                db=Ledger(lag)
                # A later stray receipt for an already frozen day must stay out.
                db.add(OLD-pub.DAY,db.now-SECOND)
                prior=deepcopy(db.manifests[RID])
                raw=deepcopy(db.ledger)
                event=pub.publish(db)
                self.assertEqual((event["status"],event["new_days"],event["recovered_days"]),("published",3,lag-2))
                self.assertEqual(db.ledger,raw)
                self.assertEqual(db.manifests[RID],prior)
                pinned=pub.head(db,fixture.CTX,RID)
                latest=pub.head(db,fixture.CTX)
                self.assertEqual(pinned["batches"],db.history)
                self.assertEqual(latest["batches"],{**db.history,**db.local,**db.live})
                self.assertEqual(set(db.checked),set(map(str,days(OLD,db.today))))
                self.assertEqual(db.verified,[(OLD,db.today)])
                self.assertEqual(len(db.origins),lag+1)
                self.assertTrue(all(len(v)==28 for v in db.items.values()))
                self.assertEqual(db.origins[db.local[OLD]][-1],bounds(OLD)[1]+HOUR)
                self.assertEqual(db.manifests[RID+1][-1],RID)
                self.assertEqual(latest["closed_through"],db.today-pub.DAY)
                again=pub.publish(db)
                self.assertEqual((again["status"],again["recovered_days"]),("preserved",0))
                self.assertEqual(len(db.manifests),2)
                self.assertEqual(len(db.inserted),lag+1)

    def test_missing_previous_close_and_interior_gap_never_fall_back_or_skip(self):
        db=Ledger()
        del db.ledger[db.local[OLD]]
        self.refused(db,"stale_focus_close")
        db=Ledger(6)
        del db.ledger[db.local[OLD+pub.DAY]]
        self.refused(db,"focus_backfill_required")
        db.add(OLD+pub.DAY,bounds(OLD+pub.DAY)[1]-SECOND)
        self.refused(db,"stale_focus_close")
        self.assertFalse(db.inserted)

    def test_invalid_latest_evidence_never_promotes_an_earlier_close(self):
        for reason,key,value in (("focus_ratio_mismatch","acos","0.90"),
                                 ("invalid_focus_pair","asin","B0ZZZZZZZZ"),
                                 ("wrong_day","report_date","2025-01-01")):
            db=Ledger()
            doc=fixture.envelope()
            doc["data"]["data"]["list"][0][key]=value
            db.add(OLD+pub.DAY,db.now-HOUR,doc=doc)
            self.refused(db,"invalid_focus_scope" if reason=="wrong_day" else reason)
            self.assertEqual(db.inserted,[OLD])  # Changes to the first close were rolled back.
        db=Ledger()
        doc=fixture.envelope()
        doc["data"]["data"]["list"].pop()
        db.add(OLD+pub.DAY,db.now-HOUR,doc=doc)
        self.refused(db,"incomplete_focus_products")

    def test_ambiguous_future_or_invalid_reference_is_not_a_close(self):
        db=Ledger()
        db.add(OLD,db.ledger[db.local[OLD]][2]+SECOND)
        self.refused(db,"ambiguous_focus_receipt")
        db=Ledger()
        db.add(OLD,db.now+HOUR)
        self.refused(db,"stale_focus_close")
        db=Ledger()
        db.timely=False
        self.refused(db,"stale_focus_close")
        db=Ledger()
        del db.ledger[db.history[OLD]]
        self.refused(db,"missing_focus_receipt")
        db=Ledger()
        key=db.local[OLD]
        entry=db.ledger[key]
        db.ledger[key]=(*entry[:3],entry[3]+b"tampered",*entry[4:])
        self.refused(db,"invalid_focus_receipt")

    def test_live_days_still_require_current_hour_before_any_repair(self):
        for age in (0,1,2):
            db=Ledger()
            d=db.today-age*pub.DAY
            del db.ledger[db.live[d]]
            db.add(d,db.now-HOUR)
            self.refused(db,"incomplete_focus_round")
            self.assertFalse(db.inserted)
            self.assertNotIn(str(OLD),db.checked)
        db=Ledger()
        db.damage_day=OLD
        self.refused(db,"focus_members_incomplete")
        self.assertEqual(db.verified,[(OLD,db.today)])

    def test_two_failed_hours_without_today_resume_on_the_next_complete_round(self):
        db=Ledger(3)
        del db.ledger[db.live[db.today]]
        for _ in range(2):
            self.refused(db,"incomplete_focus_round")
            self.assertFalse(db.inserted)
            db.now+=HOUR
            for day in (db.today-2*pub.DAY,db.today-pub.DAY):
                db.add(day,db.now-SECOND)
        latest=db.add(db.today,db.now-SECOND)
        self.assertEqual(pub.publish(db)["recovered_days"],1)
        current=pub.head(db,fixture.CTX)
        self.assertEqual(current["batches"][db.today],latest)
        self.assertEqual(current["batches"][OLD],db.local[OLD])
        self.assertEqual(len(db.manifests),2)

    def test_post_close_threshold_is_the_next_pacific_midnight_even_across_dst(self):
        for day in (date(2027,3,14),date(2027,11,7)):
            db=Ledger(3)
            db.ledger.clear()
            midnight=bounds(day)[1]
            db.now=bounds(day+3*pub.DAY)[0]+HOUR
            prior=dict(last=day,closed_through=day-pub.DAY,intraday=True,
                       batches={day:digest("old")},published=bounds(day)[0]+HOUR)
            db.add(day,midnight-SECOND)
            with self.assertRaisesRegex(InvalidEvidence,"stale_focus_close"):
                pub._local_closes(db,SCOPE,prior,db.now)
            key=db.add(day,midnight)
            self.assertEqual(pub._local_closes(db,SCOPE,prior,db.now),{day:(key,midnight)})

    def test_recovery_keys_cannot_replace_previously_closed_dates(self):
        db=Ledger()
        for invalid in ({}, {**db.local,OLD-pub.DAY:digest("not allowed")},
                        {d:k for d,k in db.local.items() if d!=OLD}):
            with self.assertRaisesRegex(InvalidEvidence,"focus_backfill_required"):
                pub._next(db.history,pub.FIRST,db.today,db.live,recovered=invalid)
        with self.assertRaisesRegex(InvalidEvidence,"stale_focus_close"):
            pub._next(db.history,pub.FIRST,db.today,db.live,recovered={**db.local,OLD:db.history[OLD]})
        with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_calendar"):
            pub._next(db.history,pub.FIRST,db.today,db.live,recovered={**db.local,OLD:db.live[db.today]})


class ManagedLedger(Ledger):
    def __init__(self,lag):
        super().__init__(lag)
        self.locks=set()
        self.owned=True
        self.ownership_checks=0

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self,*args):
        pass

    def execute(self,sql,args=None):
        if sql==job._OWNED:
            self.ownership_checks+=1
            return SimpleNamespace(fetchone=lambda:(self.owned and set(args[0])==self.locks,))
        if "pg_try_advisory_lock(" in sql:
            self.locks.add(args[0])
        if "pg_advisory_unlock(" in sql:
            self.locks.remove(args[0])
        return super().execute(sql,args)

    @contextmanager
    def transaction(self):
        previous=self.info.transaction_status
        try:
            self.info.transaction_status=capture.TransactionStatus.INTRANS
            with super().transaction():
                yield
        finally:
            self.info.transaction_status=previous


class InterruptedRelease(TestCase):
    """Real hourly collection, closure requests, archive, and publication. No network."""
    def setUp(self):
        self.enterContext(patch.object(capture,"os",SimpleNamespace(name="posix")))
        self.enterContext(patch.object(capture,"_scope",return_value=SCOPE))
        self.enterContext(patch.object(capture,"current",return_value=fixture.CTX))
        self.enterContext(patch.object(job,"current",return_value=fixture.CTX))
        self.enterContext(patch.object(pub,"bound",return_value=SCOPE))
        self.enterContext(patch.object(job,"bound",return_value=SCOPE))
        for mod in (pub,capture,job):
            self.enterContext(patch.object(mod,"_capacity"))
        self.enterContext(patch.object(job,"_reserved",return_value=None))
        self.enterContext(patch.object(focus,"independent",return_value=False))
        self.enterContext(patch.object(capture,"Reader",side_effect=AssertionError("unmanaged request")))
        self.enterContext(patch.object(job,"Reader",return_value=SimpleNamespace(product_check=self.fetch)))
        self.enterContext(patch.object(job,"host_connection",side_effect=lambda lane:nullcontext(self.db)))
        self.output=self.enterContext(patch("builtins.print"))
        self.requests=[]
        self.hook=lambda day,doc:None

    def prepare(self,lag):
        self.requests.clear()
        self.db=ManagedLedger(lag)
        for key in self.db.local.values():
            del self.db.ledger[key]

    def fetch(self,sid,day,children):
        self.assertEqual((sid,children),(SID,sorted(focus.CHILDREN)))
        self.assertEqual(self.db.locks,{job.LOCK,f"ruiyi:focus-product:{SHOP}:{day}"})
        self.assertEqual(self.db.info.transaction_status,capture.TransactionStatus.IDLE)
        self.requests.append(day)
        doc=fixture.envelope()
        self.hook(day,doc)
        return capture._query(sid,day),fixture.encoded(doc)

    def test_recover_intraday_tail_and_missing_suffix_once_only(self):
        for lag in (3,4,7):
            with self.subTest(lag=lag):
                self.prepare(lag)
                db=self.db
                original=deepcopy(db.manifests[RID])
                # Ordinary historical collection always reuses the archived
                # intraday original. Only the job may request its close.
                self.assertTrue(capture.collect(db,OLD)["intraday"])
                self.assertEqual(job.main(["--rolling"]),0)
                suffix=days(OLD,db.today-3*pub.DAY)
                self.assertEqual(self.requests,suffix)
                self.assertEqual(db.manifests[RID],original)
                latest=pub.head(db,fixture.CTX)
                self.assertEqual(latest["release_id"],RID+1)
                for d in days(pub.FIRST,OLD-pub.DAY):
                    self.assertEqual(latest["batches"][d],db.history[d])
                self.assertTrue(all(latest["batches"][d]==db.live[d] for d in db.live))
                closed=db.ledger[latest["batches"][OLD]]
                self.assertEqual((closed[2],closed[5]["original"]),(db.now,db.history[OLD]))
                self.assertEqual(db.ownership_checks,2*len(suffix))
                self.assertFalse(db.locks)
                self.assertEqual(job.main(["--rolling"]),0)
                self.assertEqual(self.requests,suffix)
                self.assertEqual(len(db.manifests),2)

    def test_fresh_window_first_then_skip_local_closes_and_repair_unpublished_day(self):
        self.prepare(6)
        db=self.db
        db.add(OLD+pub.DAY,bounds(OLD+pub.DAY)[1]+HOUR)
        db.add(OLD+2*pub.DAY,bounds(OLD+2*pub.DAY)[0]+HOUR)
        for key in db.live.values():
            del db.ledger[key]
        self.assertEqual(job.main(["--rolling"]),0)
        self.assertEqual(self.requests,[db.today-i*pub.DAY for i in range(3)]+
                         [OLD,OLD+2*pub.DAY,OLD+3*pub.DAY])
        self.assertFalse(db.locks)

    def test_429_leaves_verified_progress_and_no_partial_publication(self):
        self.prepare(5)
        def throttle(day,doc):
            if day>OLD:
                raise InvalidEvidence("mcp_rate_limited")
        self.hook=throttle
        self.assertEqual(job.main(["--rolling"]),2)
        self.assertEqual(self.requests,[OLD,OLD+pub.DAY])
        self.assertEqual(max(self.db.manifests),RID)
        self.assertFalse(self.db.locks)
        self.hook=lambda day,doc:None
        self.assertEqual(job.main(["--rolling"]),0)
        self.assertEqual(self.requests,[OLD,OLD+pub.DAY,OLD+pub.DAY,OLD+2*pub.DAY])

    def test_long_repair_yields_to_next_hour_and_retains_previous_progress(self):
        self.prepare(10)
        db=self.db
        def advance(day,doc):
            # Several RPCs may be needed for one day. Never give each date
            # a fresh service deadline.
            db.now+=timedelta(seconds=65)
        self.hook=advance
        first=job.available_cycle(db)
        self.assertEqual((first["status"],first["reason"]),("deferred","wait_expired"))
        self.assertEqual(self.requests,days(OLD,OLD+4*pub.DAY))
        self.assertFalse(db.locks)
        self.assertEqual(max(db.manifests),RID)
        db.now+=HOUR
        self.hook=lambda day,doc:None
        self.assertEqual(job.main(["--rolling"]),0)
        self.assertEqual(self.requests,days(OLD,OLD+4*pub.DAY)+
            [db.today-i*pub.DAY for i in range(3)]+days(OLD+5*pub.DAY,db.today-3*pub.DAY))
        self.assertEqual(pub.head(db,fixture.CTX)["last"],db.today)

    def test_no_recovery_on_cold_start_or_invalid_live_rates(self):
        self.prepare(3)
        with patch.object(pub,"head",return_value=None):
            result=job.available_cycle(self.db)
        self.assertEqual(len(result["results"]),3)
        self.assertEqual(self.requests,[])
        self.assertFalse(self.db.locks)
        raw=fixture.envelope()
        raw["data"]["data"]["list"][0]["acos"]="0.90"
        del self.db.ledger[self.db.live[self.db.today]]
        self.db.add(self.db.today,self.db.now-SECOND,doc=raw)
        self.assertEqual(job.main(["--rolling"]),3)
        self.assertEqual(self.requests,[])
        self.assertFalse(self.db.locks)
        self.assertEqual(max(self.db.manifests),RID)

    def test_closure_does_not_replace_damaged_facts_or_refresh_expired_history(self):
        for error in ("tampered","bad_rate","expired","lost_original"):
            self.prepare(366 if error=="expired" else 4)
            db=self.db
            if error=="tampered":
                bad=db.add(OLD+pub.DAY,db.now-HOUR)
                entry=db.ledger[bad]
                db.ledger[bad]=(*entry[:3],entry[3]+b"bad",*entry[4:])
            elif error=="bad_rate":
                doc=fixture.envelope()
                doc["data"]["data"]["list"][0]["acos"]="0.90"
                db.add(OLD+pub.DAY,db.now-HOUR,doc=doc)
            elif error=="lost_original":
                del db.ledger[db.history[OLD]]
            self.assertEqual(job.main(["--rolling"]),2,error)
            self.assertFalse(self.requests,error)
            self.assertFalse(db.locks)
            self.assertEqual(max(db.manifests),RID)

    def test_invalid_recovery_response_or_lost_lock_does_not_poison_archive(self):
        for error in ("bad_rate","lost_lock","clock","head"):
            self.prepare(3)
            db=self.db
            def hook(day,doc):
                if error=="bad_rate":doc["data"]["data"]["list"][0]["acos"]="0.90"
                if error=="lost_lock":db.owned=False
                if error=="clock":db.now+=HOUR
                if error=="head":
                    db.manifests[RID+1]=(RID+1,*db.manifests[RID][1:-1],RID)
            self.hook=hook
            before=dict(db.ledger)
            self.assertEqual(job.main(["--rolling"]),2,error)
            self.assertEqual(self.requests,[OLD])
            self.assertFalse(db.locks)
            self.assertEqual(db.ledger,before)
            self.assertFalse(db.inserted)
