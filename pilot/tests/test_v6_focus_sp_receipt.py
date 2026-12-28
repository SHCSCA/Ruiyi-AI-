"""Synthetic historical SP receipts. Exercise the real writer and parser, offline."""
from collections import defaultdict
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch

from test_v6_focus_capture import DB
from test_v6_focus_sp import CHILD,OTHER,OLD,COST,contract
from test_v6_mcp_product import DAY,NOW,SCOPE,make,row
import v6_focus as focus
import v6_focus_capture as host
import v6_focus_sp_receipt as ledger
import v6_mcp_product_routes as ads
from v6_metrics import InvalidEvidence,PT,bounds
from v6_store import canonical,digest


SHOP,SID,PROFILE=SCOPE
PARENT=next(parent for parent in focus.PARENTS if CHILD in focus.members(parent))
WRONG=next(parent for parent in focus.PARENTS if parent!=PARENT)
KEY=(OLD,CHILD)
BATCH=digest("pinned focus product day")
RECEIVED=bounds(OLD)[1]
TARGETS={KEY:(PARENT,BATCH,COST)}


class Receipts(DB):
    """Keep the COPY/readback and rollback implementation of the existing fixture."""
    def __init__(self):
        super().__init__()
        self.now=NOW
        self.reads=[]
        self.timely=True
        self.damage_on=None

    def execute(self,sql,args=None):
        if "JOIN lx_source.receipt r" not in sql:
            return super().execute(sql,args)
        if ("unnest(%s::text[],%s::text[])" not in sql or "r.acquired_at<=r.received_at" not in sql
                or "r.received_at<=statement_timestamp()" not in sql):
            raise AssertionError("missing exact day/child keys or receipt clock")
        days,children,shop,origin,name,kind=args
        pairs=list(zip(days,children,strict=True))
        self.reads.append(pairs)
        if (shop,origin,name,kind)!=(SHOP,"lingxing-mcp",ledger.AD_PRODUCT,ledger.KIND):
            raise AssertionError("unexpected receipt selection")
        result=[]
        for rid,(src,tool,stamp,body,sha,meta) in reversed(list(self.ledger.items())):
            pair=meta["day"],meta["child"]
            if (src,tool,meta["kind"])==(origin,name,kind) and pair in pairs:
                if len(self.reads)==self.damage_on:
                    body+=b"corrupt"
                result.append((*pair,rid,stamp,sha,deepcopy(meta),body,self.timely))
        return result


