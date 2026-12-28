"""A contract is not a receipt. A receipt does not prove any other batch."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

import v6_ad_field_census as fields
from v6_interface_coverage import inventory
from v6_metrics import InvalidEvidence
from v6_store import Page, canonical, connect, digest, ingest, install
from test_v6_store import DSN, STORE, SID

NOW=datetime(2026,12,14,1,0,0,tzinfo=timezone.utc)


def as_fields(profile,n=None):
    result=fields.aggregate(profile.endpoint_id,{"test":profile.rows if n is None else n},
                 {"test":(profile.rows,profile.result(),NOW)},details=True)
    return {r['path']:r for r in result['fields']}


class Observation(unittest.TestCase):
    def test_nested_repeats_empty_row_and_absence_are_not_added(self):
        profile=fields.Profile(48)
        profile.add(dict(bidding='{"adjustments":[{"percentage":0},{"percentage":null},{"percentage":90}]}'))
        profile.add(dict(bidding='{"adjustments":[]}'))
        profile.add(dict(bidding='{"adjustments":[{"percentage":null}]}'))
        profile.add(dict(bidding=None))
        seen=as_fields(profile)
        p=seen["bidding.adjustments[].percentage"]
        self.assertEqual([p[k] for k in ('value_rows','empty_rows','null_rows','zero_rows','absent','occurrences','decoded')],
                         [1,0,1,1,2,4,4])
        self.assertEqual(seen["bidding.adjustments"]["empty_rows"],1)
        self.assertEqual(seen["bidding"]["null_rows"],1)
        self.assertEqual(seen["daily_budget"]["status"],"unseen")

    def test_null_false_numeric_zero_and_missing_are_distinct(self):
        p=fields.Profile(3)
        for v in (None,False,0,Decimal("0.000"),"",[],{}):
            p.add({"clicks":v})
        p.add({})
        x=as_fields(p)["clicks"]
        self.assertEqual((x["zero_rows"],x["value_rows"],x["empty_rows"],x["null_rows"],x["absent"]),(2,3,3,1,1))
        self.assertTrue(x["type_review"])
        with self.assertRaisesRegex(InvalidEvidence,"field_inventory_scope_mismatch"):
            as_fields(p,9)

    def test_foreign_batch_cannot_contribute_an_observation(self):
        p=fields.Profile(3)
        p.add(dict(cost="0.00"))
        block={"other":(1,p.result(),NOW)}
        z=fields.aggregate(3,{"mine":1},block)
        self.assertEqual((z["state"],z["reviewed_rows"]),("pending",0))
        self.assertEqual(z["counts"]["unseen"],0)
        self.assertEqual(fields.aggregate(3,{},block)["state"],"no_receipts")
        self.assertEqual(fields.aggregate(3,{"mine":1,"other":1},block)["state"],"partial")

    def test_unregistered_keys_and_values_not_in_workbench(self):
        p=fields.Profile(53)
        p.add({"negative_text":"private fixture", "new_dimension":"hidden value"})
        result=fields.aggregate(53,{"a":1},{"a":(1,p.result(),NOW)},details=True)
        self.assertEqual(result["extra_paths"],1)
        for fragment in ("new_dimension","hidden value","private fixture"):
            self.assertNotIn(fragment,str(result))
            self.assertNotIn(fragment,canonical(p.result()))

    def test_optional_known_null_is_not_drift_but_a_new_null_is(self):
        p=fields.Profile(53)
        p.add({"last_updated_date":None,"serving_status":None})
        seen=as_fields(p)
        self.assertTrue(seen["last_updated_date"]["type_review"])
        self.assertFalse(seen["serving_status"]["type_review"])
        self.assertEqual(seen["serving_status"]["status"],"null")

    def test_malformed_encoded_json_rejected(self):
        with self.assertRaisesRegex(InvalidEvidence,"non_auditable_field"):
            fields.Profile(48).add({"bidding":"{nope}"})

    def test_digest_compatible_with_existing_integer_profiles(self):
        p=fields.Profile(3)
        p.add({"cost":Decimal("0.00"),"clicks":2})
        key=(STORE,SID,3,"ods","batch")
        expected=digest(canonical([*key,fields.REVISION,fields.VERSION,1,p.result()]))
        self.assertEqual(fields._hash(*key,1,p.result()),expected)

    def test_gate_reporting_cannot_promote_missing_or_partial_batches(self):
        from unittest.mock import patch
        from v6_readiness import _advertising
        data=dict(contract_complete=True,contract_verified_count=66,field_inventory_available=True,
                  items=[dict(id=i,status="observed",observed=1,partial=0,invalid=0,extracted=0,
                              catalog_only=False,quarantined=0,field_evidence=dict(state="checked",
                              batches=1,reviewed_batches=1,reviewed_rows=3,counts={"type_review":0},
                              extra_paths=0)) for i in range(1,67)])
        with patch("v6_interface_coverage.inventory",return_value=data),patch.object(fields,"attach"):
            self.assertTrue(all(g["status"]=="pass" for g in _advertising(None,{})))
            data["items"][0]["field_evidence"].update(state="partial",batches=2,extra_paths=1)
            data["items"][1]["status"]="empty"
            data["items"][1]["observed"]=0
            checks=_advertising(None,{})
            self.assertEqual([x["status"] for x in checks],["pass","blocked","blocked","blocked"])
            self.assertEqual(checks[2]["pending_batches"],1)
            self.assertEqual(checks[1]["empty_only_ids"],[2])
            data["field_inventory_available"]=False
            self.assertEqual(_advertising(None,{})[-1]["status"],"pending")

    def test_impossible_totals_fail_closed(self):
        p=fields.Profile(3)
        p.add(dict(clicks=3))
        for k,value in (("zero_rows",2),("null_rows",1),("value_rows",True),("types",["raw"])):
            stats=p.result()
            stats["clicks"][k]=value
            with self.assertRaises(InvalidEvidence):
                fields.aggregate(3,{"a":1},{"a":(1,stats,NOW)})


@unittest.skipUnless(DSN,"isolated PG required")
class CensusPG(unittest.TestCase):
    def setUp(self):
        self.db=db=connect(DSN)
        self.addCleanup(db.close)
        self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
        self.enterContext(db.transaction(force_rollback=True))
        install(db,STORE,SID)
        fields.install(db)
        self.contract=fields.contract.endpoint_contract(48,fields.VERSION)
        row=dict(campaign_id=8,profile_id=20,state="enabled",daily_budget="40.00",
                 bidding='{"adjustments":[{"predicate":"top","percentage":0}]}')
        body=canonical(dict(code=0,total=1,data=[row])).encode()
        when=db.execute("SELECT clock_timestamp()").fetchone()[0]-timedelta(hours=1)
        self.page=Page.parse(dict(sha256=digest(body),observed=when,endpoint=self.contract["path"],
                         records=1,total=1,request=dict(sid=SID)),body)
        self.receipt=ingest(db,STORE,SID,[self.page],version=fields.VERSION)
        self.assertEqual(self.receipt["state"],"captured")
        self.ctx=dict(store_id=STORE,sid=SID,published=db.execute("SELECT clock_timestamp()").fetchone()[0],release_id=123)

    def read(self,ctx):
        result=inventory(self.db,ctx,48)
        fields.attach(self.db,ctx,result,48)
        return result["items"][0]["field_evidence"]

    def test_identical_ingest_and_no_future_evidence(self):
        x=self.read(self.ctx)
        self.assertEqual((x["state"],x["reviewed_rows"]),("checked",1))
        p=next(y for y in x["fields"] if y["path"]=="bidding.adjustments[].percentage")
        self.assertEqual((p["decoded"],p["zero_rows"]),(1,1))
        self.assertEqual(self.read(dict(self.ctx,published=self.page.observed-timedelta(seconds=1)))["state"],"no_receipts")
        self.assertTrue(ingest(self.db,STORE,SID,[self.page],version=fields.VERSION)["replayed"])
        self.assertEqual(self.read(self.ctx),x)

    def test_missing_nested_projection_is_not_a_successful_replay(self):
        self.db.execute("UPDATE v6.ods_record SET nested_json='{}'::jsonb WHERE batch_id=%s",
                        (self.receipt["batch"],))
        with self.assertRaisesRegex(InvalidEvidence,"row_readback_mismatch"):
            ingest(self.db,STORE,SID,[self.page],version=fields.VERSION)

    def test_digest_rejects_replaced_profile(self):
        self.db.execute("UPDATE v6.ad_field_census SET stats='{}'::jsonb WHERE batch_id=%s",
                        (self.receipt["batch"],))
        with self.assertRaisesRegex(InvalidEvidence,"ad_field_digest_mismatch"):
            self.read(self.ctx)
