"""Pacific-year coverage, product metadata and independent inventory isolation."""
from datetime import date, timedelta
from unittest import TestCase, skipUnless
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.errors import QueryCanceled

from test_v6_store import DSN, SID, item, page
import v6_annual_coverage as index
from v6_metrics import bounds, InvalidEvidence, PERFORMANCE
from v6_release import product_scope
from v6_store import scope_of

SHOP="GOTONOVO-US"
D=date(2026,3,8)
NEXT=bounds(D)[1]
BID="a"*64
CTX=dict(store_id=SHOP,stage="preview",scope_id=product_scope(SID),sid=SID,
         batches={D:BID},first=D,last=D,closed_through=D,published=NEXT+timedelta(hours=1),release_id=12)


def source_page(day=D, stamp=NEXT, kind="response", no=1, n=1, pages=1, total=1, offset=0):
    request=page([item()],day=str(day),at=stamp.isoformat(),offset=offset).meta["request"]
    scope=scope_of(PERFORMANCE,request)
    return [day,BID,kind,total,stamp,pages,True,scope,no,n,total,stamp,request]


class Annual(TestCase):
    def test_attempts_never_overwrite_receipts_or_count_as_reports(self):
        db=MagicMock()
        scope=(SHOP,SID,"7")
        dates=[D-timedelta(days=i) for i in range(7)]
        held=lambda why:dict(state="held",reason=why,attempted_at=NEXT)
        log={
            (dates[0],"sp"):held("incomplete_recovery_summary"),
            (dates[1],"sp"):held("incomplete_recovery_summary"),
            (dates[0],"brand"):held("independent_daily_totals_differ"),
            (dates[1],"brand"):held("invalid_brand_summary"),
            (dates[2],"brand"):dict(held("collecting"),state="started"),
            (dates[0],"terms"):held("verified_empty_term"),
            (dates[1],"terms"):held("prior_empty_response"),
            (dates[2],"terms"):held("verified_empty_term"),
            (dates[3],"terms"):held("verified_empty_term"),
            (dates[4],"terms"):held("verified_empty_term"),
            (dates[5],"terms"):dict(held("verified_empty_term"),attempted_at=NEXT+timedelta(hours=2)),
            (dates[6],"terms"):dict(held("busy"),state="retry"),
        }
        feeds=[dict(key=k,days=[dict(day=d,**index._cell("missing")) for d in dates])
               for k in ("product","sp","brand","terms")]
        feeds[1]["days"][1].update(index._cell("ready",3,NEXT))
        with patch("v6_gap_attempts.latest",return_value=log) as entries,\
             patch("v6_term_recovery._original",side_effect=[
                 ("id",True),(None,False),InvalidEvidence("invalid_term_page"),("id",False)]) as original:
            index._apply_holds(db,scope,dates,feeds,NEXT+timedelta(seconds=1))
        entries.assert_called_once_with(db,scope,dates[-1],dates[0])
        self.assertEqual(original.call_count,4)
        states=[[r["state"] for r in f["days"]] for f in feeds]
        self.assertEqual(states[0],["missing"]*7)
        self.assertEqual(states[1][:2],["held_incomplete","ready"])
        self.assertEqual(feeds[1]["days"][1]["rows"],3)
        self.assertEqual(states[2][:3],["held_conflict","held_review","missing"])
        self.assertEqual(states[3],["held_empty","held_review","held_review","invalid",
                                    "held_review","invalid","missing"])
        self.assertTrue(all(r["rows"] is None and r["received_at"] is None for feed in feeds
                            for r in feed["days"] if r["state"].startswith("held_")))

    def test_multipage_and_receipt_state(self):
        pages=[source_page(no=i,offset=i-1,pages=2,total=2) for i in (1,2)]
        self.assertEqual(index._product_day(CTX,D,pages),dict(rows=2,state="ready",received_at=NEXT))
        for field,value in ((1,"b"*64),(6,False),(8,1),(9,0),(10,3),(11,NEXT-timedelta(hours=3))):
            broken=[pages[0],pages[1].copy()]
            broken[1][field]=value
            with self.subTest(column=field),self.assertRaises(InvalidEvidence):
                index._product_day(CTX,D,broken)
        for changes in (dict(offset=0),dict(summary_field="parent_asin"),dict(sid="432"),dict(end_date="2026-03-09")):
            with self.subTest(request=changes),self.assertRaises(InvalidEvidence):
                index._product_day(CTX,D,[pages[0],pages[1][:-1]+[{**pages[1][-1],**changes}]])
        self.assertEqual(index._product_day(CTX,D,[source_page(kind="extracted")])["state"],"extracted")
        self.assertEqual(index._product_day(CTX,D,[source_page(stamp=NEXT-timedelta(seconds=1))])["state"],"intraday")

    def test_missing_pages_are_not_zero_and_store_is_checked(self):
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[]
        self.assertEqual(index.product_days(db,CTX,[D])[D],index._cell("invalid"))
        db.execute.return_value.fetchone.return_value=(NEXT+timedelta(days=1),)
        for ctx in (dict(CTX,store_id="unregistered"),dict(CTX,scope_id="wrong"),dict(CTX,stage="verified"),
                    dict(CTX,published=NEXT+timedelta(days=2)),dict(CTX,closed_through=None)):
            with self.assertRaises(InvalidEvidence):
                index.annual(db,ctx)

    def test_one_timeout_does_not_turn_other_feeds_into_zeroes_or_missing(self):
        now=NEXT+timedelta(days=1)
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=(now,)
        db.execute.return_value.__iter__.return_value=[(t,) for t in set.union({"binding"},*index._TABLES.values())]
        def read(conn,ctx,scope,key,dates,when):
            if key=="brand":
                raise QueryCanceled()
            return {D:index._cell("missing")}
        with patch.object(index,"product_days",return_value={D:index._cell("ready",1,NEXT)}), \
             patch.object(index,"bound",return_value=(SHOP,SID,"123")),patch.object(index,"ad_days",side_effect=read) as ads:
            result=index.annual(db,CTX)
        self.assertEqual([r["days"][0]["state"] for r in result["feeds"]],["ready","missing","unavailable","missing"])
        self.assertEqual(ads.call_count,3)
        for feed in result["feeds"]:
            self.assertEqual(len(feed["days"]),365)
            self.assertEqual(feed["days"][-1]["day"],D-timedelta(days=364))
            self.assertEqual(feed["days"][1]["state"],"outside")

    def test_http_rejects_duplicate_wrong_scope_and_unpinned_queries(self):
        app=FastAPI()
        app.include_router(index.router)
        url="/api/v2/audit/annual-coverage?store_id="+SHOP
        with TestClient(app) as client,patch.object(index,"connect") as connect:
            self.assertEqual(client.get(url).status_code,422)
            for suffix in ("&day=2026-01-01","&release_id=13","&store_id="+SHOP,"&profile_id=4"):
                self.assertEqual(client.get(url+"&release_id=12"+suffix).status_code,422)
            self.assertEqual(client.get(url.replace(SHOP,"other")+"&release_id=12").status_code,403)
            connect.assert_not_called()
            db=connect.return_value.__enter__.return_value
            db.info.dbname=index.DATABASE
            with patch.object(index,"current",return_value=CTX) as current,patch.object(index,"annual",return_value={"release_id":12}):
                r=client.get(url+"&release_id=12")
                self.assertEqual(r.status_code,200)
                self.assertEqual(r.headers["cache-control"],"no-store")
                self.assertIn("READ ONLY",db.execute.call_args_list[0].args[0])
                current.assert_called_once_with(db,SHOP,release_id=12)


