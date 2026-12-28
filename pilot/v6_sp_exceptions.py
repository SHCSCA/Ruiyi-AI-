"""Attach an extracted, ASIN-only follow-up to an existing SP cost disagreement.

The follow-up is evidence for a past discrepancy, never a daily performance
report. Nothing here updates product or ad amounts, queues or releases.
"""
from datetime import date,datetime,timezone
from decimal import Decimal
from itertools import groupby
import re

from psycopg.pq import TransactionStatus
from v6_ad_cost_check import _products
from v6_context import current
from v6_deployment import STORE
from v6_lingxing_pg import bound,receipt
from v6_mcp_product import selected
from v6_metrics import PT
from v6_release import require
from v6_store import canonical
from lx_contract import strict_loads
from v6_lingxing_read import clean_keys

NAME="product_sp_comparison_extract_v1"
SOURCE="query_product_performance_asin_lists"


def _money(value):
    require(type(value) is str and re.fullmatch(r"[0-9]{1,20}(?:\.[0-9]{1,18})?",value),
            "invalid_confirmation_amount")
    return Decimal(value)


def _parse(items,now):
    require(isinstance(items,list) and 0<len(items)<=500,"invalid_confirmation_count")
    out={}
    for r in items:
        require(isinstance(r,dict) and set(r)=={"day","asin","at","original","sp_report","product_current"},
                "invalid_confirmation_fields")
        day=date.fromisoformat(r["day"])
        at=datetime.fromisoformat(r["at"])
        child=r["asin"]
        require(r["day"]==str(day) and at.utcoffset() is not None and at<=now
                and 3<=(at.astimezone(PT).date()-day).days<=365
                and type(child) is str and re.fullmatch("[A-Z0-9]{10}",child) and (day,child) not in out,
                "invalid_confirmation_identity")
        old,report,observed=(_money(r[k]) for k in ("original","sp_report","product_current"))
        require(old!=report,"no_cost_difference")
        out[day,child]=dict(asin=child,original=old,sp_report=report,product_current=observed,
                           at=at.astimezone(timezone.utc))
    return out


def _expected(db,ctx,day,capture):
    rows=db.execute("""WITH products AS (
        SELECT child_asin,ads_sp_cost FROM v6.dwd_product_performance_daily
         WHERE store_id=%s AND sid=%s AND scope_id=%s AND report_date=%s AND batch_id=%s
    ), spend AS (
        SELECT child_asin,sum(spends) AS amount FROM lx_source.product_day_item
         WHERE store_id=%s AND capture_id=%s AND ad_type='SP'
         GROUP BY child_asin)
        SELECT child_asin,ads_sp_cost,amount FROM products JOIN spend USING(child_asin)
         WHERE ads_sp_cost<>amount""",(ctx["store_id"],ctx["sid"],ctx["scope_id"],day,
            ctx["batches"][day],ctx["store_id"],capture)).fetchall()
    return {child:(old,cost) for child,old,cost in rows}


def save(db,release_id,items):
    """Require exact pinned inputs. Archive only the fields inspected from MCP."""
    require(db.info.transaction_status==TransactionStatus.INTRANS,"confirmation_transaction_required")
    ctx=current(db,release_id=release_id)
    scope=bound(db)
    require(ctx["stage"]=="preview" and ctx["release_id"]==release_id and scope[0].lower()==STORE
            and (ctx["store_id"],ctx["sid"])==scope[:2],"store_not_authorized")
    now=db.execute("SELECT clock_timestamp()").fetchone()[0]
    data=_parse(items,now)
    result=[]
    for day,keys in groupby(sorted(data),key=lambda k:k[0]):
        rows=[data[k] for k in keys]
        at=rows[0]["at"]
        require(all(r["at"]==at for r in rows) and day in ctx["batches"] and
                day<=ctx["closed_through"] and ctx["published"]<=at,"invalid_product_confirmation_date")
        product_at,_=_products(db,ctx,day)
        evidence=selected(db,ctx,scope[2],day,day).get(day)
        require(evidence and day<evidence["first_seen"].astimezone(PT).date()
                and product_at<=at and evidence["last_seen"]<=at,"invalid_report_confirmation_date")
        facts=_expected(db,ctx,day,evidence["capture_id"])
        require(all(facts.get(r["asin"])==(r["original"],r["sp_report"]) for r in rows),
                "confirmation_input_changed")
        payload=[dict(asin=r["asin"],original=str(r["original"]),sp_report=str(r["sp_report"]),
                      product_current=str(r["product_current"])) for r in rows]
        attrs=dict(kind=NAME,source=SOURCE,source_kind="extracted",field="ads_sp_cost",
                   currency="USD",date_type="purchase",day=str(day),at=at.isoformat(),
                   product_release=release_id,product_batch=ctx["batches"][day],
                   capture=evidence["capture_id"],manifest=evidence["manifest_sha256"])
        key,added=receipt(db,scope[0],"lingxing-mcp",NAME,at,canonical(payload).encode("utf8"),attrs)
        require(db.execute("""SELECT acquired_at FROM lx_source.receipt
                  WHERE store_id=%s AND receipt_id=%s""",(scope[0],key)).fetchone()==(at,),
                "confirmation_time_mismatch")
        result.append(dict(day=str(day),rows=len(rows),known_differences=len(facts),created=added,
                           matching_report=sum(r["sp_report"]==r["product_current"] for r in rows),
                           original_minus_current=str(sum(r["original"]-r["product_current"] for r in rows))))
    return result


