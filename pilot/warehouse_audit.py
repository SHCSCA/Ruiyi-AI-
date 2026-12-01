"""Compare an independently requested LingXing period with verified warehouse days."""
from datetime import timedelta
from decimal import Decimal
import hashlib
import json

import httpx

from lingxing_openapi_probe import PRODUCT_PERFORMANCE_PATH, ProbeError
from lingxing_sources_probe import decimal_json, product_performance_rows
from overview_metrics import total_if_complete
from reconcile_30d import DAYS
from warehouse import DSN_ENV, WarehouseUnavailable, connect

FIELDS = ("spend", "ad_sales", "total_sales", "total_orders")
THRESHOLD = Decimal(1)
PROVIDER_FIELDS = {
    "spend": ("ads_sp_cost", "ads_sd_cost", "shared_ads_sb_cost", "shared_ads_sbv_cost"),
    "ad_sales": ("ads_sp_sales", "ads_sd_sales", "shared_ads_sb_sales", "shared_ads_sbv_sales"),
    "total_sales": ("total_sales",), "total_orders": ("total_orders",),
}


def local_period(db, sid, end):
    first = end - timedelta(days=DAYS-1)
    store = db.execute("SELECT store_id FROM public.dwd_store_scope WHERE sid=%s", (sid,)).fetchone()
    if store is None:
        return None
    store_id, = store
    rows = db.execute("""WITH campaigns AS (
        SELECT report_date,sum(spend) AS spend,sum(ad_sales) AS sales
        FROM public.dwd_campaign_daily WHERE store_id=%s AND report_date BETWEEN %s AND %s
            AND ad_type IN ('SP','SD','SB') GROUP BY report_date
    ) SELECT d.report_date,CASE WHEN d.sb_unqualified_rows=0 THEN coalesce(c.spend,0) END,
        CASE WHEN d.sb_unqualified_rows=0 THEN coalesce(c.sales,0) END,
        b.total_sales,b.total_orders
      FROM public.dwd_load_day d LEFT JOIN campaigns c USING(report_date)
      LEFT JOIN public.dwd_store_sales_daily b USING(store_id,report_date)
      WHERE d.store_id=%s AND d.report_date BETWEEN %s AND %s ORDER BY d.report_date""",
                      (store_id,first,end,store_id,first,end)).fetchall()
    by_date = {day: values for day,*values in rows}
    dates = [first+timedelta(days=offset) for offset in range(DAYS)]
    coverage, totals = {}, {}
    for index, field in enumerate(FIELDS):
        values = [by_date.get(day, (None,)*len(FIELDS))[index] for day in dates]
        coverage[field] = sum(value is not None for value in values)
        totals[field] = total_if_complete(values)
    return store_id,first,coverage,totals


def lingxing_period(api, sid, first, end):
    params = {"sid": str(sid), "start_date": str(first), "end_date": str(end), "summary_field": "asin",
              "sort_field": "volume", "sort_type": "desc", "currency_code": "USD", "is_recently_enum": False}
    raw = api.offset_rows(api.authenticate(), PRODUCT_PERFORMANCE_PATH, params)
    rows, _ = product_performance_rows(raw, sid)
    encoded = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=decimal_json)
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    totals = {name: total_if_complete(row[field] for row in rows for field in fields)
              for name,fields in PROVIDER_FIELDS.items()}
    return totals,digest


def number(value):
    return format(Decimal(value), "f") if value is not None else None


def comparison(field, observed, baseline, coverage):
    data = {"metric":field,"local":number(observed),"reference":number(baseline),"covered_days":coverage,
            "signed_delta":None,"error_pct":None,"accuracy_pct":None}
    if observed is None or baseline is None:
        return {**data,"status":"awaiting_coverage","reason":"local_days_missing" if observed is None else "reference_field_missing"}
    observed, baseline = Decimal(observed), Decimal(baseline)
    signed = observed-baseline
    data["signed_delta"] = number(signed)
    if not baseline and signed:
        return {**data,"status":"difference","reason":"zero_reference_nonzero_local"}
    error = abs(signed) * 100 / abs(baseline) if baseline else Decimal(0)
    data["error_pct"] = format(error,".4f")
    data["accuracy_pct"] = format(max(Decimal(0),100-error),".4f")
    return {**data,"status":"difference" if error>THRESHOLD else "passed",
            "reason":"above_threshold" if error>THRESHOLD else "within_threshold"}


