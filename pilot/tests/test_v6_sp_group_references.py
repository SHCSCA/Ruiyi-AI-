"""Offline fixtures and an optional, local rollback-only PostgreSQL test."""
from dataclasses import astuple, replace
from datetime import timedelta
from decimal import Decimal as D
import os
from unittest import TestCase
from unittest.mock import patch

from lx_collect_routes import Job, PATHS
from lx_contract import V3_VERSION
import v6_ad_routes as ads
import v6_focus as focus
import v6_group_archive as archive
from v6_metrics import InvalidEvidence, VERSION
from v6_release import manifest_hash
import v6_sp_group_references as refs
from v6_store import canonical, connect, digest, scope_of
from test_v6_focus_schema import _target
from test_v6_native_terms import SCOPE, SHOP, SID, PROFILE, CID, GID, PRIOR, TODAY, NOW, CHILD

OTHER = next(x for x in sorted(focus.CHILDREN) if x != CHILD)
LINKS = {(PRIOR, CID, GID): ([CHILD, OTHER], [CHILD])}
VERSION_ID = VERSION + "+" + V3_VERSION


def item(ep, day=PRIOR, obj=234, **changes):
    row = dict(profile_id=int(PROFILE), campaign_id=int(CID), ad_group_id=int(GID),
               report_date=str(day), impressions=11, clicks=2, cost="1.005",
               sales=987, orders=88, units=99, same_sales_7d=777)
    if ep == 7:
        row.update(keyword_id=obj, keyword_text="private term", match_type="exact")
    if ep == 8:
        row.update(target_id=obj, targeting_expression="private target", targeting_type="manual")
    for w in (1, 7, 14, 30):
        row.update({f"sales_{w}d": f"{w}.0001", f"orders_{w}d": w, f"units_{w}d": w+1})
    return dict(row, **changes)


