"""Offline replay of SP bid evidence through the authorized group reader."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import test_v6_native_operations as fixture
import v6_native_operations as native
from v6_data_routes import public
from v6_metrics import InvalidEvidence

DAY = fixture.DAY
SCOPE = fixture.SCOPE
CODE = "BID_AMOUNT"


def bid(source="WebPage", *, at=None, role="keywords", old="0.50", new="0.75", code=CODE, **kwargs):
    if at is None:
        at = "13:02:01" if source == "WebPage" else "13:02:02"
    return fixture.operation(role, function_name=source,
                             operate_time=at if "-" in at else f"{DAY} {at}",
                             operate_before=[fixture.field(code, old)],
                             operate_after=[fixture.field(code, new)], **kwargs)


def read(*records, wide=True, corrupt=None):
    """Generate a seven-part receipt and replay actual DWD + ODS fields, in reverse order."""
    days = sorted({native.facts._pacific(r["operate_time"]).date() for r in records})
    refs = {}
    for day in days:
        refs.update(fixture.batches(day))
    refs = {key: replace(ref, rows=len(records)) for key, ref in refs.items()}
    rows = []
    for i, record in enumerate(records):
        day = native.facts._pacific(record["operate_time"]).date()
        rows.extend(fixture.projected(record, page=i//1000+1, row=i%1000+1, day=day, refs=refs))
    if corrupt:
        corrupt(rows)
    periods = [(ref.batch_id, ref.scope_id, ref.variant, ref.day, ref.day, ref.state,
                ref.received_at, ref.contract_version) for ref in refs.values()]
    db = Mock()
    db.execute.side_effect = [periods, rows[::-1]]
    with patch.object(native.focus, "independent", return_value=True), \
            patch.object(native, "bound", return_value=SCOPE), \
            patch.object(native.ads, "select_batches", return_value=refs):
        return public(native.read(db, fixture.CTX, SCOPE, days[0], days[-1],
                                  fixture.CAMPAIGN, fixture.GROUP, campaign_access=wide))


class BidComparisons(TestCase):
    def test_provider_modules_are_distinct_from_web_and_timing_tactics(self):
        sources={"GrabPosition":"关键词抢位","RuleEngine":"自动规则","timingTask":"定时任务",
                 "timingTaskNew":"新版定时任务","StepBudget":"递增预算","CustomSet":"自定义设置",
                 "untrusted_module":"其他来源","grabposition":"其他来源","TimingTactics":"分时策略"}
        for code,label in sources.items():
            with self.subTest(code=code):
                result=read(bid(code,at="13:02:01"),bid("history"))
                self.assertEqual(result["bid_comparisons"],[])
                hist,observed=result["items"]
                self.assertEqual((observed["source"],hist["source"]),(label,"历史记录"))
                self.assertIsNone(observed["success"])
                self.assertEqual(observed["action_types"],["DAYPART_BID" if code=="TimingTactics" else "BID_CHANGE"])
                self.assertNotIn(code,str(result))

    def unpaired(self, *records):
        result = read(*records)
        self.assertEqual(result.get("bid_comparisons", []), [])
        self.assertEqual(result["unique_events"], len(records))
        events = result["items"] + result["operations"]["items"]
        self.assertEqual(len({x["event_id"] for x in events}), len(records))

    def pair(self, result, gap=1, before="matched"):
        self.assertEqual((result["unique_events"], result["total"]), (2, 2))
        history, web = result["items"]
        self.assertEqual((web["source"], history["source"]), ("网页操作", "历史记录"))
        self.assertNotEqual(web["event_id"], history["event_id"])
        self.assertEqual(result["bid_comparisons"], [
            dict(web_id=web["event_id"], history_id=history["event_id"],
                 gap_seconds=gap, before_state=before)])
        for item in result["items"]:
            self.assertIsNone(item["success"])
            self.assertIsNone(item["changed"])
            self.assertIsNone(item["before_basis"])

    def test_numeric_matches_require_exact_decimal_values_and_keep_both_rows(self):
        for role in ("keywords", "targets"):
            for gap in (1, 2):
                with self.subTest(role=role, gap=gap):
                    result = read(bid(role=role), bid("history", role=role, at=f"13:02:0{1+gap}",
                                                      old="0.5", new="0.750"), wide=(gap == 1))
                    self.pair(result, gap)
                    self.assertEqual([r["before"] for r in result["items"]], ["0.5", "0.50"])
                    self.assertEqual([r["after"] for r in result["items"]], ["0.750", "0.75"])
                    for secret in (SCOPE[2], "Private Operator", "operate_before", "function_name"):
                        self.assertNotIn(secret, str(result))
        self.unpaired(bid(new="100000.000000000001"), bid("history", new="100000.000000000002"))
        self.unpaired(bid(old="0.750"), bid("history", old="0.750"))

    def test_exact_missing_pair_is_never_a_default_bid(self):
        for role in ("keywords","targets"):
            result = read(bid(role=role,old="",new="1.70"),bid("history",role=role,old="null",new="1.7"))
            self.pair(result,before="missing")
            self.assertTrue(all(item["before"] is None for item in result["items"]))
            self.assertEqual([x["event_id"] for x in result["items"]],
                             [x["event_id"] for x in result["operations"]["items"]])
        for a, b in (("null", ""), ("", ""), ("", "NULL"), ("", None), (None, "null"),
                     (" ", "null"), ("-", "null"), ("0", "null"), ("", "0")):
            with self.subTest(old=(a, b)):
                for role in ("keywords","targets"):
                    self.unpaired(bid(role=role, old=a), bid("history", role=role, old=b))
        self.unpaired(bid(role="targets", old=""), bid("history", role="targets", old="null", new="1"))
        missing = bid(role="targets", old="")
        missing["operate_before"] = []
        self.unpaired(missing, bid("history", role="targets", old="null"))

    def test_time_order_and_pacific_midnight(self):
        for at in ("13:02:00", "13:02:01", "13:02:04", "13:02:02.000001"):
            with self.subTest(at=at):
                self.unpaired(bid(), bid("history", at=at))
        self.unpaired(bid(at="13:02:01.500"), bid("history", at="13:02:02.500"))
        self.unpaired(bid(at=f"{DAY} 23:59:59"), bid("history", at=f"{fixture.NEXT} 00:00:00"))
        self.pair(read(bid(at="2026-11-01T01:59:59-07:00"),
                       bid("history", at="2026-11-01T01:00:00-08:00")))
        self.unpaired(bid(at="2026-11-01T01:00:01-07:00"), bid("history", at="2026-11-01T01:00:02-08:00"))

    def test_only_single_field_same_object_update_with_exact_source(self):
        for record in (bid("history", role="targets"), bid("history", object_id="84"),
                       bid("history", object_name="different target"),
                       bid("history", change_type="create"), bid("history", code="DEFAULT_BID_AMOUNT"),
                       bid("history", old="0.51"), bid("history", new="0.74"),
                       bid("history", new=None), bid("history", new=""), bid("history", new="null"),
                       bid("history", user_name="0.50"), bid("TimingTactics", at="13:02:02"),
                       bid("History", at="13:02:02"), bid(at="13:02:02")):
            with self.subTest(record=record):
                self.unpaired(bid(), record)
        self.unpaired(bid(role="adGroups"), bid("history", role="adGroups"))
        self.unpaired(bid(code="DEFAULT_BID_AMOUNT"), bid("history", code="DEFAULT_BID_AMOUNT"))
        record = bid("history")
        record["operate_after"] = []
        self.unpaired(bid(), record)
        for code in ("STATUS", "BID_AMOUNT"):
            record = bid("history")
            for side in ("operate_before", "operate_after"):
                record[side].append(fixture.field(code, "1"))
            # Projection suppresses unchanged fields. The raw shape must still veto the pair.
            self.unpaired(bid(), record)

    def test_ambiguous_clusters_are_not_greedily_paired(self):
        no_after = bid("history", at="13:02:03")
        no_after["operate_after"] = []
        for extra in (bid(), bid("history"), bid("history", at="13:02:03"),
                      bid(at="13:02:00"), bid("TimingTactics", at="13:02:04", old="0.1"),
                      bid("history", at="13:02:01.500"), no_after):
            with self.subTest(extra=extra):
                self.unpaired(bid(), bid("history"), extra)
        result = read(bid(), bid("history"), bid(at="13:02:05"), bid("history", at="13:02:06"),
                      bid("history", object_id="84"))
        self.assertEqual(len(result["bid_comparisons"]), 2)
        matched = {x[key] for x in result["bid_comparisons"] for key in ("web_id", "history_id")}
        self.assertEqual(matched, {x["event_id"] for x in result["items"] if x["object_id"] == "83"})

    def test_scope_or_original_mismatch_rejects_ledger(self):
        for override in (dict(campaign_id="91"), dict(ad_group_id="92"), dict(profile_id="93")):
            with self.subTest(override=override), self.assertRaises(InvalidEvidence):
                read(bid(), bid("history", **override))
        for pos, bad in ((-1, None), (-2, False), (14, "1.00")):
            def corrupt(rows):
                record = list(rows[-1])
                record[pos] = bad
                rows[-1] = tuple(record)
            with self.subTest(pos=pos), self.assertRaises(InvalidEvidence):
                read(bid(), bid("history"), corrupt=corrupt)

    def test_truncation_disables_all_links_even_between_visible_rows(self):
        other = bid("history", object_id="84", at="12:00:00")
        result = read(bid(), bid("history"), *([other] * 4999))
        self.assertEqual((result["unique_events"], result["truncated"], len(result["items"])), (5001, True, 5000))
        self.assertEqual([i["object_id"] for i in result["items"][:2]], ["83", "83"])
        self.assertEqual(result.get("bid_comparisons", []), [])
