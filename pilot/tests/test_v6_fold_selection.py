"""Synthetic DST fall-back. Run the real selector and native timeline with a fake SQL cursor."""
from dataclasses import astuple, replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import HTTPException
import test_v6_native_operations as fixture
import v6_ad_archive as archive
import v6_ad_routes as ads
import v6_fold_selection as fold
import v6_native_operations as native
from v6_metrics import InvalidEvidence, bounds
from v6_release import days
from v6_store import canonical, digest, scope_of

FIRST, LAST = date(2026, 10, 26), date(2026, 11, 1)
DAY = timedelta(days=1)
PERIOD = days(FIRST, LAST)
KEY = LAST, ads.LOG, "campaigns"
STORE, SID, PROFILE = fixture.SCOPE
SAFE, HELD = fixture.CAMPAIGN, "9007199254740993"
PROOF = digest("replayed both runs")


def position(i):
    cid = HELD if i == 5 else str(9100 + i)
    wall = datetime(2026, 11, 1, 1, i, 23, 123456)
    raw = fixture.operation(campaign_id=cid, object_id=cid, ad_group_name=None,
                            operate_time=wall.isoformat(sep=" "))
    return [7, 437+i, LAST, cid, wall, PROOF, digest(canonical(raw)), raw, fixture.STAMP, 1000, True]


class Warehouse:
    """Model SQL results only. Selection, page validation and replay are not stubbed."""
    def __init__(self):
        self.headers, self.pages, self.batches = [], [], {}
        self.rows = [position(i) for i in range(6)]
        self.count, self.valid, self.installed = 7713, True, True
        self.vetoes, self.calls, self.projections = [], [], []
        for role in fixture.ROLES:
            request = dict(sid=SID, start_date=str(FIRST), end_date=str(LAST), length=1000,
                           sponsored_type="sp", operate_type=role, log_source="all")
            scope = dict(scope_of(ads.LOG, request), profile_id=PROFILE)
            total, pages = (7719, 8) if role == "campaigns" else (0, 1)
            bid = digest("batch/" + role)
            b = ads.Candidate(bid, ads.LOG, digest(canonical(scope)), scope, SID, "USD",
                              "test-v3", fixture.STAMP, "response", "captured" if total else "empty",
                              True, total, total, pages, False)
            self.headers.append((*astuple(b), FIRST, LAST))
            self.batches[bid] = b
            if total:
                self.campaign = b
            for p in range(pages):
                self.pages.append((bid, p+1, dict(request, offset=p*1000),
                                   total, min(1000, total-p*1000), fixture.STAMP))

    def execute(self, sql, args=()):
        self.calls.append(sql)
        if "FROM v6.sys_batch" in sql and "ANY(%s::text[])" in sql:
            return self.headers
        if "SELECT batch_id,page_no,request,total,row_count,observed_at" in sql:
            return self.pages
        if "SELECT p.bid,count(DISTINCT" in sql:
            return [(self.campaign.batch_id, self.count, self.valid)]
        if "to_regclass('v6.sp_log_wall_clock')" in sql:
            return SimpleNamespace(fetchone=lambda: (self.installed,))
        if sql == fold._RECORDS:
            assert args == (STORE, self.campaign.scope_id, self.campaign.batch_id)
            return SimpleNamespace(fetchall=lambda: self.rows)
        if "bool_and(campaign_id<>" in sql:
            campaign, batch, day = args
            assert (batch, day) == (self.campaign.batch_id, LAST)
            self.vetoes.append(campaign)
            return SimpleNamespace(fetchone=lambda: (bool(self.rows) and all(r[3] != campaign for r in self.rows),))
        if sql == native._PERIODS:
            return [(b.batch_id, b.scope_id, b.filters["operate_type"], FIRST, LAST, b.state,
                     b.received_at, b.version) for b in (self.batches[k] for k in args["bids"])]
        if sql == native._ROWS:
            return self.projections
        raise AssertionError(sql[:100])

    def select(self, first=FIRST, last=LAST):
        return ads.select_batches(self, fixture.CTX, first, last, PROFILE, [ads.LOG])


