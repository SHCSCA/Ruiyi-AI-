"""Check keyword scope and cache behavior, with optional real Redis/PG integration."""
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from w7_legacy_http import app
from mcp_check import CheckError
from xiyou_cache import ENV_KEYS, SCHEMA, XiyouCache, cache_from_env, key_for
from xiyou_keyword import KeywordEvidence, aba_protection, read_keyword

TERM = "test water tap"
SAMPLE = {"status": 200, "data": {"total": 1, "list": [{
    "searchTerm": TERM, "abaReport": {"reportFromDate": "2026-11-15", "reportToDate": "2026-11-21",
                                     "weeklySearchVolume": 810, "searchFrequencyRank": 50000},
    "costPerClick": {"value": "1.50", "minSuggestedBid": "1.10", "maxSuggestedBid": "1.80"},
}]}}


class KeywordSourceTest(unittest.TestCase):
    def test_provider_rank_threshold_and_unknowns(self):
        value = KeywordEvidence.model_validate(read_keyword([SAMPLE, SAMPLE], TERM), strict=True).model_dump()
        self.assertEqual((value["weekly_search_volume"], value["minimum_suggested_bid"]), (810, "1.10"))
        result = {"status": "OK", "data": value}
        self.assertIs(aba_protection(result, 30, 0, 30, 50000), True)
        self.assertIs(aba_protection(result, 29, 0, 30, 50000), False)
        self.assertIs(aba_protection(result, 31, 0, 30, 49999), False)
        self.assertIsNone(aba_protection(result, 31, None, 30, 50000))
        self.assertIsNone(aba_protection(dict(result, status="QUOTA_EXCEEDED"), 31, 0, 30, 50000))
        with self.assertRaisesRegex(CheckError, "out_of_scope"):
            read_keyword([SAMPLE], "another term")
        missing = read_keyword([{"status": 200, "data": {"total": 1, "list": [
            {"searchTerm": TERM, "abaReport": None, "costPerClick": None}]}}], TERM)
        self.assertIsNone(aba_protection({"status": "OK", "data": missing}, 30, 0, 30, 50000))

    def test_private_monitor_exposes_pending_state_without_provider_configuration(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        with patch.dict(os.environ, {"RUIYI_ANNUAL_INDEX": str(root / "missing.sqlite")}, clear=True), TestClient(app) as client:
            page = client.get("/sync")
            self.assertEqual(page.status_code, 200)
            self.assertIn("西柚 MCP 情报缓存", page.text)
            result = client.get("/api/v1/sync/status")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json()["xiyou"], {"status": "pending_configuration"})
        self.assertEqual(result.json()["lingxing"], {"status": "not_scheduled", "tasks": [], "snapshot_days": None,
            "connection":{"status":"not_checked","http_status":None,"checked_at":None}})


@unittest.skipUnless(os.environ.get("RUIYI_XIYOU_CACHE_INTEGRATION") == "1"
                     and all(os.environ.get(key) for key in ENV_KEYS), "requires private Redis and PostgreSQL")
