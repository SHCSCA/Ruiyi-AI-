"""Normal W3 login, permissions, queries and revision races against an isolated local gateway."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from time import monotonic
from uuid import uuid4

import httpx
import psycopg
from sample import signature, DAY

A="/api/v2/alerts/"
M="/api/v2/admin/alerts/"


def expect(response,status=200):
    assert response.status_code==status,(response.request.method,response.request.url.path,
        response.status_code,status,response.text[:150] if not response.is_success else "unexpected success")
    return response.json()


def login(env,url,name):
    assert url.startswith("http://127.0.0.1:")
    c=httpx.Client(base_url=url,headers={"Origin":url},timeout=30,trust_env=False)
    body=expect(c.post("/api/v2/auth/login",json=dict(username=name,password=env.accounts[name])))
    c.headers.update({"X-CSRF-Token":body["csrf_token"]})
    assert "alerts:read" not in body["permissions"]
    if name=="admin":
        assert len(body["permissions"])==14
    return closing(c)


def legacy(env,url,*,active=False):
    with login(env,url,"admin") as c:
        ctx=expect(c.get("/api/v2/operations/context"))
        assert ctx["release_id"]==1500000001
        page=c.get("/workbench-next")
        assert page.status_code==200 and "/w3-assets/" in page.text
        args=dict(start_date=str(env.today-6*DAY),end_date=str(env.today),release_id=ctx["release_id"])
        items=expect(c.get("/api/v2/matrix",params=args))
        assert items["total"]==4
        response=c.get(A+"summary")
        summary=expect(response)
        if active:
            assert summary["enabled"] is True and "alerts:read" in summary["capabilities"]
            item=expect(c.get(A+"incidents/"+env.budget_id))
            assert item["public_id"]==env.budget_id and item["category"]=="budget"
        else:
            assert response.status_code==200 and summary=={"enabled":False}
        assert "no-store" in response.headers.get("Cache-Control","")
        with psycopg.connect(env.owner) as db:
            after=signature(db)
            assert after==env.baseline
        return dict(accounts=after[2],head=ctx["release_id"],parents=items["total"],
                    unchanged=after==env.baseline,summary_http=response.status_code,enabled=summary["enabled"])


def act(row,action="followup"):
    return dict(request_id=str(uuid4()),action=action,
                items=[dict(public_id=row["public_id"],revision=row["revision"])])


def listed(c,**q):
    return expect(c.get(A+"incidents",params=q))


def access(env,url):
    with httpx.Client(base_url=url,trust_env=False) as anon:
        expect(anon.get(A+"summary"),401)
    with login(env,url,"admin") as admin,login(env,url,"viewer") as reader,login(env,url,"operator") as user:
        res=admin.get(A+"summary")
        assert "no-store" in res.headers.get("Cache-Control","")
        top=expect(res)
        assert top["counts"]["sync"]>=1 and top["counts"]["growth"]>=1
        assert top["counts"]["urgent"]<=top["counts"]["pending"]
        assert all(r["severity"]!="OPP" for r in top["items"])
        queue=listed(admin)
        assert top["counts"]==queue["counts"]
        assert sum(h["count"] for h in queue["health"])==queue["counts"]["sync"]
        grouped_sync=next(h for h in queue["health"] if h["title"]=="分时设置待同步" and h["count"]==5)
        assert len(grouped_sync["targets"])==3 and grouped_sync["remaining"]==2
        assert all(set(t)=={"asin","name","detail"} and t["name"] and t["detail"]
                   and (not t["asin"] or t["asin"] in env.families)
                   for h in queue["health"] for t in h["targets"])
        assert all(t["asin"] and t["detail"].startswith("早间预算 · ") for t in grouped_sync["targets"])
        selected=expect(admin.get(A+"parents",params={"category":"faucet","page_size":20}))
        assert {r["asin"] for r in selected["items"]}=={list(env.families)[i] for i in (0,3)}
        assert all(r["category"]=="faucet" and r["child_count"]==len(env.families[r["asin"]])
                   for r in selected["items"])
        a,b,*_=env.families
        for person,parent in [(user,a),(reader,b)]:
            own=listed(person)
            assert own["items"] and all(i["parents"]==[parent] for i in own["items"])
            assert sum(h["count"] for h in own["health"])==own["counts"]["sync"]
            own_sync=next(h for h in own["health"] if h["title"]=="分时设置待同步")
            assert own_sync["count"]==(4 if parent==a else 1)
            products=expect(person.get(A+"parents"))
            assert products["total"]==1 and products["items"][0]["asin"]==parent
            assert all(t["asin"]==parent for h in own["health"] for t in h["targets"])
            assert all(t["name"]==products["items"][0]["name"] for t in own_sync["targets"])
            hidden=listed(person,parent_asin=next(p for p in env.families if p!=parent))
            assert hidden["total"]==hidden["counts"]["sync"]==0 and hidden["health"]==[]
            expect(person.get(M+"rules"),403)
        row=expect(user.get(A+"incidents/"+env.budget_id))
        expect(reader.get(A+"incidents/"+env.budget_id),404)
        assert len(row["trend"])==30 and row["severity"]=="P0" and row["groups"]
        expect(reader.post(A+"actions",json=act(row)),403)
        expect(user.post(A+"actions",json=act(row),headers={"X-CSRF-Token":"invalid"}),403)
        expect(user.post(A+"actions",json=act(row),headers={"Origin":"https://invalid.example"}),403)
        expect(admin.get(A+"incidents?page=1&page=2"),403)
        expect(admin.get(A+"incidents?store_id=other"),403)
        expect(admin.post(A+"actions",json=dict(act(row),action="claim")),422)
        grouped=next(r for r in queue["items"] if r.get("member_count")==6)
        group=listed(admin,group_key=grouped["group_key"],page_size=5)
        assert group["total"]==6 and len(group["items"])==5
        growth=listed(admin,queue="growth")["items"][0]
        expect(admin.post(A+"actions",json=act(growth)),409)
        # Force a real cross-account race: exactly one CAS may win.
        requests=[act(row),act(row,"snoozed")]
        clients=[user,admin]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda i: clients[i].post(A+"actions",json=requests[i]),[0,1]))
        statuses=sorted(r.status_code for r in results)
        assert statuses==[200,409],statuses
        i=next(i for i,r in enumerate(results) if r.status_code==200)
        replay=expect(clients[i].post(A+"actions",json=requests[i]))
        assert replay==results[i].json()
        undo=dict(request_id=str(uuid4()),original_id=replay["request_id"])
        expect(clients[1-i].post(A+"undo",json=undo),403)
        expect(clients[i].post(A+"undo",json=undo))
        restored=expect(admin.get(A+"incidents/"+env.budget_id))
        assert restored["status"]=="pending" and restored["revision"]==row["revision"]+2
        expect(clients[i].post(A+"undo",json=dict(undo,request_id=str(uuid4()))),409)
        body=act(restored)
        body["items"].append(act(group["items"][0])["items"][0])
        expect(user.post(A+"actions",json=body),403)
        expect(admin.post(A+"actions",json=dict(body,action="resolved")),422)
        expect(admin.post(A+"actions",json=dict(body,items=body["items"]*26)),422)
        bulk=expect(admin.post(A+"actions",json=body))
        assert bulk["count"]==2
        expect(admin.post(A+"undo",json=dict(request_id=str(uuid4()),original_id=bulk["request_id"])))
        args=dict(keys=[row["scene"]],release_id=1500000001,view="ads",start_date=str(env.today),end_date=str(env.today))
        assert expect(user.post(A+"markers",json=args))["markers"][0]
        assert expect(reader.post(A+"markers",json=args))["markers"]==[None]
        expect(user.post(A+"markers",json=dict(args,release_id=1)),409)
        pref=expect(user.get(A+"summary"))["preferences"]
        expect(user.put(A+"me/preferences",json=dict(pref,parents=[b])),422)
        saved=expect(user.put(A+"me/preferences",json=dict(pref,urgent_only=True,parents=[a])))
        expect(user.put(A+"me/preferences",json=pref),409)
        assert saved["urgent_only"] and not expect(reader.get(A+"summary"))["preferences"]["urgent_only"]
        return dict(counts=top["counts"],batch=bulk["count"],cas=statuses,
                    undo=restored["status"]=="pending" and restored["revision"]==row["revision"]+2,
                    scope=all(i["parents"]==[b] for i in own["items"]),
                    isolated_preferences=saved["urgent_only"],groups=group["total"],
                    no_store="no-store" in res.headers.get("Cache-Control",""),
                    waiting_scope=grouped_sync["count"],waiting_remaining=grouped_sync["remaining"],
                    category_hits=selected["total"])


def configuration(env,url):
    with login(env,url,"admin") as c,login(env,url,"operator") as operator:
        caps=expect(c.get(M+"role-capabilities"))
        record=next(x for x in caps["items"] if x["role_code"]=="operator")
        expect(c.put(M+"role-capabilities",json=dict(record,capabilities=["alerts:admin"])),403)
        updated=expect(c.put(M+"role-capabilities",json=dict(record,capabilities=["alerts:read"])))
        revoked="alerts:handle" not in expect(operator.get(A+"summary"))["capabilities"]
        assert revoked
        expect(c.put(M+"role-capabilities",json=record),409)
        expect(c.put(M+"role-capabilities",json=dict(record,revision=record["revision"]+1)))
        params=dict(q="",page=1,page_size=20)
        assert expect(c.get("/api/v2/admin/rbac/parents",params=params))["total"]==4
        before=expect(c.get(M+"rules"))
        draft={k:before[k] for k in ("revision","rules","overrides")}
        comparisons={}
        for days in (7,30):
            test=expect(c.post(M+"backtest",json=dict(draft,days=days)))
            assert test["after"]==test["before"] and test["before"]["eligible"]>0
            comparisons[str(days)]=test["after"]
        assert expect(c.get(M+"rules"))==before
        bad=dict(draft,rules=dict(draft["rules"],confirmations=1))
        expect(c.put(M+"rules",json=bad),422)
        change=dict(parent_asin=next(iter(env.families)),patch={"acos_pp":15},reason="新款观察",
                    start_date=str(env.today),end_date=None)
        bad=dict(draft,overrides=[dict(change,patch={"target_acos":42})])
        expect(c.put(M+"rules",json=bad),422)
        expect(c.put(M+"rules",json=dict(draft,overrides=[change])))
        expect(c.put(M+"rules",json=draft),409)
        book=expect(c.get(M+"templates"))
        assert book["total"]>=1
        path=M+"templates/morning"
        template=expect(c.get(path))
        assert len(template["bindings"])==3 and template["history"]
        interval=dict(mask=127,start=360,end=600,action="fixed",value=40)
        payload=dict(revision=0,start_date=str(env.today),end_date=None,intervals=[interval])
        preview=expect(c.post(path+"/preview",json=payload))
        assert preview["total"]==42
        expect(c.put(path,json=dict(payload,intervals=[interval,interval])),422)
        expect(c.put(path,json=dict(payload,intervals=[dict(interval,action="percent")])),422)
        saved=expect(c.put(path,json=payload))
        expect(c.put(path,json=payload),409)
        assert saved["revision"]==1 and saved["intervals"]==[interval]
        candidate=next(x for x in book["items"] if x.get("manual"))
        direct=M+"templates/"+candidate["plan_key"]
        target=expect(c.get(direct))
        assert target["manual"] and target["intervals"]==[] and target["bindings"][0]["baseline"] is None
        expect(c.put(direct,json=payload),422)
        data=dict(payload,registration=dict(baseline=17,confirmed=True))
        estimate=expect(c.post(direct+"/preview",json=data))
        assert estimate["total"]==14 and any(i["expected"]=="$17.00" for i in estimate["items"])
        expect(operator.put(direct,json=data),403)
        confirmed=expect(c.put(direct,json=data))
        assert confirmed["bindings"][0]["baseline"]==17 and confirmed["revision"]==1
        expect(c.put(direct,json=data),409)
        after=expect(c.get(M+"rules"))
        preserved=(all(k in before and after[k]==before[k] for k in ("click_waste","scale_acos_max"))
                   and after["rules"]==before["rules"])
        assert preserved
        return dict(backtests=comparisons,activity_registration=True,permission_refresh=revoked,preview_boundaries=preview["total"],
                    legacy_thresholds_unchanged=preserved)


def load_web(env,url):
    from threading import Barrier
    wait=Barrier(50,timeout=25)
    with login(env,url,"admin") as c:
        def one(i):
            wait.wait()
            start=monotonic()
            value=expect(c.get(A+"summary" if i%2 else A+"incidents"))
            assert value["counts"]["pending"]
            return round((monotonic()-start)*1000,2)
        with ThreadPoolExecutor(max_workers=50) as pool:
            latencies=sorted(pool.map(one,range(50)))
    return dict(requests=len(latencies),p50_ms=latencies[24],p95_ms=latencies[47],max_ms=latencies[-1])
