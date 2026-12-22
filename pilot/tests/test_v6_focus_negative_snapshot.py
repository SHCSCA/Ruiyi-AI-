"""Offline #53 campaign snapshot selection and independent #1 operation evidence."""
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from lx_collect_routes import Job, PATHS
from lx_contract import V3_VERSION
import v6_ad_archive as archive
import v6_ad_routes as ads
import v6_focus as focus
import v6_focus_negative_snapshot as snapshots
import v6_negative_history as history
from v6_metrics import InvalidEvidence, VERSION, bounds
from v6_release import manifest_hash
from v6_store import canonical, digest, scope_of


SCOPE = SHOP, SID, PROFILE = ("GOTONOVO-US", 51, "8765123498761234")
CID, GID = "987654321012345678", "8765123456789123"
DAY = date(2026, 12, 21)
PREV = DAY-timedelta(days=1)
T = bounds(DAY)[0]+timedelta(hours=4)
SECOND = timedelta(seconds=1)
RELEASE = focus.MIN_RELEASE+13
V3 = VERSION+"+"+V3_VERSION
PATH = PATHS[53]
Q = ads.Scope(PREV, DAY, PROFILE, CID, GID, SHOP, RELEASE)
EMPTY = [ads.Batch(DAY, PATH, variant) for variant in ("keyword", "target")]


def previous(variant, stamp, source="bulk_store", first=None):
    return ads.Batch(stamp.astimezone(ads.PT).date(), PATH, variant, "captured",
                     digest(variant+str(stamp)), digest("legacy"), stamp, V3, source, rows=4,
                     first_received_at=first or stamp)


