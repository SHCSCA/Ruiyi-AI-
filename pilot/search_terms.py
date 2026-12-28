"""Private search-term intake and V5 review rules for the pilot."""
import csv
import hashlib
import io
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from core import MONEY_SCALE, StorageError, _date, _identifier, _metric
import v6_context

MATCH_TYPES = ("EXACT", "PHRASE", "BROAD", "AUTO", "UNKNOWN")
CATEGORIES = ("shower", "faucet", "tub", "unclassified")
MARKS = ("TO_NEGATE", "TO_SCALE", "REVIEWED", "UNMARKED")
RULES = ("WASTE", "PROTECTED", "ACCIDENTAL", "SCALE", "NORMAL")
PACIFIC = ZoneInfo("America/Los_Angeles")
FIELDS = ("store_id", "report_date", "campaign_id", "ad_group_id", "target_asin", "category", "match_type",
          "keyword", "clicks", "ad_orders", "ad_units", "spend", "ad_sales")
EXPORT_FIELDS = ("keyword", "campaign_id", "ad_group_id", "target_asin", "parent_asin", "attribution_scope", "match_type", "category",
                 "clicks", "ad_orders", "ad_units", "spend", "ad_sales", "acos_percentage", "rule_category",
                 "reason", "aba_rank", "weekly_search_volume", "ops_status")
SCHEMA = """
CREATE TABLE IF NOT EXISTS search_term_daily (
    store_id TEXT NOT NULL, report_date TEXT NOT NULL, term_id TEXT NOT NULL,
    campaign_id TEXT NOT NULL, ad_group_id TEXT NOT NULL, target_asin TEXT NOT NULL,
    category TEXT NOT NULL, match_type TEXT NOT NULL, keyword TEXT NOT NULL,
    clicks INTEGER NOT NULL, ad_orders INTEGER, ad_units INTEGER,
    spend INTEGER NOT NULL, ad_sales INTEGER NOT NULL,
    PRIMARY KEY (store_id, report_date, term_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS search_term_marks (
    store_id TEXT NOT NULL, term_id TEXT NOT NULL, ops_status TEXT NOT NULL,
    PRIMARY KEY (store_id, term_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS search_term_lingxing_stores (
    store_id TEXT PRIMARY KEY, sid INTEGER NOT NULL UNIQUE
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS search_term_lingxing_keys (
    store_id TEXT NOT NULL, report_date TEXT NOT NULL, term_id TEXT NOT NULL,
    PRIMARY KEY (store_id, report_date, term_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS search_term_lingxing_days (
    store_id TEXT NOT NULL, report_date TEXT NOT NULL,
    PRIMARY KEY (store_id, report_date)
) WITHOUT ROWID;
"""
UPSERT = """
INSERT INTO search_term_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (store_id, report_date, term_id) DO UPDATE SET
    category=excluded.category, clicks=excluded.clicks, ad_orders=excluded.ad_orders, ad_units=excluded.ad_units,
    spend=excluded.spend, ad_sales=excluded.ad_sales
"""


@dataclass(frozen=True)
class Rules:
    roots: tuple = ("rv", "outdoor", "plastic", "cheap")
    clicks_min: int = 30
    aba_max: int = 50000
    accidental_orders_lt: int = 2
    scale_acos_max: Decimal = Decimal("28")


def store(value):
    return _identifier("store_id", value).upper()


def period(start, end):
    low, high = map(_date, (start, end))
    if low > high:
        raise ValueError("开始日期须早于或等于结束日期")
    return low, high


