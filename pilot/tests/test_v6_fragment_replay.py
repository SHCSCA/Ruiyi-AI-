"""Offline source-to-timeline replay with synthetic PG rows and real page enrichment."""
from datetime import datetime,timedelta
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_v6_operation_fragments as originals
import v6_fragment_replay as replay
from v6_ad_facts import _events
from v6_data_routes import public
from v6_metrics import InvalidEvidence

FIRST,LAST,CTX,SCOPE=originals.FIRST,originals.LAST,originals.CTX,originals.SCOPE
CID="910000000000011"
entry,operation=originals.entry,originals.operation
TOP,REST=originals.TOP,originals.REST


class Rows(list):
    def __init__(self,total,items):
        names=["n","present",*(list(items[0]) if items else [])]
        self.description=[SimpleNamespace(name=k) for k in names]
        super().__init__([(total,True,*row.values()) for row in items] or [(total,None)])


class Database(originals.FakeDB):
    def __init__(self):
        super().__init__()
        self.positions=[]
        self.timeline=[]
        self.context={}
        self.queries=[]
        self.limit=False

    def capture(self,rows,variant="campaigns"):
        bid=self.add(rows,variant=variant)
        for i,row in enumerate(rows,1):
            records=list(_events(row,{},bid,1,i))
            day,event=records[0]
            group=row.get("ad_group_id") or None
            self.positions.append((day,bid,1,i,row["campaign_id"],group,event["object_type"],
                                   row["object_id"] if variant=="adGroups" else None))
            self.context[bid,1,i]=row
            for _,e in records:
                self.timeline.append(dict(e,day=day,batch_id=bid,
                    occurred_at=datetime.fromisoformat(e["occurred_at"]),
                    level="campaign" if variant=="campaigns" else "group",
                    function_name=row["function_name"],prior_fields=None,later_fields=None))

    def execute(self,sql,args=()):
        if sql==replay._POSITIONS:
            assert args[1:4]==SCOPE and args[4:6]==(FIRST,LAST)
            assert "d.scope_id=p.scope" in sql and "d.event_date_pst=p.day" in sql
            return self.positions
        if sql==replay.context._QUERY:
            projected=[]
            for source in json.loads(args[0]):
                key=source["batch"],source["page_no"],source["row_no"]
                row=self.context[key]
                projected.append((*key,row["change_type"],row["function_name"],row["operate_time"],
                                  originals.AT,self.limit,row["operate_before"],row["operate_after"]))
            return projected
        if "FROM result ORDER BY" in sql:
            assert "ORDER BY occurred_at DESC,event_id" in sql
            size,offset=args[-2:]
            self.queries.append((size,offset))
            return Rows(len(self.timeline),self.timeline[offset:offset+size])
        return super().execute(sql,args)


def directory(group):
    def lookup(db,level,q):
        assert (level,q.store_id,q.release_id,q.campaign_id,q.profile_id,q.ad_type)==(
            "groups",SCOPE[0],CTX["release_id"],CID,SCOPE[2],"SP")
        assert (q.start_date,q.end_date,q.page,q.page_size)==(FIRST,LAST,1,1)
        ids=dict(campaign_id=CID,profile_id=SCOPE[2],ad_type="SP")
        meta=dict(store_id=SCOPE[0],stage=CTX["stage"],release_id=CTX["release_id"],
                  level=level,start_date=str(FIRST),end_date=str(LAST),**ids)
        return dict(meta=meta,total=int(group is not None),items=[dict(**ids,ad_group_id=group)] if group else [])
    return lookup


