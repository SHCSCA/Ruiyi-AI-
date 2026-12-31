"""Black-box S1 acceptance via real W3 sessions and the two new read surfaces."""
from datetime import datetime
from decimal import Decimal as D
from hashlib import sha256
import json

import psycopg
from http_checks import A, login, expect
from seed import RELEASE, STORE
from s1_fixture import GROUP, HISTORY, CASES, CID, DAY, DROP, RISE, SECOND, FLAT, TIMES

LIST=A+"incidents"
ADS="/api/v2/ads/campaigns/"


def query(env,days=14,**extra):
    return dict(start_date=str(env.day-days*DAY),end_date=str(env.day),release_id=RELEASE,ad_type="SP",**extra)


def path(key):
    return ADS+CID[key]+"/timeline"


def legacy(env,url):
    with login(env,url,"admin") as c:
        assert c.get("/workbench-next").status_code==200
        ctx=expect(c.get("/api/v2/operations/context"))
        assert ctx["release_id"]==RELEASE
        summary=expect(c.get(A+"summary"))
        assert summary["enabled"] and summary["counts"]["pending"]==6
        listing=expect(c.get(LIST))
        item=expect(c.get(LIST+"/"+env.ids[DROP]))
        assert "budget_evidence" not in item and len(item["trend"])==30
        timeline=expect(c.get(path(HISTORY),params=query(env,group_id=GROUP[HISTORY])))
        assert "control_summary" not in timeline and timeline["items"]
        return dict(passed=True,release=ctx["release_id"],legacy_items=listing["total"],
                    original_id=item["public_id"],timeline_rows=timeline["total"],trend=len(item["trend"]))


def receipts(env,url,archive):
    # This local file contains anonymized snapshots. Do not connect to the current application.
    original=json.loads(archive.read_bytes())
    ids={item["ref"]:item["id"] for item in original["before"]["previous_six"]}
    doc=archive.with_name("w19-budget-evidence.json")
    readings=json.loads(doc.read_bytes())["checks"]["per_id"]
    examples=[]
    with login(env,url,"admin") as c:
        report=expect(c.get(LIST,params=dict(sort="priority",page_size="5")))
        counts=report["counts"]
        assert (counts["pending"],counts["urgent"],counts["budget_rising"])==(6,4,2)
        assert report["total"]==6 and len(report["items"])==5
        rest=expect(c.get(LIST,params=dict(sort="priority",page_size="5",page="2")))
        assert len(rest["items"])==1
        items=report["items"]+rest["items"]
        assert [r["public_id"] for r in items[:3]]==[env.ids[k] for k in (RISE,SECOND,DROP)]
        severity=expect(c.get(LIST,params=dict(sort="severity")))
        assert [r["severity"] for r in severity["items"]]==["P0"]*4+["P1"]*2
        rising=expect(c.get(LIST,params=dict(rising_only=1,sort="priority")))
        assert rising["total"]==2 and rising["items"]==items[:2]
        assert expect(c.get(LIST,params=dict(severity="P0",rising_only=1)))["total"]==0
        for k,*_ in CASES[:-1]:
            pid=env.ids[k]
            detail=expect(c.get(LIST+"/"+pid))
            ev=detail["budget_evidence"]
            assert ev==next(r["budget_evidence"] for r in items if r["public_id"]==pid)
            assert len(detail["trend"])==30 and detail["events"]
            assert "proofs" not in detail and "source_digest" not in json.dumps(detail)
            expected=readings[ids[k]]["evidence"]
            for i,point in enumerate([ev["prev"],ev["curr"]]):
                assert point["spend"]==expected[i]["spend"] and point["budget"]==expected[i]["budget"]
                assert point["ratio"]==expected[i]["pct"]+"%"
                assert datetime.fromisoformat(point["at"]).strftime("%H:%M:%S")==TIMES[i]
                assert expected[i]["observed"].endswith(TIMES[i])
            assert D(ev["spend_delta"])==D(expected[1]["spend"])-D(expected[0]["spend"])
            assert D(ev["budget_delta"])==D(expected[1]["budget"])-D(expected[0]["budget"])
            assert not ev["changes_restricted"]
            if k==DROP:
                assert ev["cause_type"]=="budget_drop" and ev["curr"]["ratio"]=="283.0%"
                action,earlier=ev["mid_changes"]
                assert action["in_gap"] and action["source_label"]=="网页手动" and action["verify_status"]=="ok"
                assert not earlier["in_gap"] and earlier["verify_status"]=="warn"
                assert "11 小时 35 分钟" in earlier["verify_text"] and "尚未登记" in ev["schedule_note"]
            elif k in (RISE,SECOND):
                assert ev["cause_type"]=="spend_rising" and "无法预判" in ev["schedule_note"]
            else:
                assert ev["cause_type"]=="spend_flat"
            if k==FLAT:
                assert ev["mid_changes"][0]["source_label"]=="来源待核实"
            if k=="C4B6DCE":
                assert "登记" in ev["schedule_note"]
                if env.day==env.today:
                    assert "$15.00" in ev["schedule_note"],ev["schedule_note"]
            examples.append(dict(case=k,severity=detail["severity"],evidence=ev))
    return dict(passed=True,cases=examples,archive_sha256=sha256(doc.read_bytes()).hexdigest(),
                first_page=5,second_page=1,priority_order=[RISE,SECOND,DROP],rising=2)


