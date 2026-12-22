"""Synthetic responses only. No database, host credentials or network."""
from contextlib import nullcontext
from datetime import date, timedelta
from decimal import Decimal
import json
import unittest
from unittest.mock import Mock, patch

from test_v6_term_recovery import SCOPE,packet
import v6_focus_term_capture as probe
from v6_metrics import InvalidEvidence,bounds
from v6_store import canonical


DAY=date(2026,11,1)  # 25 real hours. D-1 only after Pacific midnight.
AT=bounds(DAY)[1]+timedelta(hours=1)
CAPTURE="a"*64
CHILDREN=sorted(probe.focus.CHILDREN)[:2]


def saved():
    raw,_=packet(DAY)
    _,rows,_=probe._parse(SCOPE,DAY,1,raw)
    obj=rows[0]
    return (*probe._item(SCOPE[0],CAPTURE,1,obj),obj[1],canonical(obj[-1]),True)


def schema():
    props={k:{} for k in probe.wire.request(probe.wire.TERM,SCOPE[2],DAY,DAY)}
    props["parent_asin"]=dict(type="array",items=dict(type="string"))
    return dict(properties=props,required=["profile_ids","report_date"])


def pages(count=201,*,duplicate=False,unknown=False):
    _,template=packet(DAY)
    header,item=template["data"]
    for name in probe.FIELDS[:6]:
        header[name]=str(Decimal(header[name])*count)
    for first in range(0,min(count,400),200):
        ids=[0 if duplicate and i==200 else i for i in range(first,min(first+200,count))]
        rows=[dict(item,record_id=f"r{i}",key=f"k{i}",query=f"test term {i}",
                   ad_group_id="999" if unknown else "83") for i in ids]
        data=dict(template,recordsFiltered=count,data=[header,*rows])
        yield canonical(dict(code=1,success=True,data=data)).encode(),data


