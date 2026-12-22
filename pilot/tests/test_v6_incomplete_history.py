"""In-memory envelopes only. No provider, database, or service credentials."""
from datetime import timedelta
import json
import unittest

from test_v6_mcp_product import SCOPE, make, row
from test_v6_mcp_brand import payload, sample
from test_v6_report_gaps import DAY, AT
from v6_metrics import InvalidEvidence, PT, bounds
import v6_mcp_product as sp
import v6_mcp_brand as brand


REPORTS={"sp":(sp,row,make,sp.ADDITIVE),"brand":(brand,sample,payload,brand._CORE)}
ONE=timedelta(days=1)


def packet(feed,*,day=DAY,stamp=AT,no=1,n=1,total=None,offset=0,edit=None,complete=False):
    module,entity,body,_=REPORTS[feed]
    raw,_=body([entity(offset+i+1) for i in range(n)],n if total is None else total)
    doc=json.loads(raw)
    if not complete:
        doc["data"]["data"][0]["spends"]=None
    if edit is not None:
        edit(doc)
    return stamp,module.parameters(SCOPE[2],day,no),json.dumps(doc,ensure_ascii=False).encode()


def pages(feed):
    length=REPORTS[feed][0].LENGTH
    return [packet(feed,n=length,total=length+1),
            packet(feed,no=2,total=length+1,offset=length,stamp=AT+timedelta(seconds=2))]


def changed(original,edit):
    stamp,q,raw=original
    doc=json.loads(raw)
    edit(doc)
    return stamp,q,json.dumps(doc,ensure_ascii=False).encode()


def inspect(feed,packets,*,scope=SCOPE,day=DAY):
    from v6_incomplete_history import _inspect
    return _inspect(scope,day,feed,packets)


