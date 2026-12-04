"""Exchange on-demand hourly observations with the allowlisted collector."""
from datetime import datetime
import json
from pathlib import Path
import secrets

from assemble_reconciliation import read_json, source_scope
from lingxing_openapi_probe import PACIFIC
from lingxing_sources_probe import decimal_json
from lingxing_today_probe import PURPOSE, TZ, authorized_campaigns
from operating_report_store import published_matrix
from reconcile_30d import ScopeError
from warehouse import WarehouseUnavailable

REDIS_ENV = "RUIYI_XIYOU_REDIS_URL"
SP_CAMPAIGNS_ENV = "RUIYI_LINGXING_TODAY_SP_CAMPAIGNS"
SP_EVIDENCE_ENV = "RUIYI_LINGXING_TODAY_SP_EVIDENCE_FILE"
LOCAL_HOURLY = "lingxing_local_hourly"
TTL_SECONDS = 300
REQUEST_SECONDS = 180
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


def claim_local_observation(env, listing_file, scope_sha, now):
    from redis.exceptions import RedisError

    try:
        with redis_client(env) as cache:
            key = cache.get(PENDING_KEY)
            if not key or not cache.exists(key+":requested") or cache.exists(key,key+":attempt"):
                return None
            matrix = published_matrix(env)
            if matrix is None or key != observation_key(matrix,now.date()):
                return None
            selected = [int(value) for value in env.get(SP_CAMPAIGNS_ENV,"").split(",") if value.strip()]
            profiles = {}
            if selected:
                if len(set(selected)) > 50 or any(value < 1 for value in selected):
                    raise ScopeError("今日 SP 样本配置无效")
                evidence = read_json(Path(env.get(SP_EVIDENCE_ENV) or listing_file))
                profiles = {str(campaign): profile for campaign, profile in
                            authorized_campaigns(source_scope(evidence,matrix.lingxing_sid),selected).items()}
            job = {"ticket":secrets.token_hex(16),"issued_at":now.isoformat(),"scope_sha256":scope_sha,
                   "store_id":matrix.store_id,"sid":matrix.lingxing_sid,"report_date":str(now.date()),
                   "children":request_scope(matrix),"campaign_profiles":profiles}
            if cache.set(key+":attempt",json.dumps(job),nx=True,ex=TTL_SECONDS):
                return {"status":"hourly_ready","job":job}
    except (RedisError, WarehouseUnavailable) as exc:
        raise TodayCacheUnavailable("今日小时采集任务暂不可读") from exc
    return None


def receive_local_observation(env, bundle, scope_sha, now):
    from redis.exceptions import RedisError

    matrix = published_matrix(env)
    if matrix is None or not env.get(REDIS_ENV):
        raise ScopeError("今日小时采集缺少已发布试点和缓存")
    key = observation_key(matrix,now.date())
    try:
        with redis_client(env) as cache:
            lease = cache.get(key+":attempt")
            job = json.loads(lease) if lease else {}
            if not job or bundle.get("ticket") != job["ticket"] or scope_sha != job["scope_sha256"]:
                raise ScopeError("今日小时采集任务已过期或试点范围已更新")
            snapshot = bundle["snapshot"]
            expected = {field:job[field] for field in ("store_id","sid","report_date","children","campaign_profiles")}
            expected.update(purpose=PURPOSE,timezone=TZ,currency="USD")
            if (not isinstance(snapshot,dict) or any(snapshot.get(field) != value for field,value in expected.items())
                    or snapshot.get("is_realtime") is not True or snapshot.get("history_eligible") is not False
                    or snapshot.get("status") not in {"observed","partially_observed"}):
                raise ScopeError("今日小时快照与店铺、日期或试点范围不一致")
            issued = datetime.fromisoformat(job["issued_at"])
            started, finished = (datetime.fromisoformat(snapshot[field]) for field in ("collected_from","collected_to"))
            if (started.utcoffset() is None or finished.utcoffset() is None or not issued <= started <= finished <= now
                    or finished.astimezone(PACIFIC).date() != now.date()):
                raise ScopeError("今日小时快照的采集时间不在当前任务内")
            remaining_ms = int((TTL_SECONDS - (now - finished).total_seconds()) * 1000)
            if remaining_ms <= 0:
                raise ScopeError("今日小时快照已过期")
            sales, sp = (snapshot["sources"][source] for source in ("sales","sp"))
            profiles = job["campaign_profiles"]
            if (not isinstance(sales,dict) or sales.keys() != set(job["children"]) or (sp is None) != (not profiles)
                    or sp and any(row["child_asin"] not in sales or profiles.get(str(row["campaign_id"])) != row["profile_id"]
                                  for row in sp.get("records",[]))):
                raise ScopeError("今日小时明细超出已核验子体与 SP 活动")
            if not any(item["status"] in COMPLETE for item in (*sales.values(),sp) if item):
                return {"status":"hourly_provider_unavailable"}
            stored = cache.set(key,json.dumps(snapshot,default=decimal_json),px=remaining_ms,nx=True)
            if stored:
                cache.delete(key+":requested")
            return {"status":"hourly_published" if stored else "idle"}
    except RedisError as exc:
        raise TodayCacheUnavailable("今日小时快照暂不可发布") from exc
