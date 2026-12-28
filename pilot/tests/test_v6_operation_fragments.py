"""Synthetic SP source replay. The production selector, page parser and occurrence pairing run locally."""
from dataclasses import astuple, replace
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v6_ad_routes import Candidate
from v6_data_routes import public
from v6_store import canonical, digest, scope_of
import v6_operation_fragments as fragments
from v6_metrics import InvalidEvidence


FIRST, LAST = date(2026,12,6), date(2026,12,7)
DAY=timedelta(days=1)
AT = datetime(2026,12,8,12,tzinfo=timezone.utc)
STORE, SID, PROFILE = "GOTONOVO-US", 4578, "90000999999999999"
SCOPE = (STORE,SID,PROFILE)
CTX = dict(store_id=STORE,sid=SID,stage="preview",first=FIRST,last=LAST,
           scope_id=fragments.product_scope(SID),release_id=549,published=AT)
TOP, REST, PRODUCT = "PLACEMENT_TOP", "PLACEMENT_REST_OF_SEARCH", "PLACEMENT_PRODUCT_PAGE"


def entry(code,value):
    return dict(code=code,value=value)


def operation(before,after=(),day=FIRST,**extra):
    return {**dict(campaign_id="910000000000011",profile_id=PROFILE,operate_time=str(day)+" 03:00:15",
                   sponsored_type="sp",operate_type="campaigns",change_type="update",operate_before=list(before),
                   operate_after=list(after),user_name="private_person",function_name="TimingTactics",
                   object_id="9999999",object_name="private_object"),**extra}


class FakeDB:
    def __init__(self):
        self.info=SimpleNamespace(dbname="ruiyi")
        self.entries=[]
        self.calls=[]
        self.stored={}
        self.meta={}
        self.valid={}
        self.readonly=True

    def add(self,rows,*,variant="campaigns",at=AT,first=FIRST,last=LAST,source="response"):
        request=dict(sid=SID,start_date=str(first),end_date=str(last),sponsored_type="sp",
                     operate_type=variant,log_source="all",profile_id=PROFILE,offset=0)
        scope=scope_of(fragments.LOG,request)
        bid=digest(variant+at.isoformat()+str(first))
        n=len(rows)
        kind="captured" if n else "empty"
        b=Candidate(bid,fragments.LOG,digest(canonical(scope)),scope,SID,"USD","ad/1",at,source,kind,True,n,n,1,False)
        self.entries.append((b,first,last))
        self.meta[bid]=(bid,1,request,n,n,at)
        body=canonical(rows if source=="extracted" else dict(code=0,total=n,data=rows)).encode()
        archive=gzip.compress(body)
        self.stored[bid]=[first,last,1,scope,source,1,request,digest(canonical(request)),at,n,n,
                          digest(body),archive,hashlib.sha256(archive).digest()]
        self.valid[bid]=True
        return bid

    def execute(self,sql,args=()):
        self.calls.append((sql,args))
        if sql==fragments._READ_ONLY:
            return SimpleNamespace(fetchone=lambda:(self.readonly,))
        if "FROM lx_source.binding" in sql:
            return SimpleNamespace(fetchall=lambda:[SCOPE])
        if sql==fragments._PAGES:
            assert args[:3]==(STORE,SID,fragments.LOG) and args[-1]==AT
            return SimpleNamespace(fetchall=lambda:[self.stored[args[3]]])
        if "SELECT batch_id,endpoint,scope_id" in sql:
            assert args[:3]==(STORE,SID,[fragments.LOG]) and args[-2:]==(AT,AT)
            return [(*astuple(b),start,end) for b,start,end in self.entries]
        if "FROM v6.ods_response WHERE batch_id=ANY" in sql:
            return [self.meta[bid] for bid in args[0]]
        if "FROM v6.dwd_ad_operation_timeline" in sql:
            assert "d.raw_payload=r.raw_payload" in sql
            assert args[1:4]==(SID,PROFILE,STORE)
            return [(x["bid"],self.meta[x["bid"]][3],True) for x in json.loads(args[0])]
        if "FROM expected FULL JOIN actual" in sql:
            assert "nested_json IS DISTINCT FROM" in sql
            bid=args[2]
            return SimpleNamespace(fetchone=lambda:(self.stored[bid][9],int(not self.valid[bid])))
        raise AssertionError("unexpected query")


