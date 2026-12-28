"""Supplemental source fields never become synthetic timeline events."""
from copy import deepcopy
from dataclasses import replace
from datetime import date,datetime,timedelta,timezone
import json
import unittest
from unittest.mock import MagicMock

from test_v6_ad_facts import DAY, DSN, LARGE, SID, STORE, entry, operation, page
from v6_ad_facts import LOG, _events
from v6_ad_routes import Batch, Scope
from v6_event_context import MAX_FIELDS, MAX_VALUE, _supplement, annotate
from v6_metrics import InvalidEvidence
from v6_store import connect, ingest, install


BID = "a"*64
DAY_PT = date.fromisoformat(DAY)
RECEIVED = datetime(2026,12,13,10,tzinfo=timezone.utc)
CTX = dict(store_id=STORE, sid=SID, published=RECEIVED, first=DAY_PT, last=DAY_PT, release_id=4)
Q = Scope(DAY_PT,DAY_PT,str(LARGE),"88","91",STORE,4)
REF = Batch(DAY_PT,LOG,"campaigns","captured",BID,"b"*64,RECEIVED)


def fixture():
    return dict(operation(),operate_before=[entry("BUDGET_AMOUNT","10"),entry("STATUS","PAUSED"),
                                            entry("BUDGET_AMOUNT","11")],
                operate_after=[entry("BUDGET_AMOUNT","10"),entry("STATUS","ENABLED"),
                               entry("PLACEMENT_TOP","0")])


def projected(raw,bid=BID,n=1):
    return [dict(e,day=day,level="campaign",batch_id=bid,function_name=raw["function_name"],
                 occurred_at=datetime.fromisoformat(e["occurred_at"]))
            for day,e in _events(raw,{},bid,1,n)]


def selected(raw,n=1):
    return BID,1,n,raw["change_type"],raw["function_name"],raw["operate_time"],RECEIVED,False,raw["operate_before"],raw["operate_after"]


class SourceFields(unittest.TestCase):
    def test_only_old_occurrences_not_consumed_even_when_one_pair_is_unchanged(self):
        raw=fixture()
        items=projected(raw)
        prior=deepcopy(items)
        db=MagicMock()
        db.execute.return_value=[selected(raw)]
        annotate(db,CTX,Q,[REF],items)
        self.assertEqual(len(items),2)
        for row,original in zip(items,prior):
            detail=row.pop("source_context")
            self.assertEqual(row,original)
            self.assertEqual((detail["before_only_total"],detail["initial_fields_total"]),(1,0))
            self.assertEqual(detail["before_only"],[dict(source_index=3,occurrence=2,
                code="BUDGET_AMOUNT",code_truncated=False,value="11",value_truncated=False)])
            self.assertFalse(detail["truncated"])
        db.execute.assert_called_once()
        sql,args=db.execute.call_args.args
        self.assertEqual(len(json.loads(args[0])),1)
        self.assertEqual(args[1:5],(STORE,SID,LOG,RECEIVED))
        self.assertEqual(args[6:8],(str(LARGE),"88"))
        for clause in ("b.scope_id=r.scope","o.row_no=r.row_no","b.verified_at<=%s",
                       "p.observed_at<=b.received_at","a->>'ad_group_id'=%s","a->>'object_id'=obj"):
            self.assertIn(clause,sql)
        # A filtered page may contain the second projected field only.
        annotate(db,CTX,Q,[REF],items[1:])
        self.assertEqual(items[1]["source_context"]["before_only_total"],1)

    def test_only_pre_values_and_creation_never_change_the_action(self):
        pre=dict(fixture(),operate_after=[])
        created=dict(pre,change_type="create",operate_after=[
            entry("STATUS","ENABLED"),entry("BID_AMOUNT",None),entry("BID_AMOUNT","0")])
        db=MagicMock()
        db.execute.return_value=[selected(created,2),selected(pre)]
        rows=projected(pre)+projected(created,n=2)
        annotate(db,CTX,Q,[REF],rows)
        self.assertEqual([r["context_note"] for r in rows],["before_only","create"])
        self.assertEqual([r["field_changed"] for r in rows],[None,None])
        self.assertEqual(rows[0]["source_context"]["before_only_total"],3)
        initial=rows[1]["source_context"]
        self.assertEqual((initial["before_only_total"],initial["initial_fields_total"]),(0,3))
        self.assertEqual([(v["occurrence"],v["value"]) for v in initial["initial_fields"]],
                         [(1,"ENABLED"),(1,None),(2,"0")])

    def test_zero_extra_fields_and_non_updates_stay_unmodified(self):
        db=MagicMock()
        annotate(db,CTX,Q,[],[])
        rows=[dict(context_note="archive")]
        annotate(db,CTX,Q,[REF],rows)
        db.execute.assert_not_called()
        raw=operation()
        items=projected(raw)
        db.execute.return_value=[selected(raw)]
        annotate(db,CTX,Q,[REF],items)
        self.assertNotIn("source_context",items[0])

    def test_shape_page_and_authorization_conflicts_fail_before_emitting_any_row(self):
        raw=fixture()
        db=MagicMock()
        for q in (replace(Q,release_id=1),replace(Q,store_id="not-here")):
            with self.assertRaises(InvalidEvidence):
                annotate(db,CTX,q,[REF],projected(raw))
        for bad in ("0:1:1","1:-1:5","1:01:1","10000000000:1:4","1:1:1:1"):
            with self.assertRaises(InvalidEvidence):
                annotate(db,CTX,Q,[REF],[dict(projected(raw)[0],event_id=BID+":"+bad)])
        db.execute.assert_not_called()
        rows=projected(raw)+projected(raw,n=2)
        for answer in ([selected(raw)], [selected(raw)]*2,
                       [selected(raw),selected(dict(raw,operate_time=DAY+" 00:23:38"),2)],
                       [selected(raw),selected(dict(raw,operate_before=[]),2)]):
            db.execute.return_value=answer
            with self.assertRaises(InvalidEvidence):
                annotate(db,CTX,Q,[REF],rows)
            self.assertFalse(any("source_context" in r for r in rows))

    def test_bounded_fields_and_oversized_receipt(self):
        details=_supplement("create",[],[entry("X","a"*(MAX_VALUE+1))]*(MAX_FIELDS+5))
        self.assertEqual(len(details["initial_fields"]),MAX_FIELDS)
        self.assertEqual(details["initial_fields_total"],MAX_FIELDS+5)
        self.assertTrue(details["truncated"])
        self.assertTrue(details["initial_fields"][0]["value_truncated"])
        self.assertEqual(len(details["initial_fields"][0]["value"]),MAX_VALUE)
        hidden=_supplement("create",[],[entry("password","test-value")])
        self.assertNotIn("test-value",json.dumps(hidden))
        db=MagicMock()
        raw=fixture()
        rows=projected(raw)
        db.execute.return_value=[(*selected(raw)[:7],True,None,None)]
        annotate(db,CTX,Q,[REF],rows)
        detail=rows[0]["source_context"]
        self.assertTrue(detail["oversized"] and detail["truncated"])
        self.assertIsNone(detail["before_only_total"])
        self.assertEqual(detail["before_only"],[])