def classify(row, evidence, rules):
    orders, units = row["ad_orders"], row["ad_units"]
    rank = evidence.get("aba_rank") if evidence else None
    spend, sales = row["spend"], row["ad_sales"]
    acos = Decimal(100 * spend) / sales if sales else None
    tokens = set(re.findall(r"[^\W_]+", row["keyword"].casefold()))
    has_root = any(root.casefold() in tokens for root in rules.roots)
    high_clicks = orders == 0 and row["clicks"] >= rules.clicks_min
    if has_root:
        label, reason = "WASTE", "negative_root"
    elif high_clicks and rank is not None and rank <= rules.aba_max:
        label, reason = "PROTECTED", "aba_core_keyword"
    elif high_clicks:
        label, reason = "WASTE", "high_click_no_order"
    elif orders is not None and 0 < orders < rules.accidental_orders_lt:
        label, reason = "ACCIDENTAL", "few_orders"
    elif orders is not None and orders >= 3 and acos is not None and acos <= rules.scale_acos_max:
        label, reason = "SCALE", "high_conversion"
    else:
        label, reason = "NORMAL", "unknown_orders" if orders is None else "observe"
    pending = reason == "high_click_no_order" and rank is None
    return {**row, "spend": format(Decimal(spend) / MONEY_SCALE, ".4f"),
            "ad_sales": format(Decimal(sales) / MONEY_SCALE, ".4f"),
            "acos_percentage": None if acos is None else format(acos.quantize(Decimal(".01"), rounding=ROUND_HALF_UP), "f"),
            "b2b_bulk_flag": label == "ACCIDENTAL" and units is not None and units >= 3,
            "rule_category": label, "reason": reason, "aba_review_pending": pending,
            "negative_export_ready": label == "WASTE" and not pending and bool(row["target_asin"]),
            "xiyou_enriched": rank is not None, "aba_rank": rank,
            "weekly_search_volume": evidence.get("weekly_search_volume") if evidence else None}


def connection(path):
    if v6_context.enabled():
        raise StorageError("V6 模式不允许访问本地搜索词库")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        db = sqlite3.connect(path, timeout=10)
        try:
            db.row_factory = sqlite3.Row
            db.executescript(SCHEMA)
        except BaseException:
            db.close()
            raise
        return db
    except (OSError, sqlite3.Error) as exc:
        raise StorageError("搜索词试点库暂不可用") from exc


def normalized_row(row, store_id):
    if None in row or any(value is None for value in row.values()):
        raise ValueError("CSV 中存在缺列或多列的记录")
    if store(row["store_id"].strip()) != store_id:
        raise ValueError("搜索词 CSV 含其他店铺的记录")
    day = _date(row["report_date"].strip())
    if day >= datetime.now(PACIFIC).date().isoformat():
        raise ValueError("搜索词日期须为已结束的美西业务日")
    campaign, group, keyword = (_identifier(key, row[key]) for key in ("campaign_id", "ad_group_id", "keyword"))
    asin, category, match_type = (row[key].strip() for key in ("target_asin", "category", "match_type"))
    if (asin and not re.fullmatch(r"[A-Z0-9]{10}", asin)) or (category and category not in CATEGORIES):
        raise ValueError("子 ASIN 或品类格式不符合试点范围")
    if match_type not in MATCH_TYPES:
        raise ValueError("匹配方式须为 EXACT、PHRASE、BROAD、AUTO 或 UNKNOWN")
    payload = json.dumps([campaign, group, asin, match_type, keyword], ensure_ascii=False, separators=(",", ":"))
    term_id = hashlib.sha256(payload.encode()).hexdigest()
    metrics = tuple(None if key == "ad_units" and not row[key].strip() else _metric(key, row[key].strip())
                    for key in ("clicks", "ad_orders", "ad_units", "spend", "ad_sales"))
    return (store_id, day, term_id, campaign, group, asin, category, match_type, keyword, *metrics)


