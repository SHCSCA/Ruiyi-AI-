"""Group recovery hints cannot establish roster access or alter evidence."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
import unittest
from unittest.mock import MagicMock, patch

from psycopg.errors import QueryCanceled

from test_v6_focus_schema import _target
import v6_focus as focus
from v6_campaigns import Options
import v6_group_outcomes as hints
from v6_store import connect, digest

SCOPE=("GOTONOVO-US",41,"112233")
DAY=date(2026,10,23)
BATCH=digest("product")
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",first=DAY,last=DAY+timedelta(days=4),
         release_id=1000000005,release_kind="focus",batches={DAY:BATCH},
         published=datetime(2020,1,1,tzinfo=timezone.utc))
AT=datetime(2026,12,18,5,1,12,tzinfo=timezone.utc)
CID,GID="4101","2801"
OPTIONS=Options(campaign_id=CID,ad_type="SP",child_asin=next(iter(focus.CHILDREN)))
HOLD=(AT,DAY,CID,GID,BATCH,"group_roster_not_exclusive")


class Outcome(unittest.TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.execute.return_value=[HOLD]
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(hints,"_scope",return_value=SCOPE))
        self.row=dict(campaign_id=CID,ad_group_id=GID,configuration_only=False,
                      metrics=dict(clicks=1,cost=Decimal("2.43")),review=dict(
                          status="verified",term_status="verified",term_dates=[],linked_dates=[]))
        self.grouped={(CID,GID):[(DAY,self.row["metrics"])]}
        self.selected={DAY:dict(targeted_children=1)}

    def show(self,opts=OPTIONS):
        hints.attach(self.db,CTX,SCOPE[2],[DAY],opts,[self.row],self.grouped,self.selected)
        return self.row.get("recovery")

    def test_only_day_safe_label_and_advisory_clock_not_a_new_credential(self):
        initial=deepcopy(self.row)
        self.grouped[CID,GID]*=2
        for reason,public in hints._PUBLIC.items():
            self.db.execute.return_value=[(*HOLD[:-1],reason)]
            self.assertEqual(self.show(),dict(checked_at="2026-12-17T21:01:12-08:00",
                                         days=[dict(day=str(DAY),status=public)]))
            self.assertEqual({k:v for k,v in self.row.items() if k!="recovery"},initial)
            self.assertEqual(self.db.execute.call_args.args[1],([DAY],[CID],[GID],[BATCH],*SCOPE,hints.WORDS))

    def test_unmatched_pending_unproven_and_current_sources(self):
        self.assertIsNone(self.show(Options(campaign_id=CID,ad_type="SP",child_asin="B000000000")))
        self.assertIsNone(self.show(Options(campaign_id="456",ad_type="SP",child_asin=OPTIONS.child_asin)))
        self.row["configuration_only"]=True
        self.assertIsNone(self.show())
        self.row["configuration_only"]=False
        self.selected[DAY]["pending"]=True
        self.assertIsNone(self.show())
        self.selected[DAY]["pending"]=False
        for value in (0,True,None):
            self.row["metrics"]["clicks"]=value
            self.assertIsNone(self.show())
        self.row["metrics"]["clicks"]=2
        self.row["review"]["term_dates"]=[str(DAY)]
        self.assertIsNone(self.show())
        self.db.execute.assert_not_called()
        self.row["review"]["term_dates"]=[]
        self.row["review"]["linked_dates"]=[str(DAY)]
        self.assertIsNone(self.show())

    def test_inconsistent_or_cancelled_optional_result_stays_private(self):
        for other in ((AT,DAY,"44",GID,BATCH,HOLD[-1]),(*HOLD[:-2],digest("stale"),HOLD[-1]),
                      (*HOLD[:-1],"untrusted"),HOLD):
            self.db.execute.return_value=[HOLD,other]
            self.assertIsNone(self.show())
        self.db.execute.side_effect=QueryCanceled("private error")
        self.assertIsNone(self.show())
        self.assertEqual(self.row["metrics"]["clicks"],1)
        self.assertNotIn("private",str(self.row))

    def test_isolated_pg_scope_and_late_replacement(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("isolated local test DB only")
        name=_target(dsn)
        with connect(dsn) as db,db.transaction(force_rollback=True):
            self.db=db
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('lx_source')").fetchone(),(name,None))
            db.execute("""CREATE SCHEMA lx_source;
                CREATE TABLE lx_source.focus_group_hold (store_id text,sid bigint,profile_id text,
                  report_day date,campaign_id text,group_id text,product_batch text,reason text);
                CREATE TABLE lx_source.receipt(store_id text,origin text,attrs jsonb)""")
            for sid,batch,group in [(41,BATCH,GID),(55,BATCH,GID),(41,digest('old'),GID),(41,BATCH,'51')]:
                db.execute("INSERT INTO lx_source.focus_group_hold VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
                           (SCOPE[0],sid,SCOPE[2],DAY,CID,group,batch,"empty_group_words"))
            self.assertEqual(self.show()["days"],[dict(day=str(DAY),status="unverified_empty")])
            db.execute("""INSERT INTO lx_source.receipt VALUES(%s,'lingxing-mcp',
               jsonb_build_object('day',%s::text,'campaign',%s::text,'group',%s::text,'kind',%s::text,'batch',%s::text))""",
               (SCOPE[0],str(DAY),CID,GID,hints.WORDS,BATCH))
            self.assertIsNone(self.show())
