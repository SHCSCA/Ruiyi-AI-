"""Exact product semantics, replay safety, and store isolation."""
import copy
from datetime import date, timedelta
from decimal import Decimal
import gzip
import os
from pathlib import Path
import tempfile
import unittest

from lx_contract import strict_loads
from v6_metrics import (ADDITIVE, PERFORMANCE, InvalidEvidence, aggregate, bounds, decimal,
                        display, identity, instant, validate_product)
from v6_reconcile import differences, totals
from v6_store import (Page, canonical, connect, digest, ingest, inspect_batch, install,
                      manifest_groups, nested, scope_of)
from v6_ingest_spool import restore_job
from lx_collect_routes import Job

STORE = "Fixture-US"
SID = 22
DAY = "2026-12-06"
STAMP = "2026-12-08T12:30:17-08:00"
DSN = os.environ.get("RUIYI_V6_INTEGRATION_DSN")


def item(child="A"):
    return dict.fromkeys(ADDITIVE,0) | {
        "asins":[{"asin":child,"sid":SID}],"sids":[SID],"currency_code":"USD",
        "parent_asins":[{"parent_asin":"P","sid":SID}],
        "price_list":[{"seller_sku":s} for s in ("A","B","A")],
        "acos":1,"tacos":1,"roas":0,"spend":"2.015","ads_sp_cost":"2.015"}


def page(rows, *, day=DAY, total=None, no=1, offset=0, at=STAMP, **filters):
    if total is None:
        total=len(rows)
    q={"sid":str(SID),"start_date":day,"end_date":day,"summary_field":"asin","currency_code":"USD",
       "stat_scope":"ALL","is_recently_enum":False,"length":100,"offset":offset,**filters}
    body=canonical({"code":0,"data":{"list":rows,"total":total}}).encode()
    m=dict(endpoint=PERFORMANCE,request=q,total=total,page=no,observed=at,records=len(rows),
           sha256=digest(body),file=f"{no}.json.gz")
    return Page.parse(m,body)


