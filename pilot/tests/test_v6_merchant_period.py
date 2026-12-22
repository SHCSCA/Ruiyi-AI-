"""Scope, identity and immutable receipt barriers for PC partial-file reconciliation."""
from datetime import date, timedelta
from decimal import Decimal
import unittest
from unittest.mock import patch, MagicMock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from test_v6_store import DSN, STORE, SID, item, page
from test_v6_source_reference import report_rows
from v6_metrics import InvalidEvidence, PERFORMANCE, PT, bounds, decimal
from v6_reconcile import compare_repeated_day
from v6_release import append, install as release_install, product_scope
from v6_store import connect, digest, ingest, install, scope_of
import v6_merchant_period as api


FIRST=date(2026,10,31)
LAST=FIRST+timedelta(days=1)
WHEN=bounds(LAST)[1]+timedelta(minutes=2)
BIDS={d:digest(str(d)) for d in (FIRST,LAST)}
CTX=dict(store_id=STORE,sid=SID,scope_id=product_scope(SID),stage="preview",release_id=67,
         published=WHEN+timedelta(minutes=4),first=FIRST,last=LAST,closed_through=LAST,
         intraday=False,batches=BIDS)
ARGS=dict(store_id=STORE,release_id="67",start_date=str(FIRST),end_date=str(LAST))
URL="/api/v2/audit/merchant-period"
A,B,C="B000000001","B000000002","B000000003"


def sample():
    a,b,placeholder=report_rows()
    links=[dict(seller_sku="Z",is_delete="1",volume="0",private="never-public"),
           dict(seller_sku="X",is_delete=0,volume=2),dict(seller_sku="Y")]
    a.update(price_list=links,ads_sp_sales="10.00009",shared_ads_sb_sales="0.1234567890123456789",
             shared_ads_sbv_sales="0.0000",ads_sd_sales=None,impressions="100",
             ad_order_quantity="1",nature_order_items=0)
    return a,b,dict(item(C),price_list=[],parent_asins=[]),placeholder


def detail(raw,n):
    return dict(ordinal=n,raw=raw,bound=True,values=[decimal(raw.get(k),k,optional=True) for k in api.FIELDS],
                child=raw["asins"][0]["asin"],parent=raw["parent_asins"][0]["parent_asin"] if raw["parent_asins"] else None,
                skus=sorted({v["seller_sku"] for v in raw["price_list"]}))


def samples():
    a,b,c,zero=sample()
    values=[]
    for day in (FIRST,LAST):
        request=page([],day=str(day)).meta["request"]
        scope=scope_of(PERFORMANCE,request)
        header=[day,BIDS[day],WHEN,None,scope,2,3]
        if day==FIRST:
            # The original ordinals include a placeholder at 1 before A.
            values.append([*header,1,request,3,2,WHEN,2,2,[A],True,1,2,2,zero,[detail(a,2)]])
            values.append([*header,2,{**request,"offset":2},3,1,WHEN,1,1,[B],True,1,1,1,None,[detail(b,1)]])
        else:
            values.append([*header,1,request,3,2,WHEN,2,2,[C,B],True,2,1,2,None,[detail(c,1),detail(b,2)]])
            values.append([*header,2,{**request,"offset":2},3,1,WHEN,1,1,None,None,None,None,None,zero,None])
    return values


def fake(rows=None):
    db=MagicMock()
    db.execute.return_value.fetchall.return_value=rows or samples()
    return db


def catalogue(rows=None,ctx=CTX):
    return api.period(fake(rows),ctx,FIRST,LAST)


