"""Reconcile an authenticated workbench with independent archived LingXing receipts."""
import argparse
import csv
import io
import os
import tempfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

import httpx

from assemble_reconciliation import PACIFIC
from verify_annual_sales import read_json, verify

CENT = Decimal(".01")
SALES = {"sales": "total_sales", "orders": "total_orders", "units": "total_units"}
AD = ("spend", "ad_sales", "ad_orders", "ad_units", "ad_clicks")


def amounts(records, operating):
    selected = [row for row in records if row["child_asin"] in operating]

    def total(rows, key):
        return sum((Decimal(str(r[key])) for r in rows), Decimal(0)) if rows and all(r.get(key) is not None for r in rows) else None

    def rate(top, bottom, scale=100):
        return (top * scale / bottom).quantize(CENT, rounding=ROUND_HALF_UP) if top is not None and bottom else None

    data = {name: total(records, key) for name, key in SALES.items()}
    data.update({key: total(selected, key) for key in AD})
    sales, orders = total(selected, "total_sales"), total(selected, "total_orders")
    spend, attributed, clicks, conversions = (data[k] for k in ("spend", "ad_sales", "ad_clicks", "ad_orders"))
    known_natural = all(r.get("total_orders") is not None and r.get("ad_orders") is not None and r["total_orders"] >= r["ad_orders"] for r in selected)
    return {**data, "acos": rate(spend, attributed), "roas": rate(attributed, spend, 1), "tacos": rate(spend, sales),
            "cpc": rate(spend, clicks, 1), "cvr": rate(conversions, clicks),
            "natural_order_share": rate(orders-conversions, orders) if known_natural else None}


class Comparisons:
    def __init__(self):
        self.counts = Counter()
        self.failed = Counter()
        self.examples = []

    def check(self, group, label, actual, expected):
        self.counts[group] += 1
        if type(expected) in (Decimal, int) and actual is not None:
            try:
                actual = Decimal(str(actual))
            except InvalidOperation:
                pass
        if actual != expected:
            self.failed[group] += 1
            if len(self.examples) < 30:
                self.examples.append(f"{group} · {label} · 工作台 {actual} · 回执 {expected}")

    def fields(self, group, label, actual, expected, keys):
        for key in keys:
            self.check(group, f"{label} {key}", actual.get(key, "缺字段"), expected[key])


