"""Offline calendar checks using real MCP operation wire bytes and a synthetic read cursor."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import patch

import test_v6_execution_routes as fixture
import v6_execution_routes as operations
import v6_operation_coverage as calendar
from v6_lingxing_read import CAMPAIGN, LOG
from v6_metrics import InvalidEvidence, PT, bounds
from v6_store import canonical, digest


SCOPE, DAY, T = fixture.SCOPE, fixture.D, fixture.T
CAMPAIGN_ID = "230"
DELTA = timedelta(days=1)


def packet(kind="bid", *, day=DAY, at=T, rows=(), filters=None, scope=SCOPE, tool=LOG):
    """Build a stand-alone capture, including one real header for an empty query."""
    store, _, profile = scope
    query = dict(profile_id=profile, order=[], report_date=f"{day} - {day}",
                 log_type="api_log", operate_type=[kind])
    if kind == "budget":
        query.update(campaign_id=["811", CAMPAIGN_ID], module_name=["TimingTactics"])
    query.update(filters or {})
    chunks = [rows[i:i+100] for i in range(0, len(rows), 100)] or [[]]
    pages, records, trace = [], [], []
    for no, part in enumerate(chunks, 1):
        stamp = at + timedelta(seconds=no-1)
        attrs = dict(query=dict(query, page=no), at=stamp.isoformat())
        data = dict(success=True, code=1, recordsFiltered=len(rows), data=part)
        body = canonical(dict(success=True, code=1, data=data)).encode()
        sha = digest(body)
        oid = digest(canonical([store, "lingxing-mcp", tool, sha, attrs]))
        trace.append([stamp.isoformat(), sha])
        pages.append([no, len(part), oid, body, sha, stamp, attrs])
        records.extend([no, oid, *entry] for entry in operations.business(data, LOG, store, profile, day, day))
    key = digest(canonical([*scope, tool, query, trace]))
    cap = [key, day, day, at, stamp, stamp, "checked" if rows else "empty", len(rows), len(pages), query]
    return scope, tool, cap, pages, records


class Cursor:
    """Supply the latest rows at the SQL boundary, without any DB connection."""
    def __init__(self, *packets):
        self.packets = packets
        self.pages = []
        self.selected = {}
        self.valid = True

    def execute(self, sql, args):
        if sql == calendar._LATEST:
            self.params = args
            by_day = {}
            for scope, tool, cap, pages, records in self.packets:
                _, day, end, _, last, _, _, _, _, f = cap
                if (scope != (args["store"],args["sid"],args["profile"]) or tool != LOG
                        or not args["first"] <= day <= args["last"] or day != end):
                    continue
                kind, = f["operate_type"]
                keys = {"profile_id","order","report_date","log_type","operate_type"}
                if kind == "budget":
                    if (not args["allow_budget"] or f.get("module_name") != ["TimingTactics"]
                            or args["campaign"] not in f.get("campaign_id", [])):
                        continue
                    keys.update(("module_name","campaign_id"))
                if kind not in ("budget","bid") or set(f) - keys:
                    continue
                by_day.setdefault((day, kind), []).append((last, cap, pages, records))
            result = []
            for candidates in by_day.values():
                ordered = sorted(candidates, key=lambda x:x[0], reverse=True)
                stamp, cap, pages, records = ordered[0]
                valid = (self.valid and (len(ordered)==1 or ordered[1][0]!=stamp)
                         and len(pages)==cap[8] and len(records)==cap[7])
                self.selected[cap[0]] = pages, records
                result.append((*cap, valid, sum(len(p[3]) for p in pages)))
            return result
        assert sql in (operations._PAGES, operations._ROWS)
        shop, keys = args
        assert shop==SCOPE[0] and all(k in self.selected for k in keys)
        slot = int(sql == operations._ROWS)
        if not slot:
            self.pages.append(tuple(keys))
        return [(k,*r) for k in keys for r in self.selected[k][slot]]


class Coverage(TestCase):
    def setUp(self):
        self.enterContext(patch.object(calendar, "bound", return_value=SCOPE))

    def read(self, db, *, first=DAY, last=DAY, campaign=CAMPAIGN_ID, access=True, scope=SCOPE):
        return calendar.coverage(db, scope, first, last, campaign, campaign_access=access)

    def invalid(self, db, **kwargs):
        with self.assertRaisesRegex(InvalidEvidence, "^invalid_operation_coverage$"):
            self.read(db, **kwargs)

    def test_verified_empty_is_distinct_from_a_missing_day_and_a_later_partial_query(self):
        earlier = packet(at=T-timedelta(hours=1),rows=[fixture.bid(sponsored_type="sp")])
        chosen = packet(at=T)
        budget = packet("budget", at=T+DELTA)
        # A narrowed or multi-day request cannot displace a valid single-day query.
        multi = packet(at=T+timedelta(hours=1))
        multi[2][2] = DAY+DELTA
        db = Cursor(earlier, chosen, budget, multi, packet(at=T+DELTA,filters={"show_child":"1"}),
                    packet(at=T+DELTA,filters={"campaign_id":[CAMPAIGN_ID]}),
                    packet("budget",at=T+2*DELTA,filters={"campaign_id":["811"]}))
        result = self.read(db, first=DAY-DELTA, last=DAY+DELTA)
        self.assertEqual(result, [
            dict(day=str(DAY-DELTA), budget=None, bid=None),
            dict(day=str(DAY), budget="2026-12-15T18:28:51-08:00", bid="2026-12-14T18:28:51-08:00"),
            dict(day=str(DAY+DELTA), budget=None, bid=None)])
        self.assertEqual(set(db.pages[0]), {chosen[2][0], budget[2][0]})

    def test_exact_shard_and_account_query_do_not_require_an_event_on_the_selected_group(self):
        other = fixture.source(campaignId="811", sponsored_type="sb")
        bid = fixture.bid(campaignId="859", sponsored_type="sp", adGroupId="511")
        for allow in (True, False):
            db = Cursor(packet("budget",rows=[other]),packet(rows=[bid]))
            out = self.read(db,access=allow)
            stamp = T.astimezone(PT).isoformat(timespec="seconds")
            self.assertEqual(out, [dict(day=str(DAY),budget=stamp if allow else None,bid=stamp)])
            self.assertEqual(len(db.pages[0]),2 if allow else 1)
            self.assertEqual(db.params["campaign"],CAMPAIGN_ID if allow else None)

    def test_no_match_for_snapshots_wrong_account_shard_strategy_or_extra_filters(self):
        db = Cursor(packet(tool=CAMPAIGN),packet(scope=(SCOPE[0],2,SCOPE[2])),
                    packet(scope=(SCOPE[0],1,"721")),packet(scope=("other",1,SCOPE[2])),
                    packet("budget",filters={"campaign_id":["1230"]}),
                    packet("budget",filters={"module_name":["WebPage"]}),
                    packet("budget",filters={"show_child":"0"}),
                    packet(filters={"module_name":["TimingTactics"]}))
        self.assertEqual(self.read(db),[dict(day=str(DAY),budget=None,bid=None)])
        self.assertEqual(db.pages,[])
        for clause in ("c.store_id=%(store)s", "c.sid=%(sid)s", "c.profile_id=%(profile)s",
                       "c.first_day=c.last_day", "c.tool_id='ad_operation_log_standard'",
                       "ORDER BY last_seen DESC", "reviewed_at<=statement_timestamp()",
                       "jsonb_build_array(%(campaign)s::text)", "['profile_id','log_type'"):
            self.assertIn(clause,calendar._LATEST)

    def test_latest_invalid_capture_never_promotes_an_earlier_receipt(self):
        valid = packet(at=T-timedelta(minutes=1))
        current = packet(rows=[fixture.bid(sponsored_type="sp")])
        for mutation in (lambda c:c[3][0].__setitem__(3,b"changed"),
                         lambda c:c[3][0].__setitem__(2,"a"*64),
                         lambda c:c[4][0].__setitem__(2,2),
                         lambda c:c[4][0][-1].update(local_time="2026-12-14 09:12:13"),
                         lambda c:c[3][0][-1]["query"].update(page=2),
                         lambda c:c[2].__setitem__(0,"f"*64),
                         lambda c:c[2].__setitem__(7,0),
                         lambda c:c[2].__setitem__(4,T+DELTA),
                         lambda c:c[2].__setitem__(8,2),
                         lambda c:c[2].__setitem__(6,"empty"),
                         lambda c:c[4].clear(), lambda c:c[3].clear()):
            bad = deepcopy(current)
            mutation(bad)
            self.invalid(Cursor(valid,bad))
        self.invalid(Cursor(packet(),current))
        db=Cursor(current)
        db.valid=False
        self.invalid(db)

    def test_wrong_profile_date_and_mislabeled_budget_source_or_campaign_fail_closed(self):
        self.invalid(Cursor(packet(filters={"profile_id":"778"})))
        self.invalid(Cursor(packet(filters={"report_date":"2026-12-12 - 2026-12-12"})))
        self.invalid(Cursor(packet("budget", filters={"campaign_id":[CAMPAIGN_ID,CAMPAIGN_ID]})))
        self.invalid(Cursor(packet("budget", rows=[fixture.source(from_source="网页操作")])))
        self.invalid(Cursor(packet("budget", rows=[fixture.source(campaignId="812")])))
        self.invalid(Cursor(packet(day=DAY,at=T-2*DELTA)))
        self.invalid(Cursor(), scope=(SCOPE[0],2,SCOPE[2]))
        self.invalid(Cursor(), access=1)
        self.invalid(Cursor(), campaign="all")
        self.invalid(Cursor(), first=DAY-365*DELTA)

    def test_two_pages_use_the_last_actual_pt_second_and_validate_every_ordinal(self):
        capture = packet(rows=[fixture.bid(id=i, sponsored_type="sp") for i in range(1,102)],
                         at=T+timedelta(microseconds=120000))
        self.assertEqual(self.read(Cursor(capture))[0]["bid"], "2026-12-14T18:28:52-08:00")
        capture[3].pop(0)
        self.invalid(Cursor(capture))

    def test_cross_midnight_rejected_but_entire_late_receipt_is_valid(self):
        midnight = bounds(DAY)[1]
        rows = [fixture.bid(id=i, sponsored_type="sp") for i in range(1,102)]
        for offset in (0, 1):
            start = midnight + offset*DELTA - timedelta(seconds=1)
            db = Cursor(packet(), packet(at=start, rows=rows))
            self.invalid(db)
            self.assertFalse(db.pages)
        late = packet(at=midnight, rows=rows)
        self.assertEqual(self.read(Cursor(late))[0]["bid"], "2026-12-15T00:00:01-08:00")

    def test_same_pacific_date_across_both_occurrences_of_0100_is_valid(self):
        day = date(2026,11,1)
        start = datetime(2026,11,1,8,59,59,tzinfo=timezone.utc)
        rows = [fixture.bid(id=i,sponsored_type="sp",local_time=f"{day} 00:30:00")
                for i in range(1,102)]
        db = Cursor(packet(day=day, at=start, rows=rows))
        self.assertEqual(self.read(db,first=day,last=day)[0]["bid"],"2026-11-01T01:00:00-08:00")

    def test_cumulative_limits_apply_before_any_originals_even_across_batches(self):
        records = (packet(rows=[fixture.bid()]), packet("budget", rows=[fixture.source()]))
        size = sum(len(p[3]) for record in records for p in record[3])
        for limit, maximum in (("_MAX_ROWS",2),("_MAX_PAGES",2),("_MAX_BYTES",size)):
            with self.subTest(limit=limit), patch.object(calendar,"_BATCH_PAGES",1):
                db = Cursor(*records)
                with patch.object(calendar,limit,maximum-1):
                    self.invalid(db)
                self.assertFalse(db.pages)
                with patch.object(calendar,limit,maximum):
                    result = self.read(db)
                self.assertTrue(result[0]["bid"] and result[0]["budget"])
                self.assertEqual(len(db.pages),2)

    def test_deadline_spans_all_batches_and_is_checked_after_the_last_replay(self):
        now = [0]
        real = operations._verified
        def verify(*args):
            now[0] += 5
            return real(*args)
        with patch.object(calendar,"_MAX_SECONDS",8),patch.object(calendar,"_BATCH_PAGES",1), \
                patch.object(calendar,"monotonic",side_effect=lambda:now[0]), \
                patch.object(operations,"_verified",side_effect=verify) as replay:
            self.invalid(Cursor(packet(), packet("budget"), packet(day=DAY-DELTA)),first=DAY-DELTA)
            self.assertEqual(replay.call_count,2)
            self.invalid(Cursor(packet(), packet("budget")))
            self.assertEqual(replay.call_count,4)

    def test_utc_fold_selection_and_annual_chunking(self):
        day = date(2026,11,1)
        first = datetime(2026,11,1,8,30,tzinfo=timezone.utc)
        second = first + timedelta(hours=1)
        db = Cursor(packet("budget",day=day,at=first),packet(day=day,at=second),packet(day=day,at=first))
        self.assertEqual(self.read(db,first=day,last=day), [
            dict(day=str(day),budget="2026-11-01T01:30:00-07:00",bid="2026-11-01T01:30:00-08:00")])
        db = Cursor(*(packet(day=DAY-i*DELTA, at=bounds(DAY-i*DELTA)[1]) for i in range(365)))
        out = self.read(db, first=DAY-364*DELTA)
        self.assertEqual(len(out),365)
        self.assertTrue(all(row["bid"] and row["budget"] is None for row in out))
        self.assertGreater(len(db.pages),1)
        self.assertEqual(sum(map(len,db.pages)),365)