def actions(env,url):
    with login(env,url,"admin") as c:
        p=path(HISTORY)
        first=expect(c.get(p,params=query(env,page_size=20)))
        assert first["total"]==22 and len(first["items"])==20
        next_page=expect(c.get(p,params=query(env,page=2,query_id=first["query_id"],page_size=20)))
        assert len(next_page["items"])==2
        summary=first["control_summary"]
        assert summary["current_budget"]=="$1.00" and "分时策略" in summary["current_controller"]
        assert summary["conflict_count"]==1
        filtered=expect(c.get(p,params=query(env,only_conflict="1",action="budget")))
        assert filtered["total"]==1 and len(filtered["items"])==1
        v=filtered["items"][0]["verification"]
        assert v["source_label"]=="网页手动" and v["conflict"] and v["readback"]=="confirmed"
        assert v["readback_at"] and v["override"]["duration_seconds"]==26953
        assert v["override"]["duration"]=="7 小时 29 分钟" and v["override"]["after"]=="$1.00"
        assert v["followup"]==dict(total=16,schedule=14,manual=2,complete=True,mature=False)
        assert "不能" in v["followup_note"] and "净节省" not in v["followup_note"]
        grouped=expect(c.get(p,params=query(env,group_id=GROUP[HISTORY],only_conflict=1)))
        assert grouped["total"]==1
        assert not expect(c.get(p,params=query(env,only_conflict=1,days=5)))["items"]
        state=expect(c.get(p,params=query(env,action="state",only_conflict=1)))
        assert state["total"]==0
        other=expect(c.get(path(FLAT),params=query(env,days=1)))
        assert other["items"][0]["verification"]["source_label"]=="来源待核实"
        assert other["control_summary"]["current_controller"]=="来源待核实"
        assert c.get(p,params=query(env,only_conflict="true")).status_code==422
        return dict(passed=True,case=HISTORY,summary=summary,change=v,pages=[20,2],grouped=True)


def boundaries(env,url):
    with login(env,url,"operator") as c:
        doc=expect(c.get(LIST,params=dict(sort="priority")))
        assert doc["total"]==2 and doc["counts"]["budget_rising"]==1
        assert {r["public_id"] for r in doc["items"]}=={env.ids[DROP],env.ids[SECOND]}
        assert all(not r["budget_evidence"]["changes_restricted"] for r in doc["items"])
        assert expect(c.get(LIST,params=dict(parent_asin=env.owners[RISE])))["total"]==0
        assert c.get(LIST+"/"+env.ids[RISE]).status_code==404
        allowed=expect(c.get(path(DROP),params=query(env,days=3)))
        assert "999.17" not in json.dumps(allowed) and allowed["total"]==2
        assert c.get(path(HISTORY),params=query(env)).status_code in (403,404)
        for opts in (dict(sort="other"),dict(rising_only="yes"),dict(store_id="other")):
            assert c.get(LIST,params=opts).status_code in (403,422)
        assert c.get(LIST+"?sort=priority&sort=severity").status_code in (403,422)
    with login(env,url,"viewer") as c:
        doc=expect(c.get(LIST))
        assert doc["total"]==0 and not doc["counts"]["budget_rising"]
        assert c.get(LIST+"/"+env.ids[RISE]).status_code==404
        assert c.get(path(RISE),params=query(env)).status_code==403
    return dict(passed=True,restricted_items=2,restricted_rising=1,mixed_excluded=True,
                non_ads_items=0,denied_detail=404,denied_timeline=403,invalid_queries=4)
