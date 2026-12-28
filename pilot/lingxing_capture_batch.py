"""Collect resumable LingXing OpenAPI evidence for a closed Pacific date range."""
import argparse
import hashlib
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx

from assemble_reconciliation import read_json, records, source_scope
from lingxing_openapi_probe import OPENAPI_ENV_KEYS, PACIFIC, OpenApi, ProbeError, RateLimitError, integer, require_ad_host
from lingxing_sources_probe import (
    AD_SNAPSHOTS, AD_SOURCE_PATHS, CREATIVE_DAILY, PRODUCT_PERFORMANCE, SALES_TYPES, SEARCH_TYPES, collect, decimal_json,
)
from lingxing_sync_log import DIR_ENV, journal_state
from private_output import private_text
from reconcile_30d import ScopeError

ROLLING_SOURCES = (*AD_SOURCE_PATHS, CREATIVE_DAILY, *SEARCH_TYPES)
RECONCILIATION_SOURCES = (*SALES_TYPES, PRODUCT_PERFORMANCE, *ROLLING_SOURCES)
CURRENT_SNAPSHOTS = (*AD_SNAPSHOTS, "listing", "fba_inventory")


def plan(end, count):
    days = [end - timedelta(days=offset) for offset in range(count - 1, -1, -1)]
    rolling = count <= 14
    daily = ROLLING_SOURCES if rolling else RECONCILIATION_SOURCES
    schedule = dict.fromkeys(days, daily)
    schedule[end] = (*daily, *(AD_SNAPSHOTS if rolling else CURRENT_SNAPSHOTS))
    return schedule


def evidence_path(directory, day):
    return directory / f"lingxing-sources-{day}.json"


def day_summary(payload, sid, day, sources):
    available = source_scope(payload, sid, day)
    counts = {}
    digest = hashlib.sha256()
    for name in sorted(sources):
        rows = records(available, name, day.isoformat())
        counts[name] = available[name]["source_rows"]
        if name in CURRENT_SNAPSHOTS:
            continue
        serialized = sorted(json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                                       default=decimal_json) for row in rows)
        digest.update(json.dumps([name, counts[name], serialized], ensure_ascii=False,
                                 separators=(",", ":")).encode("utf-8"))
    return {"source_rows": counts, "data_sha256": digest.hexdigest()}


def load_completed(directory, sid, schedule, *, required=False):
    completed = {}
    for day, sources in schedule.items():
        path = evidence_path(directory, day)
        if path.exists():
            completed[day] = day_summary(read_json(path), sid, day, sources)
        elif required:
            raise ScopeError(f"上轮证据缺少 {day} 的领星日包")
    return completed


def write_report(path, report):
    with private_text(path) as out:
        json.dump(report, out, ensure_ascii=False, indent=2, default=decimal_json)
        out.write("\n")


