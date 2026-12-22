"""Synthetic MCP evidence tests. No live endpoints or credentials."""
from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import v6_mcp_terms as m
from v6_metrics import InvalidEvidence, PT, bounds
from v6_store import canonical, digest

SHOP="GOTONOVO-US"
SCOPE=(SHOP,47,"6100222333444")
FIRST=date(2026,11,1)
LAST=FIRST+timedelta(days=1)
UTC=timezone.utc
CTX=dict(store_id=SHOP,sid=SCOPE[1],stage="preview",release_id=1,published=bounds(FIRST)[0],
         first=date(2023,1,1),last=LAST+timedelta(days=3))
PARAMS=dict(store_id=SHOP,release_id=1,start_date=str(FIRST),end_date=str(LAST))
PATH="/api/v2/ads/mcp-terms"
METRICS=(20,3,Decimal("3.60"),2,Decimal("59.49"),4,Decimal("1.2"),Decimal("6.05"),Decimal("16.52"))


def receipt(day=FIRST,n=1,*,intraday=False,shift=0):
    at=bounds(day)[0 if intraday else 1]+timedelta(seconds=30+shift)
    filters=dict(profile_ids=[SCOPE[2]],report_date=f"{day} - {day}",length=200,sort_field="spends",
                 sort_type="desc",with_ring=False)
    cap=digest(str(at))
    page=[1,digest("fixture:"+cap),n]
    manifest=digest(canonical([*SCOPE,cap,str(day),[page]]))
    return day,cap,at,at,at,n,1,manifest,filters,True,[[*page,n]]


def term(q=" Raw Query ",campaign="90",group="91",metrics=METRICS,day=FIRST):
    return ("SP",campaign,group,q,1,1,day,day,"Campaign","Group",*metrics)


def database(receipts,listing=None,daily=None,targets=None):
    db=MagicMock()
    db.info.dbname="ruiyi"

    def query(sql,args=None):
        res=MagicMock()
        if "REPEATABLE READ READ ONLY" in sql:
            pass
        elif sql==m._SCHEMA:
            res.fetchone.return_value=(True,)
        elif "FROM lx_source.binding" in sql:
            res.fetchall.return_value=[SCOPE]
        elif sql==m._BATCHES:
            res.__iter__.return_value=[row for row in receipts if args[3]<=row[0]<=args[4]]
        elif sql==m._LIST:
            res.fetchall.return_value=listing or [(0,None)]
        elif sql==m._DAILY:
            res.fetchall.return_value=daily or []
        elif sql==m._TARGETS:
            res.__iter__.return_value=targets or []
        else:
            raise AssertionError("unexpected statement")
        return res

    db.execute.side_effect=query
    return db


