"""Deployment-only opt-in. No live traffic or real merchant data."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import v6_context
import v6_deployment as deploy
import v6_merchant_pg as merchant
from v6_metrics import InvalidEvidence, PT
from v6_release import product_scope

SID = 970041
SHOP = "GOTONOVO-US"
CONF = {"RUIYI_STORAGE_BACKEND":"v6_pg", "RUIYI_V6_STORE":SHOP, "RUIYI_V6_STAGE":"preview",
        "RUIYI_V6_DEPLOYMENT":"gotonovo-us-test"}


def database(name="ruiyi", host="127.0.0.1"):
    db=MagicMock()
    db.info=SimpleNamespace(host=host,dbname=name,port=5432)
    db.execute.return_value.fetchall.return_value=[(SHOP,SID)]
    db.execute.return_value.fetchone.return_value=(SID,"USD",PT.key)
    return db


class BoundDeployment(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CONF, clear=True))

    def test_deployment_cannot_silently_route_to_local_storage_or_local_accounts(self):
        import v6_auth
        for name in ("", "  ", "sqlite"):
            with patch.dict(os.environ,RUIYI_STORAGE_BACKEND=name):
                with self.assertRaisesRegex(InvalidEvidence,"pg_backend_not_enabled"):
                    v6_context.enabled()
                self.assertTrue(v6_auth.requested())
                with self.assertRaises(v6_auth.Unavailable):
                    v6_auth.enabled()

    def test_explicit_deployment_keeps_physical_store_id(self):
        for host,socket in (("127.0.0.1",False),("/run/postgresql",True),("localhost",False)):
            db=database(host=host)
            ctx=v6_context.binding(db,SHOP.lower())
            self.assertEqual(ctx,dict(store_id=SHOP,sid=SID,stage="preview",scope_id=product_scope(SID)))
            (sql,params)=db.execute.call_args.args
            self.assertEqual(params,(socket,"gotonovo-us-test","gotonovo-us",PT.key))
            for condition in ("current_database()='ruiyi'","b.database_name=current_database()",
                              "inet_server_port()=5432","current_setting('port')='5432'",
                              "inet_server_port() IS NULL","inet_server_addr() IS NULL","inet_client_addr() IS NULL",
                              "JOIN v6.dim_stores d USING (store_id,sid)","b.stage='preview'",
                              "d.marketplace='US'","d.country_code='US'","d.currency_code='USD'",
                              "d.status=1","d.timezone=%s","lower(d.store_id)=%s",
                              "count(*) FROM v6.dim_stores)=1","count(*) FROM v6.deployment_binding)=1",
                              "stage IS DISTINCT FROM 'preview'","relkind='r'","NOT c.relrowsecurity"):
                self.assertIn(condition,sql)
            self.assertNotIn("UPDATE",sql)
            self.assertNotIn("INSERT",sql)
            self.assertNotIn("CREATE",sql)

    def test_no_wrong_store_not_even_when_case_changes(self):
        for configured,requested in ((SHOP,"different"),("Other",None),(SHOP,""),(SHOP,1),("",None)):
            db=database()
            with patch.dict(os.environ,RUIYI_V6_STORE=configured):
                with self.assertRaisesRegex(InvalidEvidence,"store_not_authorized"):
                    v6_context.binding(db,requested)
            db.execute.assert_not_called()

    def test_deployment_setting_is_exclusive_and_exact(self):
        for name,marker,lane in (("ruiyi","","preview"),("ruiyi","","verified"),
                              ("ruiyi","GOTONOVO-US-TEST","preview"),("ruiyi",deploy.DEPLOYMENT,"verified"),
                              ("ruiyi",deploy.DEPLOYMENT,"elsewhere"),("test_ruiyi",deploy.DEPLOYMENT,"preview"),
                              ("ruiyi_warehouse_test",deploy.DEPLOYMENT,"preview"),
                              ("live",deploy.DEPLOYMENT,"preview"),("live","","preview")):
            with self.subTest(db=name,marker=marker,stage=lane):
                db=database(name=name)
                with patch.dict(os.environ,RUIYI_V6_DEPLOYMENT=marker,RUIYI_V6_STAGE=lane):
                    with self.assertRaisesRegex(InvalidEvidence,"invalid_read_stage"):
                        v6_context.binding(db)
                db.execute.assert_not_called()

    def test_marker_unavailable_does_not_fall_back_to_store_only(self):
        for records in ([],[(SHOP,SID)]*2,[("elsewhere",SID)],[(SHOP,0)],[(SHOP,True)]):
            db=database()
            db.execute.return_value.fetchall.return_value=records
            with self.assertRaisesRegex(InvalidEvidence,"invalid_deployment_binding"):
                v6_context.binding(db)
            self.assertEqual(db.execute.call_count,1)
        for state in ("42501","42P01","42703","3F000"):
            db=database()
            error=RuntimeError("private schema diagnostic")
            error.sqlstate=state
            db.execute.side_effect=error
            with self.assertRaisesRegex(InvalidEvidence,"^missing_deployment_binding$"):
                v6_context.binding(db)

    def test_legacy_isolated_databases_remain_explicit(self):
        with patch.dict(os.environ,RUIYI_V6_DEPLOYMENT=""):
            for name in ("test_v6_pg","ruiyi_warehouse_test","ruiyi_v6_restore7_test"):
                db=database(name=name)
                self.assertEqual(v6_context.binding(db)["stage"],"preview")
                self.assertNotIn("deployment_binding",db.execute.call_args.args[0])
                with self.assertRaisesRegex(InvalidEvidence,"store_not_authorized"):
                    v6_context.binding(db,SHOP.lower())
            with patch.dict(os.environ,RUIYI_V6_STAGE="verified"):
                self.assertEqual(v6_context.binding(database("other"))["stage"],"verified")

    def test_authz_before_reading_merchant_files(self):
        for name,marker in (("ruiyi",""),("test_shadow",deploy.DEPLOYMENT),
                            ("ruiyi_warehouse_test",deploy.DEPLOYMENT),("other","")):
            db=database(name)
            with patch.dict(os.environ,RUIYI_V6_DEPLOYMENT=marker),patch.object(merchant,"connect") as conn, \
                    patch.object(merchant,"sys") as runtime,patch.object(merchant,"install") as install:
                conn.return_value.__enter__.return_value=db
                with self.assertRaises(InvalidEvidence):
                    merchant.main()
                runtime.stdin.buffer.read.assert_not_called()
                install.assert_not_called()
        db=database()
        db.execute.return_value.fetchall.return_value=[]
        with patch.object(merchant,"connect") as conn,patch.object(merchant,"sys") as runtime:
            conn.return_value.__enter__.return_value=db
            with self.assertRaisesRegex(InvalidEvidence,"invalid_deployment_binding"):
                merchant.main()
            runtime.stdin.buffer.read.assert_not_called()

    def test_installation_is_separate_and_singleton(self):
        self.assertIn("deployment text PRIMARY KEY CHECK (deployment='gotonovo-us-test')",deploy.BINDING_DDL)
        self.assertIn("REVOKE ALL ON v6.deployment_binding FROM PUBLIC",deploy.BINDING_DDL)
        self.assertIn("REFERENCES v6.dim_stores(store_id)",deploy.BINDING_DDL)
        self.assertIn("current_database()='ruiyi'",deploy.BINDING_INSERT)
        self.assertIn("current_setting('port')='5432'",deploy.BINDING_INSERT)
        self.assertIn("IS DISTINCT FROM 'preview'",deploy.BINDING_INSERT)
        self.assertIn("count(*) FROM v6.dim_stores)=1",deploy.BINDING_INSERT)
        self.assertNotIn("UPDATE",deploy.BINDING_INSERT)
        self.assertNotIn("DELETE",deploy.BINDING_INSERT)
