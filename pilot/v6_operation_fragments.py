"""Audit unmatched *before* fields in the release-selected OpenAPI SP logs.

The caller supplies a read-only, repeatable PG snapshot.  These are source
fragments, never additional events.  An absent field does not establish a new
amount, a deletion, a reset, or an effective placement adjustment.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
import gzip
import hashlib
import re

from v6_ad_facts import LOG, _clock_index, _pacific, _wall_day
from v6_ad_routes import ID, OK, VARIANTS, select_batches
from v6_deployment import DATABASE, STORE
from v6_lingxing_pg import bound
from v6_metrics import InvalidEvidence
from v6_release import days, product_scope, require
from v6_store import Page, canonical, digest, scope_of, verify_page_rows


_PLACEMENTS = {
    "PLACEMENT_REST_OF_SEARCH": "其余搜索结果",
    "PLACEMENT_PRODUCT_PAGE": "商品详情页",
    "PLACEMENT_TOP": "搜索结果顶部",
    "PLACEMENT_PRODUCT_PAGES": "商品详情页",
    "PLACEMENT_TOP_OF_SEARCH": "搜索结果顶部",
}
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)%?")
_READ_ONLY = """SELECT current_setting('transaction_read_only')='on' AND
                       current_setting('transaction_isolation') IN ('repeatable read','serializable')"""
_PAGES = """
    SELECT b.first_day,b.last_day,b.page_count,b.scope,b.source_kind,
           o.page_no,o.request,o.request_sha256,o.observed_at,o.row_count,o.total,
           o.body_sha256,o.body_gzip,o.gzip_sha256
    FROM v6.sys_batch b JOIN v6.ods_response o USING(batch_id)
    WHERE b.store_id=%s AND b.sid=%s AND b.endpoint=%s AND b.batch_id=%s AND b.scope_id=%s
      AND b.received_at=%s AND b.verified_at BETWEEN b.received_at AND %s
    ORDER BY o.page_no