class XiyouCacheIntegrationTest(unittest.TestCase):
    def setUp(self):
        base = cache_from_env()
        self.now = datetime(2026, 9, 1, 20, tzinfo=timezone.utc)
        self.cache = XiyouCache(base.dsn, base.database, base.redis, 2, clock=lambda: self.now)
        self.cache.initialize()
        self.key = key_for("", uuid4().hex)
        self.calls = 0

    def fetch(self):
        self.calls += 1
        return read_keyword([SAMPLE], TERM)

    def test_redis_postgres_expiry_and_quota_have_no_extra_live_calls(self):
        self.now += timedelta(days=1)
        live = self.cache.lookup(self.key, KeywordEvidence, self.fetch)
        self.assertEqual((live["status"], live["source"], live["used_today"]), ("OK", "live", 1))
        self.assertGreaterEqual(self.cache.redis.ttl(self.key), 86395)
        first_timestamp = self.now
        self.now += timedelta(hours=1)
        redis_hit = self.cache.lookup(self.key, KeywordEvidence, self.fetch)
        self.assertEqual((redis_hit["source"], redis_hit["used_today"]), ("redis", 1))
        self.cache.redis.delete(self.key)
        pg_hit = self.cache.lookup(self.key, KeywordEvidence, self.fetch)
        self.assertEqual((pg_hit["source"], pg_hit["used_today"]), ("postgres", 1))
        self.assertTrue(82795 <= self.cache.redis.ttl(self.key) <= 82800)
        with closing(self.cache.connect()) as db:
            db.execute(f"UPDATE {SCHEMA}.cache_xiyou_keyword_intel SET expires_at=%s WHERE cache_key=%s",
                       (first_timestamp, self.key))
        self.cache.redis.delete(self.key)
        second = self.cache.lookup(key_for("", uuid4().hex), KeywordEvidence, self.fetch)
        self.assertEqual(second["usage_level"], "circuit_open")
        stale = self.cache.lookup(self.key, KeywordEvidence, self.fetch)
        self.assertEqual((stale["status"], stale["source"], stale["used_today"]), ("QUOTA_EXCEEDED", "stale", 2))
        self.assertEqual(stale["data"]["aba_rank"], 50000)
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.cache.redis.get(f"xydc:quota:{self.now.date()}"), "2")
        with closing(self.cache.connect()) as db:
            sources = db.execute(f"SELECT source FROM {SCHEMA}.sys_mcp_usage_log WHERE cache_key=%s ORDER BY id",
                                 (self.key,)).fetchall()
        self.assertEqual([source for source, in sources], ["live", "redis", "postgres", "stale"])

    def test_concurrent_queries_deduplicate_and_quota_survives_redis_key_loss(self):
        self.now += timedelta(days=2)
        with ThreadPoolExecutor(max_workers=5) as pool:
            values = list(pool.map(lambda _: self.cache.lookup(self.key, KeywordEvidence, self.fetch), range(5)))
        self.assertTrue(all(result["status"] == "OK" for result in values))
        self.assertEqual(sum(result["source"] == "live" for result in values), 1)
        day_key = f"xydc:quota:{self.now.date()}"
        self.cache.redis.delete(day_key)
        one_more = self.cache.lookup(key_for("", uuid4().hex), KeywordEvidence, self.fetch)
        self.assertEqual(one_more["used_today"], 2)
        self.cache.redis.delete(day_key)
        unavailable = self.cache.lookup(key_for("", uuid4().hex), KeywordEvidence, self.fetch)
        self.assertEqual((unavailable["status"], unavailable["data"]), ("QUOTA_EXCEEDED", None))
        self.assertEqual(self.cache.redis.get(day_key), "2")
        self.assertEqual(self.calls, 2)

    def test_bulk_misses_share_one_quota_and_cached_members_do_not_requery(self):
        self.now += timedelta(days=3)
        other = key_for("", uuid4().hex)
        requests = []

        def fetch_many(keys):
            requests.append(set(keys))
            return {key: read_keyword([SAMPLE], TERM) for key in keys}

        first, calls = self.cache.lookup_many([self.key, other, other], KeywordEvidence, fetch_many)
        self.assertEqual(calls, 1)
        self.assertEqual(requests, [{self.key, other}])
        self.assertEqual({item["used_today"] for item in first.values()}, {1})
        second, calls = self.cache.lookup_many([other, self.key], KeywordEvidence, fetch_many)
        self.assertEqual(calls, 0)
        self.assertEqual({item["source"] for item in second.values()}, {"redis"})
        with closing(self.cache.connect()) as db:
            audit = db.execute(f"SELECT COUNT(*) FROM {SCHEMA}.sys_mcp_usage_log WHERE cache_key = ANY(%s) AND live_attempt",
                               ([self.key, other],)).fetchone()
        self.assertEqual(audit, (1,))

    def test_forced_batch_refreshes_fresh_entries_once_and_retains_them_when_quota_blocks(self):
        self.now += timedelta(days=5)
        keys = [self.key, key_for("", uuid4().hex)]
        requests = []
        def fetch_many(tokens):
            requests.append(tokens)
            self.now += timedelta(seconds=2)
            return {key: read_keyword([SAMPLE], TERM) for key in tokens}
        self.assertEqual(self.cache.lookup_many(keys, KeywordEvidence, fetch_many)[1], 1)
        self.now += timedelta(hours=2)
        forced, calls = self.cache.lookup_many(keys, KeywordEvidence, fetch_many, force=True)
        self.assertEqual(calls, 1)
        self.assertEqual({item["used_today"] for item in forced.values()}, {2})
        self.assertTrue(all(self.cache.redis.ttl(key) >= 86395 for key in keys))
        blocked, calls = self.cache.lookup_many(keys, KeywordEvidence, fetch_many, force=True)
        self.assertEqual(calls, 0)
        self.assertEqual(requests, [sorted(keys), sorted(keys)])
        for item in blocked.values():
            self.assertEqual((item["status"], item["source"], item["data"]["aba_rank"]),
                             ("QUOTA_EXCEEDED", "postgres", 50000))

    def test_monitor_counts_batch_quota_and_refresh_without_calling_upstream(self):
        self.now = datetime(2026, 9, 11, 6, 59, 50, tzinfo=timezone.utc)
        other = key_for("", uuid4().hex)
        requests = []

        def fetch(keys):
            requests.append(keys)
            self.now += timedelta(seconds=3)
            return {key: read_keyword([SAMPLE], TERM) for key in keys}

        self.cache.lookup_many([self.key, other], KeywordEvidence, fetch)
        refresh = self.now.isoformat()
        self.cache.lookup_many([self.key, other], KeywordEvidence, fetch)
        self.cache.lookup(key_for("", uuid4().hex), KeywordEvidence, self.fetch)
        self.cache.lookup(key_for("", uuid4().hex), KeywordEvidence, self.fetch)
        with patch("xiyou_cache.cache_from_env", return_value=self.cache), TestClient(app) as client:
            response = client.get("/api/v1/sync/status")
            data = response.json()["xiyou"]
            self.assertEqual(data["business_date"], "2026-09-10")
            self.assertEqual((data["total_queries"], data["live_calls"], data["cache_hits"], data["quota_blocked"]),
                             (6, 2, 2, 1))
            self.assertEqual((data["cache_hit_rate_percent"], data["quota_used"], data["remaining_daily_quota"],
                              data["remaining_before_circuit"], data["usage_level"]), (33.33, 2, 0, 0, "circuit_open"))
            self.assertEqual(data["last_refresh_at"], refresh)
            self.now += timedelta(seconds=12)
            next_day = client.get("/api/v1/sync/status").json()["xiyou"]
        self.assertEqual((next_day["business_date"], next_day["quota_used"], next_day["total_queries"],
                          next_day["last_refresh_at"]), ("2026-09-11", 0, 0, refresh))
        self.assertIsNone(next_day["cache_hit_rate_percent"])
        self.assertEqual((self.calls, len(requests)), (1, 1))