class References(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus, "independent", return_value=True))
        self.enterContext(patch.object(archive, "bound", return_value=SCOPE))
        self.ctx = dict(store_id=SHOP, sid=SID, stage="preview", release_kind="focus", published=NOW,
                        first=PRIOR, last=TODAY, release_id=focus.MIN_RELEASE+4, scope_id=focus.data_scope(SID),
                        batches={PRIOR:digest("old"), TODAY:digest("live")})
        self.ctx["manifest_sha256"] = manifest_hash("preview", SHOP, self.ctx["scope_id"], self.ctx["batches"])
        self.q = ads.Scope(PRIOR, TODAY, PROFILE, CID, GID, SHOP, self.ctx["release_id"])
        self.headers, self.pages, self.records, self.calls = [], {}, {}, []

    def add(self, ep, rows=None, day=PRIOR, at=NOW, **changes):
        job = Job(ep, SID, str(day), PROFILE)
        scope = dict(scope_of(job.path, job.filters), profile_id=PROFILE)
        bid = digest(str(ep)+":"+str(len(self.headers)))
        if rows is None:
            rows = [item(ep, day)]
        n = len(rows)
        b = ads.Candidate(bid, job.path, digest(canonical(scope)), scope, SID, "USD", VERSION_ID,
                          at, "response", "captured" if n else "empty", True, n, n, 1, False)
        self.headers.append((replace(b, **changes), day))
        self.pages[bid] = [(bid, 1, job.request(1000, 1, 0, None), n, n, at, n, n, True)]
        self.records[bid] = [(bid, 1, i, row) for i, row in enumerate(rows, 1)]
        return bid

    def execute(self, sql, args):
        self.calls.append((sql, args))
        if sql == refs._HEADERS:
            self.assertEqual(args, (SHOP, SID, [PATHS[i] for i in (5, 7, 8)], args[3], NOW, NOW))
            return [astuple(b) for b, day in self.headers if day == args[3] and b.received_at <= NOW]
        if sql == refs._PAGES:
            self.assertEqual(args[0], PROFILE)
            return [p for bid in args[-1] for p in self.pages[bid]]
        self.assertEqual(sql, refs._ROWS)
        self.assertEqual(args[1:], (PROFILE, CID, GID))
        return [(bid, p, n, canonical(row)) for bid in args[0] for _, p, n, row in self.records[bid]
                if (str(row["profile_id"]), str(row["campaign_id"]), str(row["ad_group_id"])) == args[1:]]

    def read(self, day=PRIOR, links=LINKS, **changes):
        return refs.read(self, self.ctx, replace(self.q, **changes), day, links)

    def test_whole_group_selected_window_and_independent_ids(self):
        self.add(5)
        bid = self.add(7, [item(7), item(7, obj=235, cost=D("0.01")), item(7, ad_group_id=111)])
        self.add(8)
        pins = set()
        for w in (1, 7, 14, 30):
            sides, pin = self.read(window=w)
            self.assertEqual(pin, self.read(window=w)[1])
            pins.add(pin)
            self.assertNotIn("private", str(sides))
            for role, n in (("group",1), ("keyword",2), ("target",1)):
                s = sides[role]
                self.assertEqual((s["status"], s["rows"], s["received_at"]), ("ready", n, NOW))
                self.assertEqual(s["values"], dict(impressions=11*n, clicks=2*n, orders=w*n,
                    units=(w+1)*n, cost=D("1.015" if n == 2 else "1.005"), sales=n*D(f"{w}.0001")))
        self.assertEqual(len(pins), 4)
        self.assertNotIn(self.read(links={(PRIOR,CID,GID):([CHILD],[CHILD])})[1], pins)
        self.assertNotIn(self.read(end=PRIOR)[1], pins)
        self.records[bid][0][-1]["keyword_text"] = "changed"
        self.assertNotIn(self.read()[1], pins)

    def test_authorization_before_source_lookup(self):
        for opts in (dict(links={}), dict(links={(TODAY,CID,GID):([CHILD],[CHILD])}),
                     dict(links={(PRIOR,CID,GID):([CHILD, "outside"],[CHILD])}),
                     dict(links={(PRIOR,CID,GID):([CHILD],[OTHER])}), dict(ad_type="SB"),
                     dict(store_id="other"), dict(profile_id="42"), dict(campaign_id="99"),
                     dict(release_id=self.q.release_id+1), dict(window=True), dict(window=9), dict(start=TODAY)):
            with self.subTest(opts=opts), self.assertRaises(InvalidEvidence):
                self.read(**opts)
        self.assertEqual(self.calls, [])

    def test_empty_missing_unmatched_and_explicit_zero(self):
        self.add(7, [])
        self.add(8, [item(8, ad_group_id=987)])
        sides, _ = self.read()
        self.assertEqual([s["status"] for s in sides.values()], ["missing","empty","no_record"])
        self.assertTrue(all(s["values"] is None for s in sides.values()))
        self.add(5, [item(5, cost=0, sales_7d="0")])
        side = self.read()[0]["group"]
        self.assertEqual((side["status"], side["values"]["sales"]), ("ready", D(0)))

    def test_field_missing_cannot_use_default_or_partial_sum(self):
        row = item(7, units_7d=None)
        row.pop("sales_7d")
        self.add(7, [item(7, obj=1), row])
        values = self.read()[0]["keyword"]["values"]
        self.assertEqual((values["sales"], values["units"], values["orders"]), (None, None, 14))

    def test_duplicate_conflicting_rows_quarantine_only_their_own_side(self):
        for ep in (5, 7, 8):
            self.add(ep, [item(ep), item(ep, cost="99")])
        self.assertTrue(all(s == refs._blank("unavailable") for s in self.read()[0].values()))
        self.headers.pop()
        self.add(8)
        self.assertEqual(self.read()[0]["target"]["status"], "ready")

    def test_aliases_overflow_bad_identity_and_nonfinite_fields_fail_closed(self):
        bid = self.add(8)
        for change in (dict(profileId="90"), dict(sid=89), dict(currency="EUR"), dict(target_id=True),
                       dict(targetId=17), dict(targeting_expression=[]), dict(report_date=str(TODAY)),
                       dict(cost="-0.1"), dict(sales_7d="NaN"), dict(units_7d=2**53), dict(orders_7d=True)):
            with self.subTest(change=change), patch.dict(self.records[bid][0][-1], change):
                self.assertEqual(self.read()[0]["target"], refs._blank("unavailable"))

    def test_no_fallback_after_tie_invalid_latest_page_or_extracted_source(self):
        self.add(5)
        self.add(5)
        self.add(7, at=NOW-timedelta(hours=1))
        self.add(7, source="extracted")
        bid = self.add(8)
        self.pages[bid][0] = (*self.pages[bid][0][:6], 0, 0, False)
        sides, _ = self.read()
        self.assertTrue(all(s["status"] == "unavailable" for s in sides.values()))
        self.assertNotIn(refs._ROWS, [sql for sql, _ in self.calls])

    def test_two_pages_check_offsets_times_and_positions(self):
        bid = self.add(7, [item(7), item(7,obj=235)], pages=2)
        req = self.pages[bid][0][2]
        early = NOW-timedelta(minutes=1)
        self.pages[bid] = [(bid, 1, dict(req,offset=0), 2, 1, early, 1, 1, True),
                           (bid, 2, dict(req,offset=1), 2, 1, NOW, 1, 1, True)]
        self.records[bid][1] = (bid, 2, 1, item(7,obj=235))
        self.assertEqual(self.read()[0]["keyword"]["rows"], 2)
        with patch.dict(self.pages[bid][1][2], offset=0):
            self.assertEqual(self.read()[0]["keyword"]["status"], "unavailable")
        self.records[bid][1] = (bid, 2, 2, item(7,obj=235))
        self.assertEqual(self.read()[0]["keyword"]["status"], "unavailable")

    def test_invalid_headers_or_extra_damaged_page_never_reach_group_rows(self):
        for changes in (dict(scope_id=digest("wrong")), dict(currency="CAD"), dict(verified=False),
                        dict(version="unknown"), dict(blocking=True), dict(expected=3), dict(state="partial")):
            with self.subTest(changes=changes):
                self.headers.clear()
                self.add(5, **changes)
                self.assertEqual(self.read()[0]["group"]["status"], "unavailable")
        bid = self.add(7)
        self.pages[bid].append((bid, 2, {}, 0, 1, NOW, 0, 0, False))
        self.assertEqual(self.read()[0]["keyword"]["status"], "unavailable")
        self.assertNotIn(refs._ROWS, [sql for sql, _ in self.calls])

    def test_intraday_and_previous_unclosed_reports_are_distinct(self):
        self.add(5, day=TODAY)
        self.add(5, at=NOW-timedelta(days=1))
        side = self.read(TODAY, {(TODAY,CID,GID):([CHILD],[CHILD])})[0]["group"]
        self.assertEqual(side["status"], "intraday")
        self.assertEqual(self.read()[0]["group"]["status"], "unavailable")

    def test_isolated_pg_ods_scoping_and_page_integrity(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires isolated test database")
        name = _target(dsn)
        self.add(5)
        kw = self.add(7, [item(7), item(7, ad_group_id=991)])
        self.add(8, [])
        with connect(dsn) as db, db.transaction(force_rollback=True):
            self.assertEqual(db.execute("SELECT current_database(),to_regnamespace('v6')").fetchone(), (name,None))
            db.execute("""CREATE SCHEMA v6;
                CREATE TABLE v6.sys_batch(batch_id text,endpoint text,scope_id text,scope jsonb,sid bigint,
                  currency text,contract_version text,received_at timestamptz,source_kind text,state text,
                  verified_at timestamptz,expected_rows bigint,received_rows bigint,page_count integer,
                  issues jsonb,first_day date,last_day date,store_id text);
                CREATE TABLE v6.ods_response(batch_id text,page_no int,request jsonb,total bigint,
                  row_count bigint,observed_at timestamptz);
                CREATE TABLE v6.ods_record(batch_id text,page_no int,row_no int,raw_payload jsonb)""")
            for b, d in self.headers:
                db.execute("""INSERT INTO v6.sys_batch VALUES(%s,%s,%s,%s::jsonb,%s,'USD',%s,%s,
                    'response',%s,%s,%s,%s,1,'{"blocking":[]}',%s,%s,%s)""",
                    (b.batch_id,b.endpoint,b.scope_id,canonical(b.scope),SID,b.version,NOW,b.state,
                     NOW,b.expected,b.received,d,d,SHOP))
                for bid, p, req, n, size, at, *_ in self.pages[b.batch_id]:
                    db.execute("INSERT INTO v6.ods_response VALUES(%s,%s,%s::jsonb,%s,%s,%s)",
                               (bid,p,canonical(req),n,size,at))
                for bid, p, n, row in self.records[b.batch_id]:
                    db.execute("INSERT INTO v6.ods_record VALUES(%s,%s,%s,%s::jsonb)", (bid,p,n,canonical(row)))
            def result():
                return refs.read(db, self.ctx, self.q, PRIOR, LINKS)
            self.assertEqual(result(), self.read())
            db.execute("UPDATE v6.ods_record SET raw_payload=raw_payload||%s::jsonb WHERE batch_id=%s AND row_no=2",
                       (canonical({"ad_group_id":int(GID),"cost":"3"}),kw))
            self.assertEqual(result()[0]["keyword"]["status"], "unavailable")
            db.execute("UPDATE v6.ods_response SET total=20")
            self.assertTrue(all(s["status"] == "unavailable" for s in result()[0].values()))
