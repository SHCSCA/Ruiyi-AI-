from dataclasses import replace
from datetime import date, timedelta
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import v6_focus_negative_job as m
from v6_metrics import bounds, InvalidEvidence

CID="910000000000011"
DAY=date(2026,12,20)
PROFILE="987654"
NOW=bounds(DAY)[0]+timedelta(hours=21)
CTX=dict(store_id="GOTONOVO-US", sid=741, last=DAY, manifest_sha256="e"*64, release_id=1000000111)


class TestCampaignJob(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.proof={CID:"a"*64}
        self.roster=self.enterContext(patch.object(m,"roster",return_value=self.proof))
        self.enterContext(patch.object(m.live,"_authorize"))
        self.enterContext(patch.object(m.live,"_now",return_value=NOW))
        self.status=self.enterContext(patch.object(m.queue,"status",return_value=None))
        self.receipt=self.enterContext(patch.object(m,"_receipt",return_value=None))
        spec=m.endpoint_contract(53,m.V3_VERSION)
        self.db.execute.return_value.fetchall.return_value=[(spec["path"],m.digest(m.canonical(spec)),spec)]

    def plan(self,cid=CID):
        return m._plan(self.db,CTX,PROFILE,NOW,cid)

    def lane(self):
        lane=m._Campaign(self.db,CTX,m.live.Policy(PROFILE),NOW,time.monotonic()+60)
        lane.bind(CID,self.proof[CID])
        self.enterContext(patch.object(lane,"authorize"))
        self.enterContext(patch.object(m.daily,"current",return_value=CTX))
        return lane

    def test_two_scopes_same_clock_next_hour_never_whole_store(self):
        todo,_,info=self.plan()
        self.assertEqual(info["jobs"],2)
        self.assertNotEqual(todo[0].task.task_key,todo[1].task.task_key)
        for item,role in zip(todo,m.ROLES):
            self.assertEqual(item.job.filters,dict(sid=741,campaign_id=int(CID),target_type=role))
            self.assertEqual(item.task.slot,bounds(DAY)[0]+timedelta(seconds=7))
        self.assertNotIn(53,m.live.SUPPORTED)
        self.assertEqual(self.plan("active")[0],todo)

    def test_campaign_or_day_mismatch(self):
        for cid in ("", "999","0"+CID,1,True):
            with self.assertRaises(InvalidEvidence):
                self.plan(cid)
        with self.assertRaises(InvalidEvidence):
            m._item(CTX,PROFILE,DAY+timedelta(days=1),CID,"keyword")

    def test_closed_role_retained_only_once(self):
        self.receipt.side_effect=[SimpleNamespace(batch_id="b"*64),None]
        todo,_,info=self.plan()
        self.assertEqual(info["retained"],1)
        self.assertEqual([i.job.target_type for i in todo],["target"])

    def test_failed_or_changed_task_stays_blocked(self):
        self.status.return_value=dict(status="failed")
        with self.assertRaises(InvalidEvidence):
            self.plan()
        self.status.return_value=None
        self.db.execute.return_value.fetchall.return_value=[]
        with self.assertRaises(InvalidEvidence):
            self.plan()

    def test_identity_and_membership_pinned_before_enqueue(self):
        lane=self.lane()
        item=self.plan()[0][0]
        lane._check_item(item)
        for j in (replace(item.job,campaign_id=None),replace(item.job,campaign_id=2)):
            with self.assertRaises(InvalidEvidence):
                lane._check_item(replace(item,job=j))
        self.roster.return_value={}
        with self.assertRaises(InvalidEvidence):
            lane._check_item(item)

    def test_mismatched_saved_receipt_raises_inside_transaction(self):
        lane=self.lane()
        item=self.plan()[0][0]
        self.receipt.side_effect=[None,SimpleNamespace(batch_id="a"*64,rows=1)]
        with patch.object(m.live,"_complete",return_value=dict(status="captured",batch="b"*64,rows=1)):
            with self.assertRaisesRegex(InvalidEvidence,"negative_receipt_unverified"):
                lane._commit(None,item.job,[])
