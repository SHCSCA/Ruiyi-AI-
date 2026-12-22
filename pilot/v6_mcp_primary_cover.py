"""Optional, read-only preflight for the test-host MCP advertising reports.

Only skip an equivalent request. Reuse never creates an MCP seal, changes a
primary receipt, or authorizes an ASIN, campaign or group in a business view.
"""
from __future__ import annotations

from datetime import datetime,timedelta,timezone
import os
import re

from psycopg import Error as DatabaseError
from psycopg.pq import TransactionStatus

from lx_collect_routes import Job
from lx_contract import V3_VERSION
import v6_ad_routes as ads
from v6_deployment import DATABASE,DEPLOYMENT,ENV,REPORT_LIMIT_MIB,STORE
import v6_focus as focus
from v6_focus_release import head
from v6_lingxing_read import AD_PRODUCT,TERM,request
from v6_mcp_product import parameters
from v6_metrics import InvalidEvidence,PT,VERSION
from v6_pc_capture import _scope
from v6_pc_direct import LOGIN
from v6_read import snapshot
from v6_store import canonical,digest,scope_of


_HASH=re.compile(r"[0-9a-f]{64}")
_VERSION=VERSION+"+"+V3_VERSION
_HOST="""
    SELECT current_setting('application_name')='ruiyi-ads-reports'
       AND current_setting('transaction_read_only')='on'
       AND current_setting('transaction_isolation')='repeatable read'
       AND current_database()=%s AND current_user=%s AND session_user=current_user
       AND inet_server_addr()=inet_client_addr(), clock_timestamp(),
       pg_database_size(current_database())
"""
# The selector has validated the winning full-account pages, projected count
# and account. Verify the *default* measures for every row, including explicit
# zeroes. Aggregate in PG; do not transfer account-wide labels to the worker.
_KEYS={
    6:"""d.source_report='SP_PRODUCT_AD' AND d.ad_id=d.raw_payload->>'ad_id'
         AND d.child_asin=d.raw_payload->>'asin' AND d.seller_sku=d.raw_payload->>'sku'""",
    10:"""d.source_report='SP_QUERY_WORD' AND d.target_type=%(variant)s
          AND d.target_id=d.raw_payload->>'target_id' AND d.query_raw=d.raw_payload->>'query'
          AND d.match_type=d.raw_payload->>'match_type'
          AND COALESCE(d.raw_payload->>'target_type',d.target_type)=d.target_type""",
}
_MEASURES=" AND ".join(
    f"d.{k}>=0 AND d.{k}=(d.raw_payload->>'{k}')::numeric"
    for k in ("impressions","clicks","cost","orders","sales","units"))
_CHECK="""
    SELECT count(*)=%(rows)s AND COALESCE(bool_and((
      d.captured_at BETWEEN %(first)s AND %(last)s
      AND to_char(d.report_date,'YYYY-MM-DD')=d.raw_payload->>'report_date'
      AND d.campaign_id=d.raw_payload->>'campaign_id' AND d.ad_group_id=d.raw_payload->>'ad_group_id'
      AND d.profile_id=d.raw_payload->>'profile_id'
      AND COALESCE(d.raw_payload->>'sid',d.sid::text)=d.sid::text
      AND COALESCE(d.raw_payload->>'currency_code','USD')='USD'
      AND lower(COALESCE(d.raw_payload->>'sponsored_type','sp'))='sp'
      AND {keys} AND {measures}) IS TRUE),%(rows)s=0)
    FROM v6.{table} d
    WHERE d.store_id=%(store)s AND d.sid=%(sid)s AND d.profile_id=%(profile)s AND d.ad_type='SP'
      AND d.report_date=%(day)s AND d.batch_id=%(batch)s AND d.scope_id=%(scope)s
"""


def _slot(t):
    return t.astimezone(timezone.utc).replace(minute=0,second=0,microsecond=0)


def _sp_only(feed,profile,day):
    if feed==AD_PRODUCT:
        q=parameters(profile,day,1)
        return q["sponsored_type"]==["sp"] and str(q["profile_id"])==profile
    if feed==TERM:
        # The existing TERM request has no advertising-channel predicate.
        # It can return SB/SBV/SD, so a complete SP pair alone cannot replace
        # it. Inspect the real request, never infer this from prior results.
        q=request(TERM,profile,day,day)
        return q.get("sponsored_type")==["sp"] and q.get("profile_ids")==[profile]
    return False


