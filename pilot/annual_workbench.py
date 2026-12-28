"""Read a verified, atomically published LingXing evidence index."""
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
import json
import os
from pathlib import Path
import sqlite3

from assemble_reconciliation import PACIFIC
from gotonovo_demo import SID, STORE_ID
from overview_evidence import DailyFact

DEFAULT_PATH = "/var/lib/ruiyi-pilot/annual-evidence/operations.sqlite"
FIELDS = ("cost", "sales", "orders", "units", "clicks")
SCALE = 10000


def index_version():
    path = Path(os.environ.get("RUIYI_ANNUAL_INDEX", DEFAULT_PATH))
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return path.resolve(), stat.st_mtime_ns, stat.st_size, stat.st_ino


def connect(version):
    return sqlite3.connect(version[0].as_uri() + "?mode=ro", uri=True)


@lru_cache(maxsize=2)
def metadata(version):
    with closing(connect(version)) as db:
        return {key: json.loads(value) for key, value in db.execute("SELECT key,value FROM meta")}


def source(store=STORE_ID, sid=SID):
    version = index_version()
    if version:
        scope = metadata(version)["scope"]
        if (scope["store_id"], str(scope["sid"])) == (store, str(sid)):
            return version
    return None


def calendar_window():
    return published_calendar(source())


def published_calendar(version):
    today = datetime.now(PACIFIC).date()
    closed = date.fromisoformat(metadata(version)["scope"]["closed_through"]) if version else None
    return today - timedelta(days=364), today, closed


@lru_cache(maxsize=2)
def closed_facts(version):
    with closing(connect(version)) as db:
        return {date.fromisoformat(day): {child: DailyFact.model_validate(fields)
                for child, fields in json.loads(value).items()}
                for day, value in db.execute("SELECT day,facts FROM daily")}


def attach(matrix, overview):
    version = source(matrix.store_id, matrix.lingxing_sid)
    if not version:
        return overview
    scope = metadata(version)["scope"]
    if scope["operating_parents"] != overview.parent_by_child:
        raise ValueError("年度数据与已发布运营范围不符")
    overlay = closed_facts(version)
    return overview.model_copy(update={"facts": {**overview.facts, **overlay},
        "last_sync": max(filter(None, (overview.last_sync, datetime.fromisoformat(scope["observed_at"]))))})


@lru_cache(maxsize=2)
def parent_days(version):
    with closing(connect(version)) as db:
        return {date.fromisoformat(day): {p: {k: Decimal(str(v)) for k, v in row.items()}
                for p, row in json.loads(payload).items()} for day, payload in db.execute("SELECT day,parents FROM daily")}


def parent_basis(matrix, parent_ids, first, last):
    version = source(matrix.store_id, getattr(matrix, "lingxing_sid", None))
    if not version:
        return None
    scope = metadata(version)["scope"]
    if str(last) < scope["range_start"] or str(first) > scope["closed_through"]:
        return None
    selected = {p: {child for child, parent in scope["current_parents"].items() if parent == p} for p in parent_ids}
    days = {day: {p: rows[p] for p in selected if p in rows}
            for day, rows in parent_days(version).items() if first <= day <= last}
    return {"parents": selected, "days": days, "listing_as_of": scope["observed_at"]}


def latest_observation(version):
    bundle = metadata(version)
    observation = bundle["today"]
    current_path = Path(os.environ.get("RUIYI_TODAY_OBSERVATION", str(version[0].with_name("today-observation.json"))))
    if current_path.is_file():
        fresh = json.loads(current_path.read_text(encoding="utf-8"))
        if (fresh["mapping_sha256"] == bundle["scope"]["listing_fingerprint"] and
                fresh["store_id"] == bundle["scope"]["store_id"] and str(fresh["sid"]) == str(bundle["scope"]["sid"]) and
                fresh["kind"] == "intraday_provisional" and fresh["start_date"] == fresh["end_date"]
                and sorted(r["child_asin"] for r in fresh["records"]) == sorted(bundle["scope"]["current_parents"])
                and datetime.fromisoformat(fresh["queried_at"]) > datetime.fromisoformat(observation["queried_at"])):
            observation = fresh
    return observation


def intraday(matrix, parents, day):
    version = source(matrix.store_id, getattr(matrix, "lingxing_sid", None))
    if not version:
        return None
    bundle = metadata(version)
    observation = latest_observation(version)
    if observation["start_date"] != str(day):
        return None
    selected = {child for child, parent in bundle["scope"]["current_parents"].items() if parent in parents}
    rows = [r for r in observation["records"] if r["child_asin"] in selected]
    if not selected or sorted(r["child_asin"] for r in rows) != sorted(selected):
        return None
    fields = ("total_orders", "total_units", "total_sales")
    totals = {k: str(sum(Decimal(str(r[k])) for r in rows)) if all(r.get(k) is not None for r in rows)
              else None for k in fields}
    return {"sales": totals, "collected_at": observation["queried_at"], "child_count": len(rows),
            "basis": "listing_parent_sales", "provisional": True, "report_date": str(day)}


def latest_inventory(matrix):
    version = source(matrix.store_id, matrix.lingxing_sid)
    if not version:
        return None
    item = metadata(version)["inventory"]
    active = {c.child_asin: c.inventory_detail.listing_active if c.inventory_detail else None
              for p in matrix.parents for c in p.children}
    children = {asin: {**stock, "listing_active": active.get(asin), "inventory_blockers": {}}
                for asin, stock in item["children"].items()}
    return datetime.fromisoformat(item["queried_at"]), children


