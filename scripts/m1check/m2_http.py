"""Exercise notification authorization and idempotency against the isolated PG web process only."""
from collections import Counter
from datetime import datetime, timedelta
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from http_checks import login

ROOT = "/api/v2/admin/alerts/notifications/"
FIELDS = ("daily_limit","quiet_start","quiet_end","brief_enabled","brief_time","send_empty","p0_enabled","detail")
SENSITIVE = re.compile(r"(?i)access_?token|appkey|appsecret|robotcode|corpid|userid|processquerykey|source_digest|"
                       r"webhook|credentials_directory|api\.dingtalk\.com|traceback")


def edit(revision,**changes):
    return dict(revision=revision,request_id=str(uuid4()),**changes)


def settings(channel,mode="SELF"):
    return edit(channel["revision"],mode=mode,**{k:channel[k] for k in FIELDS})


def run(env,url):
    import m2_fixture
    assert re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{3,4}',url)
    m2_fixture.reset(env)
    try:
        return exercise(env,url,m2_fixture)
    finally:
        m2_fixture.reset(env)


def exercise(env,url,fixture):
    seen=Counter()
    def verify(response,status=200):
        assert response.status_code==status, (response.request.method,response.request.url.path,status,response.status_code)
        assert "no-store" in response.headers.get("cache-control","")
        assert not SENSITIVE.search(response.text), "sensitive response"
        seen[str(status)]+=1
        return response.json() if status<300 else None
    cpath=ROOT+"channel"
    rpath=ROOT+"routes"
    tpath=ROOT+"test"
    lpath=ROOT+"ledger"
    with httpx.Client(base_url=url,trust_env=False,follow_redirects=False) as guest:
        verify(guest.get(cpath),401)
        verify(guest.get(lpath),401)
    with login(env,url,"admin") as c,login(env,url,"operator") as user,login(env,url,"viewer") as reader:
        ch=verify(c.get(cpath))
        version=ch["revision"]
        assert ch["ready"] and ch["mode"]=="OFF" and ch["max_mode"]=="SELF"
        assert not ch["can_test"] and not ch["targets"]
        assert not verify(c.get(rpath))["items"]
        enable=settings(ch)
        for other in (user,reader):
            for path in (cpath,rpath,lpath):
                verify(other.get(path),403)
            verify(other.put(cpath,json=enable),403)
            verify(other.post(tpath,json=edit(version)),403)
        verify(c.put(cpath,json=enable,headers={"X-CSRF-Token":"invalid"}),403)
        verify(c.put(cpath,json=enable,headers={"Origin":"https://invalid.example"}),403)
        verify(c.get(cpath+"?actor=test"),403)
        verify(c.put(cpath,json=settings(ch,"GROUP")),403)
        verify(c.put(cpath,json=settings(ch,"TEAM_DM")),403)
        verify(c.put(rpath,json=edit(version,items=[dict(key="x",parents=[],enabled=True)])),403)
        verify(c.post(tpath,json=edit(version)),403)
        for invalid in ({"daily_limit":0},{"daily_limit":True},{"daily_limit":11},{"brief_time":"08:31"},
                        {"quiet_start":"27:00"},{"quiet_start":ch["quiet_end"]},{"request_id":"invalid"},
                        {"webhook":"https://invalid.example"},{"userId":"foreign"},{"detail":"raw"}):
            verify(c.put(cpath,json={**settings(ch),**invalid}),422)
        assert verify(c.get(cpath))["revision"]==version
        live=verify(c.put(cpath,json=enable))
        assert live["revision"]==version+1 and live["mode"]=="SELF" and live["can_test"]
        assert verify(c.put(cpath,json=enable))["revision"]==live["revision"]
        verify(c.put(cpath,json=dict(enable,mode="OFF")),409)
        verify(c.put(cpath,json=settings(ch)),409)
        verify(c.post(tpath,json=edit(version)),409)
        probe=edit(live["revision"])
        for extra in ("userId","webhook","group","targets","message"):
            verify(c.post(tpath,json={**probe,extra:"forbidden"}),422)
        verify(c.post(tpath,json=probe,headers={"X-CSRF-Token":"invalid"}),403)
        job=verify(c.post(tpath,json=probe),202)
        replay=verify(c.post(tpath,json=probe),202)
        assert job["id"]==replay["id"] and 0<job["test_wait"]<=600
        verify(c.post(tpath,json=edit(live["revision"])),429)
        after=verify(c.get(cpath))
        assert after["test_wait"]>0 and not after["can_test"]
        results=verify(c.get(lpath,params=dict(kind="test",status="waiting",limit=50)))
        assert sum(row["id"]==job["id"] for row in results["items"])==1
        detail=lpath+"/"+job["id"]
        row=verify(c.get(detail))
        assert row["events"] and row["kind"]=="测试单聊" and not row["public_id"]
        verify(user.get(detail),403)
        verify(reader.get(detail),403)
        verify(c.get(lpath+"?limit=20&limit=20"),403)
        verify(c.get(lpath+"?page=1"),403)
        d=datetime.now(ZoneInfo("Asia/Shanghai")).date()
        params={"from":str(d-timedelta(days=30)),"to":str(d)}
        for invalid in ({"cursor":"invalid"},{"limit":25},{"status":"bogus"},{"kind":"bogus"},
                        {"from":str(d-timedelta(days=31))},{"from":str(d+timedelta(days=1))},{"to":"2026-02-30"}):
            verify(c.get(lpath,params={**params,**invalid}),422)
        first=verify(c.get(lpath,params={**params,"limit":20}))
        count=len(first["items"])
        assert count==20 and first["next_cursor"]
        page=verify(c.get(lpath,params={**params,"limit":20,"cursor":first["next_cursor"]}))
        assert page["items"] and not {i["id"] for i in page["items"]}&{i["id"] for i in first["items"]}
        count+=len(page["items"])
        scoped=verify(c.get(lpath,params={**params,"kind":"p0","status":"unknown"}))["items"]
        assert scoped and all(r["status"]=="发送结果待确认" and "public_id" not in r for r in scoped)
        related=lpath+"/"+scoped[0]["id"]
        verify(reader.get(related),403)
        assert verify(c.get(related))["events"]
        stop=edit(live["revision"],mode="OFF")
        off=verify(c.put(cpath,json=stop))
        assert off["mode"]=="OFF" and not off["can_test"]
        assert verify(c.get(detail))["status"]=="已取消"
        fixture.company(env)
        company=verify(c.get(cpath))
        assert company["max_mode"]=="TEAM_DM" and company["mode"]=="OFF"
        routes=verify(c.get(rpath))
        actor=next(t for t in company["targets"] if t["account"]=="admin")
        p=routes["parents"][0]["asin"]
        assert p in env.families
        v=routes["revision"]
        recipient=dict(key=actor["key"],parents=[p],enabled=True)
        verify(c.put(rpath,json=edit(v,items=[dict(recipient,parents=["NOTINSCOPE"])])),403)
        verify(c.put(rpath,json=edit(v,items=[dict(recipient,key="unprovisioned")])),403)
        verify(c.put(rpath,json=edit(v,items=[dict(recipient,parents=[p,p])])),422)
        verify(c.put(rpath,json=edit(v,items=[dict(recipient,userId="invalid")])),422)
        change=edit(v,items=[recipient])
        saved=verify(c.put(rpath,json=change))
        assert saved["revision"]==v+1 and verify(c.put(rpath,json=change))["revision"]==v+1
        assert any(t["key"]==recipient["key"] and t["enabled"] and t["parents"]==[p] for t in saved["items"])
        updated=verify(c.get(cpath))
        team=verify(c.put(cpath,json=settings(updated,"TEAM_DM")))
        assert team["mode"]=="TEAM_DM" and team["detail"]=="minimal" and not team["can_test"]
        verify(c.put(rpath,json=edit(team["revision"],items=[recipient])),403)
        verify(c.post(tpath,json=edit(team["revision"])),403)
        verify(c.put(cpath,json=settings(team,"SELF")),403)
        assert verify(c.put(cpath,json=edit(team["revision"],mode="OFF")))["mode"]=="OFF"
    return dict(passed=True,responses=dict(seen),idempotent=True,actor_gates=True,private=True,
                cooldown=True,company_scope=True,ledger_rows=count,paged=bool(first["next_cursor"]))