class OperationFragments(unittest.TestCase):
    def setUp(self):
        self.db=FakeDB()

    def read(self,**args):
        return public(fragments.audit(self.db,CTX,SCOPE,**args))

    def test_single_source_row_multiple_unpaired_fields_never_invent_after_value(self):
        b=self.db.add([operation([entry(REST,"0.00"),entry(TOP,"35%"),entry(PRODUCT,"15"),entry("BUDGET_AMOUNT","8")],
                                 [entry("BUDGET_AMOUNT","1")])])
        self.db.add([],variant="keywords")
        result=self.read()
        self.assertEqual(result["source_states"],dict(captured=2,empty=2,missing=10))
        self.assertEqual((result["expected_slots"],result["checked_batches"],result["selected_rows"]),(14,2,1))
        self.assertEqual(result["by_field"],{REST:1,TOP:1,PRODUCT:1})
        self.assertEqual((result["operations"],result["fragments"]),(1,3))
        self.assertEqual({r["before_value"] for r in result["items"]},{"0.00","35%","15"})
        self.assertEqual(len({r["fragment_key"] for r in result["items"]}),3)
        for item in result["items"]:
            self.assertEqual((item["status"],item["source"],item["after_value"]),("before_only","response",None))
            self.assertEqual((item["day"],item["ad_group_id"]),(str(FIRST),None))
            self.assertEqual(item["campaign_id"],"910000000000011")
        self.assertEqual(self.read(),result)
        for value in (b,PROFILE,"private_person","private_object","ad_id","operator_name","TimingTactics",
                      "PLACEMENT_ADJUST","adjustment","raw_payload","request","object_id"):
            self.assertNotIn(value,json.dumps(result))
        for sql,_ in self.db.calls:
            self.assertRegex(sql.strip().upper(),r"^(WITH|SELECT)\b")
            self.assertNotRegex(sql.lower(),r"\b(insert|update|alter|copy|drop|delete|grant|truncate)\b")

    def test_fifo_all_codes_null_after_and_unchanged_are_not_missing(self):
        self.db.add([
            operation([entry(TOP,"1"),entry(TOP,"2"),entry(TOP,"3"),entry(PRODUCT,"1.00")],
                      [entry(PRODUCT,"1"),entry(TOP,"1"),entry(TOP,None)]),
            operation([entry(TOP,"5")],change_type="create"),
            operation([entry(TOP,"6")],change_type="delete"),
            operation([entry(TOP,"7")],[entry(TOP,"7")]),
            operation([entry(TOP,"private_person"),entry(TOP,None),entry(TOP," null "),entry("OTHER","secret")]),
        ])
        result=self.read()
        self.assertEqual(result["fragments"],1)
        self.assertEqual(result["items"][0]["before_value"],"3")
        self.assertEqual((result["other_unpaired_fields"],result["non_numeric_placements"]),(1,1))
        self.assertNotIn("secret",json.dumps(result))

    def test_pinned_per_day_uses_newest_without_repeating_overlapping_batch(self):
        self.db.add([operation([entry(TOP,"6")]),operation([entry(TOP,"7")],day=LAST)],at=AT-timedelta(hours=1))
        self.db.add([operation([entry(TOP,"10")],day=LAST)],first=LAST,source="extracted")
        self.db.add([operation([entry(TOP,"999")],day=LAST)],first=LAST,at=AT+timedelta(minutes=1))
        result=self.read()
        self.assertEqual(result["selected_rows"],2)
        self.assertEqual([(i["day"],i["before_value"],i["source"]) for i in result["items"]],
                         [(str(LAST),"10","extracted"),(str(FIRST),"6","response")])
        self.assertEqual(sum(sql==fragments._PAGES for sql,_ in self.db.calls),2)
        self.assertEqual(self.read(first=FIRST,last=FIRST)["items"],result["items"][1:])

    def test_same_batch_both_days_is_verified_once_and_disagreement_fails(self):
        self.db.add([operation([entry(TOP,"5")]),operation([entry(TOP,"6")],day=LAST)])
        data=self.read()
        self.assertEqual((data["checked_batches"],data["selected_rows"],data["fragments"]),(1,2,2))
        self.assertEqual(sum(s==fragments._PAGES for s,_ in self.db.calls),1)
        self.assertEqual([(x["day"],x["before_value"]) for x in data["items"]],
                         [(str(LAST),"6"),(str(FIRST),"5")])
        selected=fragments.select_batches(self.db,CTX,FIRST,LAST,PROFILE,[fragments.LOG])
        slot=(LAST,fragments.LOG,"campaigns")
        selected[slot]=replace(selected[slot],first_received_at=AT-DAY)
        with patch.object(fragments,"select_batches",return_value=selected),self.assertRaises(InvalidEvidence):
            self.read()

    def test_conflict_not_replaced_by_older_batch_and_intraday_only_not_promoted(self):
        self.db.add([operation([entry(TOP,"3")])],at=AT-timedelta(hours=1))
        self.db.add([operation([entry(TOP,"4")])])
        self.db.entries[-1]=(replace(self.db.entries[-1][0],blocking=True),FIRST,LAST)
        self.db.add([operation([entry(TOP,"7")],day=LAST,operate_type="adGroups",ad_group_id="71")],
                    variant="adGroups",first=LAST,at=AT-timedelta(hours=21))
        result=self.read()
        self.assertEqual(result["fragments"],0)
        self.assertEqual(result["source_states"]["conflict"],2)
        self.assertEqual(result["source_states"]["intraday_only"],1)
        self.assertFalse(any(sql==fragments._PAGES for sql,_ in self.db.calls))

    def test_broken_page_row_hash_or_hidden_outside_day_blocks_the_whole_read(self):
        for pos,bad in [(7,"bad-request"),(13,b"mismatch"),(11,"bad-sha"),(4,"extracted"),(10,100)]:
            self.db=FakeDB()
            bid=self.db.add([operation([entry(TOP,"7")])])
            self.db.stored[bid][pos]=bad
            with self.assertRaisesRegex(InvalidEvidence,"^operation_fragment_audit_unavailable$"):
                self.read()
        self.db=FakeDB()
        bid=self.db.add([operation([entry(TOP,"7")])])
        self.db.valid[bid]=False
        with self.assertRaises(InvalidEvidence):
            self.read()
        self.db=FakeDB()
        self.db.add([operation([entry(TOP,"7")]),operation([entry(TOP,"9")],day=LAST,profile_id="foreign")])
        with self.assertRaises(InvalidEvidence):
            self.read(first=FIRST,last=FIRST)

    def test_untrusted_binding_days_and_writable_transactions_fail_closed(self):
        for kwargs in [dict(ctx={**CTX,"stage":"verified"}),dict(scope=(STORE,SID,"999")),
                       dict(first=FIRST-DAY),dict(last=LAST+DAY)]:
            with self.assertRaisesRegex(InvalidEvidence,"^operation_fragment_audit_unavailable$"):
                fragments.audit(self.db,**{"ctx":CTX,"scope":SCOPE,**kwargs})
        self.db.readonly=False
        with self.assertRaises(InvalidEvidence):
            self.read()
