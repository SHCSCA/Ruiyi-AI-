"""Publish new operating days from accepted warehouse and LingXing commerce evidence."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import json

from assemble_reconciliation import brand_click_count, capture_with_digest, read_json, requires_brand, source_scope
from core import total_if_complete
from lingxing_capture_batch import CURRENT_SNAPSHOTS, day_summary, evidence_path
from lingxing_openapi_probe import PACIFIC, integer, money
from lingxing_sources_probe import PERFORMANCE_AD_AMOUNTS
from overview_evidence import DailyFact, load_business_source
from reconcile_30d import Scope, ScopeError
from verify_lingxing_rolling import capture_times
from warehouse import WarehouseUnavailable, connect, lock_store, store_identity

AD_COUNTS = ("ad_orders", "ad_units", "ad_clicks")


@dataclass(frozen=True)
class OperatingDay:
    evidence: tuple
    facts: dict
    brand_pending: bool
    uses_product_ads: bool
    clicks_complete: bool


def product_ads(row):
    components = {
        field: money(value,field,nonnegative=False) if (value := row.get(field)) not in (None,"") else None
        for fields in PERFORMANCE_AD_AMOUNTS.values() for field in fields
    }
    totals = {
        name: format(total,".4f")
        for name,fields in PERFORMANCE_AD_AMOUNTS.items()
        if (total := total_if_complete(components[field] for field in fields)) is not None
    }
    # Product report counts cover its complete advertising scope. Compare the
    # report totals with the four supported types before using those counts.
    if totals.keys() == PERFORMANCE_AD_AMOUNTS.keys() and all(
        row.get(field) is not None and money(row[field],field,nonnegative=False) == Decimal(total)
        for field,total in totals.items()
    ):
        totals.update({field: integer(row[field],field) for field in AD_COUNTS if row.get(field) is not None})
    return totals, any(value for field,value in components.items() if field.startswith("shared_ads_"))


def prepare_day(scope, sid, day, sources, ads_dir, sales_dir, performance_dir, now):
    payload = read_json(evidence_path(ads_dir,day))
    ads = source_scope(payload,sid,day)
    digest = day_summary(payload,sid,day,sources)["data_sha256"]
    ad_end = max(capture_times(ads[name],day,name)[1] for name in sources if name not in CURRENT_SNAPSHOTS)
    if ad_end > now:
        raise ScopeError(f"{day} 的广告日包采集时间无效")
    uses_product_ads = (requires_brand(ads,day) or brand_click_count(ads,day) != 0
                        or len(ads["sb_purchases"]["records"]) != ads["sb_purchases"]["source_rows"])
    clicks_complete = all(len(ads[name]["records"]) == ads[name]["source_rows"]
                          for name in ("sp_products","sd_products"))

    facts, performance = defaultdict(dict), {}
    evidence = [digest,ad_end]
    for directory, name in ((sales_dir,"sales_amount"),(performance_dir,"product_performance")):
        path = evidence_path(directory, day)
        if not path.is_file():
            return None
        data, sha = capture_with_digest(path,sid,day)
        load_business_source(scope,day,data,name,facts)
        closed = capture_times(data[name],day,name)[1]
        if closed > now or data[name].get("currency") != "USD":
            raise ScopeError(f"{day} 的 {name} 取数时间或币种无效")
        evidence.extend((sha,closed))
        if name == "product_performance":
            for row in data[name]["records"]:
                child = row["child_asin"]
                if child not in scope.parent_by_child:
                    continue
                performance[child] = product_ads(row)
                target = facts[(day,child)]
                if "total_sales" not in target and row.get("total_sales") is not None:
                    if money(row["total_sales"],"total_sales",nonnegative=False) == 0:
                        target["total_sales"] = "0.0000"
    if not any(row.get(field) is not None for row in facts.values()
               for field in ("total_sales","total_orders","total_units")):
        return None
    uses_product_ads = uses_product_ads or any(has_brand for _,has_brand in performance.values())
    if uses_product_ads:
        for child,(totals,_) in performance.items():
            facts[(day,child)].update(totals)
    published = {child:facts[(day,child)] for child in scope.parent_by_child}
    brand_pending = uses_product_ads and any(
        row.get(field) is None for row in published.values() for field in (*PERFORMANCE_AD_AMOUNTS,*AD_COUNTS)
    )
    return OperatingDay(tuple(evidence),published,brand_pending,uses_product_ads,clicks_complete)


def operating_facts(db, store, day, data):
    ad_values = {}
    if not data.uses_product_ads:
        rows = db.execute("""SELECT child_asin,sum(spend),sum(ad_sales),
            CASE WHEN count(ad_orders)=count(*) THEN sum(ad_orders) END,sum(ad_units),sum(clicks)
            FROM public.dwd_ads_daily WHERE store_id=%s AND report_date=%s GROUP BY child_asin""",
                          (store,day)).fetchall()
        ad_values = {row[0]:row[1:] for row in rows}
    facts = {}
    for child, values in data.facts.items():
        if not data.uses_product_ads:
            spend, sales, orders, units, clicks = ad_values.get(child,(0,0,0,0,0))
            values = {**values,"spend":format(spend,".4f"),"ad_sales":format(sales,".4f"),
                      "ad_orders":int(orders) if orders is not None else None,
                      "ad_units":int(units),"ad_clicks":int(clicks) if data.clicks_complete else None}
        facts[child] = DailyFact.model_validate(values).model_dump(exclude_none=True)
    return facts


def publish_day(db, store, day, data):
    accepted = db.execute("""SELECT source_sha256,captured_to FROM public.dwd_load_day
        WHERE store_id=%s AND report_date=%s""", (store,day)).fetchone()
    if accepted != data.evidence[:2]:
        raise ScopeError(f"{day} 的日报广告来源与数仓当前版本不一致")
    previous = db.execute("""SELECT ad_sha256,ad_captured_to,sales_sha256,sales_captured_to,
        performance_sha256,performance_captured_to,facts,brand_pending FROM public.dwd_operating_day
        WHERE store_id=%s AND report_date=%s""", (store,day)).fetchone()
    if previous and any(data.evidence[i+1] < previous[i+1] or (
        data.evidence[i+1] == previous[i+1] and data.evidence[i] != previous[i]
    ) for i in (0,2,4)):
        raise ScopeError(f"{day} 的日报证据早于或冲突于当前发布版本")
    facts = operating_facts(db,store,day,data)
    if previous == (*data.evidence,facts,data.brand_pending):
        return "unchanged"
    db.execute("""INSERT INTO public.dwd_operating_day
        (store_id,report_date,ad_sha256,ad_captured_to,sales_sha256,sales_captured_to,
         performance_sha256,performance_captured_to,facts,brand_pending)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
        ON CONFLICT (store_id,report_date) DO UPDATE SET
          ad_sha256=EXCLUDED.ad_sha256, ad_captured_to=EXCLUDED.ad_captured_to,
          sales_sha256=EXCLUDED.sales_sha256, sales_captured_to=EXCLUDED.sales_captured_to,
          performance_sha256=EXCLUDED.performance_sha256, performance_captured_to=EXCLUDED.performance_captured_to,
          facts=EXCLUDED.facts, brand_pending=EXCLUDED.brand_pending""",
               (store,day,*data.evidence,json.dumps(facts),data.brand_pending))
    return "published"


def publish_operating_days(dsn, spec, schedule, ads_dir, sales_dir, performance_dir, *, now=None):
    import psycopg

    identity = store_identity(spec)
    store, sid, _ = identity
    scope = Scope.from_json(spec)
    now = datetime.now(PACIFIC) if now is None else now
    pending, published, brand_pending = [], {}, []
    try:
        with connect(dsn) as db, db.transaction():
            lock_store(db,store)
            latest = db.execute("""SELECT max(p.end_date) FROM public.dwd_operating_report_publication p
                JOIN public.dwd_store_scope s USING (store_id)
                WHERE s.store_id=%s AND s.sid=%s AND s.scope_sha256=%s""",identity).fetchone()[0]
            if latest is None:
                return {"status":"awaiting_publication","days":{},"pending":[],"brand_pending":[]}
            for day, sources in schedule.items():
                if day <= latest:
                    continue
                if day >= now.astimezone(PACIFIC).date():
                    raise ScopeError("日报仅发布已结束的美西业务日")
                data = prepare_day(scope,sid,day,sources,ads_dir,sales_dir,performance_dir,now)
                if data is None:
                    pending.append(str(day))
                    continue
                published[str(day)] = publish_day(db,store,day,data)
                if data.brand_pending:
                    brand_pending.append(str(day))
    except psycopg.Error as exc:
        raise WarehouseUnavailable("滚动日报发布事务失败") from exc
    return {"status":"awaiting_business_evidence" if pending else "ready",
            "days":published,"pending":pending,"brand_pending":brand_pending}
