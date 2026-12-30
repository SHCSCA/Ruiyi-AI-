"""Read only release-bound, authorized reports and group membership for the term calendar."""
from decimal import Decimal

from fastapi import HTTPException

from v6_release import require
from w4_ads_common import DAY_STATES
from w4_ads_scope import params, permitted_members
from w12_term_scope import MASKED


def first_record(s,cid,gid,word,observed):
    """Search the entire published calendar, including dates later than the requested slice.

    Term facts and group rows are published together under the same daily key.
    No reporting filter (metric, window, status, or match type) changes first use.
    """
    args=dict(params(s),cid=cid,gid=gid,word=word,selected=sorted(s.selected),
              allowed=sorted(s.allowed),lo=s.ctx["first"],hi=s.ctx["last"],masked=word==MASKED)
    term="md5(t.term)=md5(%(word)s) AND t.term=%(word)s"
    if s.q.get("mode")=="compare_daily":
        args["word"]=word.strip().lower()
        term="lower(btrim(t.term))=%(word)s"
    fence=""
    if getattr(s,"term_proof_bound",False):
        fence="""AND EXISTS (SELECT FROM w5.term_group_proof b
            WHERE b.store_id=p.store_id AND b.sid=p.sid AND b.marketplace=p.marketplace
              AND b.release_id=p.release_id AND b.pacific_date=p.pacific_date
              AND b.campaign_id=t.campaign_id AND b.group_id=t.group_id
              AND b.asins <@ %(allowed)s::text[] AND b.active_asins && %(selected)s::text[])"""
    row=s.db.execute(f"""SELECT min(p.pacific_date) FROM w5.publish_day p
        JOIN w5.dm_search_term_daily t USING(store_id,sid,marketplace,pacific_date,batch_id)
        JOIN w5.dm_ad_group_daily g USING(store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id)
        WHERE p.store_id=%(store)s AND p.sid=%(sid)s AND p.marketplace=%(market)s
          AND p.release_id=%(release)s AND p.domain='ads' AND p.pacific_date BETWEEN %(lo)s AND %(hi)s
          AND t.campaign_id=%(cid)s AND t.group_id=%(gid)s AND {term}
          AND (t.target_kind='masked_product')=%(masked)s
          AND g.asins <@ %(allowed)s::text[] AND g.active_asins <@ g.asins
          AND g.active_asins && %(selected)s::text[] {fence}""",args).fetchone()
    first=row[0]
    require(first is None or s.ctx["first"]<=first<=s.ctx["last"],"invalid_term_first_day")
    return min(observed | ({first} if first is not None else set()),default=None)


def proofs(s,cid,gid):
    """Neither group spend nor a keyword-only receipt proves an absent word is zero."""
    s.term_proof_bound=False
    tables=s.db.execute("""SELECT to_regclass('w5.term_day_proof') IS NOT NULL
                          AND to_regclass('w5.term_group_proof') IS NOT NULL""").fetchone()
    if tables!=(True,):
        return set(),{}
    args=dict(params(s),cid=cid,gid=gid)
    rows=s.db.execute("""SELECT p.pacific_date,d.complete,g.parents,g.asins,g.active_asins
          FROM w5.publish_day p
          LEFT JOIN w5.term_day_proof d USING(store_id,sid,marketplace,release_id,pacific_date)
          LEFT JOIN w5.term_group_proof g
            ON g.store_id=p.store_id AND g.sid=p.sid AND g.marketplace=p.marketplace
           AND g.release_id=p.release_id AND g.pacific_date=p.pacific_date
           AND g.campaign_id=%(cid)s AND g.group_id=%(gid)s
         WHERE p.store_id=%(store)s AND p.sid=%(sid)s AND p.marketplace=%(market)s
           AND p.release_id=%(release)s AND p.domain='ads'
           AND p.pacific_date BETWEEN %(first)s AND %(last)s""",args)
    reports,ownership,seen=set(),{},set()
    for day,complete,parents,asins,active in rows:
        require(day not in seen and s.dates[0]<=day<=s.dates[-1],"invalid_term_proof")
        seen.add(day)
        if complete is not None:
            s.term_proof_bound=True
        if complete is True:
            reports.add(day)
        members=frozenset(asins or ())
        selected=frozenset(active or ())
        if (parents and set(parents)<=s.access.parents and selected<=members
                and permitted_members(s.allowed,s.selected,members) and selected & s.selected):
            ownership[day]=members
    return reports,ownership


def label(status,intraday,reason):
    if status=="active":
        return "盘中有触发" if intraday else "有触发"
    if status=="zero_activity":
        return "今日盘中暂无" if intraday else "当日无触发"
    if status=="before_first_seen":
        return "首次出现前"
    return "归属待核" if reason=="unverified_group" else "报表待补采"


def classify(s,cid,gid,word,grouped,asins,evidence):
    """A published observation always wins, including a provider-returned zero."""
    observed={k[3] for k in grouped}
    reports,ownership=evidence
    first=first_record(s,cid,gid,word,observed)
    if not (ownership or s.keyed(cid,gid) or first):
        raise HTTPException(403,"所选时间内无法核实完整的广告组权限。")
    result=dict(first_seen_day=first,counts=dict.fromkeys(DAY_STATES,0),intraday=[])
    classified={}
    if first is None:
        # Unknown, never published and redacted terms cannot acquire a made-up history.
        return result,classified
    for day in s.dates:
        key=(cid,gid,word,day)
        live=day>s.ctx["closed_through"]
        if live:
            result["intraday"].append(day)
        reason=None
        if day in observed:
            status="active"
            if day in ownership:
                asins[key].update(ownership[day])
        else:
            grouped[key]=[]
            if day in ownership:
                asins[key].update(ownership[day])
            if day not in ownership or day not in reports:
                status="missing_report"
                reason="unverified_group" if day not in ownership else "missing_report"
            elif day<first:
                status="before_first_seen"
            else:
                status="zero_activity"
                grouped[key].append(dict(impressions=0,clicks=0,spend=Decimal("0.00"),
                                         orders=0,sales=Decimal("0.00")))
        result["counts"][status]+=1
        classified[day]=dict(day=day,status=status,status_label=label(status,live,reason),
                             intraday=live,first_seen_day=first,missing_reason=reason)
    return result,classified


def coverage(links,states,metrics):
    """Keep unallocated clicks/cost as an independent diagnostic, never a calendar gate."""
    grades={}
    for key,link in links.items():
        state=states.get(key[0],"missing")
        facts=metrics.get(key,[])
        if state=="missing":
            grades[key]=state
            continue
        for field in ("clicks","spend"):
            values=[r.get(field) for r in facts]
            if None in values or sum(values)!=link.facts.get(field):
                grades[key]="partial"
                break
        else:
            grades[key]="ready" if facts else state
    return grades