def run_batch(api, sid, schedule, output, *, prior=None, progress=None, product_asins=None):
    started = time.monotonic()
    entries = {day: {"status": "reused", **summary}
               for day, summary in load_completed(output, sid, schedule).items()}
    if progress:
        progress(entries)
    token = None
    for day, sources in schedule.items():
        if day in entries:
            continue
        day_started = time.monotonic()
        try:
            if token is None:
                token = api.authenticate()
            payload = collect(api, sid, day.isoformat(), sources, token=token, product_asins=product_asins)
        except ProbeError as exc:
            entries[day] = {"status": "failed", "stage": "authentication", "reason": str(exc),
                            "failure_kind": "rate_limit" if isinstance(exc, RateLimitError) else "request"}
            break
        except httpx.HTTPError:
            entries[day] = {"status": "failed", "stage": "authentication", "reason": "领星鉴权网络请求失败"}
            break
        duration = round(time.monotonic() - day_started, 3)
        if payload["status"] != "collected":
            failed = {name: value["reason"] for name, value in payload["sources"].items()
                      if value["status"] == "failed"}
            entries[day] = {"status": "failed", "stage": "capture", "failed_sources": failed,
                            "failure_kind": "rate_limit" if any(node.get("failure_kind") == "rate_limit"
                                                                 for node in payload["sources"].values()) else "request",
                            "duration_seconds": duration}
            break
        summary = day_summary(payload, sid, day, sources)
        write_report(evidence_path(output, day), payload)
        entries[day] = {"status": "captured", "duration_seconds": duration, **summary}
        if progress:
            progress(entries)

    completed = sum(entry["status"] in {"reused", "captured"} for entry in entries.values())
    report = {"status": "complete" if completed == len(schedule) else "incomplete",
              "purpose": {14: "rolling_14d_capture", 30: "reconciliation_30d_capture"}.get(len(schedule), "manual_rolling_capture"),
              "timezone": "America/Los_Angeles", "sid": sid, "start_date": min(schedule).isoformat(),
              "end_date": max(schedule).isoformat(), "planned_days": len(schedule), "completed_days": completed,
              "reused_days": sum(entry["status"] == "reused" for entry in entries.values()),
              "duration_seconds": round(time.monotonic() - started, 3),
              "requests": dict(api.request_stats),
              "days": {day.isoformat(): entries[day] for day in sorted(entries)}}
    if prior is not None:
        compared = {day.isoformat(): "same" if entry["data_sha256"] == prior[day]["data_sha256"] else "changed"
                    for day, entry in sorted(entries.items()) if "data_sha256" in entry}
        report["comparison"] = {"compared_days": len(compared),
                                "changed_days": sum(value == "changed" for value in compared.values()),
                                "days": compared}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", required=True, type=int, choices=(14, 30), help="滚动回刷 14 天或对账取证 30 天")
    parser.add_argument("--end-date", required=True, type=date.fromisoformat, help="已结束的美西业务日期")
    parser.add_argument("--output-dir", required=True, type=Path, help="本轮专用、已存在的私有目录")
    parser.add_argument("--compare-dir", type=Path, help="选填，同一窗口的上轮 14 天私有目录")
    parser.add_argument("--status-dir", type=Path, default=os.environ.get(DIR_ENV), help="可选，记录到同步监控的私有目录")
    args = parser.parse_args(argv)
    if args.end_date >= datetime.now(PACIFIC).date() or args.end_date.toordinal() < args.days:
        parser.error("日期区间须包含指定天数的已结束美西业务日")
    if not args.output_dir.is_dir():
        parser.error("本轮取数的私有目录须已存在")
    if args.compare_dir and (args.days != 14 or not args.compare_dir.is_dir()
                             or args.compare_dir.resolve() == args.output_dir.resolve()):
        parser.error("14 天比较须指定不同的上轮取数目录")

    env = {key: os.environ.get(key) for key in OPENAPI_ENV_KEYS}
    if missing := [key for key, value in env.items() if not value]:
        journal_state(args.status_dir, args.end_date, args.days, "pending_configuration", stage="configuration")
        print(json.dumps({"status": "pending_configuration", "missing": missing}))
        return 2
    app_id, app_secret, raw_sid = (env[key] for key in OPENAPI_ENV_KEYS)
    stage = "configuration"
    try:
        require_ad_host()
        if len(app_id.encode("utf-8")) not in (16, 24, 32):
            raise ProbeError("领星 OpenAPI 的 AppID 无法用作平台要求的签名密钥")
        sid = integer(raw_sid, "sid", minimum=1)
        stage = "evidence"
        schedule = plan(args.end_date, args.days)
        prior = load_completed(args.compare_dir, sid, schedule, required=True) if args.compare_dir else None
        with httpx.Client(follow_redirects=False, timeout=20) as transport:
            report = run_batch(OpenApi(transport, app_id, app_secret), sid, schedule, args.output_dir, prior=prior)
        filename = f"lingxing-run-{args.end_date}-{uuid4().hex}.json"
        write_report(args.output_dir / filename, report)
    except (ScopeError, ProbeError) as exc:
        journal_state(args.status_dir, args.end_date, args.days, "failed", stage=stage)
        print(json.dumps({"status": "failed", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, ValueError):
        journal_state(args.status_dir, args.end_date, args.days, "failed", stage=stage)
        print(json.dumps({"status": "failed", "reason": "取数证据无法读取或结果文件无法新建"},
                         ensure_ascii=False), file=sys.stderr)
        return 1

    summary = {key: report[key] for key in ("status", "planned_days", "completed_days", "reused_days",
                                           "duration_seconds", "requests")}
    summary["manifest"] = filename
    if "comparison" in report:
        summary["changed_days"] = report["comparison"]["changed_days"]
    pending = [day.isoformat() for day in schedule if report["days"].get(day.isoformat(), {}).get("status")
               not in {"reused", "captured"}]
    failure_day, failure_stage = next(((day, row["stage"]) for day, row in report["days"].items()
                                      if row["status"] == "failed"), (None, None))
    journal_state(args.status_dir, args.end_date, args.days, report["status"], completed=report["completed_days"],
                  reused=report["reused_days"], pending=pending, stage=failure_stage, failure_day=failure_day)
    if pending:
        summary["uncompleted_dates"] = pending
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if report["status"] == "complete" else 1


if __name__ == "__main__":
    sys.exit(main())