class CampaignSnapshots(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus, "active", return_value=True))
        self.enterContext(patch.object(focus, "independent", return_value=True))
        self.binding = self.enterContext(patch.object(snapshots, "bound", return_value=SCOPE))
        self.ctx = dict(store_id=SHOP, sid=SID, stage="preview", release_kind="focus",
                        release_id=RELEASE, scope_id=focus.data_scope(SID), first=PREV, last=DAY,
                        published=T+timedelta(hours=1), batches={d:digest(str(d)) for d in (PREV, DAY)})
        self.ctx["manifest_sha256"] = manifest_hash("preview", SHOP, self.ctx["scope_id"], self.ctx["batches"])
        self.batches, self.pages, self.bad, self.calls = [], {}, set(), []
        self.events = []

    def add(self, role="keyword", when=T, total=1, *, version=V3, span=0, **changes):
        first = when-timedelta(seconds=span)
        day = when.astimezone(ads.PT).date()
        job = Job(53, SID, str(day), PROFILE, target_type=role, campaign_id=CID)
        scope = dict(scope_of(job.path, job.filters), profile_id=PROFILE)
        bid = digest(job.key+str(len(self.batches)))
        meta = dict(variant=role, bid=bid, signature=digest(canonical(scope)), scope=scope, currency="USD",
                    origin="response", state="captured" if total else "empty",
                    first_day=day, last_day=day, end=when, verified=when+SECOND, expected=total,
                    count=total, pages=2 if span else 1, clear=True, prior=None, first=first)
        meta.update(changes)
        self.batches.append((version, meta))
        query = job.request(1000, 1, 0, None)
        n = 1 if span else total
        self.pages[bid] = [[1, query, n, total, first, n, n]]
        if span:
            self.pages[bid].append([2, dict(query, cursor_sha256=digest("cursor")), total-1,
                                    total, when, total-1, total-1])
        return bid

    def execute(self, sql, args):
        self.calls.append((sql, args))
        if sql == snapshots._HEADS:
            self.assertEqual(args, (*SCOPE[:2], PATH, V3, CID, PROFILE, self.ctx["published"], self.ctx["published"]))
            self.assertIn("lead(b.received_at)", sql)
            self.assertIn("scope#>>'{filters,campaign_id}'", sql)
            self.assertNotIn("state IN", sql)
            winners = []
            for role in ("keyword", "target"):
                choices = [m for v, m in self.batches if v == V3 and m["variant"] == role and
                           m["end"] <= self.ctx["published"] and
                           (not m["verified"] or m["verified"] <= self.ctx["published"])]
                choices.sort(key=lambda m:(m["end"],m["bid"]), reverse=True)
                if choices:
                    row = dict(choices[0], prior=choices[1]["end"] if len(choices)>1 else None)
                    winners.append(tuple(row.values()))
            return winners
        if sql == snapshots._PAGES:
            return SimpleNamespace(fetchall=lambda:self.pages[args[0]])
        if sql == snapshots._CHECK:
            bid, profile, campaign, role, copy = args
            self.assertEqual((profile,campaign,role),(PROFILE,CID,copy))
            self.assertIn("count(DISTINCT (a->>'ad_group_id',a->>'target_id'))", sql)
            self.assertIn("jsonb_typeof(a->'ad_group_id')='null'", sql)
            self.assertIn("a->>'negative_match_type'=''", sql)
            n = sum(page[2] for page in self.pages[bid])
            return SimpleNamespace(fetchone=lambda:(n, n, bid not in self.bad))
        if "WITH scoped AS NOT MATERIALIZED" in sql:
            self.assertIn("v6.ods_record", sql)
            self.assertIn("target_id=ANY", sql)
            self.assertEqual(args[-5:], [PROFILE,CID,GID,["99"],[]])
            return self.events
        self.fail(sql[:100])

    def merge(self, previous_refs=None, q=Q):
        return snapshots.merge(self, self.ctx, q, EMPTY if previous_refs is None else previous_refs)

    def test_both_current_roles_have_independent_clocks_and_full_cursor_validation(self):
        bid = self.add(total=2, span=3)
        second = self.add("target", when=T+SECOND)
        keyword, target = self.merge()
        self.assertEqual((keyword.batch_id, keyword.state, keyword.rows, keyword.first_received_at),
                         (bid, "captured", 2, T-3*SECOND))
        self.assertEqual((target.batch_id, target.source, target.received_at), (second, "response", T+SECOND))
        sql, args = archive._negative_query(self.ctx, Q, [keyword,target], False, "")
        self.assertIn("v6.ods_record", sql)
        self.assertEqual(args[:5], [bid,PROFILE,CID,GID,False])
        self.assertNotIn("v6.negative_snapshot", sql)

    def test_later_empty_receipt_prevents_stale_hits_and_store_wide_role_fallback(self):
        bid = self.add(total=0)
        refs = [previous("keyword", T-SECOND), previous("target", T-SECOND)]
        keyword, target = self.merge(refs)
        self.assertEqual((keyword.state, keyword.batch_id, keyword.rows), ("empty",bid,0))
        self.assertEqual((target.state, target.batch_id), ("missing",None))
        self.assertEqual(archive._negative_query(self.ctx,Q,[keyword,target],True,""),(None,[]))
        self.assertFalse(any(sql == snapshots._CHECK for sql,_ in self.calls))

    def test_prior_v1_or_future_ods_cannot_dislodge_accepted_bulk(self):
        refs = [previous("keyword", T-SECOND), previous("target", T-SECOND)]
        self.add(version="early-v1")
        self.add("target", T+timedelta(hours=5))
        self.assertEqual(self.merge(refs), refs)
        self.assertEqual(len(self.calls),1)
        self.add(when=T-2*SECOND)
        self.assertEqual(self.merge(refs), refs)

    def test_cross_day_pair_and_ineligible_winner_do_not_restore_previous_day(self):
        self.add("target", T-timedelta(days=1))
        self.add(when=T-timedelta(days=1))
        self.add()
        keyword, target = self.merge()
        self.assertEqual((keyword.state,target.state),("captured","missing"))
        self.calls.clear()
        old = replace(Q, end=PREV)
        keyword, target = self.merge(q=old)
        withheld = ads._negative_in_period(self.ctx,old,keyword)
        self.assertEqual((withheld.state,withheld.reason,withheld.batch_id),("missing","snapshot_outside_period",None))
        self.assertEqual(target.state,"missing")
        self.assertEqual(len(self.calls),1)

    def test_same_day_campaign_bulk_can_provide_the_other_role(self):
        self.add()
        other = previous("target", T-SECOND, source="bulk_campaign")
        self.assertEqual(self.merge([EMPTY[0],other])[1],other)

    def test_ties_and_overlapping_intervals_are_never_resolved_by_batch_id(self):
        self.add(total=2,span=4)
        self.assertEqual(self.merge([previous("keyword",T-SECOND),EMPTY[1]])[0].state,"conflict")
        self.add(when=T)
        self.assertEqual(self.merge()[0].reason,"ambiguous_negative_snapshot")
        self.add(when=T+2*SECOND, total=2,span=2)
        self.assertEqual(self.merge()[0].state,"conflict")
        self.add(when=T+3*SECOND)
        self.assertEqual(self.merge()[0].state,"captured")

    def test_incomplete_latest_never_reverts_to_old_ods_or_bulk(self):
        prior = [previous("keyword",T-4*SECOND), EMPTY[1]]
        for kv in (dict(origin="extracted"),dict(currency="EUR"),dict(verified=None),dict(first_day=PREV),
                   dict(signature="0"*64),dict(state="partial"),dict(state="quarantine"),dict(clear=False),
                   dict(expected=3),dict(pages=2),dict(first=None),dict(verified=T-SECOND)):
            with self.subTest(kv=kv):
                self.batches.clear()
                self.add(when=T-SECOND)
                self.add(**kv)
                keyword, _ = self.merge(prior)
                self.assertEqual(keyword.state,"conflict")
                self.assertIsNone(archive._negative_query(self.ctx,Q,[keyword],False,"")[0])

    def test_wrong_campaign_profile_cursor_rows_or_page_clock_blocks_entire_variant(self):
        for mutate in (lambda p:p[0][1].update(campaign_id=987),lambda p:p[0][1].update(sid=32),
                       lambda p:p[1][1].pop("cursor_sha256"),lambda p:p[1][1].update(target_type="target"),
                       lambda p:p[0][1].update(next_token="opaque"),lambda p:p[1].__setitem__(6,44),
                       lambda p:p[1].__setitem__(4,T+SECOND),lambda p:p[0].__setitem__(4,T)):
            self.batches.clear()
            bid = self.add(total=2,span=2)
            mutate(self.pages[bid])
            self.assertEqual(self.merge()[0].state,"conflict")
        self.batches.clear()
        self.bad.add(self.add())
        self.assertEqual(self.merge()[0].state,"conflict")

    def test_group_scope_profile_and_dates_must_be_bound_before_lookup(self):
        for patch_q in (dict(ad_group_id=None),dict(campaign_id="0"),dict(profile_id="131"),
                        dict(store_id="other"),dict(release_id=13),dict(start=PREV-timedelta(days=1))):
            with self.assertRaises(InvalidEvidence):
                self.merge(q=replace(Q,**patch_q))
        self.binding.return_value = (SHOP, 7, PROFILE)
        with self.assertRaises(InvalidEvidence):
            self.merge()
        self.assertFalse(self.calls)

    def test_event_match_is_never_replaced_by_a_later_snapshot(self):
        bid = self.add()
        keyword, _ = self.merge()
        self.events = [(bid,1,1,T,PROFILE,CID,GID,"99","faucet","negativeKeyword","negativePhrase","enabled")]
        event = dict(object_type="NEGATIVE_KEYWORD",level="group",object_id="99",object_name="faucet",
                     occurred_at=T-SECOND,negative_match_type=None,negative_details={"text":"faucet"})
        history.annotate(self,self.ctx,Q,keyword,[event])
        proof = event["configuration_evidence"]
        self.assertEqual((proof["status"],proof["match_type"],proof["relative_to_event"]),
                         ("matched","negativePhrase","after"))
        self.assertIsNone(event["negative_match_type"])
        event["negative_match_type"] = "negativeExact"
        history.annotate(self,self.ctx,Q,keyword,[event])
        self.assertEqual(event["configuration_evidence"],{"status":"conflict"})
        self.assertEqual(event["negative_match_type"],"negativeExact")
        self.events = [(bid,1,1,T,PROFILE,CID,"123","99","faucet","negativeKeyword","negativePhrase","enabled")]
        with self.assertRaises(InvalidEvidence):
            history.annotate(self,self.ctx,Q,keyword,[event])
