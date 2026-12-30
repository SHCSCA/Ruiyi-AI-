"""Read only six predefined timers and the actual PostgreSQL filesystem.

No host, unit name, path, command or credential comes from a web request.
A Windows PC must match the SSH peer to the bound PostgreSQL server.
"""
from datetime import datetime, timezone
import ipaddress
import json
import os
import re
import shlex
import subprocess

from v6_capacity import _disk

JOBS = {
    "openapi-ads": ("广告日报与设置", "每小时 06 分", 6, 0),
    "focus-product": ("商品封账", "美西每日 00:22 封账，每小时 22 分检查", 22, 0),
    "openapi-negatives": ("生效否定清册", "每小时 22 分 41 秒", 22, 41),
    "focus-group-hours": ("广告组小时表现", "每小时 54 分", 54, 0),
    "focus-recheck": ("自动复核", "北京时间每日 07:00，复核近 14 个已结日及第 30、60 天，金额变化才留修订记录", 0, 0),
    "product-review": ("管理员复核队列", "每分钟第 15 秒", 0, 15),
}
_UNITS = [f"ruiyi-{key}.{ext}" for key in JOBS for ext in ("timer", "service")]
_SHOW = ("/usr/bin/systemctl", "show", "--no-pager",
         "--property=Id,LoadState,ActiveState,LastTriggerUSec,NextElapseUSecRealtime,Result,ExecMainExitTimestamp",
         *_UNITS)
# Both commands have a closed, non-user-configurable argument list. df must
# report the data mount itself for both paths, not the underlying root disk.
_REMOTE = ('printf "%s\\n" "$SSH_CONNECTION"; '
           'LC_ALL=C /usr/bin/df -B1 --output=target,size,avail -- /data /data/PgSQL/data; '
           'printf "\\n---\\n"; LC_ALL=C TZ=UTC ' + shlex.join(_SHOW))


def _stamp(value):
    match = re.fullmatch(r"[A-Za-z]{3} (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC", value or "")
    if match:
        try:
            return datetime.fromisoformat(match[1]).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def _timers(text):
    rows = {}
    for block in text.split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if props.get("Id") in _UNITS and props.get("LoadState") == "loaded":
            rows[props["Id"]] = props
    heartbeat = {}
    for key in JOBS:
        timer = rows.get(f"ruiyi-{key}.timer", {})
        service = rows.get(f"ruiyi-{key}.service", {})
        state = timer.get("ActiveState")
        ended = _stamp(service.get("ExecMainExitTimestamp"))
        result = service.get("Result") if ended else None
        heartbeat[key] = dict(
            timer=state if state in ("active", "inactive", "failed", "activating") else None,
            last_trigger=_stamp(timer.get("LastTriggerUSec")),
            next_trigger=_stamp(timer.get("NextElapseUSecRealtime")),
            last_exit=ended,
            success=(result == "success") if result else None,
        )
    return heartbeat


def _remote_info(text, server_addr):
    head, _, timers = text.partition("\n---\n")
    values = head.splitlines()
    peer = values[0].split() if values else []
    if len(peer) != 4 or ipaddress.ip_address(peer[2]) != ipaddress.ip_address(server_addr):
        return {}, (None, None)
    space = (None, None)
    if len(values) == 4:
        a, b = values[2].split(), values[3].split()
        if len(a) == len(b) == 3 and a[0] == b[0] == "/data" and a[1] == b[1]:
            size, free = int(a[1]), int(a[2])
            if 0 <= free <= size and size > 0:
                space = (size, free)
    return _timers(timers), space


def observe(hosted, server_addr):
    """No scheduled polling. Missing host evidence stays unknown, not failed."""
    space = (None, None)
    opts = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=8, text=True, encoding="utf8", errors="replace", check=False)
    try:
        if hosted and os.name == "posix":
            space = _disk(True)
            proc = subprocess.run(_SHOW, env=dict(LC_ALL="C", TZ="UTC", PATH="/usr/bin:/bin"), **opts)
            return _timers(proc.stdout), space
        if not hosted and os.name == "nt" and server_addr:
            from v6_pc_direct import _base, private_dir
            cfg = json.loads((private_dir() / "endpoint.json").read_text("utf-8-sig"))
            base = _base(cfg)
            proc = subprocess.run([*base, cfg["user"] + "@" + cfg["endpoint"], _REMOTE],
                                  creationflags=subprocess.CREATE_NO_WINDOW, **opts)
            return _remote_info(proc.stdout, server_addr)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return {}, space
