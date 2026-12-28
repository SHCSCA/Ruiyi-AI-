"""Synthetic tests only. No server, token, DSN, spool or production credentials."""
from contextlib import nullcontext
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import MagicMock, patch, call

import lx_contract
from test_v6_bulk import SID,spool
from v6_metrics import InvalidEvidence
from v6_store import digest,canonical
import v6_pg_delta as delta


STORE="GOTONOVO-US"
NOW=datetime(2026,12,18,12,tzinfo=timezone.utc)
IDENTITY=(STORE,SID,"a"*64)
CTX=dict(store_id=STORE,sid=SID,stage="preview",scope_id="b"*64)
K=digest("sample")
OTHER=digest("refresh")


def connection(identity):
    obj=MagicMock(autocommit=True)
    obj.info=SimpleNamespace(dbname=identity[0],port=identity[1],host=identity[2],
                             transaction_status=0,server_version=180001,encoding="utf-8")
    obj.transaction.side_effect=lambda *args,**kwargs:nullcontext()
    return obj


def entry(kind="checked",sealed=True,now=NOW):
    n=1 if kind=="checked" else 0
    return delta.Entry(dict(state=kind,received_rows=n),now,dict(row_count=n) if sealed else None,
                       now if sealed else None)


class Delta(unittest.TestCase):
    def setUp(self):
        self.src=connection(delta.SOURCE)
        self.dst=connection(delta.TARGET)

    def test_explicit_fixed_peers_cannot_be_substituted(self):
        delta._connections(self.src,self.dst)
        for side,name,bad in [("src","port",55582),("src","host","/tmp"),("src","dbname","test_other"),
                              ("dst","dbname","ruiyi_warehouse_test"),("dst","port",55471),("dst","host","localhost"),
                              ("dst","transaction_status",2),("src","server_version",170004)]:
            with self.subTest(side=side,key=name),patch.object(getattr(self,side).info,name,bad):
                with self.assertRaisesRegex(InvalidEvidence,"invalid_delta_connection"):
                    delta.merge(self.src,self.dst)
        self.src.execute.assert_not_called()
        self.dst.execute.assert_not_called()

    def test_server_binding_and_readonly_validation(self):
        valid=(*delta.SOURCE[:2],True,"fixture",True,True,True,True,*IDENTITY)
        self.src.execute.return_value.fetchone.return_value=valid
        self.assertEqual(delta._identity(self.src,delta.SOURCE),IDENTITY)
        for index,value in ((0,"ruiyi"),(1,5432),(2,False),(4,False),(5,False),(6,False),(7,False),(8,"foreign")):
            bad=list(valid)
            bad[index]=value
            self.src.execute.return_value.fetchone.return_value=tuple(bad)
            with self.subTest(index=index),self.assertRaises(InvalidEvidence):
                delta._identity(self.src,delta.SOURCE)
        dst=(*delta.TARGET[:2],True,"ruiyi",False,True,True,True,*IDENTITY)
        self.dst.execute.return_value.fetchone.return_value=dst
        with patch.object(delta,"binding",return_value=CTX) as bound:
            self.assertEqual(delta._identity(self.dst,delta.TARGET),IDENTITY)
            self.dst.execute.return_value.fetchone.return_value=(*dst[:3],"other",*dst[4:])
            with self.assertRaisesRegex(InvalidEvidence,"wrong_delta_role"):
                delta._identity(self.dst,delta.TARGET)
            self.dst.execute.return_value.fetchone.return_value=dst
            bound.return_value=dict(CTX,sid=SID+1)
            with self.assertRaisesRegex(InvalidEvidence,"deployment_changed"):
                delta._identity(self.dst,delta.TARGET)

    def test_existing_technical_times_but_not_other_values_can_differ(self):
        src=entry()
        target=entry(now=NOW-timedelta(hours=1))
        self.assertEqual(delta._classify({K:src},{K:target}),([],[],[K],[K]))
        target.seal["row_count"]=True
        with self.assertRaisesRegex(InvalidEvidence,"seal_conflict"):
            delta._classify({K:src},{K:target})
        target=entry()
        target.meta["received_rows"]=2
        with self.assertRaisesRegex(InvalidEvidence,"batch_conflict"):
            delta._classify({K:src},{K:target})

    def test_extra_seals_capture_existing_unprojected_batches(self):
        left={"new":entry(),"new-empty":entry("empty",False),
              "shared":entry(),"no-index":entry(),"old-bad":entry("quarantine",False)}
        right={"shared":entry(),"no-index":entry(sealed=False),"old-bad":entry("quarantine",False)}
        self.assertEqual(delta._classify(left,right),
                         (["new","new-empty"],["new","no-index"],["shared","no-index","old-bad"],["shared"]))
        for state in ("partial","quarantine"):
            with self.assertRaisesRegex(InvalidEvidence,"incomplete_new"):
                delta._classify({K:entry(state,False)},{})

    def test_physical_scope_guard_rejects_unsealed_and_stale_inventory(self):
        meta=dict(store_id=STORE,sid=SID,state='checked',page_count=1,endpoint_id=53,expected_rows=1,
                  received_rows=1,issue=None,manifest_sha256='1'*64,receipts_sha256='2'*64)
        seal=dict(row_count=1,page_count=1,manifest_sha256='1'*64,receipts_sha256='2'*64,
                  first_received_at=NOW.isoformat(),received_at=NOW.isoformat())
        good=(K,meta,NOW,seal,NOW,1,1,1,1,NOW,NOW,True,True,True)
        self.src.execute.return_value=[good]
        self.assertEqual(delta._bulk(self.src,CTX,source=True)[K].meta,meta)
        for i,val in [(1,dict(meta,sid=SID+1)),(1,dict(meta,endpoint_id=52)),(3,None),(13,False),
                      (3,dict(seal,row_count=3)),(4,NOW-timedelta(seconds=1)),(10,NOW+timedelta(seconds=1)),
                      (7,0),(6,0),(12,False),(11,False)]:
            changed=list(good)
            changed[i]=val
            self.src.execute.return_value=[changed]
            with self.subTest(index=i,value=val),self.assertRaises(InvalidEvidence):
                delta._bulk(self.src,CTX,source=True)

    def test_scope_requires_same_campaign_and_profile_in_registered_evidence(self):
        job=delta.bulk.collector.Job(53,SID,"2026-12-01",profile_id=19,target_type="keyword",campaign_id=37)
        meta=dict(scope=job.scope,scope_id=job.key,collector_version=lx_contract.VERSION,
                  contract_version=lx_contract.V3_VERSION,first_receipt_sha256=K,state="checked")
        key=digest(canonical(["sp53/1",STORE,SID,job.key,K,lx_contract.V3_VERSION]))
        data={key:delta.Entry(meta,NOW,{},NOW)}
        self.src.execute.return_value.fetchall.return_value=[("19","37")]
        with patch.object(delta.bulk,"_verify_registry") as guard:
            delta._scope_checks(self.src,self.dst,CTX,data)
            self.assertEqual(guard.call_count,2)
            for roster in ([],[("20","37")],[("19","38")],[("19","37"),("20","38")]):
                self.src.execute.return_value.fetchall.return_value=roster
                with self.subTest(roster=roster),self.assertRaises(InvalidEvidence):
                    delta._scope_checks(self.src,self.dst,CTX,data)

    def test_empty_proof_is_a_complete_and_independent_envelope(self):
        with tempfile.TemporaryDirectory() as folder:
            src=delta.bulk.source(spool(Path(folder),[[]]),STORE,SID)
            wire=delta.bulk.read_wire(src,1,0,None)
            page=list(delta.bulk._values(wire))
            page[1],page[-1]=lx_contract.strict_loads(page[1]),lx_contract.strict_loads(page[-1])
            b=dict(received_rows=0,expected_rows=0,page_count=1,scope=src.job.scope,scope_id=src.job.key,
                   first_receipt_sha256=src.first_hash,collector_version=lx_contract.VERSION,
                   contract_version=src.version,page_size=src.size,manifest_sha256=src.manifest_hash,
                   receipts_sha256=digest((src.folder/"receipt.json").read_bytes()))
            batch=delta.Entry(b,NOW,None,None)
            self.src.execute.return_value.fetchone.return_value=page
            delta._empty(self.src,CTX,src.batch,batch)
            for i,val in [(8,K),(3,1),(7,b"altered"),(2,K),(10,[{"blocking":False}]),(9,[K])]:
                bad=list(page)
                bad[i]=val
                self.src.execute.return_value.fetchone.return_value=bad
                with self.subTest(index=i),self.assertRaises(InvalidEvidence):
                    delta._empty(self.src,CTX,src.batch,batch)

    def test_copy_uses_clock_override_and_digest_validation(self):
        cols=["batch_id","verified_at","sid"]
        with patch.object(delta.history,"_stream",return_value=b"digest") as stream:
            delta._send(self.src,self.dst,"bulk_batch",cols,K,NOW)
            left,right=stream.call_args_list
            self.assertIn("%s::timestamptz",left.args[1])
            self.assertEqual(left.args[2],(NOW,[K]))
            self.assertIn('"verified_at"',right.args[1])
            self.assertEqual(right.args[2],([K],))
            stream.side_effect=[b"left",b"right"]
            with self.assertRaisesRegex(InvalidEvidence,"payload_conflict"):
                delta._shared(self.src,self.dst,"bulk_page",["page_no"],[K])
        for bad in ("negative_terms_v1","sys_accounts","sys_release","sys_revision","bulk_batch;"):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_delta_relation"):
                delta._binary(bad,cols)

    def test_destination_derived_records_always_use_the_trigger(self):
        with patch.object(delta,"read_engine",return_value="engine"):
            self.dst.execute.return_value.fetchone.return_value=(3,True)
            delta._derive(self.dst,K,3)
            sql=self.dst.execute.call_args.args[0]
            self.assertIn("INSERT INTO v6.negative_terms_v1(batch_id,page_no,profile_id,campaign_id,ad_group_id)",sql)
            self.assertNotIn("folded_terms",sql)
            self.assertNotIn("DISABLE",sql)
            self.dst.execute.return_value.fetchone.return_value=(2,True)
            with self.assertRaisesRegex(InvalidEvidence,"search_readback"):
                delta._derive(self.dst,K,3)

    def test_failure_is_redacted_and_never_counts_the_failed_batch(self):
        prepared=(CTX,IDENTITY,{}, {K:entry()}, {K}, [K], {OTHER:(None,NOW,NOW,7,True)}, {})
        events=[]
        with patch.object(delta,"_prepare",return_value=prepared),patch.object(delta,"_append_product") as live, \
             patch.object(delta,"_append_bulk",side_effect=RuntimeError("sensitive row content")) as new:
            result=delta.merge(self.src,self.dst,progress=events.append,limit=1)
            self.assertFalse(result["done"])
            self.assertEqual(result["copied_intraday_rows"],7)
            self.assertEqual(live.call_count,1)
            new.assert_not_called()
            with self.assertRaisesRegex(InvalidEvidence,"^delta_failed$"):
                delta.merge(self.src,self.dst,progress=events.append)
            self.assertTrue(all(e["completed"]<=1 and K not in str(e) for e in events))
            new.assert_called_once()
        self.assertIn("READ ONLY",self.src.execute.call_args_list[0].args[0])

    def test_secondary_check_keeps_older_receipt_and_flags_future_unmigrated_rows(self):
        source=(NOW.date(),NOW,NOW,11,True)
        current=(NOW.date(),NOW,NOW+timedelta(minutes=1),11,True)
        with patch.object(delta,"_identity",return_value=IDENTITY), \
                patch.object(delta.history,"_schema",return_value=[]), \
                patch.object(delta,"_products") as products,patch.object(delta.history,"_transfer") as check:
            products.side_effect=[{K:source,OTHER:source},{K:current}]
            result=delta.verify_intraday(self.src,self.dst)
            self.assertEqual(result,dict(verified_batches=1,verified_rows=11,missing_batches=1,done=False))
            self.assertEqual(check.call_count,4)
            self.assertTrue(all(not c.args[5] for c in check.call_args_list))
            self.assertEqual(check.call_args_list[0].kwargs["timestamp"],current[2])
            products.side_effect=[{K:source},{K:(*source[:3],10,True)}]
            with self.assertRaisesRegex(InvalidEvidence,"changed_intraday_batch"):
                delta.verify_intraday(self.src,self.dst)

    def test_non_matching_last_page_never_enters_the_target(self):
        def reject(*args):
            yield {}
            raise InvalidEvidence('final_receipt_mismatch')
        with patch.object(delta,"iter_sealed_rows",reject),patch.object(delta.fields,"installed",return_value=False):
            with self.assertRaisesRegex(InvalidEvidence,"final_receipt"):
                delta._append_bulk(self.src,self.dst,CTX,IDENTITY,{},K,entry(),True)
        self.dst.transaction.assert_not_called()
