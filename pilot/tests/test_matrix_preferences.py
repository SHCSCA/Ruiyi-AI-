"""Verify personal matrix-column settings over the actual authenticated HTTP routes."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import test_pilot_auth as auth
from asin_matrix import Matrix
from asin_matrix_routes import ENV_FILE
from matrix_preferences import DEFAULT_COLUMNS
from pilot_auth import COLUMN_PREFERENCES
from warehouse import DSN_ENV, connect, initialize

TEST_DSN = os.environ.get("RUIYI_WAREHOUSE_INTEGRATION_DSN")
API = COLUMN_PREFERENCES


class PreferenceScopeTest(unittest.TestCase):
    def setUp(self):
        self.auth = auth.AuthTest()
        self.auth.setUp()
        self.addCleanup(self.auth.doCleanups)
        self.client = self.auth.client
        self.headers = self.auth.bearer("viewer")

    def test_contract_rejects_unknown_or_duplicate_columns_and_unpublished_stores(self):
        self.assertEqual(self.client.get(API).status_code, 401)
        self.assertEqual(self.client.get("/matrix-columns.js",headers=self.headers).status_code,200)
        self.assertEqual(self.client.get(API,params={"store_id":"OTHER"},headers=self.headers).status_code,409)
        for body in (["dos","dos"],["invented"],{"user_id":"operator","columns":["dos"]}):
            self.assertEqual(self.client.put(API,headers=self.headers,json=body).status_code,422)
        self.assertEqual(self.client.put(API,headers={**self.headers,"If-Match":"garbage"},json=["dos"]).status_code,422)
        self.assertEqual(self.client.put(API,headers={**self.headers,"Origin":"https://other.example"},json=["dos"]).status_code,403)
        self.assertEqual(self.client.get(API,headers=self.headers).status_code,503)
        self.assertEqual(self.client.put(API,headers=self.headers,json=["dos"]).status_code,503)


@unittest.skipUnless(TEST_DSN,"requires isolated PostgreSQL warehouse")
class PreferencesPostgresTest(unittest.TestCase):
    def setUp(self):
        self.auth = auth.AuthTest()
        self.auth.setUp()
        self.addCleanup(self.auth.doCleanups)
        self.client = self.auth.client
        self.file = Path(os.environ[ENV_FILE])
        self.matrix = Matrix.model_validate_json(self.file.read_bytes())
        self.store = self.matrix.store_id
        os.environ[DSN_ENV] = TEST_DSN
        with connect(TEST_DSN) as db:
            initialize(db)
            db.execute("DELETE FROM public.sys_user_preferences WHERE store_id=ANY(%s)", ([self.store,"PREF-OTHER"],))
        self.viewer = self.auth.bearer("viewer")

    def get(self, headers):
        return self.client.get(API,headers=headers)

    def set_columns(self, headers, columns, version=None):
        if version is not None:
            headers = {**headers,"If-Match":version}
        return self.client.put(API,headers=headers,json=columns)

    def test_saved_columns_follow_account_and_store_and_can_hide_every_optional_column(self):
        initial = self.get(self.viewer)
        self.assertEqual((initial.status_code,initial.headers["etag"]),(200,'"0"'))
        self.assertEqual(initial.json()["data"]["columns"],list(DEFAULT_COLUMNS))
        chosen = ["vol","cvr","dos"]
        saved = self.set_columns(self.viewer,chosen,initial.headers["etag"])
        self.assertEqual((saved.status_code,saved.headers["etag"]),(200,'"1"'))
        self.assertEqual(saved.json()["data"]["columns"],chosen)
        self.assertEqual(self.set_columns(self.viewer,chosen,saved.headers["etag"]).json()["data"],saved.json()["data"])
        self.assertEqual(self.get(self.auth.bearer("viewer")).json()["data"],saved.json()["data"])
        operator = self.auth.bearer("operator")
        self.assertEqual(self.get(operator).json()["data"]["columns"],list(DEFAULT_COLUMNS))
        self.assertEqual(self.set_columns(operator,[]).json()["data"]["columns"],[])
        self.assertEqual(self.get(self.viewer).json()["data"]["columns"],chosen)
        other = self.matrix.model_copy(update={"store_id":"PREF-OTHER"})
        self.file.write_text(other.model_dump_json(),encoding="utf-8")
        self.assertEqual(self.get(self.viewer).json()["data"]["columns"],list(DEFAULT_COLUMNS))
        self.assertEqual(self.set_columns(self.viewer,["profit"]).json()["data"]["store_id"],other.store_id)
        self.file.write_text(self.matrix.model_dump_json(),encoding="utf-8")
        self.assertEqual(self.get(self.viewer).json()["data"]["columns"],chosen)
        with closing(connect(TEST_DSN)) as db:
            rows = db.execute("""SELECT user_id,store_id,pref_value FROM public.sys_user_preferences
                                 WHERE store_id=ANY(%s) ORDER BY store_id,user_id""", ([self.store,other.store_id],)).fetchall()
        self.assertEqual(set((user,store,tuple(columns)) for user,store,columns in rows),
                         {("viewer",self.store,tuple(chosen)),("operator",self.store,()),("viewer",other.store_id,("profit",))})

    def test_competing_saves_with_same_version_return_current_server_choice(self):
        with ThreadPoolExecutor(max_workers=2) as worker:
            jobs = [worker.submit(self.set_columns,self.viewer,[column],'"0"') for column in ("cpc","cvr")]
            result = sorted((job.result() for job in jobs),key=lambda reply: reply.status_code)
        first, conflict = result
        self.assertEqual((first.status_code,conflict.status_code),(200,412))
        self.assertEqual(conflict.headers["etag"],first.headers["etag"])
        self.assertEqual(conflict.json()["data"],first.json()["data"])
        self.assertEqual(self.get(self.viewer).json()["data"],first.json()["data"])
