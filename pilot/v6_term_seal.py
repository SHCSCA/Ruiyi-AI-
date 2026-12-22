"""Seal original, single-day MCP search term pages for one bound US profile.

An unsealed capture can never become the source of the search term report.
All six additive measures are checked against the provider's repeated header.
"""
from __future__ import annotations

from datetime import date, timezone
from pathlib import Path
import re

from lx_contract import strict_loads
from v6_context import binding
from v6_group_rollup import _CAPTURE, _PAGES, _values, _compare
from v6_lingxing_pg import bound
from v6_lingxing_read import business, request, TERM
from v6_metrics import PT,InvalidEvidence
from v6_release import require
from v6_store import canonical,digest

_ITEM = ("store_id,capture_id,page_no,row_no,ad_type,campaign_id,campaign_name,group_id,"
         "group_name,query_raw,target_type,target_text,match_type,target_id,"
         "impressions,clicks,cost,sales,orders,units,cpc,acos,roas")
_BATCH = ("store_id,sid,profile_id,capture_id,report_day,first_seen,last_seen,"
          "row_count,page_count,manifest_sha256,sheet_totals")
_CHANNELS={"sp":"SP","sb":"SB","hsa":"SB","sbv":"SB","sd":"SD"}


def install(db):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('lx_source.term_schema',0))")
        db.execute(Path(__file__).with_suffix(".sql").read_text("utf8"))


def _item(store,key,page,record):
    ordinal,_,campaign,group,x=record
    kind=x['ads_object']
    target=x.get('keyword_id' if kind=='keyword' else 'target_id')
    text=(x.get('keyword_text') if kind=='keyword' else x.get('target_text')) or x.get('targeting_text')
    match=x.get('match_type') or x.get('target_match_type')
    require(all(v is None or isinstance(v,str) for v in
                (x.get("campaign_name"),x.get("ad_group_name"),text,match))
            and x.get('currency_code') in (None,'USD') and isinstance(x.get("key"),str)
            and bool(x["key"]) and len(x["query"])<=2048, "invalid_term_metadata")
    return (store,key,page,ordinal,_CHANNELS[x["sponsored_type"]],campaign,x.get('campaign_name'),
            group,x.get('ad_group_name'),x['query'],kind,text,match,str(target),*_values(x).values())