class Period(unittest.TestCase):
    def setUp(self):
        app=FastAPI()
        app.include_router(api.router)
        self.client=TestClient(app)

    def test_reject_query_injection_duplicates_and_invalid_window_before_db(self):
        with patch.object(api,"connect") as connect_mock:
            for kwargs in (dict(stage="verified"),dict(child_asin=A),dict(sku="ABC"),dict(asin=""),
                         dict(export="file"),dict(day=str(FIRST)),dict(start_date="2026-11-02"),
                         dict(end_date="2028-01-01"),dict(release_id="067"),dict(positions="0"),
                         dict(evidence_id="0"*64),dict(store_id="")):
                self.assertEqual(self.client.get(URL,params={**ARGS,**kwargs}).status_code,422)
            for k in ARGS:
                without={key:v for key,v in ARGS.items() if key!=k}
                self.assertEqual(self.client.get(URL,params=without).status_code,422)
                self.assertEqual(self.client.get(URL,params=[*ARGS.items(),(k,ARGS[k])]).status_code,422)
            for bad in ("","0,","0,0","01","1.0","-1","0x1",",0","1, 0",A,"1,2,3,1",
                        ",".join(map(str,range(101)))):
                r=self.client.get(URL,params=dict(ARGS,positions=bad,evidence_id="a"*64))
                self.assertEqual(r.status_code,422)
            params=dict(ARGS,start_date="2026-01-01",end_date="2026-12-31",evidence_id="b"*64,
                        positions=",".join(map(str,range(28))))
            self.assertEqual(self.client.get(URL,params=params).status_code,422)
            self.assertEqual(self.client.post(URL,params=ARGS).status_code,405)
            connect_mock.assert_not_called()

    def test_catalogue_and_positions_run_one_query_each_with_authorized_scope(self):
        db=fake()
        with patch.object(api,"connect") as conn,patch.object(api,"current",return_value=CTX) as current:
            conn.return_value.__enter__.return_value=db
            r=self.client.get(URL,params=ARGS)
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(r.headers["Cache-Control"],"no-store")
            current.assert_called_once_with(db,STORE,release_id=67)
            first=r.json()
            self.assertEqual(first["catalog"],[A,B,C])
            self.assertEqual(first["max_positions"],100)
            self.assertEqual([d["children"] for d in first["days"]],[2,2])
            self.assertEqual([d["placeholder_rows"] for d in first["days"]],[1,1])
            self.assertTrue(all(not d["source_updated_at"] for d in first["days"]))
            self.assertNotIn("items",first)
            r=self.client.get(URL,params=dict(ARGS,positions="2,0,1",evidence_id=first["evidence_id"]))
            self.assertEqual(r.status_code,200,r.text)
            self.assertEqual(db.execute.call_count,4)
            self.assertEqual(db.execute.call_args_list[0].args[0],"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            self.assertEqual(db.execute.call_args_list[2].args,db.execute.call_args_list[0].args)
            sql,params=db.execute.call_args.args
            self.assertIn("d.store_id=%(store)s",sql)
            self.assertIn("b.source_kind='response'",sql)
            self.assertIn("b.verified_at<=%(published)s",sql)
            self.assertIn("d.raw_payload IS NOT DISTINCT FROM o.raw_payload",sql)
            self.assertNotIn(A,sql)
            self.assertEqual(params["positions"],[2,0,1])
            out=r.json()
            self.assertNotIn("catalog",out)
            self.assertEqual(out["positions"],[2,0,1])
            self.assertEqual(out["evidence_id"],first["evidence_id"])
            self.assertEqual(out["days"],first["days"])
            self.assertEqual([x["child_asin"] for x in out["items"]],[A,B,C,B])
            self.assertEqual([x["day"] for x in out["items"]],[str(FIRST)]*2+[str(LAST)]*2)
            a,b=out["items"][:2]
            self.assertEqual((a["source_page"],a["source_row"]),(1,2))
            self.assertEqual(a["display"],dict(acos="6.05",tacos=None,roas="16.52"))
            self.assertEqual(len(a["values"]),22)
            self.assertEqual(a["values"]["shared_ads_sb_sales"],"0.1234567890123456789")
            self.assertEqual(a["values"]["shared_ads_sbv_sales"],"0.0000")
            self.assertIsNone(a["values"]["ads_sd_sales"])
            self.assertIsNone(b["values"]["clicks"])
            self.assertEqual(a["seller_skus"],["X","Y","Z"])
            self.assertEqual(a["sku_evidence"],[dict(sku="Z",deleted=True,volume="0"),
                              dict(sku="X",deleted=False,volume="2"),dict(sku="Y",deleted=None,volume=None)])
            self.assertEqual(b["display"],dict(acos="100.00",tacos="100.00",roas="0.00"))
            self.assertEqual(b["zero_denominators"],["acos","tacos"])
            for private in ("private_field","never-public","batch_id","request",*BIDS.values()):
                self.assertNotIn(private,r.text)

    def test_no_bad_scope_extracted_coverage_or_unclosed_receipts(self):
        for ctx in (dict(CTX,closed_through=None),dict(CTX,closed_through=FIRST),
                    dict(CTX,first=LAST),dict(CTX,batches={FIRST:BIDS[FIRST]})):
            db=fake()
            with self.assertRaises(HTTPException) as e:
                api.period(db,ctx,FIRST,LAST)
            self.assertEqual(e.exception.status_code,409)
            db.execute.assert_not_called()
        with self.assertRaisesRegex(InvalidEvidence,"source_scope_mismatch"):
            catalogue(ctx=dict(CTX,scope_id=digest("partial")))
        with self.assertRaises(HTTPException):
            catalogue(samples()[:2])
        with self.assertRaises(InvalidEvidence):
            catalogue(samples()[:3])

    def test_reject_ordinal_quantity_day_and_placeholder_corruption(self):
        for index,value in [(1,"other-batch"),(2,WHEN+timedelta(days=1)),(7,2),
                            (8,dict(samples()[0][8],end_date=str(LAST))),
                            (8,dict(samples()[0][8],offset=1)),(8,dict(samples()[0][8],currency_code="EUR")),
                            (9,4),(10,1),(11,bounds(FIRST)[1]-timedelta(seconds=1)),(12,1),(13,3),
                            (14,[B]),(15,False),(16,2),(17,0),(18,3),(19,None),
                            (19,dict(sample()[3],ads_sp_sales="1")),(19,dict(sample()[3],clicks=3))]:
            with self.subTest(index=index,value=value):
                rows=samples()
                rows[0][index]=value
                with self.assertRaises(InvalidEvidence):
                    catalogue(rows)

    def test_snapshot_rebinding_and_corrupt_projection_fail_closed(self):
        token=catalogue()["evidence_id"]
        for ctx in (dict(CTX,release_id=68),dict(CTX,stage="verified"),
                    dict(CTX,store_id="elsewhere")):
            self.assertNotEqual(catalogue(ctx=ctx)["evidence_id"],token)
            with self.assertRaises(HTTPException) as err:
                api.period(fake(),ctx,FIRST,LAST,[2],token)
            self.assertEqual(err.exception.status_code,409)
        with self.assertRaises(HTTPException) as err:
            api.period(fake(),CTX,FIRST,LAST,[3],token)
        self.assertEqual(err.exception.status_code,422)
        for kind in ("foreign_group","unexpected_detail","sku","rate","channel","absence","scope","duplicate"):
            records=samples()
            detail=records[0][-1][0]
            if kind=="foreign_group":
                detail["child"]=C
            elif kind=="unexpected_detail":
                records[0][-1]=[detail,detail]
            elif kind=="sku":
                detail["skus"]=["Z"]
            elif kind=="rate":
                detail["raw"]["acos"]=None
            elif kind=="channel":
                detail["raw"]["ads_sp_sales"]=None
            elif kind=="absence":
                records[0][-1]=[]
            elif kind=="scope":
                detail["bound"]=False
            elif kind=="duplicate":
                records[0][-1].append(detail.copy())
            with self.subTest(kind=kind),self.assertRaises(InvalidEvidence):
                api.period(fake(records),CTX,FIRST,LAST,[0,1,2],token)

    def test_crossing_spring_and_fall_always_uses_pacific_midnight(self):
        for day in (date(2026,3,8),date(2026,11,1)):
            cutoff=bounds(day)[1]
            old=FIRST
            ctx=dict(CTX,first=day,last=day,closed_through=day,batches={day:BIDS[old]},published=cutoff+timedelta(days=1))
            rows=samples()[:2]
            for r in rows:
                r[0]=day
                r[2]=r[11]=cutoff
                r[8].update(start_date=str(day),end_date=str(day))
            self.assertEqual(api.period(fake(rows),ctx,day,day)["days"][0]["day"],str(day))
            rows[0][11]=cutoff-timedelta(seconds=1)
            with self.assertRaisesRegex(InvalidEvidence,"invalid_source_page"):
                api.period(fake(rows),ctx,day,day)


@unittest.skipUnless(DSN,"isolated PG required")
class PeriodPG(unittest.TestCase):
    def test_real_two_days_two_pages_cross_day_ownership_and_mutation(self):
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            install(db,STORE,SID)
            release_install(db)
            now=db.execute("SELECT clock_timestamp()").fetchone()[0]-timedelta(minutes=30)
            last=now.astimezone(PT).date()-timedelta(days=3)
            first=last-timedelta(days=1)
            def receipt(day,seconds,rows):
                pages=[page(sub,day=str(day),total=3,no=n,offset=2*(n-1),length=2,
                            at=(now+timedelta(seconds=seconds+n)).isoformat())
                       for n,sub in enumerate([rows[:2],rows[2:]],1)]
                return ingest(db,STORE,SID,pages)["batch"]
            def pair(day,rows):
                a,b=receipt(day,0,rows),receipt(day,10,rows)
                self.assertEqual(compare_repeated_day(db,STORE,a,b)["outcome"],"matched")
                return a
            a,b,c,z=sample()
            later=dict(b,parent_asins=[{"sid":SID,"parent_asin":"NEW"}])
            first_bid=pair(first,[z,a,b])
            last_bid=pair(last,[c,later,z])
            release=append(db,STORE,product_scope(SID),{first:first_bid,last:last_bid})
            ctx=dict(CTX,**release)
            listing=api.period(db,ctx,first,last)
            self.assertEqual(listing["catalog"],[A,B,C])
            token=listing["evidence_id"]
            read=lambda:api.period(db,ctx,first,last,[2,0,1],token)
            result=read()
            self.assertEqual([i["child_asin"] for i in result["items"]],[A,B,C,B])
            self.assertEqual([i['parent_asin'] for i in result['items']],['P',None,None,'NEW'])
            self.assertEqual(result['items'][0]['source_row'],2)
            self.assertEqual(result['items'][0]['values']['shared_ads_sb_sales'],"0.1234567890123456789")
            selected=api.period(db,ctx,first,last,[0],token)
            self.assertEqual([i["child_asin"] for i in selected["items"]],[A])
            with db.transaction(force_rollback=True):
                db.execute("UPDATE v6.sys_batch SET state='quarantine' WHERE batch_id=%s",(first_bid,))
                with self.assertRaises(HTTPException):
                    api.period(db,ctx,first,last)
            for query in (
                    "UPDATE v6.dwd_product_performance_daily SET ads_sd_sales=1 WHERE batch_id=%s AND child_asin='B000000001'",
                    "UPDATE v6.ods_record SET raw_payload=jsonb_set(raw_payload,'{clicks}','12345'::jsonb) WHERE batch_id=%s AND row_no=2",
                    "UPDATE v6.ods_record SET raw_payload=jsonb_set(raw_payload,'{clicks}','1'::jsonb) WHERE batch_id=%s AND row_no=1 AND page_no=1",
                    "UPDATE v6.ods_response SET observed_at=clock_timestamp()+interval '5 minutes' WHERE batch_id=%s",
                    "UPDATE v6.ods_response SET request=jsonb_set(request,'{offset}','3'::jsonb) WHERE batch_id=%s AND page_no=2"):
                with self.subTest(sql=query),db.transaction(force_rollback=True):
                    db.execute(query,(first_bid,))
                    with self.assertRaises(InvalidEvidence):
                        read()
            self.assertEqual(read(),result)
