"""M1 field gates. Uses only synthetic rows and the sanitized metadata bundle."""
import gzip
import hashlib
import json
import sys
import tempfile
import unittest
from collections import Counter
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lx_contract as contract
import lx_contract_build as builder


def campaign():
    return {"campaign_id": 987654321098765432109, "profile_id": 17, "state": "ENABLED",
            "daily_budget": "15.50",
            "bidding": '{"strategy":"example","adjustments":[{"percentage":12.5,"predicate":"p"}]}'}


def terms():
    row = {"report_date": "2026-12-06", "profile_id": 123, "campaign_id": 456, "ad_group_id": 789,
           "target_id": 321, "query": "original TERM", "match_type": "", "target_text": "example",
           "cost": "0.00", "impressions": 3, "clicks": 0}
    for stem in ("orders", "sales", "units", "same_orders", "same_sales", "same_units"):
        for suffix in ("", "_1d", "_7d", "_14d", "_30d"):
            row[stem + suffix] = "0" if "sales" in stem else 0
    return row


class Metadata(unittest.TestCase):
    def test_review_coverage_and_pg_status(self):
        bundle = contract.load_contract()
        endpoints = bundle["endpoints"]
        self.assertEqual([e["id"] for e in endpoints], list(range(1, 67)))
        self.assertEqual(len({e["path"] for e in endpoints if e["path"]}), 55)
        self.assertEqual(Counter(e["status"] for e in endpoints),
                         Counter(observed=21, empty=3, unverified=42))
        self.assertEqual({e["pg_readback"] for e in endpoints}, {"pending"})
        self.assertTrue(all(e["next_action"] and e["acceptance"] for e in endpoints))
        for entry in endpoints:
            paths = [val["path"] for val in entry["fields"]]
            self.assertEqual(len(paths), len(set(paths)))
            if entry["status"] == "unverified":
                self.assertFalse(entry["receipts"])
            else:
                self.assertTrue(entry["receipts"])
                self.assertEqual(entry["status"] == "observed",
                                 any(r["rows"] > 0 for r in entry["receipts"]))
            for proof in entry["receipts"]:
                self.assertRegex(proof["sha256"], r"^[0-9a-f]{64}$")
                self.assertGreaterEqual(proof["reported"], proof["rows"])
                self.assertNotIn("request", proof)
                self.assertNotIn("file", proof)
        self.assertEqual(sum(len(e["receipts"]) for e in endpoints), 69)
        self.assertEqual(sum(e["documented_keys"] for e in endpoints), 1345)
        self.assertEqual(sum(e["observed_keys"] for e in endpoints), 474)
        self.assertEqual(bundle["counts"]["baseline_decoded_paths"], 15)
        self.assertEqual(bundle["counts"]["decoded_paths"], 20)
        self.assertEqual(len(contract.endpoint_contract(48)["added_decoded_paths"]), 5)
        self.assertEqual(contract.endpoint_contract(2)["prior_evidence"], "prior_empty")
        self.assertEqual(contract.endpoint_contract(2)["status"], "unverified")

    def test_stable_identity_not_last_segment(self):
        for i in (39, 40):
            endpoint = contract.endpoint_contract(i)
            self.assertTrue(endpoint["path"].endswith("/list"))
            self.assertEqual(contract.endpoint_contract(endpoint["path"])["id"], i)
        for bad in (None, True, 0, 67, "list", "", "probe?token=private"):
            with self.assertRaisesRegex(KeyError, "^((?!private).)*$"):
                contract.endpoint_contract(bad)
        contract.endpoint_contract(1)["fields"].clear()
        self.assertTrue(contract.endpoint_contract(1)["fields"])

    def test_field_grain_and_reproducibility(self):
        fields = {(v["endpoint_id"], v["path"]): v for v in contract.iter_fields()}
        self.assertEqual(len(fields), 1370)
        self.assertEqual(fields[48, "bidding"]["encoding"], "json_string")
        decoded = fields[48, "bidding.shopperCohortBidding[].audienceSegments[].audienceId"]
        self.assertEqual(decoded["conversion"], "strict_json_decode")
        self.assertEqual(decoded["storage_column"], "v6.ods_record.nested_json")
        self.assertEqual(fields[10, "sales_7d"]["window_days"], 7)
        self.assertEqual(fields[10, "orders_14d"]["window_days"], 14)
        self.assertEqual(fields[10, "same_sales_30d"]["window_days"], 30)
        self.assertIsNone(fields[10, "sales"]["window_days"])
        self.assertEqual(fields[66, "url"]["conversion"], "redact")
        self.assertEqual(json.loads(builder.serialize(contract.load_contract())), contract.load_contract())

    def test_receipt_digest_and_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = b'{"data":[]}'
            (root / "page.gz").write_bytes(gzip.compress(raw))
            sha256 = hashlib.sha256(raw).hexdigest()
            self.assertEqual(builder.receipt_bytes(root, "page.gz", sha256), raw)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                builder.receipt_bytes(root, "page.gz", "0" * 64)
            with self.assertRaisesRegex(ValueError, "escapes"):
                builder.receipt_bytes(root, "../outside", sha256)


