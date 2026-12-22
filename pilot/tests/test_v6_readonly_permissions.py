"""Offline checks for daily inspection under the restricted V6 application role."""
from datetime import date, timedelta
from decimal import Decimal
import unittest
from unittest.mock import MagicMock, patch

import v6_preferences as prefs
import v6_reconcile as reconcile
import v6_release as release
from v6_metrics import ADDITIVE, EXTRAS, RATIOS, InvalidEvidence, bounds
from v6_store import canonical, digest

DAY = date(2026, 11, 1)
TODAY = DAY + timedelta(days=1)
CLOSE = bounds(DAY)[1]
PUBLISHED = CLOSE + timedelta(minutes=30)
STORE = "fixture"
DOC = {"filters": {"sid":"17","summary_field":"asin"}}
SCOPE = digest(canonical(DOC))
BID = digest("selected")
PAIR = digest("second")
CHECK = digest("daily")
BINDINGS = {DAY:BID}
CTX = dict(stage="verified",store_id=STORE,sid=17,scope_id=SCOPE,release_id=12,
           batches=BINDINGS,closed_through=DAY,published=PUBLISHED)
RECEIPT = (BID,DAY,CLOSE,"response",1,DOC,1,CLOSE+timedelta(seconds=1))


def generated_proof():
    # Exercise the real daily producer. Its field names and result types are the read contract.
    source = MagicMock()
    row = ("synthetic", *[Decimal(1) for _ in (*ADDITIVE,*RATIOS,*EXTRAS)])
    later = CLOSE+timedelta(seconds=10)
    source.execute.return_value.fetchall.return_value = [
        (BID,SCOPE,DAY,1,"response",CLOSE,CLOSE,[]),(PAIR,SCOPE,DAY,1,"response",later,later,[])]
    source.execute.return_value.__iter__.return_value = [row]
    with patch.object(reconcile, "record") as write:
        reconcile.compare_repeated_day(source, STORE, BID, PAIR)
    _,_,_,kind,first,last,inputs,outcome,result = write.call_args.args
    assert (kind,first,last,inputs) == ("daily_recheck_v1",DAY,DAY,{"left":BID,"right":PAIR})
    return CHECK,outcome,result,True


def evidence():
    return {"meta": dict(store=STORE,scope_id=SCOPE,release_id=12,stage="verified",
        start=str(DAY),end=str(DAY),manifest_sha256=release.manifest_hash("verified",STORE,SCOPE,BINDINGS),
        dictionary="sample",captured_at=CLOSE.isoformat(),source_updated_at=None,
        currency="USD",timezone="America/Los_Angeles"),"total":{"observed_days":1}}


