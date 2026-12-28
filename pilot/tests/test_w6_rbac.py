"""W6 HTTP and DB acceptance. Guard every connection before importing the deployed app."""
from dataclasses import replace
from datetime import date,timedelta
import os
from pathlib import Path
import re
import secrets
import tempfile
import time
from unittest import TestCase,SkipTest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
import psycopg
from psycopg.conninfo import conninfo_to_dict

ORIGIN="https://testserver"
BASE="/api/v2/"
AUTH=BASE+"auth/"
RBAC=BASE+"admin/rbac/"
USERS=RBAC+"users"
ROLES=RBAC+"roles"
MATRIX=BASE+"matrix"


def _isolated():
    if os.getenv("W6_ISOLATED")!="1":
        raise SkipTest("requires disposable W6 restoration")
    sockets=set()
    for key,user in [("RUIYI_V6_INTEGRATION_DSN","ruiyi"),("RUIYI_V6_DSN","ruiyi_pc_app"),
                     ("RUIYI_W5_DSN","ruiyi_web_reader")]:
        cfg=conninfo_to_dict(os.environ[key])
        path=cfg.get("host","")
        if (not re.fullmatch(r"/dev/shm/w6-dr-[a-zA-Z0-9_-]+/socket",path)
                or str(Path(path).resolve(strict=True))!=path or cfg.get("hostaddr") or cfg.get("service")
                or cfg.get("port")!="58917" or cfg.get("dbname")!="ruiyi" or cfg.get("user")!=user):
            raise RuntimeError("socket-only throwaway W6 restoration required")
        sockets.add(path)
    if len(sockets)!=1 or not os.environ["RUIYI_W5_REDIS_URL"].startswith("unix://"):
        raise RuntimeError("W6 requires one private socket directory and a private Redis")


