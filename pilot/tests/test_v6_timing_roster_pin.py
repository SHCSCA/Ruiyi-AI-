"""Rollback-only PG proof that observation day selection is release-pinned."""
from datetime import date,datetime,timedelta
import os
from unittest import TestCase
from unittest.mock import patch

from test_v6_focus_schema import _target
import v6_focus as focus
import v6_timing_roster as roster
from v6_metrics import PT
from v6_release import manifest_hash
from v6_store import canonical,connect,digest


STORE,SID,PROFILE="GOTONOVO-US",42,"733"
SCOPE=focus.data_scope(SID)
VERSION=focus.MIN_RELEASE+60
OLD,DAY=date(2026,12,21),date(2026,12,22)
CUT=datetime(2026,12,22,1,22,tzinfo=PT)
SECOND=timedelta(seconds=1)
BATCHES={d:digest(str(d)) for d in (OLD,DAY)}
SCHEMA="""
    CREATE SCHEMA lx_source;
    CREATE SCHEMA v6;
    CREATE TABLE lx_source.ad_capture (
        store_id text,sid bigint,profile_id text,capture_id text,tool_id text,
        first_day date,last_day date,first_seen timestamptz,last_seen timestamptz,
        reviewed_at timestamptz,filters jsonb,status text,expected int);
    CREATE TABLE lx_source.timing_run (
        store_id text,sid bigint,profile_id text,run_id text,report_day date,phase text,
        error_code text,started_at timestamptz,received_at timestamptz,finished_at timestamptz);
    CREATE TABLE lx_source.timing_member (store_id text,run_id text,capture_id text,ordinal int);
    CREATE TABLE v6.focus_manifest (
        store_id text,sid bigint,scope_id text,release_id bigint,last_day date,published_at timestamptz);
"""
SUPPLEMENT="""
    CREATE TABLE lx_source.mcp_timing_supplement (
        store_id text,sid bigint,profile_id text,capture_id text,
        report_day date,release_id bigint,verified_at timestamptz);
"""


