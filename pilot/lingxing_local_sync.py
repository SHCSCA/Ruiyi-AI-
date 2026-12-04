"""Read LingXing from the allowlisted host and deliver evidence over pinned SSH."""
import argparse
from datetime import datetime
import gzip
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import httpx

from assemble_reconciliation import decode_json, read_json, source_scope
from lingxing_capture_batch import day_summary, evidence_path, plan, run_batch, write_report
from lingxing_openapi_probe import OPENAPI_ENV_KEYS, PACIFIC, OpenApi, ProbeError
from lingxing_sources_probe import PRODUCT_PERFORMANCE, SOURCE_NAMES, collect, decimal_json
from reconcile_30d import Scope, ScopeError, parse_day
from warehouse import (DSN_ENV, SEARCH_DB_ENV, WarehouseUnavailable, WorkbenchUnavailable, project_search_terms,
                       publish_captures, warehouse_inputs)

INBOX = Path("/var/lib/ruiyi-pilot/local-intake")
MAX_BYTES = 128 * 1024 * 1024
EGRESS_CHECK = "https://toolbox.lingxing.com/api/getIp"
REMOTE_CONFIG = """set -eu
systemd-run --quiet --wait --pipe --collect --uid=ruiyi-pilot --gid=ruiyi-pilot \
    --property=EnvironmentFile=/etc/ruiyi-pilot/lingxing-openapi.env \
    /opt/ruiyi-pilot/.venv/bin/python - <<'PY'
from pathlib import Path
import json
import os
keys = ("LINGXING_OPENAPI_APP_ID", "LINGXING_OPENAPI_APP_SECRET", "LINGXING_OPENAPI_SID")
scope = Path("/var/lib/ruiyi-pilot/warehouse-source/scope.json").read_bytes().decode("utf-8")
print(json.dumps({"scope": scope, "credentials": {key: os.environ.get(key) for key in keys}}))
PY
"""
REMOTE_RECEIVE = """set -eu
app="$(systemctl show ruiyi-pilot -p WorkingDirectory --value)"
pid="$(systemctl show ruiyi-pilot -p MainPID --value)"
test -f "$app/lingxing_local_sync.py"
install -d -m 0700 -o ruiyi-pilot -g ruiyi-pilot /var/lib/ruiyi-pilot/local-intake
exec python3 -c '
import os
from pathlib import Path
import subprocess
import sys
app, pid = sys.argv[1:]
keys = {"RUIYI_WAREHOUSE_DSN", "RUIYI_WAREHOUSE_SCOPE_FILE", "RUIYI_WAREHOUSE_LISTING_FILE",
        "RUIYI_WAREHOUSE_ASSIGNMENTS_FILE", "RUIYI_SEARCH_TERM_DB"}
env = {"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
for field in Path(f"/proc/{pid}/environ").read_bytes().split(bytes(1)):
    key, separator, value = field.decode(errors="surrogateescape").partition("=")
    if separator and key in keys:
        env[key] = value
command = ["/usr/sbin/runuser", "-u", "ruiyi-pilot", "--preserve-environment", "--",
           "/opt/ruiyi-pilot/.venv/bin/python", str(Path(app) / "lingxing_local_sync.py"), "receive"]
sys.exit(subprocess.run(command, cwd=app, env=env).returncode)
' "$app" "$pid"
"""


def invoke_ssh(args, command, data):
    ssh = ["ssh", "-T", "-p", str(args.port), "-i", str(args.identity_file),
           "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
           "-o", f'UserKnownHostsFile="{args.known_hosts}"', "-o", f"GlobalKnownHostsFile={os.devnull}",
           "-o", "ConnectTimeout=8", "--", args.target, command]
    result = subprocess.run(ssh, input=data, capture_output=True, timeout=180, check=False)
    if command == REMOTE_RECEIVE and result.returncode == 1:
        response = json.loads(result.stdout)
        if isinstance(response, dict) and response.get("status") in {"evidence_saved", "warehouse_pending"}:
            return response
    if result.returncode != 0:
        raise ScopeError("测试服 SSH 处理失败，请核对固定主机指纹、连接和已部署版本")
    return json.loads(result.stdout)


