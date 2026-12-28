"""No synthetic placement adjustments. Count one original per scoped log row."""
from dataclasses import replace
from unittest import TestCase, skipUnless
from unittest.mock import patch
from fastapi import HTTPException

import v6_ad_routes as routes
import v6_ad_facts as facts
from v6_event_context import _supplement,MAX_FIELDS
from v6_store import connect,ingest,install
from v6_metrics import InvalidEvidence
from test_v6_event_context import CTX, Q, REF, DSN, STORE, SID, page, entry, operation


class OldOnly(TestCase):
    def test_filter_before_display_cap_and_match_same_code_occurrences(self):
        other=[entry("BUDGET_AMOUNT",str(i)) for i in range(MAX_FIELDS+4)]
        fields=other+[entry("PLACEMENT_TOP","0"),entry("PLACEMENT_TOP","10.50%"),
                      entry("PLACEMENT_PRODUCT_PAGE","0"),entry("PLACEMENT_UNKNOWN","99")]
        data=_supplement("update",fields,[entry("PLACEMENT_TOP",None)],placement_only=True)
        self.assertEqual([(r["source_index"],r["occurrence"],r["value"]) for r in data["before_only"]],
                         [(MAX_FIELDS+6,2,"10.50%"),(MAX_FIELDS+7,1,"0")])
        self.assertFalse(data["truncated"])
        self.assertIsNone(_supplement("create",[],fields,placement_only=True))
        self.assertIsNone(_supplement("update",fields,fields,placement_only=True))

    def test_separate_filter_rejects_other_channels_and_event_options(self):
        for scope,options in [(replace(Q,ad_type="SB"),{}),(replace(Q,ad_type="SD"),{}),
                  (Q,dict(include_configuration=True)),(Q,dict(action_type="PLACEMENT_ADJUST")),
                  (Q,dict(object_type="CAMPAIGN"))]:
            with self.assertRaises(HTTPException) as e:
                routes._read(None,CTX,"timeline",scope,placement_before=True,**options)
            self.assertEqual(e.exception.status_code,422)

    def test_only_a_verified_source_context_can_be_displayed(self):
        item=dict(level="campaign",field_changed="BUDGET_AMOUNT",before_value="11",after_value="9")
        for evidence in (None,dict(oversized=False,before_only=[])):
            with patch.object(routes,"_paged",return_value={"items":[dict(item,source_context=evidence)]}), \
                 patch("v6_event_context.annotate"),self.assertRaises(InvalidEvidence):
                routes._placement_before(None,CTX,Q,[REF],1,25,True)


@skipUnless(DSN,"isolated PG")
class PlacementPostgres(TestCase):
    def test_mixed_updates_scope_paging_and_immutability(self):
        a=entry("PLACEMENT_TOP","0")
        b=entry("PLACEMENT_TOP","12.25%")
        c=entry("PLACEMENT_PRODUCT_PAGE","5")
        mixed=dict(operation(),operate_before=[entry("BUDGET_AMOUNT","23"),entry("STATUS","ENABLED"),a,b,c],
                   operate_after=[entry("BUDGET_AMOUNT","10"),entry("STATUS","PAUSED"),a])
        old=dict(operation(),function_name="WebPage",operate_before=[c],operate_after=[])
        paired=dict(operation(),function_name="other",operate_before=[c],operate_after=[entry(c["code"],"7")])
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            install(db,STORE,SID)
            source=page(facts.LOG,[mixed,old,paired],log_source="all")
            saved=ingest(db,STORE,SID,[source])
            self.assertEqual(saved["state"],"captured")
            bid=saved["batch"]
            self.assertEqual(facts.project(db,bid)["projected_rows"],4)
            ref=replace(REF,batch_id=bid,scope_id=saved["scope"],received_at=source.observed,source="response")
            ctx=dict(CTX,stage="preview",published=db.execute("select clock_timestamp()").fetchone()[0])
            def read(q=Q,only=True,include=True,n=1,size=1):
                with patch.object(routes,"select_batches",return_value={(ref.day,ref.endpoint,ref.variant):ref}):
                    return routes._read(db,ctx,"timeline",q,n,size,placement_before=only,
                                   include_campaign=include,action_type=None,object_type=None)
            normal=read(only=False,size=25)
            self.assertEqual(normal["total"],4)
            self.assertEqual(sum(r["action_type"]=="PLACEMENT_ADJUST" for r in normal["items"]),1)
            first=read()
            self.assertEqual((first["total"],first["record_kind"],first["has_more"]),(2,"placement_before",True))
            self.assertNotIn("before_value",first["items"][0])
            self.assertNotIn("after_value",first["items"][0])
            self.assertEqual(first["items"][0]["source_kind"],"response")
            second=read(replace(Q,evidence_id=first["evidence_id"]),n=2)
            self.assertNotEqual(first["items"][0]["event_id"],second["items"][0]["event_id"])
            fields=[v for part in (first,second) for v in part["items"][0]["source_context"]["before_only"]]
            self.assertCountEqual([v["value"] for v in fields],["12.25%","5","5"])
            self.assertEqual(read(include=False)["total"],0)
            self.assertEqual(read(replace(Q,campaign_id="900"))["total"],0)
            self.assertEqual(read(only=False,size=25),normal)
            with self.assertRaises(HTTPException) as e:
                read(replace(Q,evidence_id=first["evidence_id"]),only=False)
            self.assertEqual(e.exception.status_code,409)
