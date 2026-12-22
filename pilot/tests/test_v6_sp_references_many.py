"""Batched OpenAPI #5/#7/#8 must preserve the existing, per-day evidence."""
from dataclasses import astuple, replace
from datetime import timedelta
from decimal import Decimal
import os
from unittest import TestCase
from unittest.mock import patch

import test_v6_sp_group_references as single
import v6_sp_group_references as refs
from test_v6_focus_schema import _target
from test_v6_native_terms import SHOP, SID, PROFILE, CID, GID, TODAY, PRIOR, NOW, CHILD
from v6_metrics import InvalidEvidence
from v6_release import days, manifest_hash
from v6_store import canonical, connect, digest


DAY = timedelta(days=1)
PAIR = (PRIOR, TODAY)


class ReferencesMany(TestCase):
    def setUp(self):
        self.source = single.References()
        self.addCleanup(self.source.doCleanups)
        self.source.setUp()
        self.add = self.source.add
        # The requested page is a strict subset of the pinned query.
        self.all_days = days(TODAY - 34*DAY, TODAY)
        batches = {d: digest(str(d)) for d in self.all_days}
        self.ctx = dict(self.source.ctx, first=self.all_days[0], batches=batches)
        self.ctx["manifest_sha256"] = manifest_hash("preview", SHOP, self.ctx["scope_id"], batches)
        self.q = replace(self.source.q, start=self.all_days[0])
        self.links = {(d, CID, GID): ([CHILD, single.OTHER], [CHILD]) for d in self.all_days}

    def execute(self, sql, args):
        if sql == refs._MANY_HEADERS:
            self.source.calls.append((sql, args))
            self.assertEqual(args[:3], (SHOP, SID, [single.PATHS[i] for i in (5, 7, 8)]))
            self.assertEqual(args[4:], (NOW, NOW))
            return [(day, *astuple(b)) for b, day in reversed(self.source.headers)
                    if day in args[3] and b.received_at <= NOW]
        if sql == refs._PAGES:
            day_by_id = {b.batch_id: d for b, d in self.source.headers}
            self.assertEqual(args[1], [str(day_by_id[k]) for k in args[2]])
        return self.source.execute(sql, args)

    def match(self, dates=PAIR, *, window=7, queries=3):
        q = replace(self.q, window=window)
        expected = {d: refs.read(self.source, self.ctx, q, d, self.links) for d in dates}
        self.source.calls.clear()
        actual = refs.read_many(self, self.ctx, q, dates, self.links)
        self.assertEqual(list(actual), list(dates))
        self.assertEqual(actual, expected)
        headers = refs._HEADERS if len(dates) == 1 else refs._MANY_HEADERS
        self.assertEqual([s for s, _ in self.source.calls], [headers, refs._PAGES, refs._ROWS][:queries])
        return actual

    def test_full_page_has_one_query_per_layer_and_no_cross_day_hashes(self):
        page = self.all_days[2:33]
        for d in self.all_days:
            self.add(5, day=d)
            self.add(7, [single.item(7, d), single.item(7, d, obj=237)], day=d)
            self.add(8, day=d)
        pins = set()
        for w in (1, 7, 14, 30):
            result = self.match(page, window=w)
            self.assertEqual(self.source.calls[0][1][3], page)
            self.assertEqual(len(self.source.calls[1][1][-1]), 31*3)
            self.assertNotIn("private", str(result))
            for sides, pin in result.values():
                pins.add(pin)
                self.assertEqual(sides["keyword"]["values"]["sales"], 2*Decimal(f"{w}.0001"))
        self.assertEqual(len(pins), 31*4)
        first = page[0]
        self.assertEqual(self.match([first], window=30)[first], result[first])
        short = replace(self.q, start=first, end=page[-1], window=30)
        self.assertNotEqual(refs.read_many(self, self.ctx, short, page, self.links)[first][1], result[first][1])
        self.assertEqual(self.match(page[1:], window=30)[page[1]], result[page[1]])

    def test_empty_unmatched_missing_and_intraday_are_distinct(self):
        self.match(queries=1)
        self.add(7, [])
        self.match(queries=2)
        self.add(8, [single.item(8, ad_group_id=99)])
        self.add(5, [single.item(5, TODAY, cost="0.00", sales_7d=None)], day=TODAY)
        self.add(7, [], day=TODAY)
        results = self.match()
        prior, today = results[PRIOR][0], results[TODAY][0]
        self.assertEqual([v["status"] for v in prior.values()], ["missing", "empty", "no_record"])
        self.assertEqual([v["status"] for v in today.values()], ["intraday", "intraday", "missing"])
        self.assertIsNone(today["keyword"]["values"])
        self.assertEqual(today["group"]["values"]["cost"], 0)
        self.assertIsNone(today["group"]["values"]["sales"])

    def test_latest_winner_and_invalid_evidence_are_isolated_to_their_own_slot(self):
        for ep in (5, 7, 8):
            self.add(ep, day=TODAY)
        self.add(5)
        self.add(5)
        self.add(7, at=NOW-timedelta(minutes=2))
        self.add(7, source="extracted")
        self.add(8, at=NOW-DAY)
        self.add(8, at=NOW+timedelta(seconds=1))
        result = self.match()
        self.assertEqual({s["status"] for s in result[PRIOR][0].values()}, {"unavailable"})
        self.assertEqual({s["status"] for s in result[TODAY][0].values()}, {"intraday"})
        self.assertEqual(len(self.source.calls[-1][1][0]), 3)
        self.assertEqual(self.match([TODAY])[TODAY], result[TODAY])

    def test_damage_to_any_page_or_row_is_not_hidden_by_a_sibling_day(self):
        k = self.add(7, [single.item(7), single.item(7, obj=345)], pages=2)
        req = self.source.pages[k][0][2]
        self.source.pages[k] = [(k, 1, req, 2, 1, NOW-timedelta(minutes=1), 1, 1, True),
                                (k, 2, dict(req, offset=1), 2, 1, NOW, 1, 1, True)]
        self.source.records[k][1] = (k, 2, 1, single.item(7, obj=345))
        self.add(7, day=TODAY)
        initial = self.match()
        self.assertEqual(initial[PRIOR][0]["keyword"]["rows"], 2)
        for record, change in ((self.source.pages[k][1][2], {"offset": 0}),
                               (self.source.records[k][1][-1], {"keyword_id": 234}),
                               (self.source.records[k][1][-1], {"report_date": str(TODAY)})):
            with self.subTest(change=change), patch.dict(record, change):
                broken = self.match()
                self.assertEqual(broken[PRIOR][0]["keyword"]["status"], "unavailable")
                self.assertNotEqual(initial[PRIOR][1], broken[PRIOR][1])
                self.assertEqual(broken[TODAY], initial[TODAY])

    def test_reject_invalid_page_and_authorization_before_any_lookup(self):
        for dates in ([], [PRIOR, PRIOR], [TODAY, PRIOR], [PRIOR-DAY, TODAY], [self.q.start-DAY],
                      [TODAY+DAY], [NOW], [PRIOR, None], self.all_days[:32]):
            with self.subTest(dates=dates), self.assertRaises(InvalidEvidence):
                refs.read_many(self, self.ctx, self.q, dates, self.links)
        for change in (dict(start=TODAY), dict(end=PRIOR), dict(window=2), dict(ad_type="SB"),
                       dict(release_id=self.ctx["release_id"]-1), dict(profile_id="1111")):
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                refs.read_many(self, self.ctx, replace(self.q, **change), PAIR, self.links)
        links = dict(self.links)
        del links[TODAY, CID, GID]
        with self.assertRaises(InvalidEvidence):
            refs.read_many(self, self.ctx, self.q, PAIR, links)
        for invalid in (([CHILD, CHILD], [CHILD]), ([CHILD, "B0ZZZZZZZZ"], [CHILD]),
                        ([CHILD], [single.OTHER]), ([CHILD], [])):
            links[TODAY, CID, GID] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(InvalidEvidence):
                refs.read_many(self, self.ctx, self.q, PAIR, links)
        self.assertEqual(self.source.calls, [])

    def test_local_pg_wrong_day_elsewhere_in_the_account_invalidates_only_its_batch(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* database")
        name = _target(dsn)
        for ep in (5, 7, 8):
            self.add(ep, day=TODAY)
        self.add(5)
        self.add(8, [])
        kw = self.add(7, [single.item(7), single.item(7, ad_group_id=991)])
        with connect(dsn) as db, db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(), (name, None))
            db.execute("""CREATE SCHEMA v6;
                CREATE TABLE v6.sys_batch(batch_id text,endpoint text,scope_id text,scope jsonb,sid bigint,
                  currency text,contract_version text,received_at timestamptz,source_kind text,state text,
                  verified_at timestamptz,expected_rows bigint,received_rows bigint,page_count integer,
                  issues jsonb,first_day date,last_day date,store_id text);
                CREATE TABLE v6.ods_response(batch_id text,page_no int,request jsonb,total bigint,
                  row_count bigint,observed_at timestamptz);
                CREATE TABLE v6.ods_record(batch_id text,page_no int,row_no int,raw_payload jsonb)""")
            for b, d in self.source.headers:
                db.execute("""INSERT INTO v6.sys_batch VALUES(%s,%s,%s,%s::jsonb,%s,'USD',%s,%s,
                    'response',%s,%s,%s,%s,1,'{"blocking":[]}',%s,%s,%s)""",
                    (b.batch_id,b.endpoint,b.scope_id,canonical(b.scope),SID,b.version,NOW,b.state,
                     NOW,b.expected,b.received,d,d,SHOP))
                for bid, p, req, n, size, at, *_ in self.source.pages[b.batch_id]:
                    db.execute("INSERT INTO v6.ods_response VALUES(%s,%s,%s::jsonb,%s,%s,%s)",
                               (bid,p,canonical(req),n,size,at))
                for bid, p, n, row in self.source.records[b.batch_id]:
                    db.execute("INSERT INTO v6.ods_record VALUES(%s,%s,%s,%s::jsonb)", (bid,p,n,canonical(row)))
            before = refs.read_many(db, self.ctx, self.q, PAIR, self.links)
            self.assertEqual(before, self.match())
            self.assertEqual(before, {d: refs.read(db, self.ctx, self.q, d, self.links) for d in PAIR})
            self.assertEqual(db.execute("""UPDATE v6.ods_record SET raw_payload=raw_payload||%s::jsonb
                       WHERE batch_id=%s AND row_no=2""", (canonical({"report_date":str(TODAY)}),kw)).rowcount, 1)
            after = refs.read_many(db, self.ctx, self.q, PAIR, self.links)
            self.assertEqual(after[PRIOR][0]["keyword"], refs._blank("unavailable"))
            self.assertEqual(after[PRIOR][0]["group"], before[PRIOR][0]["group"])
            self.assertEqual(after[TODAY], before[TODAY])
            self.assertEqual(after, {d: refs.read(db, self.ctx, self.q, d, self.links) for d in PAIR})
