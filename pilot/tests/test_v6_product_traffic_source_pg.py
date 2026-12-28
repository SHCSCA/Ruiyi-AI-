"""Rollback-only evidence for a single child's traffic in a pinned publication.

The existing fixtures guard an empty local test_* database, use synthetic raw
envelopes and roll back all DDL and records. No provider or live DSN is used.
"""
from datetime import datetime, timedelta
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import patch

from psycopg import sql

import test_v6_focus_schema as demo
import test_v6_product_review_trail_pg as approval
import test_v6_product_rolling_trail_pg as rolling
import test_v6_recheck_retry_pg as retry
import v6_focus as focus
import v6_focus_capture as capture
import v6_focus_release as publication
import v6_manual_review_store as manual
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import days, manifest_hash
from v6_store import canonical, _product_reference, PRODUCT_FIELDS


DAY, SECOND = rolling.DAY, rolling.SECOND
FIRST, LIVE = rolling.FIRST, rolling.BUSINESS
CHILD, SIBLING = rolling.CHILD, rolling.OTHER
SCOPE = retry.SCOPE
PACKET = retry.packet
KEYS = {"sessions", "sessions_mobile", "sessions_total", "page_views", "page_views_mobile",
        "page_views_total", "cvr", "volume_cvr", "ad_cvr", "order_items", "volume",
        "ad_order_quantity", "clicks"}


def traffic(total):
    return dict(sessions=total-4, sessions_mobile=4, sessions_total=total,
                page_views=total+5, page_views_mobile=7, page_views_total=total+12,
                cvr=Decimal(2)/total, volume_cvr=Decimal(4)/total, ad_cvr=Decimal("0.25"),
                order_items=2, volume=4, ad_order_quantity=1, clicks=4)


def packet(spend, *, short=False, mcp=False):
    payload = json.loads(PACKET(spend, short=short))["data"]
    for row in payload["list"]:
        child = row["asins"][0]["asin"]
        # sessions, page_views and cvr are original wire names. Older
        # projections only saw sessions_browser, page_views_browser and
        # unit_session_percentage. Never synthesize new fields from aliases.
        total = 100 if spend == 3 else (20*spend if child == CHILD else 50)
        row.update({key: str(v) for key, v in traffic(total).items()})
    doc = dict(success=True, code=1, data=dict(data=payload)) if mcp else dict(code=0, data=payload)
    return canonical(doc).encode()


