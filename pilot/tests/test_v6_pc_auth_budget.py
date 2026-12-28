from unittest import TestCase
from unittest.mock import patch
import os
import psycopg
import v6_auth as auth


class PCBudget(TestCase):
    def test_connection_only_for_pinned_local_developer(self):
        base=dict(host="127.0.0.1",application_name="ruiyi-pc",connect_timeout=40,require_auth="scram-sha-256")
        for platform,flag,change,expected in [
            ("nt","1",{},40),("posix","1",{},4),("nt","0",{},4),
            ("nt","1",{"host":"192.0.2.6"},4),("nt","1",{"application_name":"ruiyi-pc-hosted"},4),
            ("nt","1",{"connect_timeout":500},4),("nt","1",{"require_auth":"password"},4)]:
            dsn=psycopg.conninfo.make_conninfo(**{**base,**change})
            with patch.dict(os.environ,{auth.DSN_ENV:dsn,"RUIYI_V6_PC_FAST":flag}),\
                 patch.object(os,"name",platform),patch.object(psycopg,"connect") as connect:
                auth._open()
                self.assertEqual(connect.call_args.kwargs["connect_timeout"],expected)
                self.assertEqual(connect.call_args.args[0],dsn)
                self.assertIn("statement_timeout=15000",connect.call_args.kwargs["options"])
                self.assertIn("lock_timeout=4000",connect.call_args.kwargs["options"])
