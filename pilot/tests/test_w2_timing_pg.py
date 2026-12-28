"""PG 18 only. Candidate discovery and actual OpenAPI receipt replay share one snapshot."""
from datetime import timedelta
import os
from unittest import TestCase
from unittest.mock import patch

from test_v6_focus_schema import _target
import test_v6_native_operations as fixture
import v6_timing_strategy as strategy
from v6_metrics import PT
from v6_store import connect, ingest, install


class TimingEvidencePostgres(TestCase):
    def test_real_projection_and_scope_exclude_manual_or_later_activity(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("isolated test_* PostgreSQL required")
        name = _target(dsn)
        cid, scope, day = fixture.CAMPAIGN, fixture.SCOPE, fixture.DAY
        with connect(dsn) as db, db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(),(name,None))
            install(db,*scope[:2])
            records = [fixture.operation(),fixture.operation(operate_time=f"{day} 14:05:00",function_name="WebPage")]
            batch = ingest(db,*scope[:2],[fixture.page("campaigns",records)])
            self.assertEqual(batch["state"],"captured")
            self.assertEqual(fixture.facts.project(db,batch["batch"])["status"],"projected")
            stamp=max(fixture.STAMP,db.execute("SELECT clock_timestamp()").fetchone()[0])
            ctx=dict(fixture.CTX,published=stamp,last=stamp.astimezone(PT).date(),batches={day:"witnessed"})
            before=dict(ctx,published=fixture.STAMP-timedelta(seconds=1))
            self.assertEqual(strategy._candidate_days(db,before,scope,cid,day),[])
            self.assertEqual(strategy._candidate_days(db,ctx,scope,"123456",day),[])
            self.assertEqual(strategy._candidate_days(db,ctx,scope,cid,day),[day])
            self.assertEqual(strategy._candidate_days(db,ctx,scope,cid,day-timedelta(days=1)),[])
            params=(*scope,cid,ctx["first"],day,stamp)
            plan=db.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "+strategy._CANDIDATES,params).fetchone()[0]
            self.assertEqual(plan[0]["Plan"]["Actual Rows"],1)
            with patch.object(fixture.focus,"independent",return_value=True), \
                    patch.object(fixture.native,"bound",return_value=scope), \
                    patch.object(strategy.directory,"_active",return_value={cid:{day}}) as proof:
                history=strategy._history(db,ctx,scope,cid,["parent"],day)
                self.assertEqual([x["day"] for x in history],[day])
                self.assertEqual(history[0]["events"],[
                    dict(at=f"{day}T13:02:01-08:00",before="12.00",after="18.00")])
                proof.return_value={}
                self.assertEqual(strategy._history(db,ctx,scope,cid,["parent"],day),[])