class W6Rbac(TestCase):
    @classmethod
    def setUpClass(cls):
        _isolated()
        cls.prefix="w6_"+secrets.token_hex(4)+"_"
        cls.secret=secrets.token_urlsafe(25)
        cls.db=psycopg.connect(os.environ["RUIYI_V6_INTEGRATION_DSN"],autocommit=True)
        cls.addClassCleanup(cls.db.close)
        cls.auth_dsn=os.environ["RUIYI_V6_DSN"]
        if cls.db.execute("""SELECT current_user,current_database(),current_setting('port'),
               inet_server_addr() IS NULL""").fetchone()!=("ruiyi","ruiyi","58917",True):
            raise RuntimeError("wrong isolated database")
        import v6_focus as focus
        focus.enable(independent=True)
        from app import app
        cls.app=app
        cls.app.state.pc_session_scope="hosted"
        cls.gate=Path(cls.enterClassContext(tempfile.TemporaryDirectory()))/"write-gate"
        cls.gate.write_text("writable",encoding="utf-8")
        cls.enterClassContext(patch.dict(os.environ,dict(RUIYI_WRITE_GATE_FILE=str(cls.gate),
                                                        RUIYI_READ_ONLY="0")))
        cls.admin=cls.enterClassContext(TestClient(app,base_url=ORIGIN,follow_redirects=False))
        cls.admin.headers["Origin"]=ORIGIN
        r=cls.admin.post(AUTH+"login",json={"username":"shc","password":os.environ["W6_ADMIN_PASSWORD"]})
        if r.status_code!=200:
            raise RuntimeError(f"isolated admin login returned HTTP {r.status_code}")
        cls.admin.headers["X-CSRF-Token"]=r.json()["csrf_token"]
        cls.parents=sorted(focus.PARENTS)
        info=cls.admin.get(BASE+"operations/context").json()
        cls.release=info["release_id"]
        end=min(date.fromisoformat(info["last_day"]),date.fromisoformat(info["today"]))-timedelta(days=5)
        cls.query=dict(view="parent",release_id=cls.release,start_date=str(end-timedelta(days=6)),end_date=str(end))

    @classmethod
    def tearDownClass(cls):
        cls.admin.post(AUTH+"logout")

    def client(self):
        c=TestClient(self.app,base_url=ORIGIN,headers={"Origin":ORIGIN},follow_redirects=False)
        self.addCleanup(c.close)
        return c

    def login(self,name,password=None):
        c=self.client()
        reply=c.post(AUTH+"login",json=dict(username=name,password=password or self.secret))
        self.assertEqual(reply.status_code,200)
        c.headers["X-CSRF-Token"]=reply.json()["csrf_token"]
        return c

    def ok(self,reply):
        self.assertEqual(reply.status_code,200)
        return reply.json()

    def add(self,suffix,keys=None,*,role="operator",mode="CUSTOM_ASIN"):
        data=dict(username=self.prefix+suffix,display_name="隔离账号"+suffix,role=role,
                  active=True,scope_mode=mode,scope_keys=keys or [],password=self.secret)
        return self.ok(self.admin.post(USERS,json=data))

    def test_01_admin_catalog_jwt_and_explicit_guards(self):
        from w3_identity import PERMISSIONS,ADMIN_ONLY
        me=self.ok(self.admin.get(AUTH+"me"))
        self.assertEqual(set(me["permissions"]),PERMISSIONS)
        self.assertEqual(len(me["permissions"]),14)
        self.assertIn("/admin/rbac",me["menus"])
        self.assertEqual(self.admin.get("/admin/rbac").status_code,200)
        catalog=self.ok(self.admin.get(ROLES))
        self.assertEqual({p["code"] for p in catalog["permissions"] if p["admin_only"]},ADMIN_ONLY)
        self.assertEqual({p["code"] for p in catalog["permissions"]},PERMISSIONS)
        self.assertEqual({r["code"] for r in catalog["items"] if r["builtin"]},{"admin","operator","viewer"})
        self.assertEqual(self.admin.put(ROLES+"/admin",json=dict(revision=1,name="系统")).status_code,403)
        for code in ADMIN_ONLY:
            self.assertEqual(self.admin.post(ROLES,json=dict(code=self.prefix+"bad",name="无效",
                                     permissions=["matrix:read",code])).status_code,403)
        all_safe=self.ok(self.admin.post(ROLES,json=dict(code=self.prefix+"safe",name="运营权限",
                                     permissions=sorted(PERMISSIONS-ADMIN_ONLY))))
        self.assertEqual(set(all_safe["permissions"]),PERMISSIONS-ADMIN_ONLY)
        self.assertEqual(self.admin.post(USERS+"/preview",json=dict(scope_mode="CUSTOM_ASIN",
                                     scope_keys=["INVALID000"])).status_code,422)
        shown=self.ok(self.admin.post(USERS+"/preview",json=dict(scope_mode="CUSTOM_ASIN",
                                     scope_keys=self.parents[:2])))
        self.assertEqual(shown["parents"],self.parents[:2])
        self.assertEqual(self.ok(self.admin.get(RBAC+"parents",params=dict(q=self.parents[0])))["total"],1)
        self.assertEqual(self.client().get("/admin/rbac").status_code,303)
        account=self.add("viewer",self.parents[:1],role="viewer")
        c=self.login(account["username"])
        token=c.cookies.get("ruiyi_w3_hosted")
        self.assertTrue(token.count(".")==2)
        alt=self.client()
        claims,signature=token.rsplit(".",1)
        alt.cookies.set("ruiyi_w3_hosted",claims+"."+("A" if signature[0]!="A" else "B")+signature[1:])
        self.assertEqual(alt.get(AUTH+"me").status_code,401)
        alt.cookies.set("ruiyi_w3_hosted",token)
        self.assertEqual(alt.get(AUTH+"me").status_code,200)
        self.assertEqual(c.post(AUTH+"logout").status_code,200)
        self.assertEqual(alt.get(AUTH+"me").status_code,401)
        with patch("w6_rbac_gateway.time") as clock:
            clock.time.return_value=time.time()-86400
            expired=self.login(account["username"])
        self.assertEqual(expired.get(AUTH+"me").status_code,401)

    def test_02_custom_role_scope_reset_retirement(self):
        code=self.prefix+"custom"
        role=self.ok(self.admin.post(ROLES,json=dict(code=code,name="矩阵专员",permissions=["matrix:read"])))
        account=self.add("staff",self.parents[:2],role=code)
        url=USERS+"/"+account["username"]
        c=self.login(account["username"])
        self.assertEqual(self.ok(c.get(AUTH+"me"))["user"]["role_code"],code)
        self.assertEqual(c.get(BASE+"operations/context").status_code,200)
        self.assertEqual(c.get(MATRIX,params=self.query).status_code,200)
        self.assertEqual(c.get(USERS).status_code,403)
        self.assertEqual(c.get(BASE+"overview/trend").status_code,403)
        self.assertEqual(self.admin.delete(ROLES+"/"+code,params=dict(revision=role["revision"])).status_code,409)
        new=self.ok(self.admin.put(ROLES,json=dict(id=code,name="广告只读",revision=role["revision"],
                                                 permissions=["ads:read"])))
        self.assertEqual(c.get(AUTH+"me").status_code,401)
        c=self.login(account["username"])
        self.assertEqual(c.get(MATRIX,params=self.query).status_code,403)
        params={k:v for k,v in self.query.items() if k!="view"}
        for expected in ("MISS","HIT"):
            reply=c.get(BASE+"entities",params=dict(params,kind="product"))
            picker=self.ok(reply)
            self.assertEqual(reply.headers["X-W5-Cache"],expected)
            self.assertTrue(picker["items"] and all("spend" not in row for row in picker["items"]))
        self.assertEqual(c.get(BASE+"entities",params=dict(kind="product",min_spend="2")).status_code,403)
        self.assertEqual(self.admin.put(url,json=dict(active=False,auth_version=1)).status_code,409)
        account=self.ok(self.admin.get(USERS,params=dict(q=account["username"])))["items"][0]
        saved=self.ok(self.admin.put(url+"/scope",json=dict(auth_version=account["auth_version"],
                            scope_mode="CUSTOM_ASIN",scope_keys=self.parents[2:])))
        self.assertEqual(saved["parents"],self.parents[2:])
        self.assertEqual(c.get(AUTH+"me").status_code,401)
        disabled=self.ok(self.admin.put(USERS,json=dict(id=account["id"],active=False,
                                                   auth_version=saved["auth_version"])))
        self.assertFalse(disabled["active"])
        c=self.client()
        before=dict(username=account["id"],password=self.secret)
        self.assertEqual(c.post(AUTH+"login",json=before).status_code,401)
        on=self.ok(self.admin.put(url,json=dict(active=True,auth_version=disabled["auth_version"])))
        c=self.login(account["id"])
        secret=secrets.token_urlsafe(24)
        reset=self.ok(self.admin.post(url+"/reset-password",
                            json=dict(password=secret,auth_version=on["auth_version"])))
        self.assertEqual(c.get(AUTH+"me").status_code,401)
        self.assertEqual(c.post(AUTH+"login",json=before).status_code,401)
        updated=self.login(account["id"],secret)
        self.ok(self.admin.delete(url,params=dict(auth_version=reset["auth_version"])))
        self.assertEqual(updated.get(AUTH+"me").status_code,401)
        self.ok(self.admin.delete(ROLES+"/"+code,params=dict(revision=new["revision"])))
        logs=self.admin.get(RBAC+"audit-logs",params=dict(target=account["id"],actor="shc",outcome=200))
        rows=self.ok(logs)["items"]
        self.assertTrue(any(row["action"]=="user.reset" and row["before"] and row["after"] for row in rows))
        self.assertTrue(all(v not in logs.text for v in (self.secret,secret,"$argon2","verifier","password_hash")))

    def test_03_two_scopes_cache_export_and_same_connection(self):
        import w5_runtime
        first,second=self.parents[:2]
        users=[self.add("op_a",[first]),self.add("op_b",[second])]
        clients=[self.login(u["id"]) for u in users]
        captured={}
        def capture(db,access):
            w5_runtime.confirm_current(db,access)
            captured[access.principal.username]=access

        with patch("w5_cache.confirm_current",new=capture):
            for i in [0,1,0,1]:
                reply=clients[i].get(MATRIX,params=self.query)
                items=self.ok(reply)["items"]
                self.assertEqual({row["parent_asin"] for row in items},{self.parents[i]})
                self.assertTrue(self.parents[1-i] not in reply.text)
            self.assertEqual(reply.headers["X-W5-Cache"],"HIT")
        with w5_runtime.pool("web").connection() as db:
            pid=db.info.backend_pid
            for i in [0,1,0,1]:
                with db.transaction():
                    access=captured[users[i]["id"]]
                    ctx=w5_runtime.head(db,access)
                    w5_runtime.confirm_current(db,access)
                    actual=db.execute("""SELECT DISTINCT parent_asin FROM w5.sys_scope_rule
                                WHERE store_id=%s AND scope_version=%s AND active""",
                                (ctx["store_id"],ctx["scope_version"])).fetchall()
                    self.assertEqual(actual,[(self.parents[i],)])
                    self.assertEqual(db.info.backend_pid,pid)
        row=clients[0].get(MATRIX,params=dict(self.query,parent_asin=second))
        self.assertEqual(row.status_code,403)
        entries=self.ok(self.admin.get(RBAC+"audit-logs",params=dict(actor=users[0]["id"],
                          target=second,outcome=403)))["items"]
        self.assertTrue(any(r["request_id"]==row.headers["X-Request-ID"] and r["reason"]
                          and r["permission"]=="matrix:read" for r in entries))
        viewer=self.add("guest",[first],role="viewer")
        c=self.login(viewer["id"])
        self.assertEqual(c.get("/admin/rbac").status_code,403)
        self.assertEqual(c.get(ROLES).status_code,403)
        self.assertEqual(c.get(MATRIX,params=dict(self.query,export="csv")).status_code,403)
        self.assertEqual(c.put(BASE+"products/parents/"+first+"/category",json={}).status_code,403)
        self.assertEqual(c.get("/api/v2/admin/rbac/unknown").status_code,403)

    def test_04_category_impact_rejects_cached_cursor_and_csv(self):
        item=self.ok(self.admin.get(RBAC+"parents"))["items"][0]
        parent,old=item["parent_asin"],item["category"]
        new="faucet" if old!="faucet" else "shower"
        lose=self.add("loses",[old],mode="CATEGORY")
        gain=self.add("gains",[new],mode="CATEGORY")
        c=self.login(lose["id"])
        url=BASE+"products/parents/"+parent+"/category"
        before=self.ok(self.admin.get(url+"-impact",params=dict(category=new)))
        self.assertIn(lose["id"],before["remove"])
        self.assertIn(gain["id"],before["add"])
        self.assertTrue(all(name.startswith(self.prefix) for name in before["remove"]+before["add"]))
        first=self.ok(c.get(MATRIX,params=self.query))
        self.assertTrue(any(v["parent_asin"]==parent for v in first["items"]))
        replay=dict(self.query,query_id=first["query_id"])
        export=dict(replay,export="csv")
        self.assertEqual(c.get(MATRIX,params=export).status_code,200)
        self.assertEqual(c.get(MATRIX,params=self.query).headers["X-W5-Cache"],"HIT")
        body=dict(category=new,revision=before["revision"],release_id=self.release)
        changed=self.ok(self.admin.put(url,json=body))
        try:
            self.assertEqual(self.admin.put(url,json=body).status_code,409)
            self.assertEqual(c.get(MATRIX,params=self.query).status_code,401)
            self.assertEqual(c.get(MATRIX,params=export).status_code,401)
            fresh=self.login(lose["id"])
            self.assertEqual(fresh.get(MATRIX,params=dict(self.query,parent_asin=parent)).status_code,403)
            self.assertEqual(fresh.get(MATRIX,params=replay).status_code,409)
            self.assertEqual(fresh.get(MATRIX,params=export).status_code,409)
            allowed=self.login(gain["id"])
            self.assertEqual(allowed.get(MATRIX,params=dict(self.query,parent_asin=parent)).status_code,200)
        finally:
            self.ok(self.admin.put(url,json=dict(body,category=old,revision=changed["revision"])))

    def test_05_real_mixed_ad_group_and_incomplete_membership(self):
        import w5_runtime
        from w4_ads_scope import Session
        row=self.db.execute("""SELECT g.pacific_date,g.campaign_id,g.group_id,g.asins,g.parents
            FROM w5.dm_ad_group_daily g JOIN w5.publish_day p
              USING(store_id,sid,marketplace,pacific_date,batch_id)
            WHERE p.release_id=%s AND p.domain='ads' AND cardinality(g.asins)>0
              AND cardinality(g.active_asins)>0 AND g.parents<@%s::text[]
            ORDER BY (cardinality(g.parents)>1) DESC,cardinality(g.asins) DESC,
                     g.pacific_date DESC LIMIT 1""",
            (self.release,self.parents)).fetchone()
        self.assertIsNotNone(row,"restoration must include an actual advertising group")
        day,campaign,group,children,parents=row
        print(f"W6 mixed group check: restored parents={len(parents)}, children={len(children)}, "
              f"extra sibling fixture={len(children)==1}")
        q=dict(start_date=str(day),end_date=str(day),release_id=self.release,campaign_id=campaign)
        path=BASE+"ads/groups/"+group+"/terms"
        captured=[]
        def capture(db,access):
            w5_runtime.confirm_current(db,access)
            captured.append(access)

        with patch("w5_cache.confirm_current",new=capture):
            self.assertEqual(self.admin.get(path,params=q).status_code,200)
        partial=parents[0] if len(parents)>1 else next(p for p in self.parents if p not in parents)
        actor=self.add("restricted",[partial])
        c=self.login(actor["id"])
        denied=c.get(path,params=q)
        self.assertEqual(denied.status_code,403)
        self.assertTrue(all(v not in denied.text for v in children))
        for tab in ("targetings","negatives"):
            self.assertEqual(c.get(BASE+"ads/groups/"+group+"/"+tab,params=q).status_code,403)
        full=captured[0]
        sibling=children[-1] if len(children)>1 else next(child for p,child in full.roster if p not in parents)
        limited=replace(full,roster=tuple((p,child) for p,child in full.roster if child!=sibling))
        with w5_runtime.web() as db:
            ctx=w5_runtime.head(db,full)
            w5_runtime.confirm_current(db,full)
            # Exercise the in-process membership check even when SQL allows both siblings.
            class ExtraSibling:
                # If the pilot has no shared ad day, add one paused sibling to the
                # returned row only. Never mutate a restored projection or its hash.
                def execute(self,sql,params):
                    for day,c,g,members,*fields in db.execute(sql,params):
                        yield day,c,g,members+[sibling],*fields

            source=db if len(children)>1 else ExtraSibling()
            baseline=Session(source,ctx,full,q,campaign_id=campaign,group_id=group)
            self.assertEqual(baseline.group(campaign,group),{day})
            self.assertGreater(len(baseline.links[day,campaign,group].members),1)
            session=Session(source,ctx,limited,q,campaign_id=campaign,group_id=group)
            with self.assertRaises(HTTPException) as blocked:
                session.group(campaign,group)
            self.assertEqual(blocked.exception.status_code,403)

    def test_06_concurrent_demotions_and_last_admin_disable(self):
        from test_w6_rbac_race import check_race
        check_race(self)

    def test_07_maintenance_gate(self):
        payload=dict(scope_mode="ALL_PILOT",scope_keys=[])
        try:
            self.gate.write_text("readonly",encoding="utf-8")
            self.assertEqual(self.admin.post(ROLES,json={}).status_code,503)
            self.assertEqual(self.admin.get(USERS).status_code,200)
            self.gate.unlink()
            self.assertEqual(self.admin.post(USERS,json={}).status_code,503)
        finally:
            self.gate.write_text("writable",encoding="utf-8")
        with patch.dict(os.environ,dict(RUIYI_READ_ONLY="1")):
            self.assertEqual(self.admin.post(USERS,json={}).status_code,503)
        self.assertEqual(self.admin.post(USERS+"/preview",json=payload).status_code,200)