def audit_job(dsn, sid, end, api):
    try:
        import psycopg
    except ImportError as exc:
        raise WarehouseUnavailable("PostgreSQL 对账驱动未就绪") from exc
    try:
        return record_audit(dsn,sid,end,api)
    except psycopg.Error as exc:
        raise WarehouseUnavailable("抽样对账记录暂不可写") from exc


def record_audit(dsn, sid, end, api):
    with connect(dsn) as db:
        local = local_period(db,sid,end)
    if local is None:
        return {"status":"awaiting_scope"}
    store_id, first, coverage, observed = local
    reference, digest, provider_failed = {}, None, False
    if any(value is not None for value in observed.values()):
        try:
            reference, digest = lingxing_period(api,sid,first,end)
        except (ProbeError, httpx.HTTPError):
            provider_failed = True
    checks = [comparison(field,observed[field],reference.get(field),coverage[field]) for field in FIELDS]
    warnings = [row for row in checks if row["status"] == "difference"]
    if provider_failed:
        status = "provider_unavailable"
    elif warnings:
        status = "difference"
    elif all(row["status"] == "passed" for row in checks):
        status = "passed"
    else:
        status = "awaiting_coverage"
    result = {"status":status,"store_id":store_id,"start_date":str(first),"end_date":str(end),"threshold_pct":"1.00",
              "source":"lingxing_product_performance_30d","reference_sha256":digest,"checks":checks}
    with connect(dsn) as db, db.transaction():
        db.execute("""INSERT INTO public.sys_sync_audit_log AS a(store_id,end_date,result) VALUES (%s,%s,%s::jsonb)
                      ON CONFLICT (store_id,end_date) DO UPDATE SET checked_at=now(),result=EXCLUDED.result
                      WHERE a.result IS DISTINCT FROM EXCLUDED.result""", (store_id,end,json.dumps(result)))
        with db.cursor() as cursor:
            cursor.executemany("""INSERT INTO public.sys_sync_audit_alert(store_id,end_date,metric,details)
                                  VALUES (%s,%s,%s,%s::jsonb) ON CONFLICT DO NOTHING""",
                               [(store_id,end,row["metric"],json.dumps(row)) for row in warnings])
    return result


def audit_status(env):
    dsn = env.get(DSN_ENV)
    empty = {"latest":None,"alerts":[]}
    if not dsn:
        return {"status":"pending_configuration",**empty}
    try:
        import psycopg
    except ImportError:
        return {"status":"audit_unavailable",**empty}
    try:
        with connect(dsn) as db:
            latest = db.execute("""SELECT result,checked_at FROM public.sys_sync_audit_log
                                   ORDER BY end_date DESC,checked_at DESC LIMIT 1""").fetchone()
            raised = db.execute("""SELECT store_id,end_date,metric,opened_at,details FROM public.sys_sync_audit_alert
                                   ORDER BY end_date DESC,opened_at DESC,metric LIMIT 8""").fetchall()
    except (WarehouseUnavailable, psycopg.Error):
        return {"status":"audit_unavailable",**empty}
    if latest is not None:
        payload, checked = latest
        detail = {**payload,"checked_at":checked.isoformat()}
    else:
        detail = None
    return {"status":"recorded" if detail else "awaiting_first_audit","latest":detail,
            "alerts":[{"store_id":store,"end_date":str(end),"metric":field,"opened_at":stamp.isoformat(),"details":details}
                      for store,end,field,stamp,details in raised]}
