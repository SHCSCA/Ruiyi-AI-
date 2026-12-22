"""The comparison endpoint is a pinned original, not a mutable export upload."""
from datetime import date, timedelta
from decimal import Decimal
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import v6_source_reference as source
from test_v6_store import DSN, STORE, SID, item, page
from v6_metrics import ADDITIVE, InvalidEvidence, PERFORMANCE, bounds, decimal
from v6_reconcile import DAILY_FIELDS, compare_repeated_day
from v6_release import append, install as install_release, product_scope
from v6_store import canonical, connect, digest, ingest, install, scope_of


DAY=date(2026,11,1)
WHEN=bounds(DAY)[1]+timedelta(minutes=5)
STAMP=WHEN+timedelta(minutes=5)
BID=digest("example source")
ARGS={"day":str(DAY),"release_id":42,"store_id":STORE}
CTX=dict(store_id=STORE,sid=SID,stage="preview",scope_id=product_scope(SID),
         release_id=42,published=STAMP,first=DAY,last=DAY,closed_through=DAY,
         intraday=False,batches={DAY:BID})
PATH="/api/v2/audit/merchant-reference"


def report_rows():
    a={**item("B000000001"), "spend":"3.60","ads_sp_cost":"3.60","ad_sales_amount":"59.49",
       "amount":"100.99","order_items":1,"volume":2,"clicks":3,"acos":"0.06051",
       "tacos":None,"roas":"16.52","private_field":"do-not-return"}
    b={**item("B000000002"), "parent_asins":[],"spend":"1.00","ads_sp_cost":"1.00"}
    placeholder={**item("-"), **dict.fromkeys(ADDITIVE, 0)}
    return a,b,placeholder


def record(r,p,n):
    return (p,n,r,True,r["asins"][0]["asin"] if r["asins"][0]["asin"]!="-" else None,
            "P" if r["parent_asins"] else None,["A","B"],True,
            *(decimal(r.get(k),k,optional=True) for k in DAILY_FIELDS))


def source_db():
    db=MagicMock()
    request=page([],day=str(DAY)).meta["request"]
    db.execute.return_value.fetchone.return_value=(WHEN,None,2,3,scope_of(PERFORMANCE,request))
    db.execute.return_value.__iter__.return_value=[
        (1,request,3,2,WHEN-timedelta(seconds=2)),
        (2,{**request,"offset":2},3,1,WHEN)]
    a,b,placeholder=report_rows()
    cursor=db.cursor.return_value.__enter__.return_value
    cursor.__iter__.return_value=[record(a,1,1),record(b,1,2),record(placeholder,2,1)]
    return db


