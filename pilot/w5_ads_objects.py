"""Offline only. Retain approved narrow #7/8, #27 and #53 facts."""
from collections import defaultdict
from datetime import datetime,timezone
import re
from types import SimpleNamespace

import v6_ad_hours as hourly
from w12_hours import split,publish_issues
import v6_sp_group_references as targets_source
from v6_ad_archive import _negative_query
from v6_ad_routes import Scope, OK, _negative_page_allowed
from v6_focus_negative_days import _calendar
from v6_group_compare import _FIELDS
from v6_metrics import PT,decimal
from v6_native_group_window import _columns
from v6_release import require
from lx_contract import strict_loads
from w4_ads_common import MATCH,values
from w5_ads_offline import _text,_state
from w5_ads_project import WINDOWS,_measures


def targets(writer,s,configs):
    if not configs:
        return
    dates=sorted(configs)
    q=Scope(dates[0],dates[-1],s.profile,None,None,s.scope[0],s.ctx["release_id"])
    result=targets_source._select(s.db,s.ctx,q,dates,{d:{} for d in dates})
    refs={bid:(d,*v) for d,entries in result.items() for bid,v in entries.items() if v[0] in ("keyword","target")}
    info={}
    indexed=defaultdict(dict)
    if refs:
        sql="""
          SELECT o.batch_id,o.page_no,o.row_no,o.raw_payload::text
          FROM v6.ods_record o WHERE o.batch_id=ANY(%s::text[]) AND o.raw_payload->>'profile_id'=%s
           AND o.raw_payload->>'campaign_id'=ANY(%s::text[]) ORDER BY o.batch_id,o.page_no,o.row_no
        """
        for bid,page,n,raw in s.db.execute(sql,(list(refs),s.profile,sorted({k[1] for k in s.links}))):
            d,role,source,pages=refs[bid]
            wire=strict_loads(raw)
            c,g=str(wire.get("campaign_id")),str(wire.get("ad_group_id"))
            if (d,c,g) not in s.links:
                continue
            require(1<=n<=pages[page],"invalid_target_position")
            query=Scope(d,d,s.profile,c,g,s.scope[0],s.ctx["release_id"])
            oid=targets_source._identity(wire,s.ctx["sid"],query,d,targets_source._ROLES[role])
            key=(d,c,g,role,str(oid))
            require(key not in indexed[7],"ambiguous_target")
            for w in WINDOWS:
                line={k:targets_source._metric(wire.get(f),k) for k,f in zip(_FIELDS,_columns(w),strict=True)}
                indexed[w][key]=values(line)
    for d,cfg in configs.items():
        for (c,g),rows in cfg.objects.items():
            if (c,g) not in cfg.permitted or (d,c,g) not in s.links:
                continue
            for ep,raw in rows:
                kind="keyword" if ep==51 else "target"
                key=(d,c,g,kind,str(raw.get("keyword_id" if ep==51 else "target_id")))
                require(key not in info,"duplicate_target_configuration")
                match=str(raw.get("match_type" if ep==51 else "expression_type","")).lower()
                info[key]=(_text(s,raw,kind),match,_state(raw),decimal(raw.get("bid"),"bid",optional=True))
    for key in sorted(info.keys()|indexed[7].keys()):
        d,c,g,role,oid=key
        writer.add("ad_target_day",d,writer.parents(s.links[d,c,g].members),c,g,oid,role,
                   *info.get(key,(None,)*4),key in info,*_measures(indexed,key))


def hours(writer,s):
    # #27 has no source time zone or window. Persist its raw labels only.
    if not s.links:
        return
    first,last=min(k[0] for k in s.links),max(k[0] for k in s.links)
    refs=hourly._headers(s.db,s.ctx,27,first,last,s.profile)
    if last==s.ctx["last"]:
        for c in {c for d,c,g in s.links if d==last}:
            refs.update(hourly._headers(s.db,s.ctx,27,last,last,s.profile,c,live_group=True))
    batches={}
    for ref in refs.values():
        if ref["state"]=="captured":
            batches[ref["batch_id"]]=ref
    for bid,ref in batches.items():
        rows=hourly._rows(s.db,ref,s.profile)
        if ref["state"]!="captured":
            continue
        try:
            rows,blocked=split(rows)
        except hourly.InvalidEvidence:
            continue
        from datetime import date
        d=date.fromisoformat(ref["day"])
        publish_issues(writer,s,refs,d,bid,blocked)
        for _,row in rows:
            c,g=str(row["campaign_id"]),str(row["group_id"])
            key=d,c,g
            if key not in s.links or refs.get((d,s.profile,c),{}).get("batch_id")!=bid:
                continue
            writer.add("ad_group_hour",d,writer.parents(s.links[key].members),c,g,row["hour"],
                       *(row[k] for k in ("impressions","clicks","cost","orders","sales")))


def negatives(writer,s,wide,proofs):
    coverage={}
    for c in {k[1] for k in s.links}:
        dates=sorted({k[0] for k in s.links if k[1]==c})
        q=Scope(dates[0],dates[-1],s.profile,c,None,s.scope[0],s.ctx["release_id"])
        calendar=_calendar(s.db,s.ctx,q,dates)
        for d in dates:
            refs=list(calendar[d].values())
            if not refs:
                continue
            complete=all(r.state in OK for r in refs)
            if d==writer.ctx["last"] and "review_negative_times" in writer.ctx:
                from m3_review_publish import negative_time
                writer.ctx["review_negative_times"][c]=negative_time(d,refs,writer.ctx["published"])
            allowed={r.batch_id:r for r in refs if r.state=="captured"}
            for _,_,g in (k for k in s.links if k[:2]==(d,c)):
                key=(d,c,g)
                coverage[key]=complete
                if not allowed:
                    continue
                request=Scope(d,d,s.profile,c,g,s.scope[0],s.ctx["release_id"])
                query,args=_negative_query(s.ctx,request,refs,(d,c) in wide,"")
                if not query:
                    continue
                statement=query+""" SELECT r.level,r.batch_id,r.object_id,r.observed_at,r.text,r.match_type,
                    r.negative_type,o.raw_payload->>'creation_date'
                    FROM result r LEFT JOIN v6.ods_record o
                      ON (r.batch_id,r.page_no,r.row_no)=(o.batch_id,o.page_no,o.row_no)
                    WHERE lower(r.state)='enabled' ORDER BY r.level,r.object_id"""
                for level,bid,obj,seen,text,match,kind,stamp in s.db.execute(statement,args):
                    require((level=="group" or (d,c) in wide and level=="campaign") and bid in allowed
                            and _negative_page_allowed(request,allowed[bid],seen),"unapproved_negative")
                    created=None
                    if stamp and re.fullmatch("[0-9]{13}",stamp):
                        t=datetime.fromtimestamp(int(stamp)/1000,tz=timezone.utc)
                        if t<=seen:
                            created=t
                    target=kind in ("negativeAsin","target")
                    label="否定商品" if target else MATCH.get(str(match).replace("_","").lower())
                    source,effective=proofs.origin(d,c,g if level=="group" else "",obj,seen)
                    parents=wide[d,c] if level=="campaign" else writer.parents(s.links[key].members)
                    writer.add("ad_negative_day",d,parents,c,g,level,str(obj),s.clean(text),label,
                               "否定商品" if target else "否定关键词",source,effective,created,seen)
    return coverage
