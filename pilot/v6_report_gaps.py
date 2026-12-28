"""One-off, missing-only recovery of independent US SP, brand and term reports.

Run only on the bound PG host. No scheduler, online endpoint, product release or ad-write
operation is attached to this command. Each report/day has a separate commit.
"""
from __future__ import annotations

import argparse
from datetime import date,timedelta
from decimal import Decimal
import re
import shutil
import os
import time

from v6_ad_cost_check import _products
from v6_annual_coverage import ad_days
from v6_context import current
from v6_deployment import STORE,DATA_RESERVE_MIB,HISTORY_LIMIT_MIB
from v6_lingxing_read import Reader, CAMPAIGN, GROUP, business, clean_keys, verify_filter
from v6_lingxing_pg import receipt
from lx_contract import strict_loads
from v6_metrics import PT,InvalidEvidence
from v6_pc_capture import _scope
from v6_release import require
from v6_store import canonical,digest
import v6_mcp_brand as brand
import v6_mcp_product as sp

_TABLES={"sp":"product_day_batch","brand":"brand_day_batch"}
_FEEDS=(*_TABLES,"terms")
MIB=2**20


def _stamp(db):
    return db.execute("SELECT clock_timestamp()").fetchone()[0]


def _capacity(db):
    if os.environ.get("RUIYI_LX_MCP_CREDENTIAL")=="lingxing_mcp_key":
        require(os.name=="posix" and os.path.ismount("/data")
                and shutil.disk_usage("/data").free>=DATA_RESERVE_MIB*MIB,"history_disk_reserve")
    used=db.execute("SELECT pg_database_size(current_database())").fetchone()[0]
    # Stop discretionary work ahead of the hourly collectors.
    require(type(used) is int and 0<used<HISTORY_LIMIT_MIB*MIB,"history_near_capacity")


def _validate(ctx,scope,key,day,now):
    require(key in _FEEDS and type(day) is date and ctx["stage"]=="preview"
            and ctx["store_id"].lower()==STORE and scope[:2]==(ctx["store_id"],ctx["sid"]),
            "store_not_authorized")
    today=now.astimezone(PT).date()
    require(ctx["closed_through"] and 3<=(today-day).days<=365
            and ctx["first"]<=day<=ctx["closed_through"] and day in ctx["batches"],
            "outside_missing_day_window")
    return today


def _absent(db,scope,key,day):
    # The new column must exist before any external request. A damaged
    # existing seal, including an empty report, is never a missing receipt.
    table=_TABLES[key]
    return db.execute(f"""SELECT count(*),count(recovered)
        FROM lx_source.{table} WHERE store_id=%s AND sid=%s AND profile_id=%s AND report_day=%s""",
        (*scope,day)).fetchone()==(0,0)


def _control(db,ctx,key,day,*,cross_check=False):
    _,product=_products(db,ctx,day)
    fields=("ads_sp_cost",) if key=="sp" else ("shared_ads_sb_cost","shared_ads_sbv_cost")
    require(all(isinstance(product.get(k),Decimal) and product[k].is_finite() and product[k]>=0
                for k in fields),"missing_product_cost")
    # A confirmed product zero only permits a separate positive ad check.
    # Missing, negative or non-finite components never qualify.
    value=sum(product[k] for k in fields)
    require(value>0 or cross_check is True,"no_positive_cost_control")
    return value


def _verify(db,ctx,scope,key,day,pages,saved):
    is_brand=key=="brand"
    report=sp.selected(db,ctx,scope[2],day,day,brand=is_brand).get(day)
    trace=[[sp._instant(stamp),params,digest(body)] for stamp,params,body,_ in pages]
    expected=sp._identity(scope,day,trace,brand.CAMPAIGN if is_brand else sp.AD_PRODUCT)
    require(report and report["capture_id"]==expected and report["row_count"]==saved["rows"]
            and report["first_seen"]==pages[0][0] and report["last_seen"]==pages[-1][0]
            and report["active_rows"]==saved["active"],"history_projection_mismatch")
    return report


