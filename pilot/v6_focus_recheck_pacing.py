"""Shared local admission for the signed pilot's parent and child asinList calls.

The parent and recheck jobs already hold the same store-wide advisory lock.
Persist before dispatch and after completion, so the latest six requests
also constrain a freshly started service. Never store tokens or queries.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import time
from uuid import uuid4

from v6_release import require
from v6_store import canonical


STATE = Path("/var/lib/ruiyi-w8-parent")
WINDOW = 60.25
INTERVAL = 1.25
LIMIT = 6


def private(folder):
    info = folder.lstat()
    require(folder.resolve(strict=True)==folder and stat.S_ISDIR(info.st_mode) and
            (os.name!="posix" or (info.st_uid==os.geteuid() and stat.S_IMODE(info.st_mode)==0o700)),
            "invalid_pilot_state")


def append(path, record, *, exclusive=False):
    private(path.parent)
    require(not path.is_symlink(), "invalid_pilot_state")
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_APPEND)
    fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "ab") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and
                (os.name!="posix" or info.st_uid==os.geteuid() and not info.st_mode & 0o077),
                "invalid_pilot_state")
        stream.write((canonical(record)+"\n").encode("utf8"))
        stream.flush()
        os.fsync(fd)
    if os.name=="posix":
        fd = os.open(path.parent, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _path(folder, stamp):
    return folder/f"quota-{datetime.fromtimestamp(stamp,timezone.utc).date()}.jsonl"


def wait_for(stamps, now):
    ordered = sorted(stamps, reverse=True)
    require(not ordered or ordered[0]<=now, "product_clock_changed")
    gap = ordered[0]+INTERVAL-now if ordered else 0
    rate = ordered[LIMIT-1]+WINDOW-now if len(ordered)>=LIMIT else 0
    return max(0, gap, rate)


def _remaining(folder, now):
    stamps = {}
    for path in {_path(folder,now), _path(folder,now-86400)}:
        require(not path.is_symlink(), "invalid_pilot_state")
        if not path.exists():
            continue
        for line in path.read_text("utf8").splitlines():
            record = json.loads(line)
            key, at = record["id"],record["at"]
            stamps[key] = max(stamps.get(key,0), at)
    return wait_for(stamps.values(),now)


@contextmanager
def ticket(folder=STATE, *, required=False):
    if not required and os.environ.get("RUIYI_PRODUCT_PACING")!="1":
        yield 0
        return
    private(folder)
    key = uuid4().hex
    waited = 0.0
    while True:
        now = time.time()
        delay = _remaining(folder,now)
        if delay<=0:
            break
        started = time.monotonic()
        time.sleep(delay)
        waited += time.monotonic()-started
    append(_path(folder,now),dict(at=now,id=key,phase="start"))
    try:
        yield round(waited*1000)
    finally:
        end = time.time()
        require(end>=now, "product_clock_changed")
        append(_path(folder,end),dict(at=end,id=key,phase="finish"))
