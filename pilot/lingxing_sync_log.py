"""Write and read compact terminal statuses for closed-day LingXing captures."""
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

from private_output import private_text

DIR_ENV = "RUIYI_LINGXING_STATUS_DIR"
KINDS = {1: "closed_day_probe", 14: "rolling_14d_capture", 30: "reconciliation_30d_capture"}
COUNTS = {kind: count for count, kind in KINDS.items()}
STATES = {"complete", "incomplete", "failed", "pending_configuration"}
STAGES = {"configuration", "authentication", "capture", "evidence"}
LOG_NAME = re.compile(r"lingxing-status-(\d{20})-([a-z0-9_]+)-([a-f0-9]{32})\.json\Z")
MAX_BYTES = 8192


def journal_state(directory, day, count, status, *, completed=None, reused=None, pending=(), stage=None,
                  failure_day=None, sources_requested=None, sources_completed=None):
    if directory is None:
        return
    kind = KINDS[count]
    stamp = datetime.now(timezone.utc)
    event = {"kind": kind, "status": status, "finished_at": stamp.isoformat(),
             "start_date": str(day - timedelta(days=count - 1)), "end_date": str(day), "planned_days": count,
             "completed_days": completed, "reused_days": reused, "pending_dates": [str(value) for value in pending],
             "failure_stage": stage, "failure_date": str(failure_day) if failure_day else None,
             "sources_requested": sources_requested, "sources_completed": sources_completed}
    try:
        file = Path(directory) / f"lingxing-status-{stamp.strftime('%Y%m%d%H%M%S%f')}-{kind}-{uuid4().hex}.json"
        with private_text(file) as output:
            if hasattr(os, "fchmod"):
                os.fchmod(output.fileno(), 0o640)
            json.dump(event, output, ensure_ascii=False)
            output.write("\n")
    except OSError:
        print(json.dumps({"warning": "lingxing_status_log_unavailable"}), file=sys.stderr)


def business_date(value):
    if not isinstance(value, str):
        raise ValueError("invalid capture date")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("invalid capture date")
    return day


def nonnegative(value, limit):
    if type(value) is not int or not 0 <= value <= limit:
        raise ValueError("invalid capture count")
    return value


def logged_result(path, kind, file_time):
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("capture status is too large")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("kind") != kind or data.get("status") not in STATES:
        raise ValueError("invalid capture status")
    status, count = data["status"], COUNTS[kind]
    if nonnegative(data["planned_days"], count) != count:
        raise ValueError("wrong capture window")
    first, end = (business_date(data[field]) for field in ("start_date", "end_date"))
    if (end - first).days + 1 != count:
        raise ValueError("wrong capture window")
    stamp = datetime.fromisoformat(data["finished_at"])
    if stamp.tzinfo is None or stamp.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S%f") != file_time:
        raise ValueError("wrong capture record time")
    pending = data.get("pending_dates", [])
    if not isinstance(pending, list):
        raise ValueError("invalid capture pending dates")
    days = [business_date(day) for day in pending]
    if any(not first <= day <= end for day in days) or len(set(days)) != len(days):
        raise ValueError("invalid capture pending dates")
    completed, reused = data.get("completed_days"), data.get("reused_days")
    if completed is not None:
        nonnegative(completed, count)
    if reused is not None:
        nonnegative(reused, completed if completed is not None else count)
    if status in ("complete", "incomplete") and (completed is None or completed + len(days) != count
                                                   or (status == "complete") != (completed == count)):
        raise ValueError("inconsistent capture counts")
    stage = data.get("failure_stage")
    if stage is not None and stage not in STAGES:
        raise ValueError("invalid capture failure stage")
    failed_day = data.get("failure_date")
    if failed_day is not None and business_date(failed_day) not in days:
        raise ValueError("invalid capture failure date")
    requested, confirmed = data.get("sources_requested"), data.get("sources_completed")
    if requested is not None:
        nonnegative(requested, 100)
    if confirmed is not None:
        nonnegative(confirmed, requested if requested is not None else 100)
    return {"kind": kind, "status": status, "finished_at": stamp.isoformat(), "start_date": str(first), "end_date": str(end),
            "planned_days": count, "completed_days": completed, "reused_days": reused,
            "pending_dates": sorted(str(day) for day in days), "failure_stage": stage, "failure_date": failed_day,
            "sources_requested": requested, "sources_completed": confirmed}


def latest_captures(directory):
    latest = {}
    with os.scandir(directory) as entries:
        for entry in entries:
            match = LOG_NAME.fullmatch(entry.name)
            if match is None or match[2] not in COUNTS or not entry.is_file(follow_symlinks=False):
                continue
            if match[2] not in latest or entry.name > latest[match[2]].name:
                latest[match[2]] = Path(entry.path)
    tasks = []
    for kind in COUNTS:
        if kind not in latest:
            continue
        path = latest[kind]
        try:
            task = logged_result(path, kind, LOG_NAME.fullmatch(path.name)[1])
        except (OSError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
            task = {"kind": kind, "status": "record_unavailable"}
        tasks.append(task)
    return tasks
