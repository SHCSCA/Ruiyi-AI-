"""No credentials, DB or network. Reuse the real checkpoint/page/row validators."""
from dataclasses import replace
from datetime import date, timedelta, timezone
import os
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

from test_v6_campaign_budget_observations import (
    ad, campaign, CHILD, CID, DAY, FOREIGN, GID, HOUR, PROFILE,
    SHOP, SID, hourly, settings,
)
import test_v6_campaign_budget_observations as budget_fixture
from test_v6_focus_schema import _target
import v6_focus as focus
import v6_sp_config_slots as slots
from v6_metrics import PT
from v6_store import canonical, connect, digest


PEER = next(c for c in sorted(focus.CHILDREN) if c != CHILD)
OTHER = "721"
ENDPOINTS = {48,49,50,51,52}


def group(gid=GID, **fields):
    return dict(dict(campaign_id=CID, profile_id=PROFILE, ad_group_id=gid), **fields)


def keyword(gid=GID, **fields):
    return dict(group(gid), **dict(dict(keyword_id=71, bid="1.20"), **fields))


def target(gid=GID, **fields):
    return dict(group(gid), **dict(dict(target_id=72, bid="2.50"), **fields))


class ConfigSlots(TestCase):
    def setUp(self):
        self.case = budget_fixture.Observations()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.info = self.case.info
        self.add = self.case.add
        self.q = replace(self.case.q, ad_group_id=GID)
        self.report = self.enterContext(patch.object(settings, "_report", return_value=(True, digest("scope"))))
        self.conflicts = set()

    def execute(self, sql, args):
        if sql == hourly._GROUP_PAGES:
            self.case.calls.append(sql)
            self.assertEqual((args["group"], args["campaign"], args["profile"]), (GID, CID, PROFILE))
            return [(*p[:7], p[7] and p[0] not in self.conflicts, *p[8:])
                    for p in self.case.pages if p[0] in args["batches"]]
        return self.case.execute(sql, args)

    def read(self, **changes):
        return slots.read_slots(self, self.case.ctx, replace(self.q, **changes))

    def full(self, hour=0):
        return {48:self.add(hour, 48), 49:self.add(hour, 49, [group(default_bid="0.75")]),
                50:self.add(hour, 50), 51:self.add(hour, 51, [keyword()]), 52:self.add(hour, 52, [target()])}

    def test_all_calendar_hours_one_batch_per_layer_and_exact_page_clock(self):
        for i in reversed(range(24)):
            self.full(i)
        proof, observations = self.read()
        self.assertRegex(proof, "^[0-9a-f]{64}$")
        self.report.assert_called_once_with(self, self.case.ctx, self.q)
        self.assertEqual(self.case.calls, [hourly._HEADERS, hourly._GROUP_PAGES])
        self.assertEqual(len(observations), 24)
        for i, (hour, parts) in enumerate(observations):
            self.assertEqual(hour, self.case.lo+i*HOUR)
            self.assertEqual(hour.tzinfo, timezone.utc)
            self.assertEqual(parts.keys(), ENDPOINTS)
            self.assertEqual(parts[48], [(campaign(), hour+timedelta(minutes=8, seconds=3, microseconds=777))])
            self.assertEqual(parts[50], [(ad(), hour+timedelta(minutes=9, seconds=3, microseconds=777))])
        self.assertEqual(proof, self.read()[0])
        self.case.pages[0][-1][0][1] = canonical(campaign(daily_budget="48.96"))
        self.assertNotEqual(proof, self.read()[0])
        self.report.return_value = (True, digest("another binding"))
        self.assertNotEqual(proof, self.read()[0])

    def test_daily_campaign_authorization_precedes_all_hour_reads(self):
        for change in (dict(end_date=DAY+timedelta(days=1)), dict(profile_id=None), dict(profile_id="47"),
                       dict(ad_group_id=None), dict(campaign_id=PROFILE), dict(ad_type="SB"),
                       dict(release_id=self.q.release_id+1), dict(child_asin=FOREIGN)):
            with self.subTest(change=change), self.assertRaises(HTTPException) as exc:
                self.read(**change)
            self.assertEqual(exc.exception.status_code, 403)
        for denied in ((False, digest("group only")), (True, "bad proof")):
            self.report.return_value = denied
            with self.assertRaises(HTTPException) as exc:
                self.read()
            self.assertEqual(exc.exception.status_code, 403)
        self.assertEqual(self.case.calls, [])

    def test_all_campaign_products_veto_but_only_matching_group_is_returned(self):
        self.add(0, 50, [ad(), ad(PEER, ad_id=73, state="paused"),
                         ad(PEER, ad_group_id=OTHER, ad_id=74, state="archived")])
        for i, sibling in enumerate((ad(FOREIGN, ad_group_id=OTHER, ad_id=72, state="archived"),
                                     ad(FOREIGN, ad_group_id=OTHER, ad_id=73, state="paused"),
                                     ad(ad_id=72, asin=None), ad(ad_id=71, ad_group_id=OTHER),
                                     ad(ad_id=73, profileId="1"), ad(ad_id=73, campaignId="1"),
                                     ad(ad_id=73, adGroupId=OTHER), ad(ad_id=73, adId="1"),
                                     ad(ad_id=73, currency="CAD")), 1):
            self.add(i, 50, [ad(), sibling])
            self.add(i, 48)
        self.add(10, 50, [ad(PEER), ad(ad_id=72, ad_group_id=OTHER)])
        self.add(11, 50, [ad(ad_group_id=OTHER)])
        self.add(12, 48)
        self.add(13, 50)
        self.add(13, 50)
        self.add(13, 49, [group()])
        self.conflicts.add(self.full(14)[50][0][4])
        _, observed = self.read()
        self.assertEqual([r["ad_id"] for r,_ in observed[0][1][50]], [71,73])
        self.assertEqual(set(observed[0][1]), {50})
        self.assertFalse(any(p for _, p in observed[1:]))
        self.assertFalse(any(p for _, p in self.read(category="shower")[1]))

    def test_siblings_are_filtered_after_page_checks_and_no_match_is_explicit(self):
        self.add(0, 50)
        self.add(0, 49, [group(OTHER, default_bid="hidden"), group(default_bid="1.12")])
        self.add(0, 51, [keyword(OTHER, keyword_id=101), keyword()])
        self.add(0, 52, [target(OTHER)])
        self.add(1, 50)
        self.add(1, 49, [group(OTHER)])
        self.add(1, 51, [keyword(OTHER)])
        self.add(1, 52, [target(), target(OTHER, target_id=74)])
        self.add(1, 48, [campaign(campaign_id=123)])
        first, second = [p for _,p in self.read()[1][:2]]
        self.assertEqual([r["default_bid"] for r,_ in first[49]], ["1.12"])
        self.assertEqual(first[51][0][0], keyword())
        self.assertEqual(first[51][0][1], self.case.lo+timedelta(minutes=9, seconds=4, microseconds=777))
        self.assertEqual(first[52], [])
        self.assertNotIn(48, first)
        for endpoint in (48,49,51):
            self.assertEqual(second[endpoint], [])
        self.assertEqual(second[52][0][0], target())

    def test_independent_failures_duplicate_ids_and_torn_pages_do_not_spoil_peers(self):
        cases = [(49, [group(adGroupId=OTHER)]), (49, [group(), group()]),
                 (51, [keyword(OTHER, adGroupId=GID)]), (51, [keyword(keywordId=901)]),
                 (51, [keyword(), keyword(OTHER)]), (52, [target(targetId=44)]),
                 (52, [target(), target()]), (48, [campaign(campaignId="1")])]
        for hour, (ep, bad) in enumerate(cases):
            self.add(hour, 50)
            self.add(hour, ep, bad)
            self.add(hour, 52 if ep != 52 else 49, [target() if ep != 52 else group()])
        self.conflicts.add(self.full(8)[49][0][4])
        self.full(9)[52][1][0][2]["offset"] = 200
        self.full(10)[51][1][0][5] = 0
        self.full(11)[48][0][-1] = False
        self.full(12)[51][0][9] = "other contract"
        self.full(13)[52][0][3] = "wrong checkpoint"
        self.full(14)
        self.add(14, 51, [keyword()])
        self.add(15, 50)
        self.add(15, 48, seconds=4)
        self.add(15, 51, [keyword()])
        observed = [p for _, p in self.read()[1]]
        for i, (ep, _) in enumerate(cases):
            self.assertEqual(set(observed[i]), {50, 52 if ep != 52 else 49})
        for i, ep in enumerate((49, 52, 51, 48, 51, 52, 51), 8):
            self.assertEqual(set(observed[i]), ENDPOINTS-{ep})
        self.assertEqual(set(observed[15]), {50, 51})

    def test_dst_is_measured_in_real_hours_and_no_slot_borrows_a_past_roster(self):
        for day, expected in ((date(2026,3,8),23), (date(2026,11,1),25)):
            self.case.start(day)
            self.q = replace(self.case.q, ad_group_id=GID)
            self.full(1)
            self.add(2, 48)
            self.add(3, 50)
            clocks = self.read()[1]
            self.assertEqual(len(clocks), expected)
            self.assertEqual(len({t for t,_ in clocks}), expected)
            self.assertEqual([t for t,_ in clocks], [self.case.lo+i*HOUR for i in range(expected)])
            local = [t.astimezone(PT).hour for t,_ in clocks]
            if expected == 25:
                self.assertEqual(local[1:3], [1,1])
                self.assertNotEqual(clocks[1][0].astimezone(PT).utcoffset(), clocks[2][0].astimezone(PT).utcoffset())
            else:
                self.assertNotIn(2, local)
            self.assertFalse(clocks[2][1])
            self.assertEqual(set(clocks[3][1]), {50})

    def test_isolated_pg_group_veto_sees_unpicked_rows_without_changing_budget_reads(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        name = _target(dsn)
        # Page two is a different campaign. Its ID aliases must take part
        # in the integrity check even though its payload must not be picked.
        foreign = {}
        for ep, row in ((48, campaign()), (49, group()), (50, ad()), (51, keyword()), (52, target())):
            other = dict(row, campaign_id=915, ad_group_id=OTHER)
            if ep == 50:
                other.update(asin=FOREIGN, ad_id=19, state="archived")
            header, _ = self.add(0, ep, [row, other])
            foreign[ep] = (header[4], other)
        self.full(1)
        self.add(2, 50)
        self.add(2, 51, [keyword(OTHER)])
        self.add(3, 48)
        self.case.ctx["published"] = self.case.lo+4*HOUR
        expected = self.read()[1]
        with connect(dsn) as db, db.transaction(force_rollback=True), patch.object(settings, "DATABASE", name):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(), (name, None))
            self.seed(db, {bid:raw for bid, raw in foreign.values()})

            def read():
                return slots.read_slots(db, self.case.ctx, self.q)

            proof, result = read()
            self.assertEqual(result, expected)
            self.assertEqual([set(parts) for _, parts in result],
                             [ENDPOINTS, ENDPOINTS, {50,51}, set(), set()])
            self.assertEqual(result[2][1][51], [])
            self.assertNotIn(FOREIGN, str(result))
            self.assertEqual(result[0][1][50][0][1], self.case.pages[4][-2])

            # A different campaign is neither authorization nor raw output.
            # Its match in any one alias must veto the whole affected receipt.
            for ep in (49, 50, 51, 52):
                for alias in ("ad_group_id", "adGroupId", "group_id", "groupId"):
                    with self.subTest(ep=ep, alias=alias), db.transaction(force_rollback=True):
                        bid = foreign[ep][0]
                        self.assertEqual(db.execute("""UPDATE v6.ods_record
                            SET raw_payload=raw_payload||%s::jsonb WHERE batch_id=%s AND page_no=2""",
                            (canonical({alias: int(GID)}), bid)).rowcount, 1)
                        different, observed = read()
                        self.assertNotEqual(different, proof)
                        self.assertEqual(set(observed[0][1]), set() if ep==50 else ENDPOINTS-{ep})
                        self.assertEqual(observed[1:], expected[1:])
                        if ep == 50:
                            # The unchanged budget-only reader has no group ID and
                            # must not inherit the stricter group's query parameters.
                            budget = hourly.read(db, self.case.ctx, budget_fixture.SCOPE, self.case.q, DAY)
                            self.assertEqual(len(budget["observations"]), 2)

            for delta, rejected in ((dict(campaign_id=None, groupId=GID), True),
                                    (dict(campaign_id=CID), True),
                                    (dict(profile_id=None), True),
                                    (dict(ad_group_id=None), False)):
                with self.subTest(delta=delta), db.transaction(force_rollback=True):
                    db.execute("""UPDATE v6.ods_record SET raw_payload=raw_payload||%s::jsonb
                                   WHERE batch_id=%s AND page_no=2""", (canonical(delta), foreign[50][0]))
                    self.assertEqual(bool(read()[1][0][1]), not rejected)
            # A missing unrelated page row remains a count failure, not
            # "verified empty"; its siblings retain their own amounts.
            with db.transaction(force_rollback=True):
                db.execute("DELETE FROM v6.ods_record WHERE batch_id=%s AND page_no=2", (foreign[52][0],))
                self.assertEqual(set(read()[1][0][1]), ENDPOINTS-{52})
            self.assertEqual(read(), (proof, result))

    def seed(self, db, foreign):
        db.execute("""CREATE SCHEMA v6;
            CREATE TABLE v6.sys_capture_checkpoint(store_id text,task_key text,report_date date,
              endpoint text,phase text,status text,slot timestamptz,completed_at timestamptz,
              scope_id text,last_batch text,lease_id uuid,last_error text,page_no integer,
              next_offset bigint,expected_rows bigint);
            CREATE TABLE v6.sys_batch(batch_id text,store_id text,sid bigint,scope_id text,
              scope jsonb,endpoint text,source_kind text,currency text,first_day date,last_day date,
              contract_version text,page_count integer,expected_rows bigint,received_rows bigint,
              state text,issues jsonb,received_at timestamptz,verified_at timestamptz);
            CREATE TABLE v6.ods_response(batch_id text,page_no integer,request jsonb,row_count bigint,
              total bigint,observed_at timestamptz);
            CREATE TABLE v6.ods_record(batch_id text,page_no integer,row_no integer,raw_payload jsonb)""")
        for slot, path, sid_hash, key, bid, completed, scope, last, verified, version, pages, n, _ in self.case.headers:
            db.execute("""INSERT INTO v6.sys_capture_checkpoint VALUES
                (%s,%s,%s,%s,'intraday','captured',%s,%s,%s,%s,NULL,NULL,%s,%s,%s)""",
                (SHOP, key, DAY, path, slot, completed, sid_hash, bid, pages, n, n))
            db.execute("""INSERT INTO v6.sys_batch VALUES
                (%s,%s,%s,%s,%s::jsonb,%s,'response','USD',%s,%s,%s,%s,%s,%s,'captured',
                 '{"blocking":[]}'::jsonb,%s,%s)""",
                (bid, SHOP, SID, sid_hash, canonical(scope), path, DAY, DAY, version, pages, n, n, last, verified))
        for bid, no, query, n, total, _, _, _, at, records in self.case.pages:
            db.execute("INSERT INTO v6.ods_response VALUES (%s,%s,%s::jsonb,%s,%s,%s)",
                       (bid, no, canonical(query), n, total, at))
            for ordinal, payload in records or [(1, canonical(foreign[bid]))]:
                db.execute("INSERT INTO v6.ods_record VALUES (%s,%s,%s,%s::jsonb)",
                           (bid, no, ordinal, payload))

    def test_published_cutoff_limits_slots_and_never_promotes_an_unfinished_receipt(self):
        self.full(0)
        batch = self.full(1)
        self.case.ctx["published"] = self.case.lo
        self.assertEqual(self.read()[1], [(self.case.lo,{})])
        self.case.ctx["published"] = batch[50][0][5]-timedelta(microseconds=1)
        self.assertEqual([set(p) for _,p in self.read()[1]], [ENDPOINTS, set()])
        self.case.ctx["published"] += timedelta(microseconds=1)
        self.assertEqual([set(p) for _,p in self.read()[1]], [ENDPOINTS, ENDPOINTS])
        self.case.ctx["published"] = self.case.lo + 2*HOUR
        self.assertEqual(self.read()[1][-1], (self.case.lo+2*HOUR, {}))
