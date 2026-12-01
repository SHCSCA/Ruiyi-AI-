"""单店广告日报的数据导入、查询和导出。仅使用 Python 标准库。"""

import csv
import io
import re
import sqlite3
import unicodedata
from contextlib import closing
from datetime import date
from decimal import Decimal, ROUND_HALF_UP


KEY_FIELDS = ("report_date", "ad_type", "campaign_id", "ad_group_id", "child_asin")
METRIC_FIELDS = ("impressions", "clicks", "spend", "ad_orders", "ad_units", "ad_sales")
REQUIRED_FIELDS = set(KEY_FIELDS + METRIC_FIELDS) - {"ad_orders"}
IDENTIFIER_FIELDS = ("campaign_id", "ad_group_id", "child_asin")
CENT = Decimal("0.01")
MONEY_SCALE = 10_000
SCHEMA = """
    CREATE TABLE IF NOT EXISTS pilot_ads_daily (
        store_id TEXT NOT NULL, report_date TEXT NOT NULL, ad_type TEXT NOT NULL,
        campaign_id TEXT NOT NULL, ad_group_id TEXT NOT NULL, child_asin TEXT NOT NULL,
        impressions INTEGER NOT NULL, clicks INTEGER NOT NULL, spend INTEGER NOT NULL,
        ad_orders INTEGER, ad_units INTEGER NOT NULL, ad_sales INTEGER NOT NULL,
        PRIMARY KEY (store_id, report_date, ad_type, campaign_id, ad_group_id, child_asin)
    ) WITHOUT ROWID
"""
FIND = """
    SELECT impressions, clicks, spend, ad_orders, ad_units, ad_sales
    FROM pilot_ads_daily
    WHERE (store_id, report_date, ad_type, campaign_id, ad_group_id, child_asin)
          = (?, ?, ?, ?, ?, ?)
"""
UPSERT = """
    INSERT INTO pilot_ads_daily
        (store_id, report_date, ad_type, campaign_id, ad_group_id, child_asin,
         impressions, clicks, spend, ad_orders, ad_units, ad_sales)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT (store_id, report_date, ad_type, campaign_id, ad_group_id, child_asin)
    DO UPDATE SET impressions = excluded.impressions, clicks = excluded.clicks,
        spend = excluded.spend, ad_orders = excluded.ad_orders,
        ad_units = excluded.ad_units, ad_sales = excluded.ad_sales
"""


def _identifier(field, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 不能为空")
    if any(unicodedata.category(ch) in ("Cc", "Cf") for ch in value):
        raise ValueError(f"{field} 不接受控制字符或不可见格式字符")
    value = value.strip()
    if value[0] in "=+-@":
        raise ValueError(f"{field} 不能以公式字符 =、+、-、@ 开头")
    return value


def _date(value):
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError:
        raise ValueError("report_date 必须是有效的 YYYY-MM-DD 日期") from None
    return value


def _metric(field, value):
    if field == "ad_orders" and not value:
        return None
    if field in ("spend", "ad_sales"):
        if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,4})?", value):
            raise ValueError(f"{field} 需要非负金额，最多 10 位整数和 4 位小数")
        return int(Decimal(value) * MONEY_SCALE)
    if not re.fullmatch(r"[0-9]{1,19}", value) or int(value) > 2**63 - 1:
        raise ValueError(f"{field} 需要非负整数")
    return int(value)


