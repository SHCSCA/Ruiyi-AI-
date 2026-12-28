"""Only synthetic principals and a stubbed local socket; never call Lingxing."""
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pilot_auth
import v6_focus as focus
import v6_manual_supplement as api
import v6_template_once as once
from v6_metrics import InvalidEvidence
from v6_store import canonical
from test_v6_mcp_supplement import GAP, DAY

PATH = "/api/v2/ads/timing-supplement"
PARAMS = dict(store_id=GAP.scope[0], release_id=GAP.release)
ADMIN = pilot_auth.Principal("fixture-admin", "admin", "a"*48)
OK = dict(status="observed",day=str(DAY),base_release_id=GAP.release,matched_campaigns=1,pages=2)


class AdminTrigger(TestCase):
    def setUp(self):
        self.user = ADMIN
        self.enterContext(patch.dict("os.environ", {api.ENV:api.DEPLOYMENT,"RUIYI_STORAGE_BACKEND":"v6_pg"}))
        self.enterContext(patch.multiple(focus,active=lambda:True,independent=lambda:True))
        app = FastAPI()
        app.state.pc_on_pg_host = True
        app.add_middleware(focus.BusinessScope)
        @app.middleware("http")
        async def account(request, call_next):
            request.state.principal = self.user
            return await call_next(request)

        app.include_router(api.router)
        self.client = self.enterContext(TestClient(app, headers={"origin":"http://testserver"}))
        db = SimpleNamespace(info=SimpleNamespace(dbname=api.DATABASE,user=api.LOGIN))
        self.enterContext(patch.object(api,"connect",return_value=nullcontext(db)))
        self.enterContext(patch.object(api,"snapshot",return_value=nullcontext()))
        self.current = self.enterContext(patch.object(api,"current",return_value=dict(
            release_kind="focus",last=DAY,release_id=GAP.release)))
        self.dispatch = self.enterContext(patch.object(api,"_dispatch",return_value=dict(OK, private="hidden")))

    def test_admin_only_and_no_user_directed_provider_requests(self):
        for role in ("operator","viewer"):
            self.user = pilot_auth.Principal(ADMIN.username,role,ADMIN.session_id)
            self.assertFalse(pilot_auth.permitted("POST",PATH,role))
            self.assertEqual(self.client.post(PATH,params=PARAMS).status_code,403)
        self.user = ADMIN
        self.assertTrue(pilot_auth.permitted("POST",PATH,"admin"))
        self.assertEqual(self.client.post(PATH,params=PARAMS,headers={"origin":"https://foreign.invalid"}).status_code,403)
        self.assertEqual(self.client.post(PATH,params=PARAMS,json={"tool":"invalid"}).status_code,422)
        self.assertEqual(self.client.post(PATH,params=dict(PARAMS,day=str(DAY))).status_code,403)
        self.assertEqual(self.client.post(PATH,params=[*PARAMS.items(),("release_id",GAP.release)]).status_code,403)
        self.current.return_value["release_id"] += 1
        self.assertEqual(self.client.post(PATH,params=PARAMS).status_code,409)
        self.dispatch.assert_not_called()

    def test_one_scoped_request_no_credentials_in_response_no_retry(self):
        res = self.client.post(PATH,params=PARAMS)
        self.assertEqual(res.json(),dict(status="observed",day=str(DAY),release_id=GAP.release,
                                         matched_campaigns=1,pages=2))
        self.dispatch.assert_called_once()
        payload, = self.dispatch.call_args.args
        self.assertEqual(set(payload),{"username","session","release_id","day"})
        self.assertNotIn(ADMIN.session_id,canonical(payload))
        for status, code in (("busy",409), ("limited",429), ("denied",403), ("unknown",503)):
            self.dispatch.reset_mock()
            self.dispatch.return_value = dict(status=status)
            self.assertEqual(self.client.post(PATH,params=PARAMS).status_code,code)
            self.dispatch.assert_called_once()
        self.dispatch.side_effect = TimeoutError("do-not-display")
        res = self.client.post(PATH,params=PARAMS)
        self.assertEqual(res.status_code,503)
        self.assertNotIn("do-not-display",res.text)


class OneShot(TestCase):
    def setUp(self):
        self.db = MagicMock(autocommit=True,closed=False)
        self.db.execute.return_value.fetchone.return_value = (True,)
        self.plan = self.enterContext(patch.object(once.worker,"plan",return_value=GAP))
        self.collect = self.enterContext(patch.object(once.worker,"collect",return_value=OK))
        self.request = dict(username=ADMIN.username,session="a"*64,day=str(DAY),release_id=GAP.release)

    def test_denies_revocation_or_publisher_change_and_releases_lock(self):
        self.db.execute.return_value.fetchone.return_value = (False,)
        with self.assertRaisesRegex(InvalidEvidence,"admin_required"):
            once.run(self.db,self.request)
        self.plan.assert_not_called()
        self.db.execute.return_value.fetchone.side_effect = [(True,), (False,)]
        self.assertEqual(once.run(self.db,self.request),{"status":"busy"})
        self.db.execute.return_value.fetchone.side_effect = [(True,), (True,), (True,)]
        with self.assertRaisesRegex(InvalidEvidence,"version_changed"):
            once.run(self.db,dict(self.request,release_id=GAP.release+1))
        self.assertIn("advisory_unlock",self.db.execute.call_args.args[0])
        self.collect.assert_not_called()

    def test_no_gap_no_call_and_only_one_attempt_on_429(self):
        self.plan.return_value = None
        self.assertEqual(once.run(self.db,self.request)["status"],"no_verified_gap")
        self.collect.assert_not_called()
        self.plan.return_value = GAP
        self.collect.side_effect = InvalidEvidence("mcp_rate_limited")
        with patch.object(focus,"require_private_roster"), patch.object(focus,"enable"), \
                patch.object(once.worker.host,"host_connection",return_value=nullcontext(self.db)):
            self.assertEqual(once.handle(BytesIO((canonical(self.request)+"\n").encode())),{"status":"limited"})
        self.collect.assert_called_once()
        self.assertIn("advisory_unlock",self.db.execute.call_args.args[0])
