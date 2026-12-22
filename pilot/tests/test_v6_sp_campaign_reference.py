"""Offline SP campaign reports over synthetic OpenAPI #3 receipts."""
from dataclasses import astuple, replace
from datetime import timedelta
from decimal import Decimal as D
import os
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException

import test_v6_sp_group_references as fixture
from test_v6_focus_schema import _target
from test_v6_native_terms import SCOPE, SHOP, SID, CID, GID, PROFILE, NOW, TODAY, PRIOR
import v6_focus as focus
import v6_sp_campaign_reference as reference
from v6_campaigns import Options
from v6_metrics import InvalidEvidence
from v6_store import canonical, connect, digest


def item(day=PRIOR, **changes):
    raw = fixture.item(3, day)
    del raw["ad_group_id"]
    raw.update(targeting_type=None, cost="17.75", clicks=10, sales_7d="152.99")
    raw.update(changes)
    return raw


class CampaignReference(TestCase):
    def setUp(self):
        self.source = fixture.References()
        self.addCleanup(self.source.doCleanups)
        self.source.setUp()
        self.enterContext(patch.object(reference.settings, "bound", return_value=SCOPE))
        self.info = SimpleNamespace(dbname=reference.settings.DATABASE)
        self.ctx = dict(self.source.ctx, intraday=True, closed_through=PRIOR)
        child = sorted(focus.CHILDREN)[0]
        self.q = Options(store_id=SHOP, release_id=self.ctx["release_id"], profile_id=PROFILE,
                         campaign_id=CID, ad_type="SP", start_date=PRIOR, end_date=PRIOR, child_asin=child)
        self.reads = []

    def add(self, *rows, **changes):
        return self.source.add(3, rows=list(rows), **changes)

    def execute(self, sql, args):
        self.reads.append(sql)
        if sql == reference._HEADERS:
            self.assertEqual(args, (SHOP, SID, [fixture.PATHS[3]], args[3], NOW, NOW))
            return [astuple(b) for b, day in self.source.headers if day == args[3] and b.received_at <= NOW]
        self.assertEqual(sql, reference._PAGES)
        bid = args["bid"]
        self.assertEqual((args["profile"], args["sid"], args["campaign"]), (PROFILE, str(SID), CID))
        result = []
        for _, page, req, total, n, at, count, last, ok in self.source.pages[bid]:
            found = [[row, canonical(raw)] for _, p, row, raw in self.source.records[bid] if page == p and
                     CID in (str(raw.get("campaign_id")), str(raw.get("campaignId")))]
            result.append((page, req, total, n, at, count, last, ok, found or None))
        return result

    def read(self, day=PRIOR, **changes):
        return reference.read(self, self.ctx, replace(self.q, start_date=day, end_date=day, **changes))

    def test_campaign_grain_only_explicit_window_and_source_precision(self):
        bid = self.add(item(), item(campaign_id=123, sales_7d="9999"))
        for w in (1, 7, 14, 30):
            with self.subTest(window=w):
                card = self.read(window=w)
                self.assertEqual(card, dict(status="ready", source="openapi", received_at=NOW, rows=1,
                                values=dict(impressions=11, clicks=10, cost=D("17.75"), orders=w,
                                            units=w+1, sales=D("152.99" if w==7 else f"{w}.0001"))))
                self.assertNotIn(bid, str(card))
                self.assertNotIn(PROFILE, str(card))
        raw = self.source.records[bid][0][-1]
        del raw["sales_7d"]
        raw.update(cost="0.000000000000000001", units_7d=None, orders_7d=0)
        values = self.read()["values"]
        self.assertIsNone(values["sales"])
        self.assertIsNone(values["units"])
        self.assertEqual(values["cost"], D("0.000000000000000001"))
        self.assertEqual(values["orders"], 0)

    def test_missing_empty_unmatched_intraday_and_after_release_kept_distinct(self):
        self.add(item(), at=NOW+timedelta(seconds=1))
        self.assertEqual(self.read(), reference._blank("missing"))
        for day in (TODAY, PRIOR):
            for rows, status in (([], "empty"), ([item(day, campaign_id=987)], "no_record")):
                self.source.headers.clear()
                self.add(*rows, day=day)
                self.assertEqual(self.read(day), dict(status=status, source="openapi",
                                                       received_at=NOW, rows=0, values=None))
        self.add(item(TODAY), day=TODAY)
        self.assertEqual(self.read(TODAY)["status"], "intraday")
        self.source.headers.clear()
        self.add(item(), at=NOW-timedelta(days=1))
        self.assertEqual(self.read(), reference._blank("unavailable"))

    def test_bad_latest_or_tied_headers_do_not_fall_back(self):
        for change in ({}, dict(source="extracted"), dict(state="partial"), dict(verified=False),
                       dict(currency="CAD"), dict(sid=SID+1), dict(blocking=True), dict(expected=2),
                       dict(scope_id=digest("other")), dict(version="unknown")):
            with self.subTest(change=change):
                self.source.headers.clear()
                self.add(item(), at=NOW-timedelta(seconds=int(bool(change))))
                self.add(item(), **change)
                self.assertEqual(self.read(), reference._blank("unavailable"))

    def test_complete_pages_and_positions_including_siblings_and_midnight(self):
        bid = self.add(item(campaign_id=222), item(), pages=2)
        req = self.source.pages[bid][0][2]
        earlier = NOW-timedelta(seconds=1)
        pages = self.source.pages[bid] = [
            (bid, 1, req, 2, 1, earlier, 1, 1, True),
            (bid, 2, dict(req, offset=1), 2, 1, NOW, 1, 1, True)]
        self.source.records[bid][1] = (bid, 2, 1, item())
        self.assertEqual(self.read()["status"], "ready")
        first = pages[0]
        for index, value in ((1, 2), (2, dict(req, report_date=str(TODAY))), (2, dict(req, length=0)), (3, 1),
                             (5, NOW-timedelta(days=1)), (6, 0), (7, 0), (8, False)):
            with self.subTest(index=index):
                pages[0] = (*first[:index], value, *first[index+1:])
                self.assertEqual(self.read(), reference._blank("unavailable"))
        pages[0] = first
        self.source.records[bid][1] = (bid, 2, 2, item())
        self.assertEqual(self.read(), reference._blank("unavailable"))
        self.source.records[bid][1] = (bid, 2, 1, item())
        self.source.records[bid][0] = (bid, 1, 1, item(targeting_type="auto"))
        self.assertEqual(self.read(), reference._blank("unavailable"))

    def test_conflicting_identity_or_malformed_fields_withhold_all_six_values(self):
        bid = self.add(item())
        raw = self.source.records[bid][0][-1]
        for update in (dict(profile_id=1), dict(profileId="10"), dict(campaignId="1"),
                       dict(campaign_id=123, campaignId=CID), dict(ad_group_id=123), dict(sid=10),
                       dict(report_date=str(TODAY)), dict(currency="EUR"), dict(sponsored_type="sd"),
                       dict(clicks=True), dict(impressions=-1), dict(orders_7d=2**53),
                       dict(sales_7d="NaN"), dict(cost="1.5 USD"), dict(cost=-1)):
            with self.subTest(update=update), patch.dict(raw, update):
                self.assertEqual(self.read(), reference._blank("unavailable"))

    def test_scope_rejection_precedes_batch_lookup(self):
        for change in (dict(end_date=TODAY), dict(profile_id="12"), dict(ad_group_id=GID),
                       dict(store_id=None), dict(release_id=float(self.q.release_id)),
                       dict(release_id=self.q.release_id+1), dict(campaign_id=PROFILE),
                       dict(child_asin="B0ZZZZZZZZ"), dict(child_asin=None), dict(ad_type="SB"),
                       dict(window=True), dict(window=9), dict(window="7")):
            with self.subTest(change=change), self.assertRaises((InvalidEvidence, HTTPException)):
                reference.read(self, self.ctx, replace(self.q, **change))
        with patch.dict(self.ctx, manifest_sha256=digest("wrong")), self.assertRaises(InvalidEvidence):
            self.read()
        self.assertEqual(self.reads, [])

    def test_optional_pg_scope_and_page_identity_without_group_substitution(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires isolated local test_* PostgreSQL database")
        name = _target(dsn)
        bid = self.add(item(campaign_id=222), item())
        b, day = self.source.headers[0]
        req = self.source.pages[bid][0][2]
        # Resolve the synthetic reader against its original, separate database
        # name before restricting the real connection to the isolated PG test.
        expected = self.read()
        self.assertEqual(expected["status"], "ready")
        with connect(dsn) as db, db.transaction(force_rollback=True), patch.object(reference.settings, "DATABASE", name):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(), (name, None))
            db.execute("""CREATE SCHEMA v6;
                CREATE TABLE v6.sys_batch(batch_id text,endpoint text,scope_id text,scope jsonb,sid bigint,
                  currency text,contract_version text,received_at timestamptz,source_kind text,state text,
                  verified_at timestamptz,expected_rows bigint,received_rows bigint,page_count integer,
                  issues jsonb,first_day date,last_day date,store_id text);
                CREATE TABLE v6.ods_response(batch_id text,page_no int,request jsonb,total bigint,
                  row_count bigint,observed_at timestamptz);
                CREATE TABLE v6.ods_record(batch_id text,page_no int,row_no int,raw_payload jsonb)""")
            db.execute("""INSERT INTO v6.sys_batch VALUES(%s,%s,%s,%s::jsonb,%s,'USD',%s,%s,
                          'response','captured',%s,2,2,1,'{"blocking":[]}',%s,%s,%s)""",
                       (bid,b.endpoint,b.scope_id,canonical(b.scope),SID,b.version,NOW,NOW,day,day,SHOP))
            db.execute("INSERT INTO v6.ods_response VALUES(%s,1,%s::jsonb,2,2,%s)", (bid,canonical(req),NOW))
            for _, p, ordinal, row in self.source.records[bid]:
                db.execute("INSERT INTO v6.ods_record VALUES(%s,%s,%s,%s::jsonb)", (bid,p,ordinal,canonical(row)))
            self.assertEqual(reference.read(db, self.ctx, self.q), expected)
            for row, change in ((1, dict(report_date=str(TODAY))), (1, dict(profile_id=412)),
                                (1, dict(campaign_id=int(CID))), (2, dict(currency_code="EUR")),
                                (2, dict(campaign_id=999, campaignId=CID))):
                with db.transaction(force_rollback=True):
                    db.execute("UPDATE v6.ods_record SET raw_payload=raw_payload||%s::jsonb WHERE row_no=%s",
                               (canonical(change), row))
                    self.assertEqual(reference.read(db, self.ctx, self.q), reference._blank("unavailable"))
