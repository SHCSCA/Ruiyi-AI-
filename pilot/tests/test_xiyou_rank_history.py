"""Check Xiyou day contracts, latest valid snapshots, and seven-day comparisons."""
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import xiyou_rank_history as ranks

START, END = date(2026, 11, 22), date(2026, 11, 29)
STAMP = datetime(2026, 12, 1, tzinfo=timezone.utc)
ASIN = "B0CHILD001"
TERM = "fixture faucet"


def place(position, rank, page_rank=None):
    return {"displayPosition": position, "pageRank": page_rank, "totalRank": rank}


def payload():
    return {"status": 200, "cost_credits": 2, "data": {"trends": [
        {"date": str(END), "displayPositions": [
            place("or", 14, 14), place("sp", 51, 11), place("sbv", 40, 20), place("sor", 1, 1)]},
        {"date": str(START), "displayPositions": [place("or", 32), place("sp", 38)]},
        {"date": str(END - timedelta(days=1)), "displayPositions": [place("or", 8), place("sp", 0)]},
    ]}}


def daily_payload(words):
    def row(word, *ranks_for_word):
        return {"country": "US", "searchTerm": word, "ranks": list(ranks_for_word)}
    def daily(position, rank, page_rank, day=END):
        return {"position": position, "totalRank": rank, "pageRank": page_rank,
                "rankTime": f"{day}T10:20:00-08:00"}
    return {"status": 200, "cost_credits": 1, "data": {"total": 3,
        "queryPeriod": {"startDate": str(END), "endDate": str(END), "granularity": "daily"},
        "list": [row(words[0].upper(), daily("OR", 18, 8), daily("SP", 35, 15), daily("SB", 32, 12),
                     daily("OR", 1, 1, START)),
                 row(words[0] + " extra", daily("OR", 3, 3)),
                 row(words[1], daily("SP", 3, 3, START))]}}


class RankHistoryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "private-ranks.sqlite3"

    def test_provider_data_to_distinct_seven_day_results(self):
        raw = payload()
        rows, covered = ranks.parse_trends([raw, raw], START, END)
        self.assertEqual((covered, len(rows)), (3, 5))
        self.assertEqual(rows[(END, "advertising")], (40, "sbv", 20))
        self.assertEqual(ranks.write_snapshots(self.path, ASIN, TERM, rows, STAMP), 5)
        data = ranks.report(self.path, ASIN, TERM, END)
        self.assertEqual(data["organic"]["rank_delta_7d"], 18)
        self.assertEqual(data["advertising"]["rank_delta_7d"], -2)
        self.assertEqual(data["advertising"]["missing_dates"], [])
        self.assertIsNone(ranks.report(self.path, ASIN, TERM.lower() + "s", END)["organic"]["rank"])
        if ranks.os.name != "nt":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_latest_observation_wins_and_missing_exact_date_does_not_substitute(self):
        rows, _ = ranks.parse_trends([payload()], START, END)
        ranks.write_snapshots(self.path, ASIN, TERM, rows, STAMP)
        self.assertEqual(ranks.write_snapshots(self.path, ASIN, TERM, rows, STAMP), 0)
        correction = {(END, "organic"): (20, "or", 20)}
        self.assertEqual(ranks.write_snapshots(self.path, ASIN, TERM, correction, STAMP - timedelta(seconds=1)), 0)
        self.assertEqual(ranks.write_snapshots(self.path, ASIN, TERM, correction, STAMP + timedelta(seconds=1)), 1)
        self.assertEqual(ranks.report(self.path, ASIN, TERM, END)["organic"]["rank_delta_7d"], 12)
        earlier = ranks.report(self.path, ASIN, TERM, END - timedelta(days=1))
        self.assertEqual(earlier["organic"]["rank"], 8)
        self.assertIsNone(earlier["organic"]["rank_delta_7d"])
        self.assertEqual(earlier["organic"]["missing_dates"], ["2026-11-21"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM rank_snapshots").fetchone()[0], 5)

    def test_invalid_contract_does_not_invent_a_rank(self):
        with self.assertRaisesRegex(ranks.CheckError, "inconsistent"):
            ranks.parse_trends([payload(), {"status": 200}], START, END)
        raw = payload()
        raw["data"]["trends"].append(raw["data"]["trends"][0])
        with self.assertRaisesRegex(ranks.CheckError, "duplicate_or_out_of_scope"):
            ranks.parse_trends([raw], START, END)
        with self.assertRaisesRegex(ranks.CheckError, "invalid_absolute_rank"):
            ranks.candidate_rank(place("or", True))

    def test_daily_batch_uses_one_page_and_extracts_only_exact_day_and_terms(self):
        words = [TERM, "brushed faucet", "matte black faucet"]
        provider = daily_payload(words)
        params = {"country":"US", "asin":ASIN, "start_date":str(END), "end_date":str(END),
                  "filters":[{"field":"searchTerm", "type":"or", "filter":words}], "page":1, "page_size":20}
        schema = {"required": ["country", "asin", "start_date", "end_date"],
                  "properties": {key: {"type": kind} for key, kind in
                                 zip(params, ("string", "string", "string", "string", "array", "integer", "integer"))}}
        reply = {"structuredContent": provider, "content": [{"type": "text", "text": json.dumps(provider)}]}
        with (patch.object(ranks, "HTTPSClient"), patch.object(ranks, "catalog", return_value={ranks.XIYOU_DAILY_RANK: schema}),
              patch.object(ranks, "call_wrapper", return_value=reply) as call):
            result = ranks.fetch_daily_ranks("fixture-token", ASIN, words, END)
        call.assert_called_once()
        self.assertEqual(call.call_args.args[1:3], (ranks.XIYOU_DAILY_RANK, params))
        self.assertEqual([r["rank"] for r in result[TERM]["rows"]], [18, 32])
        self.assertEqual(result[words[1]]["rows"], [])
        self.assertEqual(result[words[2]]["rows"], [])
        self.assertEqual(set(result), set(words))
        with self.assertRaisesRegex(ranks.CheckError, "source_rejected"):
            ranks.parse_daily_ranks([{**provider, "cost_credits": 2}], words, END, STAMP.isoformat())
        with self.assertRaisesRegex(ranks.CheckError, "scope"):
            ranks.parse_daily_ranks([provider], words, START, STAMP.isoformat())

    def test_normal_entry_calls_only_the_trend_tool_and_can_read_without_token(self):
        names = ("country", "asin", "keyword", "start_date", "end_date")
        schema = {ranks.TOOL: {"required": list(names), "properties": dict.fromkeys(names, {"type": "string"})}}
        reply = {"structuredContent": payload(), "content": [{"type": "text", "text": json.dumps(payload())}]}
        args = ["--database", str(self.path), "--asin", ASIN, "--keyword", TERM, "--end-date", str(END)]
        class SimulatedCache:
            def lookup(self, key, model, fetch):
                self.key = key
                return {"status": "OK", "source": "live", "data": model.model_validate(fetch()).model_dump()}

        simulated_cache = SimulatedCache()
        with (patch.dict(ranks.os.environ, {"XYDC_MCP_TOKEN": "fixture-token"}, clear=True),
              patch("xiyou_cache.cache_from_env", return_value=simulated_cache),
              patch.object(ranks, "HTTPSClient"), patch.object(ranks, "catalog", return_value=schema),
              patch.object(ranks, "call_wrapper", return_value=reply) as call, redirect_stdout(io.StringIO()) as out):
            self.assertEqual(ranks.main(["capture", *args]), 0)
        self.assertEqual(call.call_args.args[1:3], (ranks.TOOL, {
            "country": "US", "asin": ASIN, "keyword": TERM, "start_date": str(START), "end_date": str(END)}))
        self.assertEqual(json.loads(out.getvalue())["valid_snapshots"], 5)
        self.assertTrue(simulated_cache.key.endswith(":2026-11-29"))
        with (patch.dict(ranks.os.environ, {}, clear=True), patch.object(ranks, "HTTPSClient") as client,
              redirect_stdout(io.StringIO()) as out):
            self.assertEqual(ranks.main(["show", *args]), 0)
        self.assertEqual(json.loads(out.getvalue())["trends"]["organic"]["rank_delta_7d"], 18)
        client.assert_not_called()