def build_bundle(args, check_ip, context):
    scope_bytes = context["scope"].encode()
    spec = decode_json(scope_bytes)
    scope = Scope.from_json(spec)
    sid = spec.get("lingxing_sid")
    credentials = context["credentials"]
    app_id, app_secret, configured_sid = (credentials.get(key) for key in OPENAPI_ENV_KEYS)
    if not app_id or not app_secret or type(sid) is not int or configured_sid != str(sid):
        raise ScopeError("领星 OpenAPI 配置与测试服试点 SID 不一致")
    end = parse_day(args.end_date, "采集期末") if args.end_date else scope.end
    if end >= datetime.now(PACIFIC).date():
        raise ScopeError("采集期末须为已结束的美西业务日")

    schedule = plan(end, args.days)
    if args.days == 14:
        schedule[end] = (*schedule[end], "listing")
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=httpx.Timeout(22, connect=6)) as client:
        probe = client.get(EGRESS_CHECK)
        probe.raise_for_status()
        addresses = set(re.findall(r"(?<![0-9])(?:[0-9]{1,3}[.]){3}[0-9]{1,3}(?![0-9])", probe.text))
        if addresses != {str(check_ip)}:
            raise ScopeError("领星探针返回的本机公网 IP 与指定白名单地址不一致")
        api = OpenApi(client, app_id, app_secret)
        if args.days == 1:
            sources = tuple(source for source in SOURCE_NAMES if source != PRODUCT_PERFORMANCE)
            report = collect(api, sid, end.isoformat(), (*sources, PRODUCT_PERFORMANCE),
                             product_asins=scope.parent_by_child.keys())
            reports = [report]
            summary = {"status": report["status"],
                       "failed_sources": {key: item["reason"] for key, item in report["sources"].items()
                                          if item["status"] == "failed"}}
        else:
            with tempfile.TemporaryDirectory(prefix="ruiyi-lingxing-") as folder:
                output = Path(folder)
                summary = run_batch(api, sid, schedule, output, product_asins=scope.parent_by_child.keys())
                reports = [read_json(path) for day in schedule if (path := evidence_path(output, day)).is_file()]
    return {"purpose": "lingxing_local_intake", "egress_ip": str(check_ip), "sid": sid,
            "scope_sha256": hashlib.sha256(scope_bytes).hexdigest(),
            "start_date": min(schedule).isoformat(), "end_date": end.isoformat(),
            "collection": summary, "reports": reports}


def archive(inbox, raw, reports):
    digest = hashlib.sha256(raw).hexdigest()
    path = inbox / digest
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=inbox, prefix=".intake-") as directory:
            staged = Path(directory) / digest
            staged.mkdir(mode=0o700)
            with (staged / "receipt.json").open("xb") as out:
                out.write(raw)
            for day, report in reports.items():
                write_report(evidence_path(staged, day), report)
            try:
                staged.rename(path)
            except OSError:
                if not path.is_dir():
                    raise
    if (path / "receipt.json").read_bytes() != raw:
        raise ScopeError("保存的采集凭据与收到的数据不一致")
    return path


