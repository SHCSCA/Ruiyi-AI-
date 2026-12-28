"""Offline contract for complete historical SP group membership."""
from datetime import date,timedelta
from decimal import Decimal
import json
from unittest import TestCase
from unittest.mock import Mock,patch

from test_v6_mcp_product import DAY,NOW,SCOPE,make,row
import v6_focus as focus
import v6_group_roster as roster
import v6_mcp_product as sp
from v6_metrics import InvalidEvidence, PT, bounds


OLD=DAY-timedelta(days=3)
CID,GID,CHILD=(row()[k] for k in ("campaign_id","ad_group_id","asin"))
OTHER=next(c for c in sorted(focus.CHILDREN) if c!=CHILD)
OUTSIDE="B0ZZZZZZZZ"


def witness(i=1,**change):
    return sp._line(SCOPE,OLD,row(i,**change),allow_partial=True)


def contract():
    props={k:{} for k in sp.parameters(SCOPE[2],OLD,1)}
    props.update(campaign_id=dict(type="string"),ad_group_id=dict(type="string"),
                 state=dict(type="string"),search_text=dict(type="string"))
    return dict(required=["profile_id","report_date"],properties=props)


def encoded(doc):
    return json.dumps(doc).encode(),None


def zero(**change):
    item=row(2,asin=OTHER,state="paused",impressions="0",clicks=0,spends="0.00",
             sales=None,orders=None,ad_units=None,cpc="0",acos=0,roas="0.00")
    return dict(item,**change)


def with_extra(item):
    doc=json.loads(make([row()])[0])
    doc["data"]["data"].append(item)
    doc["data"]["recordsFiltered"]=2
    return encoded(doc)