class MetricTest(unittest.TestCase):
    def test_blank_dsn_cannot_use_libpq_defaults(self):
        from unittest.mock import patch
        with patch.dict(os.environ,{"RUIYI_V6_DSN":"  "}), patch("psycopg.connect") as driver:
            for value in (None, "", "  "):
                with self.assertRaisesRegex(InvalidEvidence,"missing_warehouse_dsn"):
                    connect(value)
            driver.assert_not_called()
    def test_pacific_day_and_offset_required(self):
        for stamp,hours in [(date(2026,3,8),23),(date(2026,11,1),25),(date(2026,11,2),24)]:
            a,b=bounds(stamp)
            self.assertEqual(b-a,timedelta(hours=hours))
            self.assertEqual(bounds(stamp+timedelta(days=1))[0],b)
        with self.assertRaises(InvalidEvidence):
            instant("2026-01-01T00:00:00")

    def test_direct_values_survive_zero_sales(self):
        r=item()
        self.assertEqual(aggregate([r],original=True)["display"],{"acos":100,"tacos":100,"roas":0})
        self.assertEqual(aggregate([r])["display"],{"acos":None,"tacos":None,"roas":0})
        self.assertIsNone(aggregate([{**r,"spend":0}])["display"]["roas"])
        self.assertEqual(display("acos",Decimal(".12345")),Decimal("12.35"))

    def test_returned_roas_wins_at_half_cent_boundaries(self):
        for sales,spend,provider,derived in (("59.49","3.60","16.52","16.53"),
                                              ("189.98","28.00","6.78","6.79")):
            with self.subTest(sales=sales):
                row={**item(),"ad_sales_amount":sales,"spend":spend,"roas":provider}
                direct=aggregate([row],original=True)
                computed=aggregate([row])
                self.assertEqual(direct["sources"]["roas"],"lingxing")
                self.assertEqual(computed["sources"]["roas"],"ratio_of_sums")
                self.assertEqual(direct["display"]["roas"],Decimal(provider))
                self.assertEqual(computed["display"]["roas"],Decimal(derived))

    def test_ratio_of_sums_and_missing_values(self):
        a={**item(),"amount":"547.46","spend":"137.45","ad_sales_amount":"446.48"}
        b={**item("B"),"amount":"17109.84","spend":"2363.34","ad_sales_amount":"8678.88"}
        self.assertEqual(aggregate([a,b])["display"],dict(acos=Decimal("27.40"),tacos=Decimal("14.16"),roas=Decimal("3.65")))
        self.assertEqual(aggregate([a])["display"]["acos"],Decimal("30.79"))
        self.assertIsNone(aggregate([a,b])["values"]["clicks"])
        for group,mode in [([],False),([a,b],True),([{**a,"amount":None}],False)]:
            with self.assertRaises(InvalidEvidence):
                aggregate(group,original=mode)
        for value in [True,1.25,"Infinity","NaN","2.2"]:
            with self.assertRaises(InvalidEvidence):
                decimal(value,"order_items")

    def test_preserve_sku_set_and_reject_bad_grain(self):
        self.assertEqual(validate_product(item(),SID,"USD").skus,("A","B"))
        x=item()
        x["parent_asins"].append({"parent_asin":"P2","sid":SID})
        self.assertIsNone(identity(x,SID,"USD").parent)
        for field,value in [("currency_code","CAD"),("sids",[3]),("asins",[]),("price_list",[{"sid":3}])]:
            with self.assertRaises(InvalidEvidence):
                validate_product({**item(),field:value},SID,"USD")
        with self.assertRaisesRegex(InvalidEvidence,"nonzero_placeholder"):
            validate_product(item("-"),SID,"USD")

    def test_control_diffs_include_presence(self):
        fields={k:Decimal(0) for k in ADDITIVE}
        check=list(differences({"a":fields,"b":fields},{"a":dict(fields,amount=2)}))
        self.assertEqual([x["field"] for x in check],["amount","presence"])
        self.assertIsNone(totals({"a":fields})["acos"])
        result=totals({"a":dict(fields,amount=-2,ad_sales_amount=-1,spend=-1)})
        self.assertTrue(all(result[k] is None for k in ("acos","tacos","roas")))


class EvidenceTest(unittest.TestCase):
    def test_page_boundaries(self):
        p=page([item()],total=2)
        q=page([item("B")],total=2,no=2,offset=1)
        self.assertEqual(inspect_batch([p,q],SID)[4],"captured")
        self.assertEqual(inspect_batch([p],SID)[4],"partial")
        self.assertEqual(inspect_batch([page([])],SID)[4],"empty")
        cases=[(page([item(),item()]),"duplicate_record"),(page([item()],no=2),"pagination_gap"),
               (page([item()],offset=1),"pagination_gap"),(page([item("-")]),"nonzero_placeholder")]
        for source,reason in cases:
            self.assertIn(reason,inspect_batch([source],SID)[-1]["blocking"])
        with self.assertRaises(InvalidEvidence):
            inspect_batch([p,page([item("B")],day="2026-12-07")],SID)
        with self.assertRaises(InvalidEvidence):
            inspect_batch([p],3)

    def test_scope_filters_not_dates_sort_or_page(self):
        q=page([item()]).meta["request"]
        a=scope_of(PERFORMANCE,q)
        self.assertEqual(a,scope_of(PERFORMANCE,{**q,"start_date":"2020-01-01","length":5,"sort_type":"desc"}))
        for field,value in [("summary_field","parent_asin"),("search_value",["A"]),("currency_code","EUR"),
                            ("sid",33),("stat_scope","other"),("is_recently_enum",True)]:
            self.assertNotEqual(a,scope_of(PERFORMANCE,{**q,field:value}))

    def test_original_bytes_and_json(self):
        p=page([item()])
        with self.assertRaises(InvalidEvidence):
            Page.parse(p.meta,p.body+b" ")
        for payload in [b'{"a":2,"a":3}',b'{"a":Infinity}']:
            with self.assertRaises(ValueError):
                strict_loads(payload)
        with self.assertRaises(InvalidEvidence):
            page([{**item(),"accessToken":"not-for-storage"}])
        self.assertEqual(nested({"budget":'{"policy":"daily"}',"bidding":'{"v":0.00007}'}),
                         {"budget":{"policy":"daily"},"bidding":{"v":Decimal("0.00007")}})
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/"1.json.gz").write_bytes(gzip.compress(p.body))
            f=root/"receipt.json"
            f.write_text(canonical([p.meta]),"utf8")
            saved,=manifest_groups(f)
            self.assertEqual(saved[0].body,p.body)
            f.write_text(canonical([{**p.meta,"file":"../escape"}]),"utf8")
            with self.assertRaises(InvalidEvidence):
                list(manifest_groups(f))

    def test_constrained_ad_replay(self):
        for j in [Job(1,SID,DAY,"202","sb","campaigns"),Job(53,SID,DAY,"202",target_type="target"),
                  Job(40,SID,DAY,items=("SKU",),group_type="hourly")]:
            data={"observed":STAMP,"scope":j.scope,"scope_key":j.key}
            self.assertEqual(restore_job(data,SID).key,j.key)
            altered=copy.deepcopy(data)
            altered["scope"]["endpoint"]="/out-of-scope"
            with self.assertRaises(InvalidEvidence):
                restore_job(altered,SID)


