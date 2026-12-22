"""Synthetic PT cutovers. No external connection or live collector."""
from contextlib import nullcontext
from datetime import date, timedelta
import json
from unittest import TestCase
from unittest.mock import patch

from psycopg.errors import QueryCanceled

import v6_rollover_audit as audit
from v6_metrics import InvalidEvidence, bounds
from v6_release import days, product_scope
from v6_store import digest


DAY=timedelta(days=1)
SECOND=timedelta(seconds=1)
TODAY=date(2026,12,16)
MIDNIGHT=bounds(TODAY)[0]
PRIOR=date(2026,12,12)
EXITED=date(2026,12,13)
SCOPE=("GOTONOVO-US",42,"6587991122334")
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],scope_id=product_scope(SCOPE[1]),stage="preview",
         first=PRIOR-20*DAY,last=TODAY-DAY,closed_through=TODAY-2*DAY,intraday=True,
         release_id=117,published=MIDNIGHT-20*SECOND,
         batches={d:digest(str(d)) for d in days(PRIOR-20*DAY,TODAY-DAY)})


class Snapshot:
    def __init__(self):
        self.now=MIDNIGHT
        self.stable=True
        self.installed={"binding","report_recovery_attempt"}
        for names in audit.annual._TABLES.values():
            self.installed.update(names)

    def transaction(self):
        return nullcontext()

    def execute(self,sql):
        if sql=="SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY":
            return
        if sql==audit._CLOCK:
            return self
        if sql==audit._TABLES:
            return [(k,) for k in self.installed]
        raise AssertionError("unexpected statement")

    def fetchone(self):
        return self.now,self.stable


