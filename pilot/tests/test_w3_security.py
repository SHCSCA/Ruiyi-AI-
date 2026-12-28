"""HTTP integration on a private PG 18 fixture. Never install into the pilot or run real writes."""
from contextlib import nullcontext
from datetime import date, datetime, timezone
import os
from pathlib import Path
import re
import secrets
import tempfile
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import pilot_auth
import v6_focus as focus
import w3_identity as accounts
import w3_install as bootstrap
import w3_policy as policy

ORIGIN = "https://testserver"
HERE = Path(__file__).resolve().parents[1]
AUTH, AUDIT = policy.AUTH, policy.AUDIT
RELEASE = 1_000_000_123
DAY = date(2026,12,12)
CTX = dict(store_id=accounts.STORE,scope_id="test-pilot",release_id=RELEASE,first=DAY,last=DAY,
           closed_through=DAY,stage="preview",release_kind="focus",published=datetime.now(timezone.utc))
FIXTURE = """
CREATE ROLE ruiyi_pc_app LOGIN;
CREATE ROLE ruiyi_web_reader LOGIN NOINHERIT;
CREATE SCHEMA v6;
CREATE TABLE v6.sys_accounts(username TEXT PRIMARY KEY,role TEXT,salt bytea,password_hash bytea,
                            active boolean DEFAULT true,updated_at timestamptz DEFAULT now());
CREATE TABLE v6.sys_account_sessions(session_id text PRIMARY KEY,username text,expires_epoch bigint);
CREATE TABLE v6.dim_stores(store_id text PRIMARY KEY,sid bigint,status int,marketplace text,
                            country_code text,currency_code text,timezone text);
INSERT INTO v6.dim_stores VALUES('GOTONOVO-US',42,1,'US','US','USD','America/Los_Angeles');
CREATE TABLE v6.dim_asin_profiles(store_id text,child_asin text,variant_role text,target_acos numeric,
    return_reserve_rate numeric,rank_keywords text[],revision bigint,PRIMARY KEY(store_id,child_asin));
CREATE TABLE v6.sys_business_rules(store_id text,marketplace_id text,settings jsonb,revision bigint,
    updated_by text,updated_at timestamptz,PRIMARY KEY(store_id,marketplace_id));
CREATE TABLE v6.sys_profile_history(store_id text,kind text,object_id text,revision bigint,
    values_json jsonb,updated_by text,updated_at timestamptz,source_batch text);
CREATE TABLE v6.dim_parent_categories(store_id text,parent_asin text,category text,revision int,
    PRIMARY KEY(store_id,parent_asin));
GRANT USAGE ON SCHEMA v6 TO ruiyi_pc_app;
GRANT SELECT ON v6.sys_accounts,v6.dim_stores,v6.dim_parent_categories TO ruiyi_pc_app;
GRANT SELECT,INSERT,UPDATE ON v6.sys_business_rules TO ruiyi_pc_app;
GRANT INSERT ON v6.sys_profile_history TO ruiyi_pc_app;
"""


