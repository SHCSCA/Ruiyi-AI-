"""A claim records one dispatch, never a successful receipt.

No files are removed, truncated or reused. Rotate logs by Pacific calendar
date. The database is authoritative for committed parent observations.
"""
from datetime import date, datetime, timezone
import json
import os
import re
import stat
import time

from v6_focus_recheck_pacing import append, private
from v6_metrics import PT
from v6_release import require
from v6_store import canonical, digest


# The W8 operations readback for F-313 records these four definitive control
# failures. Bind them to the exact archived batch, never just the report date.
LEGACY_RELEASE = 1_000_000_313
LEGACY_DAYS = {date(2026,12,n) for n in (9,14,23,24)}
REVIEWABLE = {"parent_control_difference", "parent_traffic_missing"}
OLD = b"one attempt\n"


def path_for(folder, ctx, day, batch):
    key = digest(canonical([ctx["store_id"],ctx["scope_id"],str(day),batch]))
    return folder / f"{day}-{key}.claim"


def claim(path):
    append(path, dict(status="network_unknown", claim=path.name,
                      at=datetime.now(timezone.utc).isoformat()), exclusive=True)


def _read(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and path.resolve(strict=True)==path and info.st_nlink==1
            and 0<info.st_size<65536, "invalid_parent_claim")
    return path.read_bytes()


def _status(path, ctx=None):
    raw = _read(path)
    outcome = path.with_suffix(".result.json")
    if raw==OLD:
        return "legacy_unresolved"
    event = json.loads(raw)
    require(event["claim"]==path.name and event["status"]=="network_unknown", "invalid_parent_claim")
    if not outcome.exists():
        return "network_unknown"
    result = json.loads(_read(outcome))
    require(result["claim"]==path.name and result["day"]==path.name[:10]
            and result["status"] in REVIEWABLE|{"success","rate_limited","network_unknown",
                                               "invalid_response","unverified_commit"},
            "invalid_parent_claim")
    if ctx is not None:
        require(result["source_release_id"]<=ctx["release_id"]
                and path==path_for(path.parent,ctx,date.fromisoformat(result["day"]),result["child_batch"]),
                "invalid_parent_claim")
    if result["status"] in REVIEWABLE:
        require(re.fullmatch("[a-f0-9]{64}",result["source_sha256"]), "invalid_parent_claim")
    return result["status"]


def classify(db, folder, ctx, days):
    """Never blindly redispatch an indeterminate request, even after a batch change."""
    private(folder)
    if not days:
        return {}
    args = ctx["store_id"],ctx["sid"],ctx["scope_id"]
    accepted = {path_for(folder,ctx,d,b) for d,b in db.execute("""
        SELECT report_date,child_batch FROM w4.parent_receipt
        WHERE store_id=%s AND sid=%s AND scope_id=%s AND report_date=ANY(%s::date[])
          AND anchor_release<=%s AND verified_at<=transaction_timestamp()
    """, (*args,days,ctx["release_id"]))}
    verified_old = set()
    if LEGACY_DAYS.intersection(days) and ctx["release_id"]>=LEGACY_RELEASE:
        old = db.execute("""SELECT batches FROM v6.focus_manifest
            WHERE store_id=%s AND sid=%s AND scope_id=%s AND release_id=%s
              AND last_day=DATE '2026-12-28'""", (*args,LEGACY_RELEASE)).fetchone()
        if old:
            verified_old = {path_for(folder,ctx,d,old[0][str(d)]) for d in LEGACY_DAYS}
    blocked = {}
    for day in days:
        current = path_for(folder,ctx,day,ctx["batches"][day])
        for existing in sorted(folder.glob(f"{day}-*.claim")):
            require(re.fullmatch(f"{day}-[a-f0-9]{{64}}[.]claim",existing.name), "invalid_parent_claim")
            if existing != current and existing in accepted:
                continue
            outcome = _status(existing,ctx)
            if outcome=="legacy_unresolved":
                outcome = "parent_control_difference" if existing in verified_old else "network_unknown"
            if existing!=current and outcome in REVIEWABLE:
                continue
            # Missing result after claim, an unbound success, rate limit and
            # all uncertain failures require operator review before retry.
            blocked[day] = "unbound_success" if outcome=="success" else outcome
            break
    return blocked


def log(folder, event):
    now = datetime.now(timezone.utc)
    invocation = os.environ.get("INVOCATION_ID", "")
    bound = invocation if re.fullmatch("[0-9a-f]{32}",invocation) else None
    append(folder / f"parent-{now.astimezone(PT).date()}.jsonl",
           dict(event,at=now.isoformat(),invocation_id=bound))


def finish(folder, ctx, day, status, started, *, sha=None, details=()):
    batch = ctx["batches"][day]
    path = path_for(folder,ctx,day,batch)
    entry = dict(event="parent_day", day=str(day), claim=path.name, status=status,
                 source_release_id=ctx["release_id"],child_batch=batch,source_sha256=sha,
                 elapsed_ms=round((time.monotonic()-started)*1000),differences=list(details),
                 at=datetime.now(timezone.utc).isoformat())
    append(path.with_suffix(".result.json"),entry,exclusive=True)
    log(folder,entry)
    return entry
