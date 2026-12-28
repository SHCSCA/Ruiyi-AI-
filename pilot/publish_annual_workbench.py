"""Build a private workbench index from the completed annual collection."""
import argparse
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from annual_workbench import FIELDS, SCALE
from gotonovo_demo import SID, STORE_ID
from verify_annual_sales import days_between, require, verify

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE daily(day TEXT PRIMARY KEY,facts TEXT NOT NULL,parents TEXT NOT NULL);
CREATE TABLE terms(day TEXT,term TEXT,word TEXT,owners TEXT,outside INTEGER,match TEXT,campaign TEXT,grp TEXT,
                   cost INTEGER,sales INTEGER,orders INTEGER,units INTEGER,clicks INTEGER);
CREATE TABLE parts(day TEXT,campaign TEXT,grp TEXT,asin TEXT,cost INTEGER,sales INTEGER,orders INTEGER,units INTEGER,clicks INTEGER);
CREATE TABLE links(day TEXT,campaign TEXT,grp TEXT,owners TEXT);
CREATE TABLE activity(day TEXT,campaign TEXT,cost INTEGER,sales INTEGER,orders INTEGER,units INTEGER,clicks INTEGER);
"""
INDEXES = """
CREATE INDEX terms_day ON terms(day);
CREATE INDEX terms_id ON terms(term,day);
CREATE INDEX parts_day ON parts(day);
CREATE INDEX links_day ON links(day);
CREATE INDEX activity_day ON activity(day);
"""


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def read(path):
    with (gzip.open(path, "rt", encoding="utf-8") if path.suffix == ".gz" else path.open(encoding="utf-8")) as stream:
        return json.load(stream)


def cid(kind, row):
    return "/".join((kind, str(row["profile_id"]), str(row["campaign_id"])))


def amounts(row):
    result = []
    for field in FIELDS:
        if row.get(field) is None:
            result.append(None)
            continue
        value = Decimal(str(row[field])) * (SCALE if field in {"cost", "sales"} else 1)
        require(value.is_finite() and value == int(value), "广告来源精度有误")
        result.append(int(value))
    return result


def daily_sources(bundle, day, sid, names):
    require(str(bundle["sid"]) == str(sid) and bundle["day"] == day, "广告日包日期或店铺有误")
    sources = {}
    for name in names:
        node = bundle["sources"][name]
        rows = node["records"]
        require(node["status"] == ("rows" if rows else "empty") and
                all(r["report_date"] == day for r in rows), f"{day} {name} 来源未完成")
        sources[name] = rows
    return sources


def direct_sales_by_child(sources, pilot):
    """Sum SP/SD same-SKU attribution without assigning shared brand sales."""
    by_child = defaultdict(lambda: defaultdict(list))
    for kind in ("sp", "sd"):
        for row in sources[kind + "_products"]:
            if row.get("asin") in pilot:
                by_child[row["asin"]][kind].append((row.get("cost"), row.get("same_sales")))
    return by_child


def verified_direct_sales(row, parts):
    expected = row.get("spend")
    if expected is None:
        return None
    total = Decimal(0)
    covered_spend = Decimal(0)
    for kind in ("sp", "sd"):
        source = parts.get(kind, ())
        expected_spend = row.get("ads_" + kind + "_cost")
        if expected_spend is None or any(cost in (None, "") or sales in (None, "") for cost, sales in source):
            return None
        cost = sum((Decimal(str(value)) for value, _ in source), Decimal(0))
        if cost != Decimal(str(expected_spend)):
            return None
        total += sum((Decimal(str(sales)) for _, sales in source), Decimal(0))
        covered_spend += cost
    if covered_spend != Decimal(str(expected)) or any(
        row.get(key) is None or Decimal(str(row[key])) != 0 for key in ("shared_ads_sb_cost", "shared_ads_sbv_cost")
    ):
        return None
    return total


def index_ads(db, root, scope, day, creative_map):
    filename = day + ".json.gz"
    pilot = scope["operating_parents"].keys()
    sources = daily_sources(read(root / "ad-sources" / filename), day, scope["sid"],
        ("sp_products", "sd_products", "sp_campaigns", "sb_campaigns", "sd_campaigns", "sp_search_keywords", "sp_search_targets"))
    brand = daily_sources(read(root / "brand-sources" / filename), day, scope["sid"], ("sb_creative_daily",))
    owners = defaultdict(set)
    parts, terms, links = [], [], []
    for code in ("SP", "SD"):
        for row in sources[code.lower() + "_products"]:
            campaign, group = cid(code, row), str(row["ad_group_id"])
            child = row.get("asin")
            owners[campaign, group].add(child if child in pilot else "*")
            if child in pilot:
                parts.append((day, campaign, group, child, *amounts(row)))
    for row in brand["sb_creative_daily"]:
        campaign, group = cid("SB", row), str(row["ad_group_id"])
        options = creative_map.get((campaign, group), [])
        exact = [c for c in options if row.get("ad_creative_id") and c.get("ad_creative_id") == row["ad_creative_id"]]
        matches = exact or (options if len(options) == 1 and not row.get("ad_creative_id") else [])
        for creative in matches:
            owners[campaign, group].update(c if c in pilot else "*" for c in creative.get("asin") or ())
    for (campaign, group), children in owners.items():
        if children & pilot:
            links.append((day, campaign, group, encoded(sorted(children))))
    for source_name in ("sp_search_keywords", "sp_search_targets"):
        for row in sources[source_name]:
            campaign, group = cid("SP", row), str(row["ad_group_id"])
            children = owners[campaign, group]
            if not (children & pilot):
                continue
            word = " ".join(str(row.get("query") or "").lower().split())
            if not word:
                continue
            members = encoded(sorted(children & pilot))
            outside, match = int("*" in children), row.get("match_type") or "UNKNOWN"
            key = hashlib.sha256(encoded([campaign, group, word, match, members, outside]).encode()).hexdigest()
            terms.append((day, key, word, members, outside, match, campaign, group, *amounts(row)))
    activities = [(day, cid(code, row), *amounts(row)) for code in ("SP", "SB", "SD")
                  for row in sources[code.lower() + "_campaigns"]]
    db.executemany("INSERT INTO parts VALUES(?,?,?,?,?,?,?,?,?)", parts)
    db.executemany("INSERT INTO terms VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", terms)
    db.executemany("INSERT INTO links VALUES(?,?,?,?)", links)
    db.executemany("INSERT INTO activity VALUES(?,?,?,?,?,?,?)", activities)
    return direct_sales_by_child(sources, pilot)


def publish(root, target):
    root = root.resolve()
    manifest = read(root / "manifest.json")
    scope = read(root / "scope.json")
    require((scope["store_id"], int(scope["sid"])) == (STORE_ID, SID), "回执与试点店铺不符")
    first, last = (date.fromisoformat(scope[key]) for key in ("range_start", "closed_through"))
    days = list(days_between(first, last))
    required = {"scope.json", "ads-review-input.json", "campaign-settings.json.gz", "inventory.json.gz",
                "today.json.gz", "parent-controls.json.gz"}
    required.update(f"{group}/{day}.json.gz" for day in days for group in ("sales","daily","ad-sources","brand-sources"))
    require(required <= manifest.keys(), "清单缺少年度来源")
    for name in sorted(required):
        require(hashlib.sha256((root / name).read_bytes()).hexdigest() == manifest[name], "回执摘要不符 " + name)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        folder = Path(staging)
        audit = verify(root, folder)
        require(audit["discrepancies"] == 0, "销售对账存在差异，保留上次发布")
        catalog = read(root / "ads-review-input.json")["productCatalog"]
        require({v["id"]:v["family"] for v in catalog["products"]} == scope["operating_parents"], "商品目录与运营子体不符")
        config = read(root / "campaign-settings.json.gz")
        settings, creatives = {}, defaultdict(list)
        for code in ("SP", "SB", "SD"):
            for row in config[code.lower() + "_campaign_settings"]:
                settings[cid(code, row)] = {k: row.get(k) for k in ("name", "state", "daily_budget")}
        for row in config["sb_creatives"]:
            campaign = cid("SB", row)
            creatives[campaign, str(row["ad_group_id"])].append(row)
        for campaign, rows in [(c, [v for (k, _), vals in creatives.items() if k == c for v in vals])
                               for c in {k for k, _ in creatives}]:
            if rows and all("VIDEO" in str(v.get("creative_type") or "").upper() or v.get("video_creatives") for v in rows):
                settings.setdefault(campaign, {})["format"] = "SBV"
        today = read(root / "today.json.gz")["observation"]
        require(today["kind"] == "intraday_provisional" and today["start_date"] == today["end_date"] == scope["today"]
                and today["mapping_sha256"] == scope["listing_fingerprint"] and
                sorted(r["child_asin"] for r in today["records"]) == sorted(scope["current_parents"]), "当日观察范围不符")
        inventory = read(root / "inventory.json.gz")
        stocks = defaultdict(list)
        for row in inventory["records"]:
            if row["scope"] == "selected_store":
                stocks[row["child_asin"]].append(row)
        quantities = {"fba_available": ("afn_fulfillable_quantity",),
                      "fba_inbound": ("afn_inbound_shipped_quantity", "afn_inbound_receiving_quantity")}
        require(stocks.keys() == scope["operating_parents"].keys(), "库存商品范围不符")
        stock = {asin: {key: sum(r[f] for r in rows for f in fields) if all(r.get(f) is not None for r in rows for f in fields)
                        else None for key, fields in quantities.items()} for asin, rows in stocks.items()}
        meta = {"scope": scope, "audit": audit, "catalog": catalog, "settings": settings, "settings_as_of": config["observed_at"],
                "today": today, "inventory": {"queried_at": inventory["queried_at"], "children": stock}}
        output = folder / "operations.sqlite"
        with closing(sqlite3.connect(output)) as db, db:
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO meta VALUES(?,?)", [(k, encoded(v)) for k,v in meta.items()])
            for day in days:
                stamp = str(day)
                records = read(root / "daily" / (stamp + ".json.gz"))["records"]
                direct = index_ads(db, root, scope, stamp, creatives)
                parents = defaultdict(lambda: defaultdict(int))
                facts = {}
                for row in records:
                    asin = row["child_asin"]
                    for field in ("total_sales", "total_orders", "total_units"):
                        parents[scope["current_parents"][asin]][field] += Decimal(str(row[field]))
                    if asin in scope["operating_parents"]:
                        values = {k: row.get(k) for k in ("total_sales","total_orders","total_units","spend","ad_sales","ad_orders","ad_units","ad_clicks")}
                        values["direct_ad_sales"] = verified_direct_sales(row, direct.get(asin, {}))
                        natural = row.get("natural_orders_derived")
                        values["natural_orders"] = natural if natural is not None and natural >= 0 else None
                        facts[asin] = values
                db.execute("INSERT INTO daily VALUES(?,?,?)", (stamp, encoded(facts), encoded(parents)))
            db.executescript(INDEXES)
        os.chmod(output, 0o640)
        os.replace(output, target)
    return audit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(publish(args.receipts, args.output), ensure_ascii=False))