def _verify(scope,day,key,cap,pages):
    require(cap is not None,"missing_term_capture")
    store,sid,profile=scope
    filters,status,count,n,first,last,valid,stored=cap
    expected=request(TERM,profile,day,day)
    del expected["page"]
    require(valid and canonical(filters)==canonical(expected) and count==stored
            and n==max(1,(count+199)//200) and status==("checked" if count else "empty")
            and first<=last and day<=first.astimezone(PT).date()==last.astimezone(PT).date(),
            "invalid_term_capture")
    details,summaries,parts,hashes=[],[],[],[]
    seen,row_ids,keys=set(),set(),set()
    for no,size,oid,content,sha,at,attrs,exact,index in pages:
        stamp=at.astimezone(timezone.utc).isoformat()
        require(no==len(parts)+1 and no<=n and size==min(count-len(details),200)
                and first<=at<=last and (no!=1 or first==at) and (no!=n or last==at)
                and (not hashes or hashes[-1][0]<=stamp)
                and attrs==dict(query=dict(filters,page=no),at=stamp)
                and digest(content)==sha and digest(canonical([store,'lingxing-mcp',TERM,sha,attrs]))==oid
                and exact is True and size==len(index),"invalid_term_page")
        body=strict_loads(content)
        require(isinstance(body,dict) and body.get("success") is True and
                type(body.get('code')) is int and body['code']==1, "invalid_term_envelope")
        data=body["data"]
        require(isinstance(data,dict) and isinstance(data.get("data"),list)
                and all(isinstance(v,dict) and v.get("report_date") in (None,str(day),filters["report_date"])
                        and v.get("currency_code") in (None,"USD") for v in (body,data,*data["data"])),
                "term_report_scope_mismatch")
        rows=business(data,TERM,store,profile,day,day)
        raw=data["data"]
        require(type(data['code']) is int and len(rows)==size and data['recordsFiltered']==count and
                (len(raw)==size+1 or not raw and count==0), "bad_term_page_count")
        if raw:
            require(all(raw[0].get(k) is None for k in ('profile_id','key','campaign_id','ad_group_id','query')),
                    "bad_term_summary")
            summaries.append(_values(raw[0]))
        for num,(rec,projection) in enumerate(zip(rows,index,strict=True),2):
            seq,ident,_,_,x=rec
            require(seq==num and list(rec[:4])==projection and ident not in seen
                    and x['record_id'] not in row_ids and x['key'] not in keys
                    and x.get('report_date') in (None,str(day),filters['report_date']),
                    "non_unique_term_record")
            seen.add(ident)
            row_ids.add(x['record_id'])
            keys.add(x['key'])
            details.append(_item(store,key,no,rec))
        parts.append([no,oid,size])
        hashes.append([stamp,sha])
    require(len(parts)==n and len(details)==count and key==digest(canonical([*scope,TERM,filters,hashes])),
            "invalid_term_manifest")
    verdict,totals,diff=_compare(details,summaries)
    require(verdict in ("matched","empty") and not diff,"term_totals_not_matched")
    manifest=digest(canonical([*scope,key,str(day),parts]))
    return details,(*scope,key,day,first,last,count,n,manifest,summaries[0] if summaries else {})


def seal(db,scope,day,key,*,pagewise=False):
    from contextlib import ExitStack
    from psycopg.pq import TransactionStatus
    require(db.info.transaction_status==TransactionStatus.INTRANS,"capture_transaction_required")
    require(type(day) is date and isinstance(key,str) and re.fullmatch("[a-f0-9]{64}",key),"invalid_term_selection")
    with db.transaction(),ExitStack() as resources:
        ctx=binding(db)
        require(scope==bound(db) and scope[:2]==(ctx['store_id'],ctx['sid']) and ctx['stage']=='preview',
                'store_not_authorized')
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("term:"+key,))
        cap=db.execute(_CAPTURE,(*scope,key,TERM,day,day)).fetchone()
        if pagewise:
            # Fetch one original at a time. A multi-page result can exceed
            # the PC role's transaction idle timeout while crossing the link.
            cursor=resources.enter_context(db.cursor(name="term_replay_"+key[:32]))
            cursor.itersize=1
            cursor.execute(_PAGES,(scope[0],key,TERM))
            pages=cursor
        else:
            pages=db.execute(_PAGES,(scope[0],key,TERM))
        try:
            facts,meta=_verify(scope,day,key,cap,pages)
        except InvalidEvidence:
            raise
        except (ValueError,KeyError,IndexError,TypeError,ArithmeticError):
            raise InvalidEvidence("invalid_term_report") from None
        added=db.execute(f"""INSERT INTO lx_source.term_batch({_BATCH})
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)
               ON CONFLICT(store_id,capture_id) DO NOTHING RETURNING capture_id""",
               (*meta[:-1],canonical(meta[-1]))).fetchone()
        if added and facts:
            with db.cursor().copy(f"COPY lx_source.term_item({_ITEM}) FROM STDIN") as dst:
                for row in facts:
                    dst.write_row(row)
        args=(scope[0],key)
        head=db.execute(f"SELECT {_BATCH} FROM lx_source.term_batch WHERE store_id=%s AND capture_id=%s",args).fetchone()
        got=db.execute(f"""SELECT {_ITEM} FROM lx_source.term_item
                           WHERE store_id=%s AND capture_id=%s ORDER BY page_no,row_no""",args).fetchall()
        require(head==meta and facts==got,"term_projection_mismatch")
        return dict(day=str(day),rows=len(facts),pages=cap[3],verified=True,reused=not added)
