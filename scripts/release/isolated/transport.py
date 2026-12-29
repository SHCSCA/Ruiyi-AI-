"""Transport for a single isolated acceptance. No source receipts or credentials return to the PC."""
from datetime import datetime
from hashlib import sha256
import io
import json
from pathlib import Path
import secrets
import shlex
import subprocess as sp
import sys
import time
import traceback
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PILOT = ROOT / "pilot"

sys.path[:0] = [str(HERE), str(PILOT), str(ROOT / "scripts")]
from v6_pc_direct import _base, forward_link, local_socket, private_dir
from w6_release import allowed

CASES = ["test_w10_product", "test_w10_refresh.Policy",
    "test_w10_refresh.Admission.test_http_login_origin_permission_csrf_parameters_and_publication",
    "test_w10_refresh.Admission.test_projection_turn_ends_with_transaction_and_releases_other_session",
    "test_v6_focus_recheck_closure.ClosurePG","test_v6_focus_recheck_closure.NovemberPG"]


def require(value, message):
    if not value:
        raise RuntimeError(message)


def fault(exc):
    return dict(kind=type(exc).__name__, frames=[
        [Path(f.filename).name, f.name, f.lineno] for f in traceback.extract_tb(exc.__traceback__)[-8:]
    ])


def package():
    """Use the same public file rules as W6. No workstation credentials, historical fixtures or node_modules."""
    paths = set()
    for pattern in ("*.py", "*.sql", "requirements*.txt", "docs/lx_contract_v*.json",
                    "static/v5-vendor/workbench.css", "frontend/dist/**/*"):
        for file in PILOT.glob(pattern):
            if not file.is_file():
                continue
            name = file.relative_to(PILOT).as_posix()
            if name.startswith("frontend/dist/"):
                require(allowed(name), "unexpected frontend asset")
            if allowed(name):
                paths.add(file)
    tests = sorted({PILOT/"tests"/(case.split(".")[0]+".py") for case in CASES})
    paths.update(tests)
    for name in ("test_v6_focus_recheck_rules","test_v6_focus_openapi","test_v6_recheck_retry_pg",
                 "test_v6_focus_recheck","test_v6_focus_schema"):
        paths.add(PILOT/"tests"/(name+".py"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(paths):
            require(path.resolve(strict=True) == path and path.stat().st_size <= 500_000, "unsafe source")
            archive.write(path, "pilot/" + path.relative_to(PILOT).as_posix())
        require({"pilot/frontend/dist/.vite/manifest.json", "pilot/frontend/dist/index.html",
                 "pilot/docs/lx_contract_v3.json", "pilot/w6_launch.py", "pilot/w9_ads.sql"}
                <= set(archive.namelist()), "incomplete runtime bundle")
        for name in ("dr_host.py","runner.py","exercise.py","cluster.py","checks.py",
                     "parent_drill.py","catalog_drill.py","ads_drill.py"):
            archive.write(HERE/name,name)
        archive.writestr("cases.json",json.dumps(CASES))
        for unit in ("ruiyi-w10-refresh.service","ruiyi-w10-today.service","ruiyi-w10-today.timer"):
            key="ops/v6-ads-host/"+unit
            archive.write(PILOT/key,"pilot/"+key)
        for name in ("w6_release.py", "w6_rollback.py"):
            archive.write(ROOT / "scripts" / name, name)
        require(len(set(archive.namelist())) == len(archive.namelist()), "duplicate path")
    raw = buf.getvalue()
    require(0 < len(raw) < 50_000_000, "unsafe size")
    return raw, [p.name for p in tests]


def send(proc, data):
    proc.stdin.write(json.dumps(data, separators=(",", ":")).encode("utf8") + b"\n")
    proc.stdin.flush()


def browser(base, host, control, remote_port, out, password):
    sys.path.insert(0,str(HERE.parent))
    import browser as ui
    require(type(remote_port) is int and 1024 < remote_port < 65536, "unexpected port")
    with local_socket(0) as local:
        port = local.getsockname()[1]
    with forward_link(base, host, port, f"127.0.0.1:{remote_port}", control=control):
        return ui.run(f"http://127.0.0.1:{port}", out, "shc", password)


def execute(out, record):
    data, files = package()
    record("bundle", dict(bytes=len(data), sha256=sha256(data).hexdigest(), modules=files))
    config = json.loads((private_dir() / "endpoint.json").read_text("utf-8-sig"))
    base = _base(config)
    target = config["user"] + "@" + config["endpoint"]
    unpack = shlex.quote((HERE/"unpack.py").read_text("utf8"))
    command = ("cd / && /usr/sbin/runuser -u ruiyi-pilot -- /usr/bin/env -i "
               "PATH=/usr/bin:/bin LANG=C.UTF-8 LC_ALL=C.UTF-8 PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1 "
               "PRIVATE_REDIS_BINARY=/opt/ruiyi/runtime/redis-server "
               "/opt/ruiyi-pilot/.venv/bin/python -B -u -c "+unpack)
    accounts = {key: secrets.token_urlsafe(28) for key in ("admin", "shc", "viewer", "operator")}
    started = False
    with sp.Popen([*base, target, command], stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL,
                  creationflags=getattr(sp, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            proc.stdin.write(str(len(data)).encode() + b"\n" + data)
            send(proc, accounts)
            for line in proc.stdout:
                try:
                    message = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                # LocalServer can notify the supervisor of a fixture exception.
                # Keep the capture channel open so the report and cleanup still complete.
                if isinstance(message, dict) and message.get("event") == "guard_error":
                    record("fixture_error", dict(kind=message.get("kind")))
                    continue
                require(isinstance(message, list) and len(message) == 2, "unexpected supervisor format")
                kind, event = message
                if kind == "browser_ready":
                    require(not started, "duplicate browser startup")
                    started = True
                    try:
                        result = browser(base, target, proc, event["port"], out, accounts["shc"])
                    except Exception as exc:
                        result = dict(passed=False, error=fault(exc))
                    finally:
                        send(proc, "finished")
                    record("browser", result)
                elif kind in {"scope", "seed", "tests", "snapshot", "web_stopped", "web_not_started", "instance_cleanup",
                              "isolation_error", "host_error", "intraday","parent_drill","ads_drill","catalog_drill"}:
                    record(kind, event)
                else:
                    raise RuntimeError("unexpected supervisor message")
        finally:
            proc.stdin.close()
        record("transport", dict(code=proc.wait(timeout=60)))


def run(out: Path):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    events = {}

    def record(kind, data):
        require(kind not in events, "duplicate event")
        events[kind] = data
        at = datetime.now().astimezone().isoformat(timespec="milliseconds")
        with (out / "isolated-events.jsonl").open("a", encoding="utf8") as stream:
            stream.write(json.dumps(dict(at=at, event=kind, data=data), ensure_ascii=False) + "\n")

    try:
        execute(out, record)
    except Exception as exc:
        record("runner_error", fault(exc))
    tests = events.get("tests", dict(passed=False, count=0, ids=[], failures=[], errors=[], skipped=[]))
    ui = events.get("browser", dict(passed=False))
    cleanup = bool((events.get("web_stopped") or events.get("web_not_started")) and events.get("instance_cleanup", {}).get("removed"))
    ids = tests.get("ids", [])
    permitted = bool(ids) and len(set(ids)) == len(ids) == tests.get("count") and all(
        any(name.startswith(case+".") or name==case for case in CASES) for name in ids)
    passed = bool(tests.get("passed") and permitted and ui.get("passed") and cleanup
                  and events.get("intraday", {}).get("passed")
                  and all(events.get(n+"_drill",{}).get("passed") is True for n in ("ads","parent","catalog"))
                  and events.get("snapshot", {}).get("loaded") and events.get("seed", {}).get("redis_ping")
                  and events.get("transport", {}).get("code") == 0
                  and not {"runner_error", "host_error", "isolation_error", "fixture_error"}.intersection(events))
    report = dict(passed=passed, tests=tests, browser=ui, cleanup=cleanup,
                  elapsed=round(time.monotonic() - started, 3),
                  events={k: v for k, v in events.items() if k not in ("tests", "browser")})
    (out / "isolated-result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf8")
    return report
