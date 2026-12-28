"""Synthetic targeted SP pages. No real credentials, network or PostgreSQL."""
from datetime import date,timedelta
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import Mock,patch

from test_v6_mcp_product import DAY,NOW,SCOPE,make,row
import v6_focus as focus
import v6_focus_sp as target
import v6_mcp_product as sp
from v6_metrics import InvalidEvidence,PT,bounds


CHILD=row()["asin"]
OTHER=next(c for c in sorted(focus.CHILDREN) if c!=CHILD)
OLD=DAY-timedelta(days=3)
COST=Decimal("1.23")


def contract():
    fields={key:{} for key in sp.parameters(SCOPE[2],OLD,1)}
    fields["search_text"]=dict(type="string",description="ASIN/SKU")
    return dict(properties=fields,required=["profile_id","report_date"])


def edit(part,**values):
    doc=json.loads(make([row()])[0])
    inner=doc["data"]
    layer=(doc,inner,*inner["data"])[part]
    layer.update(values)
    return json.dumps(doc).encode(),None


class FocusSP(TestCase):
    def setUp(self):
        self.reader=Mock()
        self.reader.schema.return_value=contract()
        self.reader._tool.return_value=make([row()])
        self.reader.fetch.side_effect=AssertionError("full-store fetch forbidden")
        self.pause=self.enterContext(patch.object(target,"sleep"))

    def collect(self,*,scope=SCOPE,day=OLD,child=CHILD,cost=COST,clock=lambda:NOW):
        return target.collect(self.reader,scope,day,clock,child,cost)

    def replay(self,packets,*,cost=COST):
        return target.replay(SCOPE,OLD,packets,CHILD,cost)

    def test_target_only_on_wire_and_in_receipt_and_round_trip(self):
        self.reader._tool.return_value=make([row(report_date=f"{OLD} - {OLD}")])
        pages,totals=self.collect()
        query=dict(sp.parameters(SCOPE[2],OLD,1),search_text=CHILD)
        self.reader.schema.assert_called_once_with(sp.AD_PRODUCT)
        self.reader._tool.assert_called_once_with("action",dict(toolId=sp.AD_PRODUCT,params=query))
        at,sent,raw,items=pages[0]
        self.assertEqual((at,sent,raw),(NOW,query,self.reader._tool.return_value[0]))
        self.assertEqual((len(items),items[0][4],items[0][11],totals["spends"]),(1,CHILD,COST,COST))
        self.assertEqual(items[0][-2],Decimal("99999999"))
        self.assertIn(b"extra_field",raw)
        self.assertEqual(self.replay([(at,sent,raw)]),(pages,totals))
        self.reader._tool.assert_called_once()
        self.reader.fetch.assert_not_called()
        # The standard reader must continue to reject targeted pages.
        with self.assertRaises(InvalidEvidence):
            sp.verify_filter(sp.AD_PRODUCT,query,SCOPE[2])

    def test_account_child_and_exact_positive_decimal_are_required_before_discovery(self):
        for scope in (("OTHER",1,SCOPE[2]),(SCOPE[0],True,SCOPE[2]),(SCOPE[0],1,"0"),
                      (SCOPE[0],1,123),SCOPE[:2]):
            with self.assertRaises(InvalidEvidence):
                self.collect(scope=scope)
        for child in (None,"",CHILD.lower(),CHILD+","+OTHER,"B0ZZZZZZZZ",next(iter(focus.PARENTS))):
            with self.assertRaises(InvalidEvidence):
                self.collect(child=child)
        for value in (None,True,1,1.23,"1.23",Decimal(0),-COST,Decimal("NaN"),Decimal("Infinity")):
            with self.assertRaises(InvalidEvidence):
                self.collect(cost=value)
        self.reader.schema.assert_not_called()
        self.reader._tool.assert_not_called()

    def test_only_d3_through_d365_and_case_insensitive_store(self):
        for age in (-1,0,1,2,366):
            with self.assertRaises(InvalidEvidence):
                self.collect(day=DAY-timedelta(days=age))
        self.reader.schema.assert_not_called()
        for age in (3,365):
            day=DAY-timedelta(days=age)
            pages,_=self.collect(scope=("gotonovo-US",1,SCOPE[2]),day=day)
            self.assertEqual(pages[0][1]["report_date"],f"{day} - {day}")

    def test_unsupported_contract_and_changed_required_filters_never_send(self):
        for field in (None,{},dict(type="array"),dict(type="string",maxLength=9),
                      dict(type="string",enum=[OTHER])):
            schema=contract()
            schema["properties"]["search_text"]=field
            self.reader.schema.return_value=schema
            with self.assertRaisesRegex(InvalidEvidence,"unsupported_focus_sp_filter"):
                self.collect()
        schema=contract()
        self.reader.schema.return_value=schema
        schema["required"].append("another")
        with self.assertRaises(InvalidEvidence):
            self.collect()
        schema=contract()
        del schema["properties"]["search_text"]
        self.reader.schema.return_value=schema
        with self.assertRaises(InvalidEvidence):
            self.collect()
        self.reader._tool.assert_not_called()

    def test_rejection_or_filter_mutation_does_not_trigger_any_fallback(self):
        def mutate(name,args):
            del args["params"]["search_text"]
            return make([row()])
        for effect in (InvalidEvidence("mcp_query_rejected"),mutate):
            self.reader.reset_mock()
            self.reader._tool.side_effect=effect
            with self.assertRaises(InvalidEvidence):
                self.collect()
            self.reader._tool.assert_called_once()
            self.reader.fetch.assert_not_called()

    def test_sku_fuzzy_matches_and_unknown_asin_rejected_before_next_page(self):
        for asin in (None,OTHER,"B0ZZZZZZZZ"):
            with self.subTest(asin=asin):
                self.reader.reset_mock()
                lines=[row(i) for i in range(1,sp.LENGTH+1)]
                lines[-1].update(asin=asin,sku=CHILD)
                self.reader._tool.return_value=make(lines,sp.LENGTH+1)
                with self.assertRaisesRegex(InvalidEvidence,"focus_sp_child_mismatch"):
                    self.collect(cost=COST*(sp.LENGTH+1))
                self.reader._tool.assert_called_once()
                self.pause.assert_not_called()

    def test_wrong_store_profile_channel_sid_day_currency_or_sensitive_keys(self):
        for part in range(4):
            for bad in (dict(report_date=str(DAY)),dict(profile_id="999"),dict(store_name="other"),
                        dict(sid=999),dict(store_country="CA"),dict(currency_code="EUR"),
                        dict(sponsored_type="sd"),dict(search_text=OTHER),dict(access_token="private")):
                with self.subTest(part=part,bad=next(iter(bad))),self.assertRaises(InvalidEvidence):
                    self.reader._tool.return_value=edit(part,**bad)
                    self.collect()
        for bad in (dict(asin=None),dict(profile_id=None),dict(ad_group_id="0"),dict(key="17")):
            self.reader._tool.return_value=edit(3,**bad)
            with self.assertRaises(InvalidEvidence):
                self.collect()

    def test_nonempty_complete_balanced_header_and_precise_cost_required(self):
        for response in (make([]),edit(3,spends="1.23001"),edit(2,clicks=3),edit(1,recordsFiltered=2),
                         edit(3,ad_units=None,orders=None,sales=None),edit(0,code=True)):
            self.reader._tool.return_value=response
            with self.assertRaises(InvalidEvidence):
                self.collect()
        for key in sp.ADDITIVE:
            self.reader._tool.return_value=edit(2,**{key:None})
            with self.assertRaisesRegex(InvalidEvidence,"incomplete_recovery_summary"):
                self.collect()
        self.reader._tool.return_value=make([row()])
        with self.assertRaisesRegex(InvalidEvidence,"focus_sp_cost_mismatch"):
            self.collect(cost=Decimal("1.230000000000000001"))
        doc=json.loads(make([row()])[0])
        for record in doc["data"]["data"]:
            record["orders"]=-1
        self.reader._tool.return_value=json.dumps(doc).encode(),None
        with self.assertRaisesRegex(InvalidEvidence,"invalid_focus_sp_detail"):
            self.collect()

    def test_all_pages_keep_actual_filter_and_distinct_ads_for_a_single_child(self):
        count=sp.LENGTH+1
        first=make([row(i) for i in range(1,count)],count)
        tail=make([row(count)],count)
        self.reader._tool.side_effect=[first,tail]
        pages,head=self.collect(cost=COST*count)
        self.assertEqual([len(p[-1]) for p in pages],[sp.LENGTH,1])
        self.assertEqual([p[1] for p in pages],[dict(sp.parameters(SCOPE[2],OLD,i),search_text=CHILD)
                                              for i in (1,2)])
        self.assertEqual([p[1] for p in pages],[call.args[1]["params"] for call in self.reader._tool.call_args_list])
        self.assertEqual(self.replay([p[:3] for p in pages],cost=COST*count),(pages,head))
        self.pause.assert_called_once()
        for bad in (make([row(1)],count),make([row(count)],count,cpc=8),make([row(count)],count+1)):
            self.reader._tool.side_effect=[first,bad]
            with self.assertRaises(InvalidEvidence):
                self.collect(cost=COST*count)
        with self.assertRaises(InvalidEvidence):
            self.replay([pages[0][:3]],cost=COST*count)

    def test_closed_target_zero_traffic_is_not_a_zero_conversion(self):
        doc=json.loads(make([row()])[0])
        tail=row(2,impressions="0",clicks=0,spends="0.00",sales=None,orders=None,
                 ad_units=None,cpc="0.00",acos=0,roas="0")
        doc["data"]["data"].append(tail)
        doc["data"]["recordsFiltered"]=2
        raw=json.dumps(doc).encode()
        self.reader._tool.return_value=(raw,None)
        pages,head=self.collect()
        self.assertEqual(head["spends"],COST)
        self.assertTrue(sp.is_conversion_pending(pages[0][3][1]))
        self.assertEqual(self.replay([pages[0][:3]]),(pages,head))
        self.reader.fetch.side_effect=None
        self.reader.fetch.return_value=(raw,None)
        with self.assertRaises(InvalidEvidence):
            sp.collect(SCOPE,OLD,self.reader,lambda:NOW,_recovery=True)
        with self.assertRaises(InvalidEvidence):
            sp.collect(SCOPE,OLD,self.reader,lambda:NOW,_recovery=True,_target_child=CHILD)
        for bad in (dict(clicks=1),dict(spends="0.01"),dict(orders=0),dict(acos=None)):
            doc["data"]["data"][-1]={**tail,**bad}
            self.reader._tool.return_value=(json.dumps(doc).encode(),None)
            with self.assertRaises(InvalidEvidence):
                self.collect()

    def test_explicit_missing_exposure_with_zero_clicks_stays_unknown_only_in_scoped_history(self):
        import v6_mcp_product_routes as routes
        doc=json.loads(make([row(impressions=0)])[0])
        doc["data"]["data"][0]["impressions"]=0
        line=row(2,impressions=None,clicks=0,spends="0",sales=None,orders=None,ad_units=None,cpc="0",acos=0,roas=0)
        doc["data"]["data"].append(line)
        doc["data"]["recordsFiltered"]=2
        raw=json.dumps(doc).encode()
        self.reader._tool.return_value=(raw,None)
        pages,head=self.collect()
        self.assertEqual(head["spends"],COST)
        self.assertEqual(self.replay([pages[0][:3]]),(pages,head))
        first,second=pages[0][3]
        self.assertFalse(sp.is_conversion_pending(second))
        self.assertTrue(sp.is_historical_gap(second))
        item=routes._partial_metrics(second[9:],targeted=True)
        combined=routes._aggregate([routes._partial_metrics(first[9:],targeted=True),item])
        self.assertIsNone(combined["impressions"])
        self.assertEqual(combined["cost"],COST)
        for fn in (lambda:sp._parse(SCOPE,DAY,raw,1,allow_partial=True),
                   lambda:sp._parse(SCOPE,OLD,raw,1,_recovery=True),
                   lambda:routes._partial_metrics(second[9:])):
            with self.assertRaises(InvalidEvidence):
                fn()
        for change in (dict(clicks=1),dict(spends="0.01"),dict(sales=0),dict(roas=None)):
            doc["data"]["data"][-1]={**line,**change}
            self.reader._tool.return_value=(json.dumps(doc).encode(),None)
            with self.assertRaises(InvalidEvidence):
                self.collect()
        doc["data"]["data"][-1]=line
        del line["impressions"]
        self.reader._tool.return_value=(json.dumps(doc).encode(),None)
        with self.assertRaises(InvalidEvidence):
            self.collect()

    def test_explicit_difference_mode_keeps_the_independent_spend_even_when_zero(self):
        for amount in ("0.00","1.230000000001","4.56"):
            doc=json.loads(make([row()])[0])
            for record in doc["data"]["data"]:
                record["spends"]=amount
            raw=json.dumps(doc).encode()
            self.reader._tool.return_value=raw,None
            with self.assertRaisesRegex(InvalidEvidence,"focus_sp_cost_mismatch"):
                self.collect()
            pages,totals=target.collect(self.reader,SCOPE,OLD,lambda:NOW,CHILD,COST,require_match=False)
            self.assertEqual((pages[0][2],pages[0][-1][0][11],totals["spends"]),(raw,Decimal(amount),Decimal(amount)))
            packets=[pages[0][:3]]
            self.assertEqual(target.replay(SCOPE,OLD,packets,CHILD,COST,require_match=False),(pages,totals))
            with self.assertRaisesRegex(InvalidEvidence,"focus_sp_cost_mismatch"):
                self.replay(packets)

    def test_difference_mode_never_relaxes_raw_total_identity_or_sign(self):
        for cost,flag in ((Decimal(0),False),(-COST,False),(None,False),(COST,0),(COST,None),(COST,"false")):
            with self.assertRaises(InvalidEvidence):
                target.collect(self.reader,SCOPE,OLD,lambda:NOW,CHILD,cost,require_match=flag)
        self.reader.schema.assert_not_called()
        doc=json.loads(make([row()])[0])
        for record in doc["data"]["data"]:
            record["spends"]="-0.01"
        for raw,_ in ((json.dumps(doc).encode(),None),make([]),edit(2,spends="4.56"),edit(3,orders=None),
                      edit(3,asin=OTHER),edit(3,profile_id="555"),edit(3,report_date=str(DAY))):
            self.reader._tool.return_value=raw,None
            with self.assertRaises(InvalidEvidence):
                target.collect(self.reader,SCOPE,OLD,lambda:NOW,CHILD,COST,require_match=False)
            with self.assertRaises(InvalidEvidence):
                target.replay(SCOPE,OLD,[(NOW,target.parameters(SCOPE[2],OLD,1,CHILD),raw)],
                              CHILD,COST,require_match=False)

    def test_replay_rejects_wrong_signature_inputs_extra_packets_and_bad_receipt_time(self):
        pages,_=self.collect()
        at,q,raw=pages[0][:3]
        for wrong in (sp.parameters(SCOPE[2],OLD,1),dict(q,search_text=OTHER),dict(q,profile_id=2),
                      dict(q,page=True),dict(q,report_date=str(DAY)),dict(q,extra="override")):
            with self.assertRaises(InvalidEvidence):
                self.replay([(at,wrong,raw)])
        for packets in ([],[(at,q,raw)]*2,[(at.replace(tzinfo=None),q,raw)],
                        [(bounds(OLD)[1],q,raw)],[(at,q,b"not-json")],[(at,q,make([row(asin=OTHER)])[0])]):
            with self.assertRaises(InvalidEvidence):
                self.replay(packets)
        self.reader._tool.assert_called_once()

    def test_pt_midnight_during_discovery_and_dst_fold_clock_regression(self):
        midnight=bounds(DAY)[1]
        with self.assertRaises(InvalidEvidence):
            self.collect(clock=iter([NOW,midnight]).__next__)
        self.reader._tool.assert_not_called()
        autumn=date(2026,11,1)
        start=bounds(autumn)[0]
        before=(start+timedelta(minutes=110)).astimezone(PT)
        after=(start+timedelta(minutes=130)).astimezone(PT)
        old=autumn-timedelta(days=4)
        pages,_=self.collect(day=old,clock=iter([before,before,before,after]).__next__)
        self.assertEqual(pages[0][0],start+timedelta(minutes=130))
        with self.assertRaises(InvalidEvidence):
            self.collect(day=old,clock=iter([before,before,after,before]).__next__)