class DayEvidence(TestCase):
    def test_complete_epoch_and_role_boundaries(self):
        db = Warehouse()
        self.assertEqual((bounds(LAST)[1]-bounds(LAST)[0]).total_seconds(), 25*3600)
        refs = db.select()
        self.assertEqual(len(refs), 49)
        for key, ref in refs.items():
            self.assertEqual(ref.state, "unprojected" if key == KEY else
                             "captured" if key[-1] == "campaigns" else "empty")
            self.assertEqual(ref.reason, fold.REASON if key == KEY else None)
            self.assertEqual(ref.first_received_at, fixture.STAMP)
        self.assertEqual(db.select(FIRST, FIRST)[FIRST, ads.LOG, "campaigns"], refs[FIRST, ads.LOG, "campaigns"])
        self.assertEqual(db.select(LAST, LAST)[KEY], refs[KEY])
        self.assertEqual(db.vetoes, [])
        self.assertEqual(archive._next(refs[KEY]), "inspect_receipts")
        self.assertIn("NOT EXISTS", fold._RECORDS)
        self.assertIn("split_part(d.event_id,':',2)", fold._RECORDS)
        self.assertIn("split_part(d.event_id,':',3)", fold._RECORDS)

    def test_exception_is_bound_to_one_original_window_and_one_release_cutoff(self):
        db = Warehouse()
        b = db.campaign
        self.assertTrue(fold.reviewed_window((b, FIRST, LAST)))
        for entry in ((b, FIRST+DAY, LAST), (b, FIRST, LAST-DAY),
                      (replace(b, pages=7), FIRST, LAST), (replace(b, received=7718), FIRST, LAST),
                      (replace(b, source="extracted"), FIRST, LAST),
                      (replace(b, endpoint=ads.QUERY), FIRST, LAST)):
            self.assertFalse(fold.reviewed_window(entry))
        ctx = dict(fixture.CTX, published=fixture.STAMP-timedelta(microseconds=1))
        earlier = ads.select_batches(db, ctx, FIRST, LAST, PROFILE, [ads.LOG])
        self.assertEqual({r.state for r in earlier.values()}, {"missing"})
        other = ads.select_batches(db, fixture.CTX, FIRST, LAST, "22", [ads.LOG])
        self.assertEqual({r.state for r in other.values()}, {"missing"})
        self.assertNotIn(fold._RECORDS, db.calls)

    def test_a_newer_failed_day_blocks_recovery_for_that_day_only(self):
        db = Warehouse()
        later = replace(db.campaign, version="test-v4", batch_id=digest("failed day"),
                        state="partial", verified=False, pages=1)
        db.headers.append((*astuple(later), LAST, LAST))
        result = fold.scoped(db, db.select(), SAFE)
        self.assertEqual(result[KEY].reason, "incomplete_or_blocked_batch")
        self.assertEqual(result[KEY].batch_id, later.batch_id)
        self.assertEqual(db.vetoes, [])
        self.assertTrue(all(result[d, ads.LOG, "campaigns"].state == "captured" for d in PERIOD[:-1]))

    def assert_rejected(self, db):
        refs = db.select()
        result = fold.scoped(db, refs, SAFE)
        self.assertTrue(all(result[d, ads.LOG, "campaigns"].state not in ads.OK for d in PERIOD))
        self.assertEqual(db.vetoes, [])

    def test_guarded_receipt_requires_disjoint_7713_and_all_six_coordinates(self):
        for n, valid, installed in ((7719, True, True), (7714, True, True), (7712, True, True),
                                    (7713, False, True), (7713, True, False)):
            db = Warehouse()
            db.count, db.valid, db.installed = n, valid, installed
            with self.subTest(n=n, valid=valid, installed=installed):
                self.assert_rejected(db)
        for col, bad in ((0, 8), (1, 0), (1, 438), (1, 1001), (2, FIRST), (3, SAFE),
                         (4, datetime(2026, 11, 1, 1, 44)), (5, digest("other run")),
                         (6, digest("other original")), (7, None), (8, fixture.STAMP+DAY),
                         (9, 999), (10, False)):
            db = Warehouse()
            db.rows[0][col] = bad
            with self.subTest(col=col, bad=bad):
                self.assert_rejected(db)
        for length in (0, 5, 7):
            db = Warehouse()
            db.rows = [position(i) for i in range(length)]
            self.assert_rejected(db)
        db = Warehouse()
        db.pages.pop(6)
        self.assert_rejected(db)
        db = Warehouse()
        db.pages[6][2]["offset"] -= 1
        self.assert_rejected(db)

    def test_rehashing_wrong_clock_identity_or_level_does_not_authorize_a_day(self):
        for key, value in (
            ("sid", SID+1), ("campaign_id", SAFE), ("object_id", SAFE), ("report_date", str(FIRST)),
            ("ad_group_id", "111"), ("ad_group_name", "group"), ("profile_id", "123"),
            ("profileId", "321"), ("sponsored_type", "sb"), ("operate_type", "adGroups"),
            ("currency_code", "EUR"), ("operate_time", "2026-11-01T01:00:23.123456-07:00"),
            ("operate_time", "2026-11-01T01:00:23.123456-08:00"),
            ("operate_time", "2026-11-01T09:00:23.123456Z"), ("operate_time", "2026-11-01 02:00:00"),
            ("operate_time", "2026-03-08 02:30:00"), ("operate_time", "2026-11-01 01:61:01"),
            ("operate_time", None), ("ad_group_id", None), ("ad_group_name", None)):
            db = Warehouse()
            row = db.rows[0]
            if value is None:
                del row[7][key]
            else:
                row[7][key] = value
            row[6] = digest(canonical(row[7]))
            with self.subTest(key=key, value=value):
                self.assert_rejected(db)
        db = Warehouse()
        db.rows[0][8] = datetime(2026, 11, 1, 8, 59, tzinfo=timezone.utc)
        self.assert_rejected(db)

    def test_a_scope_cannot_overwrite_the_account_or_reopen_a_different_failure(self):
        db = Warehouse()
        refs = db.select()
        safe = fold.scoped(db, refs, SAFE)
        self.assertEqual(safe[KEY].state, "captured")
        self.assertIsNone(safe[KEY].reason)
        self.assertEqual(refs[KEY].reason, fold.REASON)
        self.assertEqual([k for k in refs if safe[k] != refs[k]], [KEY])
        self.assertIs(fold.scoped(db, refs, HELD), refs)
        self.assertEqual(db.vetoes, [SAFE, HELD])
        self.assertNotIn(HELD, canonical(safe[KEY].evidence()))
        for invalid in (None, "", "0", "01", "123x"):
            self.assertIs(fold.scoped(db, refs, invalid), refs)
        for bad in (dict(source="extracted"), dict(day=FIRST), dict(variant="keywords"),
                    dict(endpoint=ads.QUERY), dict(first_received_at=None),
                    dict(first_received_at=bounds(LAST)[0])):
            with self.assertRaisesRegex(InvalidEvidence, "invalid_day_only_evidence"):
                fold.scoped(db, {KEY: replace(refs[KEY], **bad)}, SAFE)
        for changes in (dict(reason="projection_count_mismatch"), dict(state="conflict")):
            other = {KEY: replace(refs[KEY], **changes)}
            self.assertIs(fold.scoped(db, other, SAFE), other)
        self.assertEqual(db.vetoes, [SAFE, HELD])
        db.rows.clear()
        self.assertIs(fold.scoped(db, refs, SAFE), refs)


