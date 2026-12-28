"""Offline sizing and sample selection. No raw documents or PG sessions."""
from datetime import date, timedelta
import json
import re
import unittest
from unittest.mock import MagicMock, patch

import v6_history_footprint as history
from v6_metrics import InvalidEvidence, bounds


LAST=date(2026,12,15)
FIRST=LAST-timedelta(days=364)
SCOPE=("GOTONOVO-US",83,"84403195123")
CTX=dict(store_id=SCOPE[0],sid=SCOPE[1],stage="preview",closed_through=LAST)
MB=2**20


class Footprint(unittest.TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.enterContext(patch.object(history,"bound",return_value=SCOPE))
        self.used=13000*MB
        self.safe=True
        self.relations=[(name,100000,20000,30000) for name in history._RELATIONS]
        self.rows={"sp":[(FIRST,1000,1,4111,True,False)],
                   "brand":[],
                   "terms":[(FIRST,200,1,1222,True,True)]}
        def execute(sql,args=None):
            self.assertRegex(sql.strip(),r"^(SELECT|WITH) ")
            self.assertNotRegex(sql.upper(),r"\b(UPDATE|INSERT|DELETE|COPY|ALTER|INTO|TRUNCATE)\b")
            if "pg_database_size" in sql:
                return MagicMock(fetchone=lambda:(self.safe,bounds(LAST)[1]+timedelta(hours=1),self.used))
            if sql==history._POPULATION:
                return [("product_day",10,10,10000),("brand_day",10,10,1000),
                        ("term",10,10,2000),("ad",20,20,4000),("receipt",20,0,0)]
            if sql==history._SIZE:
                self.assertEqual(args,(history._RELATIONS,))
                return self.relations
            self.assertEqual(args,(*SCOPE,FIRST,LAST))
            self.assertIn("pg_column_size",sql)
            self.assertNotRegex(sql,r"\b(sha256|convert_from|raw_payload|query_raw)\b")
            self.assertIn("transaction_timestamp()",sql)
            if sql==history._TERMS:
                self.assertIn("BETWEEN 3 AND 365",sql)
                self.assertIn("copies=1",sql)
                self.assertIn("lx_source.ad_row",sql)
                return self.rows["terms"]
            self.assertIn("AND b.recovered",sql)
            name,=re.findall(r"FROM lx_source\.(product|brand)_day_batch b",sql)
            return self.rows[{"product":"sp","brand":"brand"}[name]]
        self.db.execute.side_effect=execute

    def audit(self):
        return history.audit(self.db,CTX,SCOPE,FIRST,LAST)

    def test_exact_physical_totals_are_disjoint_from_attribution(self):
        report=self.audit()
        self.assertEqual(report["database_bytes"],self.used)
        self.assertEqual(len(report["relations"]),12)
        self.assertEqual(report["measured_relations_bytes"],1200000)
        row=report["relations"]["receipt"]
        self.assertEqual(row,dict(total_bytes=100000,heap_and_aux_bytes=50000,
                                  toast_including_index_bytes=30000,main_index_bytes=20000,population=20))
        sp=report["feeds"]["sp"]
        first,=sp["days"]
        self.assertEqual(first["stored_payload_bytes"],4111)
        self.assertEqual((first["rows"],first["pages"],first["batches"]),(1000,1,1))
        self.assertEqual(first["estimated"],dict(total_bytes=30000,heap_and_aux_bytes=15000,
                          toast_including_index_bytes=9000,main_index_bytes=6000))
        self.assertEqual((sp["mean_bytes"],sp["p90_bytes"],sp["peak_bytes"]),(30000,)*3)
        terms=report["feeds"]["terms"]
        self.assertEqual(terms["estimated_bytes"],2*10000+4*5000)
        self.assertEqual(terms["days"][0]["later_seal_batches"],1)
        self.assertIsNone(report["feeds"]["brand"]["mean_bytes"])
        self.assertIsNone(report["disk_free_bytes"])
        for value in (SCOPE[0],SCOPE[2],"capture_id","profile_id","receipt_id","raw_payload"):
            self.assertNotIn(value,json.dumps(report))
        # The measured payload length is a diagnostic, not a thirteenth relation.
        self.rows["sp"][0]=(FIRST,1000,1,8877,True,False)
        self.assertEqual(self.audit()["feeds"]["sp"]["estimated_bytes"],30000)

    def test_duplicate_and_invalid_days_never_inflate_per_day_samples(self):
        self.rows["terms"].extend([(FIRST,100,1,700,True,False),(FIRST+timedelta(days=1),0,1,40,True,False),
            (LAST,121,1,None,False,False),(LAST-timedelta(days=1),200,1,600,True,False)])
        result=self.audit()["feeds"]["terms"]
        self.assertEqual((result["day_count"],result["batches"],result["sample_days"],result["unverified_days"]),
                         (4,5,1,1))
        self.assertEqual([r["state"] for r in result["days"]],["multiple","empty","counted","invalid"])
        self.assertEqual(result["days"][0]["rows"],300)
        self.assertEqual(result["days"][0]["stored_payload_bytes"],1922)
        self.assertIsNone(result["days"][-1]["estimated"])
        self.assertEqual(result["mean_bytes"],40000)

    def test_automatic_and_discretionary_headroom_are_separate(self):
        self.used=(history.REPORT_LIMIT_MIB-100)*MB
        result=self.audit()
        self.assertEqual(result["report_headroom_bytes"],100*MB)
        self.assertEqual(result["recovery_headroom_bytes"],0)
        self.assertEqual(result["disk_reserve_bytes"],history.DATA_RESERVE_MIB*MB)
        self.used=history.REPORT_LIMIT_MIB*MB+1
        self.assertEqual(self.audit()["report_headroom_bytes"],0)

    def test_no_guess_for_broken_size_or_unbound_dates(self):
        for ctx,scope,start,stop in ((dict(CTX,stage="verified"),SCOPE,FIRST,LAST),
            (CTX,(SCOPE[0],SCOPE[1],"99"),FIRST,LAST),(CTX,SCOPE,FIRST,LAST-timedelta(days=1)),
            (CTX,SCOPE,FIRST+timedelta(days=1),LAST+timedelta(days=1))):
            with self.assertRaises(InvalidEvidence):
                history.audit(self.db,ctx,scope,start,stop)
        self.db.execute.assert_not_called()
        self.safe=False
        with self.assertRaisesRegex(InvalidEvidence,"invalid_audit_snapshot"):
            self.audit()
        self.safe=True
        removed=self.relations.pop()
        with self.assertRaisesRegex(InvalidEvidence,"missing_history_tables"):
            self.audit()
        self.relations.append((removed[0],40000,30000,30000))
        with self.assertRaisesRegex(InvalidEvidence,"invalid_relation_inventory"):
            self.audit()