def receive(raw, inbox, env):
    bundle = decode_json(raw)
    if not isinstance(bundle, dict) or not isinstance(bundle.get("reports"), list):
        raise ScopeError("本机采集包缺少报表清单")
    inputs = warehouse_inputs(env)
    if inputs is None or not env.get(DSN_ENV):
        raise ScopeError("测试服等待已确认的范围、Listing 或数仓连接")
    scope_file = inputs[0].read_bytes()
    spec = decode_json(scope_file)
    sid = spec.get("lingxing_sid")
    if (bundle.get("purpose"), bundle.get("scope_sha256"), bundle.get("sid")) != (
        "lingxing_local_intake", hashlib.sha256(scope_file).hexdigest(), sid
    ):
        raise ScopeError("本机采集与测试服当前试点范围不一致")
    first = parse_day(bundle.get("start_date"), "采集开始日期")
    end = parse_day(bundle.get("end_date"), "采集期末日期")
    count = (end - first).days + 1
    if count not in (1, 14, 30) or end >= datetime.now(PACIFIC).date():
        raise ScopeError("入仓区间须含 1、14 或 30 个已结束的美西业务日")
    schedule = plan(end, count)
    reports = {}
    for report in bundle["reports"]:
        if not isinstance(report, dict):
            raise ScopeError("本机采集包含无效日报")
        day = parse_day(report.get("report_date"), "采集日期")
        if day not in schedule or day in reports:
            raise ScopeError("入仓证据的采集日期重复或超出范围")
        source_scope(report, sid, day)
        reports[day] = report
    directory = archive(inbox, raw, reports)
    result = {"receipt": directory.name, "sid": sid, "received_days": len(reports)}
    try:
        for day, sources in schedule.items():
            day_summary(reports.get(day, {}), sid, day, sources)
    except ScopeError as error:
        return {**result, "status": "evidence_saved", "reason": str(error)}
    try:
        warehouse = publish_captures(env[DSN_ENV], inputs, directory, first, end, expected_sid=sid)
    except (ScopeError, ProbeError, WarehouseUnavailable) as error:
        return {**result, "status": "warehouse_pending", "reason": str(error)}
    result.update(status="published", warehouse=warehouse)
    if search_db := env.get(SEARCH_DB_ENV):
        try:
            result["search_workbench"] = project_search_terms(
                env[DSN_ENV], search_db, warehouse["store_id"], sid, first, end)
        except (WarehouseUnavailable, WorkbenchUnavailable) as error:
            result["search_workbench"] = {"status": "pending", "reason": str(error)}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="command", required=True)
    connection = argparse.ArgumentParser(add_help=False)
    connection.add_argument("--target", required=True)
    connection.add_argument("--port", type=int, default=22)
    connection.add_argument("--identity-file", type=Path, required=True)
    connection.add_argument("--known-hosts", type=Path, required=True)
    connection.add_argument("--bundle", type=Path, required=True, help="本机保存及重传的采集包")
    collect_args = actions.add_parser("collect", parents=[connection])
    collect_args.add_argument("--egress-ip", type=ipaddress.IPv4Address, required=True)
    collect_args.add_argument("--end-date")
    collect_args.add_argument("--days", type=int, choices=(1, 14, 30), default=1)
    actions.add_parser("send", parents=[connection])
    actions.add_parser("receive")
    args = parser.parse_args(argv)
    try:
        if args.command == "receive":
            with gzip.GzipFile(fileobj=sys.stdin.buffer) as compressed:
                raw = compressed.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ScopeError("本机采集包超出试点工作量上限")
            result = receive(raw, INBOX, os.environ)
        else:
            if args.target.startswith("-") or not args.identity_file.is_file() or not args.known_hosts.is_file():
                raise ScopeError("请检查 SSH 目标、密钥和固定主机指纹文件")
            if args.command == "collect":
                if args.bundle.exists() or not args.bundle.parent.is_dir():
                    raise ScopeError("请选择已存在的目录和未使用的采集包文件名")
                context = invoke_ssh(args, "bash -s", REMOTE_CONFIG.encode())
                bundle = build_bundle(args, args.egress_ip, context)
                del context
                raw = json.dumps(bundle, ensure_ascii=False, default=decimal_json).encode()
                if len(raw) > MAX_BYTES:
                    raise ScopeError("本机采集包超出试点工作量上限")
                with args.bundle.open("xb") as stream:
                    stream.write(gzip.compress(raw))
            result = invoke_ssh(args, REMOTE_RECEIVE, args.bundle.read_bytes())
            if args.command == "collect":
                result["collection"] = bundle["collection"]
                result["bundle"] = str(args.bundle)
    except (ProbeError, ScopeError) as error:
        print(json.dumps({"status": "failed", "reason": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, KeyError, httpx.HTTPError, subprocess.SubprocessError):
        print(json.dumps({"status": "failed", "reason": "本机采集包或 SSH 传输失败"}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("status") == "published" else 1


if __name__ == "__main__":
    sys.exit(main())
