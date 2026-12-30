"""Offline native-parent checks. Only generated controls; no connector, host, or live rows."""
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import v6_focus as focus
from v6_deployment import PROJECTION_LIMIT_MIB
from v6_metrics import InvalidEvidence, PT
from v6_store import canonical, digest
import w8_parent_sync as sync


TIME=datetime(2026,12,28,10,36,tzinfo=timezone.utc)
END=TIME.astimezone(PT).date()-sync.DAY
SCOPE=("GOTONOVO-US",1234,"12345")
STORE,SID,_=SCOPE
SCOPE_ID=focus.data_scope(SID)


def context():
    return dict(store_id=STORE,sid=SID,scope_id=SCOPE_ID,release_id=focus.MIN_RELEASE,
                stage="preview",release_kind="focus",published=TIME-sync.DAY,closed_through=END,
                batches={END-n*sync.DAY:digest(str(n)) for n in range(31)})


def controls(ctx,day=END):
    return [(STORE,SID,SCOPE_ID,ctx["batches"][day],day,p,c,1,2,3,4,5)
            for p in focus.PARENTS for c in focus.members(p)]


def sample():
    result=[]
    for p in sorted(focus.PARENTS):
        members=sorted(focus.members(p))
        result.append(dict(parent_asins=[dict(parent_asin=p,sid=SID)],sids=[SID],
                           currency_code="USD",sessions_total=0,page_views_total=77,
                           asins=[dict(asin=c,sid=SID) for c in members],
                           **{field:len(members)*i for i,field in enumerate(sync.parent.FIELDS,1)}))
    return result


def raw(rows):
    body=canonical(dict(code=0,data=dict(total=len(rows),list=rows))).encode()
    return SimpleNamespace(status_code=200,content=body)


