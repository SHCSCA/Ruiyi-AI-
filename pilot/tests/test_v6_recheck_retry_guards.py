"""One time budget, day-grained commits and explicit failure reporting."""
from contextlib import nullcontext,redirect_stdout
from datetime import datetime,timedelta
from io import StringIO
from unittest import TestCase
from unittest.mock import Mock, patch
import json
import v6_focus_recheck as r
from v6_metrics import InvalidEvidence,PT

START=datetime(2026,12,21,18,35,tzinfo=PT)
DAY=START.date()
SCOPE=('GOTONOVO-US',42,'761')


class Guards(TestCase):
    def setUp(self):
        self.reader=Mock()
        self.clock=Mock()
        self.clock._clock.return_value=START
        self.db=Mock(closed=False)
        self.enterContext(patch.object(r.cap,'snapshot',side_effect=lambda db:nullcontext()))
        self.enterContext(patch.object(r,'_guard',side_effect=lambda db,key:nullcontext()))
        self.enterContext(patch.object(r.job,'bound',return_value=SCOPE))
        self.enterContext(patch.object(r.api,'decode'))
        self.completed=set()
        self.errors={}
        self.version=1
        self.enterContext(patch.object(r,'_plan',side_effect=self.plan))
        self.enterContext(patch.object(r,'_commit',side_effect=self.commit))
        self.reader.read.side_effect=self.read

    def plan(self,*_):
        return ({},dict(release_id=self.version,published=START),
                r.due(DAY,DAY-timedelta(days=365),self.completed),str(self.version))

    def read(self,sid,day,children,guard):
        self.assertEqual((sid,children),(SCOPE[1],sorted(r.focus.CHILDREN)))
        if (DAY-day).days in self.errors:raise self.errors[(DAY-day).days]
        return {},b'fixture'

    def commit(self,db,scope,today,interval,window,plan,selected,observed,started):
        self.assertEqual(self.plan(),plan)
        self.assertEqual(len(observed),1)
        self.assertEqual(selected.keys(),observed.keys())
        self.completed.update(selected.items())
        self.version+=1
        return dict(release_id=self.version,days=[dict(day=str(d)) for d in selected])

    def go(self):
        return r._scheduled(self.db,SCOPE,DAY,self.clock,self.reader,self.plan())

    def test_bad_day_isolated_with_single_shared_budget(self):
        self.errors[14]=InvalidEvidence('focus_ratio_mismatch')
        result=self.go()
        self.assertEqual(result['status'],'partial')
        self.assertEqual(result['pending'],['2026-12-07'])
        self.assertEqual(result['rows'],15*28)
        self.assertEqual(self.clock.ready.call_count,16)
        self.errors.clear()
        self.reader.reset_mock()
        self.assertEqual(self.go()['rows'],28)
        self.assertEqual(self.reader.read.call_count,1)
        self.assertEqual(self.reader.read.call_args.args[1],DAY-timedelta(days=14))

    def test_auth_quota_conflict_and_clock_abort_without_undoing_commits(self):
        for reason in ('openapi_rate_limited','invalid_focus_scope','focus_input_changed',
                       'primary_temporarily_unavailable','openapi_grant_rejected','focus_hour_changed'):
            with self.subTest(reason=reason):
                self.completed.clear()
                self.reader.reset_mock()
                self.errors[8]=InvalidEvidence(reason)
                result=self.go()
                self.assertEqual((self.reader.read.call_count,result['rows'],len(result['pending'])),(8,7*28,9))
                self.errors.clear()
                result=self.go()
                self.assertEqual((self.reader.read.call_count,result['rows'],result['pending']),(17,9*28,[]))

    def test_unexpected_error_is_redacted_and_stops(self):
        self.errors[1]=RuntimeError('private text')
        result=self.go()
        self.assertNotIn('private',str(result))
        self.assertEqual(result['failures'][0]['reason'],'verification_failed')
        self.assertEqual(result['rows'],0)
        self.assertEqual(self.reader.read.call_count,1)

    def test_partial_run_is_not_service_success(self):
        self.errors[14]=InvalidEvidence("missing_recheck_measure")
        out=StringIO()
        with patch.object(r.job,"host_connection",return_value=nullcontext(self.db)), \
             patch.object(r,"run",return_value=self.go()),redirect_stdout(out):
            self.assertNotEqual(r.main(["--due"]),0)
        self.assertEqual(json.loads(out.getvalue())["pending"],["2026-12-07"])
