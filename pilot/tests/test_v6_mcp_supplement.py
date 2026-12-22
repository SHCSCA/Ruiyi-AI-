"""No access to real credentials, DB services or provider endpoints."""
from contextlib import nullcontext
from datetime import date,datetime
from io import BytesIO
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,Mock,patch
from urllib.error import HTTPError

import v6_mcp_supplement as job
from v6_metrics import InvalidEvidence,PT
from v6_store import canonical,digest


wire,gate=job.wire,job.gate
DAY=date(2026,12,22)
STAMP=datetime(2026,12,22,3,tzinfo=PT)
SCOPE=("GOTONOVO-US",1,"45")
PROOF="b"*64
GAP=job.Gap(SCOPE,DAY,1000000009,PROOF,frozenset({"99"}))


class Job(TestCase):
    def setUp(self):
        self.db=MagicMock(autocommit=True,closed=False)
        self.enterContext(patch.dict("os.environ",RUIYI_LX_MCP_CREDENTIAL="lingxing_mcp_key"))
        self.open=self.enterContext(patch.object(wire.urllib.request,"build_opener")).return_value.open
        self.key=self.enterContext(patch.object(wire,"_credential",return_value="fixture"))
        self.sleep=self.enterContext(patch.object(gate.time,"sleep"))
        self.charged=[]
        self.limited=False
        def query(sql,args=None):
            if sql==gate._READ:
                row=(self.limited,)
            elif sql==gate._SLOT:
                self.charged.append(args)
                row=(self.slot,)
            elif sql==gate._WRITE:
                self.limited=True
                row=(1,STAMP,STAMP,STAMP)
            else:
                self.assertEqual(sql,gate._DIAGNOSTIC)
                row=()
            return Mock(fetchone=lambda:row)
        self.slot=0.0
        self.db.execute.side_effect=query

    def test_no_connection_old_service_denied_and_expired_ticket_do_not_send(self):
        with self.assertRaisesRegex(InvalidEvidence,"cooldown_unavailable"):
            wire.Reader()
        with gate.using(lambda:nullcontext(self.db)):
            with self.assertRaisesRegex(InvalidEvidence,"supplement_required"):
                wire.Reader()
            self.key.assert_not_called()
            self.slot=-1.0
            with gate.timing_ticket(PROOF,SCOPE[2],DAY),self.assertRaisesRegex(InvalidEvidence,"supplement_denied"):
                wire.Reader()
        self.assertEqual(len(self.charged),1)
        self.open.assert_not_called()
        self.sleep.assert_not_called()

    def test_429_durable_before_exit_no_retry_or_new_reservation(self):
        self.open.side_effect=HTTPError(wire.URL,429,"rejected",{"Retry-After":"21600"},BytesIO(b'{}'))
        with gate.using(lambda:nullcontext(self.db)),gate.timing_ticket(PROOF,SCOPE[2],DAY):
            for _ in range(2):
                with self.assertRaisesRegex(InvalidEvidence,"mcp_rate_limited"):
                    wire.Reader()
        self.assertTrue(self.limited)
        self.assertEqual(len(self.charged),1)
        self.open.assert_called_once()
        self.sleep.assert_not_called()

    def test_real_reader_enforces_exact_method_filter_and_page_budget(self):
        params=wire.request(wire.CAMPAIGN,SCOPE[2],DAY,DAY,ads_strategy=["TimingTactics"])
        contract=dict(toolId=wire.CAMPAIGN,toolType="read",
                     inputSchema=dict(required=list(params),properties=dict.fromkeys(params,{})))
        def envelope(request,timeout):
            data=json.loads(request.data)
            result=dict(protocolVersion="2025-03-26",tools=[dict(name=t) for t in ("help","search","action")])
            if data["method"]=="tools/call":
                kind=data["params"]["name"]
                payload=dict(help=dict(tools=[contract]),search=contract,action=dict(success=True,code=1))[kind]
                result=dict(content=[dict(text=json.dumps(dict(success=True,code=1,data=payload)))])
            reply=MagicMock(status=200,headers={})
            reply.__enter__.return_value=reply
            reply.read.return_value=json.dumps(dict(id=data.get("id"),result=result)).encode()
            return reply
        self.open.side_effect=envelope
        with gate.using(lambda:nullcontext(self.db)),gate.timing_ticket(PROOF,SCOPE[2],DAY):
            reader=wire.Reader()
            for n in (1,2):
                reader.fetch(wire.CAMPAIGN,dict(params,page=n),SCOPE[2])
            with self.assertRaisesRegex(InvalidEvidence,"supplement_scope"):
                reader.fetch(wire.CAMPAIGN,dict(params,page=3),SCOPE[2])
        self.assertEqual(self.open.call_count,7)
        self.assertEqual([r[2] for r in self.charged],list(range(1,8)))
        self.assertEqual(len({r[1] for r in self.charged}),1)
        for invalid in (wire.TERM,wire.LOG,wire.CAMPAIGN):
            with gate.using(lambda:nullcontext(self.db)),gate.timing_ticket(PROOF,SCOPE[2],DAY):
                reader=wire.Reader()
                if invalid==wire.CAMPAIGN:
                    reader.schema(wire.CAMPAIGN)
                    with self.assertRaisesRegex(InvalidEvidence,"supplement_scope"):
                        reader.fetch(wire.CAMPAIGN,dict(params,ads_strategy=[]),SCOPE[2])
                else:
                    with self.assertRaisesRegex(InvalidEvidence,"supplement_scope"):
                        reader.schema(invalid)
        self.assertEqual(self.open.call_count,7+3+3+5)

    def test_plan_reuses_existing_or_supported_fields_and_requires_ownership(self):
        self.enterContext(patch.object(job,"snapshot",return_value=nullcontext()))
        self.enterContext(patch.object(job,"bound",return_value=SCOPE))
        self.enterContext(patch.object(job,"clock",return_value=STAMP))
        version=dict(release_id=GAP.release,manifest_sha256="a"*64)
        self.enterContext(patch.object(job,"_pin",return_value=(version,DAY)))
        roster=self.enterContext(patch.object(job.evidence,"roster",return_value={"99":"owned"}))
        self.enterContext(patch.object(job.evidence,"_settings",return_value={48:SimpleNamespace(batch="c"*64)}))
        self.db.execute.side_effect=None
        cur=self.db.execute.return_value
        cur.fetchone.return_value=(True,)
        self.assertIsNone(job.plan(self.db))
        roster.assert_not_called()
        cur.fetchone.return_value=(False,)
        cur.fetchall.return_value=[("99",True)]
        self.assertIsNone(job.plan(self.db))
        cur.fetchall.return_value=[("98",False)]
        with self.assertRaisesRegex(InvalidEvidence,"configuration_scope"):
            job.plan(self.db)
        cur.fetchall.return_value=[("99",False)]
        result=job.plan(self.db)
        self.assertEqual(result.campaigns,frozenset({"99"}))
        version["release_id"]+=1
        self.assertNotEqual(job.plan(self.db).proof,result.proof)
        self.open.assert_not_called()
        self.key.assert_not_called()

    def test_commit_only_after_complete_same_day_read_and_unchanged_pin(self):
        r=(1,digest(canonical(["99"])),"99",None,dict(is_apply_time=True,sponsored_type="sp"))
        data=({},[(b"test",STAMP,{},[r])],1)
        live=self.enterContext(patch.object(job,"_check_now"))
        self.enterContext(patch.object(wire,"Reader"))
        read=self.enterContext(patch.object(wire,"receive_pages",return_value=data))
        save=self.enterContext(patch.object(wire,"store_pages",return_value=dict(rows=1,pages=1,capture_id="d"*64)))
        self.db.execute.side_effect=lambda sql,*a:Mock(fetchone=lambda:(sql==job._LOCK,))
        with gate.using(lambda:nullcontext(self.db)):
            self.assertEqual(job.collect(self.db,GAP)["matched_campaigns"],1)
            self.assertEqual(read.call_args.kwargs["max_pages"],2)
            save.assert_called_once()
            save.reset_mock()
            live.side_effect=[None,InvalidEvidence("supplement_version_changed")]
            with self.assertRaisesRegex(InvalidEvidence,"version_changed"):
                job.collect(self.db,GAP)
            save.assert_not_called()
            live.side_effect=None
            read.return_value=({},data[1],2)
            with self.assertRaisesRegex(InvalidEvidence,"incomplete"):
                job.collect(self.db,GAP)
            save.assert_not_called()
        self.assertIsNone(gate._TICKET.get())
