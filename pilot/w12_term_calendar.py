"""Classify sparse approved search terms without imputing days outside the pilot's evidence."""
from datetime import timedelta
from decimal import Decimal

from w4_ads_scope import params


def first_record(s,cid,gid,word,observed):
    """Earlier observations must be from the exact same release and authorised product selection."""
    first=min(observed)
    if s.ctx.get("first",s.dates[0])>=s.dates[0]:
        return first
    args=dict(params(s),cid=cid,gid=gid,word=word,selected=sorted(s.selected),
              lo=s.ctx["first"],hi=s.dates[0]-timedelta(days=1),match=s.q.get("match_type") or "ALL")
    term=("lower(btrim(t.term))=lower(btrim(%(word)s))" if s.q.get("mode")=="compare_daily" else
          "md5(t.term)=md5(%(word)s) AND t.term=%(word)s")
    row=s.db.execute(f"""SELECT min(p.pacific_date) FROM w5.publish_day p
        JOIN w5.dm_search_term_daily t USING(store_id,sid,marketplace,pacific_date,batch_id)
        JOIN w5.dm_ad_group_daily g USING(store_id,sid,marketplace,pacific_date,batch_id,campaign_id,group_id)
        WHERE p.store_id=%(store)s AND p.sid=%(sid)s AND p.marketplace=%(market)s
          AND p.release_id=%(release)s AND p.domain='ads' AND p.pacific_date BETWEEN %(lo)s AND %(hi)s
          AND t.campaign_id=%(cid)s AND t.group_id=%(gid)s AND g.active_asins && %(selected)s::text[]
          AND (%(match)s='ALL' OR %(match)s IN (t.match_type,upper(t.match_type))) AND {term}""",args).fetchone()
    return row[0] or first


def classify(s,cid,gid,word,grouped,states,asins):
    observed={k[3] for k in grouped}
    if not observed:
        return None
    first=first_record(s,cid,gid,word,observed)
    result=dict(first_seen=first,observed=sorted(observed),before_first=[],verified_zero=[],
                unverified=[],intraday=[])
    for day in s.dates:
        if day in observed:
            continue
        if day>s.ctx.get("closed_through",s.dates[-1]):
            result["intraday"].append(day)
            continue
        link=s.links.get((day,cid,gid))
        if link is None or states.get(day) not in ("ready","no_record","empty"):
            result["unverified"].append(day)
            continue
        if day<first:
            result["before_first"].append(day)
            continue
        key=(cid,gid,word,day)
        grouped[key].append(dict(impressions=0,clicks=0,spend=Decimal("0.00"),orders=0,sales=Decimal("0.00")))
        asins[key].update(link.members)
        result["verified_zero"].append(day)
    return result


def coverage(links,states,metrics):
    """Both #10 variants must be complete. Do not infer zero when group clicks or cost are unaccounted."""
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