class VersionedMetadata(unittest.TestCase):
    def test_baseline_pinned_and_opt_in_upgrade(self):
        v2 = contract.load_contract(version=contract.V2_VERSION)
        self.assertEqual(v2["base_version"], contract.VERSION)
        self.assertEqual(v2["base_sha256"], contract.V1_SHA256)
        self.assertEqual(v2["version"], "lx-ads/2.0.0")
        self.assertEqual(contract.load_contract()["version"], "lx-ads/1.0.0")
        self.assertEqual(hashlib.sha256(builder.serialize(v2).encode()).hexdigest(), contract.V2_SHA256)
        with self.assertRaisesRegex(ValueError, "^((?!private).)*$"):
            contract.load_contract("../../private")
        baseline = contract.load_contract()["endpoints"]
        for old, new in zip(baseline, v2["endpoints"], strict=True):
            self.assertEqual((new["id"], new["path"], new["v1_status"]),
                             (old["id"], old["path"], old["status"]))
            self.assertEqual(new["receipts"][:len(old["receipts"])], old["receipts"])
            fields = {f["path"]: f for f in new["fields"]}
            self.assertEqual(len(fields), len(new["fields"]))
            for entry in old["fields"]:
                current = fields[entry["path"]]
                self.assertLessEqual(set(entry["types"]), set(current["types"]))
                if entry["required"]:
                    self.assertTrue(current["required"])
                    self.assertEqual(entry["nullable"], current["nullable"])
        v2["endpoints"].clear()
        self.assertEqual(len(contract.load_contract(contract.V2_VERSION)["endpoints"]), 66)

    def test_permissions_are_distinct_from_scope_completeness(self):
        v2 = contract.load_contract(contract.V2_VERSION)
        self.assertEqual(v2["intake_01"]["scopes"], dict(complete=35, empty=35, partial=5, failed=6))
        self.assertEqual(Counter(e["status"] for e in v2["endpoints"]),
                         Counter(observed=37, empty=11, unverified=18))
        self.assertEqual(v2["intake_01"]["changes"],
                         dict(complete_type_changes=101, partial_type_changes=2,
                              first_complete_paths=362, first_partial_paths=10, new_paths=14))
        self.assertEqual(v2["counts"]["receipts"], 152)
        self.assertEqual(v2["counts"]["observed_keys"], 822)
        self.assertEqual(v2["counts"]["decoded_paths"], 34)
        self.assertEqual(v2["counts"]["fields"], 1384)
        e1 = contract.endpoint_contract(1, contract.V2_VERSION)
        self.assertEqual(e1["intake_01"]["scopes"], dict(complete=1, empty=23, failed=1))
        e40 = contract.endpoint_contract(40, contract.V2_VERSION)
        self.assertEqual(sorted(p["rows"] for p in e40["receipts"]), [8, 25])
        self.assertTrue(all(p["page_total"] == 0 and p["total_scope"] == "summary"
                            for p in e40["receipts"]))
        for e in v2["endpoints"]:
            for proof in e["receipts"]:
                self.assertFalse({"scope_key", "request", "request_id", "file", "filters", "sid",
                                  "url", "profile_id"} & proof.keys())
        self.assertEqual(contract.endpoint_contract(2, contract.V2_VERSION)["status"], "empty")
        self.assertEqual(contract.endpoint_contract(58, contract.V2_VERSION)["status"], "unverified")
        self.assertFalse(contract.inspect_rows(58, [{"keyword_id": 2}], contract.V2_VERSION)["publishable"])

    def test_complete_types_only_and_nested_provenance(self):
        fields = {(f["endpoint_id"], f["path"]): f for f in contract.iter_fields(contract.V2_VERSION)}
        self.assertEqual(len(fields), 1384)
        self.assertEqual(fields[7, "top_of_search_impression_share"]["types"], ["null", "number", "string"])
        self.assertEqual(fields[10, "sales_7d"]["v1_types"], ["string"])
        self.assertEqual(fields[10, "sales_7d"]["intake_01_types"], ["number"])
        for i in (51, 52):
            self.assertIn("number", fields[i, "bid"]["partial_types"])
            self.assertNotIn("number", fields[i, "bid"]["types"])
        self.assertEqual(fields[58, "keyword_id"]["types"], [])
        self.assertEqual(fields[58, "keyword_id"]["partial_types"], ["integer"])
        self.assertEqual(fields[12, "branded_searches"]["types"], ["null"])
        self.assertEqual(fields[41, "orders"]["unit"], "allocated_count")
        self.assertEqual(fields[40, "acos"]["representation"], "display_text")
        for k in ((47, "budget.policy"), (56, "expression[].value"),
                  (63, "resolved_expression[].value[].type")):
            self.assertEqual(fields[k]["conversion"], "strict_json_decode")
        self.assertEqual(fields[63, "expression[].value"]["types"], ["array", "string"])

    def test_numeric_change_does_not_weaken_v1_or_promote_integer_drift(self):
        row = {**terms(), "cost": Decimal("2.11"), "sales_7d": Decimal("10.00")}
        self.assertFalse(contract.inspect_rows(10, [row])["publishable"])
        self.assertTrue(contract.inspect_rows(10, [row], version=contract.V2_VERSION)["publishable"])
        for invalid in (2, "2,11", None, True, Decimal("NaN")):
            result = contract.inspect_rows(10, [{**row, "cost": invalid}], contract.V2_VERSION)
            self.assertFalse(result["publishable"])
        self.assertFalse(contract.inspect_rows(10, [row])["publishable"])

    def test_budget_is_embedded_only_for_portfolios(self):
        row = dict(portfolio_id=7, profile_id=4, name="example", state="enabled",
                   budget='{"policy":"sample","currencyCode":"USD"}')
        report = contract.inspect_rows(47, [row], contract.V2_VERSION)
        self.assertTrue(report["publishable"], report["issues"])
        self.assertEqual(report["observed_types"]["budget.policy"], ["string"])
        for bad in ('[]', '{"policy":', '{"access_token":"private"}'):
            gate = contract.inspect_rows(47, [{**row, "budget": bad}], contract.V2_VERSION)
            self.assertFalse(gate["publishable"])
            self.assertNotIn("private", json.dumps(gate))
        self.assertNotIn("budget", contract.encoded_fields(54, contract.V2_VERSION))

    def test_immutable_intake_fails_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "ledger.jsonl").write_bytes(b"{}\n")
            with self.assertRaisesRegex(ValueError, "ledger changed"):
                builder.build_v2(root / "ads")