"""


def _check(valid):
    require(valid, "invalid_operation_evidence")


def _old_values(row):
    """Use the writer's occurrence order, even if a different field changed.

    A matching after slot counts even if its value is null or unchanged. Do
    not shift later before occurrences to pair with an earlier empty slot.
    """
    if row.get("change_type")!="update":
        return
    before,after=row.get("operate_before"),row.get("operate_after")
    _check(isinstance(before,list) and isinstance(after,list))
    for item in (*before,*after):
        _check(isinstance(item,dict) and isinstance(item.get("code"),str) and item["code"].strip())
    matched=Counter(item["code"] for item in after)
    for index,item in enumerate(before,1):
        code=item["code"]
        if matched[code]:
            matched[code]-=1
            continue
        raw=item.get("value")
        if raw is None or isinstance(raw,str) and raw.strip().lower() in ("","null"):
            continue
        yield index,code,raw


def _identifier(value,optional=False):
    if optional and value in (None,""):
        return None
    _check(type(value) in (str,int) and re.fullmatch(ID,str(value)))
    return str(value)


def _read_batch(db,ctx,ref,chosen,profile):
    """Check the full original, even when only part of the range is selected."""
    from v6_sp_log_kinds import matches
    params=(ctx["store_id"],ctx["sid"],LOG,ref.batch_id,ref.scope_id,ref.received_at,ctx["published"])
    records=db.execute(_PAGES,params).fetchall()
    _check(records and len(records)==records[0][2])
    seen=0
    stamps=[]
    wall={}
    for expected,record in enumerate(records,1):
        first,last,pages,scope,kind,no,query,qhash,at,n,total,sha,blob,compressed=record
        _check(record[:5]==records[0][:5] and pages==len(records) and no==expected and
               first<=min(chosen)<=max(chosen)<=last and at<=ref.received_at and
               kind==ref.source and kind in ("response","extracted") and
               digest(canonical(scope))==ref.scope_id and digest(canonical(query))==qhash and
               scope_of(LOG,query)["filters"]==scope["filters"] and
               query["start_date"]==str(first) and query["end_date"]==str(last) and
               query["operate_type"]==ref.variant and query["log_source"]=="all" and
               str(query["sponsored_type"]).lower()=="sp" and str(query["sid"])==str(ctx["sid"]) and
               ("profile_id" not in query or str(query["profile_id"])==profile) and
               total==ref.rows and hashlib.sha256(blob).digest()==compressed)
        page=Page.parse(dict(request=query,observed=at,records=n,sha256=sha),gzip.decompress(blob))
        _check(page.extracted==(kind=="extracted") and str(page.envelope.get("total",total))==str(total))
        verify_page_rows(db,ref.batch_id,no,page,n)
        if no==1:
            wall=_clock_index(db,ref.batch_id,LOG,scope["filters"],first,last)
            _check(not wall or kind=="response" and pages==8 and total==7719)
        stamps.append(at)
        seen+=n
        for ordinal,row in enumerate(page.data,1):
            if (no,ordinal) in wall:
                day=_wall_day(row,at,ctx["sid"],wall.pop((no,ordinal)))
            else:
                when=_pacific(row["operate_time"])
                _check(when<=at)
                day=when.date()
            _check(first<=day<=last and str(row["profile_id"])==profile and
                   matches(row,ref.variant) and row["sponsored_type"].lower()=="sp")
            if day in chosen:
                yield chosen[day],no,ordinal,row
    _check(not wall and seen==ref.rows and max(stamps)==ref.received_at and min(stamps)==ref.first_received_at)


def _audit(db,ctx,scope,first,last):
    _check(db.info.dbname==DATABASE and db.execute(_READ_ONLY).fetchone()==(True,))
    _check(ctx["store_id"].lower()==STORE and ctx["stage"]=="preview" and
           ctx["scope_id"]==product_scope(ctx["sid"]) and
           type(ctx["release_id"]) is int and ctx["release_id"]>0 and
           scope[:2]==(ctx["store_id"],ctx["sid"]) and scope==bound(db))
    _check(type(first) is date and type(last) is date and ctx["first"]<=first<=last<=ctx["last"]
           and (last-first).days<366)
    dates=days(first,last)
    refs=select_batches(db,ctx,first,last,scope[2],[LOG])
    _check(set(refs)=={(d,LOG,v) for d in dates for v in VARIANTS[LOG]})
    chosen=defaultdict(dict)
    states=Counter()
    for slot,ref in refs.items():
        _check((ref.day,ref.endpoint,ref.variant)==slot and
               ref.state in (*OK,"missing","unprojected","conflict","intraday_only"))
        states[ref.state]+=1
        if ref.state not in OK:
            continue
        _check(ref.batch_id and ref.scope_id and ref.received_at<=ctx["published"] and
               ref.rows>=0 and (ref.rows==0)==(ref.state=="empty"))
        positions=chosen[ref.batch_id]
        if positions:
            first_ref=next(iter(positions.values()))
            _check((ref.variant,ref.source,ref.state,ref.rows,ref.scope_id,ref.received_at,ref.first_received_at)==
                   (first_ref.variant,first_ref.source,first_ref.state,first_ref.rows,first_ref.scope_id,
                    first_ref.received_at,first_ref.first_received_at))
        _check(ref.day not in positions)
        positions[ref.day]=ref

    items=[]
    source_rows=unlisted=non_numeric=0
    for bid,positions in chosen.items():
        batch=next(iter(positions.values()))
        for ref,no,ordinal,row in _read_batch(db,ctx,batch,positions,scope[2]):
            source_rows+=1
            for index,code,value in _old_values(row):
                if code not in _PLACEMENTS:
                    unlisted+=1
                    continue
                old=str(value).strip() if type(value) in (str,int,Decimal) else ""
                if len(old)>64 or not _NUMBER.fullmatch(old):
                    non_numeric+=1
                    continue
                # Hash source coordinates rather than object names or values.
                # Repeated fields remain distinct within an operation, and
                # multiple projections of a row never multiply the fragments.
                op=digest(canonical(["sp-operation/1",bid,no,ordinal]))
                key=digest(canonical(["sp-before-only/1",op,index,code]))
                items.append(dict(day=ref.day,operation_key=op,fragment_key=key,
                                  campaign_id=_identifier(row["campaign_id"]),
                                  ad_group_id=_identifier(row.get("ad_group_id"),optional=True),
                                  field=code,placement=_PLACEMENTS[code],before_value=old,after_value=None,
                                  status="before_only",source=ref.source,
                                  intraday=ref.reason=="intraday_as_of_release"))
    _check(len({x["fragment_key"] for x in items})==len(items))
    items.sort(key=lambda r:(r["day"],r["operation_key"],r["fragment_key"]),reverse=True)
    return dict(first=first,last=last,expected_slots=len(refs),source_states=dict(states),
                checked_batches=len(chosen),selected_rows=source_rows,
                operations=len({x["operation_key"] for x in items}),fragments=len(items),
                by_field=dict(Counter(x["field"] for x in items)),
                other_unpaired_fields=unlisted,non_numeric_placements=non_numeric,items=items)


def audit(db,ctx,scope,first=None,last=None):
    """Run with v6_read.snapshot(db), current(db, ...), bound(db) and date bounds."""
    try:
        return _audit(db,ctx,scope,ctx["first"] if first is None else first,ctx["last"] if last is None else last)
    except Exception:
        # Fail the entire inspection, never show a partial count as complete
        # or forward raw rows, provider diagnostics, batch keys or account IDs.
        raise InvalidEvidence("operation_fragment_audit_unavailable") from None