class FocusSPReceipt(TestCase):
    def setUp(self):
        self.db=Receipts()
        self.ctx=dict(store_id=SHOP,sid=SID,stage="preview",scope_id=focus.data_scope(SID),
                      release_kind="focus",release_id=focus.MIN_RELEASE,first=OLD,last=DAY,
                      closed_through=DAY-timedelta(days=1),batches={OLD:BATCH,DAY:digest("today")})
        self.members={KEY:PARENT}
        self.prices={KEY:(BATCH,RECEIVED,COST)}
        self.independent=self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(host,"os",SimpleNamespace(name="posix")))
        self.enterContext(patch.object(ledger,"bound",return_value=SCOPE))
        self.enterContext(patch("v6_context.current",return_value=self.ctx))
        self.enterContext(patch("v6_report_gaps._capacity"))
        self.reserved=self.enterContext(patch("v6_history_worker._reserved",return_value=None))
        self.available=self.enterContext(patch.object(ads,"_selected",return_value={}))
        self.products=self.enterContext(patch.object(ads,"_members",return_value=(self.members,self.prices)))
        self.enterContext(patch.object(ledger.source,"sleep"))
        self.enterContext(patch.object(ledger,"Reader",side_effect=AssertionError("real reader forbidden")))
        self.reader=MagicMock()
        self.reader.__bool__.return_value=False
        self.reader.fetch.side_effect=AssertionError("whole-store fetch forbidden")
        self.reader.schema.return_value=contract()
        self.reader._tool.return_value=make([row(campaign_name="private fixture")])

    def capture(self):
        return ledger.capture(self.db,OLD,CHILD,reader=self.reader)

    def lookup(self):
        return ledger.supplement(self.db,self.ctx,PROFILE,{},self.members,self.prices)

    def test_capture_keeps_one_exact_original_and_never_requeries_a_valid_day(self):
        first=self.capture()
        self.assertTrue(first["created"])
        self.assertEqual((first["rows"],first["product"],first["independent"],first["status"]),(1,"1.23","1.23","matched"))
        self.assertNotIn("private fixture",str(first))
        rid,=first["receipts"]
        raw=self.reader._tool.return_value[0]
        q=ledger.source.parameters(PROFILE,OLD,1,CHILD)
        self.reader._tool.assert_called_once_with("action",dict(toolId=ledger.AD_PRODUCT,params=q))
        self.assertEqual(self.db.ledger[rid][:5],("lingxing-mcp",ledger.AD_PRODUCT,NOW,raw,digest(raw)))
        self.assertEqual(self.db.ledger[rid][5]["request"],q)
        self.assertEqual(len(self.db.reads),4)  # pin, transaction recheck, write verification, post-commit
        again=ledger.capture(self.db,OLD,CHILD)
        self.assertEqual(again,dict(first,created=False))
        pages,head,ids=self.lookup()[KEY]
        self.assertEqual((pages[0][:3],head["spends"],ids),((NOW,q,raw),COST,[rid]))
        self.reader._tool.assert_called_once()
        self.assertFalse(self.db.active)
        self.assertEqual(self.db.writes,[ledger.AD_PRODUCT])
        self.assertFalse(any("product_day_" in sql for sql in self.db.queries))

    def test_manifest_binds_exact_scope_ordinal_request_stamp_and_page_body(self):
        self.capture()
        pages,_,ids=self.lookup()[KEY]
        attrs=ledger._attributes(SCOPE,OLD,PARENT,CHILD,BATCH,pages)
        self.assertEqual(attrs,[self.db.ledger[ids[0]][-1]])
        at,q,body,rows=pages[0]
        expected=digest(canonical([ledger.KIND,focus.SCOPE,*SCOPE,str(OLD),PARENT,CHILD,BATCH,
                                   [[NOW.isoformat(),q,digest(body)]]]))
        self.assertEqual(attrs[0]["manifest"],expected)
        self.assertEqual(ledger._attributes(SCOPE,OLD,PARENT,CHILD,BATCH,
                         [(at.astimezone(PT),q,body,rows)]),attrs)
        for change in ((at+timedelta(microseconds=1),q,body,rows),(at,dict(q,page=2),body,rows),
                       (at,q,body+b" ",rows)):
            self.assertNotEqual(ledger._attributes(SCOPE,OLD,PARENT,CHILD,BATCH,[change])[0]["manifest"],expected)
        for changed in (((SHOP,SID,"99"),OLD,PARENT,CHILD,BATCH),(SCOPE,DAY,PARENT,CHILD,BATCH),
                        (SCOPE,OLD,WRONG,CHILD,BATCH),(SCOPE,OLD,PARENT,OTHER,BATCH),
                        (SCOPE,OLD,PARENT,CHILD,digest("changed"))):
            self.assertNotEqual(ledger._attributes(*changed,pages)[0]["manifest"],expected)

    def test_difference_is_evidence_not_an_overwrite_or_an_automatic_retry(self):
        self.prices[KEY]=(BATCH,RECEIVED,Decimal("1.23000001"))
        first=self.capture()
        self.assertEqual((first["status"],first["product"],first["independent"]),("different","1.23000001","1.23"))
        self.assertEqual(self.capture(),dict(first,created=False))
        self.assertEqual(self.lookup()[KEY][1]["spends"],COST)
        self.reader._tool.assert_called_once()
        self.assertEqual(self.prices[KEY][-1],Decimal("1.23000001"))

    def test_expired_collection_window_keeps_the_original_observation_readable(self):
        first=self.capture()
        self.db.now=NOW+timedelta(days=366)
        with self.assertRaisesRegex(InvalidEvidence,"outside_recovery_window"):
            self.capture()
        pages,_,ids=self.lookup()[KEY]
        self.assertEqual((pages[0][0],ids),(NOW,first["receipts"]))
        self.reader._tool.assert_called_once()

    def test_product_only_replay_preserves_unreported_conversions_and_original_bytes(self):
        doc=json.loads(make([row()])[0])
        doc["data"]["recordsFiltered"]=2
        doc["data"]["data"].append(row(2,impressions=0,clicks=0,spends="0.00",
             sales=None,orders=None,ad_units=None,cpc=0,acos=0,roas=0))
        raw=json.dumps(doc).encode()
        self.reader._tool.return_value=(raw,None)
        result=self.capture()
        self.assertEqual(result["rows"],2)
        self.assertEqual(self.db.ledger[result["receipts"][0]][3],raw)
        accounts,facts,costs={},[],defaultdict(list)
        combined=ads._include_targeted(self.db,self.ctx,PROFILE,accounts,self.members,self.prices,facts,costs)
        self.assertEqual(accounts,{})
        self.assertEqual(combined[OLD]["targeted_children"],1)
        self.assertEqual(ads._spend_checks([OLD],combined,self.prices,costs)[OLD]["status"],"matched")
        self.assertEqual(len(facts),2)
        self.assertTrue(ads._conversion_pending(facts[1][-1]))
        metrics=ads._aggregate([f[-1] for f in facts])
        self.assertEqual(metrics["cost"],COST)
        for name in ("orders","sales","units","acos","roas"):
            self.assertIsNone(metrics[name])

    def test_only_positive_unrepresented_children_in_the_selected_release_are_eligible(self):
        self.capture()
        self.db.reads.clear()
        for entry in (dict(row_count=0),dict(pending=True),dict(partial=True),dict(row_count=999)):
            self.assertEqual(ledger.supplement(self.db,self.ctx,PROFILE,{OLD:entry},self.members,self.prices),{})
        for amount in (None,Decimal(0),Decimal(-1)):
            self.assertEqual(ledger.supplement(self.db,self.ctx,PROFILE,{},self.members,
                             {KEY:(BATCH,RECEIVED,amount)}),{})
        with patch.dict(self.ctx,release_kind="legacy"):
            self.assertEqual(self.lookup(),{})
        self.independent.return_value=False
        self.assertEqual(self.lookup(),{})
        self.independent.return_value=True
        self.assertEqual(self.db.reads,[])
        # Distinct day/child pairs, not a cartesian join of allowed days and ASINs.
        other=next(p for p in focus.PARENTS if OTHER in focus.members(p))
        members={**self.members,(DAY,OTHER):other}
        prices={**self.prices,(DAY,OTHER):(self.ctx["batches"][DAY],NOW,COST)}
        self.assertEqual(set(ledger.supplement(self.db,self.ctx,PROFILE,{},members,prices)),{KEY})
        self.assertEqual(self.db.reads,[[(str(OLD),CHILD),(str(DAY),OTHER)]])

    def test_invalid_membership_role_binding_and_release_are_rejected(self):
        for fields in (dict(stage="verified"),dict(scope_id=digest("unrelated")),dict(store_id="other"),
                       dict(first=OLD+timedelta(days=1)),dict(batches={OLD:digest("new")})):
            with patch.dict(self.ctx,fields),self.assertRaises(InvalidEvidence):
                self.lookup()
        with self.assertRaises(InvalidEvidence):
            ledger.supplement(self.db,self.ctx,"111",{},self.members,self.prices)
        with patch.dict(self.members,{KEY:WRONG}),self.assertRaises(InvalidEvidence):
            self.lookup()
        self.assertEqual(self.db.reads,[])
        self.db.allowed=False
        with self.assertRaisesRegex(InvalidEvidence,"not_focus_host_session"):
            self.capture()
        self.reader.schema.assert_not_called()

    def test_time_lock_policy_capacity_and_full_store_evidence_block_before_requests(self):
        for age in (0,1,2,366):
            with self.assertRaisesRegex(InvalidEvidence,"outside_recovery_window"):
                ledger.capture(self.db,DAY-timedelta(days=age),CHILD,reader=self.reader)
        for bad in (None,CHILD.lower(),PARENT,"B0ZZZZZZZZ"):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_sp_query"):
                ledger.capture(self.db,OLD,bad,reader=self.reader)
        self.db.blocked=True
        with self.assertRaisesRegex(InvalidEvidence,"already_running"):
            self.capture()
        self.db.blocked=False
        self.reserved.return_value="collector_busy"
        with self.assertRaisesRegex(InvalidEvidence,"collector_busy"):
            self.capture()
        self.reserved.return_value=None
        with patch("v6_report_gaps._capacity",side_effect=InvalidEvidence("history_disk_reserve")), \
             self.assertRaisesRegex(InvalidEvidence,"history_disk_reserve"):
            self.capture()
        self.available.return_value={OLD:dict(row_count=0)}
        with self.assertRaisesRegex(InvalidEvidence,"focus_sp_store_receipt_exists"):
            self.capture()
        self.assertFalse(self.db.active)
        self.reader.schema.assert_not_called()
        self.assertFalse(self.db.ledger)

    def test_job_release_drift_is_allowed_only_for_identical_historical_batches(self):
        planned=dict(self.ctx)
        changed=dict(self.ctx,release_id=focus.MIN_RELEASE+1,batches={OLD:digest("different")})
        with patch("v6_context.current",side_effect=[changed,planned]):
            with self.assertRaisesRegex(InvalidEvidence,"focus_sp_control_changed"):
                ledger.capture(self.db,OLD,CHILD,reader=self.reader,release_id=focus.MIN_RELEASE)
        self.reader._tool.assert_not_called()
        later=dict(self.ctx,release_id=focus.MIN_RELEASE+1)
        with patch("v6_context.current",side_effect=[later,planned,later,planned]):
            self.assertTrue(ledger.capture(self.db,OLD,CHILD,reader=self.reader,release_id=focus.MIN_RELEASE)["created"])

    def test_repin_after_request_blocks_changed_product_or_new_full_store_report(self):
        altered={KEY:(BATCH,RECEIVED,Decimal("1.24"))}
        self.products.side_effect=[(self.members,self.prices),(self.members,altered)]
        with self.assertRaisesRegex(InvalidEvidence,"focus_sp_control_changed"):
            self.capture()
        self.products.side_effect=None
        self.available.side_effect=[{},{OLD:dict(row_count=100)}]
        with self.assertRaisesRegex(InvalidEvidence,"focus_sp_store_receipt_exists"):
            self.capture()
        self.assertEqual(self.reader._tool.call_count,2)
        self.assertFalse(self.db.writes)
        self.assertFalse(self.db.active)

    def test_precommit_readback_failure_rolls_back_postcommit_failure_replays(self):
        self.db.damage_on=3
        with self.assertRaises(InvalidEvidence):
            self.capture()
        self.assertEqual(self.db.ledger,{})
        self.db.reads.clear()
        self.db.damage_on=4
        with self.assertRaises(InvalidEvidence):
            self.capture()
        self.assertEqual(len(self.db.ledger),1)
        self.assertFalse(self.db.active)
        self.assertFalse(self.capture()["created"])
        self.assertEqual(self.reader._tool.call_count,2)

    def test_replay_rejects_corrupt_bytes_identity_scope_clock_and_rehashed_attributes(self):
        rid,=self.capture()["receipts"]
        origin,name,stamp,body,sha,attrs=self.db.ledger[rid]
        for value in (False,None,1):
            self.db.timely=value
            with self.assertRaises(InvalidEvidence):
                self.capture()
        self.db.timely=True
        for bad in ((rid,stamp,body+b"x",sha),(digest("wrong id"),stamp,body,sha),
                    (rid,stamp+timedelta(seconds=1),body,sha)):
            key,at,content,checksum=bad
            self.db.ledger={key:(origin,name,at,content,checksum,attrs)}
            with self.assertRaises(InvalidEvidence):
                self.capture()
        for changed in (dict(page=True),dict(pages=2),dict(page=2),dict(parent=WRONG),
                        dict(request=dict(attrs["request"],search_text=OTHER)),dict(added="forged"),
                        dict(batch=digest("changed")),dict(manifest=digest("wrong")),dict(scope="other")):
            meta=dict(attrs,**changed)
            key=digest(canonical([SHOP,origin,name,sha,meta]))
            self.db.ledger={key:(origin,name,stamp,body,sha,meta)}
            with self.assertRaises(InvalidEvidence):
                self.capture()
        self.reader._tool.assert_called_once()
        self.assertFalse(self.db.active)

    def test_rehashed_out_of_scope_response_still_fails_semantic_replay(self):
        raw=make([row(asin=OTHER,sku=CHILD)])[0]
        q=ledger.source.parameters(PROFILE,OLD,1,CHILD)
        meta,=ledger._attributes(SCOPE,OLD,PARENT,CHILD,BATCH,[(NOW,q,raw,[])])
        ledger.receipt(self.db,SHOP,ledger._ORIGIN,ledger.AD_PRODUCT,NOW,raw,meta)
        with self.assertRaisesRegex(InvalidEvidence,"focus_sp_child_mismatch"):
            self.lookup()
        with self.assertRaises(InvalidEvidence):
            self.capture()
        self.reader.schema.assert_not_called()

    def test_multiset_page_order_duplicates_truncation_and_stale_source_pin(self):
        n=ledger.source.sp.LENGTH+1
        self.prices[KEY]=(BATCH,RECEIVED,COST*n)
        self.reader._tool.side_effect=[make([row(i) for i in range(1,n)],n),make([row(n)],n)]
        captured=self.capture()
        pages,head,ids=self.lookup()[KEY]
        self.assertEqual((captured["rows"],ids,head["spends"]),(n,captured["receipts"],COST*n))
        self.assertEqual([q["page"] for _,q,_,_ in pages],[1,2])
        original=self.db.ledger.copy()
        for rid in ids:
            self.db.ledger=original.copy()
            del self.db.ledger[rid]
            with self.assertRaises(InvalidEvidence):
                self.lookup()
        self.db.ledger=original.copy()
        with self.assertRaises(InvalidEvidence):
            ledger._read(self.db,SCOPE,{KEY:(PARENT,digest("replacement"),COST*n)})
        with self.assertRaises(InvalidEvidence):
            ledger._read(self.db,(SHOP,SID+1,PROFILE),TARGETS)
        origin,name,stamp,body,_,meta=original[ids[0]]
        ledger.receipt(self.db,SHOP,origin,name,stamp,body,dict(meta,manifest=digest("duplicate")))
        with self.assertRaises(InvalidEvidence):
            self.capture()
        self.assertEqual(self.reader._tool.call_count,2)