class ThirdVersion(unittest.TestCase):
    def test_pinned_parent_and_full_row_evidence(self):
        v2 = contract.load_contract(contract.V2_VERSION)
        v3 = contract.load_contract(contract.V3_VERSION)
        self.assertEqual(v3["version"], "lx-ads/3.0.0")
        self.assertEqual(v3["base_version"], v2["version"])
        self.assertEqual(v3["base_sha256"], contract.V2_SHA256)
        self.assertEqual(hashlib.sha256(builder.serialize(v3).encode()).hexdigest(), contract.V3_SHA256)
        self.assertEqual(v3["v3_changes"], dict(complete_type_changes=3,
                                               first_complete_paths=71, new_paths=46))
        self.assertEqual(Counter(e["status"] for e in v3["endpoints"]),
                         Counter(observed=39, empty=13, unverified=14))
        self.assertEqual(v3["counts"]["fields"], 1430)
        self.assertEqual(v3["counts"]["receipts"], 208)
        for old, new in zip(v2["endpoints"], v3["endpoints"], strict=True):
            self.assertEqual((old["id"], old["path"], old["status"]),
                             (new["id"], new["path"], new["v2_status"]))
            self.assertEqual(old["receipts"], new["receipts"][:len(old["receipts"])])
            self.assertLessEqual({f["path"] for f in old["fields"]}, {f["path"] for f in new["fields"]})
        for i in (42, 43):
            self.assertEqual(contract.endpoint_contract(i, contract.V3_VERSION)["status"], "empty")
        for i, total in ((51, 7434), (52, 3789), (58, 35150)):
            e = contract.endpoint_contract(i, contract.V3_VERSION)
            self.assertEqual(e["status"], "observed")
            self.assertEqual(e["intake_01"]["scopes"], {"partial": 1})
            self.assertEqual(e["intake_02"]["scopes"], {"complete": 1})
            self.assertEqual(sum(p["rows"] for p in e["receipts"] if p["collection"] == "intake_02"), total)

    def test_bid_change_and_conditional_attribution(self):
        fields = {(f["endpoint_id"], f["path"]): f for f in contract.iter_fields(contract.V3_VERSION)}
        for i in (51, 52):
            self.assertEqual(fields[i, "bid"]["types"], ["null", "number", "string"])
            self.assertEqual(fields[i, "bid"]["v2_types"], ["null", "string"])
        self.assertEqual(fields[57, "asin"]["unit"], "text_array")
        self.assertEqual(fields[57, "creative.customImages[].url"]["conversion"], "allowlisted_amazon_url")
        row = dict(profile_id=1, campaign_id=2, ad_group_id=3, ad_id=4, sku="sku", state="enabled", asin=None)
        self.assertFalse(contract.inspect_rows(50, [row], contract.V2_VERSION)["publishable"])
        v3 = contract.inspect_rows(50, [row], contract.V3_VERSION)
        self.assertTrue(v3["publishable"], v3["issues"])
        self.assertIn("unattributed_asin", {f["code"] for f in v3["issues"]})
        del row["asin"]
        self.assertFalse(contract.inspect_rows(50, [row], contract.V3_VERSION)["publishable"])

    def test_url_allowlist_is_exact_and_never_applies_to_tokens(self):
        uuid = "00000000-0000-4000-a000-000000000000"
        media = "https://m.media-amazon.com/images/S/AB-c1-DEFG2345-AbCd/" + uuid + ".jpg"
        store = "https://www.amazon.com/stores/page/" + uuid
        detail = "https://www.amazon.com/dp/B000000000"
        for value in (None, "", media, media[:-3] + "mp4", store, detail):
            row = {**campaign(), "assets": [{"url": value}]}
            self.assertEqual(contract.redact_sensitive(row), row)
            self.assertTrue(contract.inspect_rows(48, [row])["publishable"])
        for key in ("accessToken", "next_token", "URL", "signedUrl"):
            self.assertEqual(contract.redact_sensitive({key: media})[key], "[REDACTED]")
        for value in (
            True, 1, [], {}, " ", media + "\n", media + "#", store + "?",
            media.replace("https:", "http:"), detail.replace("www.", "user@www."),
            media.replace(".com/", ".com:443/"), media.replace(".com/", ".com.test/"),
            store.replace("page/", "page/%2e%2e/"), detail.replace("dp/", "dp/%2F"),
            media.replace("AB-c1", "AB%2dc1"), media.replace("AB-c1", "AB-c%31"),
            media.replace("AB-c1", "AB_/c1"), media.replace("images", "IMAGES"),
            media[:-3] + "svg", store + "/other", detail.replace("B", "b"),
            detail + "?token=private", detail + "#private", "https://example.com/",
        ):
            row = {**campaign(), "assets": [{"url": value}]}
            self.assertEqual(contract.redact_sensitive(row)["assets"][0]["url"], "[REDACTED]")
            result = contract.inspect_rows(48, [row])
            self.assertFalse(result["publishable"])
            self.assertIn("sensitive_field", {f["code"] for f in result["issues"]})
            self.assertNotIn("private", json.dumps(result))


