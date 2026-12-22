"""Offline checks of one day across product-authorized SP groups."""
from copy import deepcopy
from datetime import timedelta, timezone
from decimal import Decimal as D
import os
from unittest import TestCase
from unittest.mock import Mock, patch

import test_v6_group_compare as one
import test_v6_native_terms as words
import v6_ad_routes as ads
import v6_focus as focus
import v6_group_archive as archive
import v6_group_compare as pair
import v6_group_sources as sources
import v6_term_group_day as groups
from test_v6_group_archive import CHILD, CID, DAY, GID, KEY, NOW, OTHER, PROFILE, SCOPE
from test_v6_focus_schema import _target
from v6_metrics import InvalidEvidence, PT
from v6_store import connect, digest


def report(ctx):
    return dict(store_id=ctx["store_id"], release_id=ctx["release_id"], stage=ctx["stage"],
                published_at=ctx["published"], timezone=PT.key, currency="USD", ad_type="SP",
                start_date=ctx["first"], end_date=ctx["last"], attribution="provider_default",
                campaign_id=None, group_id=None, evidence_id=digest("list pin"),
                targeted_as_of=(ctx["published"]+timedelta(hours=1)).astimezone(timezone.utc).isoformat(
                    timespec="microseconds"))


class TermGroupDay(TestCase):
    def setUp(self):
        self.one = one.GroupCompare()
        self.addCleanup(self.one.doCleanups)
        self.one.setUp()
        self.ctx = self.one.ctx
        self.ctx["published"] = NOW
        self.products = self.one.products
        self.products["product"].update(campaign_id=None, ad_group_id=None)
        self.products["refs"] = {DAY: ads.Batch(DAY, ads.PRODUCT, "")}
        self.report = report(self.ctx)
        self.selected = {}
        self.db = Mock()
        self.db.execute.side_effect = self.execute
        self.by_group = {}

    def execute(self, sql, args):
        self.assertIn(sql, (groups._PRODUCT, groups._TERMS))
        cids, gids, store, cap, *scope, day, capture = args
        self.assertEqual((store, scope, day, capture), (SCOPE[0], list(SCOPE), DAY, cap))
        self.assertEqual(set(zip(cids, gids)), {k[1:] for k in self.products["links"] if k[0] == DAY})
        self.assertNotIn(CHILD, str(args))
        self.assertIn("i.ad_type='SP'", sql)
        self.assertEqual(sql.count("=count(*) THEN sum("), 6)
        values = []
        for cid, gid in zip(cids, gids, strict=True):
            match = self.by_group[sql, cid, gid]
            d, key, sha, lo, hi, total, ok, n, distinct, children, *fields = match
            self.assertEqual((d, key), (day, cap))
            detail = (cid, gid, n, distinct, children) if n else (None,)*5
            values.append((cid, gid, sha, lo, hi, total, ok, *detail, *fields))
        return values[::-1]

    def account(self, product, *, key=KEY, **kwargs):
        self.one.account(product, **kwargs)
        old, new = (pair._PRODUCT, groups._PRODUCT) if product else (pair._TERMS, groups._TERMS)
        self.by_group[new, *key[1:]] = self.one.data[old][DAY]
        if not product:
            self.selected = self.one.selected

    def read(self, page=1):
        return groups.read(self.db, self.ctx, SCOPE, self.products, self.selected, self.report, DAY, page)

    def same_as_one(self):
        with patch.dict(self.products["product"], campaign_id=CID, ad_group_id=GID):
            old, = self.one.compare()["days"]
        row, = self.read()["items"]
        self.assertEqual(row, dict(campaign_id=CID, group_id=GID, shared=old["shared"],
                                   product=old["product"], terms=old["terms"]))
        return row

    def combine(self, records):
        with patch.object(sources, "choose", return_value=records):
            self.selected = sources.combine(self.db, self.ctx, self.products, {})

    def test_archived_raw_group_amounts_before_filters_preserve_null_and_scope(self):
        self.one.exact()
        self.combine(self.products["group_words"])
        row = self.same_as_one()
        self.assertTrue(row["shared"])
        self.assertEqual(row["product"]["values"]["cost"], D("2.46"))
        self.assertEqual(row["terms"]["rows"], 201)
        self.assertEqual(row["terms"]["values"]["sales"], 201*D("59.49"))
        child_rows = self.products["group_roster"][KEY].pages[0][3]
        child_rows[1] = (*child_rows[1][:9], None, 0, D(0), None, None, None, None, None, None)
        row = self.same_as_one()
        self.assertIsNone(row["product"]["values"]["sales"])
        self.assertIsNone(row["product"]["values"]["impressions"])
        self.db.execute.assert_not_called()

    def test_account_product_and_exact_terms_do_not_discard_other_empty_or_missing_groups(self):
        self.one.exact()
        records = dict(self.products["group_words"])
        self.products["group_roster"].clear()
        seen = NOW+timedelta(minutes=1)
        for gid in (GID, "89", "90"):
            key = DAY, CID, gid
            self.products["links"][key] = ([CHILD], [CHILD])
            self.account(True, key=key, children=[CHILD], n=1)
        query = archive.words.parameters(PROFILE, DAY, 1, CID, "89")
        records[DAY, CID, "89"] = archive.Record([(seen, query, b"verified", [])],
                                                 dict.fromkeys(sources.FIELDS), (digest("empty"),))
        self.combine(records)
        data = self.read()
        self.assertEqual(data["total"], 3)
        items = {r["group_id"]:r for r in data["items"]}
        self.assertEqual(items[GID]["terms"]["status"], "ready")
        self.assertEqual(items[GID]["terms"]["received_at"], NOW+timedelta(seconds=8))
        self.assertEqual(items["89"]["terms"], pair._side(DAY, "group", seen, 0, 0, None))
        self.assertEqual(items["90"]["terms"], pair._blank("missing"))
        self.assertEqual(self.db.execute.call_count, 1)
        query["ad_group_id"] = "90"
        with self.assertRaises(InvalidEvidence):
            self.read()

    def test_sealed_account_native_nulls_and_unmatched_or_empty(self):
        self.account(True, values=(None, 3, D("3.60001"), None, None, None))
        for total, n, status in ((0, 0, "empty"), (10, 0, "no_record"), (10, 1, "ready")):
            with self.subTest(status=status):
                self.account(False, total=total, n=n)
                row = self.same_as_one()
                self.assertEqual(row["terms"]["status"], status)
                self.assertIsNone(row["product"]["values"]["orders"])
                self.assertEqual(row["product"]["values"]["cost"], D("3.60001"))
        self.account(True, children=[OTHER], n=1)
        self.assertEqual(self.same_as_one()["product"], pair._blank("unavailable"))

    def test_twenty_per_page_in_string_order_with_a_whole_day_term_count(self):
        links = self.products["links"]
        links.clear()
        for n in range(21, 0, -1):
            key = DAY, str(n), str(30-n)
            links[key] = ([CHILD], [CHILD])
            self.account(True, key=key, n=1, children=[CHILD])
            self.account(False, key=key, n=n % 2)
        cap, sha, t, _, _ = self.selected[DAY]
        self.selected[DAY] = (cap, sha, t, 11, "ready")
        ordered = sorted((c, g) for d, c, g in links)
        for page, size in ((1, 20), (2, 1), (3, 0)):
            self.db.execute.reset_mock()
            result = self.read(page)
            self.assertEqual((result["page"], result["page_size"], result["total"]), (page, 20, 21))
            self.assertEqual(len(result["items"]), size)
            self.assertEqual([(r["campaign_id"], r["group_id"]) for r in result["items"]],
                             ordered[(page-1)*20:page*20])
            self.assertEqual(self.db.execute.call_count, 2 if size else 0)
            for private in (PROFILE, CHILD, "capture_id", "raw_payload", "manifest_sha256"):
                self.assertNotIn(private, str(result))
        self.selected[DAY] = (cap, sha, t, 10, "ready")
        with self.assertRaises(InvalidEvidence):
            self.read(2)

    def test_empty_page_and_invalid_membership_are_checked_before_amounts(self):
        with patch.dict(self.products, links={}):
            self.assertEqual(self.read()["items"], [])
        for bad in (0, True, 100000001, "1"):
            with self.subTest(page=bad), self.assertRaises(InvalidEvidence):
                self.read(bad)
        for change in (dict(release_id=self.ctx["release_id"]+1), dict(store_id="other"), dict(ad_type="SD"),
                       dict(campaign_id=CID), dict(group_id=GID), dict(attribution="openapi_window"),
                       dict(evidence_id=""), dict(currency="CAD"), dict(timezone="UTC"),
                       dict(start_date=one.DAY2), dict(targeted_as_of="2025-01-01T00:00:00.000000+00:00")):
            with self.subTest(change=change), patch.dict(self.report, change), self.assertRaises(InvalidEvidence):
                self.read()
        for bad in (([CHILD], []), ([CHILD, one.OUTSIDE], [CHILD]), ([CHILD, OTHER], [OTHER]),
                    ([CHILD, CHILD], [CHILD])):
            with patch.dict(self.products["links"], {KEY:bad}), self.assertRaises(InvalidEvidence):
                self.read()
        with self.assertRaises(InvalidEvidence):
            self.read()  # A child-only or missing receipt is never a group roster.
        self.account(True)
        self.products["comparison_batches"][DAY]["targeted_children"] = 1
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.db.execute.assert_not_called()

    def test_optional_pg_batched_aggregates_agree_with_individual_approved_groups(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires isolated local test_* database")
        name = _target(dsn)
        self.account(True, n=2, total=4)
        self.account(False, n=2, total=3)
        other = "936"
        self.products["links"][DAY, CID, other] = ([CHILD], [CHILD])
        with connect(dsn) as db, db.transaction(force_rollback=True):
            self.assertEqual(db.execute("""SELECT current_database(),to_regnamespace('lx_source')""").fetchone(),
                             (name, None))
            db.execute("""CREATE SCHEMA lx_source;
                CREATE TABLE lx_source.product_day_batch(
                    store_id text, sid bigint, profile_id text, report_day date, capture_id text,
                    manifest_sha256 text, first_seen timestamptz, last_seen timestamptz,
                    sealed_at timestamptz, row_count bigint, tool_id text, status text);
                CREATE TABLE lx_source.term_batch(LIKE lx_source.product_day_batch);
                CREATE TABLE lx_source.product_day_item(
                    store_id text,capture_id text,ad_type text,campaign_id text,group_id text,
                    ad_id text,child_asin text,impressions bigint,clicks bigint,spends numeric,
                    orders bigint,ad_units bigint,sales numeric);
                CREATE TABLE lx_source.term_item(
                    store_id text,capture_id text,ad_type text,campaign_id text,group_id text,
                    impressions bigint,clicks bigint,cost numeric,orders bigint,units bigint,sales numeric)
                """)
            for table, source, count in (("product_day", pair._PRODUCT, 4), ("term", pair._TERMS, 3)):
                _, cap, sha, lo, hi, *_ = self.one.data[source][DAY]
                db.execute(f"""INSERT INTO lx_source.{table}_batch VALUES
                        (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'ad_campaign_product_report','checked')""",
                           (*SCOPE, DAY, cap, sha, lo, hi, hi, count))
                for i in range(count):
                    # A high-spending unauthorized sibling group must never affect counts or sums.
                    gid = GID if i < 2 else "999" if i == 2 else other
                    args = (SCOPE[0], cap, "SP", CID, gid)
                    if table == "product_day":
                        args += (str(500+i), OTHER if i == 1 else CHILD)
                    args += (14, 2, D("999.99") if i == 2 else D("1.010000000000000001"), 1, 2,
                             None if i == 1 else D("0"))
                    db.execute(f"INSERT INTO lx_source.{table}_item VALUES("+",".join(["%s"]*len(args))+")", args)
            def result():
                return groups.read(db, self.ctx, SCOPE, self.products, self.selected, self.report, DAY, 1)
            data = result()
            self.assertEqual(data["total"], 2)
            for item in data["items"]:
                gid = item["group_id"]
                selected = dict(self.selected)
                if gid == other:
                    cap, sha, stamp, _, _ = selected[DAY]
                    selected[DAY] = (cap, sha, stamp, 0, "empty")
                    self.assertEqual(item["terms"]["status"], "no_record")
                else:
                    self.assertIsNone(item["product"]["values"]["sales"])
                    self.assertEqual(item["terms"]["values"]["cost"], D("2.020000000000000002"))
                with patch.dict(self.products["product"], campaign_id=CID, ad_group_id=gid):
                    expected, = pair.compare(db, self.ctx, PROFILE, [DAY], self.products, selected,
                                             CID, gid)["days"]
                for key in ("shared", "product", "terms"):
                    self.assertEqual(item[key], expected[key])
            for statement in ("UPDATE lx_source.product_day_item SET child_asin='OUTSIDE'",
                              "UPDATE lx_source.term_item SET group_id='999'",
                              "UPDATE lx_source.term_batch SET row_count=7"):
                with self.subTest(sql=statement), db.transaction(force_rollback=True):
                    db.execute(statement)
                    with self.assertRaises(InvalidEvidence):
                        result()

    def test_native_products_use_one_build_and_never_return_an_unselected_group(self):
        self.one.native_gap()
        self.report = report(self.ctx)
        with patch.object(groups.native, "build", wraps=groups.native.build) as build:
            result = groups.read(self.one.db, self.ctx, SCOPE, self.products, {}, self.report, DAY, 1)
        self.assertEqual(build.call_count, 1)
        item, = result["items"]
        self.assertEqual(item["product"]["values"]["cost"], D("1.272310000000000001"))
        self.assertEqual(item["terms"], pair._blank("missing"))


class NativeDay(TestCase):
    def test_native_counts_split_by_authorized_group_only_and_keep_default_window(self):
        fixture = words.NativeTerms()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        parent, child = next((p, c) for p in focus.PARENTS for c in focus.members(p) if c == words.CHILD)
        fixture.products["product"].update(parent_asin=parent, child_asin=child)
        extra_key = words.PRIOR, words.CID, "93000"
        fixture.products["links"][extra_key] = words.LINK
        selected, overlay, proof = fixture.read()
        fixture.products.update(comparison_batches={}, common_terms={}, native_terms=selected,
                                group_rows=overlay, native_proof=proof)
        ref = fixture.products["refs"][words.PRIOR]
        head = {words.PRIOR:dict(capture_id=ref.batch_id, last_seen=ref.received_at, row_count=ref.rows)}
        metrics = dict(zip(pair._FIELDS, one.VALUES))
        facts = [(d, c, g, None, None, metrics) for d, c, g in fixture.products["links"]]
        costs = {(words.PRIOR, child):[("openapi", str(i), c, g, metrics["cost"]) for i, (_, c, g) in enumerate(
            fixture.products["links"])]}
        def read():
            with patch.object(groups.native, "build", return_value=(head, facts, costs)) as build:
                result = groups.read(fixture, fixture.ctx, words.SCOPE, fixture.products, selected,
                                     report(fixture.ctx), words.PRIOR, 1)
                build.assert_called_once()
                return result
        result = read()
        by_gid = {r["group_id"]: r for r in result["items"]}
        self.assertEqual(by_gid[words.GID]["terms"]["values"]["sales"], D("38.9898"))
        self.assertEqual(by_gid[extra_key[2]]["terms"]["status"], "no_record")
        self.assertNotIn(words.WORD, str(result))
        with patch.dict(fixture.products, group_rows=[overlay[0], overlay[0]]), self.assertRaises(InvalidEvidence):
            read()
        altered = deepcopy(overlay)
        altered[1] = (*altered[1][:7], extra_key[2], *altered[1][8:])
        with patch.dict(fixture.products, group_rows=altered), self.assertRaises(InvalidEvidence):
            read()