class SourceContract(unittest.TestCase):
    def setUp(self):
        app=FastAPI()
        app.include_router(source.router)
        self.client=TestClient(app)
        self.db=source_db()

    def test_public_shape_preserves_sentinel_null_direct_rounding_and_aggregate(self):
        with patch.object(source,"connect") as conn,patch.object(source,"current",return_value=CTX) as current:
            conn.return_value.__enter__.return_value=self.db
            r=self.client.get(PATH,params=ARGS)
        current.assert_called_once_with(self.db,STORE,release_id=42)
        self.assertEqual(r.status_code,200)
        self.assertEqual(r.headers["Cache-Control"],"no-store")
        self.assertIn("REPEATABLE READ READ ONLY",self.db.execute.call_args_list[0].args[0])
        self.assertNotIn(BID,r.text)
        self.assertNotIn("do-not-return",r.text)
        self.assertNotIn("request",r.text)
        data=r.json()
        self.assertEqual((data["children"],data["raw_rows"],data["placeholder_rows"]),(2,3,1))
        self.assertEqual(data["day_start"],"2026-11-01T00:00:00-07:00")
        self.assertEqual(data["day_end_exclusive"],"2026-11-02T00:00:00-08:00")
        self.assertEqual((data["source_updated_at"],data["source_time_known"]),(None,False))
        self.assertEqual((data["currency"],data["summary_field"],data["stat_scope"]),("USD","asin","ALL"))
        a,b=data["items"]
        self.assertEqual(a["seller_skus"],["A","B"])
        self.assertIsNone(b["parent_asin"])
        self.assertEqual(a["display"],dict(acos="6.05",tacos=None,roas="16.52"))
        self.assertEqual(a["values"]["acos"],"0.06051")
        self.assertEqual(a["zero_denominators"],[])
        self.assertEqual(b["display"],dict(acos="100.00",tacos="100.00",roas="0.00"))
        self.assertEqual(b["zero_denominators"],["acos","tacos"])
        self.assertEqual(data["total"]["display"],dict(acos="7.73",tacos="4.55",roas="12.93"))
        self.assertEqual(data["total"]["values"]["volume"],"2")
        self.assertIsNone(data["total"]["values"]["clicks"])
        expected=data.pop("evidence_id")
        self.assertEqual(digest(canonical(data)),expected)

    def test_no_mixed_query_ignored_filter_or_second_day_reaches_db(self):
        with patch.object(source,"connect") as conn:
            for q in ("day=2026-11-01","release_id=42","release_id=42.0&day=2026-11-01",
                      "day=2026-11-01&release_id=42&stage=verified",
                      "day=2026-11-01&release_id=42&day=2026-11-02",
                      "day=2026-11-01&release_id=42&release_id=4",
                      "day=2026-11-01&release_id=42&child_asin=B000000001",
                      "day=2026-11-01&release_id=42&category=ALL",
                      "day=2026-11-01&release_id=42&store_id=a&store_id=b",
                      "day=2026-11-01&release_id=9223372036854775808"):
                with self.subTest(query=q):
                    self.assertEqual(self.client.get(PATH+"?"+q).status_code,422)
            self.assertEqual(self.client.post(PATH,params=ARGS).status_code,405)
            conn.assert_not_called()

    def test_only_published_closed_original_may_supply_reference(self):
        for ctx in (dict(CTX,intraday=True),dict(CTX,closed_through=None),dict(CTX,batches={})):
            with self.assertRaises(HTTPException) as caught:
                source.reference(self.db,ctx,DAY)
            self.assertEqual(caught.exception.status_code,409)
        self.db.execute.assert_not_called()
        self.db.execute.return_value.fetchone.return_value=None
        with self.assertRaises(HTTPException) as caught:
            source.reference(self.db,CTX,DAY)
        self.assertEqual(caught.exception.status_code,409)
        q,args=self.db.execute.call_args.args
        for condition in ("source_kind='response'","b.sid=%s","b.store_id=%s","b.scope_id=%s",
                          "b.received_at<=b.verified_at","b.verified_at<=%s","b.received_rows=b.expected_rows"):
            self.assertIn(condition,q)
        self.assertEqual(args[:7],(BID,STORE,SID,CTX["scope_id"],PERFORMANCE,DAY,DAY))
        self.assertNotIn("FOR SHARE",q)

    def test_malformed_headers_time_order_scope_and_ordinal_rejected(self):
        original=self.db.execute.return_value.__iter__.return_value
        p,q,total,count,stamp=original[0]
        self.assertEqual(p,1)
        for bad in ((p,q,total,count,bounds(DAY)[1]-timedelta(microseconds=1)),
                    (p,{**q,"offset":2},total,count,stamp),
                    (p,{**q,"sid":"999"},total,count,stamp),
                    (p,{**q,"end_date":str(DAY+timedelta(days=1))},total,count,stamp),
                    (p,{**q,"currency_code":"CAD"},total,count,stamp),
                    (2,q,total,count,stamp),(p,q,2,count,stamp)):
            self.db.execute.return_value.__iter__.return_value=[bad,original[1]]
            with self.assertRaises(InvalidEvidence):
                source.reference(self.db,CTX,DAY)

    def test_incomplete_duplicated_or_mutated_rows_refused(self):
        a,b,zero=report_rows()
        first,second,last=record(a,1,1),record(b,1,2),record(zero,2,1)
        for broken in ([first,second],[first,record(a,1,2),last],[first,record(zero,1,2),last],
                       [first,second,record(dict(zero,clicks=1),2,1)],
                       [first,second,record(dict(zero,amount=1),2,1)],
                       [first,second,record(zero,2,2)],
                       [first[:7]+(False,)+first[8:],second,last],
                       [first[:-1]+(Decimal(1),),second,last],
                       [first[:6]+(["A"],)+first[7:],second,last],
                       [first[:5]+("WRONG",)+first[6:],second,last]):
            with self.assertRaises(InvalidEvidence):
                list(source._children(broken,SID,[2,1],[]))

    def test_store_total_zero_denominators_do_not_inherit_source_sentinel(self):
        vals=dict.fromkeys(source.OUTPUT,Decimal(0))
        vals.update(acos=None,tacos=None,roas=None)
        item=source._metrics(vals)
        self.assertEqual(item["zero_denominators"],["acos","tacos","roas"])
        self.assertEqual(item["display"],dict.fromkeys(("acos","tacos","roas")))


@unittest.skipUnless(DSN,"isolated PostgreSQL required")
class SourcePG(unittest.TestCase):
    def test_two_page_merchant_reference_replayed_without_mutation(self):
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            install(db,STORE,SID)
            install_release(db)
            now=db.execute("SELECT clock_timestamp()").fetchone()[0]-timedelta(minutes=10)
            day=now.date()-timedelta(days=5)
            def receipt(age):
                a,b,zero=report_rows()
                pages=[page([a,b],day=str(day),total=3,length=2,at=(now+timedelta(seconds=age)).isoformat()),
                       page([zero],day=str(day),total=3,length=2,no=2,offset=2,
                            at=(now+timedelta(seconds=age+1)).isoformat())]
                return ingest(db,STORE,SID,pages)["batch"]
            first,control=receipt(1),receipt(4)
            self.assertEqual(compare_repeated_day(db,STORE,first,control)["outcome"],"matched")
            ctx=append(db,STORE,product_scope(SID),{day:first})
            ctx.update(store_id=STORE,sid=SID,scope_id=product_scope(SID))
            original=source.reference(db,ctx,day)
            self.assertEqual(original["children"],2)
            self.assertEqual(original["placeholder_rows"],1)
            self.assertEqual(original["items"][0]["display"]["roas"],"16.52")
            self.assertEqual(original["total"]["display"]["roas"],"12.93")
            self.assertEqual(original,source.reference(db,ctx,day))
            with db.transaction(force_rollback=True):
                db.execute("UPDATE v6.sys_batch SET source_kind='extracted' WHERE batch_id=%s",(first,))
                with self.assertRaises(HTTPException):
                    source.reference(db,ctx,day)
            with db.transaction(force_rollback=True):
                db.execute("UPDATE v6.dwd_product_performance_daily SET clicks=777 WHERE batch_id=%s",(first,))
                with self.assertRaisesRegex(InvalidEvidence,"source_projection_mismatch"):
                    source.reference(db,ctx,day)
            with db.transaction(force_rollback=True):
                db.execute("UPDATE v6.ods_record SET raw_payload=jsonb_set(raw_payload,'{clicks}','1'::jsonb) "
                           "WHERE batch_id=%s AND page_no=2",(first,))
                with self.assertRaisesRegex(InvalidEvidence,"invalid_source_placeholder"):
                    source.reference(db,ctx,day)