class NativeTraffic(TestCase):
    def setUp(self):
        self.ctx=context()
        self.db=MagicMock()
        self.db.closed=False
        self.db.execute.return_value.fetchall.return_value=controls(self.ctx)

    def test_only_30_closed_days_without_verified_proof(self):
        previous=END-sync.DAY
        existing={(p,previous):object() for p in focus.PARENTS}
        self.enterContext(patch.object(sync,"_proofs",return_value={previous:"sha"}))
        read=self.enterContext(patch.object(sync.parent,"read",return_value=existing))
        self.assertEqual(sync.missing(self.db,self.ctx),
            [END-n*sync.DAY for n in range(30) if n!=1])
        read.assert_called_once_with(self.db,self.ctx,END-29*sync.DAY,END,focus.PARENTS)
        existing.popitem()
        with self.assertRaisesRegex(InvalidEvidence,"incomplete_parent_proof"):
            sync.missing(self.db,self.ctx)
        self.assertNotEqual(sync.marker(self.ctx,END),sync.marker(self.ctx,previous))
        changed=dict(self.ctx,batches={END:digest("changed")})
        self.assertNotEqual(sync.marker(self.ctx,END),sync.marker(changed,END))

    def test_scope_before_network_and_after_response(self):
        for day in (END+sync.DAY,END-30*sync.DAY):
            with self.assertRaisesRegex(InvalidEvidence,"outside_parent_window"):
                sync.prepare(self.db,self.ctx,day)
        meta=sync.prepare(self.db,self.ctx,END)
        query=meta["request"]
        self.assertEqual((query["start_date"],query["end_date"]),(str(END),str(END)))
        self.assertEqual((query["length"],query["offset"],query["search_value"]),
                         (4,0,sorted(focus.PARENTS)))
        self.assertEqual(query["summary_field"],"parent_asin")
        self.assertEqual(query["search_field"],"parent_asin")
        self.db.execute.return_value.fetchall.return_value=controls(self.ctx)[1:]
        with self.assertRaisesRegex(InvalidEvidence,"parent_child_incomplete"):
            sync.prepare(self.db,self.ctx,END)
        for field,value in (("report_date",str(END-sync.DAY)),("currency_code","CAD"),("sid",999)):
            rows=sample()
            rows[0][field]=value
            with self.assertRaisesRegex(InvalidEvidence,"parent_scope_mismatch"):
                sync.validate(meta,raw(rows),TIME)
        rows=sample()
        rows[1]["asins"].pop()
        with self.assertRaisesRegex(InvalidEvidence,"parent_membership_mismatch"):
            sync.validate(meta,raw(rows),TIME)

    def test_native_zero_and_controls_no_substitution(self):
        meta=sync.prepare(self.db,self.ctx,END)
        receipt=raw(sample())
        args=sync.validate(meta,receipt,TIME)
        self.assertEqual(args[5:7],(self.ctx["release_id"],digest(receipt.content)))
        self.assertEqual(args[9:11],(4,28))
        self.assertNotIn("body64",args[-1])
        observed=sync.strict_loads(args[-1])
        self.assertEqual({(r["sessions_total"],r["page_views_total"]) for r in observed},{(0,77)})
        with patch.object(sync,"guard"),patch.object(sync,"capacity"):
            self.db.execute.return_value.fetchone.return_value=(1,)
            sync.append(self.db,SCOPE,self.ctx,args)
            self.assertEqual(self.db.execute.call_args.args[1],args)
        for key in sync.parent.FIELDS:
            rows=sample()
            rows[0][key]+=1
            with self.assertRaisesRegex(InvalidEvidence,"parent_control_difference"):
                sync.validate(meta,raw(rows),TIME)
        rows=sample()
        rows[2]["sessions_total"]=None
        with self.assertRaisesRegex(InvalidEvidence,"parent_traffic_missing"):
            sync.validate(meta,raw(rows),TIME)

    def test_capacity_and_shared_lock_veto(self):
        self.db.execute.return_value.fetchone.return_value=(PROJECTION_LIMIT_MIB*1048576,)
        with self.assertRaisesRegex(InvalidEvidence,"projection_capacity"):
            sync.guard(self.db,SCOPE,self.ctx)
        self.db.execute.return_value.fetchone.return_value=(18000*1048576,)
        with patch("w5_publish.shutil.disk_usage",return_value=SimpleNamespace(free=4499*1048576)):
            with self.assertRaisesRegex(InvalidEvidence,"projection_capacity"):
                sync.guard(self.db,SCOPE,self.ctx)
        self.db.execute.return_value.fetchone.side_effect=[(True,),(False,)]
        with self.assertRaisesRegex(InvalidEvidence,"collector_busy"):
            with sync.locked(self.db):
                self.fail("publisher was active")
        self.assertIn("pg_advisory_unlock",self.db.execute.call_args.args[0])
        self.assertEqual(self.db.execute.call_args.args[1],(sync.job.LOCK,))

    def test_rate_limit_and_ambiguous_failure_stop_without_retry(self):
        for error in (sync.RateLimitError("limited"),TimeoutError()):
            api=Mock()
            api.authenticate.return_value="synthetic-session"
            api._request_once.side_effect=lambda send,*_:send()
            def connection(sid,permit):
                def once(*_,**kwargs):
                    permit()
                    raise error
                api.transport.post.side_effect=once
                return nullcontext(api)
            report=dict(requests=0,accepted=[],withheld=[])
            with patch.object(sync.primary,"connect",side_effect=connection),patch.object(sync,"guard"), \
                 patch.object(sync,"ticket",return_value=nullcontext()),patch.object(sync.journal,"finish"), \
                 patch.object(sync,"claim") as claim,patch.object(sync,"append") as write:
                with self.assertRaises(type(error)):
                    sync.collect(self.db,SCOPE,self.ctx,[END,END-sync.DAY],report)
            api.transport.post.assert_called_once()
            self.assertEqual(report["requests"],1)
            claim.assert_called_once_with(sync.marker(self.ctx,END))
            write.assert_not_called()

    def test_no_token_retry_or_provider_error_disclosure(self):
        api=Mock()
        api.authenticate.side_effect=lambda:api.request(lambda:None,success_code=200,declined="declined")
        api._request_once.side_effect=sync.RateLimitError("discard this error text")
        with self.assertRaises(sync.RateLimitError):
            sync.authenticate(api)
        api._request_once.assert_called_once()
        with patch.object(sync.host,"_runtime",side_effect=api._request_once.side_effect), \
             patch("builtins.print") as output:
            self.assertEqual(sync.main(["--closed-gaps"]),1)
        event=sync.strict_loads(output.call_args.args[0])
        self.assertEqual(event,dict(status="rate_limited",requests=0,accepted=[],withheld=[]))
        self.assertEqual(sync.main(["--full-store"]),2)