class ApplicationPermissions(unittest.TestCase):
    def test_read_and_acknowledge_published_daily_pair(self):
        proof = generated_proof()
        self.assertEqual(proof[1],"matched")
        self.assertEqual(proof[2]["fields"],[*ADDITIVE,*RATIOS,*EXTRAS])
        self.assertEqual(proof[2]["comparison_version"],reconcile.DAILY_COMPARISON)
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [RECEIPT]

        def prepare(existing):
            db.execute.return_value.fetchone.side_effect = [(1,0),(0,),(1,1,1,CLOSE,CLOSE),proof,existing]

        with patch.object(prefs,"current",return_value=CTX), patch.object(prefs,"_today",return_value=TODAY), \
                patch.object(prefs,"overview",return_value=evidence()):
            prepare(None)
            display = prefs.review(db,STORE,12,can_record=True)
            self.assertEqual(display["evidence"]["check_ids"],[CHECK])
            self.assertTrue(display["can_record"])
            self.assertFalse(any("INSERT" in c.args[0] for c in db.execute.call_args_list))
            prepare(("operator",PUBLISHED,display["revision"],display["evidence"]))
            receipt = prefs.review(db,STORE,12,can_record=True,actor="operator",expected=display["revision"])
        self.assertEqual(receipt["status"],"product_review_recorded")
        statements = [c.args[0] for c in db.execute.call_args_list]
        self.assertEqual(sum("INSERT INTO v6.sys_daily_inspection" in s for s in statements),1)
        self.assertEqual(sum("pg_advisory_xact_lock" in s for s in statements),1)
        self.assertFalse(any("FOR SHARE" in s or "FOR UPDATE" in s or "UPDATE v6." in s for s in statements))

    def test_single_day_cutoff_and_no_fallback_to_period(self):
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [RECEIPT]
        release.checked(db,STORE,SCOPE,BINDINGS,inspection=CTX)
        sql,args = db.execute.call_args.args
        self.assertIn("b.received_at<=b.verified_at AND b.verified_at<=%s",sql)
        self.assertEqual(args[-2:], (CTX["sid"],PUBLISHED))
        db.execute.return_value.fetchone.return_value = generated_proof()
        release.matched(db,STORE,SCOPE,BINDINGS,full_only=True,inspection=CTX)
        sql,args = db.execute.call_args.args
        for condition in ("c.checked_at<=%s", "b.verified_at<=c.checked_at", "b.received_at<=b.verified_at",
                          "b.source_kind='response'", "c.kind='daily_recheck_v1'", "count(*)=2",
                          "ORDER BY c.checked_at DESC,c.check_id DESC LIMIT 1", "c.inputs->>'stage'='verified'"):
            self.assertIn(condition,sql)
        self.assertNotIn("period_v1",sql)
        self.assertNotIn("outcome='matched'",sql)
        self.assertEqual(args[:6], (STORE,SCOPE,DAY,DAY,PUBLISHED,BID))
        self.assertEqual(args[-1],CLOSE)
        self.assertEqual(sql.count("%s"),len(args))

    def test_invalid_latest_control_never_uses_previous_success(self):
        db = MagicMock()
        key,state,valid,_ = generated_proof()
        for result in (None, (key,state,valid,False), (key,"different",valid,True),
                       (key,state,dict(valid,fields=list(ADDITIVE)),True),
                       (key,state,dict(valid,differences=[{}]),True),
                       (key,state,dict(valid,difference_count=1),True),
                       (key,state,dict(valid,rows=0),True)):
            db.execute.reset_mock()
            db.execute.return_value.fetchone.return_value = result
            with self.assertRaisesRegex(InvalidEvidence,"missing_exact_control"):
                release.matched(db,STORE,SCOPE,BINDINGS,full_only=True,inspection=CTX)
            db.execute.assert_called_once()

    def test_inspection_reads_pinned_legacy_scope_without_relabelling_it(self):
        db = MagicMock()
        key,state,result,ok = generated_proof()
        result.pop("comparison_version")
        result.pop("independent_responses")
        result.pop("placeholder_rows")
        result["fields"] = [*ADDITIVE,*RATIOS]
        result["control_totals"] = {k:result["control_totals"][k] for k in result["fields"]}
        db.execute.return_value.fetchone.return_value = (key,state,result,ok)
        self.assertEqual(release.matched(db,STORE,SCOPE,BINDINGS,full_only=True,inspection=CTX),{key})
        self.assertFalse(reconcile.daily_result_fields_valid(result))
        result["comparison_version"] = reconcile.DAILY_COMPARISON
        with self.assertRaisesRegex(InvalidEvidence,"missing_exact_control"):
            release.matched(db,STORE,SCOPE,BINDINGS,full_only=True,inspection=CTX)

    def test_missing_scope_or_cutoff_fails_before_read(self):
        db = MagicMock()
        for override in (dict(stage="preview"),dict(published=None),dict(store_id="elsewhere"),
                         dict(scope_id="another"),dict(batches={DAY:PAIR}),dict(closed_through=None)):
            ctx = dict(CTX, **override)
            with self.assertRaises(InvalidEvidence):
                release.checked(db,STORE,SCOPE,BINDINGS,inspection=ctx)
            with self.assertRaises(InvalidEvidence):
                release.matched(db,STORE,SCOPE,BINDINGS,full_only=True,inspection=ctx)
        with self.assertRaises(InvalidEvidence):
            release.matched(db,STORE,SCOPE,BINDINGS,full_only=False,inspection=CTX)
        db.execute.assert_not_called()

    def test_default_publisher_still_locks(self):
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [RECEIPT]
        release.checked(db,STORE,SCOPE,BINDINGS)
        sql,args = db.execute.call_args.args
        self.assertIn("FOR SHARE OF b",sql)
        self.assertEqual(args,([BID],STORE,SCOPE,release.PERFORMANCE))
        db.execute.return_value.fetchall.return_value = [
            (CHECK,"period_v1",dict(daily={str(DAY):BID},reference=PAIR),
             {"fields":list(ADDITIVE),"difference_count":0},"matched")]
        self.assertEqual(release.matched(db,STORE,SCOPE,BINDINGS,full_only=False),{CHECK})