def import_terms(path, content, store_id):
    if v6_context.enabled():
        raise StorageError("搜索词 CSV 尚未接入 V6 隔离导入")
    store_id = store(store_id)
    try:
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        columns = reader.fieldnames or []
        if len(set(columns)) != len(columns) or not set(FIELDS).issubset(columns):
            raise ValueError("搜索词 CSV 缺少必需列或存在重复列名")
        entries = {}
        for row in reader:
            entry = normalized_row(row, store_id)
            key = entry[:3]
            if key in entries and entry != entries[key]:
                raise ValueError("同一业务日的搜索词存在冲突记录")
            entries[key] = entry
    except (csv.Error, UnicodeDecodeError) as exc:
        raise ValueError("搜索词报表须为有效的 UTF-8 CSV") from exc
    if not entries:
        raise ValueError("搜索词报表缺少明细记录")
    with closing(connection(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if any(db.execute("SELECT 1 FROM search_term_lingxing_keys WHERE (store_id, report_date, term_id) = (?, ?, ?)",
                          key).fetchone() for key in entries):
            raise ValueError("CSV 与领星日包管理的搜索词重复，须通过领星日包更新")
        db.executemany(UPSERT, entries.values())
    return {"rows": len(entries), "store_id": store_id}


def replace_lingxing_days(path, store_id, sid, days):
    changes = {}
    with closing(connection(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        bound = db.execute("SELECT store_id, sid FROM search_term_lingxing_stores WHERE store_id=? OR sid=?",
                           (store_id, sid)).fetchall()
        if bound and any(tuple(row) != (store_id, sid) for row in bound):
            raise ValueError("试点店铺与已入库的领星 sid 绑定不一致")
        db.execute("INSERT OR IGNORE INTO search_term_lingxing_stores VALUES (?, ?)", (store_id, sid))
        for day, entries in days.items():
            prior = {}
            for row in db.execute("""
                SELECT d.*, k.term_id IS NOT NULL AS owned
                FROM search_term_daily AS d LEFT JOIN search_term_lingxing_keys AS k
                  USING (store_id, report_date, term_id)
                WHERE d.store_id=? AND d.report_date=?
            """, (store_id, day)):
                term = row["term_id"]
                if row["owned"]:
                    prior[term] = tuple(row)[:-1]
                elif term in entries:
                    raise ValueError(f"{day} 的领星日包与已手工上传的条目重复，未替换该批数据")
            removed = [(store_id, day, term) for term in prior.keys() - entries.keys()]
            added = entries.keys() - prior.keys()
            updated = [entry for term, entry in entries.items() if term in prior and prior[term] != entry]
            db.executemany("DELETE FROM search_term_lingxing_keys WHERE (store_id,report_date,term_id)=(?,?,?)", removed)
            db.executemany("DELETE FROM search_term_daily WHERE (store_id,report_date,term_id)=(?,?,?)", removed)
            db.executemany(UPSERT, [*(entries[term] for term in added), *updated])
            db.executemany("INSERT INTO search_term_lingxing_keys VALUES (?, ?, ?)",
                           [(store_id, day, term) for term in added])
            db.execute("INSERT OR IGNORE INTO search_term_lingxing_days VALUES (?, ?)", (store_id, day))
            changes[day] = {"inserted": len(added), "updated": len(updated), "removed": len(removed),
                            "unchanged": len(entries) - len(added) - len(updated)}
    return changes


def aggregate(path, store_id, start, end, category="ALL", match_type="ALL", search=""):
    store_id = store(store_id)
    start, end = period(start, end)
    if category not in ("ALL", *CATEGORIES) or match_type not in ("ALL", *MATCH_TYPES):
        raise ValueError("品类或匹配筛选无效")
    if v6_context.enabled():
        import v6_terms
        return v6_terms.runtime(v6_terms.search_rows, store_id, start, end, category, match_type, search)
    with closing(connection(path)) as db:
        return grouped_rows(db, store_id, start, end, category, match_type, search)


def grouped_rows(db, store_id, start, end, category, match_type, search, *, lingxing_only=False):
    source_filter = """
        AND EXISTS (
            SELECT 1 FROM search_term_lingxing_keys AS source
            WHERE (source.store_id, source.report_date, source.term_id) = (d.store_id, d.report_date, d.term_id)
        )
    """ if lingxing_only else ""
    result = db.execute(f"""
            SELECT d.term_id, d.campaign_id, d.ad_group_id, d.target_asin, d.match_type, d.keyword,
                   CASE WHEN MIN(d.category) = MAX(d.category) THEN MAX(d.category) ELSE '' END AS category,
                   SUM(d.clicks) AS clicks, SUM(d.spend) AS spend, SUM(d.ad_sales) AS ad_sales,
                   CASE WHEN COUNT(d.ad_orders) = COUNT(*) THEN SUM(d.ad_orders) END AS ad_orders,
                   CASE WHEN COUNT(d.ad_units) = COUNT(*) THEN SUM(d.ad_units) END AS ad_units,
                   COALESCE(m.ops_status, 'UNMARKED') AS ops_status
            FROM search_term_daily AS d LEFT JOIN search_term_marks AS m
                  ON m.store_id=d.store_id AND m.term_id=d.term_id
            WHERE d.store_id=? AND d.report_date BETWEEN ? AND ?
                  AND (?='ALL' OR d.match_type=?) AND INSTR(LOWER(d.keyword), LOWER(?))
                  {source_filter}
            GROUP BY d.term_id
            HAVING (?='ALL' OR (MIN(d.category) = MAX(d.category) AND MIN(d.category)=?))
            ORDER BY clicks DESC, d.keyword, d.term_id
        """, (store_id, start, end, match_type, match_type, search.strip(), category, category))
    return [dict(row) for row in result]


def review_window(path, store_id, start, end, category, *, lingxing_keyword=None, verified_sid=None, coverage_only=False):
    """Read the queue and ingestion evidence from one selected backend."""
    store_id = store(store_id)
    start, end = period(start, end)
    if v6_context.enabled():
        import v6_terms
        return v6_terms.runtime(v6_terms.review_window, store_id, start, end, category,
                                lingxing_keyword=lingxing_keyword, verified_sid=verified_sid,
                                coverage_only=coverage_only)
    try:
        if not path.exists():
            return [], set(), set()
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            if "search_term_daily" not in tables:
                return [], set(), set()
            if verified_sid is not None and ("search_term_lingxing_stores" not in tables or db.execute(
                "SELECT 1 FROM search_term_lingxing_stores WHERE store_id=? AND sid=?", (store_id,verified_sid)
            ).fetchone() is None):
                return [], set(), set()
            values = (store_id, start, end)
            if lingxing_keyword is not None:
                # A row key proves origin, but a daily receipt proves complete coverage.
                if not {"search_term_lingxing_days", "search_term_lingxing_keys"} <= tables:
                    return [], set(), set()
                closed = {row[0] for row in db.execute(
                    "SELECT report_date FROM search_term_lingxing_days WHERE store_id=? AND report_date BETWEEN ? AND ?", values)}
                rows = grouped_rows(db, store_id, start, end, category, "ALL", lingxing_keyword, lingxing_only=True)
                return [row for row in rows if row["keyword"].casefold() == lingxing_keyword.casefold()], closed, closed
            observed = {row[0] for row in db.execute(
                "SELECT DISTINCT report_date FROM search_term_daily WHERE store_id=? AND report_date BETWEEN ? AND ?", values)}
            verified = set()
            if verified_sid is None and "search_term_lingxing_keys" in tables:
                verified.update(row[0] for row in db.execute(
                    "SELECT DISTINCT report_date FROM search_term_lingxing_keys WHERE store_id=? AND report_date BETWEEN ? AND ?", values))
            if "search_term_lingxing_days" in tables:
                verified.update(row[0] for row in db.execute(
                    "SELECT report_date FROM search_term_lingxing_days WHERE store_id=? AND report_date BETWEEN ? AND ?", values))
            rows = [] if coverage_only else grouped_rows(db, store_id, start, end, category, "ALL", "")
            return rows, observed | verified, verified
    except (OSError, sqlite3.Error) as exc:
        raise StorageError("搜索词覆盖暂不可读") from exc


def pending_review(row):
    return row["ops_status"] == "UNMARKED" and row["rule_category"] != "NORMAL"


def change_marks(path, store_id, term_ids, status, *, allowed=None, actor=None, first=None, last=None, expected=None):
    store_id = store(store_id)
    if status not in MARKS or not term_ids or len(set(term_ids)) != len(term_ids):
        raise ValueError("复核标记或条目列表无效")
    if v6_context.enabled():
        import v6_terms
        if allowed is not None and not set(term_ids) <= allowed:
            raise ValueError("部分搜索词不在本店铺范围内")
        return len(v6_terms.runtime(v6_terms.change, "ops", term_ids, status, actor, store=store_id,
                                    first=first, last=last, expected=expected))
    pairs = [(store_id, term) for term in term_ids]
    with closing(connection(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if allowed is None:
            allowed = {term for pair in pairs for term, in db.execute(
                "SELECT term_id FROM search_term_daily WHERE store_id=? AND term_id=? LIMIT 1", pair)}
        if not set(term_ids) <= allowed:
            raise ValueError("部分搜索词不在本店铺范围内")
        if status == "UNMARKED":
            db.executemany("DELETE FROM search_term_marks WHERE store_id=? AND term_id=?", pairs)
        else:
            db.executemany("""INSERT INTO search_term_marks VALUES (?, ?, ?)
                             ON CONFLICT (store_id,term_id) DO UPDATE SET ops_status=excluded.ops_status""",
                           [(*pair, status) for pair in pairs])
    return len(pairs)


def export_terms(rows, negatives_only=False):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, EXPORT_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        mark = row["ops_status"]
        if mark == "UNMARKED" or negatives_only and mark != "TO_NEGATE":
            continue
        if mark == "TO_NEGATE" and not row["negative_export_ready"]:
            continue
        writer.writerow(row)
    return output.getvalue().encode("utf-8-sig")
