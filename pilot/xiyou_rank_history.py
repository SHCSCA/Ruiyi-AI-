"""Read Xiyou's daily rank trend, retain private snapshots, and compare exactly seven days."""
import argparse
import http.client
import json
import os
import re
import sqlite3
import stat
import sys
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

import v6_context

from mcp_check import (
    XIYOU_DAILY_RANK, XIYOU_RANK_PAGE_SIZE, CheckError, HTTPSClient, SERVICES, call_wrapper, catalog, tool_data, visible_header,
)

TOOL = "get_asin_keyword_rank_trends"
SERVICE = SERVICES["xiyou"]
RANK_DB_ENV = "RUIYI_XIYOU_RANK_DB"
PACIFIC = ZoneInfo("America/Los_Angeles")
RANK_TYPES = ("organic", "advertising")
POSITION_TYPES = {"or": "organic", "sp": "advertising", "sb": "advertising", "sbv": "advertising"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS rank_snapshots (
    marketplace TEXT NOT NULL, child_asin TEXT NOT NULL, keyword TEXT NOT NULL,
    rank_type TEXT NOT NULL CHECK (rank_type IN ('organic', 'advertising')),
    snapshot_date TEXT NOT NULL, observed_at TEXT NOT NULL,
    total_rank INTEGER NOT NULL CHECK (total_rank > 0),
    position TEXT NOT NULL, page_rank INTEGER,
    PRIMARY KEY (marketplace, child_asin, keyword, rank_type, snapshot_date)
)
"""
UPSERT = """
INSERT INTO rank_snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (marketplace, child_asin, keyword, rank_type, snapshot_date)
DO UPDATE SET observed_at=excluded.observed_at, total_rank=excluded.total_rank,
              position=excluded.position, page_rank=excluded.page_rank
WHERE excluded.observed_at > rank_snapshots.observed_at
"""


class CachedRank(BaseModel):
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    rank_type: Literal["organic", "advertising"]
    rank: int = Field(gt=0)
    position: Literal["or", "sp", "sb", "sbv"]
    page_rank: int | None = Field(gt=0)
    page: int | None = Field(default=None, gt=0)


class RankEvidence(BaseModel):
    observed_at: str
    source_days: int = Field(ge=0, le=8)
    rows: list[CachedRank] = Field(max_length=16)


def fetch_rank_evidence(token, asin, keyword, end):
    snapshots, days = live_read(token, asin, keyword, end - timedelta(days=7), end)
    return {"observed_at": datetime.now(timezone.utc).isoformat(), "source_days": days,
            "rows": [observation(day, kind, entry)
                     for (day, kind), entry in sorted(snapshots.items())]}


def lookup_ranks(asin, keyword, end):
    if v6_context.enabled():
        raise CheckError("rank_refresh_not_enabled")
    from xiyou_cache import cache_from_env, key_for

    token = os.environ.get(SERVICE.key_env)
    fetch = (lambda: fetch_rank_evidence(token, asin, keyword, end)) if token else None
    return cache_from_env().lookup(key_for(asin, keyword, end), RankEvidence, fetch)


def strict_date(value):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value:
            return day
    except (TypeError, ValueError):
        pass
    raise CheckError("invalid_snapshot_date")


def candidate_rank(entry, position_field="displayPosition"):
    position = entry.get(position_field)
    if not isinstance(position, str):
        raise CheckError("invalid_rank_position")
    position = position.lower()
    if position not in POSITION_TYPES:
        return None
    rank = entry.get("totalRank")
    if rank is None or type(rank) is int and rank == 0:
        return None
    if type(rank) is not int or not 0 < rank <= 2 ** 31 - 1:
        raise CheckError("invalid_absolute_rank")
    page, within = entry.get("page"), entry.get("pageRank")
    for value in (page, within):
        if value is not None and (type(value) is not int or not 0 <= value <= 2 ** 31 - 1):
            raise CheckError("invalid_page_rank")
    # Keep the historical tuple wire shape for a total-only observation.
    row = (rank, position, within or None)
    return POSITION_TYPES[position], row + (page,) if page and within else row


def observation(day, kind, entry):
    return dict(day=day.isoformat(), rank_type=kind, rank=entry[0], position=entry[1],
                page_rank=entry[2], page=entry[3] if len(entry)==4 else None)


def best_positions(entries, position_field="displayPosition", *, prefer_sp=True):
    def order(item):
        rank, position, within = item[:3]
        # Never combine a page from one placement with a rank from another.
        priority = {"sp":0, "sb":1, "sbv":2, "or":0}[position] if prefer_sp else 0
        return priority, rank, position, len(item)!=4, within or 2**31

    positions = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise CheckError("invalid_rank_entry")
        if (candidate := candidate_rank(entry, position_field)) is None:
            continue
        rank_type, item = candidate
        current = positions.get(rank_type)
        if current is None or order(item) < order(current):
            positions[rank_type] = item
    return positions


def trend_days(payloads, start, end, *, prefer_sp=True):
    payloads = list(payloads)
    if not payloads or not isinstance(payloads[0], dict):
        raise CheckError("missing_rank_response")
    payload = payloads[0]
    if any(item != payload for item in payloads[1:]):
        raise CheckError("inconsistent_rank_response_representations")
    if payload.get("status") != 200 or not isinstance(payload.get("data"), dict):
        raise CheckError("rank_source_rejected")
    trends = payload["data"].get("trends")
    if not isinstance(trends, list):
        raise CheckError("invalid_rank_trends")
    dates, snapshots = set(), {}
    for point in trends:
        if not isinstance(point, dict) or not isinstance(point.get("displayPositions"), list):
            raise CheckError("invalid_rank_day")
        day = strict_date(point.get("date"))
        if day in dates or not start <= day <= end:
            raise CheckError("duplicate_or_out_of_scope_rank_date")
        dates.add(day)
        entries = point["displayPositions"]
        positions = best_positions(entries, prefer_sp=prefer_sp or any(
            isinstance(e, dict) and e.get("page") and e.get("pageRank") for e in entries))
        snapshots.update({(day, kind): item for kind, item in positions.items()})
    return snapshots, dates


def parse_trends(payloads, start, end):
    # The offline legacy importer keeps its original best-total rule for
    # historical payloads with no page. The PG job always requests SP first.
    snapshots, dates = trend_days(payloads, start, end, prefer_sp=False)
    return snapshots, len(dates)


def live_read(credential, asin, keyword, start, end):
    if v6_context.enabled():
        raise CheckError("rank_refresh_not_enabled")
    if not visible_header(credential):
        raise CheckError("invalid_credential_format")
    client = HTTPSClient(SERVICE, credential, 15)
    schema = catalog(client, credential).get(TOOL)
    args = {"country": "US", "asin": asin, "keyword": keyword,
            "start_date": start.isoformat(), "end_date": end.isoformat()}
    if not isinstance(schema, dict) or set(schema.get("required", [])) != args.keys() or (
        any(schema.get("properties", {}).get(key, {}).get("type") != "string" for key in args)
    ):
        raise CheckError("rank_tool_contract_changed")
    reply = call_wrapper(client, TOOL, args, 2100)
    return parse_trends(tool_data(reply), start, end)


def rank_date_flags(value, day):
    """Shadow comparison only. Keep the supplier-offset date filter below unchanged."""
    at = datetime.fromisoformat(value)
    if at.utcoffset() is None:
        return True, False, False
    return False, at.date() == day, at.astimezone(PACIFIC).date() == day


def daily_status(obs):
    # An exact word, an empty ranks list or only other placements is not evidence
    # of absence. Keep source_days intact for the legacy evidence reader.
    return "ranked" if obs and obs["rows"] else "unobserved"


def parse_daily_ranks(payloads, words, day, observed_at, *, prefer_sp=True):
    payloads = list(payloads)
    if not payloads or not isinstance(payloads[0], dict) or any(panel != payloads[0] for panel in payloads[1:]):
        raise CheckError("invalid_daily_rank_response")
    payload = payloads[0]
    data = payload.get("data")
    cost = payload.get("cost_credits")
    if payload.get("status") != 200 or not isinstance(data, dict) or type(cost) is not int or cost not in (0, 1):
        raise CheckError("daily_rank_source_rejected")
    period, rows, total = data.get("queryPeriod"), data.get("list"), data.get("total")
    if (not isinstance(period, dict) or (period.get("startDate"), period.get("endDate")) != (day.isoformat(),) * 2
            or not isinstance(rows, list) or len(rows) > XIYOU_RANK_PAGE_SIZE
            or type(total) is not int or total < len(rows)):
        raise CheckError("invalid_daily_rank_scope")
    result = {word: {"observed_at": observed_at, "source_days": 0, "rows": []} for word in words}
    matched = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("country") != "US" or not isinstance(row.get("searchTerm"), str):
            raise CheckError("invalid_daily_rank_keyword")
        word = row["searchTerm"].strip().lower()
        if word not in result:
            continue
        if word in matched or not isinstance(row.get("ranks"), list):
            raise CheckError("invalid_daily_rank_keyword")
        matched.add(word)
        dated = []
        for entry in row["ranks"]:
            try:
                rank_time = datetime.fromisoformat(entry["rankTime"])
                if rank_time.utcoffset() is None or rank_time.date() != day:
                    continue
            except (KeyError, TypeError, ValueError):
                raise CheckError("invalid_daily_rank_time") from None
            dated.append(entry)
        if row["ranks"] and not dated:
            continue
        by_kind = best_positions(dated, "position", prefer_sp=prefer_sp or any(
            e.get("page") and e.get("pageRank") for e in dated))
        result[word].update(source_days=1, rows=[observation(day, kind, item)
                                               for kind, item in by_kind.items()])
    return result


def fetch_daily_ranks(token, asin, words, day):
    if v6_context.enabled():
        raise CheckError("rank_refresh_not_enabled")
    client = HTTPSClient(SERVICE, token, 15)
    schema = catalog(client, token).get(XIYOU_DAILY_RANK)
    required = set(("country", "asin", "start_date", "end_date"))
    properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
    if (not isinstance(schema, dict) or set(schema.get("required", [])) != required
            or any(properties.get(key, {}).get("type") != expected for key, expected in
                   (("country", "string"), ("asin", "string"), ("start_date", "string"), ("end_date", "string"),
                    ("filters", "array"), ("page", "integer"), ("page_size", "integer")))):
        raise CheckError("daily_rank_tool_contract_changed")
    args = {"country": "US", "asin": asin, "start_date": day.isoformat(), "end_date": day.isoformat(),
            "filters": [{"field": "searchTerm", "type": "or", "filter": words}], "page": 1, "page_size": XIYOU_RANK_PAGE_SIZE}
    reply = call_wrapper(client, XIYOU_DAILY_RANK, args, 2110)
    return parse_daily_ranks(tool_data(reply), words, day, datetime.now(timezone.utc).isoformat(),
                             prefer_sp=False)


def snapshot_rows(asin, keyword, snapshots, observed_at):
    if observed_at.utcoffset() is None:
        raise CheckError("invalid_observation_time")
    observed = observed_at.astimezone(timezone.utc).isoformat(timespec="microseconds")
    return [("US", asin, keyword.strip().lower(), rank_type, day.isoformat(), observed, *item[:3])
            for (day, rank_type), item in snapshots.items()]


def write_batch(path, rows):
    if v6_context.enabled():
        import v6_terms
        return v6_terms.runtime(v6_terms.write_batch, rows)
    path.touch(mode=0o600, exist_ok=True)
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise CheckError("rank_database_requires_private_permissions")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(SCHEMA)
        before = connection.total_changes
        connection.executemany(UPSERT, rows)
        return connection.total_changes - before


def write_snapshots(path, asin, keyword, snapshots, observed_at):
    return write_batch(path, snapshot_rows(asin, keyword, snapshots, observed_at))


def snapshot_path():
    if v6_context.enabled():
        return None
    location = os.environ.get(RANK_DB_ENV)
    return Path(location) if location else None


def refresh_configured():
    if v6_context.enabled():
        return False
    path = snapshot_path()
    if not path or not path.parent.is_dir() or not visible_header(os.environ.get(SERVICE.key_env)):
        return False
    from xiyou_cache import ENV_KEYS

    return all(os.environ.get(name) for name in ENV_KEYS)


def refresh_daily(asin, words, day):
    if v6_context.enabled():
        return {"status": "PENDING_CONFIGURATION", "live_calls": 0, "refreshed_keywords": 0,
                "requested_keywords": len(words)}
    path, token = snapshot_path(), os.environ.get(SERVICE.key_env)
    if not refresh_configured():
        return {"status": "PENDING_CONFIGURATION", "live_calls": 0, "refreshed_keywords": 0, "requested_keywords": len(words)}
    from xiyou_cache import cache_from_env, key_for

    live_calls = 0
    rows = []
    refreshed = 0
    keys = {"daily:" + key_for(asin, word, day): word for word in words}

    def fetch(missing):
        values = fetch_daily_ranks(token, asin, [keys[key] for key in missing], day)
        return {key: values[keys[key]] for key in missing}

    try:
        if not os.access(path.parent, os.W_OK) or (path.exists() and (
            not path.is_file() or (os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077)
        )):
            raise CheckError("rank_database_requires_private_permissions")
        try:
            cache = cache_from_env()
        except CheckError:
            return {"status": "PENDING_CONFIGURATION", "live_calls": 0, "refreshed_keywords": 0, "requested_keywords": len(words)}
        outcomes, live_calls = cache.lookup_many(keys, RankEvidence, fetch, force=False)
        statuses = {item["status"] for item in outcomes.values()}
        for key, outcome in outcomes.items():
            evidence = outcome["data"]
            if not evidence:
                continue
            snapshots = {(strict_date(row["day"]), row["rank_type"]): (row["rank"], row["position"], row["page_rank"])
                         for row in evidence["rows"]}
            if len(snapshots) != len(evidence["rows"]) or any(item_day != day for item_day, _ in snapshots):
                raise CheckError("invalid_cached_daily_rank_scope")
            if snapshots:
                rows.extend(snapshot_rows(asin, keys[key], snapshots, datetime.fromisoformat(evidence["observed_at"])))
                refreshed += outcome["status"] == "OK"
        if rows:
            write_batch(path, rows)
        status = next((code for code in ("QUOTA_EXCEEDED", "UPSTREAM_UNAVAILABLE", "CACHE_BACKEND_UNAVAILABLE",
                                         "PENDING_CONFIGURATION") if code in statuses), None)
        status = status or ("OK" if refreshed == len(words) else "PARTIAL" if refreshed else "NO_DATA")
    except (OSError, sqlite3.Error, CheckError, ValueError):
        status, refreshed = "HISTORY_UNAVAILABLE", 0
    return {"status": status, "live_calls": live_calls, "refreshed_keywords": refreshed, "requested_keywords": len(words)}


def rank_records(path, bindings, end, baseline):
    if v6_context.enabled():
        import v6_terms
        data = v6_terms.runtime(v6_terms.rank_records, bindings, end, baseline)
        # Existing daily comparisons subtract ranks directly. Only pass numeric
        # pairs to them. reports() below also carries unranked observations.
        return {asin: {k: v for k, v in values.items() if v[0] is not None}
                for asin, values in data.items()}
    bindings = {asin: keywords for asin, keywords in bindings.items() if keywords}
    by_child = {}
    if not path or not path.exists() or not bindings:
        return by_child
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("BEGIN")
        for asin, keywords in bindings.items():
            placeholders = ", ".join("?" for _ in keywords)
            rows = connection.execute(
                f"""SELECT keyword, rank_type, snapshot_date, total_rank, position, page_rank, observed_at
                    FROM rank_snapshots
                    WHERE marketplace='US' AND child_asin=? AND keyword COLLATE NOCASE IN ({placeholders})
                      AND snapshot_date IN (?, ?)
                    ORDER BY observed_at, keyword""",
                (asin, *keywords, end, baseline),
            )
            by_child[asin] = {(keyword.lower(), kind, day): (rank, position, page, observed)
                              for keyword, kind, day, rank, position, page, observed in rows}
    return by_child


def latest_rank_records(path, asin, words, cutoff):
    if v6_context.enabled():
        import v6_terms
        return v6_terms.runtime(v6_terms.latest_rank_records, asin, words, cutoff)
    if not path or not path.exists() or not words:
        return {}
    slots = ", ".join("?" for _ in words)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(f"""SELECT word, rank_type, snapshot_date, total_rank FROM (
            SELECT lower(keyword) AS word, rank_type, snapshot_date, total_rank,
                   ROW_NUMBER() OVER (PARTITION BY lower(keyword), rank_type ORDER BY snapshot_date DESC, observed_at DESC) AS recent
            FROM rank_snapshots WHERE marketplace='US' AND child_asin=?
              AND keyword COLLATE NOCASE IN ({slots}) AND snapshot_date <= ? AND total_rank IS NOT NULL
        ) WHERE recent=1""", (asin, *words, cutoff.isoformat())).fetchall()
    results = {}
    for word, kind, day, rank in rows:
        results.setdefault(word, {})[kind] = {"rank_date": day, "rank": rank}
    return results


def reports(path, asin, keywords, end):
    baseline = (end - timedelta(days=7)).isoformat()
    end = end.isoformat()
    if v6_context.enabled():
        import v6_terms
        records = v6_terms.runtime(v6_terms.rank_records, {asin: keywords}, end, baseline).get(asin, {})
        return {word: trend(records, word.strip().lower(), end, baseline) for word in keywords}
    records = rank_records(path, {asin: keywords}, end, baseline).get(asin, {})
    return {word: trend(records, word, end, baseline) for word in keywords}


def trend(records, word, end, baseline):
    result = {}
    for rank_type in RANK_TYPES:
        rank, position, page_rank, observed_at = records.get((word, rank_type, end), (None,) * 4)
        previous = records.get((word, rank_type, baseline), (None,))[0]
        result[rank_type] = {
            "rank_date": end, "rank": rank, "position": position, "page_rank": page_rank, "observed_at": observed_at,
            "baseline_date": baseline, "baseline_rank": previous,
            "rank_delta_7d": previous - rank if rank is not None and previous is not None else None,
            "missing_dates": [day for day, value in ((baseline, previous), (end, rank)) if value is None],
        }
        if v6_context.enabled():
            def state(day):
                record = records.get((word, rank_type, day))
                return "missing" if record is None else ("unranked" if record[0] is None else "ranked")
            result[rank_type].update(
                observation_status=state(end), baseline_status=state(baseline),
                missing_dates=[d for d in (baseline, end) if state(d) == "missing"],
                unranked_dates=[d for d in (baseline, end) if state(d) == "unranked"])
    return result


def report(path, asin, keyword, end):
    keyword = keyword.strip().lower()
    return reports(path, asin, [keyword], end)[keyword]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "show"))
    parser.add_argument("--database", required=not v6_context.enabled(), type=Path, help="私有目录中的试点排名库")
    parser.add_argument("--asin", required=True, help="美国站试点子 ASIN")
    parser.add_argument("--keyword", required=True)
    parser.add_argument("--end-date", required=True)
    args = parser.parse_args(argv)
    asin, keyword = args.asin, args.keyword.strip().lower()
    if not re.fullmatch(r"[A-Z0-9]{10}", asin) or not keyword or any(
        ord(c) < 32 for c in keyword
    ):
        parser.error("子 ASIN 或关键词格式无效")
    try:
        end = strict_date(args.end_date)
        if end.toordinal() <= 7 or end >= datetime.now(PACIFIC).date():
            raise CheckError("rank_end_date_must_be_closed_pacific_day")
        output = {"status": "verified"}
        if args.action == "capture":
            if v6_context.enabled():
                raise CheckError("rank_refresh_not_enabled")
            if not args.database.parent.is_dir() or (args.database.exists() and not args.database.is_file()):
                raise CheckError("invalid_rank_database_path")
            if (args.database.exists() and os.name != "nt"
                    and stat.S_IMODE(args.database.stat().st_mode) & 0o077):
                raise CheckError("rank_database_requires_private_permissions")
            result = lookup_ranks(asin, keyword, end)
            evidence = result.pop("data")
            output.update({"cache": result})
            if result["status"] != "OK":
                output["status"] = result["status"]
            if evidence is None:
                print(json.dumps(output, ensure_ascii=False))
                return 2 if result["status"] == "PENDING_CONFIGURATION" else 1
            snapshots = {(strict_date(row["day"]), row["rank_type"]): (row["rank"], row["position"], row["page_rank"])
                         for row in evidence["rows"]}
            changed = write_snapshots(args.database, asin, keyword, snapshots,
                                      datetime.fromisoformat(evidence["observed_at"]))
            output.update(source_days=evidence["source_days"], valid_snapshots=len(snapshots), rows_written=changed)
        output["trends"] = report(args.database, asin, keyword, end)
    except CheckError as exc:
        if str(exc) == "pending_xiyou_cache_configuration":
            print(json.dumps({"status": "PENDING_CONFIGURATION", "reason": str(exc)}))
            return 2
        print(json.dumps({"status": "failed", "reason": str(exc)}), file=sys.stderr)
        return 1
    except (OSError, http.client.HTTPException, sqlite3.Error, TypeError, ValueError, AttributeError, RuntimeError):
        print(json.dumps({"status": "failed", "reason": "rank_transport_or_private_store_error"}), file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