def metrics(row):
    return {field: (value / SCALE if value is not None and field in ("cost", "sales") else value)
            for field, value in zip(FIELDS, row)}


AGG = ",".join(f"CASE WHEN count({f})=count(*) THEN sum({f}) END" for f in FIELDS)


@lru_cache(maxsize=4)
def read_group_names(path, revision):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def group_name_version(version):
    path = Path(os.environ.get("RUIYI_AD_GROUP_NAMES", version[0].with_name("ad-group-names.json")))
    try:
        stat = path.stat()
        return path, (stat.st_ino, stat.st_mtime_ns, stat.st_size)
    except FileNotFoundError:
        return None


def group_names(version, revision):
    if revision is None:
        return {}
    scope = metadata(version)["scope"]
    snapshot = read_group_names(*revision)
    if (not isinstance(snapshot, dict) or snapshot.get("sid") != int(scope["sid"])
            or not isinstance(snapshot.get("names"), dict)):
        return {}
    return snapshot["names"]


@lru_cache(maxsize=4)
def period_terms(version, first, last):
    terms = []
    with closing(connect(version)) as db:
        for key, word, owners, outside, match, campaign, group, *numbers in db.execute(f"""
                SELECT term,word,owners,outside,match,campaign,grp,{AGG} FROM terms
                WHERE day BETWEEN ? AND ? GROUP BY term ORDER BY sum(clicks) DESC,term""", (first, last)):
            terms.append({"id": key, "word": word, "owners": json.loads(owners), "outside": bool(outside),
                          "match": match, "campaign": campaign, "group": group, **metrics(numbers)})
    return terms


@lru_cache(maxsize=8)
def period_campaigns(version, first, last, names_revision):
    settings = metadata(version)["settings"]
    names = group_names(version, names_revision)
    campaigns = {}
    with closing(connect(version)) as db:
        groups = defaultdict(dict)
        for campaign, group, asin, *numbers in db.execute(f"""
                SELECT campaign,grp,asin,{AGG} FROM parts WHERE day BETWEEN ? AND ?
                GROUP BY campaign,grp,asin ORDER BY campaign,grp,asin""", (first, last)):
            groups[campaign].setdefault(group, {})[asin] = metrics(numbers)
        links = defaultdict(lambda: defaultdict(set))
        for campaign, group, owners in db.execute("SELECT DISTINCT campaign,grp,owners FROM links WHERE day BETWEEN ? AND ?", (first, last)):
            links[campaign][group].update(json.loads(owners))
        for cid, *numbers in db.execute(f"""SELECT campaign,{AGG} FROM activity
                WHERE day BETWEEN ? AND ? GROUP BY campaign""", (first, last)):
            if cid not in groups and cid not in links:
                continue
            settings_row = settings.get(cid, {})
            code, _, native = cid.split("/")
            children = []
            for group in sorted(groups[cid].keys() | links[cid].keys()):
                parts = groups[cid].get(group, {})
                owners = links[cid][group]
                totals = {field: sum(v[field] for v in parts.values()) if all(v[field] is not None for v in parts.values()) else None
                          for field in FIELDS} if parts else dict.fromkeys(FIELDS)
                name = names.get(cid + "/" + group)
                children.append({"id": group, "name": name if isinstance(name, str) else None, "parts": parts, "totals": totals,
                                 "outside": "*" in owners, "related": sorted(owners - {"*"})})
            campaigns[cid] = {"id": cid, "sourceId": native, "type": settings_row.get("format", code),
                "name": settings_row.get("name") or ("活动 · " + native[-6:]),
                "status": (settings_row.get("state") or "unknown").lower(), "budget": settings_row.get("daily_budget"),
                "groups": children, "related": [], "outside": any(g["outside"] for g in children), "totals": metrics(numbers)}
    return list(campaigns.values())


def catalog_period(version, first, last):
    return period_terms(version, first, last), period_campaigns(version, first, last, group_name_version(version))


@lru_cache(maxsize=16)
def directory_counts(version, first, last):
    """Count distinct items at the same ownership grain as the product drill-down."""
    parents = metadata(version)["scope"]["operating_parents"]
    counts = {key: {"terms": 0, "campaigns": 0} for key in {*parents, *parents.values()}}
    with closing(connect(version)) as db:
        for owners, outside, count in db.execute("""
                SELECT owners,outside,count(DISTINCT term) FROM terms
                WHERE day BETWEEN ? AND ? GROUP BY owners,outside""", (first, last)):
            children = set(json.loads(owners)).intersection(parents)
            targets = {parents[c] for c in children}
            if len(children) == 1 and not outside:
                targets.update(children)
            for target in targets:
                counts[target]["terms"] += count
        ids = defaultdict(set)
        params = (first, last)
        for cid, owners in db.execute("SELECT DISTINCT campaign,owners FROM links WHERE day BETWEEN ? AND ?", params):
            ids[cid].update(json.loads(owners))
        for cid, child in db.execute("SELECT DISTINCT campaign,asin FROM parts WHERE day BETWEEN ? AND ?", params):
            ids[cid].add(child)
        for cid, in db.execute("SELECT DISTINCT campaign FROM activity WHERE day BETWEEN ? AND ?", params):
            children = ids[cid].intersection(parents)
            for target in children | {parents[c] for c in children}:
                counts[target]["campaigns"] += 1
    return counts


def term_word(version, key, first, last):
    with closing(connect(version)) as db:
        row = db.execute("SELECT word FROM terms WHERE term=? AND day BETWEEN ? AND ? LIMIT 1", (key, first, last)).fetchone()
        return row[0] if row else None

