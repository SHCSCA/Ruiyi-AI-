"""Rollback-only rolling history checks on an empty local test_* database.

Use real receipt bytes, per-day projections and publication ancestry. The
synthetic clock goes through the two Pacific 01:00 hours and the D+3 handoff.
"""
from datetime import date, timedelta
from decimal import Decimal
import json
import os
from unittest import TestCase
from unittest.mock import patch

from psycopg import sql

import test_v6_focus_schema as demo
import test_v6_focus_recheck_schema as ledger
import test_v6_recheck_retry_pg as retry
import v6_focus as focus
import v6_focus_calendar as calendar
import v6_focus_capture as capture
import v6_focus_openapi as api
import v6_focus_recheck_rules as rules
import v6_focus_recheck_schema as automatic
import v6_focus_release as pub
import v6_manual_release_schema as manual_views
import v6_manual_review_schema as manual
from v6_metrics import InvalidEvidence, PT, PERFORMANCE, bounds
from v6_release import manifest_hash
from v6_store import canonical, connect, digest


DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)
BUSINESS = date(2025, 11, 2)
FIRST = BUSINESS - 3*DAY
PARENT, CHILD = demo.PAIRS[0]
OTHER = next(c for p, c in demo.PAIRS if p == PARENT and c != CHILD)
KEYS = ("amount", "spend", "ad_sales_amount", "acos", "tacos", "roas")


def packet(child=1, other=1):
    doc = json.loads(retry.packet(1))
    for row in doc["data"]["list"]:
        asin = row["asins"][0]["asin"]
        n = {CHILD:child, OTHER:other}.get(asin, 1)
        row.update(amount=str(100*n), spend=str(n), ads_sp_cost=str(n),
                   ad_sales_amount=str(5*n), ads_sp_sales=str(5*n))
    return canonical(doc).encode()