class AuthorizedRead(TestCase):
    def setUp(self):
        self.enterContext(patch.object(ads.focus, "active", return_value=True))
        self.enterContext(patch.object(ads.focus, "independent", return_value=True))
        self.enterContext(patch.object(native, "bound", return_value=fixture.SCOPE))

    def test_affected_campaign_loses_one_day_and_group_only_never_probes(self):
        db = Warehouse()
        for campaign, wide, withheld in ((HELD, True, [str(LAST)]), (SAFE, False, []), (HELD, False, [])):
            seen = []
            result = native.read(db, fixture.CTX, fixture.SCOPE, FIRST, LAST, campaign, fixture.GROUP,
                                 campaign_access=wide, withheld_days=seen)
            self.assertEqual(seen, withheld)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["days"], list(map(str, PERIOD[:-1])))
            self.assertNotIn(str(LAST), result["operations"]["days"])
            self.assertIsNone(native.read(db, fixture.CTX, fixture.SCOPE, LAST, LAST, campaign,
                                         fixture.GROUP, campaign_access=wide))
        self.assertEqual(db.vetoes, [HELD, HELD])

    def test_unaffected_campaign_preserves_order_of_two_distinct_offset_events(self):
        db = Warehouse()
        refs = db.select()
        for i, offset in enumerate(("-07:00", "-08:00"), 1):
            raw = fixture.operation(operate_time=f"{LAST}T01:15:00{offset}", ad_group_name=None)
            db.projections.extend(fixture.projected(raw, day=LAST, page=7, row=i, refs=refs))
        withheld = []
        result = native.read(db, fixture.CTX, fixture.SCOPE, FIRST, LAST, SAFE, fixture.GROUP,
                             campaign_access=True, withheld_days=withheld)
        self.assertEqual(db.vetoes, [SAFE])
        self.assertEqual(withheld, [])
        self.assertEqual((result["status"], result["days"]), ("ready", list(map(str, PERIOD))))
        self.assertEqual(result["unique_events"], 2)
        self.assertEqual([v["row"] for v in result["items"]], [2, 1])
        times = [v["occurred_at"].astimezone(timezone.utc) for v in result["items"]]
        self.assertEqual(times[0]-times[1], timedelta(hours=1))
        self.assertNotIn(HELD, canonical(fixture.public(result)))

    def test_campaign_recovery_after_permission_check_and_only_for_wide_timeline(self):
        db = Warehouse()
        q = ads.Scope(LAST, LAST, PROFILE, SAFE, fixture.GROUP)
        access = self.enterContext(patch("v6_campaigns.require_focus_group"))
        self.enterContext(patch.object(ads, "_timeline", return_value={"items": []}))
        self.enterContext(patch("v6_event_context.annotate"))
        access.side_effect = HTTPException(403)
        with self.assertRaises(HTTPException):
            ads._read(db, fixture.CTX, "timeline", q)
        self.assertEqual(db.calls, [])
        access.side_effect = None
        result = ads._read(db, fixture.CTX, "timeline", q, include_campaign=False)
        self.assertFalse(access.call_args.kwargs["campaign_wide"])
        self.assertEqual(db.vetoes, [])
        self.assertEqual(result["coverage"][0]["available"], 6)
        result = ads._read(db, fixture.CTX, "timeline", q, include_campaign=True)
        self.assertTrue(access.call_args.kwargs["campaign_wide"])
        self.assertEqual(db.vetoes, [SAFE])
        self.assertEqual(result["coverage"][0]["available"], 7)
        result = ads._read(db, fixture.CTX, "timeline", replace(q, campaign_id=HELD), include_campaign=True)
        self.assertEqual(result["coverage"][0]["available"], 6)
        self.assertEqual(result["status"], "partial")
