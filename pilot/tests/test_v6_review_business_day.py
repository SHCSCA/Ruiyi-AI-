"""Offline boundary checks for the business-day view of the automatic calendar."""
from datetime import datetime, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import test_v6_calendar_routes as api
import v6_focus_calendar as calendar
from v6_metrics import InvalidEvidence, PT
from v6_store import digest


DAY = timedelta(days=1)
END = api.END
REPORT = END - 8*DAY
VERSION = api.VERSION


class BusinessCalendar(TestCase):
    # Use the same ASGI shell, synthetic roster and mocked host as run-day
    # tests. No database connection or provider is involved.
    setUp = api.CalendarAPI.setUp

    def fetch(self, day):
        return self.client.get(api.PATH, params=dict(api.ARGS, report_date=str(day)))

    def test_calendar_is_anchored_to_publication_and_preserves_run_view(self):
        reply = self.fetch(REPORT)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.headers["cache-control"], "no-store")
        data = reply.json()
        self.assertEqual(set(data), {"store_id","release_kind","release_id","stage","timezone",
                                   "published_at","parent_count","child_count","first_day","last_day",
                                   "report_date","items"})
        self.assertEqual((data["report_date"],data["first_day"],data["last_day"]),
                         (str(REPORT),str(self.ctx["first"]),str(END)))
        self.assertEqual((data["release_id"],data["published_at"]), (VERSION,api.PUB.isoformat()))
        self.assertEqual([r["checkpoint"] for r in data["items"]], [3,8,15,30,60])
        self.assertEqual([r["run_day"] for r in data["items"]],
                         ["2026-12-17","2026-12-22","2026-12-29","2027-01-13","2027-02-12"])
        self.assertEqual([r["status"] for r in data["items"]], ["no_record"]+["scheduled"]*4)
        self.assertEqual(data["items"][1]["planned_at"], "2026-12-22T18:35:00-08:00")
        for item in data["items"]:
            self.assertEqual(item["day"], str(REPORT))
            self.assertTrue(api.DETAIL_KEYS.isdisjoint(item))
            self.assertIsNone(item["net"])
            self.assertIsNone(item["checked_at"])
            self.assertEqual(item["changes"], [])
        setup, lookup = self.db.execute.call_args_list
        self.assertIn("REPEATABLE READ READ ONLY", setup.args[0])
        self.assertEqual(lookup.args[0], calendar._LEDGER)
        args = lookup.args[1]
        self.assertEqual((args["report"],args["day"],args["cutoff"],args["release"]),
                         (REPORT,None,api.PUB,VERSION))
        self.assertEqual(args["points"], [3,8,15,30,60])
        self.ctx["published"] = api.PUB + timedelta(seconds=1)
        self.assertEqual(self.fetch(REPORT).json()["items"][1]["status"], "pending")
        self.assertEqual(self.fetch(END-3*DAY).json()["items"][0]["status"], "pending")
        old = self.client.get(api.PATH,params=dict(api.ARGS,run_day=str(END))).json()
        self.assertEqual(old["run_day"], str(END))
        self.assertNotIn("report_date", old)
        self.assertEqual([r["status"] for r in old["items"]], ["pending"]*5)
        self.assertTrue(all("planned_at" not in r and "run_day" not in r for r in old["items"]))

    def test_full_release_bounds_and_pacific_clock_changes(self):
        self.assertEqual([r["status"] for r in self.fetch(END).json()["items"]], ["scheduled"]*5)
        earliest = self.fetch(self.ctx["first"])
        self.assertEqual(earliest.status_code, 200)
        self.assertEqual([r["status"] for r in earliest.json()["items"]], ["no_record"]*5)
        for day in (self.ctx["first"]-DAY,END+DAY):
            self.assertEqual(self.fetch(day).status_code, 422)
        for day, before, after in (
            ("2026-03-03","2026-03-06T18:35:00-08:00","2026-03-11T18:35:00-07:00"),
            ("2026-10-28","2026-10-31T18:35:00-07:00","2026-11-05T18:35:00-08:00"),
        ):
            with self.subTest(day=day):
                items = self.fetch(day).json()["items"]
                self.assertEqual((items[0]["planned_at"],items[1]["planned_at"]), (before,after))

    def test_multiple_visible_nodes_use_their_own_verified_versions(self):
        day = END-10*DAY
        run3, run8 = day+3*DAY, day+8*DAY
        checked3 = datetime.combine(run3, datetime.min.time(), tzinfo=PT).replace(hour=19)
        checked8 = datetime.combine(run8, datetime.min.time(), tzinfo=PT).replace(hour=19)
        old = api.products()
        new = [dict(r) for r in old]
        new[0]["spend"] = Decimal("1.0199")
        child = old[0]["child_asin"]
        before, after = digest("before"), self.ctx["batches"][day]
        records = [
            (run8,8,day,checked8,VERSION-1,VERSION-1,after,after,{},digest("same")),
            (run3,3,day,checked3,VERSION-3,VERSION-2,before,after,{child:["spend"]},digest("changed")),
        ]
        def version(db,ctx,n):
            stamp = {VERSION-3:checked3-DAY, VERSION-2:checked3+timedelta(minutes=1),
                     VERSION-1:checked8-timedelta(minutes=1)}[n]
            return dict(ctx,release_id=n,published=stamp,last=stamp.date(),
                        batches={day:before if n==VERSION-3 else after})
        def rows(db,ctx,wanted,batch):
            self.assertEqual((wanted,ctx["batches"][wanted]), (day,batch))
            return old if batch==before else new
        self.db.execute.return_value.fetchone.return_value = (True,)
        self.db.execute.return_value.fetchall.return_value = records
        with patch.object(calendar.publication,"head",side_effect=version), \
             patch.object(calendar,"_rows",side_effect=rows):
            reply = self.fetch(day)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertNotIn("private-", reply.text)
        self.assertNotIn(after, reply.text)
        revised, unchanged, *future = reply.json()["items"]
        self.assertEqual((revised["status"],revised["net"]["spend"],revised["changes"][0]["child_asin"]),
                         ("revised","0.0200",child))
        self.assertEqual((revised["from_id"],revised["to_id"]), (VERSION-3,VERSION-2))
        self.assertEqual((unchanged["status"],unchanged["from_id"],unchanged["to_id"]),
                         ("unchanged",VERSION-1,VERSION-1))
        self.assertEqual(unchanged["checked_at"], checked8.isoformat())
        self.assertEqual(unchanged["changes"], [])
        self.assertEqual(len(unchanged["products"]), 28)
        self.assertTrue(all(p["before"]==p["after"] for p in unchanged["products"]))
        self.assertEqual([r["status"] for r in future], ["scheduled"]*3)

    def test_same_version_check_after_publication_invalid_or_duplicate_has_no_detail(self):
        key = self.ctx["batches"][REPORT]
        record = (END,8,REPORT,api.PUB,VERSION,VERSION,key,key,{},digest("original"))
        checks = [
            [record,record],
            [(*record[:3],api.PUB+timedelta(microseconds=1),*record[4:])],
            [(*record[:2],REPORT-DAY,*record[3:])],
            [(*record[:4],VERSION+1,VERSION+1,*record[6:])],
            [(*record[:-1],"bad")],
        ]
        for i, records in enumerate(checks):
            with self.subTest(case=i), patch.object(calendar,"_rows") as lookup:
                self.db.execute.return_value.fetchall.return_value = records
                response = self.fetch(REPORT)
                self.assertEqual(response.status_code, 200, response.text)
                items = response.json()["items"]
                self.assertEqual([r["status"] for r in items], ["no_record","unverified"]+["scheduled"]*3)
                self.assertTrue(api.DETAIL_KEYS.isdisjoint(items[1]))
                self.assertIsNone(items[1]["net"])
                self.assertEqual(items[1]["changes"], [])
                lookup.assert_not_called()

    def test_malformed_or_ambiguous_parameters_never_start_a_transaction(self):
        params = dict(api.ARGS,report_date=str(REPORT))
        for bad in ("", "20261214", "2026-12-14T00:00:00", "2026-12-14 ", "2026-02-29", "2026-W51-1"):
            self.assertEqual(self.fetch(bad).status_code, 422, bad)
        for query in (dict(params,run_day=str(END)),dict(params,child_asin="B0QA000001"),
                      dict(params,release_id="0"+str(VERSION)),
                      [*params.items(),("report_date",str(REPORT))],
                      [*params.items(),("release_id",str(VERSION))]):
            self.assertEqual(self.client.get(api.PATH,params=query).status_code, 422)
        self.assertEqual(self.client.post(api.PATH,params=params).status_code, 405)
        self.assertEqual(self.client.get(api.PATH,params=dict(params,store_id="other")).status_code,403)
        self.enabled.return_value=False
        self.assertEqual(self.fetch(REPORT).status_code, 403)
        self.conn.assert_not_called()

    def test_scope_or_version_failure_never_leaks_review_amounts(self):
        for code, status in (("store_not_authorized",403),("focus_release_unavailable",409)):
            self.head.side_effect = InvalidEvidence(code)
            reply = self.fetch(REPORT)
            self.assertEqual(reply.status_code, status)
            self.assertNotIn(code, reply.text)
        self.head.side_effect = None
        self.head.return_value = dict(self.ctx,release_id=VERSION-1)
        self.assertEqual(self.fetch(REPORT).status_code,503)
        self.head.return_value = dict(self.ctx,manifest_sha256=digest("other"))
        self.assertEqual(self.fetch(REPORT).status_code,503)
        self.head.return_value = self.ctx
        with patch.object(calendar,"bound",return_value=(api.SHOP,api.SID+1,"77")):
            self.assertEqual(self.fetch(REPORT).status_code,503)
        self.assertFalse(any(c.args[0]==calendar._LEDGER for c in self.db.execute.call_args_list))