def _control_header(scope,day,key,reader):
    """Check another aggregation of this day, not a second copy of the detail.

    SP product detail is compared to the campaign total. SB+SBV campaign
    detail is compared to the combined ad-group total. This response is only
    evidence for the displayed header, never a complete campaign/group list.
    """
    require(key in ("sp","brand"),"invalid_control_scope")
    store,_,profile=scope
    tool=CAMPAIGN if key=="sp" else GROUP
    types=("sp",) if key=="sp" else ("sb","sbv","hsa")
    params=dict(report_date=f"{day} - {day}",profile_ids=[profile],page=1,length=2,
                sort_field="spends",sort_type="desc")
    if key=="sp":
        params.update(ads_type=[["sp"]])
    else:
        params.update(sponsored_type=["sb","sbv"],with_ring=0)
    verify_filter(tool,params,profile)
    raw,_=reader.fetch(tool,params,profile)
    require(type(raw) is bytes and 0<len(raw)<2*MIB,"invalid_control_bytes")
    doc=strict_loads(raw)
    require(isinstance(doc,dict) and type(doc.get("code")) is int and doc["code"]==1 and
            doc.get("success") is True and clean_keys(doc),"invalid_control_response")
    data=doc.get("data")
    rows=business(data,tool,store,profile,day,day)
    require(type(data["code"]) is int and len(rows)==min(2,data["recordsFiltered"])>0
            and len(data["data"])==len(rows)+1 and len({r[1] for r in rows})==len(rows),
            "invalid_control_rows")
    head=data["data"][0]
    require(all(head.get(k) is None for k in ("profile_id","campaign_id","ad_group_id","key"))
            and all(v.get("currency_code") in (None,"USD") and v.get("store_country") in (None,"US")
                    and (v.get("sponsored_type") is None or v["sponsored_type"] in types)
                    for v in (doc,data,head))
            and all(r[4].get("sponsored_type") in types and r[4].get("currency_code") in (None,"USD") for r in rows)
            and all(v.get("report_date") in (None,str(day),params["report_date"]) for v in (doc,data,*data["data"])),
            "invalid_control_scope")
    return tool,params,raw,sp._values(head)


def _confirm(scope,day,key,reader,totals):
    tool,params,raw,check=_control_header(scope,day,key,reader)
    fields=["impressions","clicks","spends","sales","orders"]
    if totals.get("ad_units") is not None and check.get("ad_units") is not None:
        fields.append("ad_units")
    require(totals["spends"]>0 and all(totals[k] is not None and totals[k]==check[k] for k in fields),
            "independent_daily_totals_differ")
    return tool,params,raw,fields


def _term_day(db,scope,day,reader):
    from v6_term_recovery import receive
    lock=f"ruiyi:ad-recovery:{scope[0]}:{scope[2]}:terms:{day}"
    if db.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0))",(lock,)).fetchone()!=(True,):
        return dict(day=str(day),feed="terms",status="busy")
    try:
        plan=recover(db,day,"terms",None)
        if plan["status"] in ("preserved","held"):
            return plan
        ctx=current(db)
        today=_validate(ctx,scope,"terms",day,_stamp(db))
        require(_scope(db)==scope,"store_binding_changed")
        packets=receive(db,scope,day,today,reader) if plan["status"]=="missing_original" else None
        # No reader is available inside the write transaction. A vanished
        # pre-existing original cannot turn into an unplanned network request.
        return recover(db,day,"terms",None,write=True,received=packets)
    finally:
        if not db.closed:
            require(db.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))",
                               (lock,)).fetchone()==(True,),"term_recovery_lock_lost")


