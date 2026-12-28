"""R03. Synthetic receipts and a transactional stand-in, without a database or network."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from test_v6_focus_openapi import DAY, SCOPE, SID, document
import v6_focus as focus
from v6_focus_recheck import FIELDS
import v6_manual_review_routes as routes
import v6_manual_review_store as store
import v6_manual_review_worker as worker
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical, digest


NOW = datetime(2026, 12, 28, 10, 30, tzinfo=PT)
TODAY = NOW.date()
DAYS = (DAY, DAY + timedelta(days=1))
PARENT = min(focus.PARENTS)
FAMILY = sorted(focus.members(PARENT))
CHILD = FAMILY[0]
OUTSIDE = min(focus.CHILDREN - set(FAMILY))


def business(rows):
    return [{k: row[k] for k in FIELDS} for row in rows]


class ManualRevision(TestCase):
    def setUp(self):
        self.db = MagicMock(closed=False)
        self.db.execute.side_effect = self.execute
        self.db.transaction.side_effect = self.transaction
        self.transactions = []
        self.observations = []
        self.staged = {}
        self.written = {}
        self.corrupt = None
        self.new = None
        self.base = dict(store_id=SCOPE[0], sid=SID, scope_id=focus.data_scope(SID),
                         release_id=focus.MIN_RELEASE + 10, last=TODAY, product_received_at=NOW,
                         batches={d: digest(str(d)) for d in (*DAYS, TODAY)})
        # A later, unrelated hourly publication must be preserved in the new version.
        self.head = dict(self.base, release_id=self.base["release_id"] + 1,
                         batches={**self.base["batches"], TODAY: digest("new hour")})
        self.enterContext(patch.object(store, "_time", return_value=NOW))
        self.enterContext(patch.object(store, "_dates", side_effect=lambda *_: self.entries))
        self.enterContext(patch.object(store, "_load", side_effect=lambda *a, **kw: self.item))
        self.enterContext(patch.object(store, "head", side_effect=self.read_head))
        self.enterContext(patch.object(worker.pub, "head", side_effect=self.read_head))
        self.enterContext(patch.object(worker.job, "bound", return_value=SCOPE))
        self.enterContext(patch.object(worker.cap, "_capacity"))
        self.enterContext(patch.object(worker.pub, "_verify_dates"))
        self.enterContext(patch.object(worker, "_rows", side_effect=self.read_rows))
        self.enterContext(patch.object(worker.pub, "_store_rows", side_effect=self.save))
        self.insert = self.enterContext(patch.object(worker, "_new_manifest", side_effect=self.manifest))
        self.prepare()

    def prepare(self, family=False, first_unchanged=False):
        self.item = dict(job_id=digest("job"), username="admin", store_id=SCOPE[0], sid=SID,
                         scope_id=self.base["scope_id"], state="confirmed", first_day=DAYS[0],
                         last_day=DAYS[-1], created_at=NOW-timedelta(hours=1),
                         expires_at=NOW+timedelta(hours=1), base_release_id=self.base["release_id"],
                         reason=None, result_release_id=None, child_asin=None if family else CHILD,
                         parent_asin=PARENT if family else None)
        subjects = store.members(self.item)
        # Include one unchanged member of a reviewed family. Its label and
        # provenance must be inherited even though the receipt includes it.
        changed = set(FAMILY[:-1]) if family else {CHILD}
        sample = document()
        _, rows = worker.api.decode(SCOPE, DAY, worker.api.query(SID, DAY), canonical(sample).encode())
        self.before = business(rows)
        for row in self.before:
            if row["child_asin"] in changed:
                row["clicks"] = 1
        self.labels = {c: dict(item_name="old "+c, _lx_ref_v1=digest(c)) for c in focus.CHILDREN}
        subset = [r for r in sample["data"]["list"] if r["asins"][0]["asin"] in subjects]
        raw = canonical(dict(code=0, data=dict(total=len(subset), list=subset))).encode()
        sha = digest(raw)
        self.receipts, self.entries = {}, []
        for day in DAYS:
            old = self.base["batches"][day]
            query = worker.api.manual_query(SID, day, **worker.selection(self.item))
            attrs = worker._attrs(self.item, day, old, query)
            origin, name = worker.cap.OPENAPI_ORIGIN, worker.PERFORMANCE
            key = digest(canonical([SCOPE[0], origin, name, sha, attrs]))
            self.receipts[key] = (raw, sha, origin, name, attrs, NOW)
            fields = {c: {"clicks": [1, 0]} for c in changed}
            if first_unchanged and day == DAY:
                fields, key = {}, None
            self.entries.append((day, old, sha, key, fields, NOW))
        self.item["token"] = store.signature(self.item, self.entries)

    @contextmanager
    def transaction(self):
        self.transactions.append("begin")
        try:
            yield
        except Exception:
            self.transactions.append("rollback")
            self.staged.clear()
            self.new = None
            raise
        else:
            self.transactions.append("commit")
            self.written.update(self.staged)

    def execute(self, query, params=()):
        if "pg_try_advisory" in query or "pg_advisory_unlock" in query or "to_regclass" in query:
            return SimpleNamespace(fetchone=lambda: (True,))
        if "FROM lx_source.receipt" in query:
            return SimpleNamespace(fetchone=lambda: self.receipts[params[1]])
        if "SELECT child_asin,raw_payload" in query:
            return self.labels.items()
        if "WITH boundary AS" in query:
            return self.observations
        if "SET state='applied'" in query:
            self.assertEqual(params, (self.new["release_id"], self.item["job_id"], self.item["token"]))
            return SimpleNamespace(rowcount=1)
        self.fail("Unexpected statement: " + query)

    def read_head(self, db, ctx, release_id=None):
        if release_id == self.base["release_id"]:
            return self.base
        return self.head if release_id is not None else self.new or self.head

    def read_rows(self, db, ctx, day):
        if ctx is self.new:
            return business(self.staged[day])
        return deepcopy(self.before)

    def save(self, db, scope, day, key, scope_id, at, rows):
        self.assertEqual(self.transactions, ["begin"])
        self.staged[day] = deepcopy(rows)
        if day == DAYS[1] and self.corrupt:
            self.corrupt({row["child_asin"]: row for row in self.staged[day]})

    def manifest(self, db, prior, mapping):
        self.assertIs(prior, self.head)
        self.new = dict(prior, release_id=prior["release_id"] + 1, batches=mapping)
        return self.new["release_id"]

    def publish(self):
        return worker._round(self.db, SCOPE, self.base, self.item)

    def check_success(self):
        self.assertEqual(self.publish()["status"], "applied")
        self.assertEqual(self.transactions, ["begin", "commit"])
        self.assertEqual(set(self.written), set(DAYS))
        self.insert.assert_called_once()
        self.assertEqual(self.new["batches"][TODAY], self.head["batches"][TODAY])
        before = {r["child_asin"]: r for r in self.before}
        for day, old, _, key, approved, _ in self.entries:
            self.assertEqual(self.new["batches"][day], key)
            self.assertEqual(len(self.written[day]), 28)
            for row in self.written[day]:
                child, meta = row["child_asin"], row["raw_payload"]
                if child in approved:
                    self.assertEqual(row["clicks"], 0)
                    self.assertIn("_review_source_row", meta)
                    self.assertNotIn("_prior_batch", meta)
                else:
                    self.assertEqual(business([row])[0], before[child])
                    self.assertEqual(meta["_prior_batch"], old)
                    self.assertEqual(meta["item_name"], self.labels[child]["item_name"])
                    self.assertEqual(meta["_focus_row_sha256"], digest(child))
                    self.assertNotIn("_review_source_row", meta)

    def test_single_child_with_new_hourly_head(self):
        self.check_success()

    def test_family_with_unchanged_sibling_and_other_families(self):
        self.prepare(family=True)
        self.check_success()

    def test_corrupt_second_day_aborts_entire_manual_batch(self):
        for corrupt in (lambda rows: rows[OUTSIDE].update(spend=1),
                        lambda rows: rows[FAMILY[-1]]["seller_skus"].reverse(),
                        lambda rows: rows[CHILD].update(clicks=2)):
            with self.subTest(corrupt=corrupt):
                self.transactions.clear()
                self.prepare(family=True)
                self.corrupt = corrupt
                with self.assertRaisesRegex(InvalidEvidence, "manual_review_changed"):
                    self.publish()
                self.assertEqual(self.transactions, ["begin", "rollback"])
                self.assertFalse(self.written)
                self.assertIsNone(self.new)

    def test_sealed_out_of_scope_change_cannot_be_approved(self):
        self.entries[1][4][OUTSIDE] = {"clicks": [2, 0]}
        self.item["token"] = store.signature(self.item, self.entries)
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_changed"):
            self.publish()
        self.insert.assert_not_called()
        self.assertFalse(self.staged)

    def stale(self, reason):
        self.item["state"] = "preview"
        hidden = store.get(self.db, self.head, "admin", self.item["job_id"])
        self.assertEqual((hidden["state"], hidden["token"], hidden["changes"], hidden["reason"]),
                         ("expired", None, [], reason))
        with patch.object(routes, "connect") as connect, patch.object(routes, "_context", return_value=self.head):
            connect.return_value.__enter__.return_value = self.db
            with self.assertRaises(HTTPException) as rejected:
                routes._serve("confirm", "admin", self.item["job_id"], self.item["token"])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(rejected.exception.headers["X-Review-Conflict"], "stale-preview")
        self.assertIn("重新复核", rejected.exception.detail)
        # The same conflict may first appear while an approval is queued.
        self.item["state"] = "confirmed"
        with self.assertRaisesRegex(InvalidEvidence, "manual_review_changed"):
            self.publish()
        self.insert.assert_not_called()
        self.assertFalse(self.written)

    def test_stale_changed_day_rejected_before_and_after_confirmation(self):
        self.head["batches"][DAYS[1]] = digest("other release")
        self.stale("manual_review_changed")

    def test_previously_unchanged_closed_day_is_part_of_the_snapshot(self):
        self.prepare(first_unchanged=True)
        self.head["batches"][DAY] = digest("new evidence")
        self.stale("manual_review_changed")

    def test_newer_conflicting_observation_even_without_a_batch_change(self):
        self.observations = [(self.entries[0][4][CHILD], None)]
        self.stale("manual_review_superseded")