def reconcile(client, receipts, checks):
    scope = read_json(receipts / "scope.json")
    with tempfile.TemporaryDirectory() as directory:
        audit = verify(receipts, Path(directory))
    for group in ("child_day", "parent_month", "parent_reference"):
        counts = audit["counts"]
        checks.check("销售回执交叉核验", group, counts[group+"_matched"], counts[group+"_comparisons"])
    checks.check("销售回执交叉核验", "差异项", audit["discrepancies"], 0)
    operating = scope["operating_parents"]
    first, last = scope["range_start"], scope["closed_through"]
    days = {path.name[:10]: read_json(path)["records"] for path in sorted((receipts / "daily").glob("*.json.gz"))}
    expected_days = [str(date.fromisoformat(first)+timedelta(days=i)) for i in range(audit["closed_days"])]
    checks.check("覆盖", "年度业务日", sorted(days), expected_days)
    params = {"store_id":scope["store_id"], "start_date": first, "end_date": last, "paired":"true"}

    def get(path, **query):
        response = client.get("/api/v1/"+path, params={**params, **query})
        response.raise_for_status()
        return response.json()

    def cards(rows):
        return {row["metric"]:row["value"] for row in rows}

    totals = amounts([row for rows in days.values() for row in rows], operating)
    summary = get("overview/summary-cards")
    checks.fields("年度总览", last, cards(summary["cards"]), totals, (*SALES, "spend","ad_sales","acos","roas","tacos"))
    series = get("overview/trend", metrics="sales,spend,ad_sales,acos")
    checks.check("业绩走势", "日期", series["labels"], expected_days)
    ledger = get("daily/period-logs", limit=366)["items"]
    index = {r["start_date"]:r for r in ledger}
    checks.check("每日流水", "日期", sorted(index), expected_days)
    fields = (*SALES,"spend","ad_clicks","ad_orders","ad_units","cpc","cvr","acos","roas","tacos","natural_order_share")
    for i, stamp in enumerate(expected_days):
        expected = amounts(days[stamp], operating)
        checks.fields("每日流水", stamp, index[stamp], expected, fields)
        for key, values in series["series"].items():
            checks.check("业绩走势", stamp+" "+key, values["current"][i], expected[key])
    for granularity, limit in (("month",13),("week",54)):
        rows = get("daily/period-logs", granularity=granularity,limit=limit)["items"]
        covered = []
        for row in rows:
            selected = [d for d in expected_days if row["start_date"]<=d<=row["end_date"]]
            covered.extend(selected)
            expected = amounts([r for d in selected for r in days[d]], operating)
            checks.fields(granularity+" 汇总", row["start_date"],row,expected,fields)
        checks.check(granularity+" 汇总","覆盖",sorted(covered),expected_days)
    snapshot = get("daily/snapshot")
    checks.check("日报指标卡","已结日",snapshot["report_date"],last)
    checks.fields("日报指标卡",last,cards(snapshot["metrics"]),amounts(days[last],operating),(*SALES,"spend","natural_order_share","cpc","cvr"))
    response = client.get("/api/v1/daily/period-logs",params={**params,"limit":366,"export":"csv"})
    response.raise_for_status()
    exported = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    checks.check("汇总 CSV","日期",sorted(r["起始美西日"] for r in exported),expected_days)
    for row in exported:
        day = row["起始美西日"]
        expected = amounts(days[day],operating)
        for col, key in (("销售额","sales"),("订单","orders"),("件数","units"),("广告花费","spend")):
            checks.check("汇总 CSV",day+" "+col,row[col],expected[key])
    response = client.get("/api/v1/daily/export", params={"store_id":scope["store_id"],"report_date":last})
    response.raise_for_status()
    detail = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    raw = {r["child_asin"]:r for r in days[last]}
    checks.check("子体 CSV",last,sorted(r["child_asin"] for r in detail),sorted(operating))
    for row in detail:
        for key in (*SALES.values(), *AD):
            checks.check("子体 CSV", row["child_asin"]+" "+key,row[key],Decimal(str(raw[row["child_asin"]][key])))
    answer = client.post("/api/v1/ai/mcp-chat", json={"store_id":scope["store_id"],"query":"查询所选区间的店铺汇总",
                         "context":{"intent":"query_store_summary","date_start":first,"date_end":last}})
    answer.raise_for_status()
    reply = answer.json()["data"]
    trace = next(t for t in reply["traces"] if t["tool"]=="query_store_summary")
    keys = {**{field:totals[k] for k,field in SALES.items()},"spend":totals["spend"],"ad_sales":totals["ad_sales"]}
    checks.fields("双核问数",last,trace["evidence"]["totals"],keys,keys)
    stock = read_json(receipts / "inventory.json.gz")
    stock_day = datetime.fromisoformat(stock["queried_at"]).astimezone(PACIFIC).date()
    recent = [str(stock_day-timedelta(days=i)) for i in range(1,31)]
    stock_rows = defaultdict(list)
    for row in stock["records"]:
        if row["scope"]=="selected_store":
            stock_rows[row["child_asin"]].append(row)
    quantities = {}
    for asin, rows in stock_rows.items():
        available = sum(r["afn_fulfillable_quantity"] for r in rows)
        inbound = sum(r["afn_inbound_shipped_quantity"]+r["afn_inbound_receiving_quantity"] for r in rows)
        units = sum(r["total_units"] for d in recent for r in days[d] if r["child_asin"]==asin)
        quantities[asin] = {"fba_available": available, "fba_inbound": inbound, "dos_days": available*30//units if units else 999}
    current = {"start_date":recent[-1],"end_date":last}
    matrix = get("ads/parent-matrix",**current)
    checks.check("库存矩阵","快照日",matrix["inventory_date"],str(stock_day))
    children = [c for p in matrix["parents"] for c in p["children"]]
    checks.check("库存矩阵","商品范围", sorted(c["child_asin"] for c in children),sorted(quantities))
    for child in children:
        asin = child["child_asin"]
        checks.fields("库存矩阵",asin,child,quantities[asin],quantities[asin])
    for path in ("overview/action-center","daily/anomalies"):
        data = get(path,report_date=last,**current)
        checks.check(path,"快照日",data["inventory_date"],str(stock_day))
        seen = []
        for item in data["items"]:
            ev = item["evidence"]
            if "fba_available" in ev:
                asin = item["child_asin"]
                seen.append(asin)
                checks.fields(path,asin,ev,quantities[asin],quantities[asin])
                checks.check(path,asin+" 日期",ev["snapshot_date"],str(stock_day))
        if str(stock_day)=="2026-12-07":
            checks.check(path,"B0F66XSJSM 跨页风险", "B0F66XSJSM" in seen,True)
    active = get("sync/status")["annual"]
    checks.check("年度同步","业务日",active["loaded_days"],len(expected_days))
    checks.check("年度同步","FBA 快照",active["last_snapshot_date"],str(stock_day))
    for row, prefix in zip(active["checks"],("child_day","parent_month","parent_reference"),strict=True):
        for key,suffix in (("matched","matched"),("compared","comparisons")):
            checks.check("年度同步",prefix+" "+key,row[key],audit["counts"][prefix+"_"+suffix])
    return f"{first} 至 {last}（美西），已结 {len(days)} 天，库存快照 {stock_day}。年度销售回执逐项数 {sum(v for k,v in audit['counts'].items() if k.endswith('_comparisons')):,}。"


def report(client, receipts, output, environment):
    checks = Comparisons()
    try:
        context = reconcile(client, receipts, checks)
    except Exception as error:
        checks.counts["执行完整性"] += 1
        checks.failed["执行完整性"] += 1
        context = "核验中断。"
        checks.examples.append(f"{type(error).__name__} · {str(error)[:260]}")
    passed = bool(checks.counts) and not checks.failed
    lines = ["# 领星与工作台数据一致性核验", "", environment+" · "+datetime.now(PACIFIC).isoformat(timespec="seconds"),
             "", context, "", "**"+("已列项目全部一致" if passed else "存在差异或未完成项目")+"**", "",
             "| 核验项目 | 比较项 | 差异项 |","|---|---:|---:|"]
    lines.extend(f"| {g} | {count:,} | {checks.failed[g]:,} |" for g,count in checks.counts.items())
    lines += ["","完整父体用于销售、订单与件数。运营子集用于广告与自然单占比。库存覆盖天数按快照前 30 天件数向下取整。零销量沿用 999 标记。", *["- "+x for x in checks.examples]]
    output.write_text("\n".join(lines)+"\n",encoding="utf-8")
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--base-url", default="https://ruiyi.shcai.top")
    args = parser.parse_args()
    with httpx.Client(base_url=args.base_url,timeout=180,headers={"Authorization":"Bearer "+os.environ["RUIYI_VERIFY_TOKEN"]}) as client:
        raise SystemExit(0 if report(client,args.receipts,args.output,args.base_url) else 1)
