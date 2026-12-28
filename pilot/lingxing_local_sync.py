"""Read LingXing from the allowlisted host and deliver evidence over pinned SSH."""
import argparse
from contextlib import nullcontext
from datetime import datetime, timedelta
import gzip
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile

import httpx

from assemble_reconciliation import decode_json, read_json, source_scope
from fba_snapshot import publish_snapshot
from lingxing_backfill_queue import report_progress
from lingxing_capture_batch import day_summary, evidence_path, plan, run_batch, write_report
from lingxing_local_jobs import next_local_job, receive_job, verify_scheduled_capture
from lingxing_openapi_probe import OPENAPI_ENV_KEYS, PACIFIC, PRODUCT_PERFORMANCE_PATH, OpenApi, ProbeError
from lingxing_sources_probe import PRODUCT_PERFORMANCE, SALES_TYPES, SOURCE_NAMES, collect, decimal_json
from lingxing_today_cache import (LOCAL_HOURLY, REDIS_ENV, TodayCacheUnavailable, claim_local_observation,
                                  receive_local_observation)
from lingxing_today_probe import run as observe_today
from operating_day import publish_operating_days
from reconcile_30d import Scope, ScopeError, parse_day
from warehouse import (DSN_ENV, SEARCH_DB_ENV, WarehouseUnavailable, WorkbenchUnavailable, project_search_terms,
                       publish_captures, warehouse_inputs)
from warehouse_audit import AUDIT_TABLES, audit_job, period_query