@unittest.skipUnless(DSN,"requires isolated PostgreSQL test DSN")
class ReplayTest(unittest.TestCase):
    def test_replay_does_not_promote_old_quarantine(self):
        with connect(DSN) as db, db.transaction(force_rollback=True):
            install(db,STORE,SID)
            pages=[page([])]
            receipt=ingest(db,STORE,SID,pages)
            self.assertEqual(receipt["state"],"empty")
            stamp=db.execute("""UPDATE v6.sys_batch SET state='quarantine' WHERE batch_id=%s
                RETURNING verified_at""",(receipt["batch"],)).fetchone()[0]
            again=ingest(db,STORE,SID,pages)
            self.assertTrue(again['replayed'])
            self.assertEqual(again["state"],"quarantine")
            self.assertEqual(db.execute("SELECT state,verified_at FROM v6.sys_batch WHERE batch_id=%s",
                (receipt["batch"],)).fetchone(),("quarantine",stamp))
            fresh=ingest(db,STORE,SID,[page([],at="2026-12-08T14:30:17-08:00")])
            self.assertNotEqual(receipt["batch"],fresh["batch"])
            self.assertEqual(fresh["state"],"empty")

    def test_checked_identity_and_idempotence(self):
        with connect(DSN) as db, db.transaction(force_rollback=True):
            install(db,STORE,SID)
            self.assertFalse(install(db,STORE,SID)["created"])
            zero={**item("-"),**dict.fromkeys(ADDITIVE,0)}
            pages=[page([item(),zero])]
            result=ingest(db,STORE,SID,pages)
            self.assertEqual((result["state"],result["effective"]),("checked",1))
            self.assertTrue(ingest(db,STORE,SID,pages)["replayed"])
            new=ingest(db,STORE,SID,[page([item(),zero],at="2026-12-08T14:30:17-08:00")])
            self.assertNotEqual(result["batch"],new["batch"])
            self.assertEqual(new["scope"],result["scope"])
            self.assertEqual(db.execute("""SELECT spend,acos,roas,tacos,seller_skus FROM
                v6.dwd_product_performance_daily WHERE batch_id=%s""",(result["batch"],)).fetchall(),
                [(Decimal("2.015"),1,0,1,["A","B"])])
            partial=ingest(db,STORE,SID,[page([item()],total=5)])
            self.assertEqual(partial["state"],"partial")
            self.assertEqual(db.execute("SELECT count(*) FROM v6.dwd_product_performance_daily WHERE batch_id=%s",
                                        (partial["batch"],)).fetchone(),(0,))
            db.execute("UPDATE v6.ods_record SET raw_payload='{}'::jsonb WHERE batch_id=%s",(result["batch"],))
            with self.assertRaisesRegex(InvalidEvidence,"row_readback_mismatch"):
                ingest(db,STORE,SID,pages)