def import_csv(db_path, content: bytes, store_id) -> dict:
    """导入单店标准化广告 CSV。完全相同的重复行合并，不一致则拒绝整批。"""
    store_id = _identifier("store_id", store_id)
    try:
        source = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("CSV 文件必须使用 UTF-8 编码") from None
    reader = csv.DictReader(io.StringIO(source, newline=""), strict=True)
    records = {}
    rows_read = 0
    try:
        headers = reader.fieldnames or []
        if len(set(headers)) != len(headers):
            raise ValueError("CSV 含重复表头")
        missing = REQUIRED_FIELDS.difference(headers)
        if missing:
            raise ValueError("CSV 缺少表头 " + ", ".join(sorted(missing)))
        for row in reader:
            rows_read += 1
            try:
                if None in row or None in row.values():
                    raise ValueError("列数和表头不一致")
                for field in IDENTIFIER_FIELDS:
                    row[field] = _identifier(field, row[field])
                if "store_id" in row and _identifier("store_id", row["store_id"]) != store_id:
                    raise ValueError("store_id 与选中的店铺不一致")
                row = {k: v.strip() for k, v in row.items()}
                _date(row["report_date"])
                row["ad_type"] = row["ad_type"].upper()
                if row["ad_type"] not in ("SP", "SB", "SBV", "SD"):
                    raise ValueError("ad_type 仅接受 SP、SB、SBV 或 SD")
                for key_field in KEY_FIELDS:
                    if not row[key_field]:
                        raise ValueError(f"{key_field} 不能为空")
                key = tuple(row[f] for f in KEY_FIELDS)
                metrics = tuple(_metric(f, row.get(f, "")) for f in METRIC_FIELDS)
                if key in records and records[key] != metrics:
                    raise ValueError("同一店铺、日期、广告类型、活动、广告组及子体有不同数值")
                records[key] = metrics
            except ValueError as exc:
                raise ValueError(f"CSV 第 {reader.line_num} 行：{exc}") from None
    except csv.Error as exc:
        raise ValueError(f"CSV 第 {reader.line_num} 行格式错误：{exc}") from None
    if not records:
        raise ValueError("CSV 没有数据行")

    inserted = updated = unchanged = 0
    with closing(sqlite3.connect(db_path, timeout=15)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(SCHEMA)
        for key, metrics in records.items():
            params = (store_id, *key)
            previous = conn.execute(FIND, params).fetchone()
            if previous == metrics:
                unchanged += 1
                continue
            conn.execute(UPSERT, (*params, *metrics))
            if previous is None:
                inserted += 1
            else:
                updated += 1
    dates = sorted({key[0] for key in records})
    return {
        "store_id": store_id, "rows_read": rows_read, "unique_rows": len(records),
        "inserted": inserted, "updated": updated, "unchanged": unchanged,
        "duplicate_rows": rows_read - len(records), "report_dates": dates,
        "latest_date": dates[-1],
    }


def _percent(numerator, denominator):
    if numerator is None or denominator in (None, 0):
        return None
    return float((Decimal(numerator) * 100 / denominator).quantize(CENT, ROUND_HALF_UP))


def _present(metrics):
    result = dict(metrics)
    result["acos"] = _percent(metrics["spend"], metrics["ad_sales"])
    result["cvr"] = _percent(metrics["ad_orders"], metrics["clicks"])
    for field in ("spend", "ad_sales"):
        value = Decimal(metrics[field]) / MONEY_SCALE
        result[field] = str(value.quantize(CENT, ROUND_HALF_UP))
        result[f"{field}_raw"] = format(value, ".4f")
    return result


def daily_report(db_path, store_id, report_date) -> dict:
    """读取一个店铺一个业务日；合计比率基于原始合计金额或订单计算。"""
    store_id = _identifier("store_id", store_id)
    report_date = _date(report_date)
    rows = []
    totals = dict.fromkeys(METRIC_FIELDS, 0)
    missing_orders = 0
    with closing(sqlite3.connect(db_path, timeout=15)) as conn, conn:
        conn.execute(SCHEMA)
        conn.row_factory = sqlite3.Row
        query = """
            SELECT ad_type, campaign_id, ad_group_id, child_asin,
                   impressions, clicks, spend, ad_orders, ad_units, ad_sales
            FROM pilot_ads_daily WHERE store_id = ? AND report_date = ?
            ORDER BY spend DESC, ad_type, campaign_id, ad_group_id, child_asin
        """
        for row in conn.execute(query, (store_id, report_date)):
            metrics = {f: row[f] for f in METRIC_FIELDS}
            missing_orders += int(metrics["ad_orders"] is None)
            for field, value in metrics.items():
                if value is not None:
                    totals[field] += value
            rows.append({**{f: row[f] for f in KEY_FIELDS if f != "report_date"},
                         **_present(metrics)})
    if missing_orders:
        totals["ad_orders"] = None
    return {"store_id": store_id, "report_date": report_date, "rows": rows,
            "totals": _present(totals), "missing_order_rows": missing_orders}


def report_csv(report) -> bytes:
    """按源金额精度导出明细，未知值留空，提供 BOM 以便 Excel 识别 UTF-8。"""
    fields = ("store_id", *KEY_FIELDS, *METRIC_FIELDS, "acos", "cvr")
    target = io.StringIO(newline="")
    writer = csv.DictWriter(target, fields, extrasaction="ignore")
    writer.writeheader()
    store_id = _identifier("store_id", report["store_id"])
    for row in report["rows"]:
        exported = {**row, "store_id": store_id, "report_date": report["report_date"]}
        for field in IDENTIFIER_FIELDS:
            exported[field] = _identifier(field, row[field])
        for field in ("spend", "ad_sales"):
            exported[field] = row.get(f"{field}_raw", row[field])
        writer.writerow(exported)
    return target.getvalue().encode("utf-8-sig")
