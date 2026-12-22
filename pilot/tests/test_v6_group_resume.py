"""Bounded deferred group-days, using only the synthetic PG ledger and fake transport."""
from contextlib import redirect_stdout
from functools import partial
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import patch

import test_v6_group_job as fixture
from test_v6_group_archive import packet
import v6_group_job as job
from v6_metrics import InvalidEvidence


FAILURE = "mcp_connection_failed"


class ResumeGroups(TestCase):
    def setUp(self):
        self.f = fixture.GroupJob()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.reader.side_effect = object
        self.f.capture.side_effect = self.collect
        self.failures = {}
        self.calls = []
        self.reused = set()

    def collect(self, db, release, day, cid, gid, child, *, reader, pause):
        self.assertTrue(db.active)
        self.assertEqual((release, day, cid, child), (fixture.RID, fixture.DAY, fixture.CID, fixture.CHILD))
        self.calls.append((gid, reader))
        if self.failures.get(gid):
            raise InvalidEvidence(self.failures[gid].pop(0))
        # The next real plan() must discover an actual replayable receipt.
        raw, _ = packet(day, ad_group_id=gid)
        query = job.archive.words.parameters(fixture.PROFILE, day, 1, cid, gid)
        pages, _ = job.archive.words.replay(fixture.SCOPE, day, [(fixture.NOW, query, raw)], cid, gid)
        with db.transaction():
            ids = job.archive.persist(db, self.f.ctx, job.archive.WORDS, (day, cid, gid), pages)
        return dict(day=str(day), campaign=cid, group=gid, created=gid not in self.reused,
                    term_rows=1, proof=ids)

    def cli(self, expected, mode="--missing-groups"):
        stream = StringIO()
        # Run the real entry, queue, gates, retry loop and logger, replacing only sleep.
        with patch.object(job, "run", partial(job.run, pause=self.f.pause)), redirect_stdout(stream):
            code = job.main([mode, str(fixture.RID)])
        self.assertEqual(code, expected, stream.getvalue())
        self.assertFalse(self.f.db.active)
        self.assertEqual(self.f.connection.call_args.args, ("check",))
        for secret in (fixture.PROFILE, fixture.CHILD, "hardware faucet", "fixture-record"):
            self.assertNotIn(secret, stream.getvalue())
        self.events = [json.loads(s) for s in stream.getvalue().splitlines()]
        return self.events[-1]

    def test_cli_partial_outage_restarts_reader_and_replans_only_the_missing_group(self):
        self.f.seed(groups=("11", "12", "13", "14"))
        self.failures = {"11":[FAILURE]*3, "13":["empty_group_words"]}
        status = self.cli(3)
        self.assertEqual(status, dict(status="incomplete", reason=FAILURE, stop_reason="end_of_pass",
            attempted=4, processed=3, created=2, reused=0, held=1, reasons={"empty_group_words":1},
            remaining=1, deferred=1, unattempted=0, consecutive=0, term_rows=2))
        self.assertEqual([g for g, _ in self.calls], ["11","11","11","12","13","14"])
        self.assertEqual(len({id(r) for _, r in self.calls[:4]}), 4)
        self.assertIs(self.calls[3][1], self.calls[5][1])
        self.assertEqual(self.f.quiet.call_count, 6)
        self.assertEqual([c.args[0] for c in self.f.pause.call_args_list], [45,180,2,2,2])
        self.assertEqual([(k[2], v) for k,v in self.f.db.holds.items()], [("13","empty_group_words")])
        postponed, = [r for r in self.events if r["status"]=="deferred"]
        self.assertEqual((postponed["processed"],postponed["remaining"],postponed["created"]), (0,4,0))
        self.calls.clear()
        plan = self.cli(0, "--plan")
        self.assertEqual((plan["pending"],plan["already"]), (1,{"saved":2,"empty_group_words":1}))
        self.assertFalse(self.calls)
        resumed = self.cli(0)
        self.assertEqual((resumed["status"],resumed["created"],resumed["remaining"]), ("pass_finished",1,0))
        self.assertEqual([g for g, _ in self.calls], ["11"])
        self.calls.clear()
        self.assertEqual(self.cli(0)["status"], "no_candidates")
        self.assertFalse(self.calls)

    def test_consecutive_exhaustion_stops_before_third_group(self):
        self.f.seed(groups=("11","12","13","14"))
        self.failures = {g:[FAILURE]*3 for g in ("11","12")}
        status = self.cli(3)
        self.assertEqual(status["stop_reason"], "consecutive_failures")
        self.assertEqual((status["attempted"],status["processed"],status["created"],status["held"],
                          status["deferred"],status["unattempted"],status["remaining"]), (2,0,0,0,2,2,4))
        self.assertEqual([g for g,_ in self.calls], ["11"]*3+["12"]*3)
        self.assertEqual([c.args[0] for c in self.f.pause.call_args_list], [45,180,2,45,180])
        self.assertFalse(self.f.db.holds)
        self.assertEqual(self.cli(0,"--plan")["pending"],4)

    def test_reused_receipt_is_not_a_successful_network_probe(self):
        self.f.seed(groups=("11","12","13","14"))
        self.failures = {g:[FAILURE]*3 for g in ("11","13")}
        self.reused.add("12")
        status = self.cli(3)
        self.assertEqual((status["stop_reason"],status["consecutive"]), ("consecutive_failures",2))
        self.assertEqual((status["reused"],status["created"],status["remaining"]), (1,0,3))
        self.assertEqual(self.cli(0,"--plan")["pending"],3)

    def test_total_limit_with_successful_intervening_groups(self):
        self.f.seed(groups=tuple(map(str, range(11,19))))
        self.failures = {g:[FAILURE]*3 for g in ("11","13","15","17")}
        status = self.cli(3)
        self.assertEqual((status["stop_reason"],status["consecutive"]), ("failure_limit",1))
        self.assertEqual((status["created"],status["deferred"],status["unattempted"],status["remaining"]),
                         (3,4,1,5))
        self.assertNotIn("18",[g for g,_ in self.calls])
        self.assertEqual(self.cli(0,"--plan")["pending"],5)

    def test_capacity_or_priority_failure_after_deferral_stops_without_another_request(self):
        self.f.seed(groups=("11","12"))
        for code in ("history_near_capacity","history_disk_reserve","business_day_changed",
                     "focus_sp_service_not_ready"):
            self.calls.clear()
            self.failures = {"11":[FAILURE]*3}
            self.f.quiet.side_effect = [None]*3+[InvalidEvidence(code)]
            self.assertEqual(self.cli(3), {"status":"stopped","reason":code})
            self.assertEqual([g for g,_ in self.calls], ["11"]*3)
            self.assertFalse(self.f.db.holds)

    def test_non_transport_failures_never_defer_or_move_past_the_failed_group(self):
        self.f.seed(groups=("11","12"))
        for sequence in (["mcp_http_rejected"], ["mcp_query_rejected"], ["group_control_changed"],
                         ["mcp_tool_unavailable"]*3, ["mcp_tool_unavailable",FAILURE,FAILURE]):
            self.calls.clear()
            self.failures = {"11":list(sequence)}
            self.assertEqual(self.cli(3), {"status":"stopped","reason":sequence[-1]})
            self.assertEqual([g for g,_ in self.calls], ["11"]*len(sequence))
            self.assertNotIn("deferred", [m["status"] for m in self.events])
            self.assertFalse(self.f.db.holds)

    def test_recovered_connection_and_strict_default_keep_their_original_meaning(self):
        self.f.seed(groups=("11","12"))
        self.failures = {"11":[FAILURE]*3}
        with self.assertRaisesRegex(InvalidEvidence, FAILURE):
            self.f.run_pass()
        self.assertEqual([g for g,_ in self.calls], ["11"]*3)
        self.failures = {"11":[FAILURE]*2}
        status = self.cli(0)
        self.assertEqual((status["created"],status["deferred"],status["remaining"]), (2,0,0))
