"""Single-product history on the rollback-only automatic and manual review fixtures.

No live reader, application account or service DSN. CalendarHistoryPG validates a
disposable local test_* database and uses a simulated product feed for every job.
"""
import json
from datetime import datetime
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import test_v6_calendar_history_pg as history
import test_v6_focus_recheck_schema as ledger
import test_v6_focus_schema as demo
import test_v6_recheck_retry_pg as retry
import v6_focus as focus
import v6_focus_calendar as calendar
import v6_focus_recheck as auto
import v6_manual_review_store as manual
import v6_manual_review_worker as worker
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical, digest


DAY = history.DAY
USER = "qa_reviewer"
PARENT = next(p for p in sorted(focus.PARENTS) if len(focus.members(p)) >= 2)
CHILD, SIBLING = sorted(focus.members(PARENT))[:2]
OTHER = next(c for p, c in demo.PAIRS if p != PARENT)
KEYS = ("amount", "spend", "ad_sales_amount", "acos", "tacos", "roas")


def sample(selected, amounts):
    """Real manual wire envelope. Some selected children may be unchanged."""
    rows = []
    for spend in sorted(set(amounts.values())):
        for r in json.loads(retry.packet(spend))["data"]["list"]:
            if amounts.get(r["asins"][0]["asin"]) == spend:
                rows.append(r)
    assert {r["asins"][0]["asin"] for r in rows} == set(selected)
    return canonical(dict(code=0, data=dict(list=rows, total=len(rows)))).encode()