class RowGate(unittest.TestCase):
    def test_empty_unknown_and_unobserved_never_pass(self):
        for index, rows in [(3, []), (19, [{}]), (2, [{"actionAt": "x"}]), (18, [{}]), (10, [None])]:
            self.assertFalse(contract.inspect_rows(index, rows)["publishable"])

    def test_real_zero_and_large_ids_preserved(self):
        record = terms()
        record["profile_id"] = Decimal("9007199254740993")
        result = contract.inspect_rows("/pb/openapi/newad/queryWordReports", iter([record]))
        self.assertTrue(result["publishable"], result)
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["observed_types"]["profile_id"], ["integer"])
        self.assertEqual(record["query"], "original TERM")

    def test_missing_null_wrong_type_and_bad_decimal_are_distinct(self):
        for field, value, code in [
            ("cost", None, "required_null"), ("cost", True, "type_drift"),
            ("cost", "NaN", "invalid_value"), ("sales_30d", "1,2", "invalid_value"),
            ("sales", Decimal("1.23"), "type_drift"), ("target_id", 3.25, "type_drift"),
            ("profile_id", 0.5, "invalid_value"), ("units_1d", Decimal("Infinity"), "invalid_value")
        ]:
            with self.subTest(field=field, code=code):
                result = contract.inspect_rows(10, [terms(), {**terms(), field: value}])
                self.assertFalse(result["publishable"])
                self.assertIn((code, field, 2), [(i["code"], i["path"], i["first_row"])
                                                for i in result["issues"]])
        missing = terms()
        del missing["same_orders_1d"]
        result = contract.inspect_rows(10, [missing] * 3)
        self.assertEqual(result["issues"][0]["code"], "missing_required")
        self.assertEqual(result["issues"][0]["count"], 3)
        self.assertFalse(result["publishable"])

    def test_json_text_retains_source_and_nested_paths(self):
        row = {**campaign(), "extras": [{"new_field": 1}, {"new_field": "mixed"}]}
        original = row["bidding"]
        result = contract.inspect_rows(48, [row])
        self.assertEqual(row["bidding"], original)
        self.assertEqual(result["observed_types"]["bidding.adjustments[].percentage"], ["number"])
        self.assertEqual(result["observed_types"]["extras[].new_field"], ["integer", "string"])
        self.assertTrue(result["publishable"], result)
        for text in ['{"a":1,"a":2}', '{"a":NaN}', '[] trailing', 'null']:
            result = contract.inspect_rows(48, [{**campaign(), "bidding": text}])
            self.assertFalse(result["publishable"])
            self.assertIn("invalid_embedded_json", [i["code"] for i in result["issues"]])

    def test_operation_value_can_be_empty_but_not_missing(self):
        row = {"profile_id": 17, "campaign_id": 123, "ad_group_id": None, "object_id": 321,
               "sponsored_type": "sp", "operate_type": "campaigns", "operate_time": "2026-12-06 08:03:19",
               "change_type": "test", "function_name": "test",
               "operate_before": [{"code": "a", "value": ""}], "operate_after": [{"code": "a", "value": "b"}]}
        self.assertTrue(contract.inspect_rows(1, [row])["publishable"])
        row["operate_after"].append({"code": "b"})
        bad = contract.inspect_rows(1, [row])
        self.assertFalse(bad["publishable"])
        self.assertEqual(bad["issues"][0]["path"], "operate_after[].value")

    def test_secrets_never_in_issues_or_redacted_evidence(self):
        data = {"accessToken": "private", "auth": {"password": "private"},
                "deep": [{"link": "https://example.test/file?X-Amz-Signature=private"}],
                "opaque": '{"credentials":[{"client_secret":"private"}]}',
                "next_token": "private", "bidding": '{"strategy":"other"}'}
        safe = contract.redact_sensitive(data)
        self.assertNotIn("private", json.dumps(safe))
        self.assertEqual(data["accessToken"], "private")
        self.assertEqual(safe["bidding"], data["bidding"])
        result = contract.inspect_rows(48, [{**campaign(), **data}])
        self.assertFalse(result["publishable"])
        self.assertIn("sensitive_field", [i["code"] for i in result["issues"]])
        self.assertNotIn("private", json.dumps(result))

    def test_no_field_path_injection(self):
        result = contract.inspect_rows(48, [{**campaign(), "bidding.strategy": "bogus"}])
        self.assertFalse(result["publishable"])
        self.assertIn("nonstandard_key", [i["code"] for i in result["issues"]])