@unittest.skipUnless(DSN,"requires isolated PG")
class StoredFields(unittest.TestCase):
    def test_ods_scope_group_and_release_cutoff(self):
        with connect(DSN) as db,db.transaction(force_rollback=True):
            self.assertTrue(db.info.dbname.startswith("test_") or db.info.dbname.endswith("_test"))
            install(db,STORE,SID)
            raw=fixture()
            source=page(LOG,[raw],log_source="all")
            receipt=ingest(db,STORE,SID,[source])
            self.assertEqual(receipt["state"],"captured")
            bid=receipt["batch"]
            ref=replace(REF,batch_id=bid,scope_id=receipt["scope"],received_at=source.observed)
            ctx=dict(CTX,published=db.execute("SELECT clock_timestamp()").fetchone()[0])
            items=projected(raw,bid)
            annotate(db,ctx,Q,[ref],items)
            self.assertEqual(items[0]["source_context"]["before_only"][0]["value"],"11")
            for opts in (dict(profile_id="1"),dict(campaign_id="2"),dict(ad_type="SD")):
                with self.subTest(**opts), self.assertRaises(InvalidEvidence):
                    annotate(db,ctx,replace(Q,**opts),[ref],projected(raw,bid))
            for bad_ctx in (dict(ctx,sid=SID+1),dict(ctx,published=source.observed-timedelta(seconds=1))):
                with self.assertRaises(InvalidEvidence):
                    annotate(db,bad_ctx,Q,[ref],projected(raw,bid))
            with self.assertRaises(InvalidEvidence):
                annotate(db,ctx,Q,[replace(ref,scope_id="e"*64)],projected(raw,bid))
            # A real group row must not be interpreted as a shared campaign.
            db.execute("UPDATE v6.ods_record SET raw_payload=jsonb_set(raw_payload,'{ad_group_id}','92') "
                       "WHERE batch_id=%s",(bid,))
            with self.assertRaises(InvalidEvidence):
                annotate(db,ctx,Q,[ref],projected(raw,bid))