INBOX = Path("/var/lib/ruiyi-pilot/local-intake")
MAX_BYTES = 128 * 1024 * 1024
EGRESS_CHECK = "https://toolbox.lingxing.com/api/getIp"
SCHEDULE_STATUS = "lingxing_local_schedule_status"
RESTRICTED_CONFIG = "ruiyi-pilot-config"
RESTRICTED_RECEIVE = "ruiyi-pilot-intake"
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
        "RUIYI_WAREHOUSE_ASSIGNMENTS_FILE", "RUIYI_SEARCH_TERM_DB", "RUIYI_LINGXING_BACKFILL_DB",
        "RUIYI_XIYOU_REDIS_URL", "RUIYI_LINGXING_TODAY_SP_CAMPAIGNS", "RUIYI_LINGXING_TODAY_SP_EVIDENCE_FILE"}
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
    result = subprocess.run(ssh, input=data, capture_output=True, timeout=180, check=False,
                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    if command in {REMOTE_RECEIVE, RESTRICTED_RECEIVE} and result.returncode == 1 and result.stdout:
        response = json.loads(result.stdout)
        if isinstance(response, dict) and response.get("status") in {"evidence_saved", "warehouse_pending",
                                                                     "hourly_provider_unavailable"}:
            return response
    if result.returncode != 0:
        raise ScopeError("测试服 SSH 处理失败，请核对固定主机指纹、连接和已部署版本")
    return json.loads(result.stdout)


def collect_audit_references(api, sid, end):
    references = {}
    try:
        token = api.authenticate()
    except (ProbeError, httpx.HTTPError):
        return references
    for window in AUDIT_TABLES:
        query = period_query(sid, end-timedelta(days=window-1), end)
        start = datetime.now(PACIFIC)
        try:
            rows = api.offset_rows(token, PRODUCT_PERFORMANCE_PATH, query)
        except (ProbeError, httpx.HTTPError):
            continue
        references[str(window)] = {"query": query, "rows": rows, "collected_from": start.isoformat(),
                                   "collected_to": datetime.now(PACIFIC).isoformat()}
    return references


def local_credentials(spec, context):
    sid = spec.get("lingxing_sid")
    credentials = context["credentials"]
    app_id, app_secret, configured_sid = (credentials.get(key) for key in OPENAPI_ENV_KEYS)
    if not app_id or not app_secret or type(sid) is not int or configured_sid != str(sid):
        raise ScopeError("领星 OpenAPI 配置与测试服试点 SID 不一致")
    return app_id, app_secret, sid


def verify_egress(client, check_ip):
    probe = client.get(EGRESS_CHECK)
    probe.raise_for_status()
    addresses = set(re.findall(r"(?<![0-9])(?:[0-9]{1,3}[.]){3}[0-9]{1,3}(?![0-9])", probe.text))
    if addresses != {str(check_ip)}:
        raise ScopeError("领星探针返回的本机公网 IP 与指定白名单地址不一致")


def build_bundle(args, check_ip, context, *, job=None, workdir=None):
    scope_bytes = context["scope"].encode()
    spec = decode_json(scope_bytes)
    scope = Scope.from_json(spec)
    app_id, app_secret, sid = local_credentials(spec, context)
    end = parse_day(args.end_date, "采集期末") if args.end_date else scope.end
    if end >= datetime.now(PACIFIC).date():
        raise ScopeError("采集期末须为已结束的美西业务日")

    schedule = plan(end, args.days)
    scheduled = bool(job and job.get("scheduled_for"))
    if scheduled:
        schedule = {day: (*sources, *SALES_TYPES, PRODUCT_PERFORMANCE) for day, sources in schedule.items()}
        schedule[end] = (*schedule[end], "listing", "fba_inventory")
    elif args.days == 14:
        schedule[end] = (*schedule[end], "listing")
    metadata = {}
    with httpx.Client(follow_redirects=False, trust_env=False, timeout=httpx.Timeout(22, connect=6)) as client:
        verify_egress(client, check_ip)
        api = OpenApi(client, app_id, app_secret)
        if args.days == 1 and job is None:
            sources = tuple(source for source in SOURCE_NAMES if source != PRODUCT_PERFORMANCE)
            report = collect(api, sid, end.isoformat(), (*sources, PRODUCT_PERFORMANCE),
                             product_asins=scope.parent_by_child.keys())
            reports = [report]
            summary = {"status": report["status"],
                       "failed_sources": {key: item["reason"] for key, item in report["sources"].items()
                                          if item["status"] == "failed"}}
        else:
            working_folder = nullcontext(workdir) if workdir else tempfile.TemporaryDirectory(prefix="ruiyi-lingxing-")
            with working_folder as folder:
                output = Path(folder)
                summary = run_batch(api, sid, schedule, output, product_asins=scope.parent_by_child.keys())
                reports = [read_json(path) for day in schedule if (path := evidence_path(output, day)).is_file()]
        if job:
            metadata["local_job"] = job["id"]
        if scheduled and summary["status"] == "complete":
            metadata["audit_references"] = collect_audit_references(api,sid,end)
    return {"purpose": "lingxing_local_intake", "egress_ip": str(check_ip), "sid": sid,
            "scope_sha256": hashlib.sha256(scope_bytes).hexdigest(),
            "start_date": min(schedule).isoformat(), "end_date": end.isoformat(),
            "collection": summary, "reports": reports, **metadata}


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


def publish_bundle(directory, reports, schedule, env, inputs, spec, *, job=None, references=None, now=None):
    first, end = min(schedule), max(schedule)
    sid = spec["lingxing_sid"]
    result = {"receipt": directory.name, "sid": sid, "received_days": len(reports)}
    scheduled_for = job.get("scheduled_for") if job else None
    try:
        day_sources = {str(day): day_summary(reports.get(day, {}), sid, day, sources)["data_sha256"]
                       for day, sources in schedule.items()}
        if scheduled_for:
            verify_scheduled_capture(schedule, reports, now)
            for day, report in reports.items():
                required = (*SALES_TYPES, PRODUCT_PERFORMANCE)
                if day == end:
                    required = (*required, "listing", "fba_inventory")
                day_summary(report, sid, day, required)
    except ScopeError as error:
        return {**result, "status": "evidence_saved", "stage": "evidence", "reason": str(error)}
    try:
        warehouse = publish_captures(env[DSN_ENV], inputs, directory, first, end, expected_sid=sid)
    except (ScopeError, ProbeError, WarehouseUnavailable) as error:
        return {**result, "status": "warehouse_pending", "stage": "warehouse", "reason": str(error)}
    result.update(status="published", warehouse=warehouse)
    if search_db := env.get(SEARCH_DB_ENV):
        try:
            result["search_workbench"] = project_search_terms(
                env[DSN_ENV], search_db, warehouse["store_id"], sid, first, end)
        except (WarehouseUnavailable, WorkbenchUnavailable) as error:
            result["search_workbench"] = {"status": "pending", "reason": str(error)}
            if job:
                return {**result, "status": "warehouse_pending", "stage": "workbench", "reason": str(error)}
    if scheduled_for:
        stage = "operating"
        try:
            operating = publish_operating_days(env[DSN_ENV],spec,schedule,directory,directory,directory,now=now)
            if operating["status"] != "ready":
                raise ScopeError("定时回刷的日报证据尚未齐备")
            result["operating"] = operating
            try:
                result["inventory"] = publish_snapshot(env[DSN_ENV], spec, evidence_path(directory, end), end, now=now)
            except (OSError, ScopeError, WarehouseUnavailable):
                result["inventory"] = "pending_evidence"
            stage = "audit"
            audited = audit_job(env[DSN_ENV],sid,end,scheduled_job_id=job["id"],
                                references=references,day_sources=day_sources)
            result["audit"] = {str(window): report["status"] for window, report in audited["windows"].items()}
        except (ScopeError, ProbeError, WarehouseUnavailable) as error:
            return {**result, "status": "warehouse_pending", "stage": stage, "reason": str(error)}
    return result


LOCAL_FAILURE_KINDS = {"evidence": "storage_or_evidence", "warehouse": "warehouse_publish",
                       "workbench": "search_term_publish", "operating": "operating_publish", "audit": "audit_publish"}


def receive(raw, inbox, env, *, now=None):
    bundle = decode_json(raw)
    if not isinstance(bundle, dict):
        raise ScopeError("本机采集包须为 JSON 对象")
    inputs = warehouse_inputs(env)
    if inputs is None or not env.get(DSN_ENV):
        raise ScopeError("测试服等待已确认的范围、Listing 或数仓连接")
    now = datetime.now(PACIFIC) if now is None else now.astimezone(PACIFIC)
    scope_file = inputs[0].read_bytes()
    scope_sha = hashlib.sha256(scope_file).hexdigest()
    if bundle.get("purpose") == SCHEDULE_STATUS:
        dispatch = next_local_job(env, now)
        if dispatch["status"] == "job_ready":
            return {**dispatch, "scope_sha256": scope_sha}
        if bundle.get("hourly") is True and env.get(REDIS_ENV):
            if hourly := claim_local_observation(env, inputs[1], scope_sha, now):
                return hourly
        return {"status": "idle", "scheduler": dispatch["status"]}
    if bundle.get("purpose") == LOCAL_HOURLY:
        return receive_local_observation(env, bundle, scope_sha, now)
    if not isinstance(bundle.get("reports"), list):
        raise ScopeError("本机采集包缺少报表清单")
    spec = decode_json(scope_file)
    sid = spec.get("lingxing_sid")
    if (bundle.get("purpose"), bundle.get("scope_sha256"), bundle.get("sid")) != ("lingxing_local_intake", scope_sha, sid):
        raise ScopeError("本机采集与测试服当前试点范围不一致")
    first = parse_day(bundle.get("start_date"), "采集开始日期")
    end = parse_day(bundle.get("end_date"), "采集期末日期")
    count = (end - first).days + 1
    job_id = bundle.get("local_job")
    valid_count = 1 <= count <= 14 if job_id is not None else count in (1, 14, 30)
    if not valid_count or end >= now.date():
        raise ScopeError("入仓区间须为允许长度的已结束美西业务日")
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
    if job_id is None:
        return publish_bundle(directory,reports,schedule,env,inputs,spec)
    references = bundle.get("audit_references", {})
    if not isinstance(references, dict):
        raise ScopeError("本机对账凭据格式无效")
    with receive_job(inbox,env,job_id,first,end,now) as (path,job):
        if job["status"] == "complete":
            return {"status": "published", "job_id": job_id, "receipt": directory.name, "already_complete": True}
        result = publish_bundle(directory,reports,schedule,env,inputs,spec,job=job,references=references,now=now)
        pending = [str(day) for day in schedule if day not in reports]
        complete = result["status"] == "published"
        stage = result.get("stage")
        failure = None if complete else (stage, pending[0] if pending else None, LOCAL_FAILURE_KINDS[stage], [])
        collection = bundle.get("collection")
        if isinstance(collection, dict):
            reused = collection.get("reused_days")
            days = collection.get("days")
        else:
            reused, days = None, None
        reused = reused if type(reused) is int and 0 <= reused <= len(reports) else 0
        if stage == "evidence" and pending and isinstance(days, dict):
            entry = days.get(pending[0], {})
            if isinstance(entry, dict) and entry.get("failure_kind") in {"rate_limit", "request"}:
                sources = entry.get("failed_sources")
                failure = (stage, pending[0], entry["failure_kind"], sorted(sources) if isinstance(sources, dict) else [])
        report_progress(path,job_id,len(reports),reused,pending,result="complete" if complete else "failed",failure=failure)
        return {**result, "job_id": job_id}


def send_bundle(args, raw):
    command = RESTRICTED_RECEIVE if args.restricted else REMOTE_RECEIVE
    return invoke_ssh(args, command, gzip.compress(raw))


def remote_config(args):
    if args.restricted:
        return invoke_ssh(args, RESTRICTED_CONFIG, None)
    return invoke_ssh(args, "bash -s", REMOTE_CONFIG.encode())


def encode_bundle(bundle):
    raw = json.dumps(bundle, ensure_ascii=False, default=decimal_json).encode()
    if len(raw) > MAX_BYTES:
        raise ScopeError("本机采集包超出试点工作量上限")
    return raw


def run_local_hourly(args, job):
    context = remote_config(args)
    scope_bytes = context["scope"].encode()
    spec = decode_json(scope_bytes)
    children = sorted(Scope.from_json(spec).parent_by_child)
    app_id, app_secret, sid = local_credentials(spec,context)
    clock = lambda: datetime.now(PACIFIC)
    if (hashlib.sha256(scope_bytes).hexdigest(),spec["store_id"],sid,children,str(clock().date())) != (
        job["scope_sha256"],job["store_id"],job["sid"],job["children"],job["report_date"]
    ):
        raise ScopeError("今日采集前试点范围或美西业务日已更新")
    campaigns = {int(campaign): profile for campaign,profile in job["campaign_profiles"].items()}
    with httpx.Client(follow_redirects=False,trust_env=False,timeout=httpx.Timeout(22,connect=6)) as client:
        verify_egress(client,args.egress_ip)
        snapshot = observe_today(OpenApi(client,app_id,app_secret),sid,children,campaigns,None,clock)
    if snapshot["report_date"] != job["report_date"] or snapshot["status"] == "day_changed":
        return {"status":"idle"}
    if sp := snapshot["sources"]["sp"]:
        if "records" in sp:
            sp["records"] = [row for row in sp["records"] if row["child_asin"] in children]
            sp.pop("latest_active_hour",None)
    snapshot["store_id"] = spec["store_id"]
    return send_bundle(args,encode_bundle({"purpose":LOCAL_HOURLY,"ticket":job["ticket"],"snapshot":snapshot}))


def run_local_job(args):
    dispatch = send_bundle(args,encode_bundle({"purpose":SCHEDULE_STATUS,"hourly":args.restricted}))
    if args.restricted and dispatch["status"] == "hourly_ready":
        return run_local_hourly(args,dispatch["job"])
    if dispatch["status"] != "job_ready":
        return dispatch
    job = dispatch["job"]
    first = parse_day(job["start_date"], "回刷开始日期")
    end = parse_day(job["end_date"], "回刷期末日期")
    if not re.fullmatch("[0-9a-f]{32}",job["id"]) or not re.fullmatch("[0-9a-f]{64}",dispatch["scope_sha256"]):
        raise ScopeError("测试服回刷任务凭据无效")
    args.days = (end - first).days + 1
    args.end_date = str(end)
    folder = args.spool / f'{job["id"]}-{dispatch["scope_sha256"][:12]}'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    cached = folder / "complete.json.gz"
    if cached.is_file():
        command = RESTRICTED_RECEIVE if args.restricted else REMOTE_RECEIVE
        return invoke_ssh(args, command, cached.read_bytes())
    context = remote_config(args)
    if hashlib.sha256(context["scope"].encode()).hexdigest() != dispatch["scope_sha256"]:
        raise ScopeError("采集前测试服试点范围已更新")
    bundle = build_bundle(args,args.egress_ip,context,job=job,workdir=folder)
    del context
    complete = bundle["collection"]["status"] == "complete"
    compressed = gzip.compress(encode_bundle(bundle))
    with tempfile.NamedTemporaryFile(dir=folder, prefix="attempt-", suffix=".json.gz", delete=False) as stream:
        stream.write(compressed)
        staged = Path(stream.name)
    if complete:
        staged.replace(cached)
    command = RESTRICTED_RECEIVE if args.restricted else REMOTE_RECEIVE
    return invoke_ssh(args,command,compressed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="command", required=True)
    connection = argparse.ArgumentParser(add_help=False)
    connection.add_argument("--target", required=True)
    connection.add_argument("--port", type=int, default=22)
    connection.add_argument("--identity-file", type=Path, required=True)
    connection.add_argument("--known-hosts", type=Path, required=True)
    connection.add_argument("--restricted", action="store_true", help="使用测试服专用采集 SSH 密钥")
    transfer = argparse.ArgumentParser(add_help=False, parents=[connection])
    transfer.add_argument("--bundle", type=Path, required=True, help="本机保存及重传的采集包")
    collect_args = actions.add_parser("collect", parents=[transfer])
    collect_args.add_argument("--egress-ip", type=ipaddress.IPv4Address, required=True)
    collect_args.add_argument("--end-date")
    collect_args.add_argument("--days", type=int, choices=(1, 14, 30), default=1)
    actions.add_parser("send", parents=[transfer])
    daily_args = actions.add_parser("daily", parents=[connection])
    daily_args.add_argument("--egress-ip", type=ipaddress.IPv4Address, required=True)
    daily_args.add_argument("--spool", type=Path, required=True, help="保存任务日包及重试凭据的本机目录")
    actions.add_parser("receive")
    args = parser.parse_args(argv)
    try:
        if os.name=="nt" and args.command in ("collect","daily"):
            raise ScopeError("ad_collection_server_only")
        if args.command == "receive":
            with gzip.GzipFile(fileobj=sys.stdin.buffer) as compressed:
                raw = compressed.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ScopeError("本机采集包超出试点工作量上限")
            result = receive(raw, INBOX, os.environ)
        else:
            if args.target.startswith("-") or not args.identity_file.is_file() or not args.known_hosts.is_file():
                raise ScopeError("请检查 SSH 目标、密钥和固定主机指纹文件")
            if args.command == "daily":
                result = run_local_job(args)
            elif args.command == "collect":
                if args.bundle.exists() or not args.bundle.parent.is_dir():
                    raise ScopeError("请选择已存在的目录和未使用的采集包文件名")
                context = remote_config(args)
                bundle = build_bundle(args, args.egress_ip, context)
                del context
                raw = encode_bundle(bundle)
                with args.bundle.open("xb") as stream:
                    stream.write(gzip.compress(raw))
            if args.command != "daily":
                command = RESTRICTED_RECEIVE if args.restricted else REMOTE_RECEIVE
                result = invoke_ssh(args, command, args.bundle.read_bytes())
            if args.command == "collect":
                result["collection"] = bundle["collection"]
                result["bundle"] = str(args.bundle)
    except (ProbeError, ScopeError, TodayCacheUnavailable, WarehouseUnavailable) as error:
        print(json.dumps({"status": "failed", "reason": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, httpx.HTTPError, subprocess.SubprocessError):
        print(json.dumps({"status": "failed", "reason": "本机采集包或 SSH 传输失败"}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("status") in {"published", "idle", "job_ready", "hourly_ready", "hourly_published"} else 1


if __name__ == "__main__":
    sys.exit(main())