def _observed(raw,sid,day,children):
    doc=strict_loads(raw)
    require(isinstance(doc,dict) and clean_keys(doc) and doc.get("success") is True
            and type(doc.get("code")) is int and doc["code"]==1,"invalid_cost_header")
    data=doc["data"]["data"]
    require(type(data["total"]) is int and data["total"]==len(children)==len(data["list"]),
            "incomplete_cost_check")
    out={}
    for row in data["list"]:
        item,=row["asins"]
        key=item["asin"]
        require(key in children and key not in out and str(item["sid"])==str(sid)
                and row["currency_code"]=="USD" and row.get("report_date") in (None,str(day))
                and ("sids" not in row or list(map(str,row["sids"]))==[str(sid)]),
                "invalid_observed_asin")
        out[key]=_money(row["ads_sp_cost"])
    require(set(out)==set(children),"missing_cost_check")
    return out


def confirm_day(db,release_id,day,reader):
    """Only re-read disputed products, never an entire frozen product report."""
    require(db.autocommit and db.info.transaction_status==TransactionStatus.IDLE and type(day) is date,
            "confirmation_idle_required")
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        ctx=current(db,release_id=release_id)
        scope=bound(db)
        now=db.execute("SELECT clock_timestamp()").fetchone()[0]
        require(ctx["stage"]=="preview" and scope[:2]==(ctx["store_id"],ctx["sid"])
                and scope[0].lower()==STORE and day in ctx["batches"]
                and 3<=(now.astimezone(PT).date()-day).days<=365,"invalid_followup_date")
        _products(db,ctx,day)
        report=selected(db,ctx,scope[2],day,day).get(day)
        require(report and report["first_seen"].astimezone(PT).date()>day,"no_complete_sp_receipt")
        cap=report["capture_id"]
        old=_expected(db,ctx,day,cap)
        if not old:
            return dict(state="matched",rows=0)
        def exists():
            return db.execute("""SELECT EXISTS (SELECT FROM lx_source.receipt
                WHERE store_id=%s AND object_name=%s AND attrs->>'kind'=%s
                AND attrs->>'capture'=%s AND attrs->>'product_batch'=%s)""",
                (scope[0],NAME,NAME,cap,ctx["batches"][day])).fetchone()==(True,)
        if exists():
            return dict(state="preserved",rows=len(old))
    args,raw=reader.product_check(scope[1],day,sorted(old))
    at=db.execute("SELECT clock_timestamp()").fetchone()[0]
    observed=_observed(raw,scope[1],day,old)
    records=[dict(asin=k,day=str(day),at=at.isoformat(),original=str(old[k][0]),sp_report=str(old[k][1]),
                  product_current=str(observed[k])) for k in sorted(old)]
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",("confirm-sp:"+cap,))
        if exists():
            return dict(state="preserved",rows=len(old))
        latest=selected(db,ctx,scope[2],day,day).get(day)
        require(bound(db)==scope and latest and cap==latest["capture_id"],"sp_input_changed")
        result,=save(db,release_id,records)
        receipt(db,scope[0],"lingxing-mcp",SOURCE,at,raw,
                dict(kind="disputed_sp_followup",source_kind="response",day=str(day),query=args,
                     capture=cap,product_batch=ctx["batches"][day],at=at.isoformat()))
        return dict(result,state="checked")