@skipUnless(DSN, "Requires isolated PG")
class AnnualPG(TestCase):
    def test_product_uses_exact_release_and_missing_schema_remains_unknown(self):
        from v6_store import connect,install,ingest
        from v6_release import install as release_install,append
        from v6_reconcile import compare_repeated_day
        import v6_queue
        import v6_context
        import v6_worker
        import os
        with connect(DSN) as db,db.transaction(force_rollback=True), \
             patch.dict(os.environ,RUIYI_V6_STORE=SHOP,RUIYI_V6_STAGE="preview",RUIYI_STORAGE_BACKEND="v6_pg"):
            install(db,SHOP,SID)
            v6_queue.install(db)
            release_install(db)
            v6_worker.install(db)
            versions=[]
            for run in (1,2):
                data=[item("B01234567"+str(i)) for i in range(run)]
                ids=[ingest(db,SHOP,SID,[page(data,day=str(D),at=(NEXT+timedelta(minutes=run,seconds=i)).isoformat())])["batch"] for i in (1,2)]
                self.assertEqual(compare_repeated_day(db,SHOP,*ids)["outcome"],"matched")
                versions.append(append(db,SHOP,CTX["scope_id"],{D:ids[1]})["release_id"])
            for expected,vid in enumerate(versions,1):
                ctx=v6_context.current(db,release_id=vid)
                body=index.annual(db,ctx)
                self.assertEqual(body["release_id"],vid)
                self.assertEqual(body["feeds"][0]["days"][0]["rows"],expected)
                self.assertTrue(all(f["days"][0]["state"]=="unavailable" for f in body["feeds"][1:]))
                self.assertEqual(body["feeds"][0]["days"][1]["state"],"outside")
