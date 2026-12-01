"""Refresh a short-lived, scoped LingXing observation on demand."""
from datetime import datetime
import json
import os

import httpx

from assemble_reconciliation import check_listing, read_json, source_scope
from lingxing_backfill_worker import openapi_settings
from lingxing_openapi_probe import OpenApi, PACIFIC, ProbeError
from lingxing_sources_probe import decimal_json
from lingxing_today_probe import PURPOSE, authorized_campaigns, run
from operating_report_store import published_matrix
from reconcile_30d import Scope
from warehouse import WarehouseUnavailable, warehouse_inputs

REDIS_ENV = "RUIYI_XIYOU_REDIS_URL"
SP_CAMPAIGNS_ENV = "RUIYI_LINGXING_TODAY_SP_CAMPAIGNS"
TTL_SECONDS = 300
REQUEST_SECONDS = 420
COMPLETE = {"observed", "empty_source"}
PENDING_KEY = "ruiyi:lingxing:today:v1:pending"


class TodayCacheUnavailable(RuntimeError):
    pass


def redis_client(env):
    from redis import Redis

    return Redis.from_url(env[REDIS_ENV],decode_responses=True,socket_connect_timeout=2,socket_timeout=2)


def observation_key(matrix, day):
    return f"ruiyi:lingxing:today:v1:{matrix.lingxing_sid}:{matrix.publication_sha256}:{day}"


def read_observation(cache, matrix, now):
    from redis.exceptions import RedisError

    day = now.astimezone(PACIFIC).date()
    key = observation_key(matrix,day)
    try:
        raw = cache.get(key)
        if raw:
            snapshot = json.loads(raw)
            finished = datetime.fromisoformat(snapshot["collected_to"])
            if ((snapshot["purpose"],snapshot["sid"],snapshot["report_date"],snapshot["children"]) ==
                    (PURPOSE,matrix.lingxing_sid,str(day),request_scope(matrix))
                    and snapshot["history_eligible"] is False
                    and snapshot["status"] in {"observed","partially_observed"}
                    and finished.utcoffset() is not None
                    and finished.astimezone(PACIFIC).date() == day
                    and 0 <= now.timestamp()-finished.timestamp() < TTL_SECONDS):
                return snapshot
        with cache.pipeline() as pipe:
            pipe.set(key+":requested","1",ex=REQUEST_SECONDS)
            pipe.set(PENDING_KEY,key,ex=REQUEST_SECONDS)
            pipe.execute()
    except RedisError as exc:
        raise TodayCacheUnavailable("今日小时缓存暂不可读") from exc
    except (ValueError, KeyError, TypeError):
        return None
    return None


def request_scope(matrix):
    return sorted(child.child_asin for parent in matrix.parents for child in parent.children)


def refresh(cache, matrix, settings, listing, campaigns, *, clock=None):
    if clock is None:
        clock = lambda: datetime.now(PACIFIC)
    start_day = clock().astimezone(PACIFIC).date()
    key = observation_key(matrix,start_day)
    if not cache.exists(key+":requested") or cache.exists(key):
        return "waiting"
    if not cache.set(key+":attempt","1",nx=True,ex=TTL_SECONDS):
        return "waiting_retry"
    app_id, app_secret, sid = settings
    if sid != matrix.lingxing_sid:
        return "invalid_scope"
    active_sp = authorized_campaigns(source_scope(listing,sid),campaigns)
    children = request_scope(matrix)
    with httpx.Client(follow_redirects=False,timeout=20) as transport:
        snapshot = run(OpenApi(transport,app_id,app_secret),sid,children,active_sp,None,clock)
    if snapshot["report_date"] != str(start_day) or snapshot["status"] == "day_changed":
        return "day_changed"
    sources = snapshot["sources"]
    if not any(item["status"] in COMPLETE for item in [*sources["sales"].values(),sources["sp"] or {}]
               if item):
        return "provider_unavailable"
    cache.set(key,json.dumps(snapshot,default=decimal_json),ex=TTL_SECONDS)
    cache.delete(key+":requested")
    return snapshot["status"]


def main():
    from redis.exceptions import RedisError

    env = os.environ
    status, settings = openapi_settings(env)
    if settings is None or not env.get(REDIS_ENV):
        return 0 if status != "invalid_configuration" else 2
    try:
        with redis_client(env) as cache:
            key = cache.get(PENDING_KEY)
            if not key or not cache.exists(key+":requested"):
                return 0
            matrix = published_matrix(env)
            inputs = warehouse_inputs(env)
            if matrix is None or inputs is None or key != observation_key(matrix,datetime.now(PACIFIC).date()):
                return 0
            listing = read_json(inputs[1])
            scope = Scope.from_json(read_json(inputs[0]))
            check_listing(scope,source_scope(listing,matrix.lingxing_sid))
            mapping = {child.child_asin:parent.parent_asin for parent in matrix.parents for child in parent.children}
            if scope.parent_by_child != mapping:
                return 2
            campaigns = [int(value) for value in env.get(SP_CAMPAIGNS_ENV,"").split(",") if value.strip()]
            if len(set(campaigns)) > 50 or any(value < 1 for value in campaigns):
                return 2
            result = refresh(cache,matrix,settings,listing,campaigns)
    except (OSError, ValueError, ProbeError, httpx.HTTPError, WarehouseUnavailable, RedisError):
        print("LingXing hourly observation could not be refreshed.")
        return 1
    if result not in {"waiting","waiting_retry"}:
        print(json.dumps({"status":result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