class GroupRoster(TestCase):
    def setUp(self):
        self.reader=Mock()
        self.reader.schema.return_value=contract()
        self.reader._tool.return_value=make([row()])
        self.reader.fetch.side_effect=AssertionError("unfiltered request forbidden")
        self.pause=self.enterContext(patch.object(roster,"sleep"))
        self.seeds=[witness()]

    def collect(self,*,day=OLD,clock=lambda:NOW,scope=SCOPE,cid=CID,gid=GID):
        return roster.collect(self.reader,scope,day,clock,cid,gid,self.seeds)

    def replay(self,packets):
        return roster.replay(SCOPE,OLD,packets,CID,GID,self.seeds)

    def test_exact_group_on_wire_preserves_all_siblings_with_no_product_or_state_filter(self):
        wire=make([row(campaign_name="updated"),row(2,asin=OTHER),row(3,asin=CHILD)])
        self.reader._tool.return_value=wire
        pages,head=self.collect(scope=("gotonovo-US",SCOPE[1],SCOPE[2]))
        expected=dict(sp.parameters(SCOPE[2],OLD,1),campaign_id=CID,ad_group_id=GID)
        self.reader.schema.assert_called_once_with(sp.AD_PRODUCT)
        self.reader._tool.assert_called_once_with("action",dict(toolId=sp.AD_PRODUCT,params=expected))
        self.assertEqual(pages[0][:3],(NOW,expected,wire[0]))
        self.assertEqual([r[4] for r in pages[0][3]],[CHILD,OTHER,CHILD])
        self.assertEqual(head["spends"],Decimal("3.69"))
        self.assertEqual(self.replay([pages[0][:3]]),(pages,head))
        self.reader.fetch.assert_not_called()
        self.reader._tool.assert_called_once()

    def test_invalid_scopes_ineligible_or_malformed_seeds_never_discover_or_fetch(self):
        for kwargs in (dict(scope=("other",1,SCOPE[2])),dict(scope=(SCOPE[0],True,SCOPE[2])),
                       dict(scope=(SCOPE[0],1,5)),dict(gid="0"),dict(cid=1),dict(day=NOW)):
            with self.assertRaises(InvalidEvidence):
                self.collect(**kwargs)
        seed=witness()
        for bad in ([],None,[seed,seed],[list(seed)],[seed[:-1]],[(seed[0],"911",*seed[2:])],
                    [witness(ad_group_id="5")],[witness(asin=None)],[witness(clicks=0)],
                    [(*seed[:10],True,*seed[11:])],[(*seed[:11],Decimal("NaN"),*seed[12:])]):
            self.seeds=bad
            with self.assertRaises(InvalidEvidence):
                self.collect()
        self.reader.schema.assert_not_called()
        self.reader._tool.assert_not_called()

    def test_contract_never_falls_back_to_search_text_or_an_account_report(self):
        for key in ("campaign_id","ad_group_id"):
            for field in (None,dict(type="integer"),dict(type="array"),dict(type="string",maxLength=1)):
                spec=contract()
                if field is None:
                    del spec["properties"][key]
                else:
                    spec["properties"][key]=field
                self.reader.schema.return_value=spec
                with self.assertRaisesRegex(InvalidEvidence,"unsupported_group_roster_filter"):
                    self.collect()
        self.reader.schema.return_value=contract()
        self.reader.schema.return_value["required"].append("search_text")
        with self.assertRaises(InvalidEvidence):
            self.collect()
        self.reader._tool.assert_not_called()
        self.reader.schema.return_value=contract()
        self.reader._tool.side_effect=InvalidEvidence("mcp_query_rejected")
        with self.assertRaisesRegex(InvalidEvidence,"mcp_query_rejected"):
            self.collect()
        self.reader._tool.assert_called_once()
        self.reader.fetch.assert_not_called()

    def test_reject_any_mixed_or_unknown_asin_even_with_no_traffic_or_inactive_state(self):
        for child in (None,OUTSIDE,"",CHILD.lower(),next(iter(focus.PARENTS)),[CHILD]):
            self.reader._tool.return_value=with_extra(zero(asin=child))
            with self.assertRaisesRegex(InvalidEvidence,"^group_roster_not_exclusive$"):
                self.collect()
        self.reader._tool.return_value=make([row(),row(2,asin=OUTSIDE)])
        with self.assertRaisesRegex(InvalidEvidence,"^group_roster_not_exclusive$"):
            self.collect()

    def test_zero_traffic_null_conversions_are_retained_but_never_coerced_to_zero(self):
        self.reader._tool.return_value=with_extra(zero())
        self.seeds.append(sp._line(SCOPE,OLD,zero(),allow_partial=True))
        pages,head=self.collect()
        self.assertEqual(head["clicks"],2)
        self.assertEqual(pages[0][3][-1][-9:],(0,0,Decimal(0),None,None,None,None,None,None))
        self.assertEqual(self.replay([p[:3] for p in pages]),(pages,head))
        for change in (dict(orders=0),dict(spends=".01"),dict(impressions=1),dict(acos=None)):
            self.reader._tool.return_value=with_extra(zero(**change))
            with self.assertRaises(InvalidEvidence):
                self.collect()

    def test_seed_id_child_and_six_values_must_reappear_exactly(self):
        self.reader._tool.return_value=make([row(2)])
        with self.assertRaisesRegex(InvalidEvidence,"missing_group_roster_seed"):
            self.collect()
        self.reader._tool.return_value=make([row(asin=OTHER)])
        with self.assertRaisesRegex(InvalidEvidence,"group_roster_seed_mismatch"):
            self.collect()
        for key in sp.ADDITIVE:
            doc=json.loads(make([row()])[0])
            for entry in doc["data"]["data"]:
                entry[key]="1.23000000000001" if key=="spends" else 17
            self.reader._tool.return_value=encoded(doc)
            with self.subTest(key=key),self.assertRaisesRegex(InvalidEvidence,"group_roster_seed_mismatch"):
                self.collect()

    def test_empty_incomplete_or_inconsistent_headers_never_prove_a_group(self):
        for response in (make([]),make([row(),row(2,clicks=7)]),make([row()],2)):
            self.reader._tool.return_value=response
            with self.assertRaises(InvalidEvidence):
                self.collect()
        for key in sp.ADDITIVE:
            doc=json.loads(make([row()])[0])
            del doc["data"]["data"][0][key]
            self.reader._tool.return_value=encoded(doc)
            with self.assertRaisesRegex(InvalidEvidence,"incomplete_recovery_summary"):
                self.collect()

    def test_cross_group_wrong_date_account_and_channel_rejected_at_each_depth(self):
        for depth in range(4):
            for change in (dict(report_date=str(DAY)),dict(store_name="other"),dict(profile_id="999"),
                           dict(sid="999"),dict(store_country="CA"),dict(campaign_id="15"),
                           dict(ad_group_id="17"),dict(sponsored_type="sd"),dict(currency_code="EUR"),
                           dict(search_text=CHILD),dict(access_token="synthetic")):
                doc=json.loads(make([row()])[0])
                inner=doc["data"]
                (doc,inner,*inner["data"])[depth].update(change)
                self.reader._tool.return_value=encoded(doc)
                with self.subTest(depth=depth,key=next(iter(change))),self.assertRaises(InvalidEvidence):
                    self.collect()

    def test_scope_aliases_must_agree_at_each_depth_even_when_canonical_id_matches(self):
        query=roster.parameters(SCOPE[2],OLD,1,CID,GID)
        for depth in range(4):
            for bad in (dict(campaignId="15"),dict(adGroupId=17),dict(profileId=123),
                        dict(profile_ids=["123"]),dict(profile_ids=[SCOPE[2],"123"]),
                        dict(profileIds=["123"]),dict(profile_ids=True),dict(sid=True)):
                doc=json.loads(make([row()])[0])
                (doc,doc["data"],*doc["data"]["data"])[depth].update(bad)
                with self.subTest(depth=depth,key=next(iter(bad))),self.assertRaisesRegex(
                        InvalidEvidence,"^invalid_group_roster_scope$"):
                    self.replay([(NOW,query,encoded(doc)[0])])
        self.reader._tool.return_value=make([row(adId=2)])
        with self.assertRaisesRegex(InvalidEvidence,"^invalid_group_roster_scope$"):
            self.collect()
        self.reader._tool.return_value=make([row(adId=1,campaignId=int(CID),adGroupId=int(GID),
                      profileId=int(SCOPE[2]),profile_ids=[SCOPE[2]],profileIds=[int(SCOPE[2])])])
        pages,header=self.collect()
        self.assertEqual(self.replay([pages[0][:3]]),(pages,header))

    def test_no_extra_product_or_search_filter_but_business_columns_survive(self):
        for depth in (0,1):
            for key,value in (("search_text",CHILD),("query","shower"),("asin",CHILD),
                              ("sku","sku01"),("parent_asin",sorted(focus.PARENTS))):
                doc=json.loads(make([row()])[0])
                (doc,doc["data"])[depth][key]=value
                self.reader._tool.return_value=encoded(doc)
                with self.subTest(depth=depth,key=key),self.assertRaisesRegex(
                        InvalidEvidence,"^invalid_group_roster_scope$"):
                    self.collect()
        self.reader._tool.return_value=make([row(query="shower",parent_asin="parent",state="paused")])
        pages,_=self.collect()
        self.assertEqual(pages[0][3][0][4:6],(CHILD,"sku01"))
        self.assertEqual(pages[0][3][0][8],"paused")

    def test_two_pages_cross_page_duplicates_totals_and_full_replay(self):
        n=sp.LENGTH+1
        first=make([row(i) for i in range(1,n)],n)
        last=make([row(n,asin=OTHER)],n)
        self.seeds.append(witness(n,asin=OTHER))
        self.reader._tool.side_effect=[first,last]
        pages,head=self.collect()
        packets=[p[:3] for p in pages]
        self.assertEqual(self.replay(packets),(pages,head))
        self.assertEqual([len(p[3]) for p in pages],[sp.LENGTH,1])
        self.pause.assert_called_once()
        for no,call in enumerate(self.reader._tool.call_args_list,1):
            self.assertEqual(call.args[1]["params"],roster.parameters(SCOPE[2],OLD,no,CID,GID))
        for invalid in (packets[:1],packets[::-1],packets+[packets[-1]]):
            with self.assertRaises(InvalidEvidence):
                self.replay(invalid)
        for tail in (make([row(1)],n),make([row(n,asin=OTHER)],n,cpc=3),
                     make([row(n,asin=OTHER)],n+1),make([row(n,asin=OUTSIDE)],n)):
            self.reader._tool.side_effect=[first,tail]
            with self.assertRaises(InvalidEvidence):
                self.collect()

    def test_unverified_first_page_stops_without_fetching_next(self):
        n=sp.LENGTH+1
        rows=[row(i) for i in range(1,n)]
        rows[-1].update(asin=None)
        self.reader._tool.return_value=make(rows,n)
        with self.assertRaisesRegex(InvalidEvidence,"group_roster_not_exclusive"):
            self.collect()
        self.reader._tool.assert_called_once()
        self.pause.assert_not_called()

    def test_clock_and_request_tampering_are_checked_online_and_on_replay(self):
        for age in (-1,0,1,2,366):
            with self.assertRaises(InvalidEvidence):
                self.collect(day=DAY-timedelta(days=age))
        self.reader.schema.assert_not_called()
        with self.assertRaises(InvalidEvidence):
            self.collect(clock=iter([NOW,bounds(DAY)[1]]).__next__)
        self.reader._tool.assert_not_called()
        for age in (3,365):
            self.assertEqual(self.collect(day=DAY-timedelta(days=age))[0][0][0],NOW)
        packets=[self.collect()[0][0][:3]]
        at,q,raw=packets[0]
        for bad in (sp.parameters(SCOPE[2],OLD,1),dict(q,page=True),dict(q,campaign_id=int(CID)),
                    dict(q,ad_group_id="777"),dict(q,search_text=CHILD),dict(q,state="enabled")):
            with self.assertRaisesRegex(InvalidEvidence,"invalid_group_roster_request"):
                self.replay([(at,bad,raw)])
        for bad in (at.replace(tzinfo=None),bounds(OLD)[1]):
            with self.assertRaises(InvalidEvidence):
                self.replay([(bad,q,raw)])
        def change(method,args):
            args["params"]["search_text"]=CHILD
            return make([row()])
        self.reader._tool.side_effect=change
        with self.assertRaisesRegex(InvalidEvidence,"invalid_group_roster_request"):
            self.collect()

    def test_repeated_pacific_hour_compares_real_instants(self):
        day=date(2026,11,1)
        base=bounds(day)[0]
        first=(base+timedelta(minutes=110)).astimezone(PT)
        second=(base+timedelta(minutes=130)).astimezone(PT)
        old=day-timedelta(days=4)
        pages,_=self.collect(day=old,clock=iter([first,first,second]).__next__)
        self.assertEqual(pages[0][0],base+timedelta(minutes=130))
        with self.assertRaises(InvalidEvidence):
            self.collect(day=old,clock=iter([first,second,first]).__next__)