class RolloverAudit(TestCase):
    def setUp(self):
        self.db=Snapshot()
        self.current=self.enterContext(patch.object(audit,"current",return_value=CTX))
        self.bound=self.enterContext(patch.object(audit,"bound",return_value=SCOPE))
        self.log={}
        self.states={}
        self.enterContext(patch("v6_gap_attempts.latest",return_value=self.log))
        self.enterContext(patch.object(audit,"latest",return_value=self.log))
        self.original=self.enterContext(patch("v6_term_recovery._original",return_value=("private",True)))
        self.products=self.enterContext(patch.object(audit.annual,"product_days",
            side_effect=lambda db,ctx,dates:self.facts("product",dates)))
        self.ads=self.enterContext(patch.object(audit.annual,"ad_days",
            side_effect=lambda db,ctx,scope,key,dates,now:self.facts(key,dates)))

    def facts(self,key,dates):
        result={}
        for day in dates:
            state=self.states.get((day,key),"ready")
            if state=="timeout":
                raise QueryCanceled()
            if state=="missing":
                result[day]=audit.annual._cell(state)
            else:
                stamp=bounds(day)[0 if state=="intraday" else 1]+SECOND
                result[day]=audit.annual._cell(state,0 if state=="empty" else 7,stamp)
        return result

    def test_midnight_uses_pg_day_even_while_the_new_product_release_is_pending(self):
        self.db.now=MIDNIGHT-SECOND
        before=audit.read(self.db,CTX,PRIOR)
        self.assertEqual((before["status"],before["day_count"],before["last"]),("unchanged",0,str(PRIOR)))
        self.ads.assert_not_called()
        self.products.assert_not_called()
        self.db.now=MIDNIGHT
        after=audit.read(self.db,CTX,PRIOR)
        self.assertEqual(after["status"],"ready")
        self.assertEqual((after["first"],after["last"],after["today"]),(str(EXITED),str(EXITED),str(TODAY)))
        self.assertEqual((after["version"],after["day_count"],after["omitted_days"]),(117,1,0))
        self.assertEqual(after["checked_at"],"2026-12-16T00:00:00-08:00")
        self.assertEqual(self.ads.call_count,3)
        self.assertEqual({c.args[3] for c in self.ads.call_args_list},{"sp","brand","terms"})
        self.assertTrue(all(c.args[4]==[EXITED] and c.args[5]==MIDNIGHT for c in self.ads.call_args_list))
        self.assertNotIn(SCOPE[2],json.dumps(after))
        self.assertNotIn(CTX["batches"][EXITED],json.dumps(after))

    def test_distinguish_missing_empty_and_only_intraday_from_closed_receipt(self):
        self.states.update({(EXITED,"sp"):"empty",(EXITED,"brand"):"intraday",(EXITED,"terms"):"missing"})
        report=audit.read(self.db,CTX,PRIOR)
        self.assertEqual(report["status"],"review")
        row,=report["days"]
        self.assertEqual(row["product"]["state"],"ready")
        self.assertEqual((row["sp"]["state"],row["sp"]["rows"]),("empty",0))
        self.assertEqual(row["brand"]["state"],"intraday")
        self.assertEqual(row["terms"],dict(state="missing",rows=None,received_at=None))

    def test_latest_hold_and_uncertain_commit_do_not_overwrite_verified_rows(self):
        for key in ("sp","brand","terms"):
            self.states[EXITED,key]="missing"
        for key,code in (("brand","independent_daily_totals_differ"),("sp","incomplete_recovery_summary"),
                         ("terms","verified_empty_term")):
            self.log[EXITED,key]=dict(state="held",reason=code,attempted_at=MIDNIGHT)
        row=audit.read(self.db,CTX,PRIOR)["days"][0]
        self.assertEqual([row[k]["state"] for k in ("sp","brand","terms")],
                         ["held_incomplete","held_conflict","held_empty"])
        self.original.assert_called_once_with(self.db,SCOPE,EXITED)
        self.log[EXITED,"terms"]["reason"]="term_totals_not_matched"
        self.log[EXITED,"sp"]["state"]="started"
        self.states[EXITED,"brand"]="ready"
        row=audit.read(self.db,CTX,PRIOR)["days"][0]
        self.assertEqual(row["brand"]["state"],"ready")
        self.assertEqual(row["terms"]["state"],"held_conflict")
        self.assertEqual(row["sp"]["state"],"missing")
        self.assertEqual(row["sp"]["attempt"],"started")
        self.assertIsNone(row["sp"]["rows"])

    def test_limit_reports_omitted_dates_and_does_not_expand_query(self):
        result=audit.read(self.db,CTX,EXITED-9*DAY)
        self.assertEqual((result["status"],result["omitted_days"],result["day_count"]),("review",2,7))
        dates=[EXITED-i*DAY for i in range(7)]
        self.assertEqual([r["day"] for r in result["days"]],list(map(str,dates)))
        self.assertTrue(all(c.args[4]==dates for c in self.ads.call_args_list))
        self.assertEqual(self.products.call_args.args[2],dates)

    def test_unavailable_sources_and_outside_release_are_not_missing(self):
        self.states[EXITED,"brand"]="timeout"
        self.db.installed.remove("term_item")
        row=audit.read(self.db,CTX,PRIOR)["days"][0]
        self.assertEqual((row["brand"]["state"],row["terms"]["state"]),("unavailable","unavailable"))
        self.assertEqual(row["sp"]["state"],"ready")
        old=dict(CTX,last=PRIOR+DAY,closed_through=PRIOR)
        self.current.return_value=old
        self.ads.reset_mock()
        row=audit.read(self.db,old,PRIOR)["days"][0]
        self.assertTrue(all(row[k]["state"]=="outside" for k in audit._FEEDS))
        self.ads.assert_not_called()

    def test_rejects_wrong_profile_binding_snapshot_and_calendar(self):
        for previous in (MIDNIGHT,"2026-12-12",EXITED+DAY):
            with self.assertRaises(InvalidEvidence):
                audit.read(self.db,CTX,previous)
        self.db.stable=False
        with self.assertRaisesRegex(InvalidEvidence,"rollover_snapshot_required"):
            audit.read(self.db,CTX,PRIOR)
        self.db.stable=True
        self.current.return_value=dict(CTX,batches={})
        with self.assertRaisesRegex(InvalidEvidence,"rollover_release_changed"):
            audit.read(self.db,CTX,PRIOR)
        self.bound.return_value=("OTHER-US",*SCOPE[1:])
        with self.assertRaisesRegex(InvalidEvidence,"store_not_authorized"):
            audit.read(self.db,CTX,PRIOR)
        self.ads.assert_not_called()
