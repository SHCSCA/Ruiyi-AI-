"""Synthetic eight-page SP receipt with six repeated-hour observations. No external I/O."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
from unittest import TestCase
from unittest.mock import MagicMock, patch

import v6_ad_facts as facts
from v6_ad_routes import Batch
from v6_metrics import InvalidEvidence, PT
import v6_operation_fragments as fragments
from v6_store import canonical, digest, scope_of


FIRST, LAST = date(2026, 10, 26), date(2026, 11, 1)
STAMP = datetime(2026, 12, 20, tzinfo=timezone.utc)
STORE, SID, PROFILE = "GOTONOVO-US", 42, "79001"
BID, PROOF = digest("campaign archive"), digest("both runs")
CTX = dict(store_id=STORE, sid=SID, published=STAMP)
FILTERS = dict(operate_type="campaigns", sid=str(SID), sponsored_type="sp", log_source="all")
SCOPE = dict(scope_of(facts.LOG, FILTERS), profile_id=PROFILE)
SCOPE_ID = digest(canonical(SCOPE))
BASE = dict(batch_id=BID, scope_id=SCOPE_ID, store_id=STORE, sid=SID, ad_type="SP")
REF = Batch(LAST, facts.LOG, "campaigns", state="captured", batch_id=BID, scope_id=SCOPE_ID,
            received_at=STAMP, first_received_at=STAMP, source="response", rows=7719)


def operation(i):
    stamp = str(FIRST + timedelta(days=i % 6)) + " 12:07:11"
    if i >= 7713:
        stamp = "2026-11-01 01:37:10"
    elif i >= 7711:
        stamp = "2026-11-01T01:37:10" + ("-07:00" if i == 7711 else "-08:00")
    return dict(campaign_id=10000+i, object_id=10000+i, ad_group_id=None, ad_group_name=None,
                profile_id=int(PROFILE), sponsored_type="sp", operate_type="campaigns",
                operate_time=stamp, function_name="TimingTactics", change_type="update",
                operate_before=[dict(code="BUDGET_AMOUNT", value="12.50")],
                operate_after=[dict(code="BUDGET_AMOUNT", value="9.35")])


def pointer(i):
    row = operation(i)
    return (8, i-6999, LAST, str(row["campaign_id"]), datetime.fromisoformat(row["operate_time"]),
            digest(canonical(row)), PROOF, True)


def mock_db(index, *, installed=True):
    db = MagicMock()

    def lookup(sql, args=()):
        cursor = MagicMock()
        if "to_regclass('v6.sp_log_wall_clock')" in sql:
            cursor.fetchone.return_value = (installed,)
        elif "FROM v6.sp_log_wall_clock" in sql:
            assert installed and args == (BID,)
            cursor.fetchall.return_value = index
        else:
            raise AssertionError("unexpected query")
        return cursor
    db.execute.side_effect = lookup
    return db


class DayOnlyProjection(TestCase):
    def setUp(self):
        self.index = [pointer(i) for i in range(7713, 7719)]
        self.db = mock_db(self.index)

    def project(self, rows, *, first=FIRST, last=LAST, db=None):
        stats = dict(source_rows=0, actions=Counter(), notes=Counter())
        cursor = [(8, i+714, canonical(row), STAMP) for i, row in enumerate(rows)]
        result = list(facts._facts(cursor, BID, facts.LOG, FILTERS, BASE, first, last, stats, db=db))
        return result, stats

    def test_index_only_accepts_six_unique_coordinates_with_one_proof(self):
        self.assertEqual(facts.clock_rows(self.db, BID), {(r[0], r[1]): r[2:6] for r in self.index})
        for pos, value in ((0, 0), (1, 720), (2, FIRST), (3, "0"), (4, STAMP), (5, "bad"),
                           (6, digest("second proof")), (7, False)):
            last = list(self.index[-1])
            last[pos] = value
            with self.subTest(pos=pos), self.assertRaisesRegex(facts.Conflict, "invalid_wall_clock_index"):
                facts.clock_rows(mock_db([*self.index[:-1], last]), BID)
        for index in (self.index[:-1], [*self.index[:-1], self.index[0]]):
            with self.assertRaisesRegex(facts.Conflict, "invalid_wall_clock_index"):
                facts.clock_rows(mock_db(index), BID)

    def test_no_install_or_approval_never_guesses_the_offset(self):
        old = mock_db([], installed=False)
        for db in (None, old, mock_db([])):
            with self.assertRaisesRegex(facts.Conflict, "ambiguous_pacific_time"):
                self.project([operation(7713)], db=db)
        self.assertEqual(old.execute.call_count, 1)
        values, stats = self.project([operation(7711), operation(7712)], first=LAST, db=self.db)
        self.assertEqual(stats["wall_clock_rows"], 0)
        self.assertEqual([v["fact"]["occurred_at"][-6:] for v in values], ["-07:00", "-08:00"])
        self.assertFalse(facts._clock_index(self.db, BID, facts.PRODUCT, FILTERS, FIRST, LAST))
        self.assertFalse(facts._clock_index(self.db, BID, facts.LOG,
                                           dict(FILTERS, operate_type="adGroups"), FIRST, LAST))
        self.db.execute.assert_not_called()

    def test_an_unmatched_coordinate_or_changed_receipt_blocks_the_batch(self):
        rows = [operation(i) for i in range(7713, 7719)]
        with self.assertRaisesRegex(facts.Conflict, "unmatched_wall_clock_index"):
            self.project(rows[:-1], db=self.db)
        with self.assertRaisesRegex(facts.Conflict, "invalid_wall_clock_link"):
            self.project([dict(rows[0], object_name="changed"), *rows[1:]], db=self.db)
        for change in (dict(operate_time="2026-11-01T01:37:10-07:00"),
                       dict(operate_time="2026-11-01 01:37:11"), dict(report_date=str(FIRST)),
                       dict(operate_time="2026-03-08 02:30:00"), dict(operate_type="adGroups"),
                       dict(sponsored_type="sd"), dict(object_id=7), dict(ad_group_id=99),
                       dict(ad_group_name="other"), dict(sid=99), dict(currency_code="CAD"),
                       dict(profileId=1), dict(function_name=""), dict(operate_before=None)):
            row = dict(rows[0], **change)
            record = list(self.index[0])
            record[5] = digest(canonical(row))
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                self.project([row, *rows[1:]], db=mock_db([record, *self.index[1:]]))

    def test_complete_receipt_has_7719_source_rows_and_7713_timed_operations(self):
        cursor = [(i//1000+1, i%1000+1, canonical(operation(i)), STAMP) for i in range(7719)]
        lookup = self.db.execute.side_effect
        def execute(sql, args=()):
            answer = MagicMock()
            if "SELECT pg_advisory_xact_lock" in sql or "SELECT v6.ensure_month" in sql:
                return answer
            if "FROM v6.sys_batch WHERE" in sql:
                answer.fetchone.return_value = ("captured", facts.LOG, SCOPE_ID, canonical(SCOPE),
                                                STORE, SID, FIRST, LAST, 7719, 7719, 8, "USD")
            elif "FROM v6.dim_stores" in sql:
                answer.fetchone.return_value = (SID, "USD", PT.key)
            elif "SELECT p.page_no,p.row_count" in sql:
                answer.fetchall.return_value = [(i, *([1000 if i<8 else 719]*3)) for i in range(1,9)]
            elif "SELECT count(*) FROM v6.dwd_ad_operation_timeline" in sql:
                answer.fetchone.return_value = (0,)
            else:
                return lookup(sql, args)
            return answer
        self.db.execute.side_effect = execute
        self.db.cursor.return_value.__enter__.return_value.__iter__.return_value = cursor
        with patch.object(facts, "_chunk") as chunks:
            result = facts.project(self.db, BID)
        self.assertEqual(result["status"], "projected", result)
        self.assertEqual((result["source_rows"], result["wall_clock_rows"], result["projected_rows"]),
                         (7719, 6, 7713))
        timed = [x for call in chunks.call_args_list for x in call.args[3]]
        self.assertEqual({(x["page_no"], x["row_no"]) for x in timed},
                         {(p, n) for p, n, _, _ in cursor[:-6]})
        self.assertEqual(result["actions"], {"DAYPART_BUDGET": 7713})

    def test_wire_readback_keeps_local_day_and_raw_rows_even_for_a_one_day_slice(self):
        records = []
        for offset in range(0, 7719, 1000):
            query = dict(FILTERS, start_date=str(FIRST), end_date=str(LAST), length=1000, offset=offset)
            rows = [operation(i) for i in range(offset, min(offset+1000, 7719))]
            raw = canonical(dict(code=0, total=7719, data=rows)).encode()
            blob = gzip.compress(raw)
            records.append((FIRST, LAST, 8, SCOPE, "response", 1+offset//1000, query,
                            digest(canonical(query)), STAMP, len(rows), 7719, digest(raw), blob,
                            hashlib.sha256(blob).digest()))
        lookup = self.db.execute.side_effect
        def execute(sql, args=()):
            if sql == fragments._PAGES:
                cursor = MagicMock()
                cursor.fetchall.return_value = records
                return cursor
            return lookup(sql, args)
        self.db.execute.side_effect = execute
        with patch.object(fragments, "verify_page_rows") as check:
            items = list(fragments._read_batch(self.db, CTX, REF, {LAST: LAST}, PROFILE))
        self.assertEqual(check.call_count, 8)
        self.assertEqual(items, [(LAST, 8, i-6999, operation(i)) for i in range(7711, 7719)])
        self.assertEqual([row["operate_time"] for _, _, _, row in items[2:]], ["2026-11-01 01:37:10"]*6)
