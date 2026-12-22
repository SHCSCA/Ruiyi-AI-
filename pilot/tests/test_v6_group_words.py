"""Offline only: no real reader, PG connection, shop data or credentials."""
from datetime import date, timedelta
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import Mock,patch

import v6_group_words as words
from v6_metrics import InvalidEvidence,PT,bounds
from v6_store import canonical
from v6_term_seal import _ITEM
from test_v6_term_recovery import SCOPE,packet


CID,GID="82","83"
DAY=date(2026,10,28)
AT=bounds(date(2026,11,1))[0]
SECOND=timedelta(seconds=1)


def schema():
    props={k:{} for k in words.wire.request(words.wire.TERM,SCOPE[2],DAY,DAY)}
    props.update(campaign_id=dict(type="string"),ad_group_id=dict(type="string"))
    return dict(properties=props,required=["profile_ids","report_date"])


def page(no=1,day=DAY):
    return dict(words.wire.request(words.wire.TERM,SCOPE[2],day,day,page=no),campaign_id=CID,ad_group_id=GID)


def sample(count=201):
    _,data=packet(DAY)
    header,row=data["data"]
    for name in ("impressions","clicks","spends","sales","orders","ad_units"):
        header[name]=str(Decimal(header[name])*count)
    pages=[]
    for start in range(0,count,200):
        items=[dict(row,key=f"key-{n}",record_id=f"record-{n}",keyword_id=str(n+1),
                    query="  Shower  Head " if n%2 else " shower  head ") for n in range(start,min(count,start+200))]
        body=dict(data,recordsFiltered=count,data=[header,*items])
        pages.append((canonical(dict(code=1,success=True,data=body)).encode(),body))
    return pages


def edit(raw,layer,**values):
    doc=json.loads(raw)
    obj=(doc,doc["data"],*doc["data"]["data"])[layer]
    obj.update(values)
    return canonical(doc).encode(),None