class CustomerTerms(unittest.TestCase):
    def test_source_units_survive_and_only_complete_sums_get_ratios(self):
        self.assertEqual(m._metrics(1,METRICS)["acos"],Decimal("6.05"))
        self.assertEqual(m._metrics(1,METRICS)["roas"],Decimal("16.52"))
        missing=(*METRICS[:6],None,None,None)
        self.assertIsNone(m._metrics(1,missing)["roas"])
        large=Decimal("9E+60")
        sentinel=(0,0,Decimal(1),None,Decimal(0),None,None,large,None)
        self.assertEqual(m._metrics(1,sentinel)["acos"],large)
        self.assertIsNone(m._metrics(2,sentinel)["acos"])
        self.assertIsNone(m._metrics(2,sentinel)["cpc"])
        self.assertEqual(m._metrics(2,sentinel)["roas"],0)
        combo=m._metrics(2,(100,10,Decimal("4"),3,Decimal("25"),4,None,None,None))
        self.assertEqual((combo["acos"],combo["roas"],combo["cpc"]),(16,Decimal("6.25"),Decimal("0.4")))
        self.assertEqual(combo["basis"],"ratio_of_sums")
        for num in (True,-1,Decimal("1.1"),Decimal("NaN"),2**53):
            with self.assertRaises(InvalidEvidence):
                m._metrics(1,(num,*METRICS[1:]))
        self.assertIn("count(sales)=count(*)",m._LIST)
        self.assertNotIn("raw_payload",m._LIST+m._BATCHES+m._DAILY+m._TARGETS)

    def test_identity_literal_substring_and_metadata_redaction(self):
        words=[" Shower ","shower","Shower","  Shower", "Shower  "]
        identities=[m._term(term(value),"a",SCOPE[2]) for value in words]
        self.assertEqual(len({x["term_id"] for x in identities}),len(words))
        self.assertEqual([x["query"] for x in identities],words)
        row=(*term()[:8],SCOPE[2],"access_token=hidden-field",*METRICS)
        db=database([receipt()],[(1,*row)])
        d=m.read(db,CTX,FIRST,LAST,search="a%_b")
        self.assertIsNone(d["items"][0]["campaign_name"])
        self.assertIsNone(d["items"][0]["group_name"])
        self.assertNotIn(SCOPE[2],str(d))
        self.assertNotIn('hidden-field',str(d))
        self.assertEqual(d["items"][0]["query"]," Raw Query ")
        sql,params=db.execute.call_args.args
        self.assertIn('query_raw COLLATE "C"',sql)
        self.assertIn('strpos(lower(i.query_raw)',sql)
        self.assertNotIn("a%_b",sql)
        self.assertEqual(params["search"],"a%_b")

    def test_receipt_integrity_no_fallback(self):
        data=receipt()
        for i,value in ((1,"bad"),(5,2),(6,2),(7,"a"*64),(8,dict(data[8],with_ring=0)),(9,False),
                        (10,[[1,data[10][0][1],1,0]]),(10,[]),(2,bounds(FIRST)[0]),(3,bounds(FIRST)[0])):
            broken=list(data)
            broken[i]=value
            with self.subTest(field=i),self.assertRaises(HTTPException) as err:
                m.read(database([broken]),CTX,FIRST,LAST)
            self.assertEqual(err.exception.status_code,503)
        with self.assertRaises(HTTPException):
            m.read(database([data,data]),CTX,FIRST,LAST)
        with self.assertRaises(InvalidEvidence):
            m._inventory([receipt(n=201)],SCOPE,[FIRST])
        with self.assertRaises(InvalidEvidence):
            m._target(("keyword",None,None,"9",1,1,*METRICS),SCOPE[2])

    def test_missing_empty_intraday_no_record_and_closed_calendar_stay_distinct(self):
        absent=m.read(database([]),CTX,FIRST,LAST)
        self.assertEqual((absent["status"],absent["observed_at"],absent["covered_days"]),("unavailable",None,0))
        self.assertTrue(all(x["rows"] is None for x in absent["days"]))
        empty=m.read(database([receipt(n=0)]),CTX,FIRST,FIRST)
        self.assertEqual((empty["status"],empty["days"][0]["rows"]),("empty",0))
        initial=[receipt(),receipt(LAST,0),receipt(LAST+timedelta(days=2),intraday=True),
                 receipt(LAST+timedelta(days=3))]
        record=term()
        end=LAST+timedelta(days=3)
        db=database(initial,[(1,*record)],[(None,*record),(FIRST,*record)])
        data=m.read(db,CTX,FIRST,end)
        self.assertEqual((data["status"],data["closed_days"],data["intraday_days"],data["covered_days"]),
                         ("partial",3,1,4))
        detail=m.read(db,CTX,FIRST,end,term_id=data["items"][0]["term_id"],
                      evidence_id=data["evidence_id"],detail_date=end)
        self.assertEqual([x["status"] for x in detail["items"]],["ready","empty","missing","intraday","no_record"])
        self.assertEqual([x["source_rows"] for x in detail["items"]],[1,0,None,0,0])
        self.assertTrue(all(x["metrics"] is None for x in detail["items"][1:]))
        self.assertEqual(detail["targets"],[])

    def test_exact_receipt_and_request_pin_stale_evidence_is_409(self):
        db=database([receipt()],[(1,*term())])
        pin=m.read(db,CTX,FIRST,LAST)["evidence_id"]
        for args in (dict(ad_type="SB"),dict(group_id="9",campaign_id="8"),dict(page_size=30),dict(search="%")):
            with self.assertRaises(HTTPException) as err:
                m.read(db,CTX,FIRST,LAST,evidence_id=pin,**args)
            self.assertEqual(err.exception.status_code,409)
        with self.assertRaises(HTTPException) as err:
            m.read(database([receipt(shift=1)]),CTX,FIRST,LAST,evidence_id=pin)
        self.assertEqual(err.exception.status_code,409)
        with self.assertRaises(HTTPException) as err:
            m.read(db,CTX,FIRST,LAST,term_id="a"*64,evidence_id=pin)
        self.assertEqual(err.exception.status_code,404)

    def test_term_drill_is_bound_to_raw_query_and_page(self):
        t=term()
        db=database([receipt()],[(1,*t)],[(None,*t),(FIRST,*t)],
                    [("keyword","Shower","broad","9",1,2,*METRICS)])
        data=m.read(db,CTX,FIRST,LAST)
        kwargs=dict(term_id=data["items"][0]["term_id"],evidence_id=data["evidence_id"])
        detail=m.read(db,CTX,FIRST,LAST,**kwargs)
        self.assertEqual((detail["detail_date"],detail["total"],detail["target_total"]),(FIRST,2,1))
        self.assertEqual(detail["targets"][0]["page"],1)
        self.assertEqual(detail["targets"][0]["row"],2)
        self.assertEqual(db.execute.call_args.args[1][5]," Raw Query ")
        with self.assertRaises(HTTPException) as err:
            m.read(db,CTX,FIRST,LAST,**dict(kwargs,term_id="f"*64))
        self.assertEqual(err.exception.status_code,503)

    def test_bounds_before_access_and_disjoint_receipts_with_one_grouped_query(self):
        start=date(2025,12,15)
        end=start+timedelta(days=364)
        ctx=dict(CTX,first=start,last=end)
        db=database([receipt(start),receipt(end)])
        for a,b in [(start-timedelta(days=1),start),(end,end+timedelta(days=1)),
                    (start,end+timedelta(days=1))]:
            with self.assertRaises(HTTPException) as exc:
                m.read(db,ctx,a,b)
            self.assertEqual(exc.exception.status_code,422)
        db.execute.assert_not_called()
        data=m.read(db,ctx,start,end)
        self.assertEqual((data["expected_days"],data["covered_days"],data["status"]),(365,2,"partial"))
        calls=[c.args for c in db.execute.call_args_list if len(c.args)==2]
        windows=[p[3:5] for sql,p in calls if sql==m._BATCHES]
        self.assertEqual(len(windows),6)
        self.assertEqual([d for a,b in windows for d in m.days(a,b)],m.days(start,end))
        self.assertTrue(all((b-a).days<62 for a,b in windows))
        queries=[p for sql,p in calls if sql==m._LIST]
        self.assertEqual(len(queries),1)
        self.assertEqual(queries[0]["dates"],[start,end])
        self.assertEqual(queries[0]["ids"],[receipt(start)[1],receipt(end)[1]])
        with self.assertRaises(HTTPException) as expired:
            m.read(database([receipt(end)]),ctx,start,end,page=2,evidence_id=data["evidence_id"])
        self.assertEqual(expired.exception.status_code,409)
        invalid=list(receipt(end))
        invalid[9]=False
        with self.assertRaises(HTTPException) as exc:
            m.read(database([receipt(start),invalid]),ctx,start,end)
        self.assertEqual(exc.exception.status_code,503)

    def test_rollup_rejects_different_cost_with_same_rows_and_propagates_nulls(self):
        actual=m._metrics(1,METRICS)
        wrong=dict(actual,cost=Decimal("9.98"))
        with self.assertRaises(InvalidEvidence):
            m._verify_rollup(actual,[wrong])
        total=m._metrics(2,tuple(x*2 for x in METRICS))
        m._verify_rollup(total,[actual,actual])
        with self.assertRaises(InvalidEvidence):
            m._verify_rollup(total,[actual,wrong])
        blank=dict(actual,cost=None)
        m._verify_rollup(dict(total,cost=None),[actual,blank])
        with self.assertRaises(InvalidEvidence):
            m._verify_rollup(dict(total,cost=0),[actual,blank])
        t=term()
        bad=term(metrics=(*METRICS[:2],Decimal("9.98"),*METRICS[3:]))
        for row,target in [(bad,t),(t,bad)]:
            db=database([receipt()],[(1,*t)],[(None,*t),(FIRST,*row)],
                        [("keyword","Shower","broad","9",1,2,*target[10:])])
            data=m.read(db,CTX,FIRST,LAST)
            with self.assertRaises(HTTPException) as err:
                m.read(db,CTX,FIRST,LAST,evidence_id=data["evidence_id"],term_id=data["items"][0]["term_id"])
            self.assertEqual(err.exception.status_code,503)

    def test_route_and_unknown_scope(self):
        app=FastAPI()
        app.include_router(m.router)
        client=TestClient(app)
        db=database([receipt()],[(1,*term())])
        with patch.object(m,"connect",return_value=nullcontext(db)) as conn,patch.object(m,"current",return_value=CTX):
            for update in (dict(page=[1,2]),dict(window=7),dict(full="true"),dict(profile_ids=["22"]),
                           dict(traffic="no"),dict(traffic=["ALL","CLICKS_NO_ORDERS"]),
                           dict(include_partial="yes"),dict(clicks_min="0.1"),dict(orders_max="-1"),
                           dict(spend_min="2.1",spend_max="2"),dict(acos_min="NaN"),dict(match_type="automatic"),
                           dict(search_mode="lower"),dict(shared="ALL"),
                           dict(store_id="other"),dict(start_date="bad"),dict(release_id="0001")):
                response=client.get(PATH,params={**PARAMS,**update})
                self.assertIn(response.status_code,(403,422))
            conn.assert_not_called()
            for update in (dict(page=2),dict(group_id="3"),dict(ad_type="other"),dict(search="x"*161),
                           dict(term_id="a"*64),dict(evidence_id="short"),dict(detail_date=str(LAST)),
                           dict(end_date=str(FIRST+timedelta(days=365))),
                           dict(end_date=str(CTX["last"]+timedelta(days=1))),
                           dict(start_date=str(CTX["first"]-timedelta(days=1)),end_date=str(CTX["first"]))):
                self.assertEqual(client.get(PATH,params={**PARAMS,**update}).status_code,422)
            self.assertEqual(client.get(PATH,params={**PARAMS,"profile_id":"10"}).status_code,403)
            r=client.get(PATH,params=PARAMS)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.headers["cache-control"],"no-store")
            self.assertEqual(r.json()["items"][0]["metrics"]["acos"],"6.05")
            self.assertEqual(r.json()["attribution"],"provider_default")
            self.assertTrue(r.json()["after_release"])
            self.assertTrue(r.json()["observed_at"].endswith("-08:00"))
            self.assertEqual(db.execute.call_args_list[0].args[0],"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")

    def test_unverified_days_require_explicit_subtotal_including_numeric_zero(self):
        app=FastAPI()
        app.include_router(m.router)
        client=TestClient(app)
        with patch.object(m,"current",return_value=CTX):
            for snapshots in ([],[receipt()],[receipt(),receipt(LAST,intraday=True,shift=3)]):
                db=database(snapshots)
                with patch.object(m,"connect",return_value=nullcontext(db)):
                    for changes in [dict(traffic="CLICKS_NO_ORDERS"),dict(orders_max="0"),dict(spend_min="0.00")]:
                        params={**PARAMS,**changes}
                        r=client.get(PATH,params=params)
                        self.assertEqual(r.status_code,200)
                        result=r.json()
                        self.assertTrue(result["metric_filter_blocked"])
                        self.assertEqual(result["status"],"partial" if snapshots else "unavailable")
                        self.assertEqual((result["items"],result["total"]),([],0))
                        pin=result["evidence_id"]
                        rejected=client.get(PATH,params=dict(params,evidence_id=pin,term_id="e"*64))
                        self.assertEqual(rejected.status_code,404)
                        stale=client.get(PATH,params=dict(params,evidence_id=pin,page=2,include_partial="true"))
                        self.assertEqual(stale.status_code,409)


