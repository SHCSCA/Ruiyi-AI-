"""GROUP daily rollup and receipt replay. No real merchant identifiers or network."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

import v6_group_rollup as gr
import v6_lingxing_read as lx
from v6_store import canonical, connect, digest
from v6_metrics import InvalidEvidence, PT


SCOPE=("GOTONOVO-US",123,"4321")
SHOP, SID, PROFILE=SCOPE
DAY=date(2025,1,1)
T=datetime(2025,1,2,17,tzinfo=timezone.utc)
CTX=dict(store_id=SHOP,sid=SID,stage="preview")
SUMMARY=dict(impressions="125",clicks="3",spends="0.18",sales="0.72",orders="1",ad_units="2",
             cpc="0.06",acos="25.00",roas="4.00")


def group(n=1,**edits):
    item=dict(SUMMARY,campaign_id="12",profile_id=PROFILE,store_name=SHOP,store_country="US",
              sponsored_type="sp",ad_group_id=str(n),campaign_name="demo",name="offline",
              other_private_field="server only")
    item.update(edits)
    return item


def original(rows,total):
    payload=dict(success=True,code=1,recordsFiltered=total,data=rows)
    return canonical(dict(success=True,code=1,data=payload)).encode(),payload


def receipt(rows, summary=None, **extra):
    args=lx.request(lx.GROUP,PROFILE,DAY,DAY,**extra)
    args.pop("page")
    pages=[]
    trace=[]
    for number,start in enumerate(range(0,max(1,len(rows)),200),1):
        stamp=T+timedelta(seconds=number-1)
        page=rows[start:start+200]
        total=dict(SUMMARY) if summary is None else summary
        content,_=original([total,*page],len(rows))
        sha=digest(content)
        attrs=dict(query=dict(args,page=number),at=stamp.isoformat())
        oid=digest(canonical([SHOP,"lingxing-mcp",lx.GROUP,sha,attrs]))
        ids=[]
        for no,r in enumerate(page,2):
            c,g=r["campaign_id"],r["ad_group_id"]
            ids.append([no,digest(canonical([c,g])),c,g])
        pages.append([number,len(ids),oid,content,sha,stamp,attrs,True,ids])
        trace.append([stamp.isoformat(),sha])
    cid=digest(canonical([*SCOPE,lx.GROUP,args,trace]))
    return cid,[args,"checked" if rows else "empty",len(rows),len(pages),T,pages[-1][5],True,len(rows)],pages


def project(sample):
    return gr._receipt(SCOPE,DAY,*sample)


class Verification(unittest.TestCase):
    def test_percentage_points_and_direct_zero(self):
        c,rows,headers=project(receipt([group(acos="0",roas=0,cpc="0.00")]))
        self.assertEqual(c,[])
        self.assertEqual(rows[0][-3:],(0,0,0))
        self.assertEqual(headers[0]["acos"],Decimal("25.00"))
        self.assertEqual(gr._compare(rows,headers)[0],"matched")
        self.assertNotIn("server only",repr(rows))

    def test_full_profile_and_campaign_shard(self):
        for sort in ("impressions","spends"):
            for channel,label in [("sp","SP"),("hsa","SB"),("sb","SB"),("sbv","SBV"),("sd","SD")]:
                campaigns,rows,headers=project(receipt([group(sponsored_type=channel)],
                                   sort_field=sort,campaign_id=["12","13"]))
                self.assertEqual(campaigns,["12","13"])
                self.assertEqual(rows[0][3:10],(1,2,"12","1",label,"demo","offline"))
                self.assertEqual(gr._compare(rows,headers)[0],"matched")
        with self.assertRaisesRegex(InvalidEvidence,"invalid_group_projection"):
            project(receipt([group()],campaign_id=["13"]))

    def test_repeat_total_never_summed_and_exact_numeric(self):
        summary={**SUMMARY,**{k:str(Decimal(SUMMARY[k])*201) for k in gr.ADDITIVE}}
        _,rows,headers=project(receipt([group(n+1) for n in range(201)],summary))
        self.assertEqual([len(rows),len(headers)],[201,2])
        self.assertEqual(rows[-1][3:5],(2,2))
        status,totals,diff=gr._compare(rows,headers)
        self.assertEqual((status,diff,totals["spends"]),("matched",[],Decimal("36.18")))
        self.assertNotIn("acos",totals)
        headers[1]["clicks"]+=1
        status,_,diff=gr._compare(rows,headers)
        self.assertEqual(status,"different")
        self.assertEqual(diff,[dict(reason="page_total_changed",field="clicks",page=2)])

    def test_summary_difference_missing_and_empty(self):
        _,rows,head=project(receipt([group(spends="0.180000001")]))
        status,_,diff=gr._compare(rows,head)
        self.assertEqual(status,"different")
        self.assertEqual(diff[0]["detail"],Decimal("0.180000001"))
        _,rows,head=project(receipt([group(clicks=None,roas="--")]))
        status,sums,_=gr._compare(rows,head)
        self.assertEqual(status,"incomplete")
        self.assertIsNone(sums["clicks"])
        self.assertIsNone(rows[0][-1])
        _,rows,head=project(receipt([],{}))
        self.assertEqual(gr._compare(rows,head),("empty",{},[]))
        with self.assertRaises(InvalidEvidence):
            gr._compare(rows,[dict(clicks=1)])

    def test_invalid_numeric_or_scope_is_never_silently_coerced(self):
        for edit in (dict(impressions="1.2"),dict(orders=True),dict(clicks="1e6"),dict(cpc="NaN"),
                     dict(acos="23%"),dict(orders=2**63),dict(spends="1,303.4"),dict(ad_units=[]),
                     dict(profile_id="111"),dict(store_country="DE"),dict(currency_code="GBP"),
                     dict(store_name="wrong"),dict(sponsored_type="random"),dict(report_date='2024-12-31')):
            with self.subTest(fields=list(edit)),self.assertRaises(InvalidEvidence):
                project(receipt([group(**edit)]))
        for edit in (dict(sort_field="unknown"),dict(with_ring=False),dict(length=100),
                     dict(ads_strategy=["TimingTactics"]),dict(report_date="2025-01-01 - 2025-01-05")):
            with self.subTest(fields=list(edit)),self.assertRaises(InvalidEvidence):
                project(receipt([group()],**edit))

    def test_receipt_corruption_or_duplicate_is_rejected(self):
        for index,value in [(0,2),(1,13),(2,"x"),(3,b"{}"),(4,"bad"),(5,T+timedelta(seconds=1)),
                            (6,{}),(7,False),(8,[])]:
            key,c,p=receipt([group()])
            p[0][index]=value
            with self.assertRaises(InvalidEvidence):
                project((key,c,p))
        for index,value in [(0,{}),(1,"empty"),(2,2),(3,2),(4,T+timedelta(seconds=1)),
                            (5,T+timedelta(seconds=1)),(6,False),(7,0)]:
            key,c,p=receipt([group()])
            c[index]=value
            with self.assertRaises(InvalidEvidence):
                project((key,c,p))
        with self.assertRaises(InvalidEvidence):
            project(receipt([group(),group()]))
        key,c,p=receipt([group()])
        with self.assertRaises(InvalidEvidence):
            project(("f"*64,c,p))
        p[0][8][0][1]="f"*64
        with self.assertRaises(InvalidEvidence):
            project((key,c,p))

    def test_requires_caller_transaction_and_deployment(self):
        db=MagicMock()
        db.info.transaction_status=0
        with self.assertRaisesRegex(InvalidEvidence,"capture_transaction_required"):
            gr.seal(db,SCOPE,DAY,"f"*64)
        db.info.transaction_status=2
        with patch.object(gr,"binding",return_value=CTX),patch.object(gr,"bound",return_value=SCOPE):
            with self.assertRaisesRegex(InvalidEvidence,"store_not_authorized"):
                gr.seal(db,(SHOP,1,PROFILE),DAY,"f"*64)
        db.execute.assert_not_called()


@unittest.skipUnless(os.getenv("RUIYI_V6_INTEGRATION_DSN"),"dedicated test database required")
class PostgreSQL(unittest.TestCase):
    def test_real_copy_idempotence_and_corrupt_projection(self):
        day=datetime.now(PT).date()-timedelta(days=1)
        sql=Path(gr.__file__).with_name("v6_lingxing_pg.sql").read_text("utf8")
        with connect(os.environ["RUIYI_V6_INTEGRATION_DSN"]) as db,db.transaction(force_rollback=True):
            self.assertRegex(db.info.dbname,r"^(?:test_[a-z0-9_]+|[a-z][a-z0-9_]*_test)$")
            self.assertIsNone(db.execute("SELECT to_regnamespace('lx_source')").fetchone()[0])
            db.execute(sql)
            db.execute("""INSERT INTO lx_source.binding(store_id,sid,profile_id,marketplace,timezone,registration_basis)
                          VALUES (%s,%s,%s,'US','America/Los_Angeles','campaign_receipt_and_scoped_mcp_read')""",SCOPE)
            gr.install(db)
            gr.install(db)
            reader=MagicMock()
            reader.fetch.return_value=original([SUMMARY,group(acos="25.00")],1)
            with patch.object(gr,"binding",return_value=CTX),patch.object(gr,"bound",return_value=SCOPE), \
                    patch.object(lx,"bound",return_value=SCOPE):
                key=lx.capture(db,reader,lx.GROUP,day,day,include_capture_id=True)["capture_id"]
                report=gr.seal(db,SCOPE,day,key)
                self.assertEqual(report,dict(status="matched",rows=1,pages=1,ad_types={"SP":1},
                                              difference_count=0,reused=False,scope_kind="profile"))
                self.assertTrue(gr.seal(db,SCOPE,day,key)["reused"])
                self.assertEqual(db.execute("SELECT acos,spends,row_no FROM lx_source.group_item").fetchall(),
                                 [(Decimal("25"),Decimal("0.18"),2)])
                with db.transaction(force_rollback=True):
                    db.execute("UPDATE lx_source.group_item SET acos=0")
                    with self.assertRaisesRegex(InvalidEvidence,"group_readback_mismatch"):
                        gr.seal(db,SCOPE,day,key)
                with db.transaction(force_rollback=True):
                    db.execute("UPDATE lx_source.ad_row SET raw_payload=raw_payload-'other_private_field'")
                    with self.assertRaisesRegex(InvalidEvidence,"invalid_group_page"):
                        gr.seal(db,SCOPE,day,key)
                reader.fetch.return_value=original([SUMMARY,group(spends="0.25")],1)
                key=lx.capture(db,reader,lx.GROUP,day,day,campaign_id=["12"],include_capture_id=True)["capture_id"]
                report=gr.seal(db,SCOPE,day,key)
                self.assertEqual((report["status"],report["difference_count"],report["scope_kind"]),
                                 ("different",1,"campaigns"))
                self.assertEqual(db.execute("SELECT count(*) FROM lx_source.group_item").fetchone(),(2,))
                reader.fetch.return_value=original([],0)
                key=lx.capture(db,reader,lx.GROUP,day,day,include_capture_id=True)["capture_id"]
                self.assertEqual(gr.seal(db,SCOPE,day,key)["status"],"empty")
