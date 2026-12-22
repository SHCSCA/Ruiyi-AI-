"""Manual product checks use the same evidence and transport gates as the 28-child job."""
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_v6_focus_openapi import DAY, SCOPE, SID, document
import v6_focus as focus
import v6_focus_openapi as api
import v6_primary as primary
from v6_metrics import InvalidEvidence
from v6_store import canonical


PARENT = sorted(focus.PARENTS)[0]
CHILD = sorted(focus.members(PARENT))[0]
ONE = dict(parent=None, child=CHILD)
FAMILY = dict(parent=PARENT, child=None)
INVALID = ((None, None), (PARENT, CHILD), ("", CHILD), (PARENT, ""),
           ("ALL", None), (None, "ALL"), (CHILD, None), (None, PARENT),
           (None, "B000000000"), (PARENT.lower(), None), (None, [CHILD]), (False, None))


def subset(allowed):
    rows = [row for row in document()["data"]["list"] if row["asins"][0]["asin"] in allowed]
    return dict(code=0, data=dict(total=len(rows), length=len(rows), list=rows))


class ManualScope(unittest.TestCase):
    def test_every_parent_and_child_matches_the_same_daily_projection(self):
        params = api.query(SID, DAY)
        all_facts, all_rows = api.decode(SCOPE, DAY, params, canonical(document()).encode())
        for parent, child, allowed in (
            *((p, None, focus.members(p)) for p in sorted(focus.PARENTS)),
            *((None, c, {c}) for c in sorted(focus.CHILDREN)),
        ):
            with self.subTest(parent=parent, child=child):
                filtered = api.manual_query(SID, DAY, parent=parent, child=child)
                self.assertEqual(filtered, dict(params, length=len(allowed), search_value=sorted(allowed)))
                doc = subset(allowed)
                doc["data"].update(search_value=sorted(allowed), search_field="asin", offset=0, page=1)
                facts, rows = api.manual_decode(SCOPE, DAY, filtered, canonical(doc).encode(),
                                               parent=parent, child=child)
                self.assertEqual(facts, {k: all_facts[k] for k in allowed})
                expected = [r for r in all_rows if r["child_asin"] in allowed]
                self.assertEqual(rows, [dict(r, row_no=i) for i, r in enumerate(expected, 1)])

    def test_no_invalid_selection_can_widen_to_the_normal_query(self):
        full = canonical(document()).encode()
        params = api.query(SID, DAY)
        for parent, child in INVALID:
            with self.subTest(parent=parent, child=child):
                with self.assertRaises(InvalidEvidence):
                    api.manual_query(SID, DAY, parent=parent, child=child)
                with self.assertRaises(InvalidEvidence):
                    api.manual_decode(SCOPE, DAY, params, full, parent=parent, child=child)
        for sid, day in ((True, DAY), (0, DAY), ("123", DAY), (SID, datetime(2026, 12, 18))):
            with self.assertRaises(InvalidEvidence):
                api.manual_query(sid, day, **ONE)
        for selection in (ONE, FAMILY):
            small = api.manual_query(SID, DAY, **selection)
            raw = canonical(subset(small["search_value"])).encode()
            for given, wire in ((params, raw), (small, full), (small, raw)):
                with self.assertRaises(InvalidEvidence):
                    api.decode(SCOPE, DAY, given, wire)
            for given, wire in ((params, raw), (small, full), (params, full)):
                with self.assertRaises(InvalidEvidence):
                    api.manual_decode(SCOPE, DAY, given, wire, **selection)

    def test_no_substitution_even_for_valid_siblings_or_same_size_results(self):
        params = api.manual_query(SID, DAY, **FAMILY)
        doc = subset(focus.members(PARENT))
        outsider = subset(focus.CHILDREN - focus.members(PARENT))["data"]["list"][0]
        other = sorted(focus.members(PARENT))[1]
        with self.assertRaises(InvalidEvidence):
            api.manual_decode(SCOPE, DAY, api.manual_query(SID, DAY, **ONE),
                              canonical(subset({other})).encode(), **ONE)
        for replacement in (outsider, doc["data"]["list"][0]):
            changed = deepcopy(doc)
            changed["data"]["list"][-1] = replacement
            with self.assertRaises(InvalidEvidence):
                api.manual_decode(SCOPE, DAY, params, canonical(changed).encode(), **FAMILY)
        for overrides in (dict(length=28), dict(search_value=params["search_value"][::-1]),
                          dict(search_value=[other]), dict(offset=False), dict(force=True)):
            with self.assertRaises(InvalidEvidence):
                api.manual_decode(SCOPE, DAY, {**params, **overrides}, canonical(doc).encode(), **FAMILY)

    def test_singleton_still_requires_exact_scope_count_envelope_and_ratios(self):
        params = api.manual_query(SID, DAY, **ONE)
        for level in ("response", "data", "row"):
            changes = [dict(sid=SID+1), dict(profile_id="999"), dict(currency_code="EUR"),
                       dict(start_date="2026-12-17"), dict(stat_scope="other"), dict(store_name="other")]
            if level == "row":
                changes += [dict(ad_sales_amount=None), dict(volume=True), dict(tacos="99"),
                            dict(price_list=[dict(sid=SID+1, seller_sku="foreign")])]
            else:
                changes += [dict(total=True), dict(length=True), dict(offset=1), dict(total=2),
                            dict(page=2), dict(has_more=True), dict(search_value=sorted(focus.CHILDREN))]
            for change in changes:
                doc = subset({CHILD})
                obj = {"response": doc, "data": doc["data"], "row": doc["data"]["list"][0]}[level]
                obj.update(change)
                with self.subTest(level=level, change=change), self.assertRaises(InvalidEvidence):
                    api.manual_decode(SCOPE, DAY, params, canonical(doc).encode(), **ONE)