class ProductTrafficSourcePG(TestCase):
    def setup_fixture(self, cls=rolling.ProductRollingTrailPG):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.db = case.db
        self.db.execute("""CREATE TABLE v6.ods_record(
            batch_id text, page_no int, row_no int, raw_payload jsonb,
            PRIMARY KEY(batch_id,page_no,row_no))""")
        return case

    def read(self, ctx, start, end, child=CHILD):
        import v6_product_traffic_source as source
        with patch.multiple(source, DATABASE=self.db.info.dbname, bound=lambda db: SCOPE), \
             patch.multiple(focus, active=lambda: True, independent=lambda: True):
            records = source.read(self.db, ctx, start, end, child)
        self.assertIsInstance(records, list)
        self.assertEqual([r["day"] for r in records], days(start, end))
        for r in records:
            self.assertEqual(set(r), {"day", "source", "received_at", "values"})
            self.assertIn(r["source"], ("openapi", "mcp"))
            self.assertIsInstance(r["received_at"], datetime)
            self.assertIsNotNone(r["received_at"].utcoffset())
            self.assertLessEqual(r["received_at"], ctx["published"])
            self.assertEqual(set(r["values"]), KEYS)
            self.assertTrue(all(x is None or type(x) in (Decimal, int) for x in r["values"].values()))
        return records

    def legacy(self):
        # demo._fixtures seeds the legacy day on page two, including a
        # second scope with duplicate identifiers. Bind only its actual rows.
        rows = {r["asins"][0]["asin"]: r for r in json.loads(packet(1))["data"]["list"]}
        for n, (_, child) in enumerate(demo.PAIRS, 1):
            row = rows[child]
            row.update(sid=demo.SID, report_date=str(FIRST), price_list=[dict(sid=demo.SID, seller_sku=child)])
            self.db.execute("INSERT INTO v6.ods_record VALUES(%s,2,%s,%s::jsonb)",
                            (demo.ARCHIVE, n, canonical(row)))
        projected = ",".join(f"{column}=nullif(o.raw_payload->>'{wire}','')::numeric"
                             for wire, column in PRODUCT_FIELDS.items())
        changed = self.db.execute(f"""UPDATE v6.dwd_product_performance_daily d
            SET raw_payload=CASE WHEN d.child_asin=%s THEN {_product_reference('o.raw_payload')}
                                 ELSE o.raw_payload END, {projected}
            FROM v6.ods_record o
            WHERE d.batch_id=o.batch_id AND d.scope_id=%s AND d.page_no=o.page_no AND d.row_no=o.row_no""",
            (CHILD, demo.LEGACY))
        self.assertEqual(changed.rowcount, 28)

    def test_rolling_pointer_preserves_repeated_pacific_hour_and_rejects_corruption(self):
        case = self.setup_fixture()
        with patch.object(rolling, "packet", side_effect=lambda n=1, other=1: packet(n)):
            first = case.publish(None, 0, 1)
            pointer = case.publish(first, 0, 2, original=first["batches"][LIVE])
            later = case.publish(pointer, 0, 3, child=2)
        a, = self.read(first, LIVE, LIVE)
        b, = self.read(pointer, LIVE, LIVE)
        c, = self.read(later, LIVE, LIVE)
        self.assertEqual(a["values"], traffic(20))
        self.assertEqual(b["values"], a["values"])
        self.assertEqual(c["values"], traffic(40))
        self.assertEqual([(x["received_at"].astimezone(PT).hour,
                           x["received_at"].astimezone(PT).fold) for x in (a,b)], [(1,0),(1,1)])
        self.assertEqual(b["received_at"], pointer["product_received_at"])
        self.assertEqual(self.read(later, LIVE, LIVE, SIBLING)[0]["values"], traffic(50))
        for target in (first, pointer):
            with self.subTest(version=target["release_id"]), self.db.transaction(force_rollback=True):
                self.assertEqual(self.db.execute("UPDATE lx_source.receipt SET content=%s WHERE receipt_id=%s",
                    (b"damaged original", target["batches"][LIVE])).rowcount, 1)
                with self.assertRaises(InvalidEvidence):
                    self.read(pointer, LIVE-2*DAY, LIVE)
                self.assertEqual(self.read(later, LIVE, LIVE), [c])

    def test_legacy_full_copy_and_digest_bind_the_original_position(self):
        case = self.setup_fixture()
        self.legacy()
        with patch.object(rolling, "packet", return_value=packet(1)):
            ctx = case.publish(None, 0, 5)
        for child, total in ((CHILD,20), (SIBLING,50)):
            old, = self.read(ctx, FIRST, FIRST, child)
            self.assertEqual((old["source"],old["received_at"],old["values"]),
                             ("openapi",demo.OLD_AT,traffic(total)))
            n = next(i for i, pair in enumerate(demo.PAIRS,1) if pair[1] == child)
            with self.db.transaction(force_rollback=True):
                self.assertEqual(self.db.execute("""UPDATE v6.ods_record
                         SET raw_payload=raw_payload || '{"cvr":"0.99"}'::jsonb
                         WHERE batch_id=%s AND page_no=2 AND row_no=%s""",(demo.ARCHIVE,n)).rowcount,1)
                with self.assertRaises(InvalidEvidence):
                    self.read(ctx, FIRST, LIVE, child)

    def test_full_year_mixes_legacy_two_envelopes_and_an_intraday_tail(self):
        case = self.setup_fixture()
        self.legacy()
        # All days are synthetic. Decode one unlabelled payload per source
        # then use the normal receipt and projection writers for each date.
        last = FIRST+364*DAY
        latest = bounds(last)[0]+timedelta(hours=9)
        self.db.execute(sql.SQL("ALTER TABLE v6.focus_origin ALTER COLUMN verified_at SET DEFAULT {}")
                        .format(sql.Literal(latest + SECOND)))
        mapping = {FIRST:demo.ARCHIVE}
        projected, observations = {}, {}
        for i, day in enumerate(days(FIRST+DAY, last),1):
            is_mcp = i % 13 == 0
            origin = capture.MCP_ORIGIN if is_mcp else capture.OPENAPI_ORIGIN
            at = latest if day == last else bounds(day)[1]+timedelta(hours=1)
            attrs = capture._attrs(SCOPE, day, case.legacy, at, None, origin=origin)
            if origin not in projected:
                raw = packet(2 if is_mcp else 1, mcp=is_mcp)
                _, rows = capture._decode(SCOPE,day,attrs["query"],raw,origin,projected=True)
                projected[origin] = raw, rows
            raw, rows = projected[origin]
            key, added = capture.receipt(self.db,demo.STORE,origin,capture._OBJECTS[origin],at,raw,attrs)
            self.assertTrue(added)
            publication._store_rows(self.db,SCOPE,day,key,demo.SCOPE,at,rows)
            mapping[day] = key
            case.clocks[key] = at
            observations[day] = ("mcp" if is_mcp else "openapi", at, traffic(40 if is_mcp else 20))
        ctx = case.manifest(None,last,latest+3*SECOND,mapping)
        result = self.read(ctx,FIRST,last)
        self.assertEqual(len(result),365)
        observations[FIRST] = ("openapi",demo.OLD_AT,traffic(20))
        for row in result:
            self.assertEqual((row["source"],row["received_at"],row["values"]),observations[row["day"]])
        with self.db.transaction(force_rollback=True):
            self.assertEqual(self.db.execute("UPDATE lx_source.receipt SET content=%s WHERE receipt_id=%s",
                (b"invalid MCP body", mapping[FIRST+13*DAY])).rowcount, 1)
            with self.assertRaises(InvalidEvidence):
                self.read(ctx,FIRST+12*DAY,FIRST+14*DAY)

    def test_pinned_scope_dates_and_manifest_cannot_be_crossed(self):
        case = self.setup_fixture()
        with patch.object(rolling, "packet", return_value=packet(1)):
            earlier = case.publish(None, 0, 1)
            later = case.publish(earlier, 0, 2)
        replaced = dict(earlier,batches=later["batches"])
        forged = dict(replaced,manifest_sha256=manifest_hash(
            "preview",demo.STORE,demo.SCOPE,later["batches"]))
        for ctx, start, end, child in (
                (earlier, LIVE, LIVE, "B0ZZZZZZZZ"), (earlier, LIVE, LIVE, rolling.PARENT),
                (earlier, FIRST-DAY, LIVE, CHILD), (earlier, LIVE, LIVE+DAY, CHILD),
                (earlier, LIVE, LIVE-DAY, CHILD), (replaced, LIVE, LIVE, CHILD),
                (forged, LIVE, LIVE, CHILD), (dict(earlier, sid=1234), LIVE, LIVE, CHILD),
                (dict(earlier,published=later["published"]), LIVE, LIVE, CHILD)):
            with self.subTest(start=start,end=end,child=child), self.assertRaises(InvalidEvidence):
                self.read(ctx,start,end,child)

    def test_omitted_browser_counts_and_rates_do_not_become_zeros(self):
        case = self.setup_fixture()
        raw = json.loads(packet(1))
        target, = [item for item in raw["data"]["list"] if item["asins"][0]["asin"] == CHILD]
        target.pop("cvr")
        target.pop("page_views")
        target.update(clicks="0", ad_order_quantity="0", ad_cvr=None)
        with patch.object(rolling, "packet", return_value=canonical(raw).encode()):
            ctx = case.publish(None, 0, 5)
        record, = self.read(ctx,LIVE,LIVE)
        self.assertEqual(record["values"],dict(traffic(20), cvr=None, page_views=None,
                                               clicks=0, ad_order_quantity=0, ad_cvr=None))

    def test_two_partial_approvals_leave_other_children_on_their_own_clock(self):
        with patch.object(retry, "packet", side_effect=packet):
            case = self.setup_fixture(approval.ProductTrailPG)
            day = case.day
            initial = case.seed
            original, = self.read(initial,day,day,CHILD)
            sibling, = self.read(initial,day,day,SIBLING)
            self.assertEqual(original["values"],traffic(20))
            self.assertEqual(sibling["values"],traffic(50))
            job, token = case.preview(initial, {CHILD:2})
            manual.confirm(self.db,initial,approval.USER,job,token)
            self.assertEqual(self.read(initial,day,day,CHILD),[original])
            first = case.publish(initial,job)
            revised, = self.read(first,day,day,CHILD)
            self.assertEqual(revised["values"],traffic(40))
            self.assertGreater(revised["received_at"],original["received_at"])
            self.assertEqual(self.read(first,day,day,SIBLING),[sibling])
            job, token = case.preview(first, {SIBLING:3})
            manual.confirm(self.db,first,approval.USER,job,token)
            second = case.publish(first,job)
            self.assertEqual(self.read(second,day,day,CHILD),[revised])
            self.assertEqual(self.read(initial,day,day,CHILD),[original])
            self.assertEqual(self.read(first,day,day,SIBLING),[sibling])
            latest, = self.read(second,day,day,SIBLING)
            self.assertEqual(latest["values"],traffic(100))
            self.assertGreater(latest["received_at"],revised["received_at"])
            self.assertEqual(self.read(second,day,day,approval.OTHER),
                             self.read(initial,day,day,approval.OTHER))
            with self.db.transaction(force_rollback=True):
                self.assertEqual(self.db.execute("UPDATE lx_source.receipt SET content=%s WHERE receipt_id=%s",
                    (b"damaged sibling predecessor", first["batches"][day])).rowcount, 1)
                with self.assertRaises(InvalidEvidence):
                    self.read(second,day,day,CHILD)
