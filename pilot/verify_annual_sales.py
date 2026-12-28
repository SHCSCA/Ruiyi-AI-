"""Verify private US annual sales receipts by child/day and against LingXing parent reports."""
import argparse
import calendar
import csv
import gzip
import hashlib
import json
import tempfile
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from lingxing_openapi_probe import PRODUCT_PERFORMANCE_PATH, SALES_PATH
from parent_sales import SALES


def read_json(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream, parse_float=Decimal)


def days_between(first, last):
    for offset in range((last - first).days + 1):
        yield first + timedelta(days=offset)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def values_by_child(rows, children):
    indexed = {row["child_asin"]: row for row in rows}
    require(len(indexed) == len(rows) and indexed.keys() <= children, "商品范围或唯一性校验失败")
    return indexed


def number(raw, metric):
    if raw is None:
        return None
    try:
        value = Decimal(str(raw))
    except InvalidOperation as error:
        raise ValueError("领星数值字段格式错误") from error
    require(value.is_finite(), "领星数值必须为有限值")
    precision = Decimal(".01") if metric == "total_sales" else Decimal(1)
    require(value == value.quantize(precision), f"{metric} 精度超出原币分或整数")
    return value.quantize(precision)


def csv_file(path, header, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)


def verify(root, output):
    scope = read_json(root / "scope.json")
    listing = scope["current_parents"]
    children = set(listing)
    parents = set(listing.values())
    sid = str(scope["sid"])
    first, last, today = (date.fromisoformat(scope[key]) for key in ("range_start", "closed_through", "today"))
    require(scope["currency"] == "USD" and scope["marketplace"] == "US"
            and scope["timezone"] == "America/Los_Angeles", "店铺口径与美元美西年报不符")
    require(last + timedelta(days=1) == today and (today - first).days == 364, "滚动年度日期有误")
    signature = hashlib.sha256(json.dumps(listing, sort_keys=True).encode()).hexdigest()
    require(signature == scope["listing_fingerprint"], "父子归属版本有误")

    counts = Counter()
    discrepancies = []
    parent_days = {}
    day_rows = []
    metric_names = list(SALES.values())

    def compare(level, start, end, asin, metric, observed, control):
        counts[level + "_comparisons"] += 1
        if observed is not None and control is not None and observed == control:
            counts[level + "_matched"] += 1
            return True
        discrepancies.append((level, start, end, asin, metric, observed, control))
        return False

    for day in days_between(first, last):
        stamp = day.isoformat()
        filename = stamp + ".json.gz"
        ledger = read_json(root / "sales" / filename)
        report = read_json(root / "daily" / filename)
        query = report["query"]
        require(ledger["date"] == stamp and str(ledger["sid"]) == sid and ledger["currency"] == "USD"
                and ledger["listing_fingerprint"] == signature and ledger["source"] == SALES_PATH,
                f"{stamp} 销售统计回执与核验范围不符")
        require(report["start_date"] == stamp == report["end_date"] and report["kind"] == "closed_day"
                and report["source"] == PRODUCT_PERFORMANCE_PATH and report["mapping_sha256"] == signature
                and query["start_date"] == stamp == query["end_date"] and str(query["sid"]) == sid
                and query["summary_field"] == query["search_field"] == "asin" and query["currency_code"] == "USD"
                and set(query["search_value"]) == children and query["stat_scope"] == "ALL"
                and query["is_recently_enum"] is False, f"{stamp} 产品表现回执与核验范围不符")
        performance = values_by_child(report["records"], children)
        sums = {parent: dict.fromkeys(metric_names, Decimal(0)) for parent in parents}
        failed = set()
        for source, metric in SALES.items():
            group = ledger["sources"][source]
            require(type(group["provider_rows"]) is int and group["provider_rows"] >= len(group["records"]),
                    f"{stamp} {source} 销量统计分页记录数无效")
            sales = values_by_child(group["records"], children)
            for child, parent in listing.items():
                observed = number(performance.get(child, {}).get(metric), metric)
                # A completed sparse sales report omits zero-transaction ASINs.
                # Accept that zero only when the independent performance row also reports zero.
                raw = sales[child]["value"] if child in sales else 0
                control = number(raw, metric)
                if compare("child_day", stamp, stamp, child, metric, observed, control):
                    sums[parent][metric] += control
                else:
                    failed.add((parent, metric))
        for parent, metric in failed:
            sums[parent][metric] = None
        parent_days[day] = sums
        for parent in sorted(parents):
            values = [sums[parent][metric] for metric in metric_names]
            day_rows.append((stamp, parent, *values, "已逐子体核对" if None not in values else "待核"))

    expected_months = set()
    start = first
    while start <= last:
        end = min(last, start.replace(day=calendar.monthrange(start.year, start.month)[1]))
        expected_months.add((start, end))
        start = end + timedelta(days=1)
    checked = set()
    period_rows = []
    for control in read_json(root / "parent-controls.json.gz"):
        start, end = (date.fromisoformat(control[k]) for k in ("start_date", "end_date"))
        query = control["query"]
        require(first <= start <= end <= last and (start, end) not in checked, "领星父体报表重复或日期越界")
        require(control["source"] == PRODUCT_PERFORMANCE_PATH and str(query["sid"]) == sid
                and query["summary_field"] == query["search_field"] == "parent_asin"
                and set(query["search_value"]) == parents and query["currency_code"] == "USD"
                and query["stat_scope"] == "ALL" and query["is_recently_enum"] is False
                and query["start_date"] == str(start) and query["end_date"] == str(end),
                "领星父体报表查询范围有误")
        checked.add((start, end))
        tier = "parent_month" if (start, end) in expected_months else "parent_reference"
        require(control["parents"].keys() <= parents, "确认范围外的父体")
        for parent in sorted(parents):
            row = control["parents"].get(parent, {})
            expected_members = {child for child, mapped in listing.items() if mapped == parent}
            members_match = set(row.get("listed_children", [])) == expected_members
            if not members_match:
                counts["parent_membership_differences"] += 1
                discrepancies.append((tier, start, end, parent, "子体集合", len(expected_members),
                                      len(row.get("listed_children", []))))
            verified = members_match
            pairs = []
            for metric in metric_names:
                components = [parent_days[day][parent][metric] for day in days_between(start, end)]
                local = None if None in components else sum(components)
                provider = number(row.get(metric), metric)
                matches = compare(tier, str(start), str(end), parent, metric, local, provider)
                verified = verified and matches
                pairs.extend((local, provider))
            period_rows.append(("月度窗口" if tier == "parent_month" else "运营复核窗口",
                                start, end, parent, *pairs, "已核对" if verified else "待核"))
    require(expected_months <= checked, "缺少领星月度父体参照报表")
    csv_file(output / "daily-parent-sales.csv", ("美西业务日", "父ASIN（本次Listing）", "销售额USD",
             "订单数", "件数", "对账状态"), day_rows)
    csv_file(output / "monthly-reconciliation.csv", ("类型", "起始业务日", "期末业务日", "父ASIN",
             "逐日销售额USD", "领星父体销售额USD", "逐日订单数", "领星父体订单数", "逐日件数",
             "领星父体件数", "对账状态"), period_rows)
    csv_file(output / "discrepancies.csv", ("比对层级", "起始业务日", "期末业务日", "ASIN", "指标",
             "商品表现或本地汇总", "销量统计或领星父体"), discrepancies)
    summary = {"start": str(first), "closed_through": str(last), "today_excluded": str(today),
               "sid": sid, "currency": scope["currency"], "timezone": scope["timezone"],
               "listing_fingerprint": signature, "parents": len(parents), "children": len(children),
               "operating_children": len(scope["operating_parents"]), "closed_days": len(parent_days),
               "monthly_periods": len(expected_months), "reference_periods": len(checked - expected_months),
               "counts": dict(counts), "discrepancies": len(discrepancies)}
    (output / "sales-audit.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts", type=Path)
    parser.add_argument("output", type=Path, help="新的私有输出目录")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("请指定新的输出目录以保留上次核验记录")
    with tempfile.TemporaryDirectory(dir=args.output.parent) as staging:
        result = Path(staging) / "results"
        result.mkdir()
        summary = verify(args.receipts, result)
        result.rename(args.output)
    print(json.dumps(summary, ensure_ascii=False))
    return int(bool(summary["discrepancies"]))


if __name__ == "__main__":
    raise SystemExit(main())
