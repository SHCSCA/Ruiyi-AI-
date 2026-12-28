"""An advertising sample, a sealed receipt and a registered account answer different questions."""
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
import unittest
from unittest.mock import MagicMock, patch

import lx_contract
import v6_audit_routes as audit
import v6_interface_coverage as coverage
from v6_metrics import InvalidEvidence
from v6_store import canonical, connect, digest, install, register_dictionary, scope_of

DAY = date(2026, 12, 6)
CUTOFF = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
CTX = dict(store_id="interface-fixture",sid=781245,stage="preview",release_id=1,published=CUTOFF)
DSN = os.getenv("RUIYI_V6_INTEGRATION_DSN")


class InterfaceCoverage(unittest.TestCase):
    def test_contract_is_not_the_report(self):
        specs, all_specs, encoded = coverage._catalogue()
        self.assertEqual(set(specs),set(range(1,67)))
        self.assertEqual(len(json.loads(all_specs)),198)
        self.assertEqual(sum(not x["path"] for x in specs.values()),11)
        sampled = next(v for v in specs.values() if v["status"]=="observed")
        result = coverage._item(sampled,True,None,None,{},False)
        self.assertEqual((result["status"],result["contract_status"],result["field_basis"]),
                         ("unverified","observed","contract"))
        self.assertIsNone(result["fields"])
        self.assertIsNone(result["first"])
        self.assertEqual(result["batches"],0)
        single = json.loads(encoded[sampled["id"]])
        self.assertEqual([e["version"] for e in single],list(coverage.SUPPORTED))
        trusted = {(v,e["id"]):e for v in coverage.SUPPORTED
                   for e in lx_contract.load_contract(v)["endpoints"]}
        for x in json.loads(all_specs):
            self.assertEqual(x["fingerprint"],digest(canonical(trusted[x["version"],x["endpoint_id"]])))
            self.assertNotIn("definition",x)
        self.assertLess(len(all_specs),80000)

    def test_no_ledger_issue_counts_as_a_native_nonempty_receipt(self):
        spec = coverage._catalogue()[0][1]
        for counts,status in ((dict(observed=1,empty=1,invalid=3),"observed"),
                              (dict(empty=1,extracted=2),"empty"),
                              (dict(extracted=2,partial=1),"extracted"),
                              (dict(partial=1,quarantined=1),"partial"),
                              (dict(quarantined=4),"quarantine"),
                              (dict(invalid=1),"quarantine"),({},"unverified")):
            with self.subTest(counts=counts):
                row=coverage._item(spec,True,None,None,counts,True)
                self.assertEqual(row["status"],status)
                self.assertEqual(row["batches"],sum(counts.values()))
                self.assertEqual(row["fields"],spec["fields"])
                self.assertIsNot(row["fields"],spec["fields"])
        with self.assertRaisesRegex(InvalidEvidence,"unverified_interface_evidence"):
            coverage._item(spec,False,None,None,dict(observed=1),True)

    def test_current_permission_does_not_advance_historical_coverage(self):
        now=CUTOFF+timedelta(days=2)
        db = MagicMock()
        rows=[(1,True,66,66,None,None,0,0,0,0,0,0)]
        cursor=db.execute.return_value
        cursor.fetchone.side_effect=[(False,True,True),(now,)]
        cursor.fetchall.side_effect=[rows,[("keyword",True,"checked",5,30,30,5)],[(False,1)]]
        with patch.object(audit,"connect") as conn,patch.object(audit,"current",return_value=CTX):
            conn.return_value.__enter__.return_value=db
            result=json.loads(audit.interfaces(CTX["store_id"],1,1).body)
        self.assertTrue(result["contract_complete"])
        self.assertEqual(result["items"][0]["status"],"unverified")
        self.assertFalse(result["authorization"]["configured"])
        self.assertIn("count(DISTINCT ident)", db.execute.call_args.args[0])
        self.assertIn("^[1-9][0-9]{0,30}$", db.execute.call_args.args[0])
        self.assertNotEqual(result["as_of"],result["authorization"]["as_of"])
        self.assertEqual(result["as_of"],CUTOFF.astimezone(audit.PT).isoformat())
        self.assertEqual(result["progress_at"],result["authorization"]["as_of"])

    def test_detailed_stream_cannot_escape_inventory_filter(self):
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[]
        coverage.inventory(db,CTX)
        list(coverage.eligible_batches(db,CTX,1))
        list(coverage.all_eligible(db,CTX))
        self.assertEqual(db.execute.call_count,3)
        for call in db.execute.call_args_list:
            sql, params = call.args
            self.assertTrue(sql.startswith(coverage._EVIDENCE))
            self.assertEqual(params[1:5],(CTX["store_id"],CTX["sid"],CUTOFF,CUTOFF))
            self.assertNotIn("v6.ods_record",sql)
            self.assertNotIn("raw_payload",sql)
            self.assertNotIn("body_gzip",sql)
            for predicate in ("b.verified_at>=b.received_at","b.expected_rows=b.received_rows",
                              "h.last_page=b.page_count","h.rows=b.received_rows",
                              "c.definition_hash=x.fingerprint","sha256(convert_to(c.definition::text"):
                self.assertIn(predicate,sql)
        self.assertIn("category='observed'",db.execute.call_args.args[0])
        for bad in (None,0,-1,67,True,"1"):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_ad_endpoint"):
                coverage.eligible_batches(db,CTX,bad)


