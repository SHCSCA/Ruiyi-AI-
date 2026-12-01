"""Private Redis and PostgreSQL cache, quota, and audit for Xiyou pilot queries."""
import hashlib
import http.client
import json
import os
from contextlib import closing
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg
import redis
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from mcp_check import CheckError

PACIFIC = ZoneInfo("America/Los_Angeles")
TTL = timedelta(hours=24)
SCHEMA = "ruiyi_xiyou_pilot"
ENV_KEYS = ("RUIYI_XIYOU_CACHE_DSN", "RUIYI_XIYOU_CACHE_DATABASE", "RUIYI_XIYOU_REDIS_URL")
DDL = (
    f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}",
    f"""CREATE TABLE IF NOT EXISTS {SCHEMA}.cache_xiyou_keyword_intel (
        cache_key TEXT PRIMARY KEY,
        value JSONB NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS {SCHEMA}.quota_days (
        business_date DATE PRIMARY KEY,
        attempts INTEGER NOT NULL CHECK (attempts >= 0)
    )""",
    f"""CREATE TABLE IF NOT EXISTS {SCHEMA}.sys_mcp_usage_log (
        id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        business_date DATE NOT NULL,
        observed_at TIMESTAMPTZ NOT NULL,
        cache_key TEXT NOT NULL,
        source TEXT NOT NULL,
        status TEXT NOT NULL,
        live_attempt BOOLEAN NOT NULL
    )""",
)


def key_for(asin, keyword, rank_date=None):
    digest = hashlib.md5(keyword.encode("utf-8"), usedforsecurity=False).hexdigest()
    return f"xydc:kw:US:{asin}:{digest}" if rank_date is None else f"xydc:rank:US:{asin}:{digest}:{rank_date}"


