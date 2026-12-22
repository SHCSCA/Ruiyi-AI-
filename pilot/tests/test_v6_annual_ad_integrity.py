"""Counterexamples for the annual MCP inventory. No PG or remote services."""
from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import MagicMock, patch

import v6_brand_routes as brand
import v6_mcp_product as ledger
import v6_mcp_product_routes as product
import v6_mcp_terms as terms
from v6_metrics import bounds
from v6_store import canonical, digest


DAY = date(2026,11,1)  # 25-hour Pacific business day
EARLIER = DAY-timedelta(days=1)
MIDNIGHT = bounds(DAY)[1]
NOW = MIDNIGHT+timedelta(hours=3)
SCOPE = ("GOTONOVO-US", 47, "6100222333444")
CTX = dict(store_id=SCOPE[0], sid=SCOPE[1], stage="preview", release_id=45,
           first=EARLIER,last=DAY,closed_through=DAY,published=MIDNIGHT+timedelta(seconds=10))
SOURCES = ("sp","brand","terms")


class Result(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


def candidate(key, day, stamp, n=1, *, sealed=None):
    """One already-ranked SQL result, before the normal Python receipt checks."""
    sealed = sealed or stamp+timedelta(seconds=1)
    if key=="terms":
        filters=dict(profile_ids=[SCOPE[2]],report_date=f"{day} - {day}",length=200,
                     sort_field="spends",sort_type="desc",with_ring=False)
        cap = digest(str(stamp))
        part = [1,digest("page/"+cap),n]
        manifest = digest(canonical([*SCOPE,cap,str(day),[part]]))
        return [day,cap,stamp,stamp,sealed,n,1,manifest,filters,True,[[*part,n]]]
    _,tool,_,params,_ = ledger._layout(key=="brand")
    q = params(SCOPE[2],day,1)
    raw, compressed = digest("source/"+str(n)),digest("gzip/"+str(n))
    projected = digest("items" if n else b"")
    totals = {k:0 for k in ledger.FIELDS} if n else {}
    if key=="brand" and n:
        totals["ad_units"] = None
    cap = ledger._identity(SCOPE,day,[[ledger._instant(stamp),q,raw]],tool)
    manifest = ledger._manifest(SCOPE,day,cap,[[1,n,compressed,projected]],totals,tool)
    # A nonempty report can have no delivery. Active rows are never its length.
    return [day,cap,stamp,stamp,n,1,0,manifest,totals,"checked" if n else "empty",
            tool,None,1,n,stamp,q,raw,compressed,True,projected,n,0,projected]


def database(key, records, *, sealed=None):
    db=MagicMock()
    db.info.dbname="ruiyi"
    def execute(sql, args=None):
        if "FROM lx_source.binding" in sql:
            return Result([SCOPE])
        if sql == terms._SCHEMA:
            return Result([(True,)])
        if "FROM pg_class" in sql:
            return Result([(3,)])
        if "to_regclass(" in sql:
            return Result([(False,)])
        if sql==terms._BATCHES or "WITH daily AS" in sql:
            assert tuple(args[:3])==SCOPE
            first,last=args[3:5]
            assert first<=last
            return Result(r for r in records if first<=r[0]<=last)
        if key!="terms" and "FROM lx_source." + ("brand" if key=="brand" else "product") + "_day_batch" in sql:
            return Result((r[0],r[1],sealed or r[3]+timedelta(seconds=1)) for r in records)
        raise AssertionError("unexpected statement in annual inventory: "+sql[:100])
    db.execute.side_effect=execute
    return db


class AnnualAdIntegrity(TestCase):
    def read(self, key, records, dates=None, *, sealed=None):
        from v6_annual_coverage import ad_days
        return ad_days(database(key,records,sealed=sealed),CTX,SCOPE,key,dates or [DAY],NOW)

    def test_healthy_year_selects_each_source_once_and_never_fetches_the_detail_list(self):
        from v6_annual_coverage import ad_days
        dates=[DAY-timedelta(days=i) for i in range(365)]
        ctx=dict(CTX,first=dates[-1])
        for key in SOURCES:
            with self.subTest(key=key):
                records=[candidate(key,d,bounds(d)[1]) for d in reversed(dates)]
                db=database(key,records)
                result=ad_days(db,ctx,SCOPE,key,dates,NOW)
                self.assertEqual(set(result),set(dates))
                self.assertTrue(all(r["state"]=="ready" and r["rows"]==1 for r in result.values()))
                sql=[call.args[0] for call in db.execute.call_args_list]
                self.assertEqual(sum(q==terms._BATCHES or "WITH daily AS" in q for q in sql),1)
                self.assertNotIn(terms._LIST,sql)

    def test_mcp_can_be_newer_than_the_business_release_but_not_the_server(self):
        stamp=NOW-timedelta(minutes=2)
        for key in SOURCES:
            with self.subTest(key=key):
                row=candidate(key,DAY,stamp)
                got=self.read(key,[row])[DAY]
                self.assertGreater(stamp,CTX["published"])
                self.assertEqual((got["state"],got["rows"],got["received_at"]),("ready",1,stamp))
                for seen,seal in ((NOW+timedelta(minutes=2),None),(stamp,NOW+timedelta(seconds=1))):
                    with self.subTest(seen=seen,sealed=seal):
                        future=candidate(key,DAY,seen,sealed=seal)
                        self.assertEqual(self.read(key,[future],sealed=seal)[DAY]["state"],"invalid")

    def test_same_business_day_after_24_hours_cannot_be_reclassified_as_closed(self):
        seen=bounds(DAY)[0]+timedelta(hours=24,minutes=30)
        self.assertLess(seen,MIDNIGHT)
        for key in SOURCES:
            with self.subTest(key=key):
                entry=self.read(key,[candidate(key,DAY,seen)])[DAY]
                self.assertEqual((entry["state"],entry["received_at"]),("intraday",seen))

    def test_closed_empty_and_missing_are_different(self):
        for key in SOURCES:
            with self.subTest(key=key):
                result=self.read(key,[candidate(key,DAY,MIDNIGHT,n=0)],[DAY,EARLIER])
                self.assertEqual((result[DAY]["state"],result[DAY]["rows"]),("empty",0))
                self.assertEqual(result[EARLIER]["state"],"missing")
                self.assertIsNone(result[EARLIER]["rows"])
                self.assertIsNone(result[EARLIER]["received_at"])

    def test_corrupt_latest_cannot_be_rescued_by_earlier_good_day(self):
        for key in SOURCES:
            for damage in ("manifest","projection","conflict","request"):
                with self.subTest(key=key,damage=damage):
                    valid=candidate(key,EARLIER,bounds(EARLIER)[1])
                    bad=candidate(key,DAY,MIDNIGHT)
                    if damage=="manifest":
                        bad[7]="0"*64
                    elif damage=="request":
                        bad[8 if key=="terms" else 15]["report_date"]=f"{EARLIER} - {EARLIER}"
                    elif damage=="projection":
                        if key=="terms":
                            bad[-1][0][-1]=0
                        else:
                            bad[-1]=digest("same count but tampered amounts")
                    elif key=="terms":
                        bad[9]=False  # SQL latest timestamp and seal ambiguity
                    else:
                        bad[11]=bad[3]  # next candidate has the same last_seen
                    result=self.read(key,[valid,bad],[DAY,EARLIER])
                    self.assertEqual(result[DAY]["state"],"invalid")
                    self.assertEqual(result[EARLIER]["state"],"ready")

    def test_partial_and_pending_are_never_promoted_to_intraday_or_ready(self):
        seen=MIDNIGHT-timedelta(minutes=1)
        for key,routes in (("sp",product),("brand",brand)):
            identity=(("SP","1","2","3",None,None,None,None,None) if key=="sp"
                      else ("1","name","enabled","SB",["PRODUCT_COLLECTION"],[],None))
            sparse=(*identity,0,0,0,None,None,None,None,None,None)
            other=list(identity)
            other[3 if key=="sp" else 0]="4"
            good=(*other,10,1,1,2,1,1,1,50,2)
            for state,fields in (("pending",dict(pending=True,entities=[identity],row_count=1)),
                                 ("partial",dict(partial=True,rows=[sparse,good],row_count=2))):
                entry=dict(first_seen=seen,last_seen=seen,capture_id=digest(state),
                           manifest_sha256=digest("manifest/"+state),**fields)
                with self.subTest(key=key,state=state),patch.object(routes,"_selected",return_value={DAY:entry}):
                    self.assertEqual(self.read(key,[])[DAY]["state"],state)
