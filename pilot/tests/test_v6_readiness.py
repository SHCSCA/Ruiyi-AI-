"""Cutover assessment. Synthetic rows only, no application or production database required."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import v6_readiness as audit
from v6_metrics import ADDITIVE, RATIOS, InvalidEvidence, bounds

DAY = date(2026, 11, 1)
NOW = bounds(DAY)[1] + timedelta(hours=2)
CTX = dict(store_id="fixture", sid=42, scope_id="scope", stage="preview", release_id=3,
           first=DAY - 60 * audit.DAY, last=DAY + audit.DAY, closed_through=DAY, published=NOW,
           intraday=True, batches={DAY + n * audit.DAY: f"batch{n}" for n in range(-60, 2)})


def totals():
    return {**dict.fromkeys(ADDITIVE, 0), "spend": Decimal("5"), "amount": Decimal("40"),
            "ad_sales_amount": Decimal("20"), "acos": Decimal("25.00"), "tacos": Decimal("12.50"),
            "roas": Decimal("4.00")}


def proof(n):
    first = DAY - (n - 1) * audit.DAY
    values = dict(fields=list(ADDITIVE), rows=9, differences=[], difference_count=0, control_totals=totals())
    if n == 1:
        values["fields"].extend(RATIOS)
        return first, DAY, "daily_recheck_v1", {"left": "batch0", "right": "control"}, "matched", values, 2
    inputs = {"daily": {str(d): CTX["batches"][d] for d in audit.days(first, DAY)}, "reference": "control"}
    values.update(days=n, daily_totals=totals())
    return first, DAY, "period_v1", inputs, "matched", values, 1


class RoleChecks(unittest.TestCase):
    def role(self, *, direct=True, usage=True, temporary=False, **risks):
        self.assertLessEqual(set(risks),set(audit._ROLE_RISKS))
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (
            direct,usage,temporary,*(risks.get(k,False) for k in audit._ROLE_RISKS))
        result = audit._database_role(db)
        db.execute.assert_called_once_with(audit._ROLE_QUERY)
        return result

    def test_direct_readonly_login_temporary_alone_is_not_a_blocker(self):
        for temporary in (False,True):
            check = self.role(temporary=temporary)
            self.assertEqual(check["status"],"pass")
            self.assertEqual(check["temporary"],temporary)
            self.assertFalse(check["elevated"])
            self.assertEqual(audit._output([check],NOW,CTX)["decision"],"hold")

    def test_no_pass_by_role_switch_or_elevated_session(self):
        for check in (self.role(direct=False),self.role(usage=False),
                      self.role(direct=False,privileged_attributes=True)):
            self.assertEqual(check["status"],"blocked")
        for flag in audit._ROLE_RISKS:
            with self.subTest(flag=flag):
                check = self.role(**{flag:True})
                self.assertTrue(check[flag] and check["elevated"])
                self.assertEqual(check["status"],"blocked")

    def test_role_query_follows_login_switch_and_inheritance(self):
        sql = audit._ROLE_QUERY
        for clause in ("session_user=current_user","b.usesysid=r.oid","r.rolcanlogin",
                       "pg_has_role(p.oid,r.oid,'SET')","pg_has_role(s.oid,r.oid,'USAGE')",
                       "rolsuper","rolbypassrls","rolcreaterole","rolcreatedb","rolreplication",
                       "pg_read_all_data","pg_write_all_data","pg_execute_server_program",
                       "d.datdba=r.oid","b.relowner=r.oid","r.oid=p.proowner","n.nspowner=r.oid",
                       "has_database_privilege(s.oid,current_database(),'CREATE')",
                       "has_table_privilege","has_any_column_privilege","has_sequence_privilege",
                       "m.admin_option","sys_account_sessions","legacy_account","sys_model_keys"):
            self.assertIn(clause,sql)
        self.assertNotIn("SET ROLE",sql)
        self.assertNotIn("password_hash",sql)

    def test_missing_role_evidence_or_catalog_failure_cannot_pass(self):
        db = MagicMock()
        for row in (None,(),(True,True,False),tuple([True,True,None]+[False]*len(audit._ROLE_RISKS))):
            db.execute.return_value.fetchone.return_value = row
            self.assertEqual(audit._database_role(db)["status"],"blocked")
        db.execute.side_effect = RuntimeError("private_fixture_role")
        record, = audit._inspect(db,"database_role",lambda:[audit._database_role(db)])
        self.assertEqual(record["status"],"blocked")
        self.assertNotIn("private_fixture_role",json.dumps(record))

    def test_restricted_credential_checks_stay_unverified(self):
        denied = RuntimeError("private_fixture_role")
        denied.sqlstate = "42501"
        for name in ("account_seed","legacy_digests","pages"):
            check, = audit._inspect(MagicMock(),name,MagicMock(side_effect=denied))
            self.assertEqual((check["status"],check["reason"]),("blocked","insufficient_privilege"))
            if name == "pages":
                self.assertNotIn("separate_restricted_review",check)
            else:
                self.assertTrue(check["separate_restricted_review"])
                self.assertFalse(check["verified"])
            report = audit._output([check],NOW,CTX)
            self.assertEqual((report["technical"],report["decision"]),("blocked","hold"))
            self.assertNotIn("private_fixture_role",json.dumps(report))


class Checks(unittest.TestCase):
    def test_all_projected_columns_and_daily_membership_checked_in_deep_mode(self):
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(3,1,3,3,0,0,1)
        result=audit._typed(db,CTX,True)[0]
        self.assertEqual(result["status"],"pass")
        self.assertTrue(result["identity_checked"])
        sql=db.execute.call_args.args[0]
        for key,column in audit.PRODUCT_FIELDS.items():
            self.assertIn(f"d.{column} IS DISTINCT FROM nullif(v.{key}",sql)
        self.assertIn("d.parent_asin IS DISTINCT FROM",sql)
        self.assertIn("d.seller_skus IS DISTINCT FROM",sql)
        self.assertNotIn("NOT (o.raw_payload ? 'ctr')",sql)
        db.execute.return_value.fetchone.return_value=(3,1,3,3,1,0,1)
        self.assertEqual(audit._typed(db,CTX,True)[0]["status"],"blocked")
        quick=audit._typed(db,CTX,False)[0]
        self.assertEqual(quick["measures"],18)
        self.assertFalse(quick["identity_checked"])

    def test_dates_and_daily_assignment_not_only_row_count(self):
        ctx = {**CTX, "batches": dict(CTX["batches"])}
        ctx["batches"][DAY - 5 * audit.DAY] = ctx["batches"][DAY]
        checks = audit._calendar(ctx, NOW)
        self.assertEqual(checks[0]["status"], "blocked")
        self.assertEqual(checks[0]["missing_days"], 0)
        self.assertEqual(checks[2]["status"], "pending")
        other = audit._calendar(CTX, NOW, (DAY - 70 * audit.DAY, DAY))
        self.assertEqual(other[2]["missing_days"], 10)
        self.assertEqual(other[0]["status"], "pass")

    def test_exact_daily_and_period_references(self):
        db = MagicMock()
        db.execute.return_value = [proof(1), proof(7), proof(30)]
        results = audit._proofs(db, CTX)
        self.assertEqual(results[0]["uncovered_days"], 60)
        self.assertEqual(results[0]["matched_days"], 1)
        self.assertIn("c.checked_at DESC,c.check_id DESC",db.execute.call_args.args[0])
        self.assertTrue(all(x["status"] == "pass" for x in results[1:]))
        old = proof(7)
        old[3]["daily"][str(DAY)] = "stale"
        db.execute.return_value = [old]
        self.assertFalse(audit._proofs(db, CTX)[2]["exact_inputs_found"])

    def test_current_disagreement_cannot_be_hidden_by_an_overlapping_longer_period(self):
        bad = list(proof(7))
        bad[4] = "different"
        db = MagicMock()
        db.execute.return_value = [bad, proof(7), proof(61)]
        results = audit._proofs(db, CTX)
        self.assertEqual(results[0]["uncovered_days"], 61)
        self.assertEqual(results[0]["failed_scopes"], 1)
        self.assertEqual(results[0]["status"], "blocked")

    def test_period_proofs_exclude_other_stages_before_latest_wins(self):
        db = MagicMock()
        for stage, foreign in (("preview", "verified"), ("verified", "preview")):
            ctx = dict(CTX, stage=stage)
            for n, ix in ((7, 2), (30, 3)):
                with self.subTest(stage=stage, length=n):
                    other = proof(n)
                    other[3]["stage"] = foreign
                    same = proof(n)
                    same[3]["stage"] = stage
                    self.assertFalse(audit._proof_matches(ctx, *other[:4], other[5]))
                    db.execute.return_value = [other]
                    item = audit._proofs(db, ctx)[ix]
                    self.assertEqual((item["status"],item["exact_inputs_found"]), ("blocked",False))
                    sql, params = db.execute.call_args.args
                    self.assertIn("c.inputs->>'stage' IS NULL OR c.inputs->>'stage'=%s",sql)
                    self.assertEqual(params[4], stage)
                    db.execute.return_value = [other, (*same[:4], "different", *same[5:]), proof(n)]
                    item = audit._proofs(db, ctx)[ix]
                    self.assertEqual((item["status"], item["exact_inputs_found"]), ("blocked",True))
                    for old in (same, proof(n)):
                        db.execute.return_value = [(*other[:4], "different", *other[5:]), old]
                        self.assertEqual(audit._proofs(db, ctx)[ix]["status"], "pass")

    def test_wrong_percent_missing_ratio_and_self_comparison_rejected(self):
        for change in ("unit", "omitted", "same", "not_exact"):
            first, last, kind, inputs, _, values, _ = proof(1)
            if change == "unit":
                values["control_totals"]["acos"] = Decimal("0.25")
            if change == "omitted":
                values["fields"].remove("tacos")
            if change == "same":
                inputs["right"] = inputs["left"]
            if change == "not_exact":
                values["difference_count"] = 1
            with self.subTest(change=change):
                self.assertFalse(audit._proof_matches(CTX, first, last, kind, inputs, values))

    def test_zero_denominators_are_absent(self):
        report = {**dict.fromkeys(ADDITIVE, 0), **dict.fromkeys(RATIOS)}
        self.assertTrue(audit._totals_ok(report))
        self.assertFalse(audit._totals_ok({**report, "roas": 0}))
        negative = {**report, "amount": -1, "ad_sales_amount": -2, "spend": -3}
        self.assertTrue(audit._totals_ok(negative))
        self.assertFalse(audit._totals_ok({**negative, "acos": 150}))

    def test_completed_pacific_day_requires_each_elapsed_hour_and_one_close(self):
        for day, hours in ((date(2026, 3, 8), 23), (DAY, 25)):
            start, end = bounds(day)
            rows = [("intraday", day, stamp, stamp, stamp)
                    for stamp in (start + timedelta(hours=i) for i in range(hours))]
            close = ("close", day, end, end, end)
            self.assertEqual(audit._activity(day, [*rows, close])[0]["status"], "pass")
            self.assertEqual(audit._activity(day, [*rows, close, close])[0]["status"], "blocked")
            self.assertEqual(audit._activity(day, [*rows[1:], rows[1], close])[0]["status"], "blocked")

    def test_rolling_requires_each_day_exact_phase_and_service_time(self):
        start, end = bounds(DAY)
        rows = [("rolling14" if n <= 14 else "rolling60", DAY - n * audit.DAY, start, start, start)
                for n in range(2, 61)]
        self.assertTrue(all(x["status"] == "pass" for x in audit._activity(DAY, rows)[1:]))
        rows[-1] = (*rows[-1][:4], end)
        self.assertEqual(audit._activity(DAY, rows)[2]["missing"], 1)

    def test_negative_evidence_is_not_shared_between_profiles_or_variants(self):
        db = MagicMock()
        view, store, evidence = MagicMock(), MagicMock(), MagicMock()
        view.fetchone.return_value = (True,)
        store.fetchone.return_value = (["12", "34"],)
        evidence.fetchall.return_value = [("12", "keyword", 3, 3, 1), ("34", "target", 1, 1, 1),
                                          ("12", "target", 2, 2, 0), ("34", "keyword", 2, 0, 0)]
        db.execute.side_effect = [view, store, evidence]
        result = audit._bulk(db, CTX)[0]
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["expected_variants"], 4)
        self.assertEqual(result["full_store_variants"], 2)
        self.assertEqual(result["empty_batches"], 2)
        self.assertTrue(result["shard_reconciliation_required"])

    def test_legacy_requires_explicit_selection_if_ambiguous(self):
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [("one",), ("two",)]
        with self.assertRaisesRegex(InvalidEvidence, "ambiguous_legacy_batch"):
            audit._legacy_id(db, CTX, None)

    def test_foreign_quarantine_stays_visible(self):
        db = MagicMock()
        db.execute.return_value.fetchall.return_value = [
            ("search-terms/search-terms.sqlite3#search_term_daily", "partial",
             100, 93, 7, 0, None, None, 7, 7, 100)]
        rows, _ = audit._legacy(db, CTX, "fixture")
        self.assertEqual(rows[1]["foreign_search_rows"], 7)
        self.assertEqual(rows[1]["status"], "blocked")

    def test_requested_cutover_is_not_signed_by_this_tool(self):
        report = audit._output([audit.gate("synthetic", True)], NOW, CTX)
        self.assertEqual(report["technical"], "passed")
        self.assertEqual(report["decision"], "hold")
        self.assertTrue(all(x["status"] == "pending" for x in report["external"]))
        self.assertNotIn("fixture", json.dumps(report))
        self.assertNotIn("batch0", json.dumps(report))

    def test_untrusted_exceptions_do_not_appear_in_report(self):
        secret = "sensitive_fixture_only"
        output = StringIO()
        with patch.object(audit, "connect", side_effect=Exception(secret)), redirect_stdout(output):
            self.assertEqual(audit.main([]), 1)
        self.assertNotIn(secret, output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["decision"], "hold")
        self.assertEqual(audit._safe_error(InvalidEvidence(secret)), "check_unavailable")

    def test_invalid_arguments_are_never_echoed(self):
        secret = "fixture_no_echo"
        output = StringIO()
        with patch.object(audit, "connect") as connect, redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(audit.main(["--timeout", secret]), 1)
            self.assertEqual(audit.main(["--unrecognized", secret]), 1)
            connect.assert_not_called()
        self.assertNotIn(secret, output.getvalue())

    def test_capacity_requires_real_mount_argument_and_db_limits(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (5 * audit.MIB,)
        args = SimpleNamespace(storage_path=None, min_free_mib=3000, max_db_mib=10)
        self.assertEqual(audit._capacity(db, args)[0]["status"], "blocked")
        with patch.object(audit.shutil, "disk_usage") as usage:
            args.storage_path = "fixture"
            usage.return_value.free = 3100 * audit.MIB
            self.assertEqual(audit._capacity(db, args)[0]["status"], "pass")
            args.max_db_mib = 5
            self.assertEqual(audit._capacity(db, args)[0]["status"], "blocked")

    def test_read_only_mode_is_checked_before_binding_or_business_queries(self):
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (NOW, "off")
        with patch.object(audit.v6_context, "binding") as binding, self.assertRaises(InvalidEvidence):
            audit.inspect(db, SimpleNamespace(timeout=90))
        binding.assert_not_called()
        self.assertIn("READ ONLY", db.execute.call_args_list[0].args[0])