@unittest.skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"private synthetic PG required")
class PostgreSQL(unittest.TestCase):
    def test_typed_aggregation_pagination_empty_and_stale(self):
        with m.connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
            self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
            for f in ("v6_lingxing_pg.sql","v6_term_seal.sql"):
                db.execute(Path(m.__file__).with_name(f).read_text("utf8"))
            db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                        VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
            def add(day,rows,shift=0):
                rec=receipt(day,n=len(rows),shift=shift)
                _,key,at,_,_,n,_,_,filters,_,_=rec
                body=key.encode()
                oid=digest(body)
                manifest=digest(canonical([*SCOPE,key,str(day),[[1,oid,n]]]))
                db.execute("""INSERT INTO lx_source.ad_capture
                    (store_id,sid,profile_id,capture_id,tool_id,first_day,last_day,filters,status,expected,
                     page_count,first_seen,last_seen,reviewed_at)
                     VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s,1,%s,%s,%s)""",
                    (*SCOPE,key,m._TOOL,day,day,canonical(filters),"checked" if n else "empty",n,at,at,at))
                db.execute("""INSERT INTO lx_source.receipt (store_id,receipt_id,origin,object_name,acquired_at,
                    content,byte_sha256,attrs) VALUES (%s,%s,'lingxing-mcp',%s,%s,%s,%s,'{}'::jsonb)""",
                    (SHOP,oid,m._TOOL,at,body,oid))
                db.execute("INSERT INTO lx_source.ad_page VALUES (%s,%s,%s,1,%s)",(SHOP,key,oid,n))
                db.execute("""INSERT INTO lx_source.term_batch(store_id,sid,profile_id,capture_id,report_day,
                           first_seen,last_seen,sealed_at,row_count,page_count,manifest_sha256)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s)""",
                          (*SCOPE,key,day,at,at,at,n,manifest))
                for i,(query,group,values) in enumerate(rows,2):
                    db.execute("""INSERT INTO lx_source.ad_row VALUES
                       (%s,%s,%s,1,%s,%s,'90',%s,'{}'::jsonb)""",
                       (SHOP,key,oid,i,digest(str(i)),group))
                    db.execute("""INSERT INTO lx_source.term_item (store_id,capture_id,page_no,row_no,
                        ad_type,campaign_id,campaign_name,group_id,group_name,query_raw,target_type,target_id,
                        target_text,match_type,impressions,clicks,cost,orders,sales,units,cpc,acos,roas)
                        VALUES (%s,%s,1,%s,'SP','90','C',%s,'G',%s,'keyword',%s,'K','broad',
                                %s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                               (SHOP,key,i,group,query,str(i),*values))
                return key
            # Use old controlled dates, including a Pacific 25-hour day.
            day1,day2=date(2023,11,5),date(2023,11,6)
            active=" A％_x "
            add(day1,[(active,"91",METRICS),(" A%_x ","91",METRICS),(active,"92",METRICS),
                      (active,"91",METRICS),(" a％_x ","91",METRICS)])
            add(day2,[(active,"91",(*METRICS[:4],None,*METRICS[5:]))])
            with patch.object(m,"DATABASE",db.info.dbname),patch.object(m,"bound",return_value=SCOPE):
                opts=dict(page_size=1)
                a=m.read(db,CTX,day1,day2,**opts)
                self.assertEqual(a["status"],"ready")
                self.assertEqual(a["total"],4)
                first=a["items"][0]
                self.assertEqual((first["group_id"],first["query"],first["source_rows"]),("91",active,3))
                self.assertIsNone(first["metrics"]["sales"])
                self.assertIsNone(first["metrics"]["acos"])
                self.assertIsNone(first["metrics"]["roas"])
                opts['evidence_id']=a["evidence_id"]
                b=m.read(db,CTX,day1,day2,page=2,**opts)
                self.assertEqual(b["total"],4)
                self.assertNotEqual(b["items"][0]["term_id"],first["term_id"])
                self.assertEqual(m.read(db,CTX,day1,day2,search="%_")["total"],1)
                self.assertEqual(m.read(db,CTX,day1,day2,campaign_id="90",group_id="92")["total"],1)
                exact=dict(search_mode="exact",match_type="BROAD",traffic="ALL",include_partial=False)
                qualified=m.read(db,CTX,day1,day2,search=active,filters=exact)
                self.assertEqual(qualified["total"],2)
                self.assertEqual(qualified["items"][0],first)
                self.assertEqual(m.read(db,CTX,day1,day2,search=active.strip(),filters=exact)["total"],0)
                self.assertEqual(m.read(db,CTX,day1,day2,filters=dict(exact,match_type="TARGET"))["total"],0)
                ranges=dict(exact,spend_min=Decimal("10.80"),clicks_min=9,orders_max=6)
                hit=m.read(db,CTX,day1,day2,filters=ranges)
                self.assertEqual(hit["items"],[first])
                self.assertEqual(m.read(db,CTX,day1,day2,filters=dict(ranges,acos_max=Decimal("50")))["total"],0)
                drill=dict(evidence_id=hit["evidence_id"],term_id=first["term_id"])
                self.assertEqual(m.read(db,CTX,day1,day2,filters=ranges,**drill)["term"],first)
                with self.assertRaises(HTTPException) as bad:
                    m.read(db,CTX,day1,day2,filters=dict(ranges,clicks_min=8),**drill)
                self.assertEqual(bad.exception.status_code,409)
                with self.assertRaises(HTTPException) as out:
                    m.read(db,CTX,day1,day2,filters=ranges,evidence_id=hit["evidence_id"],
                           term_id=qualified["items"][1]["term_id"])
                self.assertEqual(out.exception.status_code,404)
                opts.update(term_id=first["term_id"],detail_date=day1)
                details=m.read(db,CTX,day1,day2,**opts)
                self.assertEqual(details['term'],first)
                self.assertEqual(details['target_total'],2)
                self.assertEqual(details['targets'][0]['row'],2)
                page2=m.read(db,CTX,day1,day2,page=2,**opts)
                self.assertEqual(page2['targets'][0]['row'],5)
                self.assertEqual(page2['items'],details['items'])
                self.assertEqual(page2['items'][0]['metrics']['basis'],'ratio_of_sums')
                self.assertEqual(page2['items'][1]['metrics']['basis'],'source')
                # One group/term across a 365-day span must have one rank,
                # with the same original query and metrics on every page.
                last=day1+timedelta(days=364)
                add(last,[(active,"91",METRICS),(" A%_x ","91",METRICS)])
                annual=m.read(db,CTX,day1,last,page_size=1)
                self.assertEqual((annual["total"],annual["covered_days"],annual["expected_days"]),(4,3,365))
                top=annual["items"][0]
                self.assertEqual((top["query"],top["source_rows"],top["observed_days"]),(active,4,3))
                self.assertEqual(top["metrics"]["cost"],Decimal("14.40"))
                self.assertIsNone(top["metrics"]["sales"])
                annual_args=dict(page_size=1,evidence_id=annual["evidence_id"])
                second=m.read(db,CTX,day1,last,page=2,**annual_args)
                self.assertNotEqual(second["items"][0]["term_id"],top["term_id"])
                self.assertEqual(second["items"][0]["metrics"]["cost"],Decimal("7.20"))
                drilled=m.read(db,CTX,day1,last,term_id=top["term_id"],**annual_args)
                self.assertEqual((drilled["detail_date"],drilled["term"],len(drilled["items"])),(last,top,365))
                self.assertEqual(drilled["items"][62]["status"],"missing")
                self.assertIsNone(drilled["items"][62]["metrics"])
                self.assertEqual(drilled["target_total"],1)
                add(last,[],shift=2)
                with self.assertRaises(HTTPException) as stale:
                    m.read(db,CTX,day1,last,page=2,**annual_args)
                self.assertEqual(stale.exception.status_code,409)
                add(day1,[],shift=4)
                with self.assertRaises(HTTPException) as error:
                    m.read(db,CTX,day1,day2,**opts)
                self.assertEqual(error.exception.status_code,409)
                latest=m.read(db,CTX,day1,day1)
                self.assertEqual(latest['status'],'empty')
                self.assertEqual(latest['total'],0)
                no_orders=(*METRICS[:3],0,*METRICS[4:])
                unknown=(*METRICS[:3],None,*METRICS[4:])
                no_clicks=(METRICS[0],0,*no_orders[2:])
                add(day1,[("unknown","91",unknown),("unknown","91",no_orders),
                          ("converted","91",METRICS),("converted","91",no_orders),
                          ("kept","91",no_orders),("kept","92",no_orders),("no click","91",no_clicks)],shift=9)
                quick=dict(traffic="CLICKS_NO_ORDERS")
                good=m.read(db,CTX,day1,day1,filters=quick,page_size=1)
                self.assertEqual(good["total"],2)
                self.assertEqual(good["items"][0]["query"],"kept")
                self.assertEqual(good["items"][0]["group_id"],"91")
                next_page=m.read(db,CTX,day1,day1,filters=quick,page=2,page_size=1,
                                 evidence_id=good["evidence_id"])
                self.assertEqual(next_page["items"][0]["group_id"],"92")
                blocked=m.read(db,CTX,day1,last,filters=quick)
                self.assertTrue(blocked["metric_filter_blocked"])
                observed=m.read(db,CTX,day1,last,filters=dict(quick,include_partial=True))
                self.assertEqual(observed["status"],"partial")
                self.assertEqual(observed["total"],2)
                self.assertFalse(observed.get("metric_filter_blocked"))
                self.assertEqual([x["query"] for x in observed["items"]],["kept","kept"])
