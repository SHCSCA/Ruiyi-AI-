"""In-memory parent proof checks, no personal or deployed records."""
from base64 import b64encode
from datetime import date
from unittest import TestCase
from unittest.mock import MagicMock

import v6_focus as focus
from v6_focus_openapi import query
from v6_metrics import PERFORMANCE, InvalidEvidence
from v6_store import canonical, digest
from w4_parent import FIELDS, STORE, project, read, _members


DAY = date(2026,12,12)
SID = 1234
STORE_ID = STORE.upper()
BATCH = "a"*64


def source():
    children,parents = [],[]
    q = query(SID,DAY)
    q.update(length=len(focus.PARENTS), search_field="parent_asin",summary_field="parent_asin",
             search_value=sorted(focus.PARENTS))
    for p in sorted(focus.PARENTS):
        members = sorted(focus.members(p))
        for c in members:
            children.append(dict(store_id=STORE_ID,sid=SID,scope_id=focus.data_scope(SID),batch_id=BATCH,
                                 report_date=str(DAY),parent_asin=p,child_asin=c,**dict.fromkeys(FIELDS,1)))
        parents.append(dict(parent_asins=[dict(sid=str(SID),parent_asin=p)],sids=[SID],currency_code="USD",
                            asins=[dict(sid=SID,asin=c) for c in members],sessions_total=0,page_views_total=20,
                            **dict.fromkeys(FIELDS,len(members))))
    record = dict(request=q,store_id=STORE_ID,sid=SID,scope_id=focus.data_scope(SID),date=str(DAY),
                  endpoint=PERFORMANCE,child_batch=BATCH,release_id=focus.MIN_RELEASE,requests=1,
                  received_at="2026-12-13T21:00:00+00:00",http=200,children=children)
    return record,parents


def wrap(record,parents):
    raw=canonical(dict(code=0,data=dict(total=len(parents),list=parents))).encode()
    return dict(record,body_sha256=digest(raw),body64=b64encode(raw).decode(),body_bytes=len(raw))


class NativeParent(TestCase):
    def test_preserve_native_zero_and_repeated_visits(self):
        proof=project(wrap(*source()))
        self.assertEqual(len(proof),len(focus.PARENTS))
        self.assertEqual({(r["sessions_total"],r["page_views_total"]) for r in proof},{(0,20)})

    def test_wrong_membership_missing_or_revised_child_batch(self):
        for key in ("asins","scope","batch"):
            record,parents=source()
            if key=="asins":
                parents[0]["asins"].pop()
            elif key=="scope":
                record["request"]["summary_field"]="asin"
            else:
                record["children"][0]["batch_id"]="b"*64
            with self.assertRaises(InvalidEvidence):
                project(wrap(record,parents))

    def test_controls_must_each_match(self):
        for field in FIELDS:
            record,parents=source()
            parents[0][field]+=1
            with self.assertRaisesRegex(InvalidEvidence,"parent_control_difference"):
                project(wrap(record,parents))

    def test_edited_receipt_and_missing_traffic(self):
        record,parents=source()
        parents[0]["sessions_total"]=None
        doc=wrap(record,parents)
        with self.assertRaisesRegex(InvalidEvidence,"parent_traffic_missing"):
            project(doc)
        doc["body_sha256"]="0"*64
        with self.assertRaisesRegex(InvalidEvidence,"parent_receipt_mismatch"):
            project(doc)

    def test_restrict_parent_and_bind_batch(self):
        db=MagicMock()
        parent=min(focus.PARENTS)
        count=len(focus.members(parent))
        ctx=dict(store_id=STORE_ID,sid=SID,scope_id=focus.data_scope(SID),batches={DAY:BATCH},
                 release_kind="focus",stage="preview",release_id=focus.MIN_RELEASE)
        db.execute.return_value=[(parent,DAY,count,5,8,1,1,25,5,12,_members(parent))]
        result=read(db,ctx,DAY,DAY,[parent])
        self.assertEqual(result[parent,DAY],(count,5,8,(1,1,25,5,12)))
        self.assertEqual(db.execute.call_args.args[1][1],[BATCH])
        with self.assertRaises(InvalidEvidence):
            read(db,ctx,DAY,DAY,["NOT_ALLOWED"])
