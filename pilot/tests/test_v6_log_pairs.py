"""Static SQL checks and opt-in, read-only PostgreSQL VALUES fixtures."""
from datetime import datetime, timedelta, timezone
import os
import re
import unittest

from v6_log_pairs import pair_ctes
from v6_metrics import PT


KEY = ("level", "object_type", "object_id", "object_name", "source_change", "action_type",
       "context_note", "field_changed", "before_value", "after_value", "negative_match_type")
FIELDS = ("day", "event_id", "batch_id", "occurred_at", "function_name", *KEY, "possible_duplicate")
TYPES = {"day": "date", "occurred_at": "timestamptz", "possible_duplicate": "boolean"}
BASE = datetime(2026, 12, 4, 19, tzinfo=timezone.utc)


def event(n, source, seconds=0, *, start=BASE, **attributes):
    at = start + timedelta(seconds=seconds)
    batch = "fixture-" + str(n % 2)
    return dict(day=at.astimezone(PT).date(), event_id=f"{batch}:1:{n}:1", batch_id=batch,
                occurred_at=at, function_name=source, level="group", object_type="KEYWORD",
                object_id="10", object_name="Example", source_change="update",
                action_type="BID_CHANGE", context_note="changed", field_changed="BID_AMOUNT",
                before_value="1.00", after_value="2.00", negative_match_type=None,
                possible_duplicate=n % 2 == 0) | attributes


class SqlContract(unittest.TestCase):
    def test_fixed_read_only_fragment_preserves_original_and_does_not_page(self):
        sql = pair_ctes()
        self.assertEqual(sql, pair_ctes())
        self.assertTrue(sql.startswith(","))
        syntax = re.sub(r"'(?:''|[^'])*'", "''", sql.lower())
        self.assertNotRegex(syntax, r"\b(insert|delete|update|alter|drop|truncate|copy|limit|offset)\b|[;%]")
        self.assertIn("result AS (", sql)
        self.assertIn("SELECT o.*,", sql)
        self.assertIn("FROM original o LEFT JOIN", sql)
        self.assertIn("AS cross_source_candidate", sql)
        for field in ("event_id", "batch_id", "function_name", "seconds", "occurred_at"):
            self.assertIn(f"'{field}'", sql)
        self.assertIn("AT TIME ZONE 'America/Los_Angeles'", sql)

    def test_full_partition_separates_null_empty_case_and_exact_text(self):
        sql = pair_ctes()
        self.assertIn("PARTITION BY day", sql)
        fields = sql.split("PARTITION BY day", 1)[1].split("ORDER BY occurred_at", 1)[0]
        for name in KEY:
            alias = name.replace("_value", "_key")
            if name != alias and alias in fields:
                self.assertIn(f"{name} AS {alias}", sql)
            else:
                alias = name
            self.assertIn(f'{alias} COLLATE "C"', fields)
        self.assertNotIn("trim_scale(", sql)
        for source in ("WebPage", "CopyCampaign", "history"):
            self.assertIn(f"'{source}'", sql)
        self.assertNotIn("TimingTactics", sql)

    def test_reciprocal_keys_and_bounded_window_no_temporal_self_join(self):
        sql = " ".join(pair_ctes().split())
        self.assertIn("RANGE BETWEEN INTERVAL '2 seconds' PRECEDING AND INTERVAL '2 seconds' FOLLOWING", sql)
        self.assertIn("pair_neighbors AS MATERIALIZED", sql)
        for side in ("is_history", "NOT is_history"):
            self.assertIn(f"count(*) FILTER (WHERE {side}) OVER band = 1", sql)
            self.assertIn(f"sum(seq) FILTER (WHERE {side}) OVER band", sql)
        self.assertIn("ON a.peer = b.seq AND b.peer = a.seq", sql)


