"""Rollback-only checks for published automatic review history.

Use the real focus schema, release chain, automatic worker and manual queue.
The synthetic provider never opens a network connection. The calendar must
derive evidence from PostgreSQL even when the latest manifest is a fork.
"""
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
import os
from unittest import TestCase
from unittest.mock import patch

import test_v6_focus_schema as demo
import test_v6_focus_recheck_schema as record
import test_v6_recheck_retry_pg as retry
import v6_focus as focus
import v6_focus_recheck as auto
import v6_focus_recheck_rules as rules
import v6_focus_calendar as calendar
import v6_manual_release_schema as manual_views
import v6_manual_review_schema as manual_schema
import v6_manual_review_store as manual
import v6_manual_review_worker as worker
from v6_metrics import PT
from v6_store import canonical, digest


DAY = timedelta(days=1)
MONEY = ("amount", "spend", "ad_sales_amount")


class CalendarHistoryPG(TestCase):
    def setUp(self):
        dsn = os.getenv("RUIYI_V6_INTEGRATION_DSN")
        if not dsn:
            self.skipTest("requires an empty local disposable test_* PostgreSQL database")
        self.name = demo._target(dsn)
        # This fixture checks both namespaces before setup, opens an outer
        # force_rollback transaction, then verifies teardown after rollback.
        self.fixture = retry.RecheckRetryPG()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.db = self.fixture.db
        self.today = self.fixture.today
        self.original = self.fixture.original
        # Replay the pre-cutover schedule including a real legacy no-change
        # record. The current worker never writes one. These tests exercise
        # immutable historical branches, not the active scheduler policy.
        self.enterContext(patch.object(rules, "CHECKPOINTS", retry.AGES))
        self.enterContext(patch.object(auto, "CHECKPOINTS", retry.AGES))
        self.enterContext(patch.object(calendar, "ROLLING_FROM", date.max))
        apply = auto._apply

        def historical(db, scope, legacy, prior, selected, observations, started, now):
            result = apply(db, scope, legacy, prior, selected, observations, started, now)
            day = self.today-30*DAY
            if day in selected:
                self.assertEqual(result["status"], "reviewed")
                version, batch = prior["release_id"], prior["batches"][day]
                obs = observations[day]
                db.execute(record.INSERT, (*scope[:2], prior["scope_id"], day, 30, self.today, obs.at,
                           version, version, batch, batch, digest(obs.raw), "{}"))
            return result

        self.enterContext(patch.object(auto, "_apply", historical))
        self.db.execute(f"""
            ALTER TABLE lx_source.receipt ADD CONSTRAINT receipt_origin_check
                CHECK ({manual_schema.ORIGIN_CHECK});
            CREATE TABLE v6.sys_accounts(username text PRIMARY KEY, role text, active boolean);
            INSERT INTO v6.sys_accounts VALUES ('qa_reviewer','admin',true)""")
        manual_schema.install(self.db, role=None)
        manual_views.install(self.db, role=None)

    def read(self, ctx, day=None):
        import v6_focus_calendar as calendar
        requested = self.today if day is None else day
        # Only substitute the live host identity. In particular, do not stub
        # head(), _verify_dates(), _rows(), the ancestor CTE or any view.
        with patch.object(calendar, "DATABASE", self.name), \
             patch.object(calendar, "bound", return_value=retry.SCOPE), \
             patch.object(focus, "active", return_value=True), \
             patch.object(focus, "independent", return_value=True):
            data = calendar.read(self.db, ctx, requested)
        self.assertEqual(data["run_day"], requested)
        self.assertEqual(data["first_day"], max(ctx["first"] + 3*DAY, ctx["last"] - 364*DAY))
        self.assertEqual(data["last_day"], ctx["last"])
        self.assertEqual(data["run_days"], sorted(set(data["run_days"]), reverse=True))
        items = {row["checkpoint"]: row for row in data["items"]}
        self.assertEqual(len(data["items"]), 5)
        self.assertEqual(set(items), set(retry.AGES))
        for checkpoint, row in items.items():
            self.assertEqual(row["day"], requested - checkpoint*DAY)
            if row["status"] not in ("revised","unchanged"):
                self.assertTrue({"products","before_published_at","after_published_at"}.isdisjoint(row))
                continue
            self.assertEqual([p["child_asin"] for p in row["products"]], sorted(focus.CHILDREN))
            self.assertEqual({(p["parent_asin"],p["child_asin"]) for p in row["products"]},set(demo.PAIRS))
            for key,version in (("before_published_at","from_id"),("after_published_at","to_id")):
                actual=self.db.execute("SELECT published_at FROM v6.focus_manifest WHERE release_id=%s",
                                       (row[version],)).fetchone()[0]
                self.assertEqual(row[key],actual)
                self.assertLessEqual(actual,ctx["published"])
            fields={change["child_asin"]:{f["key"]:f for f in change["fields"]}
                    for change in row["changes"]}
            for p in row["products"]:
                a,b=p["before"],p["after"]
                self.assertEqual(set(a),set(b))
                self.assertEqual(set(a),{*MONEY,"order_items","volume","clicks","ad_order_quantity",
                                         "ads_sales_volume_quantity","acos","tacos","roas"})
                changed=fields.get(p["child_asin"],{})
                for k in a:
                    if k in changed:
                        self.assertEqual((a[k],b[k]),(changed[k]["before"],changed[k]["after"]))
                    elif a[k] is None:
                        self.assertIsNone(b[k])
                    else:
                        self.assertEqual(Decimal(a[k]),Decimal(b[k]))
            for k in MONEY:
                self.assertEqual(Decimal(row["net"][k]),sum(Decimal(p["after"][k])-Decimal(p["before"][k])
                                                           for p in row["products"]))
        self.assertNotRegex(str(data), r"qa_reviewer|source_sha256|receipt_id|raw_payload|job_id|prior_batch_id")
        return data["run_days"], items

    def expect_waiting(self, ctx, row):
        local = ctx["published"].astimezone(PT)
        self.assertEqual(row["status"], "scheduled" if local.time() < time(18, 35) else "pending")
        self.assertEqual(row["changes"], [])
        self.assertIsNone(row["net"])
        self.assertIsNone(row["checked_at"])

    def next_version(self, base):
        # A real publication must change a daily batch. Refresh one of the two
        # rolling closed days so historical review batches remain untouched.
        day=self.today-DAY
        at=auto.cap._clock(self.db)
        raw=retry.packet(2)
        attrs=auto.cap._attrs(retry.SCOPE,day,self.fixture.legacy,at,None,origin=auto.cap.OPENAPI_ORIGIN)
        key,added=auto.cap.receipt(self.db,demo.STORE,auto.cap.OPENAPI_ORIGIN,auto.PERFORMANCE,at,raw,attrs)
        self.assertTrue(added)
        _,rows=auto.api.decode(retry.SCOPE,day,auto.api.query(demo.SID,day),raw)
        auto.publication._store_rows(self.db,retry.SCOPE,day,key,demo.SCOPE,at,rows)
        return auto._new_manifest(self.db,base,{**base["batches"],day:key})

    def test_incomplete_day_retries_do_not_rewrite_prior_versions(self):
        result = auto.run(self.db)
        self.assertEqual(result["status"], "partial")
        partial = self.fixture.check_ledger([3, 8, 30, 60])
        # A single failed date does not suppress successful observations.
        seen, slots = self.read(partial)
        self.assertEqual(seen, [self.today])
        self.expect_waiting(partial, slots[15])
        self.assertEqual(slots[60]["status"], "revised")
        self.assertEqual(slots[60]["day"], self.original["first"])
        self.assertEqual(len(slots[60]["changes"]), 28)
        for product in slots[60]["products"]:
            before,after=product["before"],product["after"]
            self.assertIsNone(before["clicks"])
            self.assertEqual(after["clicks"],"0")
            self.assertEqual([Decimal(before[k]) for k in ("acos","tacos","roas")],[20,10,5])
            self.assertEqual([Decimal(after[k]) for k in ("acos","tacos","roas")],[20,1,5])
        # The source also contains an out-of-scope legacy row and a second
        # scope. Neither is allowed to contribute to the totals.
        self.assertEqual([Decimal(slots[60]["net"][k]) for k in MONEY],
                         [28*(6000-10), 28*(60-1), 28*(300-5)])
        self.assertNotIn("B0ZZZZZZZZ", str(slots))
        for k in (3, 8):
            row = slots[k]
            self.assertEqual(row["status"], "revised")
            self.assertEqual({(c["parent_asin"], c["child_asin"]) for c in row["changes"]}, set(demo.PAIRS))
            self.assertEqual(len(row["changes"]), 28)
            self.assertTrue(all(type(row["net"][name]) is str for name in MONEY))
            self.assertEqual([Decimal(row["net"][name]) for name in MONEY],
                             [28*(k-1)*scale for scale in (100, 1, 5)])
            self.assertIsInstance(row["checked_at"], datetime)
            self.assertEqual(row["checked_at"].astimezone(PT).date(), self.today)
            for change in row["changes"]:
                fields = {v["key"]:v for v in change["fields"]}
                self.assertEqual(len(fields), len(change["fields"]))
                self.assertTrue(fields["spend"]["label"])
                self.assertTrue(fields["spend"]["unit"])
                self.assertEqual([Decimal(fields["spend"][n]) for n in ("before","after")], [1,k])
        self.assertEqual(slots[3]["from_id"], self.original["release_id"])
        self.assertEqual(slots[3]["to_id"], slots[8]["from_id"])
        # The unchanged review has no new manifest. It is checked after
        # D+8's publication, so a later version must first expose the result.
        unchanged = slots[30]
        self.assertEqual(unchanged["status"], "unchanged")
        self.assertEqual(unchanged["from_id"], unchanged["to_id"])
        self.assertEqual(unchanged["to_id"], slots[8]["to_id"])
        self.assertEqual(unchanged["changes"], [])
        self.assertTrue(all(p["before"]==p["after"] for p in unchanged["products"]))
        self.assertEqual(unchanged["before_published_at"],unchanged["after_published_at"])
        self.assertGreater(unchanged["checked_at"],unchanged["after_published_at"])
        self.assertTrue(all(Decimal(unchanged["net"][k]) == 0 for k in MONEY))
        prior = auto.publication.head(self.db, self.fixture.legacy, unchanged["to_id"])
        self.assertGreater(unchanged["checked_at"], prior["published"])
        self.expect_waiting(prior, self.read(prior)[1][30])
        self.assertEqual(auto.run(self.db)["status"], "revised")
        complete = self.fixture.check_ledger([3, 8, 30, 60, 15])
        final = self.read(complete)[1]
        self.assertEqual(final[15]["status"], "revised")
        self.assertEqual(self.read(partial), (seen, slots))
        self.assertEqual(self.read(self.original)[0], [])
        # An unusable original must not reveal any of the revised amounts or
        # force the other four days to disappear. Only damage the test copy.
        key = complete["batches"][self.today - 15*DAY]
        with self.db.transaction(force_rollback=True):
            self.assertEqual(self.db.execute(
                "UPDATE lx_source.receipt SET content=%s WHERE receipt_id=%s",
                (b"damaged test receipt", key)).rowcount, 1)
            unavailable = self.read(complete)[1]
            self.assertEqual(unavailable[15]["status"], "unverified")
            self.assertEqual(unavailable[15]["changes"], [])
            self.assertIsNone(unavailable[15]["net"])
            for k in (3, 8, 30, 60):
                self.assertEqual(unavailable[k], final[k])
        self.assertEqual(self.fixture.requests, [3, 8, 15, 30, 60, 15])

    def test_unrelated_branch_cannot_claim_changed_or_unchanged_results(self):
        auto.run(self.db)
        current = self.fixture.check_ledger([3, 8, 30, 60])
        branch = self.next_version(self.original)
        self.assertGreater(branch, current["release_id"])
        fork = auto.publication.head(self.db, self.fixture.legacy, branch)
        self.assertGreater(fork["published"], current["published"])
        # On D+30 the fork has exactly the same batch as the checked branch.
        self.assertEqual(fork["batches"][self.today-30*DAY], current["batches"][self.today-30*DAY])
        runs, rows = self.read(fork)
        self.assertEqual(runs, [])
        for row in rows.values():
            self.expect_waiting(fork, row)
        self.assertEqual(self.read(current)[1][30]["status"], "unchanged")
        first = fork["first"] + 3*DAY
        earlier = self.read(fork, first)[1]
        self.assertEqual(earlier[3]["day"], fork["first"])
        for k in (8, 15, 30, 60):
            self.assertEqual(earlier[k]["status"], "outside")

    def test_pending_confirmed_and_applied_manual_reviews_are_not_automatic(self):
        day = self.today - 8*DAY
        child = demo.PAIRS[0][1]
        created = manual.create(self.db, self.original, "qa_reviewer", parent=None, child=child,
                                first=day, last=day)
        task = worker._next(self.db, self.original)
        params = auto.api.manual_query(demo.SID, day, parent=None, child=child)
        row, = [x for x in json.loads(retry.packet(9))["data"]["list"] if x["asins"][0]["asin"]==child]
        raw = canonical(dict(code=0, data=dict(list=[row], total=1))).encode()
        worker._save_day(self.db, retry.SCOPE, self.original, task, day, manual._time(self.db), params, raw)
        self.db.execute("SET CONSTRAINTS ALL IMMEDIATE")
        self.assertEqual(worker._seal(self.db, task), "preview")
        job = created["job_id"]
        preview = manual.get(self.db, self.original, "qa_reviewer", job)
        self.assertTrue(preview["changes"])
        self.assertEqual(self.read(self.original)[0], [])
        manual.confirm(self.db, self.original, "qa_reviewer", job, preview["token"])
        self.assertEqual(self.read(self.original)[0], [])
        approved = worker._next(self.db, self.original)
        worker._publish(self.db, retry.SCOPE, self.original, approved)
        head = auto.publication.head(self.db, self.fixture.legacy)
        self.assertNotEqual(head["batches"][day], self.original["batches"][day])
        self.assertEqual(self.db.execute("SELECT checkpoint FROM v6.focus_review_history").fetchall(), [(-1,)])
        # A special operator check (checkpoint 0) in the same run is not
        # one of the five scheduled checkpoints, even on a scheduled date.
        version, batch = head["release_id"], head["batches"][day]
        self.db.execute(record.INSERT, (*retry.SCOPE[:2], demo.SCOPE, day, 0, self.today,
            manual._time(self.db), version, version, batch, batch, digest("special review"), "{}"))
        next_id = self.next_version(head)
        head = auto.publication.head(self.db, self.fixture.legacy, next_id)
        runs, rows = self.read(head)
        self.assertEqual(runs, [])
        self.expect_waiting(head, rows[8])