class IncompleteHistory(unittest.TestCase):
    def test_wire_states_and_observed_detail_counts_remain_distinct(self):
        def edits(doc):
            header=doc["data"]["data"][0]
            del header["impressions"]
            header.update(clicks="--",spends=None)
        for feed,(_,_,_,required) in REPORTS.items():
            with self.subTest(feed=feed):
                proof=inspect(feed,[packet(feed,n=2,edit=edits)])
                self.assertEqual((proof["rows"],proof["pages"]),(2,1))
                self.assertIsInstance(proof["missing_fields"],list)
                self.assertCountEqual(proof["missing_fields"],["impressions","clicks","spends"])
                states=dict.fromkeys(required,"value")
                states.update(impressions="missing",clicks="placeholder",spends="null")
                self.assertEqual(proof["summary_states"],states)
                self.assertEqual(proof["detail_values"],dict.fromkeys(required,2))
                self.assertTrue(all(type(n) is int for n in proof["detail_values"].values()))

    def test_null_detail_is_not_observed_zero_and_no_other_fields_leak(self):
        def unavailable(doc):
            for r in doc["data"]["data"]:
                r.update(dict.fromkeys(sp.FIELDS))
        def zeros(doc):
            header,detail=doc["data"]["data"]
            header.update(dict.fromkeys(sp.FIELDS,0))
            header["orders"]=None
            detail.update(dict.fromkeys(sp.FIELDS,0))
        for feed,(_,_,_,required) in REPORTS.items():
            with self.subTest(feed=feed):
                blank=inspect(feed,[packet(feed,edit=unavailable)])
                self.assertEqual(blank["summary_states"],dict.fromkeys(required,"null"))
                self.assertCountEqual(blank["missing_fields"],required)
                self.assertEqual(blank["detail_values"],dict.fromkeys(required,0))
                numeric=inspect(feed,[packet(feed,edit=zeros)])
                self.assertEqual(numeric["missing_fields"],["orders"])
                self.assertEqual(numeric["detail_values"],dict.fromkeys(required,1))

    def test_each_required_field_and_all_supported_dashes(self):
        for feed,(_,_,_,required) in REPORTS.items():
            for field in required:
                for dash in ("","-","--","—"):
                    with self.subTest(feed=feed,field=field,dash=dash):
                        def missing(doc):
                            doc["data"]["data"][0][field]=dash
                        report=inspect(feed,[packet(feed,edit=missing,complete=True)])
                        self.assertEqual(report["missing_fields"],[field])
                        self.assertEqual(report["summary_states"][field],"placeholder")

    def test_mixed_detail_counts_are_per_field_not_per_whole_row(self):
        def mixed(doc):
            _,first,second,third=doc["data"]["data"]
            first.update(dict.fromkeys(sp.FIELDS))
            second["clicks"]="--"
            del second["spends"]
            third["clicks"]=0
        for feed,(_,_,_,required) in REPORTS.items():
            result=inspect(feed,[packet(feed,n=3,edit=mixed)])
            self.assertEqual(result["detail_values"],dict(dict.fromkeys(required,2),clicks=1,spends=1))

    def test_complete_empty_and_optional_brand_units_do_not_qualify(self):
        for feed in REPORTS:
            for packets in ([],[packet(feed,complete=True)],[packet(feed,n=0)]):
                with self.subTest(feed=feed,n=len(packets)),self.assertRaises(InvalidEvidence):
                    inspect(feed,packets)
        def optional(doc):
            for r in doc["data"]["data"]:
                r["ad_units"]=None
        with self.assertRaises(InvalidEvidence):
            inspect("brand",[packet("brand",complete=True,edit=optional)])

    def test_pacific_recovery_boundary_uses_calendar_dates_and_aware_receipts(self):
        for feed in REPORTS:
            for age in (3,365):
                t=bounds(DAY+age*ONE)[0]
                self.assertEqual(inspect(feed,[packet(feed,stamp=t)])["rows"],1)
            for stamp in (AT-timedelta(microseconds=1),bounds(DAY+366*ONE)[0],AT.replace(tzinfo=None)):
                with self.subTest(feed=feed,stamp=stamp),self.assertRaises(InvalidEvidence):
                    inspect(feed,[packet(feed,stamp=stamp)])

    def test_full_paging_unique_ids_and_time_order(self):
        for feed,(module,_,_,required) in REPORTS.items():
            original=pages(feed)
            proof=inspect(feed,original)
            self.assertEqual((proof["rows"],proof["pages"]),(module.LENGTH+1,2))
            self.assertEqual(proof["detail_values"],dict.fromkeys(required,module.LENGTH+1))
            first,second=original
            def duplicate(doc):
                item=doc["data"]["data"][1]
                item["key"]=item["ad_id" if feed=="sp" else "campaign_id"]="1"
            def drift(doc):
                doc["data"]["recordsFiltered"]+=1
            def other_day(doc):
                doc["data"]["data"][1]["report_date"]=str(DAY-ONE)
            for problem,bad in (
                ("missing last",[first]),("missing first",[second]),("extra",[first,second,second]),
                ("duplicate",[first,changed(second,duplicate)]),("count",[first,changed(second,drift)]),
                ("wrong row day",[first,changed(second,other_day)]),
                ("mixed query day",[first,(second[0],module.parameters(SCOPE[2],DAY-ONE,2),second[2])]),
                ("cross midnight",[first,(AT+ONE,*second[1:])]),
                ("clock reversed",[(second[0],*first[1:]),(AT,*second[1:])])):
                with self.subTest(feed=feed,problem=problem),self.assertRaises(InvalidEvidence):
                    inspect(feed,bad)

    def test_valid_page_shape_cannot_hide_a_changed_total_state_or_known_header_amount(self):
        for feed,(module,_,_,_) in REPORTS.items():
            first,second=pages(feed)
            length=module.LENGTH
            for other in (
                packet(feed,no=2,n=2,total=length+2,offset=length,stamp=second[0]),
                changed(second,lambda doc:doc["data"]["data"][0].pop("spends")),
                changed(second,lambda doc:doc["data"]["data"][0].update(spends="-")),
                changed(second,lambda doc:doc["data"]["data"][0].update(impressions=91)),
            ):
                with self.subTest(feed=feed),self.assertRaisesRegex(InvalidEvidence,"historical_summary_changed"):
                    inspect(feed,[first,other])

    def test_continuous_pacific_fall_back_is_not_a_backward_instant(self):
        start=bounds(DAY)[0]
        early=(start+timedelta(minutes=110)).astimezone(PT)
        late=(start+timedelta(minutes=130)).astimezone(PT)
        self.assertEqual((early.hour,early.fold,late.hour,late.fold),(1,0,1,1))
        historical=DAY-4*ONE
        for feed,(mod,_,_,_) in REPORTS.items():
            first=packet(feed,day=historical,stamp=early,n=mod.LENGTH,total=mod.LENGTH+1)
            second=packet(feed,day=historical,stamp=late,no=2,total=mod.LENGTH+1,offset=mod.LENGTH)
            self.assertEqual(inspect(feed,[first,second],day=historical)["pages"],2)
            with self.assertRaises(InvalidEvidence):
                inspect(feed,[(late,*first[1:]),(early,*second[1:])],day=historical)

    def test_wrong_profile_store_report_or_extra_filter(self):
        for feed in REPORTS:
            stamp,q,body=packet(feed)
            other={"profile_id":87} if feed=="sp" else {"profile_ids":["87"]}
            for extra in (other,{"length":1},{"page":2},{"campaign_id":"1"},
                          {"report_date":f"{DAY-ONE} - {DAY}"},{"sort_type":"asc"}):
                with self.subTest(feed=feed,extra=extra),self.assertRaises(InvalidEvidence):
                    inspect(feed,[(stamp,{**q,**extra},body)])
            with self.assertRaises(InvalidEvidence):
                inspect(feed,[(stamp,q,body)],scope=("ANOTHER-US",*SCOPE[1:]))
            for k,v in (("profile_id","87"),("store_name","other"),("store_country","CA")):
                with self.subTest(feed=feed,key=k),self.assertRaises(InvalidEvidence):
                    inspect(feed,[packet(feed,edit=lambda doc:doc["data"]["data"][1].update({k:v}))])

    def test_header_envelope_and_detail_must_all_belong_to_the_same_report(self):
        for feed in REPORTS:
            for level in range(4):
                for key,value in (("report_date",str(DAY-ONE)),("currency_code","EUR"),
                                  ("sponsored_type","sd"),("store_country","CA")):
                    def bad(doc):
                        (doc,doc["data"],*doc["data"]["data"])[level][key]=value
                    with self.subTest(feed=feed,level=level,key=key),self.assertRaises(InvalidEvidence):
                        inspect(feed,[packet(feed,edit=bad)])

    def test_negative_counts_and_sensitive_fields_cannot_be_archived(self):
        for feed,(_,_,_,required) in REPORTS.items():
            for index in (0,1):
                for field in set(required)&{"impressions","clicks","orders","ad_units"}:
                    def bad(doc):
                        doc["data"]["data"][index][field]=-1
                    with self.subTest(feed=feed,index=index,field=field),self.assertRaises(InvalidEvidence):
                        inspect(feed,[packet(feed,edit=bad)])
            def sensitive(doc):
                doc["data"]["data"][1]["nested"]=[{"access_token":"fixture"}]
            with self.subTest(feed=feed),self.assertRaises(InvalidEvidence):
                inspect(feed,[packet(feed,edit=sensitive)])