class FocusTermCapture(unittest.TestCase):
    def setUp(self):
        self.db=Mock()
        self.db.execute.return_value=[saved()]
        self.reader=Mock()
        self.reader.schema.return_value=schema()
        self.reader._tool.return_value=packet(DAY)
        self.ctx=dict(published=AT-timedelta(minutes=10),release_id=3,closed_through=DAY,
                      first=DAY,batches={DAY:"f"*64})
        self.selected=(CAPTURE,"b"*64,AT-timedelta(minutes=5),9,"ready")
        self.links={(DAY,"82","83"):(CHILDREN,CHILDREN[:1])}
        for name,value in (
                ("_service",None),("_clock",AT),("_capacity",None),("_scope",SCOPE),
                ("snapshot",nullcontext()),("_context",self.ctx),("sleep",None),
                ("focus_links",(self.links,{},{})),("_period",{DAY:self.selected})):
            p=patch.object(probe,name,return_value=value)
            setattr(self,name,p.start())
            self.addCleanup(p.stop)
        guard=patch.object(probe.focus,"active",return_value=True)
        self.active=guard.start()
        self.addCleanup(guard.stop)

    def check(self,day=DAY):
        return probe.probe(self.db,day,reader=self.reader)

    def test_exact_four_parent_query_group_proof_and_redaction(self):
        got=self.check()
        self.assertEqual((got["status"],got["matched_rows"],got["shared_groups"]),("matched",1,1))
        self.assertFalse(got["asin_attribution"])
        self.reader.schema.assert_called_once_with(probe.wire.TERM)
        params=probe.wire.request(probe.wire.TERM,SCOPE[2],DAY,DAY)
        params["parent_asin"]=sorted(probe.focus.PARENTS)
        self.reader._tool.assert_called_once_with("action",dict(toolId=probe.wire.TERM,params=params))
        self.reader.fetch.assert_not_called()
        self.assertEqual(self._context.call_args.args[-1],3)
        self.assertEqual(self.focus_links.call_args.args[2:4],(SCOPE[2],[DAY]))
        query,args=self.db.execute.call_args.args
        self.assertTrue(query.strip().startswith("SELECT "))
        self.assertEqual(args[:4],(["82"],["83"],SCOPE[0],CAPTURE))
        for secret in ("hardware faucet",SCOPE[2],SCOPE[0],CAPTURE,*probe.focus.PARENTS,*CHILDREN):
            self.assertNotIn(secret,json.dumps(got))

    def test_fall_back_and_recent_closed_days_only(self):
        for bad in (DAY-timedelta(days=2),DAY+timedelta(days=1),AT,str(DAY)):
            with self.assertRaises(InvalidEvidence):
                self.check(bad)
        self.reader.schema.assert_not_called()
        self._clock.return_value=AT+timedelta(days=1)
        self.assertEqual(self.check()["status"],"matched")

    def test_no_authority_or_reference_no_request(self):
        self.active.return_value=False
        with self.assertRaises(InvalidEvidence):
            self.check()
        self.active.return_value=True
        self._service.side_effect=InvalidEvidence("not_focus_host_session")
        with self.assertRaises(InvalidEvidence):
            self.check()
        self._service.side_effect=None
        self._period.return_value={DAY:(*self.selected[:-1],"intraday")}
        self.assertEqual(self.check()["status"],"reference_unavailable")
        self._period.return_value={DAY:self.selected}
        self.links.clear()
        self.assertEqual(self.check()["status"],"reference_unavailable")
        self.reader.schema.assert_not_called()
        self.reader._tool.assert_not_called()

    def test_contract_changes_rejected_without_fallback(self):
        for field in (None,dict(type="string"),dict(type="array",maxItems=3),
                      dict(type="array",items=dict(type="number"))):
            props=self.reader.schema.return_value["properties"]
            if field is None:
                del props["parent_asin"]
            else:
                props["parent_asin"]=field
            self.assertEqual(self.check()["status"],"incompatible")
        self.reader._tool.assert_not_called()
        self.reader.schema.return_value=schema()
        self.reader._tool.side_effect=InvalidEvidence("mcp_query_rejected")
        self.assertEqual(self.check()["reason"],"targeted_query_rejected")
        self.reader._tool.assert_called_once()
        self.reader.fetch.assert_not_called()

    def test_tampered_requests_do_not_reach_transport(self):
        for change in (dict(parent_asin=[]),dict(parent_asin=["OTHER"]*4),
                       dict(profile_ids=["1"]),dict(page=True),dict(length=300),dict(report_date="other")):
            query=dict(probe._query(SCOPE[2],DAY,1),**change)
            with self.assertRaises(InvalidEvidence):
                probe._send(self.reader,SCOPE[2],DAY,1,query)
        self.reader._tool.assert_not_called()

    def test_explicit_contradictory_filter_echo_and_error_text_rejected(self):
        for bad in (dict(profile_ids=["304"]),dict(parent_asin=[]),dict(parent_asin=CHILDREN)):
            _,data=packet(DAY)
            data.update(bad)
            self.reader._tool.return_value=(canonical(dict(code=1,success=True,data=data)).encode(),data)
            with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_term_scope"):
                self.check()
        self.reader._tool.side_effect=InvalidEvidence("focus_term_private_xxx")
        with self.assertRaisesRegex(InvalidEvidence,"^focus_term_validation_failed$"):
            self.check()

    def test_raw_query_and_target_exact_identity_and_nullable_ratio(self):
        for change in (dict(text="Hardware faucet"),dict(text="hardware faucet "),
                       dict(keyword_id="995"),dict(ad_id="518"),dict(match_type="phrase")):
            self.reader._tool.return_value=packet(DAY,**change)
            got=self.check()
            self.assertEqual((got["status"],got["missing_rows"],got["extra_rows"]),("different",1,1))
        self.reader._tool.return_value=packet(DAY,spends="3.6002",summary=dict(spends="3.6002"),cpc=None)
        got=self.check()
        self.assertEqual(got["different_rows"],1)
        self.assertEqual(got["different_fields"],dict(spends=1,cpc=1))

    def test_unknown_or_cross_channel_groups_do_not_count_as_pilot(self):
        for change in (dict(campaign_id="888"),dict(ad_group_id="98"),dict(sponsored_type="sb")):
            self.reader._tool.return_value=packet(DAY,**change)
            result=self.check()
            self.assertEqual((result["eligible_rows"],result["excluded_rows"],result["missing_rows"]),(0,1,1))
        self.reader._tool.return_value=packet(DAY,empty=True)
        self.assertEqual(self.check()["missing_rows"],1)

    def test_malformed_response_or_local_projection_fails_closed(self):
        for change in (dict(report_date="2026-11-02"),dict(currency_code="EUR"),dict(profile_id="55"),
                       dict(store_country="CA"),dict(summary=dict(sales="1")),dict(access_token="hidden")):
            self.reader._tool.return_value=packet(DAY,**change)
            with self.assertRaises(InvalidEvidence):
                self.check()
        row=saved()
        self.db.execute.return_value=[(*row[:9],"modified",*row[10:])]
        self.reader.reset_mock()
        with self.assertRaises(InvalidEvidence):
            self.check()
        self.reader._tool.assert_not_called()

    def test_empty_on_both_sides_is_not_proof(self):
        self.db.execute.return_value=[]
        self._period.return_value={DAY:(*self.selected[:3],0,"empty")}
        self.reader._tool.return_value=packet(DAY,empty=True)
        self.assertEqual(self.check()["status"],"no_comparable_rows")

    def test_bounded_pagination_duplicate_detection_and_broad_response_stop(self):
        self.reader._tool.side_effect=pages()
        result=self.check()
        self.assertEqual((result["pages"],result["eligible_rows"]),(2,201))
        for no,call in enumerate(self.reader._tool.call_args_list,1):
            self.assertEqual(call.args[1]["params"],probe._query(SCOPE[2],DAY,no))
        self.reader._tool.side_effect=pages(duplicate=True)
        with self.assertRaises(InvalidEvidence):
            self.check()
        for fixtures,status in ((pages(3001),"page_limit"),(pages(unknown=True),"filter_unproven")):
            self.reader.reset_mock()
            self.reader._tool.side_effect=fixtures
            self.assertEqual(self.check()["status"],status)
            self.reader._tool.assert_called_once()

    def test_scope_clock_and_reference_must_remain_pinned(self):
        self._clock.side_effect=[AT,AT,AT+timedelta(days=1)]
        with self.assertRaises(InvalidEvidence):
            self.check()
        self.reader._tool.assert_not_called()
        self._clock.side_effect=None
        self._period.side_effect=[{DAY:self.selected},{DAY:("d"*64,*self.selected[1:])}]
        with self.assertRaisesRegex(InvalidEvidence,"focus_term_reference_changed"):
            self.check()


if __name__=="__main__":
    unittest.main()