class XiyouCache:
    def __init__(self, dsn, database, redis_client, quota, *, clock=lambda: datetime.now(timezone.utc)):
        if type(quota) is not int or quota < 1:
            raise CheckError("invalid_xiyou_daily_quota")
        self.dsn = dsn
        self.database = database
        self.redis = redis_client
        self.quota = quota
        self.alert_at = (quota * 80 + 99) // 100
        self.stop_at = (quota * 95 + 99) // 100
        self.clock = clock

    def connect(self):
        connection = psycopg.connect(self.dsn, autocommit=True, connect_timeout=5)
        try:
            actual, = connection.execute("SELECT pg_catalog.current_database()").fetchone()
            if actual != self.database:
                raise CheckError("xiyou_cache_database_mismatch")
            connection.execute("SET lock_timeout = '20s'")
        except BaseException:
            connection.close()
            raise
        return connection

    def initialize(self):
        with closing(self.connect()) as connection, connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('ruiyi_xiyou_pilot_schema'))")
            for statement in DDL:
                connection.execute(statement)

    def redis_get(self, key, model, now):
        try:
            encoded = self.redis.get(key)
            if encoded is None:
                return None
            entry = json.loads(encoded)
            expiry = datetime.fromisoformat(entry["expires_at"])
            if expiry.utcoffset() is not None and expiry > now:
                return model.model_validate(entry["value"], strict=True)
        except (redis.RedisError, KeyError, TypeError, ValueError, AttributeError):
            return None
        return None

    def redis_set(self, key, model, expiry, now):
        try:
            if (remaining := int((expiry - now).total_seconds())) > 0:
                self.redis.set(key, json.dumps({"value": model.model_dump(mode="json"),
                                                "expires_at": expiry.isoformat()}), ex=remaining)
        except redis.RedisError:
            pass

    def mirror_usage(self, day, attempts):
        key = f"xydc:quota:{day.isoformat()}"
        try:
            self.redis.eval("""
                local current = tonumber(redis.call('GET', KEYS[1]) or '0')
                if tonumber(ARGV[1]) >= current then
                    redis.call('SET', KEYS[1], ARGV[1], 'EX', 172800)
                end
                """, 1, key, attempts)
        except redis.RedisError:
            pass

    def stored(self, db, key, model):
        row = db.execute(f"SELECT value, expires_at FROM {SCHEMA}.cache_xiyou_keyword_intel WHERE cache_key=%s",
                         (key,)).fetchone()
        if not row:
            return None, None
        value, expiry = row
        try:
            return model.model_validate(value, strict=True), expiry
        except ValidationError:
            return None, None

    def fresh_many(self, keys, model):
        if not keys:
            return {}
        with closing(self.connect()) as db:
            rows = db.execute(f"""
                SELECT cache_key, value FROM {SCHEMA}.cache_xiyou_keyword_intel
                WHERE cache_key = ANY(%s) AND expires_at > %s
            """, (list(keys), self.clock())).fetchall()
        result = {}
        for key, value in rows:
            try:
                result[key] = model.model_validate(value, strict=True).model_dump(mode="json")
            except ValidationError:
                continue
        return result

    def save_live(self, db, key, model, expiry):
        db.execute(f"""
            INSERT INTO {SCHEMA}.cache_xiyou_keyword_intel (cache_key, value, expires_at) VALUES (%s, %s, %s)
            ON CONFLICT (cache_key) DO UPDATE SET value=excluded.value, expires_at=excluded.expires_at
            """, (key, Jsonb(model.model_dump(mode="json")), expiry))

    def lookup_many(self, keys, model, fetch_many):
        """Use one budget reservation and one upstream request for each batch of misses."""
        keys = sorted(set(keys))
        outcomes, calls = {}, 0
        try:
            with closing(self.connect()) as db:
                now = self.clock()
                day = now.astimezone(PACIFIC).date()
                missing = {}
                used = self.usage(db, day)
                for key in keys:
                    value = self.redis_get(key, model, now)
                    if value is not None:
                        self.audit(db, key, now, "redis", "OK")
                        outcomes[key] = self.outcome("OK", "redis", value, used)
                        continue
                    db.execute("SELECT pg_advisory_lock(pg_catalog.hashtextextended(%s, 0))", (key,))
                    value, expiry = self.stored(db, key, model)
                    if value is not None and expiry > self.clock():
                        self.redis_set(key, value, expiry, self.clock())
                        self.audit(db, key, now, "postgres", "OK")
                        outcomes[key] = self.outcome("OK", "postgres", value, used)
                    else:
                        missing[key] = value
                if not missing:
                    return outcomes, 0
                now = self.clock()
                day = now.astimezone(PACIFIC).date()
                reserved = self.reserve(db, day) if fetch_many is not None else None
                if reserved is None:
                    status = "QUOTA_EXCEEDED" if fetch_many is not None else "PENDING_CONFIGURATION"
                    used = self.usage(db, day)
                    if status == "QUOTA_EXCEEDED":
                        self.mirror_usage(day, used)
                    return {**outcomes, **self.batch_fallback(db, missing, now, status, used, False)}, 0
                try:
                    calls = 1
                    response = fetch_many(list(missing))
                    models = {key: model.model_validate(response[key], strict=True) for key in missing}
                except (CheckError, OSError, http.client.HTTPException, ValidationError, KeyError):
                    return {**outcomes, **self.batch_fallback(
                        db, missing, now, "UPSTREAM_UNAVAILABLE", reserved, True)}, 1
                received = self.clock()
                expiry = received + TTL
                with db.transaction():
                    for index, (key, value) in enumerate(models.items()):
                        self.save_live(db, key, value, expiry)
                        self.audit(db, key, now, "live", "OK", live=index == 0)
                for key, value in models.items():
                    self.redis_set(key, value, expiry, received)
                    outcomes[key] = self.outcome("OK", "live", value, reserved)
                return outcomes, 1
        except (psycopg.Error, CheckError):
            for key in keys:
                if key not in outcomes:
                    value = self.redis_get(key, model, self.clock())
                    outcomes[key] = (self.outcome("OK", "redis", value, None, audit=False) if value is not None else
                                     self.outcome("CACHE_BACKEND_UNAVAILABLE", "none", None, None, audit=False))
            return outcomes, calls

    def batch_fallback(self, db, missing, now, status, used, live):
        result = {}
        for index, (key, value) in enumerate(missing.items()):
            source = "stale" if value is not None and status != "PENDING_CONFIGURATION" else "none"
            self.audit(db, key, now, source, status, live=live and index == 0)
            result[key] = self.outcome(status, source, value if source == "stale" else None, used)
        return result

    def usage(self, db, day):
        row = db.execute(f"SELECT attempts FROM {SCHEMA}.quota_days WHERE business_date=%s", (day,)).fetchone()
        return row[0] if row else 0

    def reserve(self, db, day):
        reserved = db.execute(f"""
            INSERT INTO {SCHEMA}.quota_days AS quota (business_date, attempts) VALUES (%s, 1)
            ON CONFLICT (business_date) DO UPDATE SET attempts = quota.attempts + 1 WHERE quota.attempts < %s
            RETURNING attempts
        """, (day, self.stop_at)).fetchone()
        if reserved:
            self.mirror_usage(day, reserved[0])
            return reserved[0]
        return None

    def outcome(self, status, source, value, used, audit=True):
        level = None if used is None else ("circuit_open" if used >= self.stop_at else
                                          "warning" if used >= self.alert_at else "normal")
        return {"status": status, "source": source, "data": None if value is None else value.model_dump(mode="json"),
                "cache_hit": source in {"redis", "postgres"}, "used_today": used, "daily_quota": self.quota,
                "warning_at": self.alert_at, "circuit_at": self.stop_at, "usage_level": level,
                "audit_recorded": audit}

    def audit(self, db, key, now, source, status, live=False):
        db.execute(f"""INSERT INTO {SCHEMA}.sys_mcp_usage_log
                        (business_date, observed_at, cache_key, source, status, live_attempt)
                        VALUES (%s, %s, %s, %s, %s, %s)""",
                   (now.astimezone(PACIFIC).date(), now, key, source, status, live))

    def redis_hit(self, key, now, value):
        try:
            with closing(self.connect()) as db:
                used = self.usage(db, now.astimezone(PACIFIC).date())
                self.audit(db, key, now, "redis", "OK")
        except (psycopg.Error, CheckError):
            return self.outcome("OK", "redis", value, None, audit=False)
        return self.outcome("OK", "redis", value, used)

    def lookup(self, key, model, fetch):
        now = self.clock()
        if (value := self.redis_get(key, model, now)) is not None:
            return self.redis_hit(key, now, value)
        try:
            with closing(self.connect()) as db:
                # This session lock serializes independent workers on one query through provider and cache write.
                db.execute("SELECT pg_advisory_lock(pg_catalog.hashtextextended(%s, 0))", (key,))
                return self.lookup_locked(db, key, model, fetch)
        except (psycopg.Error, CheckError):
            return self.outcome("CACHE_BACKEND_UNAVAILABLE", "none", None, None, audit=False)

    def lookup_locked(self, db, key, model, fetch):
        now = self.clock()
        day = now.astimezone(PACIFIC).date()
        value, expiry = self.stored(db, key, model)
        if value is not None and expiry > now:
            self.redis_set(key, value, expiry, now)
            self.audit(db, key, now, "postgres", "OK")
            return self.outcome("OK", "postgres", value, self.usage(db, day))
        if fetch is None:
            self.audit(db, key, now, "none", "PENDING_CONFIGURATION")
            return self.outcome("PENDING_CONFIGURATION", "none", None, self.usage(db, day))
        used = self.reserve(db, day)
        if used is None:
            source = "stale" if value is not None else "none"
            used = self.usage(db, day)
            self.mirror_usage(day, used)
            self.audit(db, key, now, source, "QUOTA_EXCEEDED")
            return self.outcome("QUOTA_EXCEEDED", source, value, used)
        try:
            observed = model.model_validate(fetch(), strict=True)
        except (CheckError, OSError, http.client.HTTPException, ValidationError):
            source = "stale" if value is not None else "none"
            self.audit(db, key, now, source, "UPSTREAM_UNAVAILABLE", live=True)
            return self.outcome("UPSTREAM_UNAVAILABLE", source, value, self.usage(db, day))
        received = self.clock()
        expiry = received + TTL
        with db.transaction():
            self.save_live(db, key, observed, expiry)
            self.audit(db, key, now, "live", "OK", live=True)
        self.redis_set(key, observed, expiry, received)
        return self.outcome("OK", "live", observed, self.usage(db, day))


def cache_from_env():
    if any(not os.environ.get(name) for name in ENV_KEYS):
        raise CheckError("pending_xiyou_cache_configuration")
    dsn, database, url = (os.environ[name] for name in ENV_KEYS)
    raw_quota = os.environ.get("RUIYI_XIYOU_DAILY_QUOTA", "1000")
    try:
        quota = int(raw_quota)
        client = redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    except (ValueError, TypeError) as exc:
        raise CheckError("invalid_xiyou_cache_configuration") from exc
    return XiyouCache(dsn, database, client, quota)