class TimingRosterPin(TestCase):
    def setUp(self):
        dsn=os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an isolated local test_* PostgreSQL database")
        name=_target(dsn)
        self.db=self.enterContext(connect(dsn))
        self.enterContext(self.db.transaction(force_rollback=True))
        self.assertEqual(self.db.execute("""SELECT current_database(),to_regnamespace('lx_source'),
                                             to_regnamespace('v6')""").fetchone(),(name,None,None))
        self.db.execute(SCHEMA)
        self.enterContext(patch.object(roster,"DATABASE",name))
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(roster,"bound",return_value=(STORE,SID,PROFILE)))
        self.confirm=self.enterContext(patch.object(roster,"confirmed",return_value={}))
        self.ctx=dict(store_id=STORE,sid=SID,scope_id=SCOPE,first=OLD,last=DAY,stage="preview",
                      release_kind="focus",release_id=VERSION,published=CUT,batches=BATCHES,
                      manifest_sha256=manifest_hash("preview",STORE,SCOPE,BATCHES))
        self.hour("prior",day=OLD,at=CUT-timedelta(days=1))

    def capture(self,key,day,first,last,reviewed,*,store=STORE,sid=SID,profile=PROFILE,
                partial=False,empty=False):
        filters=dict(ads_strategy=["TimingTactics"])
        if partial:
            filters["campaign_id"]=["123"]
        self.db.execute("""INSERT INTO lx_source.ad_capture VALUES
            (%s,%s,%s,%s,'ad_campaign_report',%s,%s,%s,%s,%s,%s::jsonb,%s,%s)""",
            (store,sid,profile,key,day,day,first,last,reviewed,canonical(filters),
             "empty" if empty else "checked",0 if empty else 1))

    def hour(self,key,*,day=DAY,at=CUT,phase="hour",last=None,reviewed=None,finished=None,
             ordinal=1,error=None,**fields):
        end=last or at-5*SECOND
        self.capture(key,day,at-9*SECOND,end,reviewed or end+SECOND,**fields)
        store=fields.get("store",STORE)
        self.db.execute("INSERT INTO lx_source.timing_run VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (store,fields.get("sid",SID),fields.get("profile",PROFILE),key,day,phase,error,
             at-10*SECOND,end+2*SECOND,finished or at))
        self.db.execute("INSERT INTO lx_source.timing_member VALUES (%s,%s,%s,%s)",(store,key,key,ordinal))

    def supplement(self,*,base=VERSION-1,scope=SCOPE,stamp=CUT-10*SECOND,
                   verified=CUT,first=CUT-7*SECOND,empty=False):
        self.db.execute(SUPPLEMENT)
        self.capture("extra",DAY,first,max(first,CUT-4*SECOND),max(first,CUT-2*SECOND),empty=empty)
        self.db.execute("INSERT INTO v6.focus_manifest VALUES (%s,%s,%s,%s,%s,%s)",
                        (STORE,SID,scope,base,DAY,stamp))
        self.db.execute("INSERT INTO lx_source.mcp_timing_supplement VALUES (%s,%s,%s,%s,%s,%s,%s)",
                        (STORE,SID,PROFILE,"extra",DAY,base,verified))

    def assert_pinned(self,expected,**changes):
        self.confirm.reset_mock()
        response=roster.read(self.db,dict(self.ctx,**changes))
        self.confirm.assert_called_once()
        self.assertEqual(self.confirm.call_args.args[-1],expected)
        # A newer complete empty binding must not cause a second lookup for older observations.
        self.assertEqual((response["templates"],response["status"]),([],"unavailable"))

    def test_hourly_page_and_run_end_must_precede_publication(self):
        self.assert_pinned(OLD)
        self.hour("late-page",last=CUT+SECOND,finished=CUT+5*SECOND)
        self.hour("late-review",reviewed=CUT+SECOND,finished=CUT+2*SECOND)
        self.hour("late-finish",finished=CUT+SECOND,phase="refresh")
        self.assert_pinned(OLD)
        self.assert_pinned(DAY,published=CUT+SECOND,release_id=VERSION+1)
        self.assert_pinned(OLD)

    def test_supplement_verification_cannot_change_an_older_view(self):
        self.supplement(verified=CUT+SECOND)
        self.assert_pinned(OLD)
        self.assert_pinned(DAY,published=CUT+SECOND,release_id=VERSION+1)
        self.assert_pinned(OLD)

    def test_hourly_wrong_pacific_day_and_review_after_finish_do_not_shadow(self):
        self.hour("different-day",at=CUT-timedelta(days=1))
        self.hour("cross-midnight",at=CUT.replace(hour=0,minute=0,second=6))
        self.hour("late-validation",at=CUT-2*SECOND,reviewed=CUT-SECOND)
        self.assert_pinned(OLD)

    def test_supplement_cannot_double_as_an_hourly_member(self):
        self.supplement()
        self.db.execute("INSERT INTO lx_source.timing_member VALUES (%s,'other','extra',2)",(STORE,))
        self.assert_pinned(OLD)

    def test_next_day_verification_is_not_a_valid_prior_day_snapshot(self):
        tomorrow=DAY+timedelta(days=1)
        batches={**BATCHES,tomorrow:digest(str(tomorrow))}
        self.supplement(verified=CUT+timedelta(days=1)-SECOND)
        self.assert_pinned(OLD,last=tomorrow,published=CUT+timedelta(days=1),batches=batches,
                           manifest_sha256=manifest_hash("preview",STORE,SCOPE,batches))

    def test_same_version_is_not_authorized_even_at_the_same_timestamp(self):
        self.supplement(base=VERSION,first=CUT,stamp=CUT,verified=CUT)
        self.assert_pinned(OLD)
        self.assert_pinned(DAY,published=CUT+SECOND,release_id=VERSION+1)

    def test_unbound_wrong_scope_or_invalid_source_not_used_to_rank_dates(self):
        for key,fields in (("shop",dict(store="other-US")),("profile",dict(profile="55")),
                           ("sid",dict(sid=43)),("phase",dict(phase="close")),
                           ("role",dict(ordinal=2)),("error",dict(error="unavailable")),
                           ("filter",dict(partial=True))):
            self.hour(key,**fields)
        self.capture("unlinked",DAY,CUT-3*SECOND,CUT-2*SECOND,CUT-SECOND)
        self.supplement(scope=digest("unrelated manifest"))
        self.assert_pinned(OLD)
        self.db.execute("UPDATE v6.focus_manifest SET scope_id=%s,published_at=%s",(SCOPE,CUT))
        self.assert_pinned(OLD)

    def test_latest_complete_empty_source_does_not_revive_previous_templates(self):
        for label in ("hour","supplement"):
            with self.subTest(label=label),self.db.transaction(force_rollback=True):
                if label=="hour":
                    self.hour("empty",empty=True)
                else:
                    self.supplement(empty=True)
                self.assert_pinned(DAY)
                self.assert_pinned(OLD,published=CUT-SECOND)