@unittest.skipUnless(DSN,"requires isolated PG")
class InterfaceReceipts(unittest.TestCase):
    def setUp(self):
        self.db=db=connect(DSN)
        self.addCleanup(db.close)
        self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
        self.enterContext(db.transaction(force_rollback=True))
        install(db,CTX["store_id"],CTX["sid"])
        register_dictionary(db,lx_contract.V3_VERSION)
        self.n=0
        self.spec=coverage._catalogue()[0][1]

    def add(self,kind="response",state="captured",rows=1,when=CUTOFF,verify=CUTOFF,
            expected=None,day=DAY,version=lx_contract.V3_VERSION,blocking=False,header=True):
        self.n+=1
        batch=digest("if-coverage-"+str(self.n))
        endpoint=self.spec["path"]
        scope=scope_of(endpoint,{"sid":CTX["sid"]})
        self.db.execute("""INSERT INTO v6.sys_batch(batch_id,store_id,sid,endpoint,scope_id,scope,source_kind,
             first_day,last_day,currency,received_at,contract_version,expected_rows,received_rows,page_count,
             state,issues,verified_at)
             VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,'USD',%s,%s,%s,%s,1,%s,%s::jsonb,%s)""",
             (batch,CTX["store_id"],CTX["sid"],endpoint,digest(canonical(scope)),canonical(scope),kind,day,day,
              when,coverage.PRODUCT_VERSION+"+"+version,rows if expected is None else expected,rows,state,
              canonical(dict(blocking=["test"] if blocking else [])),verify))
        if header:
            body=canonical(dict(code=0,data=[{}]*rows)).encode()
            zipped=gzip.compress(body)
            self.db.execute("""INSERT INTO v6.ods_response(batch_id,page_no,request,request_sha256,
                     observed_at,row_count,total,body_sha256,body_gzip,gzip_sha256)
                VALUES (%s,1,'{}','test',%s,%s,%s,%s,%s,%s)""",
                (batch,when,rows,rows,digest(body),zipped,hashlib.sha256(zipped).digest()))
        return batch

    def test_native_extracted_empty_rejected_and_late_are_disjoint(self):
        valid=self.add()
        self.add(state="empty",rows=0)
        self.add(kind="extracted",day=DAY-timedelta(days=2))
        self.add(state="partial",expected=2)
        self.add(state="quarantine")
        self.add(kind="legacy")
        self.add(expected=4)
        self.add(blocking=True)
        self.add(header=False)
        self.add(verify=CUTOFF-timedelta(minutes=3))
        self.add(version="unsupported")
        late=self.add(verify=CUTOFF+timedelta(minutes=1))
        self.add(when=CUTOFF+timedelta(minutes=2),verify=CUTOFF+timedelta(minutes=2))
        self.add(verify=None)
        result=coverage.inventory(self.db,CTX)
        self.assertEqual((result["contract_verified_count"],result["contract_complete"]),(66,True))
        self.assertEqual(len(result["items"]),66)
        row=result["items"][0]
        self.assertEqual((row["status"],row["first"],row["last"],row["batches"]),("observed",DAY,DAY,11))
        self.assertEqual([row[k] for k in coverage.COUNTS],[1,1,1,1,1,6])
        self.assertTrue(all(x["status"]=="unverified" for x in result["items"][1:]))
        self.assertEqual(list(coverage.eligible_batches(self.db,CTX,1)),[(valid,1,1)])
        self.assertEqual(list(coverage.all_eligible(self.db,CTX)),[(1,valid,1,1)])
        newer=dict(CTX,published=CUTOFF+timedelta(minutes=1))
        self.assertEqual({bid for bid,*_ in coverage.eligible_batches(self.db,newer,1)},{valid,late})
        self.assertEqual(coverage.inventory(self.db,CTX),result)

    def test_bad_registration_never_supplies_the_field_dictionary(self):
        self.add()
        self.db.execute("""UPDATE v6.sys_contract SET definition=jsonb_set(definition,'{name}','"CHANGED"')
             WHERE endpoint_id=1 AND version=%s""",(lx_contract.V3_VERSION,))
        result=coverage.inventory(self.db,CTX,1)
        self.assertEqual((result["contract_verified_count"],result["contract_complete"]),(65,False))
        row=result["items"][0]
        self.assertFalse(row["contract_verified"])
        self.assertEqual(row["name"],self.spec["name"])
        self.assertEqual((row["status"],row["invalid"]),("quarantine",1))
        self.assertEqual(list(coverage.eligible_batches(self.db,CTX,1)),[])
