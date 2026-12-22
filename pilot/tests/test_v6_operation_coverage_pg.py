"""Real PostgreSQL selection and page replay on a rollback-only local test_* database."""
from datetime import timedelta
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

import test_v6_execution_routes as logs
from test_v6_focus_schema import _target
import v6_execution_routes as routes
import v6_lingxing_read as wire
import v6_operation_coverage as calendar
from v6_metrics import InvalidEvidence, PT, bounds
from v6_store import canonical, connect


SCOPE = logs.SCOPE
CAMPAIGN = "230"
DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)


@skipUnless(os.environ.get("RUIYI_V6_INTEGRATION_DSN"), "requires local disposable test database")
class OperationCoveragePG(TestCase):
    def setUp(self):
        dsn = os.environ["RUIYI_V6_INTEGRATION_DSN"]
        name = _target(dsn)
        db = self.db = self.enterContext(connect(dsn))
        self.assertEqual(db.info.dbname, name)
        self.enterContext(db.transaction(force_rollback=True))
        self.assertEqual(db.execute("SELECT to_regnamespace('lx_source')").fetchone(), (None,))
        db.execute(Path(wire.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8"))
        db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                      VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",
                   SCOPE)
        # Bypass only the hard-coded production database name check. Scope,
        # selection, hashing, ordinal checks and the nested savepoint are real.
        for module in (calendar, routes, wire):
            self.enterContext(patch.object(module,"bound",return_value=SCOPE))
        self.enterContext(patch.object(wire,"Reader",side_effect=AssertionError("no live reader")))
        now = db.execute("SELECT clock_timestamp()").fetchone()[0]
        self.day = now.astimezone(PT).date() - 4*DAY
        self.at = bounds(self.day)[0] + timedelta(hours=12)

    def save(self, kind="bid", *, day=None, at=None, count=0, **extra):
        day = day or self.day
        at = at or self.at
        filters = {"operate_type":[kind]}
        if kind == "budget":
            filters.update(campaign_id=["811",CAMPAIGN],module_name=["TimingTactics"])
        query = wire.request(wire.LOG,SCOPE[2],day,day,**{**filters,**extra})
        del query["page"]
        pages = []
        for offset in range(0,max(1,count),100):
            no = len(pages)+1
            source = logs.source if kind=="budget" else logs.bid
            rows = [source(id=i+1,local_time=f"{day} 00:10:00",sponsored_type="sp")
                    for i in range(offset,min(offset+100,count))]
            body = dict(code=1,success=True,recordsFiltered=count,data=rows)
            raw = canonical(dict(code=1,success=True,data=body)).encode()
            records = wire.business(body,wire.LOG,SCOPE[0],SCOPE[2],day,day)
            pages.append((raw,at+(no-1)*SECOND,dict(query,page=no),records))
        return wire.store_pages(self.db,SCOPE,wire.LOG,day,day,(query,pages,count),include_capture_id=True)

    def read(self, *, access=True, first=None, last=None):
        return calendar.coverage(self.db,SCOPE,first or self.day,last or self.day,CAMPAIGN,campaign_access=access)

    def attached(self):
        ctx = dict(store_id=SCOPE[0],sid=SCOPE[1],release_id=1000000008,release_kind="focus")
        base = dict(store_id=SCOPE[0],release_id=ctx["release_id"],start_date=self.day,end_date=self.day,
                    campaign_id=CAMPAIGN,group_id="61",ad_type="SP",campaign_access=True,
                    items=[{"event_id":"preserved"}])
        return routes._attach_coverage(self.db,ctx,SCOPE[2],base)

    def test_real_rank_excludes_other_campaigns_and_extra_filters_but_keeps_verified_empty(self):
        self.save(count=1)
        latest = self.save(at=self.at+SECOND)
        self.save(at=self.at+2*SECOND,campaign_id=[CAMPAIGN])
        self.save(at=self.at+3*SECOND,module_name=["TimingTactics"])
        budget = self.save("budget",at=bounds(self.day)[1]+timedelta(hours=1))
        self.save("budget",at=self.at+DAY,campaign_id=["1230"])
        self.save("budget",at=self.at+DAY+SECOND,show_child="1")
        self.save("budget",at=self.at+DAY+2*SECOND,module_name=["WebPage"])
        self.assertEqual(self.read(first=self.day-DAY), [
            dict(day=str(self.day-DAY),budget=None,bid=None),
            dict(day=str(self.day),budget=budget["at"],bid=latest["at"])])
        self.assertEqual(self.read(access=False), [dict(day=str(self.day),budget=None,bid=latest["at"])])
        self.assertEqual(self.attached()["amount_receipts"],self.read())

    def test_damaged_latest_and_equal_times_do_not_fall_back(self):
        self.save()
        later = self.save(count=1,at=self.at+SECOND)
        self.assertEqual(self.read()[0]["bid"],later["at"])
        with self.db.transaction(force_rollback=True):
            self.db.execute("""UPDATE lx_source.ad_row SET raw_payload=raw_payload||'{"code":"FAIL"}'::jsonb
                               WHERE capture_id=%s""",(later["capture_id"],))
            with self.assertRaisesRegex(InvalidEvidence,"^invalid_operation_coverage$"):
                self.read()
        self.save(at=self.at+SECOND)
        with self.assertRaisesRegex(InvalidEvidence,"^invalid_operation_coverage$"):
            self.read()

    def test_real_multiday_page_boundary_does_not_imply_closed_capture(self):
        midnight = bounds(self.day)[1]
        self.save()
        with self.db.transaction(force_rollback=True):
            self.save(at=midnight-SECOND,count=101)
            with self.assertRaisesRegex(InvalidEvidence,"^invalid_operation_coverage$"):
                self.read()
        complete = self.save(at=midnight,count=101)
        self.assertEqual(self.read()[0]["bid"],complete["at"])

    def test_cumulative_limits_are_checked_before_replay_without_erasing_main_events(self):
        self.save("budget",count=1)
        self.save(count=1)
        n = self.db.execute("SELECT sum(octet_length(content)) FROM lx_source.receipt").fetchone()[0]
        self.assertGreater(n,0)
        for key, limit in (("_MAX_BYTES",n-1),("_MAX_ROWS",1),("_MAX_PAGES",1)):
            with self.subTest(key=key), patch.object(calendar,key,limit), \
                    patch.object(routes,"_verified",side_effect=AssertionError("must not read raw pages")):
                result = self.attached()
                self.assertEqual(result["items"],[{"event_id":"preserved"}])
                self.assertEqual(result["coverage_error"],"invalid_operation_coverage")
                self.assertNotIn("amount_receipts",result)
            self.assertEqual(self.db.execute("SELECT 1").fetchone(),(1,))
        with patch.object(calendar,"_MAX_BYTES",n):
            self.assertEqual(len(self.attached()["amount_receipts"]),1)
