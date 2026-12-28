"""Replay SP operation fragments through the actual read-only, paginated timeline.

Only the caller's approved release and PG snapshot are used. A campaign event
may be visible through a group without belonging to that group. Report the
source and viewing identities separately. Never serialize raw timeline items.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
import re

import v6_ad_routes as ads
import v6_campaigns as campaigns
import v6_event_context as context
import v6_operation_fragments as fragments
from v6_ad_facts import LEVELS, LOG
from v6_metrics import InvalidEvidence
from v6_store import canonical, digest


_PAGE_SIZE=50
# Join only the day/role actually selected. A later multi-day receipt can
# supersede one day without replacing the rest of an older batch.
_POSITIONS="""
WITH picked AS (
    SELECT * FROM jsonb_to_recordset(%s::jsonb) p(bid text,scope text,day date,role text)
)
SELECT DISTINCT d.event_date_pst,d.batch_id,
       split_part(d.event_id,':',2)::bigint,split_part(d.event_id,':',3)::bigint,
       d.campaign_id,nullif(d.ad_group_id,''),d.object_type,
       CASE WHEN d.object_type='AD_GROUP' THEN d.object_id END
FROM picked p JOIN v6.dwd_ad_operation_timeline d
  ON d.batch_id=p.bid AND d.scope_id=p.scope AND d.event_date_pst=p.day AND d.object_type=p.role
WHERE d.store_id=%s AND d.sid=%s AND d.profile_id=%s AND d.ad_type='SP'
  AND d.event_date_pst BETWEEN %s AND %s AND d.campaign_id=ANY(%s::text[])
