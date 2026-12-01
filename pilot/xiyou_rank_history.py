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

from mcp_check import CheckError, HTTPSClient, SERVICES, call_wrapper, catalog, tool_data, visible_header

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


class RankEvidence(BaseModel):
    observed_at: str
    source_days: int = Field(ge=0, le=8)
    rows: list[CachedRank] = Field(max_length=16)


def fetch_rank_evidence(token, asin, keyword, end):
    snapshots, days = live_read(token, asin, keyword, end - timedelta(days=7), end)
    return {"observed_at": datetime.now(timezone.utc).isoformat(), "source_days": days,
            "rows": [{"day": day.isoformat(), "rank_type": rank_type, "rank": rank,
                      "position": position, "page_rank": page}
                     for (day, rank_type), (rank, position, page) in sorted(snapshots.items())]}


def lookup_ranks(asin, keyword, end):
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


def candidate_rank(entry):
    position = entry.get("displayPosition")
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
    page = entry.get("pageRank")
    if page is not None and (type(page) is not int or not 0 <= page <= 2 ** 31 - 1):
        raise CheckError("invalid_page_rank")
    return POSITION_TYPES[position], (rank, position, page or None)


def parse_trends(payloads, start, end):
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
        for entry in point["displayPositions"]:
            if not isinstance(entry, dict):
                raise CheckError("invalid_rank_entry")
            if (candidate := candidate_rank(entry)) is None:
                continue
            rank_type, item = candidate
            key = day, rank_type
            current = snapshots.get(key)
            if current is None or (item[0], item[1], item[2] or 2 ** 31) < (
                current[0], current[1], current[2] or 2 ** 31
            ):
                snapshots[key] = item
    return snapshots, len(dates)


def live_read(credential, asin, keyword, start, end):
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


def write_snapshots(path, asin, keyword, snapshots, observed_at):
    if observed_at.utcoffset() is None:
        raise CheckError("invalid_observation_time")
    observed = observed_at.astimezone(timezone.utc).isoformat(timespec="microseconds")
    path.touch(mode=0o600, exist_ok=True)
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise CheckError("rank_database_requires_private_permissions")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(SCHEMA)
        before = connection.total_changes
        connection.executemany(UPSERT, [
            ("US", asin, keyword.strip().lower(), rank_type, day.isoformat(), observed, *item)
            for (day, rank_type), item in snapshots.items()
        ])
        return connection.total_changes - before


def reports(path, asin, keywords, end):
    baseline = (end - timedelta(days=7)).isoformat()
    end = end.isoformat()
    records = {}
    if path and path.exists() and keywords:
        placeholders = ", ".join("?" for _ in keywords)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            rows = connection.execute(
                f"""SELECT keyword, rank_type, snapshot_date, total_rank, position, page_rank, observed_at
                    FROM rank_snapshots
                    WHERE marketplace='US' AND child_asin=? AND keyword COLLATE NOCASE IN ({placeholders})
                      AND snapshot_date IN (?, ?)
                    ORDER BY observed_at, keyword""",
                (asin, *keywords, end, baseline),
            )
            records = {(keyword.lower(), kind, day): (rank, position, page, observed)
                       for keyword, kind, day, rank, position, page, observed in rows}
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
    return result


def report(path, asin, keyword, end):
    keyword = keyword.strip().lower()
    return reports(path, asin, [keyword], end)[keyword]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "show"))
    parser.add_argument("--database", required=True, type=Path, help="私有目录中的试点排名库")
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
    except (OSError, http.client.HTTPException, sqlite3.Error, TypeError, ValueError, AttributeError):
        print(json.dumps({"status": "failed", "reason": "rank_transport_or_private_store_error"}), file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