class Replay(unittest.TestCase):
    def setUp(self):
        self.db=Database()
        self.lookup=self.enterContext(patch.object(replay.campaigns,"directory",side_effect=directory("72")))

    def run_read(self):
        return public(replay.replay(self.db,CTX,SCOPE,FIRST,LAST))

    def test_multi_field_repeats_across_pages_preserve_original_identity(self):
        self.db.capture([operation([entry(TOP,"25%"),entry(REST,"0"),entry("STATUS","PAUSED")],
                                   [entry("STATUS","ENABLED"),entry("BID_AMOUNT","1")])])
        with patch.object(replay,"_PAGE_SIZE",1):
            result=self.run_read()
        self.assertEqual(self.db.queries,[(1,0),(1,1)])
        self.assertEqual((result["fragments"],result["visible"],result["operations"]),(2,2,1))
        self.assertEqual((result["repeated_fragments"],result["extra_appearances"]),(2,2))
        self.assertEqual(result["operations_fully_visible"],1)
        self.assertEqual(result["without_source_group"],2)
        for row in result["items"]:
            self.assertEqual((row["status"],row["route"]),("visible","campaign_via_directory"))
            self.assertEqual((row["source_ad_group_id"],row["via_ad_group_id"]),(None,"72"))
            self.assertEqual((row["projected_fields"],row["appearances"]),(2,2))
        self.lookup.assert_called_once()
        for value in (SCOPE[2],SCOPE[0],"private_person","private_object","25%","STATUS",
                      "TimingTactics",self.db.positions[0][1],"before_value","raw_payload"):
            self.assertNotIn(value,json.dumps(result))

    def test_same_activity_checked_dwd_group_is_a_viewer_not_the_campaign_owner(self):
        self.db.capture([operation([entry(TOP,"7")])])
        self.db.capture([operation([entry(REST,"22")],operate_type="keywords",ad_group_id="91",day=LAST)],
                        variant="keywords")
        result=self.run_read()
        self.lookup.assert_not_called()
        self.assertEqual((result["timelines"],result["visible"],result["operations"]),(1,2,2))
        for item in result["items"]:
            self.assertEqual(item["via_ad_group_id"],"91")
            if item["day"]==str(FIRST):
                self.assertIsNone(item["source_ad_group_id"])
                self.assertEqual(item["route"],"campaign_via_log_group")
            else:
                self.assertEqual(item["source_ad_group_id"],"91")
                self.assertEqual(item["route"],"log_group")

    def test_no_real_group_missing_projection_and_no_timeline_are_separate(self):
        self.db.capture([operation([entry(TOP,"0")])])
        self.lookup.side_effect=directory(None)
        item,=self.run_read()["items"]
        self.assertEqual((item["status"],item["route"]),("no_route","no_existing_group"))
        self.assertIsNone(item["via_ad_group_id"])
        self.assertFalse(self.db.queries)
        self.lookup.side_effect=directory("73")
        self.db.timeline.clear()
        item,=self.run_read()["items"]
        self.assertEqual(item["status"],"not_on_timeline")
        self.db.positions.clear()
        item,=self.run_read()["items"]
        self.assertEqual((item["status"],item["route"]),("no_route","no_selected_projection"))

    def test_group_object_and_unidentified_group_are_not_interchangeable(self):
        self.db.capture([operation([entry(TOP,"5")],operate_type="adGroups",object_id="82")],variant="adGroups")
        result=self.run_read()
        item,=result["items"]
        self.assertEqual((item["route"],item["via_ad_group_id"]),("group_object","82"))
        self.assertIsNone(item["source_ad_group_id"])
        self.db=Database()
        self.db.capture([operation([entry(TOP,"5")],operate_type="keywords")],variant="keywords")
        item,=self.run_read()["items"]
        self.assertEqual((item["route"],item["via_ad_group_id"]),("group_not_identified",None))
        self.lookup.assert_not_called()

    def test_missing_truncated_and_wrong_source_values_are_never_visible(self):
        self.db.capture([operation([entry(TOP,"32")])])
        self.db.limit=True
        self.assertEqual(self.run_read()["items"][0]["status"],"limited")
        self.db.limit=False
        with patch.object(replay.context,"annotate",return_value=None):
            self.assertEqual(self.run_read()["items"][0]["status"],"context_missing")
        self.db.context[self.db.positions[0][1],1,1]["operate_before"][0]["value"]="47"
        result=self.run_read()
        self.assertEqual((result["visible"],result["unresolved"]),(0,1))
        self.assertEqual(result["items"][0]["status"],"mismatch")

    def test_empty_receipts_do_not_manufacture_or_probe_a_group(self):
        result=self.run_read()
        self.assertEqual((result["timelines"],result["pages"],result["fragments"]),(0,0,0))
        self.lookup.assert_not_called()

    def test_reject_date_range_duplicate_projection_and_untrusted_scope(self):
        for start,end in ((FIRST,FIRST+timedelta(days=15)),(LAST,FIRST),("bad",LAST)):
            with self.assertRaisesRegex(InvalidEvidence,"^fragment_replay_unavailable$"):
                replay.replay(self.db,CTX,SCOPE,start,end)
        self.assertFalse(self.db.calls)
        self.db.capture([operation([entry(TOP,"4")])])
        self.db.timeline.append(self.db.timeline[0])
        with self.assertRaises(InvalidEvidence):
            self.run_read()
        self.db.timeline.pop()
        self.db.positions[0]=(*self.db.positions[0][:4],"567",*self.db.positions[0][5:])
        with self.assertRaises(InvalidEvidence):
            self.run_read()