class ProductRollingTrailPG(TestCase):
    def setUp(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        name = demo._target(dsn)
        db = self.db = self.enterContext(connect(dsn))
        empty = "SELECT current_database(),to_regnamespace('v6'),to_regnamespace('lx_source')"
        self.assertEqual(db.execute(empty).fetchone(), (name, None, None))
        self.addCleanup(lambda:self.assertEqual(db.execute(empty).fetchone(), (name, None, None)))
        self.enterContext(db.transaction(force_rollback=True))
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        start = bounds(FIRST)[1] + SECOND
        self.enterContext(patch.multiple(demo, OLD=FIRST, OLD_AT=start))
        self.enterContext(patch.multiple(pub, FIRST=FIRST, EFFECTIVE=FIRST+DAY))
        self.enterContext(patch.multiple(calendar, DATABASE=name, bound=lambda db:retry.SCOPE))
        self.enterContext(patch.multiple(focus, active=lambda:True, independent=lambda:True))
        demo._fixtures(db)
        db.execute("""ALTER TABLE lx_source.receipt ADD COLUMN object_name text,
            ADD COLUMN content bytea, ADD COLUMN byte_sha256 text,
            ADD COLUMN received_at timestamptz DEFAULT clock_timestamp();
            CREATE TABLE v6.sys_accounts(username text PRIMARY KEY, role text, active boolean)""")
        db.execute(f"ALTER TABLE lx_source.receipt ADD CONSTRAINT receipt_origin_check CHECK ({manual.ORIGIN_CHECK})")
        demo.schema.install(db)
        automatic.install(db, role=None)
        manual.install(db, role=None)
        manual_views.install(db, role=None)
        self.legacy = dict(store_id=demo.STORE, sid=demo.SID, stage="preview", release_id=demo.ANCHOR_ID,
                           published=start+2*SECOND, batches={FIRST:demo.ARCHIVE})
        db.execute("""INSERT INTO v6.focus_origin
             (store_id,sid,scope_id,batch_id,report_date,legacy_release_id,legacy_scope,received_at,verified_at)
             VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
             (demo.STORE,demo.SID,demo.SCOPE,demo.ARCHIVE,FIRST,demo.ANCHOR_ID,demo.LEGACY,start,start+SECOND))
        self.clocks = {}
        self.contents = {}

    def observe(self, day, stamp, raw, original=None):
        # The fixture models an already sealed historical observation. Use a
        # transaction-local table default instead of rewriting immutable rows.
        self.db.execute(sql.SQL("ALTER TABLE v6.focus_origin ALTER COLUMN verified_at SET DEFAULT {}")
                        .format(sql.Literal(stamp + SECOND)))
        attrs = capture._attrs(retry.SCOPE,day,self.legacy,stamp,original,origin=capture.OPENAPI_ORIGIN)
        kind = capture._POINTER if original else PERFORMANCE
        body = canonical(dict(original=original)).encode() if original else raw
        if original:
            self.assertEqual(self.contents[original], raw)
        key,new = capture.receipt(self.db,demo.STORE,capture.OPENAPI_ORIGIN,kind,stamp,body,attrs)
        self.assertTrue(new)
        _,rows = api.decode(retry.SCOPE,day,attrs["query"],raw)
        pub._store_rows(self.db,retry.SCOPE,day,key,demo.SCOPE,stamp,rows)
        self.clocks[key],self.contents[key] = stamp,raw
        return key,rows

    def manifest(self, previous, tail, stamp, mapping):
        version, = self.db.execute("""INSERT INTO v6.focus_manifest
            (store_id,sid,scope_id,previous_id,legacy_release_id,first_day,effective_day,last_day,
             product_received_at,published_at,batches,manifest_sha256)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) RETURNING release_id""",
            (demo.STORE,demo.SID,demo.SCOPE,previous and previous["release_id"],demo.ANCHOR_ID,
             FIRST,FIRST+DAY,tail,self.clocks[mapping[tail]],stamp,
             canonical({str(d):v for d,v in mapping.items()}),
             manifest_hash("preview",demo.STORE,demo.SCOPE,mapping))).fetchone()
        return pub.head(self.db,self.legacy,version)

    def publish(self, previous, age, hour, *, child=1, other=1, original=None):
        tail = BUSINESS + age*DAY
        start = bounds(tail)[0] + timedelta(hours=hour,minutes=22)
        new = {}
        for offset in (2,1,0):
            day = tail - offset*DAY
            raw = packet(child,other) if day == BUSINESS else packet()
            new[day],_ = self.observe(day,start-offset*SECOND,raw,original if day==BUSINESS else None)
        old = previous["batches"] if previous else {FIRST:demo.ARCHIVE}
        mapping = pub._next(old,FIRST,tail,new)
        return self.manifest(previous,tail,start+3*SECOND,mapping)

    def read(self, ctx, child=CHILD, *, status="ready", day=BUSINESS):
        from v6_product_rolling_trail import read
        data = read(self.db,ctx,day,child)
        self.assertEqual(set(data), {"status","items"})
        self.assertEqual(data["status"],status)
        self.assertEqual(bool(data["items"]),status=="ready")
        self.assertNotRegex(str(data),r"receipt_id|batch_id|job_id|SKU [AB]|raw_payload|source_sha256")
        for asin in focus.CHILDREN | focus.PARENTS:
            self.assertNotIn(asin,str(data))
        return data["items"]

    def check_edge(self, item, left, right, old, new):
        self.assertEqual((item["from_id"],item["to_id"]), (left["release_id"],right["release_id"]))
        for side,ctx,n in (("before",left,old),("after",right,new)):
            self.assertEqual(item[side+"_published_at"],ctx["published"])
            self.assertEqual(item[side+"_received_at"],self.clocks[ctx["batches"][BUSINESS]])
            self.assertEqual(set(item[side]),set(KEYS))
            self.assertEqual([Decimal(item[side][k]) for k in KEYS],[100*n,n,5*n,20,1,5])
        self.assertEqual({f["key"] for f in item["fields"]},
                         {"amount","spend","ad_sales_amount","ads_sp_cost","ads_sp_sales"})

    def test_two_pacific_hours_and_prior_version_after_an_unrelated_replacement(self):
        first = self.publish(None,0,1)
        second = self.publish(first,0,2,child=2)
        third = self.publish(second,0,3,child=2,other=7)
        self.read(first,status="empty")
        one, = self.read(second)
        self.check_edge(one,first,second,1,2)
        a,b = [one[side+"_received_at"].astimezone(PT) for side in ("before","after")]
        self.assertEqual((a.hour,a.fold,b.hour,b.fold),(1,0,1,1))
        self.assertEqual(self.read(third),[one])
        sibling, = self.read(third,OTHER)
        self.check_edge(sibling,second,third,1,7)
        self.read(second,OTHER,status="empty")
        self.read(third,day=FIRST,status="empty")
        for day,child in ((BUSINESS+DAY,CHILD),(FIRST-DAY,CHILD),(BUSINESS,"B0ZZZZZZZZ")):
            with self.assertRaises(InvalidEvidence):
                self.read(third,child,day=day)

    def test_day_three_review_stays_separate_from_rolling_changes(self):
        first = self.publish(None,0,4)
        next_day = self.publish(first,1,3,child=2)
        later = self.publish(next_day,2,4,child=3)
        closed = self.publish(later,3,4)
        raw = packet(8)
        at = closed["published"]+timedelta(hours=1)
        receipt,rows = self.observe(BUSINESS,at,raw)
        initial = calendar._rows(self.db,closed,BUSINESS,closed["batches"][BUSINESS])
        delta = rules.compare(initial,rows)
        self.assertEqual(set(delta),{CHILD})
        revised = self.manifest(closed,closed["last"],at+3*SECOND,{**closed["batches"],BUSINESS:receipt})
        self.db.execute(ledger.INSERT,(*retry.SCOPE[:2],demo.SCOPE,BUSINESS,3,closed["last"],at,
            closed["release_id"],revised["release_id"],closed["batches"][BUSINESS],receipt,digest(raw),canonical(delta)))
        latest,earlier = self.read(revised)
        self.check_edge(latest,next_day,later,2,3)
        self.check_edge(earlier,first,next_day,1,2)
        self.assertEqual(self.read(later),[latest,earlier])
        self.assertEqual(self.read(next_day),[earlier])
        self.assertEqual(calendar._rolling_dates(self.db,revised,CHILD,BUSINESS,closed["last"]),[BUSINESS])
        self.assertEqual(calendar._rolling_dates(self.db,revised,OTHER,BUSINESS,closed["last"]),[])
        self.assertEqual(calendar._rolling_dates(self.db,first,CHILD,BUSINESS,BUSINESS),[])

    def test_early_revision_is_not_a_second_close_and_can_carry_into_d2(self):
        import v6_product_rolling_trail as rolling
        import v6_product_review_trail as review
        self.enterContext(patch.object(rolling, "ROLLING_FROM", BUSINESS+DAY))
        self.enterContext(patch.object(review, "ROLLING_FROM", BUSINESS+DAY))
        first = self.publish(None,0,4)
        closed = self.publish(first,1,3,child=2)
        at = closed["published"] + timedelta(hours=1)
        raw = packet(7)
        receipt,rows = self.observe(BUSINESS,at,raw)
        original = calendar._rows(self.db,closed,BUSINESS,closed["batches"][BUSINESS])
        changes = rules.compare(original,rows)
        revised = self.manifest(closed,closed["last"],at+3*SECOND,{**closed["batches"],BUSINESS:receipt})
        self.db.execute(ledger.INSERT, (*retry.SCOPE[:2],demo.SCOPE,BUSINESS,1,closed["last"],at,
            closed["release_id"],revised["release_id"],closed["batches"][BUSINESS],receipt,
            digest(raw),canonical(changes)))
        carried = revised["batches"].copy()
        next_day = BUSINESS + 2*DAY
        stamp = bounds(next_day)[0] + timedelta(minutes=22)
        for d in (BUSINESS+DAY, next_day):
            carried[d], _ = self.observe(d,stamp,packet())
        latest = self.manifest(revised,next_day,stamp+3*SECOND,carried)
        item, = self.read(latest)
        self.check_edge(item,first,closed,1,2)
        self.assertEqual(calendar._rolling_dates(self.db,latest,CHILD,BUSINESS,BUSINESS),[BUSINESS])
        change, = review.read(self.db, latest, BUSINESS, CHILD)["items"]
        self.assertEqual((change["checkpoint"], change["to_id"]), (1,revised["release_id"]))

    def test_index_excludes_other_products_and_other_forks(self):
        first=self.publish(None,0,1)
        owner=self.publish(first,0,2,child=2)
        sibling=self.publish(first,0,3,other=3)
        for ctx,kid,wanted in ((owner,CHILD,True),(owner,OTHER,False),(sibling,OTHER,True),(sibling,CHILD,False)):
            hints=calendar._rolling_dates(self.db,ctx,kid,BUSINESS,BUSINESS)
            self.assertEqual(hints,[BUSINESS] if wanted else [])
            detail=calendar._rolling_day(self.db,ctx,kid,BUSINESS,hints)
            self.assertEqual(detail["status"],"ready" if wanted else "empty")
        self.assertEqual(calendar._rolling_day(self.db,owner,CHILD,BUSINESS,[])["status"],"unverified")
        self.assertEqual(calendar._rolling_day(self.db,owner,OTHER,BUSINESS,[BUSINESS])["status"],"unverified")

    def test_pointer_reuses_only_the_validated_bytes_and_keeps_its_observation_time(self):
        first = self.publish(None,0,3)
        pointer = self.publish(first,0,4,original=first["batches"][BUSINESS])
        last = self.publish(pointer,0,5,child=4)
        self.read(pointer,status="empty")
        edge, = self.read(last)
        self.check_edge(edge,pointer,last,1,4)
        with self.db.transaction(force_rollback=True):
            self.db.execute("UPDATE lx_source.receipt SET content=%s WHERE receipt_id=%s",
                            (b"damaged original",first["batches"][BUSINESS]))
            self.read(last,status="unverified")
        self.assertEqual(self.read(last),[edge])

    def test_fork_and_invalid_receipt_do_not_return_a_partial_history(self):
        first = self.publish(None,0,1)
        branch = self.publish(first,0,2,child=5)
        sibling = self.publish(first,0,3,child=6)
        edge, = self.read(sibling)
        self.check_edge(edge,first,sibling,1,6)
        with self.db.transaction(force_rollback=True):
            self.db.execute("UPDATE lx_source.receipt SET content=%s WHERE receipt_id=%s",
                            (b"invalid branch",branch["batches"][BUSINESS]))
            self.assertEqual(self.read(sibling),[edge])
            self.read(branch,status="unverified")

    def test_predecessor_published_after_selected_version_breaks_the_chain(self):
        first = self.publish(None,0,1)
        future = self.publish(first,0,4,child=2)
        # Real FK, version numbering and manifest signature, but the issuer
        # claims a predecessor whose publication had not happened yet.
        impossible = self.publish(future,0,3,child=3)
        self.read(impossible,status="unverified")
        valid, = self.read(future)
        self.check_edge(valid,first,future,1,2)