@unittest.skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"), "requires explicit isolated PG test DSN")
class ReadOnlyPairs(unittest.TestCase):
    def setUp(self):
        from psycopg.conninfo import conninfo_to_dict
        from v6_store import connect
        dsn = os.environ["RUIYI_V6_INTEGRATION_DSN"]
        name = conninfo_to_dict(dsn).get("dbname", "")
        if not re.fullmatch(r"test_[a-z0-9_]+|[a-z][a-z0-9_]*_test", name):
            self.fail("explicit isolated test database required")
        self.db = self.enterContext(connect(dsn))
        if self.db.info.dbname != name:
            self.fail("unexpected database")
        self.enterContext(self.db.transaction(force_rollback=True))
        self.db.execute("SET TRANSACTION READ ONLY")

    def query(self, rows, *, first_only=False, compare_format=False):
        placeholders = "(" + ",".join("%s::" + TYPES.get(k, "text") for k in FIELDS) + ")"
        sql = ("WITH original(" + ",".join(FIELDS) + ") AS (VALUES " +
               ",".join([placeholders]*len(rows)) + ")" + pair_ctes(compare_format=compare_format) +
               ' SELECT * FROM result ORDER BY event_id COLLATE "C"' + (" LIMIT 1" if first_only else ""))
        result = self.db.execute(sql, [r[k] for r in rows for k in FIELDS]).fetchall()
        expected = sorted(rows, key=lambda r: r["event_id"])
        if first_only:
            expected = expected[:1]
        self.assertEqual([r[:-1] for r in result], [tuple(row[k] for k in FIELDS) for row in expected])
        return {r[1]: r[-1] for r in result}

    def check_pair(self, a, b, seconds):
        for rows in ([a, b], [b, a]):
            result = self.query(rows)
            for here, peer in ((a, b), (b, a)):
                item = result[here["event_id"]]
                expected = {k: peer[k] for k in ("event_id", "batch_id", "function_name")}
                self.assertIsNotNone(item)
                self.assertEqual({k:item[k] for k in expected}, expected)
                instant = datetime.fromisoformat(item["occurred_at"])
                self.assertEqual(instant.isoformat(), peer["occurred_at"].astimezone(PT).isoformat())
                self.assertEqual(item["seconds"], seconds)
                self.assertIs(type(item["seconds"]), int)

    def test_both_sources_inclusive_boundaries_and_opposite_pagination(self):
        for origin in ("WebPage", "CopyCampaign"):
            for delta in (-2, -1, 0, 1, 2):
                with self.subTest(origin=origin, delta=delta):
                    self.check_pair(event(1, origin), event(2, "history", delta), abs(delta))
        rows = [event(1, "WebPage"), event(2, "history", 1)]
        first = self.query(rows, first_only=True)
        self.assertEqual(next(iter(first.values()))["event_id"], rows[0]["event_id"])

    def test_neither_same_side_nor_outside_window_nor_ambiguous_pairs(self):
        for left, right, delta in (("history","history",0), ("WebPage","WebPage",0),
                                   ("WebPage","CopyCampaign",1), ("TimingTactics","history",1),
                                   ("history","WebPage",3), ("history","CopyCampaign",1.5)):
            with self.subTest(left=left, right=right, delta=delta):
                self.assertFalse(any(self.query([event(1,left), event(2,right,delta)]).values()))
        for sources in (("history","WebPage","CopyCampaign"), ("WebPage","history","history")):
            for times in ((0,-2,2), (0,0,0), (0,1,1.5)):
                rows = [event(i,s,t) for i,(s,t) in enumerate(zip(sources,times),1)]
                for order in (rows, rows[::-1]):
                    self.assertFalse(any(self.query(order).values()))

    def test_exact_text_nulls_and_same_object_without_negative_text(self):
        base = event(1, "WebPage")
        for key in KEY:
            value = {"before_value":"1.0", "object_name":"example", "negative_match_type":""}.get(key, "other")
            with self.subTest(field=key):
                self.assertFalse(any(self.query([base,event(2,"history",1,**{key:value})]).values()))
        attrs = dict(object_type="NEGATIVE_KEYWORD", source_change="create", context_note="create",
                     field_changed=None, before_value=None, after_value=None, action_type="NEGATIVE_ADD",
                     object_name=None)
        self.check_pair(event(1,"WebPage",**attrs),event(2,"history",2,**attrs),2)
        for key in ("object_id", "object_name"):
            changed = attrs | {key: ""}
            rows = [event(1,"WebPage",**attrs),event(2,"history",2,**changed)]
            self.assertFalse(any(self.query(rows).values()))
        for old, new in (("ENABLED","enabled"), ("1.0","1.00"), (None,""), (None,"1.00")):
            attrs = (dict(field_changed="STATUS",action_type="STATE_TOGGLE",after_value="PAUSED")
                     if old=="ENABLED" else {})
            rows = [event(1,"WebPage",before_value=old,**attrs), event(2,"history",before_value=new,**attrs)]
            self.assertFalse(any(self.query(rows).values()))

    def test_midnight_and_dst_compare_instants_not_wall_clocks(self):
        midnight = datetime(2026,12,5,7,59,59,tzinfo=timezone.utc)
        rows = [event(1,"WebPage",start=midnight),event(2,"history",1,start=midnight)]
        self.assertFalse(any(self.query(rows).values()))
        for start in (datetime(2026,3,8,9,59,59,tzinfo=timezone.utc),
                      datetime(2026,11,1,8,59,59,tzinfo=timezone.utc)):
            self.check_pair(event(1,"WebPage",start=start), event(2,"history",1,start=start),1)
        repeated_hour = datetime(2026,11,1,8,30,tzinfo=timezone.utc)
        rows = [event(1,"WebPage",start=repeated_hour),event(2,"history",3600,start=repeated_hour)]
        self.assertFalse(any(self.query(rows).values()))

    def test_optional_display_comparison_never_rewrites_raw_values(self):
        for left, right, changes, basis in (
            ("1.0","1.00",{},"decimal_format"), ("","null",{},"missing_bid"),
            ("1.25","1.26",{},None), ("","0.00",{},None),
            ("PAUSED","paused",dict(action_type="STATE_TOGGLE",field_changed="STATUS"),"state_case"),
            ("PAUSED","paused",dict(action_type="OTHER",field_changed="NAME"),None),
        ):
            rows = [event(1,"WebPage",before_value=left,**changes),
                    event(2,"history",2,before_value=right,**changes)]
            self.assertFalse(any(self.query(rows).values()))
            results = self.query(rows,compare_format=True)
            if basis is None:
                self.assertFalse(any(results.values()))
            else:
                for row, other in zip(rows, reversed(rows)):
                    candidate = results[row["event_id"]]
                    self.assertEqual(candidate["basis"],basis)
                    self.assertEqual(candidate["before_value"],other["before_value"])

    def test_many_simultaneous_changes_preserve_rows_and_a_disjoint_unique_pair(self):
        rows = [event(i, "history" if i % 2 else "WebPage") for i in range(1,257)]
        rows.extend([event(257,"WebPage",5),event(258,"history",7)])
        result = self.query(rows)
        self.assertEqual(len(result), 258)
        self.assertEqual({k for k,v in result.items() if v}, {r["event_id"] for r in rows[-2:]})