class ManualTransport(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.authenticate.return_value = "fixture"
        self.api.request.side_effect = lambda send, **kwargs: send()
        self.api.transport.post.return_value = SimpleNamespace(status_code=200, content=b"source")
        self.connect = self.enterContext(patch.object(primary, "connect", return_value=nullcontext(self.api)))
        self.reader = primary.Primary(self.enterContext(ExitStack()))
        self.guard = Mock()

    def test_reuses_auth_guard_and_limiter_on_exact_scopes(self):
        for selection in (ONE, FAMILY):
            with patch.object(primary, "query", side_effect=AssertionError("ordinary query")):
                actual, raw = self.reader.read_manual(SID, DAY, self.guard, **selection)
            self.assertEqual((actual, raw), (api.manual_query(SID, DAY, **selection), b"source"))
            call = self.api.transport.post.call_args
            self.assertEqual(call.args, (primary.API_ORIGIN + primary.PRODUCT_PERFORMANCE_PATH,))
            self.assertEqual(call.kwargs["json"], actual)
            self.api.signed_query.assert_called_with("fixture", actual)
            self.api.sleep.assert_called_with(1.25)
            self.assertEqual(self.api.request.call_args.kwargs["rate_limit_codes"],
                             (primary.RATE_LIMIT, primary.PRODUCT_PERFORMANCE_RATE_LIMIT))
        regular, _ = self.reader.read(SID, DAY, sorted(focus.CHILDREN), self.guard)
        self.assertEqual(regular, api.query(SID, DAY))
        self.connect.assert_called_once_with(SID, permit=self.guard)
        self.api.authenticate.assert_called_once()
        self.assertEqual(self.api.transport.post.call_count, 3)
        self.assertEqual(self.guard.call_count, 7)
        with self.assertRaises(InvalidEvidence):
            self.reader.read_manual(SID+1, DAY, self.guard, **ONE)
        self.assertEqual(self.api.transport.post.call_count, 3)

    def test_invalid_selection_and_regular_subset_rejected_before_transport(self):
        for parent, child in INVALID:
            with self.assertRaises(InvalidEvidence):
                self.reader.read_manual(SID, DAY, self.guard, parent=parent, child=child)
        for children in ([CHILD], sorted(focus.members(PARENT))):
            with self.assertRaises(InvalidEvidence):
                self.reader.read(SID, DAY, children, self.guard)
        self.connect.assert_not_called()
        self.guard.assert_not_called()

    def test_guard_and_rate_failure_never_expand_the_requested_scope(self):
        self.guard.side_effect = [None, None, InvalidEvidence("stop")]
        with self.assertRaisesRegex(InvalidEvidence, "stop"):
            self.reader.read_manual(SID, DAY, self.guard, **FAMILY)
        self.api.transport.post.assert_not_called()
        self.guard.side_effect = None
        self.api.request.side_effect = primary.RateLimitError("private")
        with self.assertRaisesRegex(InvalidEvidence, "^openapi_rate_limited$"):
            self.reader.read_manual(SID, DAY, self.guard, **ONE)
        self.api.transport.post.assert_not_called()
        self.api.authenticate.assert_called_once()