class GroupWords(TestCase):
    def setUp(self):
        self.reader=Mock()
        self.reader.schema.return_value=schema()
        self.reader._tool.return_value=packet(DAY)
        self.reader.fetch.side_effect=AssertionError("unscoped fetch")
        self.pause=self.enterContext(patch.object(words,"sleep"))

    def collect(self,*,scope=SCOPE,day=DAY,cid=CID,gid=GID,clock=lambda:AT):
        return words.collect(self.reader,scope,day,clock,cid,gid)

    def replay(self,packets):
        return words.replay(SCOPE,DAY,packets,CID,GID)

    def test_single_original_exact_contract_raw_whitespace_and_projection(self):
        text=" Faucet  HEAD　"
        self.reader._tool.return_value=packet(DAY,text=text)
        pages,head=self.collect()
        self.reader.schema.assert_called_once_with(words.wire.TERM)
        self.reader._tool.assert_called_once_with("action",dict(toolId=words.wire.TERM,params=page()))
        self.reader.fetch.assert_not_called()
        self.pause.assert_not_called()
        (at,q,raw,items),=pages
        self.assertEqual((at,q,raw),(AT,page(),self.reader._tool.return_value[0]))
        self.assertNotIn("parent_asin",q)
        self.assertIs(type(q["campaign_id"]),str)
        self.assertIs(type(q["ad_group_id"]),str)
        row,=items
        self.assertEqual(len(row),23)
        self.assertEqual(row[:6],(SCOPE[0],"",1,2,"SP",CID))
        self.assertEqual((row[7],row[9],row[10],row[13]),(GID,text,"keyword","999"))
        fields=dict(zip(_ITEM.split(","),row,strict=True))
        self.assertEqual((fields["cost"],fields["sales"],fields["orders"],fields["units"]),
                         (Decimal("3.6001"),Decimal("59.49"),1,2))
        self.assertEqual(head["spends"],fields["cost"])
        self.assertEqual(head["acos"],Decimal("6.05"))
        self.assertEqual(self.replay([(at,q,raw)]),(pages,head))
        self.reader._tool.assert_called_once()

    def test_multi_page_repeated_totals_are_not_summed_and_target_grain_is_retained(self):
        self.reader._tool.side_effect=sample()
        pages,head=self.collect()
        self.assertEqual([len(p[3]) for p in pages],[200,1])
        self.assertEqual([p[1] for p in pages],[page(1),page(2)])
        self.assertEqual(head["spends"],Decimal("3.6001")*201)
        self.assertEqual(pages[-1][3][0][2:4],(2,2))
        self.assertEqual(pages[0][3][0][9],pages[0][3][2][9])
        self.assertNotEqual(pages[0][3][0][13],pages[0][3][2][13])
        self.assertEqual([c.args[1]["params"] for c in self.reader._tool.call_args_list],[page(1),page(2)])
        self.assertEqual(self.replay([p[:3] for p in pages]),(pages,head))
        self.assertEqual(self.reader._tool.call_count,2)
        self.pause.assert_called_once_with(1)

    def test_role_scope_positive_text_keys_and_date_bounds_before_schema(self):
        for kwargs in (dict(scope=("other",1,SCOPE[2])),dict(scope=(SCOPE[0],True,SCOPE[2])),
                       dict(scope=(SCOPE[0],1,123)),dict(scope=(SCOPE[0],1,"00")),dict(scope=SCOPE[:2]),
                       dict(cid=82),dict(gid=83),dict(cid="1,2"),dict(gid="0"),dict(gid=" 83"),
                       dict(day=str(DAY)),dict(clock=lambda:AT.replace(tzinfo=None))):
            with self.subTest(kwargs=list(kwargs)),self.assertRaises(InvalidEvidence):
                self.collect(**kwargs)
        today=AT.astimezone(PT).date()
        for age in (-1,0,1,2,366):
            with self.assertRaisesRegex(InvalidEvidence,"outside_recovery_window"):
                self.collect(day=today-timedelta(days=age))
        self.reader.schema.assert_not_called()
        self.reader._tool.assert_not_called()
        for age in (3,365):
            day=today-timedelta(days=age)
            self.reader._tool.return_value=packet(day)
            self.assertEqual(self.collect(day=day)[0][0][1],page(day=day))

    def test_missing_or_wrong_filter_schema_cannot_trigger_a_broad_request(self):
        for name in ("campaign_id","ad_group_id"):
            for spec in (None,{},dict(type="integer"),dict(type="array"),dict(type="string",maxLength=1),
                         dict(type="string",enum=["other"])):
                doc=schema()
                if spec is None:
                    del doc["properties"][name]
                else:
                    doc["properties"][name]=spec
                self.reader.schema.return_value=doc
                with self.assertRaisesRegex(InvalidEvidence,"unsupported_group_words_filter"):
                    self.collect()
        doc=schema()
        doc["required"].append("extra")
        self.reader.schema.return_value=doc
        with self.assertRaises(InvalidEvidence):
            self.collect()
        self.reader._tool.assert_not_called()
        self.reader.fetch.assert_not_called()

    def test_changed_on_wire_query_or_transport_failure_never_retries(self):
        def mutate(method,args):
            args["params"].pop("ad_group_id")
            return packet(DAY)
        self.reader._tool.side_effect=mutate
        with self.assertRaisesRegex(InvalidEvidence,"invalid_group_words_request"):
            self.collect()
        self.reader._tool.assert_called_once()
        self.reader._tool.side_effect=InvalidEvidence("mcp_connection_failed")
        with self.assertRaisesRegex(InvalidEvidence,"mcp_connection_failed"):
            self.collect()
        self.assertEqual(self.reader._tool.call_count,2)
        self.reader.fetch.assert_not_called()

    def test_exact_offline_requests_no_missing_reordered_extra_or_widened_pages(self):
        one,two=sample()
        first=(AT,page(),one[0])
        second=(AT+SECOND,page(2),two[0])
        for packets in ([],[first],[second,first],[first,first],[first,second,second],
                        [(AT,page())],[(AT,page(),one[0].decode())]):
            with self.assertRaises(InvalidEvidence):
                self.replay(packets)
        for fields in (dict(campaign_id=[CID]),dict(campaign_id=int(CID)),dict(ad_group_id="88"),
                       dict(parent_asin=["B123456789"]),dict(with_ring=0),dict(extra=True),
                       dict(report_date=str(DAY)),dict(profile_ids=["88"]),dict(page=2),
                       dict(page=Decimal("1")),dict(profile_ids=(SCOPE[2],))):
            with self.assertRaises(InvalidEvidence):
                self.replay([(AT,dict(page(),**fields),one[0]),second])

    def test_empty_is_only_for_an_explicitly_verified_empty_receipt(self):
        empty,_=packet(DAY,empty=True)
        header=canonical(dict(code=1,success=True,data=dict(code=1,success=True,recordsFiltered=0,
                         data=[dict(spends=0,clicks=0)]))).encode()
        nulls=edit(header,2,**dict.fromkeys(words.FIELDS))[0]
        zeroes=edit(header,2,**dict.fromkeys(words.FIELDS,"0.00"))[0]
        for raw in (empty,header,nulls,zeroes):
            self.reader._tool.reset_mock()
            self.reader._tool.return_value=(raw,None)
            pages,totals=self.collect()
            self.reader._tool.assert_called_once_with("action",dict(toolId=words.wire.TERM,params=page()))
            self.assertEqual(pages,[(AT,page(),raw,[])])
            self.assertEqual(totals,dict.fromkeys(words.FIELDS))
            self.assertEqual(self.replay([(AT,page(),raw)]),(pages,totals))
        self.pause.assert_not_called()
        for raw in (edit(header,2,spends="1")[0],edit(empty,1,recordsFiltered=1)[0],
                    edit(empty,0,success=False)[0],edit(empty,1,ad_group_id="other")[0]):
            with self.assertRaises(InvalidEvidence) as err:
                self.replay([(AT,page(),raw)])
            self.assertNotEqual(str(err.exception),"empty_group_words")
        with self.assertRaisesRegex(InvalidEvidence,"invalid_group_words_packets"):
            self.replay([(AT,page(),empty),(AT,page(2),empty)])

    def test_zero_count_requires_unambiguous_success_and_no_disguised_detail(self):
        empty,_=packet(DAY,empty=True)
        for depth,change in ((0,dict(code=True)),(1,dict(success=1)),(1,dict(code=0)),
                             (0,dict(recordsFiltered=2)),(1,dict(recordsFiltered=False)),
                             (1,dict(recordsFiltered="0")),(1,dict(data=None)),
                             (1,dict(currency_code="EUR")),(0,dict(adGroupId="999")),
                             (0,dict(search_text="forbidden")),(1,dict(report_date=str(DAY+timedelta(days=1))))):
            with self.subTest(depth=depth,field=next(iter(change))),self.assertRaises(InvalidEvidence):
                self.replay([(AT,page(),edit(empty,depth,**change)[0])])
        for bad in ({},{"unknown":0},{"spends":0,"query":"not a summary"},
                    {"clicks":0,"record_id":"not a row"},{"sales":0,"keywordId":"23"},
                    {"sales":0,"ad_id":"5"},{"clicks":0,"ads_object":"target"},
                    {"impressions":0,"adGroupId":GID},{"spends":"--"},{"orders":False}):
            with self.subTest(fields=list(bad)),self.assertRaises(InvalidEvidence):
                self.replay([(AT,page(),edit(empty,1,data=[bad])[0])])
        for k in words.FIELDS:
            for value in ("1","—"):
                with self.subTest(field=k,value=value),self.assertRaises(InvalidEvidence):
                    self.replay([(AT,page(),edit(empty,1,data=[{"clicks":0,k:value}])[0])])
        for fields in ("recordsFiltered","data","success"):
            obj=json.loads(empty)
            del obj["data"][fields]
            with self.assertRaises(InvalidEvidence):
                self.replay([(AT,page(),canonical(obj).encode())])
        for at in (AT.replace(tzinfo=None),bounds(DAY)[1],bounds(DAY+timedelta(days=366))[0]):
            with self.assertRaises(InvalidEvidence):
                self.replay([(at,page(),empty)])
        with self.assertRaises(InvalidEvidence):
            self.replay([(AT,dict(page(),campaign_id="42"),empty)])

    def test_each_identity_header_and_source_label_is_strict(self):
        raw=packet(DAY)[0]
        for part,change in ((0,dict(code=True)),(1,dict(success=False)),(2,dict(currency_code="EUR")),
                            (0,dict(profile_ids=["other"])),(1,dict(parent_asin=sorted(words.probe.focus.PARENTS))),
                            (0,dict(campaign_id="12")),(1,dict(ad_group_id="90")),
                            (2,dict(sponsored_type="sb")),(3,dict(sponsored_type="sd")),
                            (3,dict(campaign_id="12")),(3,dict(ad_group_id="45")),
                            (3,dict(profile_id="88")),(3,dict(sid=33)),(3,dict(report_date="2026-10-27")),
                            (3,dict(store_country="CA")),(3,dict(query="  ")),(3,dict(record_id="")),
                            (3,dict(key="")),(3,dict(access_token="private")),(3,dict(query="bad\x00term")),
                            (3,dict(adGroupId="123")),(3,dict(profile_ids=["123"])),
                            (1,dict(campaignId=99)),(3,dict(profileId="123"))):
            with self.subTest(part=part,fields=list(change)),self.assertRaises(InvalidEvidence):
                self.replay([(AT,page(),edit(raw,part,**change)[0])])
        for malformed in (b"not-json",b'{"code":1,"code":1}',b"[]",b"",b'{"success":true,"code":1}'):
            with self.assertRaises(InvalidEvidence):
                self.replay([(AT,page(),malformed)])

    def test_scope_copies_and_detail_object_ids_cannot_disagree(self):
        raw=packet(DAY)[0]
        for depth in range(4):
            for fields in (dict(campaignId="98"),dict(adGroupId="98"),dict(profileId="98"),
                           dict(profileIds=["98"]),dict(profileIds=[SCOPE[2],"98"]),dict(profileIds=[True])):
                with self.subTest(depth=depth,field=next(iter(fields))),self.assertRaises(InvalidEvidence):
                    self.replay([(AT,page(),edit(raw,depth,**fields)[0])])
        for change in (dict(keywordId="22"),dict(ad_id="53",adId="54"),dict(target_id=12,targetId=True)):
            with self.assertRaisesRegex(InvalidEvidence,"^group_words_scope_mismatch$"):
                self.replay([(AT,page(),edit(raw,3,**change)[0])])

    def test_reject_outer_search_and_product_restrictions_not_real_detail_values(self):
        raw=packet(DAY)[0]
        for depth in (0,1):
            for name,value in (("search_text","faucet"),("query","faucet"),("asin","B000000001"),
                               ("sku","sku01"),("parent_asin",sorted(words.probe.focus.PARENTS))):
                self.reader._tool.return_value=edit(raw,depth,**{name:value})
                with self.subTest(depth=depth,field=name),self.assertRaisesRegex(
                        InvalidEvidence,"^group_words_scope_mismatch$"):
                    self.collect()
        detail=edit(raw,3,asin="B000000001",sku="sku01",search_text="faucet",query="  Faucet  ",
                    parent_asin="B000000002",state="enabled",keywordId=999,campaignId=int(CID),
                    adGroupId=int(GID),profileIds=[int(SCOPE[2])],profileId=SCOPE[2])
        self.reader._tool.return_value=detail
        pages,header=self.collect()
        self.assertEqual(pages[0][2],detail[0])
        self.assertEqual(pages[0][3][0][9],"  Faucet  ")
        self.assertEqual(self.replay([pages[0][:3]]),(pages,header))

    def test_each_additive_measure_and_missing_details_fail_closed(self):
        raw=packet(DAY)[0]
        for field in ("impressions","clicks","spends","orders","sales","ad_units"):
            for layer,value in ((2,999),(3,None)):
                with self.subTest(metric=field,layer=layer),self.assertRaises(InvalidEvidence):
                    self.replay([(AT,page(),edit(raw,layer,**{field:value})[0])])

    def test_duplicates_conflicts_and_header_drift_across_pages(self):
        first,last=sample()
        original=first[1]["data"][1]
        for change in (dict(record_id=original["record_id"]),dict(key=original["key"]),
                       dict(keyword_id=original["keyword_id"],query=original["query"])):
            with self.assertRaisesRegex(InvalidEvidence,"duplicate_group_words"):
                self.replay([(AT,page(),first[0]),(AT,page(2),edit(last[0],3,**change)[0])])
        with self.assertRaisesRegex(InvalidEvidence,"group_words_header_drift"):
            self.replay([(AT,page(),first[0]),(AT,page(2),edit(last[0],2,acos="7.00")[0])])
        self.reader._tool.side_effect=[edit(first[0],3,campaign_id="999"),last]
        with self.assertRaises(InvalidEvidence):
            self.collect()
        self.reader._tool.assert_called_once()
        self.pause.assert_not_called()

    def test_monotonic_clock_across_dst_fold_and_midnight_rejection(self):
        first,second=sample()
        def verify(a,b):
            return self.replay([(a,page(),first[0]),(b,page(2),second[0])])
        one=AT+timedelta(hours=1)
        two=one+timedelta(hours=1)
        self.assertEqual(len(verify(one.astimezone(PT),two.astimezone(PT))[0]),2)
        with self.assertRaisesRegex(InvalidEvidence,"invalid_recovery_clock"):
            verify(two.astimezone(PT),one.astimezone(PT))
        with self.assertRaisesRegex(InvalidEvidence,"invalid_recovery_clock"):
            verify(AT,AT+timedelta(hours=25))
        clock=iter((AT,AT-SECOND))
        with self.assertRaises(InvalidEvidence):
            self.collect(clock=lambda:next(clock))
        self.reader._tool.assert_not_called()
        clock=iter((AT,AT,AT+timedelta(hours=25)))
        with self.assertRaises(InvalidEvidence):
            self.collect(clock=lambda:next(clock))
        self.reader._tool.assert_called_once()

    def test_bounded_request_volume_no_second_page_after_failure(self):
        first,_=sample()
        self.reader._tool.return_value=first
        for name,ceiling in (("_MAX_PAGE_BYTES",1),("_MAX_BYTES",10),("_MAX_PAGES",1)):
            with patch.object(words,name,ceiling),self.assertRaises(InvalidEvidence):
                self.collect()
        self.assertEqual(self.reader._tool.call_count,3)
        self.pause.assert_not_called()
        self.reader.fetch.assert_not_called()
