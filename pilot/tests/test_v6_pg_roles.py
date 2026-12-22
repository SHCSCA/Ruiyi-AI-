"""No Postgres connection, credentials or provider required."""
from datetime import date
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import v6_pg_roles as roles

NAMES = {k:"fixture_"+k for k in ("app","collect","audit")}
OPTIONS = dict(database="test_fixture",first_month="2026-12",last_month="2027-01")
MARK = "v6r:"+"a"*64


class Matrix(unittest.TestCase):
    def test_fixed_names_and_identifier_boundaries(self):
        for bad in ("foo\n", "quoted.column", 'x"; DROP DATABASE postgres', "表", "a"*64, "a,b"):
            with self.assertRaises(roles.Refused):
                roles.ident(bad)
            with self.assertRaises(roles.Refused):
                list(roles.grants("worker", [(bad, "SELECT", "")]))
        with self.assertRaises(roles.Refused):
            list(roles.grants("worker", [("sys_batch", "SELECT WITH GRANT OPTION", "")]))

    def test_no_sensitive_credential_or_operator_grants(self):
        acl = roles.matrix()
        for lane,entries in acl.items():
            self.assertFalse(any(t in {"sys_model_keys","legacy_account"} or "_p2026" in t
                                 for t,_,_ in entries))
            self.assertFalse(any(t=="dim_stores" and op!="SELECT" for t,op,_ in entries))
            if lane!="app":
                self.assertFalse(any(t in {"sys_accounts","sys_account_sessions"} for t,_,_ in entries))
        self.assertEqual({op for _,op,_ in acl["audit"]},{"SELECT"})
        self.assertEqual({col for t,op,col in acl["app"] if t=="sys_accounts" and op=="UPDATE"},
                         {"locked_until","failures","updated_at"})
        self.assertIn(("sys_accounts","SELECT","password_hash"), acl["app"])
        self.assertIn(("sys_account_sessions","DELETE",""), acl["app"])
        self.assertIn(("legacy_row","SELECT","business_day"), acl["app"])
        self.assertIn(("sys_capture_checkpoint","UPDATE","updated_at"),acl["app"])
        self.assertNotIn(("sys_capture_checkpoint","UPDATE","status"),acl["app"])
        self.assertEqual({t for t,op,_ in acl["collect"] if op=="DELETE"},{"sys_product_inflight"})
        for table in roles.PARTITIONED:
            self.assertIn((table,"INSERT",""),acl["collect"])
            self.assertNotIn((table,"INSERT",""),acl["app"])

    def test_invoker_function_and_explicit_months(self):
        self.assertEqual(roles.months("2026-12","2027-01"),[date(2026,12,1),date(2027,1,1)])
        for lo,hi in (("2026-01","2028-01"),("2026-11","2026-02"),("2026-13","2027-01"),
                      ("2026-01","2026-01;"),("9999-12","9999-12")):
            with self.assertRaises(roles.Refused):
                roles.months(lo,hi)
        db = MagicMock()
        missing = [(roles.PARTITIONED[0], date(2027,1,1))]
        roles._apply(db, OPTIONS["database"], NAMES, MARK, roles.matrix(), False, missing)
        sql = [c.args[0] for c in db.execute.call_args_list]
        self.assertEqual(sum(s.startswith("CREATE ROLE") for s in sql),3)
        for stmt in sql:
            if stmt.startswith("CREATE ROLE"):
                for flag in ("NOLOGIN","NOINHERIT","NOSUPERUSER","NOCREATEDB","NOCREATEROLE",
                             "NOREPLICATION","NOBYPASSRLS"):
                    self.assertIn(flag,stmt)
            self.assertFalse(any(word in stmt for word in ("GRANT ALL","GRANT CREATE","GRANT TEMP",
                "ALTER ROLE","PASSWORD","SECURITY DEFINER","DISABLE TRIGGER","WITH GRANT OPTION")))
        self.assertEqual([s for s in sql if s.startswith("GRANT EXECUTE")],
                         ['GRANT EXECUTE ON FUNCTION v6.ensure_month(text,date) TO "fixture_collect"'])
        self.assertEqual(db.execute.call_args.args[1],missing[0])

    def test_refuses_foreign_membership_or_acl(self):
        db = MagicMock()
        for rows in ([("stranger",True)], [(r,False) for r in NAMES.values()]):
            db.execute.return_value.fetchall.return_value = rows
            with self.assertRaises(roles.Refused):
                roles._roles(db,NAMES,MARK)
        db.execute.return_value.fetchall.return_value = [(None,"sys_accounts","SELECT","",False)]
        with self.assertRaises(roles.Refused):
            roles._acl(db,NAMES,roles.matrix(),False)

    def test_invalid_server_before_any_query(self):
        db = MagicMock()
        for name,server in (("production",180000),("test_qa",170000),("test_elsewhere",180000)):
            db.info = SimpleNamespace(dbname="test_qa",server_version=server)
            with self.assertRaises(roles.Refused):
                roles._guard(db,name)
        db.execute.assert_not_called()

    def test_apply_needs_explicit_confirmation_rechecks_and_remains_idempotent(self):
        db = MagicMock()
        with self.assertRaises(roles.Refused):
            roles.run(db,"apply",**OPTIONS)
        db.execute.assert_not_called()
        db.execute.return_value.fetchone.return_value = (True,)
        with patch.object(roles,"_guard",return_value=("a"*64,NAMES)), \
                patch.object(roles,"_roles",return_value=False) as present, \
                patch.object(roles,"_catalog",return_value=[]), patch.object(roles,"_acl"), \
                patch.object(roles,"_verify") as verify, patch.object(roles,"_apply") as write:
            report = roles.run(db,"plan",**OPTIONS)
            self.assertTrue(report["read_only"])
            stamp = report["plan_sha256"]
            with self.assertRaisesRegex(roles.Refused,"replan_required"):
                roles.run(db,"apply",**dict(OPTIONS,last_month="2027-02"),
                          isolated_cluster=True,plan_sha256=stamp)
            write.assert_not_called()
            present.side_effect = [False,True,True]
            roles.run(db,"apply",**OPTIONS,isolated_cluster=True,plan_sha256=stamp)
            self.assertTrue(roles.run(db,"verify",**OPTIONS)["installed"])
            self.assertEqual(verify.call_count,2)
            write.assert_called_once()
