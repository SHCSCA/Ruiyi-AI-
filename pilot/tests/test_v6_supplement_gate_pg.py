"""Exercise the supplement gate in a disposable local PostgreSQL transaction only."""
import os
from pathlib import Path
from unittest import TestCase
from uuid import uuid4

from test_v6_focus_schema import _target
import v6_mcp_cooldown as gate
from v6_store import connect


PROOF = "a" * 64
RUN = "1" * 32
OTHER = "2" * 32
RESERVE = "SELECT lx_source.reserve_mcp_supplement(%s,%s,%s)"
SNAPSHOT = """INSERT INTO lx_source.mcp_timing_supplement
    (store_id,sid,profile_id,report_day,capture_id,release_id)
    VALUES ('GOTONOVO-US',11,'22',%s,%s,1000000001)"""


class SupplementGate(TestCase):
    def setUp(self):
        dsn = os.environ.get("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        name = _target(dsn)
        self.db = self.enterContext(connect(dsn))
        self.enterContext(self.db.transaction(force_rollback=True))
        self.assertEqual(self.db.execute(
            "SELECT current_database(),to_regnamespace('lx_source')").fetchone(), (name, None))
        if self.db.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone() != (True,):
            self.skipTest("requires isolated test cluster owner")
        self.role = "test_supplement_" + uuid4().hex
        self.db.execute("CREATE SCHEMA lx_source")
        self.db.execute(f"CREATE ROLE {self.role} NOLOGIN")
        self.db.execute(f"GRANT USAGE ON SCHEMA lx_source TO {self.role}")
        for filename in ("v6_mcp_cooldown.sql", "v6_mcp_supplement.sql"):
            script = Path(gate.__file__).with_name(filename).read_text("utf8")
            self.db.execute(script.replace("ruiyi_pc_app", self.role))
        self.today, = self.db.execute(
            "SELECT (clock_timestamp() AT TIME ZONE 'America/Los_Angeles')::date").fetchone()

    def app(self, sql, params=None):
        # Roll back a permission error to its savepoint, including SET LOCAL ROLE.
        with self.db.transaction():
            self.db.execute(f"SET LOCAL ROLE {self.role}")
            result = self.db.execute(sql, params)
            row = result.fetchone() if result.description else None
            self.db.execute("RESET ROLE")
            return row

    def reserve(self, step=1, proof=PROOF, nonce=RUN):
        return self.app(RESERVE, (proof, nonce, step))[0]

    def issue(self, proof=PROOF, *, day_offset=0, age_seconds=0):
        self.db.execute("""INSERT INTO lx_source.mcp_supplement_ticket
            (proof,report_day,release_id,approved_at)
            VALUES (%s,%s::date + %s::int,1000000001,clock_timestamp()-make_interval(secs=>%s))""",
            (proof, self.today, day_offset, age_seconds))

    def age_last_call(self, proof, seconds):
        # Move both clocks together as owner. No sleep or extra committed session.
        self.db.execute("""WITH previous AS (
            UPDATE lx_source.mcp_supplement_ticket SET
                approved_at=clock_timestamp()-make_interval(secs=>%s)-interval '1 minute',
                last_at=clock_timestamp()-make_interval(secs=>%s)
            WHERE proof=%s RETURNING last_at)
            UPDATE lx_source.mcp_rate_window SET last_request_at=previous.last_at FROM previous""",
            (seconds, seconds, proof))

    def state(self, proof=PROOF):
        return self.db.execute("""SELECT calls,claimed_by,last_at,last_request_at
            FROM lx_source.mcp_supplement_ticket CROSS JOIN lx_source.mcp_rate_window
            WHERE proof=%s""", (proof,)).fetchone()

    def test_unissued_expired_future_and_wrong_pacific_day_never_claim(self):
        for proof in (None, "", "not-a-ticket", PROOF):
            self.assertEqual(self.reserve(proof=proof), -1)
        for proof, day, age in (("b"*64, -1, 0), ("c"*64, 1, 0),
                                ("d"*64, 0, 601), ("e"*64, 0, -60)):
            self.issue(proof, day_offset=day, age_seconds=age)
            self.assertEqual(self.reserve(proof=proof), -1)
            self.assertEqual(self.state(proof), (0, None, None, None))
        self.issue()
        for nonce in (None, "", "x"*32, "0"*31):
            self.assertEqual(self.reserve(nonce=nonce), -1)
        for step in (None, 0, 2, 8):
            self.assertEqual(self.reserve(step), -1)
        self.assertEqual(self.state(), (0, None, None, None))
        self.assertEqual(self.reserve(), 0)

    def test_only_one_claimant_strict_sequence_spacing_and_seven_calls(self):
        self.issue()
        self.assertEqual(self.reserve(), 0)
        claimed = self.state()
        self.assertEqual(claimed[:2], (1, RUN))
        self.assertIsNotNone(claimed[2])
        self.assertEqual(claimed[2], claimed[3])
        self.assertEqual(self.reserve(nonce=OTHER), -1)
        self.assertEqual(self.reserve(2, nonce=OTHER), -1)
        self.assertEqual(self.reserve(1), -1)
        self.assertEqual(self.reserve(3), -1)
        self.assertTrue(0 < self.reserve(2) <= 15)
        self.assertEqual(self.state(), claimed)
        for step in range(2, 8):
            self.age_last_call(PROOF, 16)
            self.assertEqual(self.reserve(step, nonce=OTHER), -1)
            self.assertEqual(self.reserve(step), 0)
            self.assertEqual(self.state()[:2], (step, RUN))
        self.age_last_call(PROOF, 16)
        before = self.state()
        self.assertEqual(self.reserve(8), -1)
        self.assertEqual(self.state(), before)

    def test_six_hours_from_last_call_and_two_runs_in_rolling_day(self):
        second, third = "b"*64, "c"*64
        self.issue()
        self.assertEqual(self.reserve(), 0)
        self.age_last_call(PROOF, 16)
        self.assertEqual(self.reserve(2), 0)
        self.issue(second)
        self.age_last_call(PROOF, 6*3600-30)
        self.assertEqual(self.reserve(proof=second, nonce=OTHER), -1)
        self.age_last_call(PROOF, 6*3600+1)
        self.assertEqual(self.reserve(proof=second, nonce=OTHER), 0)
        self.issue(third)
        self.age_last_call(PROOF, 23*3600)
        self.age_last_call(second, 7*3600)
        self.assertEqual(self.reserve(proof=third), -1)
        self.assertEqual(self.state(third)[:3], (0, None, None))
        self.age_last_call(PROOF, 25*3600)
        self.age_last_call(second, 7*3600)
        self.assertEqual(self.reserve(proof=third), 0)

    def test_429_writer_still_works_and_expiry_does_not_rearm_old_tickets(self):
        pending, fresh = "b"*64, "c"*64
        self.issue()
        self.issue(pending, age_seconds=180)
        self.assertEqual(self.reserve(), 0)
        self.age_last_call(PROOF, 60)
        before = self.state()
        strikes, until, started, _ = self.app(gate._WRITE, (21600,))
        self.assertEqual((strikes, (until-started).total_seconds()), (1, 21600))
        self.assertEqual(self.db.execute("""SELECT limited_at,blocked_until,strikes
            FROM lx_source.mcp_rate_window""").fetchone(), (started, until, 1))
        self.assertEqual(self.reserve(2), -1)
        self.assertEqual(self.state(), before)
        # An expired window still invalidates a ticket signed before its end.
        self.db.execute("""UPDATE lx_source.mcp_rate_window
            SET limited_at=clock_timestamp()-interval '55 seconds',
                blocked_until=clock_timestamp()-interval '5 seconds'""")
        self.assertEqual(self.reserve(2), -1)
        self.assertEqual(self.state(), before)
        self.age_last_call(PROOF, 7*3600)
        self.assertEqual(self.reserve(proof=pending), -1)
        self.issue(fresh)
        self.assertEqual(self.reserve(proof=fresh), 0)

    def test_restricted_role_cannot_issue_tickets_rewrite_clocks_or_replace_snapshot(self):
        from psycopg.errors import InsufficientPrivilege
        self.issue()
        for sql in (
            "SELECT * FROM lx_source.mcp_supplement_ticket",
            """INSERT INTO lx_source.mcp_supplement_ticket(proof,report_day,release_id)
               VALUES (repeat('f',64),current_date,1000000001)""",
            "UPDATE lx_source.mcp_supplement_ticket SET calls=0",
            "DELETE FROM lx_source.mcp_supplement_ticket",
            "UPDATE lx_source.mcp_rate_window SET last_request_at=NULL",
            "UPDATE lx_source.mcp_timing_supplement SET release_id=1000000002",
            "DELETE FROM lx_source.mcp_timing_supplement",
            "TRUNCATE lx_source.mcp_timing_supplement",
            """INSERT INTO lx_source.mcp_timing_supplement
                (store_id,sid,profile_id,report_day,capture_id,release_id,verified_at)
                VALUES ('GOTONOVO-US',11,'22',current_date,repeat('a',64),1000000001,now())""",
        ):
            with self.subTest(sql=sql), self.assertRaises(InsufficientPrivilege):
                self.app(sql)
        self.app(SNAPSHOT, (self.today, "d"*64))
        self.assertEqual(self.app("SELECT capture_id FROM lx_source.mcp_timing_supplement"), ("d"*64,))
        self.assertEqual(self.reserve(), -1)
        self.assertEqual(self.state(), (0, None, None, None))