def recover(db,day,key,reader,*,write=False,cross_check=False,received=None):
    """Skip any existing day before network access, then verify again before commit."""
    require(db.autocommit and type(write) is bool and type(cross_check) is bool,"autocommit_required")
    with db.transaction():
        scope=_scope(db)
        ctx=current(db)
        now=_stamp(db)
        today=_validate(ctx,scope,key,day,now)
        result=dict(day=str(day),feed=key,version=ctx["release_id"])
        if write and db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                (f"ruiyi:ad-recovery:{scope[0]}:{scope[2]}:{key}:{day}",)).fetchone()!=(True,):
            return dict(result,status="busy")
        status=ad_days(db,ctx,scope,key,[day],now)[day]["state"]
        if status!="missing":
            return dict(result,status="preserved",existing=status)
        _capacity(db)
        if key=="terms":
            from v6_term_recovery import recover as recover_terms
            outcome=recover_terms(db,ctx,scope,day,today,reader,write=write,received=received)
            if outcome["status"]=="committed" or outcome.get("source")=="new":
                _capacity(db)
                latest=current(db)
                require(_scope(db)==scope and latest["batches"].get(day)==ctx["batches"][day]
                        and _validate(latest,scope,key,day,_stamp(db))==today,"recovery_context_changed")
            return dict(result,**outcome)
        expected=_control(db,ctx,key,day,cross_check=cross_check)
        if not write:
            if expected==0:
                return dict(result,status="missing",expected_spend=str(expected),requires_positive_control=True)
            return dict(result,status="missing",expected_spend=str(expected))
        require(_absent(db,scope,key,day),"existing_daily_report")
        source=brand if key=="brand" else sp
        try:
            pages,totals=source.collect(scope,day,reader,lambda:_stamp(db),_recovery=True)
        except InvalidEvidence as exc:
            if expected==0 and str(exc)=="empty_recovery_report":
                raise InvalidEvidence("no_positive_ad_evidence") from None
            raise
        require(pages[0][0].astimezone(PT).date()==today,"business_day_changed")
        if expected==0:
            spend=totals.get("spends")
            require(cross_check and isinstance(spend,Decimal) and spend.is_finite() and spend>0,
                    "no_positive_ad_evidence")
        # A frozen product day may differ from a later independent ad report.
        # Keep the delta and verify against another grouping of the same day.
        control=None
        if expected==0 or totals["spends"]!=expected:
            if not cross_check:
                return dict(result,status="different_spend",expected_spend=str(expected),
                            report_spend=str(totals["spends"]))
            control=_confirm(scope,day,key,reader,totals)
            stamp=_stamp(db)
            require(stamp>=pages[-1][0] and stamp.astimezone(PT).date()==today,"control_clock_changed")
        require(_absent(db,scope,key,day) and _scope(db)==scope,"existing_daily_report")
        require(_stamp(db).astimezone(PT).date()==today,"business_day_changed")
        _capacity(db)
        saved=sp._write(db,scope,day,pages,totals,brand=key=="brand",recovered=True)
        report=_verify(db,ctx,scope,key,day,pages,saved)
        if control:
            tool,params,raw,fields=control
            attrs=dict(kind="daily_spend_check",day=str(day),feed=key,query=params,
                       at=sp._instant(stamp),capture=report["capture_id"],
                       product_batch=ctx["batches"][day],compared_fields=fields,
                       product_spend=str(expected),report_spend=str(totals["spends"]))
            receipt(db,scope[0],"lingxing-mcp",tool,stamp,raw,attrs)
            result.update(control=tool,compared=fields,product_spend=str(expected),
                          spend_delta=str(expected-totals["spends"]))
        _capacity(db)
        latest=current(db)
        require(_scope(db)==scope and latest["batches"].get(day)==ctx["batches"][day]
                and _validate(latest,scope,key,day,_stamp(db))==today,"recovery_context_changed")
        return dict(result,status="committed",rows=saved["rows"],pages=saved["pages"],
                    received=saved["last_seen"],spend=str(totals["spends"]),active=saved["active"])


def run(db,first,last,feeds,*,write=False,cross_check=False):
    require(type(first) is date and type(last) is date and 0<=(last-first).days<7
            and feeds and len(set(feeds))==len(feeds) and set(feeds)<=set(_FEEDS),
            "invalid_history_selection")
    scope=_scope(db)
    ctx=current(db)
    now=_stamp(db)
    for d in (first,last):
        _validate(ctx,scope,feeds[0],d,now)
    # Initialize MCP lazily. Repeating a successful run is PostgreSQL only.
    class LazyReader:
        reader=None
        def fetch(self,*args):
            if self.reader is None:
                self.reader=Reader()
            return self.reader.fetch(*args)
    reader=LazyReader()
    for i in range((last-first).days+1):
        day=last-timedelta(days=i)
        for key in feeds:
            # Only an explicit read transport failure is retryable. All PG
            # locks have been released by this point. Each retry rechecks
            # today's PT boundary, existing receipts and capacity before I/O.
            for delay in (30,90,None):
                try:
                    if key=="terms" and write:
                        result=_term_day(db,scope,day,reader)
                    else:
                        result=recover(db,day,key,reader,write=write,cross_check=cross_check)
                    break
                except InvalidEvidence as exc:
                    safe=str(exc)
                    if write and safe=="mcp_connection_failed" and delay and not db.closed:
                        yield dict(day=str(day),feed=key,status="retry",reason=safe,wait_seconds=delay)
                        time.sleep(delay)
                        reader=LazyReader()
                        continue
                    result=dict(day=str(day),feed=key,status="held",
                                reason=safe if re.fullmatch("[a-z_]{1,64}",safe) else "invalid_receipt")
                    break
            yield result
            if result["status"] in ("held","busy","different_spend"):
                return
            if result["status"]=="committed":
                time.sleep(2)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first",type=date.fromisoformat,required=True)
    parser.add_argument("--last",type=date.fromisoformat,required=True)
    parser.add_argument("--feeds",nargs="+",choices=_FEEDS,required=True)
    parser.add_argument("--write-missing",action="store_true")
    parser.add_argument("--cross-check",action="store_true",
                        help="Require corroborating ad totals when frozen product spend differs")
    args=parser.parse_args()
    from v6_ad_host import host_connection
    try:
        with host_connection("history") as db:
            if args.write_missing:
                from v6_history_worker import lock
                lock(db)
            for result in run(db,args.first,args.last,args.feeds,write=args.write_missing,cross_check=args.cross_check):
                print(canonical(result),flush=True)
                if result["status"] not in ("missing","missing_original","unsealed","preserved","committed","retry"):
                    return 2
        return 0
    except Exception as exc:
        print(canonical(dict(status="unavailable",error_class=type(exc).__name__)),flush=True)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