class ProductTrailPG(TestCase):
    def setUp(self):
        self.case = history.CalendarHistoryPG()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.db = self.case.db
        self.today = self.case.today
        self.day = self.today - 8*DAY
        self.seed = self.case.original

    def read(self, ctx, day, child=CHILD, status="ready"):
        from v6_product_review_trail import read
        # Only the local host identity differs from deployment. In particular
        # we exercise the real history view, manifest chain and raw receipts.
        with patch.object(calendar, "DATABASE", self.case.name), \
             patch.object(calendar, "bound", return_value=retry.SCOPE), \
             patch.object(focus, "active", return_value=True), \
             patch.object(focus, "independent", return_value=True):
            result = read(self.db, ctx, day, child)
        self.assertEqual(set(result), {"status", "items"})
        self.assertEqual(result["status"], status)
        items = result["items"]
        if status != "ready":
            self.assertEqual(items, [])
            return items
        self.assertTrue(items)
        self.assertNotRegex(str(items), r"qa_reviewer|source_sha256|receipt_id|raw_payload|job_id|prior_batch_id|SKU [AB]")
        for asin in focus.CHILDREN | focus.PARENTS:
            self.assertNotIn(asin, str(items))
        for item in items:
            self.assertEqual(set(item), {"checkpoint", "run_day", "checked_at", "from_id", "to_id",
                                        "before_published_at", "after_published_at", "fields", "before", "after"})
            self.assertEqual(item["run_day"], self.today)
            self.assertIsInstance(item["checked_at"], datetime)
            self.assertEqual(item["checked_at"].astimezone(PT).date(), self.today)
            self.assertLessEqual(item["checked_at"], ctx["published"])
            self.assertLessEqual(item["from_id"], item["to_id"])
            self.assertLessEqual(item["to_id"], ctx["release_id"])
            for key, version in (("before_published_at", "from_id"), ("after_published_at", "to_id")):
                stamp, = self.db.execute("SELECT published_at FROM v6.focus_manifest WHERE release_id=%s",
                                         (item[version],)).fetchone()
                self.assertEqual(item[key], stamp)
                self.assertLessEqual(stamp, ctx["published"])
            at, = self.db.execute("""SELECT checked_at FROM v6.focus_review_history
                    WHERE report_date=%s AND checkpoint=%s AND prior_release_id=%s AND release_id=%s""",
                    (day, item["checkpoint"], item["from_id"], item["to_id"])).fetchone()
            self.assertEqual(item["checked_at"], at)
            for data in (item["before"], item["after"]):
                self.assertEqual(set(data), set(KEYS))
                for k in KEYS:
                    self.assertIsInstance(data[k], str)
                    self.assertTrue(Decimal(data[k]).is_finite())
            changes = {f["key"]: f for f in item["fields"]}
            self.assertEqual(len(changes), len(item["fields"]))
            for key, field in changes.items():
                self.assertEqual(set(field), {"key", "label", "unit", "before", "after"})
                self.assertEqual(field["label"], calendar._LABELS[key])
            for k in KEYS:
                old, new = item["before"][k], item["after"][k]
                self.assertEqual(k in changes, Decimal(old) != Decimal(new))
                if k in changes:
                    self.assertEqual((changes[k]["before"], changes[k]["after"]), (old, new))
        return items

    def published(self, version=None):
        return auto.publication.head(self.db, self.case.fixture.legacy, version)

    def automatic(self):
        self.assertEqual(auto.run(self.db)["status"], "partial")
        return self.case.fixture.check_ledger([3, 8, 30, 60])

    def preview(self, ctx, amounts, *, parent=None):
        selection = dict(parent=parent, child=None if parent else next(iter(amounts)))
        self.db.execute("SET CONSTRAINTS ALL DEFERRED")
        job = manual.create(self.db, ctx, USER, first=self.day, last=self.day, **selection)["job_id"]
        task = worker._next(self.db, ctx)
        self.assertEqual(task["job_id"], job)
        raw = sample(manual.members(task), amounts)
        request = auto.api.manual_query(demo.SID, self.day, **selection)
        worker._save_day(self.db, retry.SCOPE, ctx, task, self.day, manual._time(self.db), request, raw)
        self.db.execute("SET CONSTRAINTS ALL IMMEDIATE")
        self.assertEqual(worker._seal(self.db, task), "preview")
        return job, manual.get(self.db, ctx, USER, job)["token"]

    def publish(self, ctx, job):
        task = worker._next(self.db, ctx)
        self.assertEqual((task["job_id"], task["state"]), (job, "confirmed"))
        version = worker._publish(self.db, retry.SCOPE, ctx, task)
        return self.published(version)

    def values(self, row, before, after):
        for side, n in (("before", before), ("after", after)):
            self.assertEqual([Decimal(row[side][k]) for k in KEYS], [100*n, n, 5*n, 20, 1, 5])
        fields = {f["key"] for f in row["fields"]}
        if before != after:
            self.assertEqual(fields, {"amount", "spend", "ad_sales_amount", "ads_sp_cost", "ads_sp_sales"})
        else:
            self.assertEqual(fields, set())

    def test_same_day_automation_then_approvals_keep_versions_and_child_scope(self):
        base = self.automatic()
        self.read(self.seed, self.day, status="empty")
        initial = self.read(base, self.day)
        self.assertEqual([r["checkpoint"] for r in initial], [8])
        self.values(initial[0], 1, 8)
        job, token = self.preview(base, {CHILD: 9})
        self.assertEqual(self.read(base, self.day), initial)
        # The rolling day changes while this preview is pending. Its later
        # publication is the immediate predecessor, not the preview's base.
        intervening = self.published(self.case.next_version(base))
        manual.confirm(self.db, intervening, USER, job, token)
        self.assertEqual(self.read(intervening, self.day), initial)
        approved = self.publish(intervening, job)
        one = self.read(approved, self.day)
        self.assertEqual([r["checkpoint"] for r in one], [-1, 8])
        self.assertEqual(one[1:], initial)
        self.assertEqual((one[0]["from_id"], one[0]["to_id"]),
                         (intervening["release_id"], approved["release_id"]))
        self.assertLess(one[0]["checked_at"], one[0]["before_published_at"])
        self.values(one[0], 8, 9)
        self.assertEqual(self.read(approved, self.day, SIBLING), initial)
        job, token = self.preview(approved, {SIBLING: 11})
        manual.confirm(self.db, approved, USER, job, token)
        latest = self.publish(approved, job)
        self.assertEqual(self.read(latest, self.day), one)
        sibling = self.read(latest, self.day, SIBLING)
        self.assertEqual([r["checkpoint"] for r in sibling], [-1, 8])
        self.values(sibling[0], 8, 11)
        self.assertEqual(self.read(latest, self.day, OTHER), initial)
        self.assertEqual(self.read(base, self.day), initial)
        self.assertEqual(self.read(approved, self.day, SIBLING), initial)
        # Tamper only with the test receipt inside a rolled-back savepoint.
        with self.db.transaction(force_rollback=True):
            self.assertEqual(self.db.execute("UPDATE lx_source.receipt SET content=%s WHERE receipt_id=%s",
                (b"damaged test receipt", latest["batches"][self.day])).rowcount, 1)
            self.read(latest, self.day, SIBLING, "unverified")
            self.assertEqual(self.read(approved, self.day), one)
        self.assertEqual(self.read(latest, self.day), one)

    def test_cancelled_preview_and_unchanged_sibling_inside_approved_family(self):
        job, _ = self.preview(self.seed, {CHILD: 6})
        manual.cancel(self.db, self.seed, USER, job)
        self.read(self.seed, self.day, status="empty")
        amounts = dict.fromkeys(focus.members(PARENT), 1)
        amounts[CHILD] = 4
        job, token = self.preview(self.seed, amounts, parent=PARENT)
        manual.confirm(self.db, self.seed, USER, job, token)
        self.read(self.seed, self.day, status="empty")
        current = self.publish(self.seed, job)
        chosen, = self.read(current, self.day)
        self.assertEqual(chosen["checkpoint"], -1)
        self.values(chosen, 1, 4)
        included, = self.read(current, self.day, SIBLING)
        self.assertEqual(included["fields"], [])
        self.values(included, 1, 1)
        self.read(current, self.day, OTHER, "empty")
        self.read(self.seed, self.day, status="empty")

    def test_unchanged_cutoff_fork_failed_day_scope_and_corrupt_automatic_original(self):
        ctx = self.automatic()
        self.read(ctx, self.today-15*DAY, status="empty")  # 27/28, never published
        for age in (0, 1, 2):
            self.read(ctx, self.today-age*DAY, status="empty")
        for day, child in ((self.today+DAY, CHILD), (ctx["first"]-DAY, CHILD),
                           (self.day, PARENT), (self.day, "B0ZZZZZZZZ")):
            with self.subTest(day=day, child=child), self.assertRaises(InvalidEvidence):
                self.read(ctx, day, child)
        stable = self.today-30*DAY
        unchanged, = self.read(ctx, stable)
        self.assertEqual(unchanged["checkpoint"], 30)
        self.assertEqual(unchanged["from_id"], unchanged["to_id"])
        self.values(unchanged, 1, 1)
        prior = self.published(unchanged["to_id"])
        self.assertGreater(unchanged["checked_at"], prior["published"])
        self.read(prior, stable, status="empty")
        fork = self.published(self.case.next_version(self.seed))
        self.assertGreater(fork["release_id"], ctx["release_id"])
        self.assertEqual(fork["batches"][stable], ctx["batches"][stable])
        self.read(fork, stable, status="empty")
        self.read(fork, self.day, status="empty")
        self.assertEqual(self.read(ctx, stable), [unchanged])
        with self.db.transaction(force_rollback=True):
            self.assertEqual(self.db.execute("UPDATE lx_source.receipt SET content=%s WHERE receipt_id=%s",
                (b"damaged test receipt", ctx["batches"][self.day])).rowcount, 1)
            self.read(ctx, self.day, status="unverified")
            self.assertEqual(self.read(ctx, stable), [unchanged])
        legacy, = self.read(ctx, self.today-60*DAY)
        self.assertEqual(legacy["checkpoint"], 60)
        self.assertEqual([Decimal(legacy["before"][k]) for k in KEYS], [10, 1, 5, 20, 10, 5])
        self.assertEqual([Decimal(legacy["after"][k]) for k in KEYS], [6000, 60, 300, 20, 1, 5])

    def test_special_check_is_separate_from_automatic_and_requires_a_published_cutoff(self):
        ctx = self.automatic()
        day = self.today-30*DAY
        version, batch = ctx["release_id"], ctx["batches"][day]
        self.db.execute(ledger.INSERT, (*retry.SCOPE[:2], demo.SCOPE, day, 0, self.today,
            manual._time(self.db), version, version, batch, batch, digest(retry.packet(1)), "{}"))
        self.assertEqual([r["checkpoint"] for r in self.read(ctx, day)], [30])
        later = self.published(self.case.next_version(ctx))
        items = self.read(later, day)
        self.assertEqual([r["checkpoint"] for r in items], [0, 30])
        self.values(items[0], 1, 1)