def _verified_sp(db,ctx,scope,now,day,endpoint):
    """All required variants must be fresh original responses for this SP feed."""
    roles={6:("",),10:("keyword","target")}[endpoint]
    path=ads.PRODUCT if endpoint==6 else ads.QUERY
    shop,sid,profile=scope
    refs=ads.select_batches(db,ctx,day,day,profile,[path])
    today=now.astimezone(PT).date()
    accepted=[]
    for role in roles:
        ref=refs.get((day,path,role))
        job=Job(endpoint,sid,str(day),profile,target_type=role)
        expected=dict(scope_of(job.path,job.filters),profile_id=profile)
        if (not ref or (ref.day,ref.endpoint,ref.variant)!=(day,path,role)
                or ref.state not in ads.OK or ref.source!="response" or ref.contract_version!=_VERSION
                or type(ref.rows) is not int or ref.rows<0 or (ref.state=="empty")!=(ref.rows==0)
                or not _HASH.fullmatch(ref.batch_id or "") or ref.scope_id!=digest(canonical(expected))):
            return False
        lo,hi=ref.first_received_at,ref.received_at
        # D-1 needs its first post-close response and D-2 the next PT day's
        # revision. In both cases the current PT date must have been reached.
        if (not all(isinstance(t,datetime) and t.utcoffset() is not None for t in (lo,hi))
                or not lo<=hi<=ctx["published"]<=now
                or not lo.astimezone(PT).date()==hi.astimezone(PT).date()==today
                or ref.reason!=("intraday_as_of_release" if day==today else None)
                or day==today and _slot(lo)!=_slot(now)):
            return False
        accepted.append(ref)
    if len({r.batch_id for r in accepted})!=len(roles):
        return False
    sql=_CHECK.format(table=ads.TABLE[path],keys=_KEYS[endpoint],measures=_MEASURES)
    for ref in accepted:
        params=dict(store=shop,sid=sid,profile=profile,day=day,batch=ref.batch_id,scope=ref.scope_id,
                    rows=ref.rows,first=ref.first_received_at,last=ref.received_at,variant=ref.variant)
        if db.execute(sql,params).fetchone()!=(True,):
            return False
    return True


def covered(db,feed,age):
    """Fail back to the original collector on any uncertain or unavailable proof."""
    if (os.environ.get(ENV)!=DEPLOYMENT or db.info.dbname!=DATABASE or db.info.user!=LOGIN
            or db.autocommit is not True or db.info.transaction_status!=TransactionStatus.IDLE
            or type(age) is not int or age not in (0,1,2) or feed not in (AD_PRODUCT,TERM)):
        return False
    try:
        with snapshot(db):
            local,now,size=db.execute(_HOST,(DATABASE,LOGIN)).fetchone()
            if (local is not True or not isinstance(now,datetime) or now.utcoffset() is None
                    or type(size) is not int or not 0<size<REPORT_LIMIT_MIB*1024**2):
                return False
            scope=_scope(db)
            shop,sid,profile=scope
            today=now.astimezone(PT).date()
            day=today-timedelta(days=age)
            if shop.lower()!=STORE or not _sp_only(feed,profile,day):
                return False
            # The old MCP unit doesn't set the app's global pilot flags.
            # Resolve the sole validated pilot release explicitly and locally.
            ctx=head(db,dict(store_id=shop,sid=sid,stage="preview"))
            if (ctx["release_kind"]!="focus" or ctx["stage"]!="preview"
                    or (ctx["store_id"],ctx["sid"],ctx["scope_id"])!=(shop,sid,focus.data_scope(sid))
                    or ctx["last"]!=today or day not in ctx["batches"]
                    or not _verified_sp(db,ctx,scope,now,day,6 if feed==AD_PRODUCT else 10)):
                return False
            end,=db.execute("SELECT clock_timestamp()").fetchone()
            return now<=end and _slot(now)==_slot(end)
    except (DatabaseError,ImportError,TypeError,ValueError,ArithmeticError,AttributeError,KeyError,IndexError) as exc:
        if db.closed or isinstance(exc,InvalidEvidence) and str(exc)=="mcp_rate_limited":
            raise
        return False