def install_directory(db):
    for name in ("w5_schema.sql","w5_session.sql","w6_rbac.sql","w6_rbac_users.sql","w6_rbac_roles.sql"):
        db.execute((HERE/name).read_text("utf8"))
    # The gateway needs a real versioned membership directory, not sales or supplier rows.
    db.execute("""INSERT INTO w5.publish_manifest
        (store_id,sid,marketplace,release_id,source_release_id,scope_id,scope_version,
         manifest_sha256,product_digest,ad_cutoff,first_day,last_day,closed_through,
         published_at,head,data_version)
        VALUES (%s,42,'US',1500000001,%s,%s,1,repeat('a',64),repeat('b',64),
                now(),%s,%s,%s,now(),true,1)""",(accounts.STORE,RELEASE,focus.data_scope(42),DAY,DAY,DAY))
    db.execute("INSERT INTO w5.preference_version(store_id) VALUES (%s)",(accounts.STORE,))
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO w5.sys_scope_rule
            (store_id,sid,marketplace,parent_asin,child_asin) VALUES (%s,42,'US',%s,%s)""",
            [(accounts.STORE,p,c) for p in focus.PARENTS for c in focus.members(p)])


def gateway():
    # Exercise the actual HTTP middleware and routers in this dedicated W3 cluster.
    # The deployment ASGI entry point accepts only the bound service or W6 restoration.
    import w3_app
    app=FastAPI(openapi_url=None,docs_url=None,redoc_url=None)
    app.middleware("http")(pilot_auth.authentication)
    app.add_middleware(focus.BusinessScope)
    w3_app.mount(app)
    app.include_router(pilot_auth.router)
    app.state.pc_session_scope="hosted"
    return app


class Security(TestCase):
    @classmethod
    def setUpClass(cls):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN","")
        config = conninfo_to_dict(dsn)
        if config.get("dbname")!="test_w3_security" or not config.get("host","").startswith("/dev/shm/w3-pg-"):
            from unittest import SkipTest
            raise SkipTest("requires the dedicated test_w3_security socket-only fixture")
        host=config["host"]
        if (not re.fullmatch(r"/dev/shm/w3-pg-[\w-]+(?:/socket)?",host)
                or Path(host).resolve(strict=True)!=Path(host)
                or any(config.get(k) for k in ("hostaddr","service"))
                or any(os.getenv(k) for k in ("PGHOSTADDR","PGSERVICE"))):
            raise RuntimeError("unsafe W3 connection")
        cls.owner = psycopg.connect(dsn,autocommit=True)
        cls.addClassCleanup(cls.owner.close)
        cls.keys = {n:secrets.token_urlsafe(24) for n in bootstrap.ROLES}
        db = cls.owner
        identity=db.execute("""SELECT current_database(),current_setting('server_version_num')::int/10000,
            current_setting('port') NOT IN ('5432','55471'),inet_server_addr() IS NULL,
            current_setting('listen_addresses')=''""").fetchone()
        if identity!=("test_w3_security",18,True,True,True):
            raise RuntimeError("W3 requires a private PG18 cluster")
        with db.transaction():
            db.execute(FIXTURE)
            db.execute(bootstrap.SCHEMA.read_text("utf8"))
            db.execute(bootstrap.seed_sql(cls.keys))
            db.execute(bootstrap.VERIFY)
            install_directory(db)
        temp = cls.enterClassContext(tempfile.TemporaryDirectory())
        signer,model = Path(temp)/"sign",Path(temp)/"encryption"
        signer.write_text(secrets.token_hex(32),encoding="ascii")
        model.write_bytes(secrets.token_bytes(32))
        model.chmod(0o600)
        cls.enterClassContext(patch.dict(os.environ,dict(
            RUIYI_STORAGE_BACKEND="v6_pg",RUIYI_V6_DSN=make_conninfo(dsn,user="ruiyi_pc_app"),
            RUIYI_W5_ACTIVE="1",RUIYI_W5_DSN=make_conninfo(dsn,user="ruiyi_web_reader"),
            RUIYI_PILOT_AUTH_KEY_FILE=str(signer),RUIYI_W3_MODEL_KEY_FILE=str(model),
            RUIYI_V6_STAGE="preview",RUIYI_V6_STORE=accounts.STORE,RUIYI_V6_DEPLOYMENT="gotonovo-us-test")))
        focus.enable(independent=True)
        import w5_runtime
        cls.addClassCleanup(w5_runtime.close)
        cls.app = gateway()

    def setUp(self):
        self.client = self.enterContext(TestClient(self.app,base_url=ORIGIN,follow_redirects=False))
        self.headers = {"origin":ORIGIN}

    def signin(self,name="admin",password=None):
        r = self.client.post(AUTH+"login",json={"username":name,"password":password or self.keys[name]},
                             headers={"origin":ORIGIN})
        self.assertEqual(r.status_code,200)
        self.assertIn("HttpOnly",r.headers["set-cookie"])
        self.assertIn("Secure",r.headers["set-cookie"])
        self.assertIn("SameSite=strict",r.headers["set-cookie"])
        self.assertTrue(self.client.cookies.get("ruiyi_w3_hosted").count(".")==2)
        data = r.json()
        self.headers["X-CSRF-Token"] = data["csrf_token"]
        self.assertEqual(self.client.get(AUTH+"me").json(),data)
        return data

    def test_admins_permissions_and_argon(self):
        for name in ("admin","shc"):
            data = self.signin(name)
            self.assertEqual(set(data["permissions"]),accounts.PERMISSIONS)
            self.assertEqual(len(data["permissions"]),14)
            self.assertEqual(data["menus"],["/workbench-next","/admin/audit","/admin/rbac"])
            self.assertEqual(self.client.get("/admin/audit").status_code,200)
            self.assertEqual(self.client.get("/admin/rbac").status_code,200)
            roles=self.client.get(policy.RBAC+"roles")
            self.assertEqual(roles.status_code,200)
            self.assertEqual({p["code"] for p in roles.json()["permissions"]},accounts.PERMISSIONS)
            row = self.owner.execute("SELECT verifier FROM w3.sys_user WHERE username=%s",(name,)).fetchone()
            self.assertTrue(row[0].startswith("$argon2id$"))

    def test_acl_all_methods_and_legacy(self):
        for name in ("viewer","operator"):
            data = self.signin(name)
            self.assertEqual(data["menus"],["/workbench-next"])
            self.assertFalse(set(data["permissions"]) & {"profile:write","category:write","audit:supplement"})
            for (method,path),perm in policy.ROUTES.items():
                if path.startswith((AUDIT,policy.RBAC)):
                    r = self.client.request(method,path,headers=self.headers)
                    self.assertEqual((r.status_code,r.json()["permission"]),(403,perm),path)
            for path in ("/workbench","/admin/audit","/admin/rbac","/api/v1/stores","/api/v2/sync",
                         "/api/v2/admin/audit/future"):
                r = self.client.get(path)
                self.assertEqual(r.status_code,403,path)
                self.assertNotIn("RuiyiFocus",r.text)
            self.assertEqual(self.client.get("/workbench-next").status_code,200)
            self.assertEqual(self.client.patch("/api/v1/ads/parent-categories",headers=self.headers,
                                               json={}).status_code,403)
        self.assertTrue(self.owner.execute("SELECT count(*) FROM w3.auth_audit WHERE outcome=403").fetchone()[0]>10)

    def test_auth_cookie_origin_and_logout(self):
        self.assertEqual(self.client.get(AUTH+"me").status_code,401)
        self.assertEqual(self.client.get("/workbench").status_code,303)
        self.assertEqual(self.client.post(AUTH+"login",json={}).status_code,403)
        self.assertEqual(self.client.post(AUTH+"login",headers=self.headers,
                                          json={"username":"admin","password":secrets.token_hex()}).status_code,401)
        self.signin()
        original = self.client.cookies.get("ruiyi_w3_hosted")
        self.assertEqual(self.client.post(AUTH+"logout",headers={"origin":ORIGIN}).status_code,403)
        self.assertEqual(self.client.post(AUTH+"logout",headers={**self.headers,"origin":"https://other.test"}).status_code,403)
        self.assertEqual(self.client.post(AUTH+"logout",headers=self.headers).status_code,200)
        self.client.cookies.clear()
        self.client.cookies.set("ruiyi_w3_hosted",original)
        self.assertEqual(self.client.get(AUTH+"me").status_code,401)

    def test_change_password_rejects_old_revokes_all(self):
        self.signin("viewer")
        first = self.client.cookies.get("ruiyi_w3_hosted")
        self.signin("viewer")
        before,new = self.keys["viewer"],secrets.token_urlsafe(25)
        def change(old,after):
            return self.client.put(AUTH+"password",headers=self.headers,
                                   json={"current_password":old,"new_password":after})
        self.assertEqual(change("wrong",new).status_code,403)
        self.assertEqual(change(before,"short").status_code,422)
        self.assertEqual(change(before,new).status_code,200)
        self.keys["viewer"]=new
        self.client.cookies.clear()
        self.client.cookies.set("ruiyi_w3_hosted",first)
        self.assertEqual(self.client.get(AUTH+"me").status_code,401)
        # Remove the manually replayed, domainless cookie before the server
        # issues its new host-scoped cookie under the same name.
        self.client.cookies.clear()
        self.assertEqual(self.client.post(AUTH+"login",headers={"origin":ORIGIN},
            json={"username":"viewer","password":before}).status_code,401)
        self.assertGreater(self.signin("viewer")["auth_version"],1)

    def test_build_assets_and_login(self):
        import w3_web
        r = self.client.get("/login")
        self.assertEqual(r.status_code,200)
        self.assertIn("no-store",r.headers["cache-control"])
        html, assets = w3_web.bundle()
        self.assertEqual(html,r.text)
        self.assertIn("/w3-assets/",html)
        self.assertGreaterEqual(len(assets),2)
        for file in assets:
            a = self.client.get("/w3-assets/"+file)
            self.assertEqual(a.status_code,200)
            self.assertIn("immutable",a.headers["cache-control"])
        self.assertNotEqual(self.client.get("/w3-assets/.vite/manifest.json").status_code,200)
        self.assertNotEqual(self.client.get("/w3-assets/assets/x-0123456789abcdef.js").status_code,200)

    def test_old_shell_requires_complete_grant(self):
        data=self.signin()
        redirect=self.client.get("/workbench")
        self.assertEqual(redirect.status_code,303)
        self.assertEqual(redirect.headers["location"],"/workbench-next")
        r=self.client.get(redirect.headers["location"])
        self.assertEqual(r.status_code,200)
        self.assertIn("/w3-assets/",r.text)
        self.assertNotIn("window.RuiyiFocus",r.text)
        self.assertTrue(re.fullmatch(r"[a-f0-9]{64}",data["csrf_token"]) is not None)
        self.assertFalse(data["csrf_token"] in r.text)
        self.assertEqual(self.client.get("/api/v1/auth/me").json()["data"]["user"]["role"],"admin")
        self.assertEqual(self.client.post("/api/v2/ads/timing-supplement?store_id=GOTONOVO-US&release_id=1000000123",
                                          headers=self.headers).status_code,403)
        self.assertEqual(self.client.get(AUDIT+"missing").status_code,403)

    def test_authenticated_five_tabs(self):
        self.signin("shc")
        with (patch("w3_monitor._snapshot",return_value={"jobs":[]}),
              patch("w3_reviews.review_data",return_value={"items":[]}),
              patch("w3_evidence._snapshot",return_value=nullcontext((self.owner,dict(CTX),None))),
              patch("w3_evidence.holds",return_value=[])):
            for key in ("receipts","capacity","reviews","evidence"):
                r = self.client.get(AUDIT+key)
                self.assertEqual(r.status_code,200,key)
                self.assertIn("no-store",r.headers["cache-control"])
        # The real store binder recognizes this synthetic test DB without a hosted deployment.
        with patch.dict(os.environ,{"RUIYI_V6_DEPLOYMENT":""}):
            settings=self.client.get(AUDIT+"settings")
            self.assertEqual(settings.status_code,200)
            self.assertIn("no-store",settings.headers["cache-control"])
        self.assertEqual(self.client.post(AUDIT+"supplement?store_id=GOTONOVO-US&release_id=1000000123",
                                          headers=self.headers).status_code,409)

    def test_permitted_and_disallowed_scopes(self):
        db = self.owner
        parent = sorted(focus.PARENTS)[0]
        try:
            db.execute("UPDATE w3.sys_user_scope SET scope_mode='CUSTOM_ASIN' WHERE username='shc'")
            db.execute("INSERT INTO w3.sys_scope_item VALUES('shc',%s,%s)",(accounts.STORE,parent))
            data = self.signin("shc")
            self.assertNotIn("/admin/audit",data["menus"])
            self.assertNotIn("/admin/rbac",data["menus"])
            self.assertEqual(self.client.get(policy.RBAC+"users").status_code,403)
            self.assertEqual(self.client.get(AUDIT+"capacity").status_code,403)
            subject = accounts.role_scope(db,"shc","admin",1,"opaque")
            self.assertTrue(subject.permits_product(child=next(iter(focus.members(parent)))))
            self.assertFalse(subject.permits_product(parent=sorted(focus.PARENTS)[1]))
            self.assertEqual(self.client.get("/workbench").status_code,403)
            db.execute("UPDATE w3.sys_user_scope SET scope_mode='CATEGORY' WHERE username='shc'")
            self.assertFalse(accounts.role_scope(db,"shc","admin",1,"opaque").parents)
            db.execute("INSERT INTO w3.sys_scope_item VALUES('shc',%s,'tub')",(accounts.STORE,))
            db.execute("INSERT INTO v6.dim_parent_categories VALUES (%s,%s,'tub',1)",(accounts.STORE,parent))
            self.assertEqual(accounts.role_scope(db,"shc","admin",1,"opaque").parents,{parent})
            with accounts.v6_auth.connection() as appdb:
                accounts.category_changed(appdb,accounts.STORE)
            self.assertEqual(self.client.get(AUTH+"me").status_code,401)
        finally:
            db.execute("UPDATE w3.sys_user_scope SET scope_mode='ALL_PILOT' WHERE username='shc'")

    def test_per_request_grant_check_including_worker(self):
        import v6_template_once
        import w6_rbac_gateway
        self.signin("shc")
        token = self.client.cookies.get("ruiyi_w3_hosted")
        live=w6_rbac_gateway.identify(pilot_auth.config_from_env().key,"hosted",token)
        self.assertIsNotNone(live)
        self.assertEqual(live.principal.username,"shc")
        args = ("shc",accounts.v6_auth.session_digest(live.principal.session_id))
        db = self.owner
        self.assertTrue(db.execute(v6_template_once.ADMIN,args).fetchone()[0])
        try:
            db.execute("UPDATE w3.sys_user_scope SET role_code='viewer' WHERE username='shc'")
            self.assertFalse(db.execute(v6_template_once.ADMIN,args).fetchone()[0])
            self.assertEqual(self.client.get(AUTH+"me").status_code,401)
        finally:
            db.execute("UPDATE w3.sys_user_scope SET role_code='admin' WHERE username='shc'")

    def test_rules_secret_and_probe(self):
        self.signin()
        with patch.dict(os.environ,{"RUIYI_V6_DEPLOYMENT":""}):
            path = AUDIT+"settings"
            state = self.client.get(path).json()
            thresholds = dict(state["thresholds"],click_waste=17)
            edit = dict(revision=state["revision"],thresholds=thresholds)
            r = self.client.put(path,headers=self.headers,json=edit)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.json()["thresholds"]["click_waste"],17)
            self.assertEqual(self.client.put(path,headers=self.headers,json=edit).status_code,409)
            key = secrets.token_urlsafe(30)
            body = dict(revision=r.json()["revision"],model_revision=0,provider="deepseek",model="test-model",
                        base_url="https://invalid.example/v1",secret=key)
            bad = self.client.put(path,headers=self.headers,json=body)
            self.assertEqual(bad.status_code,422)
            self.assertNotIn(key,bad.text)
            body.update(base_url="https://api.deepseek.com/v1")
            saved = self.client.put(path,headers=self.headers,json=body)
            self.assertEqual(saved.status_code,200)
            self.assertNotIn(key,saved.text)
            self.assertNotIn(key,self.client.get(path).text)
            self.assertTrue(saved.json()["providers"][0]["configured"])
            self.assertNotIn(key.encode(),self.owner.execute("SELECT sealed_key FROM w3.model_config").fetchone()[0])
            with patch("w3_settings.probe",return_value={"status":"available"}) as probe:
                command = dict(provider="deepseek",revision=1)
                self.assertEqual(self.client.post(path+"/check",headers=self.headers,json=command).status_code,200)
                self.assertEqual(self.client.post(path+"/check",headers=self.headers,json=command).status_code,429)
                self.assertEqual(probe.call_count,1)
                self.assertTrue(probe.call_args.args[1]==key)

    def test_manual_preview_confirm_cancel_conflict(self):
        self.signin("shc")
        base = AUDIT+"product-review"
        child = sorted(focus.CHILDREN)[0]
        item = dict(release_id=RELEASE,child_asin=child,start_date=str(DAY),end_date=str(DAY))
        self.assertEqual(self.client.post(base,json=dict(item,child_asin="OUTSIDE"),headers=self.headers).status_code,403)
        job = secrets.token_hex(32)
        token = secrets.token_hex(32)
        with (patch("v6_manual_review_routes._context",return_value=dict(CTX,release_id=RELEASE+1))):
            self.assertEqual(self.client.post(base,json=item,headers=self.headers).status_code,409)
        with patch("v6_manual_review_routes._serve",return_value={"state":"preview","token":token}) as submit:
            self.assertEqual(self.client.post(base,json=item,headers=self.headers).status_code,200)
            self.assertEqual(submit.call_args.args[:2],("create","shc"))
            self.assertEqual(self.client.get(base+"/"+job).json()["state"],"preview")
            self.assertEqual(self.client.post(base+"/"+job+"/confirm",json={},headers=self.headers).status_code,422)
            self.assertEqual(self.client.post(base+"/"+job+"/confirm",json={"token":token},headers=self.headers).status_code,200)
            self.assertEqual(submit.call_args.args[:2],("confirm","shc"))
            self.assertEqual(self.client.post(base+"/"+job+"/cancel",json={},headers=self.headers).status_code,200)
            self.assertEqual(submit.call_args.args[:2],("cancel","shc"))
