"""Historical intraday SP observations require the complete closed group.

Offline tests exercise real native row and batch checks. The optional PG
fixture runs inside a rollback-only transaction on an empty local test_* DB.
"""
from dataclasses import replace
from datetime import timedelta
import os
from unittest import TestCase
from unittest.mock import Mock, patch

import test_v6_native_group_window as window
import v6_ad_routes as ads
import v6_focus as focus
import v6_group_intraday_proof as proof
from test_v6_focus_schema import _target
from test_v6_native_terms import PRIOR, TODAY, NOW, SCOPE, SHOP, SID, PROFILE, CID, GID
from v6_metrics import InvalidEvidence, PERFORMANCE
from v6_release import manifest_hash
from v6_store import canonical, connect, digest, scope_of


CHILD, OTHER = sorted(focus.CHILDREN)[:2]
CLOSED = frozenset((CHILD, OTHER))
EXPECTED = {(TODAY, CID, GID): (sorted(CLOSED), sorted(CLOSED))}
KEY = (TODAY, ads.PRODUCT, "")
SECOND = timedelta(seconds=1)


class IntradayProof(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus, "independent", return_value=True))
        self.enterContext(patch.object(window.archive, "bound", return_value=SCOPE))
        self.ctx = dict(stage="preview", release_kind="focus", store_id=SHOP, sid=SID,
                        scope_id=focus.data_scope(SID), published=NOW, release_id=focus.MIN_RELEASE+13,
                        batches={PRIOR: digest("closed"), TODAY: digest("live")},
                        first=PRIOR, last=TODAY, intraday=True, closed_through=PRIOR,
                        product_received_at=NOW)
        self.ctx["manifest_sha256"] = manifest_hash("preview", SHOP, self.ctx["scope_id"], self.ctx["batches"])
        self.q = ads.Scope(TODAY, TODAY, PROFILE, CID, GID, SHOP, self.ctx["release_id"])
        self.roster = sorted((c, p) for p in focus.PARENTS for c in focus.members(p))
        self.ref = window.refs(TODAY)[KEY]
        self.raw = [dict(window.make("", TODAY), asin=CHILD),
                    dict(window.make("", TODAY, i=1), asin=OTHER, impressions=0, clicks=0, cost="0")]
        self.db = Mock()
        self.db.info.dbname = proof.DATABASE
        self.db.execute.side_effect = self.execute
        self.conflict = False
        self.paired = True
        self.window = 7

    def execute(self, sql, args):
        if sql == proof._DAILY:
            self.assertEqual(args, (SHOP, self.ctx["scope_id"], SID, TODAY, self.ctx["batches"][TODAY]))
            return Mock(fetchall=Mock(return_value=self.roster))
        if sql == proof._CHILDREN:
            self.assertEqual(args, (self.ref.batch_id, CID, GID))
            return [(r["asin"],) for r in self.raw]
        if sql == proof._CONFLICT:
            self.assertEqual(args, (*SCOPE, TODAY, NOW, CID, GID, sorted(CLOSED)))
            return Mock(fetchone=Mock(return_value=(self.conflict,)))
        self.assertIn("FULL JOIN projected", sql)
        self.assertIn(f"d.sales_{self.window}d", sql)
        self.assertEqual((args["cid"], args["gid"], args["days"], args["bids"]),
                         (CID, GID, [TODAY], [self.ref.batch_id]))
        return [(TODAY, self.ref.batch_id, "", 1, i, len(self.raw), NOW, canonical(r),
                 self.paired, *window.values(r, self.window)) for i, r in enumerate(self.raw, 1)]

    def read(self, *, ctx=None, q=None, day=TODAY, closed=CLOSED):
        self.window = (q or self.q).window
        with patch.object(proof.publication, "_verify_dates") as verified, \
             patch.object(ads, "select_batches", return_value={KEY: self.ref}) as selected:
            links = proof.read_links(self.db, ctx or self.ctx, q or self.q, day, closed)
            verified.assert_called_once_with(self.db, self.ctx, TODAY, TODAY)
            selected.assert_called_once_with(self.db, self.ctx, TODAY, TODAY, PROFILE, [ads.PRODUCT])
            return links

    def test_whole_approved_group_includes_inactive_ads_and_uses_the_requested_window(self):
        for width in ads.WINDOWS:
            with self.subTest(window=width):
                self.assertEqual(self.read(q=replace(self.q, window=width)), EXPECTED)
        with self.assertRaises(InvalidEvidence):
            self.read(q=replace(self.q, window=2))
        with patch.dict(self.raw[0], impressions=0, clicks=0, cost="0"), self.assertRaises(InvalidEvidence):
            self.read()

    def test_store_release_and_date_must_agree_before_any_business_read(self):
        for change in (dict(release_id=self.q.release_id-1), dict(store_id="other"), dict(profile_id="92"),
                       dict(ad_type="SB"), dict(start=PRIOR), dict(end=PRIOR), dict(ad_group_id=PROFILE),
                       dict(campaign_id=None), dict(ad_group_id="0")):
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                self.read(q=replace(self.q, **change))
        for change in (dict(manifest_sha256=digest("other")), dict(published=NOW-timedelta(days=1)),
                       dict(intraday=False), dict(closed_through=TODAY), dict(stage="verified")):
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                self.read(ctx=dict(self.ctx, **change))
        for invalid in (None, set(), sorted(CLOSED), {CHILD, "B0ZZZZZZZZ"}):
            with self.subTest(closed=invalid), self.assertRaises(InvalidEvidence):
                self.read(closed=invalid)
        with self.assertRaises(InvalidEvidence):
            self.read(day=PRIOR)
        self.db.info.dbname = "not_the_bound_database"
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.db.execute.assert_not_called()

    def test_earlier_group_must_match_the_closed_set_and_the_exact_pilot_roster(self):
        third = next(x for x in focus.CHILDREN if x not in CLOSED)
        for closed in ({CHILD}, CLOSED | {third}):
            with self.subTest(closed=closed), self.assertRaises(InvalidEvidence):
                self.read(closed=closed)
        for child in (third, None, "B0ZZZZZZZZ"):
            with self.subTest(child=child), patch.dict(self.raw[1], asin=child), self.assertRaises(InvalidEvidence):
                self.read()
        self.conflict = True
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.conflict = False
        c, p = self.roster[0]
        self.roster[0] = c, next(parent for parent in focus.PARENTS if parent != p)
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.roster.pop(0)
        with self.assertRaises(InvalidEvidence):
            self.read()

    def test_no_missing_late_incomplete_or_projected_only_batch(self):
        original = self.ref
        for change in (dict(state="missing", batch_id=None, reason=None), dict(state="intraday_only"),
                       dict(source="extracted"), dict(reason=None), dict(state="empty", rows=0),
                       dict(received_at=NOW+SECOND), dict(first_received_at=NOW-timedelta(days=1)),
                       dict(state="conflict"), dict(state="unprojected")):
            self.ref = replace(original, **change)
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                self.read()
        self.ref = original
        self.paired = False
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.paired = True
        for invalid in (dict(currency_code="EUR"), dict(sid=1), dict(profileId="11"),
                        dict(report_date=str(PRIOR)), dict(adGroupId="22")):
            with self.subTest(change=invalid), patch.dict(self.raw[0], invalid), self.assertRaises(InvalidEvidence):
                self.read()

    def test_pg_whole_original_projection_and_independent_seal_cutoff(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        name = _target(dsn)
        with connect(dsn) as db, db.transaction(force_rollback=True), patch.object(proof, "DATABASE", name):
            self.assertEqual(db.execute("""SELECT current_database(),to_regnamespace('v6'),
                           to_regnamespace('lx_source')""").fetchone(), (name, None, None))
            self.seed(db)
            def read():
                return proof.read_links(db, self.ctx, self.q, TODAY, CLOSED)

            self.assertEqual(read(), EXPECTED)
            # A later seal must never influence this older observation in either direction.
            db.execute("INSERT INTO lx_source.product_day_batch VALUES(%s,%s,%s,%s,%s,'other')",
                       (*SCOPE, TODAY, NOW+SECOND))
            db.execute("""INSERT INTO lx_source.product_day_item VALUES(%s,'other',%s,%s,'SP','B0ZZZZZZZZ')""",
                       (SHOP, CID, GID))
            self.assertEqual(read(), EXPECTED)
            for sql in (
                "UPDATE lx_source.product_day_batch SET sealed_at=sealed_at-interval '1 second'",
                "UPDATE v6.focus_product_daily SET parent_asin='B0ZZZZZZZZ'",
                "UPDATE v6.focus_batch SET verified_at=verified_at+interval '1 second'",
                "UPDATE v6.sys_batch SET verified_at=verified_at+interval '1 second'",
                "UPDATE v6.ods_response SET total=99",
                "UPDATE v6.ods_record SET row_no=7 WHERE row_no=1",
                "UPDATE v6.ods_record SET raw_payload=raw_payload||'{\"asin\":\"B0ZZZZZZZZ\"}' WHERE row_no=2",
                "UPDATE v6.dwd_ad_product_daily SET child_asin='B0ZZZZZZZZ'",
                "UPDATE v6.dwd_ad_product_daily SET ad_group_id='111'",
                "UPDATE v6.dwd_ad_product_daily SET cost=cost+1",
                "UPDATE v6.dwd_ad_product_daily SET sales_7d=12",
                "UPDATE v6.dwd_ad_product_daily SET raw_payload=raw_payload||'{\"sku\":\"moved\"}'",
                "DELETE FROM v6.dwd_ad_product_daily",
                "DELETE FROM v6.ods_record",
            ):
                with self.subTest(sql=sql), db.transaction(force_rollback=True):
                    self.assertGreater(db.execute(sql).rowcount, 0)
                    with self.assertRaises(InvalidEvidence):
                        read()
            self.assertEqual(read(), EXPECTED)

    def seed(self, db):
        # Exercise publication._verify_dates and ads.select_batches as well as
        # the group proof's joins. No test double supplies any business rows.
        db.execute("""CREATE SCHEMA v6;
            CREATE SCHEMA lx_source;
            CREATE TABLE v6.focus_release_day(store_id text,scope_id text,batch_id text,
              release_id bigint,report_date date);
            CREATE TABLE v6.focus_batch(store_id text,scope_id text,batch_id text,sid bigint,
              received_at timestamptz,verified_at timestamptz,source_updated_at timestamptz,
              first_day date,last_day date,source_kind text,endpoint text,currency text,state text,
              issues jsonb,expected_rows integer,received_rows integer);
            CREATE TABLE v6.focus_product_daily(store_id text,scope_id text,batch_id text,sid bigint,
              report_date date,child_asin text,parent_asin text,source_scope text,currency_code text,
              captured_at timestamptz);
            CREATE TABLE lx_source.product_day_batch(store_id text,sid bigint,profile_id text,
              report_day date,sealed_at timestamptz,capture_id text);
            CREATE TABLE lx_source.product_day_item(store_id text,capture_id text,campaign_id text,
              group_id text,ad_type text,child_asin text);
            CREATE TABLE v6.sys_batch(batch_id text,endpoint text,scope_id text,scope jsonb,sid bigint,
              currency text,contract_version text,received_at timestamptz,source_kind text,state text,
              verified_at timestamptz,expected_rows bigint,received_rows bigint,page_count integer,
              issues jsonb,first_day date,last_day date,store_id text);
            CREATE TABLE v6.ods_response(batch_id text,page_no int,request jsonb,total bigint,
              row_count bigint,observed_at timestamptz);
            CREATE TABLE v6.ods_record(batch_id text,page_no int,row_no int,raw_payload jsonb);
            CREATE TABLE v6.dwd_ad_product_daily(batch_id text,scope_id text,store_id text,sid bigint,
              report_date date,ad_type text,profile_id text,campaign_id text,ad_group_id text,
              captured_at timestamptz,raw_payload jsonb,impressions bigint,clicks bigint,cost numeric,
              orders_7d bigint,units_7d bigint,sales_7d numeric,source_report text,ad_id text,
              child_asin text,seller_sku text)""")
        base = SHOP, self.ctx["scope_id"], self.ctx["batches"][TODAY]
        db.execute("INSERT INTO v6.focus_release_day VALUES(%s,%s,%s,%s,%s)",
                   (*base, self.ctx["release_id"], TODAY))
        db.execute("""INSERT INTO v6.focus_batch VALUES(%s,%s,%s,%s,%s,%s,NULL,%s,%s,
                   'lingxing_openapi',%s,'USD','checked','{"blocking":[]}',28,28)""",
                   (*base, SID, NOW, NOW, TODAY, TODAY, PERFORMANCE))
        for child, parent in self.roster:
            db.execute("""INSERT INTO v6.focus_product_daily VALUES(%s,%s,%s,%s,%s,%s,%s,'asin','USD',%s)""",
                       (*base, SID, TODAY, child, parent, NOW))
        req = dict(sid=SID, report_date=str(TODAY), show_detail=1, offset=0, length=1000)
        scope = dict(scope_of(ads.PRODUCT, req), profile_id=PROFILE)
        bid, key = self.ref.batch_id, digest(canonical(scope))
        db.execute("""INSERT INTO v6.sys_batch VALUES(%s,%s,%s,%s::jsonb,%s,'USD','ad-1',%s,
                      'response','captured',%s,2,2,1,'{"blocking":[]}',%s,%s,%s)""",
                   (bid, ads.PRODUCT, key, canonical(scope), SID, NOW, NOW, TODAY, TODAY, SHOP))
        db.execute("INSERT INTO v6.ods_response VALUES(%s,1,%s::jsonb,2,2,%s)", (bid, canonical(req), NOW))
        for index, row in enumerate(self.raw, 1):
            db.execute("INSERT INTO v6.ods_record VALUES(%s,1,%s,%s::jsonb)", (bid, index, canonical(row)))
            db.execute("""INSERT INTO v6.dwd_ad_product_daily VALUES(%s,%s,%s,%s,%s,'SP',%s,%s,%s,%s,
                       %s::jsonb,%s,%s,%s,%s,%s,%s,'SP_PRODUCT_AD',%s,%s,%s)""",
                       (bid, key, SHOP, SID, TODAY, PROFILE, CID, GID, NOW, canonical(row),
                        *window.values(row, 7), row["ad_id"], row["asin"], row["sku"]))
