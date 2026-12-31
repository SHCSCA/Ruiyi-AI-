"""Black-box authorization, attribution, source, membership, read-only and rollback checks."""
import base64
from collections import Counter
from decimal import Decimal as D
from hashlib import sha256
import json
import psycopg

from http_checks import login, expect, A
from s21_fixture import CASES, NAMES, ids, DAY
from seed import RELEASE

PATH="/api/v2/terms/review"


def legacy(env,url):
    c,g=ids(1)
    with login(env,url,"admin") as client:
        ctx=expect(client.get("/api/v2/operations/context"))
        assert ctx["release_id"]==RELEASE
        params=dict(campaign_id=c,start_date=str(env.today-30*DAY),end_date=str(env.today-DAY),
                    release_id=RELEASE,mode="group",window="7")
        path="/api/v2/ads/groups/"+g+"/terms"
        terms=expect(client.get(path,params=params))
        assert {NAMES[3],NAMES[5]}<={r["term"] for r in terms["items"]}
        csv=client.get(path,params=dict(params,query_id=terms["query_id"],export="csv"))
        assert csv.status_code==200 and "csv" in csv.headers["content-type"]
        summary=expect(client.get(A+"summary"))
        assert summary["enabled"] and summary["counts"]["pending"]==6
        alerts=expect(client.get(A+"incidents"))
        assert alerts["total"]==6
        assert client.get("/workbench-next").status_code==200
        return dict(terms=sha256(json.dumps(terms,sort_keys=True).encode()).hexdigest(),
                    csv=sha256(csv.content).hexdigest(),alerts=sha256(json.dumps(
                    alerts,sort_keys=True).encode()).hexdigest(),count=terms["total"])


def cents(number):
    v=D(str(number))*100
    assert int(v)==v
    return int(v)


def check_row(row):
    daily=row["days"]
    assert len(daily)==30 and len({d["day"] for d in daily})==30
    assert [d["in_attribution_window"] for d in daily]==[False]*23+[True]*7
    for d in daily:
        if d["clicks"]:
            assert abs(D(str(d["cpc"]))-D(str(d["spend"]))/d["clicks"])<D("0.00000000001")
        else:
            assert d["cpc"] is None
    def values(rows):
        return sum(d["clicks"] for d in rows),sum(cents(d["spend"]) for d in rows)
    n,sp=values(daily)
    assert sp==cents(row["spend"]) and row["clicks"]==n and cents(row["recent_spend"])==values(daily[-7:])[1]
    assert abs(row["avg_cpc"]-sp/100/n)<1e-10
    ok=values([d for i,d in enumerate(daily) if 29-i>=7 and 29-i not in (7,8,9,10,11,17,23)])
    assert ok[1]==cents(row["reviewed_spend"])
    return [n,sp,*values(daily[:23]),*ok,row["status"]]


def run(env,url):
    received={}
    with login(env,url,"admin") as c:
        for queue in ("todo","blocked"):
            params=dict(release_id=RELEASE,queue=queue)
            doc=expect(c.get(PATH,params=params))
            assert doc["counts"]=={"todo":1,"blocked":6}
            assert doc["total"]==doc["counts"][queue]
            for card in doc["items"]:
                assert "days" not in card and "terms" not in card and "sources" not in card
                key=card["group_key"]
                detail=expect(c.get(PATH+"/"+key,params=params))
                assert len(detail["terms"])==card["term_count"]
                assert sum(cents(r["spend"]) for r in detail["terms"])==cents(card["spend"])
                assert "batch_id" not in str(detail) and "source_digest" not in str(detail)
                if queue=="todo":
                    todo=key
                    assert card["status"]=="observe" and card["clicks"]==17 and cents(card["spend"])==2885
                    assert detail["has_changes"] and len(detail["examples"])==2 and detail["citations"]
                    assert all("已手动暂停" in r["source"] for r in detail["terms"])
                    assert "清单" in detail["summary"]
                for w in detail["terms"]:
                    assert w["term"] not in received
                    received[w["term"]]=[int(card["group_id"])-814000000,*check_row(w)]
        assert received=={n:list(row) for n,row in zip(NAMES,CASES,strict=True)}
        focus=expect(c.get(PATH,params=dict(release_id=RELEASE,focus=todo)))
        assert focus["items"][0]["group_key"]==todo and focus["queue"]=="todo"
        search=base64.urlsafe_b64encode(b"bathtub").decode().rstrip("=")
        assert expect(c.get(PATH,params=dict(q=search)))["items"][0]["term_count"]==1
        for query in ("queue=bad","q=!!!","cursor=fff","limit=10"):
            result=c.get(PATH+"?"+query)
            assert result.status_code==422,(query,result.status_code)
        # BusinessScope rejects duplicates before FastAPI parameter validation.
        assert c.get(PATH+"?queue=todo&queue=blocked").status_code==403
        assert c.get(PATH,params={"release_id":RELEASE+1}).status_code==409
        assert c.post(PATH,json={}).status_code in (403,405)
    with login(env,url,"operator") as c:
        assert not expect(c.get(PATH))["total"]
        assert c.get(PATH+"/"+todo).status_code==404
        assert c.get(PATH,params={"parent_asin":sorted(env.families)[2]}).status_code==403
        blocked=expect(c.get(PATH,params={"queue":"blocked"}))
        assert blocked["total"] and all(row["parent_asin"]==sorted(env.families)[0] for row in blocked["items"])
    with login(env,url,"viewer") as c:
        assert c.get(PATH).status_code==403 and c.get(PATH+"/"+todo).status_code==403
    with psycopg.connect(env.reader) as db:
        assert db.info.host=='127.0.0.1' and db.info.dbname=='test_m1'
        flags=db.execute("""SELECT relname,relrowsecurity AND relforcerowsecurity,
              has_table_privilege(current_user,c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
            FROM pg_class c WHERE relnamespace='w5'::regnamespace AND relkind='r' AND relname LIKE 'review_%'""").fetchall()
        assert len(flags)==4 and all(ok and not direct for _,ok,direct in flags)
        assert db.execute("SELECT count(*) FROM w5.review_groups").fetchone()==(0,)
    return dict(passed=True,forced=4,groups=6,total=len(received),
                clicks=sum(x[1] for x in received.values()),cents=sum(x[2] for x in received.values()),
                states=dict(Counter(x[-1] for x in received.values())),cases=[received[k] for k in NAMES])