"""


def _check(ok):
    if not ok:
        raise InvalidEvidence("invalid_fragment_replay")


def _operation(batch,page,ordinal):
    return digest(canonical(["sp-operation/1",batch,page,ordinal]))


def _members(db,ctx,scope,first,last,refs,targets):
    picked=[dict(bid=b.batch_id,scope=b.scope_id,day=str(b.day),role=LEVELS[b.variant])
            for b in refs if b.state=="captured"]
    wanted={x["campaign_id"] for x in targets}
    positions={}
    groups=defaultdict(set)
    for day,bid,page,num,cid,gid,kind,obj in db.execute(
            _POSITIONS,(canonical(picked),*scope,first,last,sorted(wanted))):
        _check(first<=day<=last and cid in wanted and page>0 and num>0)
        op=_operation(bid,page,num)
        _check(op not in positions)
        positions[op]=(day,cid,gid,kind,obj)
        # An AD_GROUP action sometimes carries its identity in object_id.
        # Do not reinterpret a campaign, keyword or target ID as a group ID.
        known=gid or (obj if kind=="AD_GROUP" else None)
        if known and re.fullmatch(ads.ID,known):
            groups[cid].add(known)
    return positions,groups


def _directory_group(db,ctx,scope,first,last,cid):
    opts=campaigns.Options(store_id=scope[0],release_id=ctx["release_id"],profile_id=scope[2],
                           campaign_id=cid,ad_type="SP",start_date=first,end_date=last,page_size=1)
    result=campaigns.directory(db,"groups",opts)
    meta=result["meta"]
    _check(all(meta[k]==ctx[k] for k in ("store_id","stage","release_id")) and
           meta["start_date"]==str(first) and meta["end_date"]==str(last) and
           meta["profile_id"]==scope[2] and meta["campaign_id"]==cid and
           meta["level"]=="groups" and meta["ad_type"]=="SP" and
           len(result["items"])==min(result["total"],1))
    if not result["items"]:
        return None
    r=result["items"][0]
    _check(r["campaign_id"]==cid and r["profile_id"]==scope[2] and r["ad_type"]=="SP" and
           re.fullmatch(ads.ID,r["ad_group_id"]))
    return r["ad_group_id"]


def _route(source,positions,groups,directory):
    cid,logged=source["campaign_id"],source["ad_group_id"]
    evidence=positions.get(source["operation_key"])
    if not evidence:
        return None,"no_selected_projection"
    day,campaign,group,kind,obj=evidence
    _check((day,campaign,group)==(source["day"],cid,logged))
    if logged:
        return logged,"log_group"
    if kind=="AD_GROUP" and obj and re.fullmatch(ads.ID,obj):
        return obj,"group_object"
    if kind not in ("CAMPAIGN","NEGATIVE_KEYWORD","NEGATIVE_TARGET"):
        return None,"group_not_identified"
    if groups.get(cid):
        return min(groups[cid]),"campaign_via_log_group"
    via=directory(cid)
    return (via,"campaign_via_directory") if via else (None,"no_existing_group")


def _observe(item,expected,records):
    parsed=context._POSITION.fullmatch(item["event_id"])
    _check(parsed and parsed[1]==item["batch_id"])
    op=_operation(parsed[1],int(parsed[2]),int(parsed[3]))
    if op not in expected:
        return
    extra=item.get("source_context") or {}
    for key in expected[op]:
        ref,record=records[key]
        _check(item["day"]==ref["day"])
        record["projected_fields"]+=1
        if extra.get("oversized") or extra.get("truncated"):
            record["limited_fields"]+=1
    seen=set()
    for value in extra.get("before_only",[]):
        index,code=value["source_index"],value["code"]
        if value["code_truncated"] or value["value_truncated"]:
            continue
        key=digest(canonical(["sp-before-only/1",op,index,code]))
        if key not in expected[op]:
            continue
        _check(key not in seen)
        seen.add(key)
        ref,record=records[key]
        if not isinstance(value["value"],str) or value["value"].strip()!=ref["before_value"]:
            record["mismatches"]+=1
        else:
            record["appearances"]+=1


def _pages(db,ctx,scope,first,last,refs,cid,gid,expected,records):
    q=ads.Scope(first,last,scope[2],cid,gid,scope[0],ctx["release_id"])
    selected=set()
    page=1
    total=None
    while True:
        result=ads._timeline(db,ctx,q,refs,page,_PAGE_SIZE,
                             include_campaign=True,object_type=None,action_type=None)
        if total is None:
            total=result["total"]
        rows=result["items"]
        _check(result["page"]==page and result["page_size"]==_PAGE_SIZE and result["total"]==total and
               len(rows)==max(0,min(total-len(selected),_PAGE_SIZE)) and
               result["has_more"]==(total>page*_PAGE_SIZE))
        for row in rows:
            _check(row["event_id"] not in selected)
            selected.add(row["event_id"])
        context.annotate(db,ctx,q,refs,rows)
        for row in rows:
            _observe(row,expected,records)
        if not result["has_more"]:
            _check(len(selected)==total)
            return page
        page+=1


def _replay(db,ctx,scope,first,last):
    _check(type(first) is date and type(last) is date and 0<=(last-first).days<15)
    proof=fragments.audit(db,ctx,scope,first,last)
    wanted=proof["items"]
    refs=ads.select_batches(db,ctx,first,last,scope[2],[LOG])
    _check(len(refs)==proof["expected_slots"] and dict(Counter(r.state for r in refs.values()))==proof["source_states"])
    refs=sorted(refs.values(),key=lambda r:(r.day,r.endpoint,r.variant))
    positions,groups=_members(db,ctx,scope,first,last,refs,wanted) if wanted else ({},{})
    directories={}
    def directory(cid):
        if cid not in directories:
            directories[cid]=_directory_group(db,ctx,scope,first,last,cid)
        return directories[cid]

    records={}
    queries=defaultdict(lambda:defaultdict(set))
    for ref in wanted:
        group,route=_route(ref,positions,groups,directory)
        op,key,cid=ref["operation_key"],ref["fragment_key"],ref["campaign_id"]
        _check(key not in records)
        row=dict(day=ref["day"],campaign_id=cid,source_ad_group_id=ref["ad_group_id"],
                 via_ad_group_id=group,route=route,operation_key=op,fragment_key=key,
                 projected_fields=0,appearances=0,mismatches=0,limited_fields=0)
        records[key]=ref,row
        if group:
            queries[cid,group][op].add(key)

    pages=0
    for (cid,gid),expected in queries.items():
        pages+=_pages(db,ctx,scope,first,last,refs,cid,gid,expected,records)
    rows=[x[1] for x in records.values()]
    for r in rows:
        if not r["via_ad_group_id"]:
            status="no_route"
        elif r["mismatches"]:
            status="mismatch"
        elif not r["projected_fields"]:
            status="not_on_timeline"
        elif r["appearances"]==r["projected_fields"]:
            status="visible"
        elif r["appearances"]:
            status="inconsistent"
        elif r["limited_fields"]:
            status="limited"
        else:
            status="context_missing"
        r["status"]=status
    visible=[r for r in rows if r["status"]=="visible"]
    unresolved={r["operation_key"] for r in rows if r["status"]!="visible"}
    _check(len(rows)==proof["fragments"] and len({r["operation_key"] for r in rows})==proof["operations"])
    return dict(first=first,last=last,operations=proof["operations"],fragments=len(rows),
                visible=len(visible),unresolved=len(rows)-len(visible),
                operations_fully_visible=proof["operations"]-len(unresolved),
                without_source_group=sum(r["source_ad_group_id"] is None for r in rows),
                no_route=sum(r["status"]=="no_route" for r in rows),
                repeated_fragments=sum(r["appearances"]>1 for r in rows),
                extra_appearances=sum(max(0,r["appearances"]-1) for r in rows),
                timelines=len(queries),pages=pages,items=rows)


def replay(db,ctx,scope,first,last):
    """Call in the same read-only snapshot as current() and bound(). Dates are inclusive."""
    try:
        return _replay(db,ctx,scope,first,last)
    except Exception:
        raise InvalidEvidence("fragment_replay_unavailable") from None
