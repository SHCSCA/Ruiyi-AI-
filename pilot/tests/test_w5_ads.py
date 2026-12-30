"""Synthetic coverage of the W5 Web advertising boundary; no provider or live DB."""
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock

from fastapi import HTTPException
from starlette.datastructures import QueryParams

from w4_ads_common import result,parse
from w4_ads_scope import Session, pinned
from w4_ads_detail import timeline, hourly, placements
from w4_ads_terms import negatives, terms
from v6_sp_placement_reference import observations
from w5_ads_seed import seed
from w12_term_calendar import first_record,proofs

TODAY=date(2026,12,27)
DAY=TODAY-timedelta(days=3)
P="B1PAR00001"
A="B1CHD00001"
B="B1CHD00002"
C="B1CHD00003"
AT=datetime(2026,12,24,14,tzinfo=timezone.utc)
CTX=dict(store_id="demo",sid=700,marketplace="US",release_id=1500000001,first=DAY,last=TODAY,
         closed_through=TODAY-timedelta(days=1),manifest_sha256="a"*64,data_version=23,
         preference_version=2,source_release_id=1000000001)
ACCESS=SimpleNamespace(principal=SimpleNamespace(username="viewer"),auth_version=1,
        parents=frozenset({P}),roster=((P,A),(P,B)))


def session(**options):
    db=MagicMock()
    db.execute.return_value=[(DAY,"21","37",[A,B],[A,B],True,"ready",True,2,1,Decimal(1),1,Decimal(2))]
    query=QueryParams({"start_date":str(DAY),"end_date":str(DAY),"window":"14",**options})
    s=Session(db,CTX,ACCESS,query,group_id="37",campaign_id="21")
    s.path="/api/v2/ads/campaigns/21/timeline"
    return s


def body(response):
    return json.loads(response.body)


class PublishedAds(TestCase):
    def test_first_record_uses_the_full_physical_release_and_exact_authorized_triple(self):
        for mode in ("daily","compare_daily"):
            s=session(term="Tap",mode=mode,match_type="exact")
            s.ctx=dict(CTX,base_id=1500000000,first=TODAY-timedelta(days=365))
            s.db.execute.return_value=SimpleNamespace(fetchone=lambda:(s.ctx["first"],))
            self.assertEqual(first_record(s,"21","37","Tap",{DAY}),s.ctx["first"])
            query,args=s.db.execute.call_args.args
            expected="tap" if mode=="compare_daily" else "Tap"
            self.assertEqual((args["cid"],args["gid"],args["word"],args["lo"],args["hi"],args["release"]),
                             ("21","37",expected,s.ctx["first"],TODAY,1500000000))
            self.assertIn("g.active_asins && %(selected)s",query)
            self.assertIn("g.asins <@ %(allowed)s",query)
            self.assertNotIn("match_type",query)
            self.assertIn("md5(t.term)" if mode=="daily" else "lower(btrim(t.term))",query)

    def test_directory_only_days_require_complete_membership_and_both_report_variants(self):
        s=session(mode="daily",term="tap",child_asin=A)
        s.links.clear()
        for parents,members,selected,permit in (
                ([P],[A,B],[A],True),([P],[A,C],[A],False),([P],[B],[A],False),
                ([P],[A,B],[B],False),([P,"foreign"],[A],[A],False)):
            s.db.execute.side_effect=[SimpleNamespace(fetchone=lambda:(True,)),
                                      [(DAY,True,parents,members,selected)]]
            reports,owner=proofs(s,"21","37")
            self.assertEqual(reports,{DAY})
            self.assertEqual(bool(owner),permit)
            stmt,args=s.db.execute.call_args.args
            self.assertIn("w5.term_day_proof",stmt)
            self.assertIn("w5.term_group_proof",stmt)
            self.assertEqual((args["cid"],args["gid"],args["release"]),("21","37",CTX["release_id"]))
        s.db.execute.side_effect=[SimpleNamespace(fetchone=lambda:(False,))]
        self.assertEqual(proofs(s,"21","37"),(set(),{}))

    def test_term_calendar_can_request_the_full_366_day_projection_only_on_daily_routes(self):
        def request(path,**q):
            return SimpleNamespace(url=SimpleNamespace(path=path),query_params=QueryParams(q))
        path="/api/v2/ads/groups/37/terms"
        first=TODAY-timedelta(days=365)
        for mode in ("daily","compare_daily"):
            q=parse(request(path,page_size=366,mode=mode,start_date=str(first),end_date=str(TODAY)))
            s=Session(MagicMock(),dict(CTX,first=first),ACCESS,q)
            self.assertEqual(len(s.dates),366)
        with self.assertRaises(HTTPException):
            parse(request(path,page_size=366,mode="group"))
        with self.assertRaises(HTTPException):
            parse(request(path,mode="daily",day_status="unknown"))
        with self.assertRaises(HTTPException):
            parse(request("/api/v2/ads/campaigns",mode="daily",page_size=366))
    def test_only_approved_batch_joins_on_each_domain_and_market(self):
        stmt=pinned("dm_search_term_daily","a.term")
        for key in ("p.domain='ads'","p.release_id=%(release)s","a.store_id=%(store)s",
                    "a.sid=%(sid)s","a.marketplace=%(market)s","a.batch_id=p.batch_id",
                    "a.pacific_date=p.pacific_date"):
            self.assertIn(key,stmt)

    def test_live_session_rejects_one_unapproved_sibling(self):
        s=session()
        s.db.execute.return_value=[(DAY,"21","37",[A,C],[A],True,"ready",True,2,1,Decimal(1),1,Decimal(2))]
        other=Session(s.db,CTX,ACCESS,s.q)
        self.assertEqual(other.links,{})
        self.assertRaises(HTTPException,other.group,"21","37")

    def test_collapsing_groups_never_adds_a_campaign_scope(self):
        s=session(child_asin=A)
        self.assertEqual(s.group("21","37"),{DAY})
        self.assertEqual(s.links[DAY,"21","37"].members,{A,B})
        self.assertEqual(s.links[DAY,"21","37"].selected,{A})
        s.blocked.add((DAY,"21"))
        with self.assertRaises(HTTPException):
            s.group("21","37",wide=True)

    def test_page_token_invalidated_by_republication_and_preference_edit(self):
        s=session()
        data=body(result(s,[{"field":1}]))
        edited=session(query_id=data["query_id"])
        edited.ctx=dict(CTX,preference_version=3)
        with self.assertRaises(HTTPException) as denied:
            result(edited,[])
        self.assertEqual(denied.exception.status_code,409)
        edited.ctx=dict(CTX,release_id=1500000002)
        with self.assertRaises(HTTPException):
            result(edited,[])

    def test_timeline_is_sql_paged_with_verified_scopes_and_fold_count(self):
        s=session()
        s.db.execute.return_value=SimpleNamespace(fetchall=lambda:[
            (DAY,AT,"改竞价","网页","bid","fixture","1.4","1.5",2,"key",28)])
        data=body(timeline(s,"21","37"))
        stmt,params=s.db.execute.call_args.args
        self.assertIn("w5.dwd_ad_config_change_log",stmt)
        self.assertIn("LIMIT %(limit)s OFFSET %(offset)s",stmt)
        self.assertEqual((params["limit"],params["offset"],data["total"]),(20,0,28))
        self.assertTrue(data["items"][0]["is_dedup_folded"])
        self.assertEqual(data["items"][0]["raw_log_count"],2)
        self.assertEqual(data["items"][0]["after"],"1.5")

    def test_sp_placement_read_accepts_explicit_windows_only(self):
        db=MagicMock()
        db.execute.return_value=[(DAY,"top",4,2,Decimal("1.5"),None,None)]
        (_,_,row),=observations(db,CTX,"21",1,DAY,DAY)
        self.assertIsNone(row["sales"])
        self.assertEqual(db.execute.call_args.args[1]["part"],1)
        with self.assertRaises(ValueError):
            list(observations(db,CTX,"21",5,DAY,DAY))

    def test_placement_page_keeps_weighted_rates_and_unknowns(self):
        s=session()
        s.db.execute.side_effect=[[(DAY,"21","test","ENABLED","AUTO",20,None,None,{},{"top":30})],
                                  [(DAY,"TOP OF SEARCH ON-AMAZON",100,2,Decimal(2),1,Decimal(10)),
                                   (DAY,"DETAIL PAGE ON-AMAZON",50,6,Decimal(2),3,Decimal(30))]]
        d=body(placements(s,"21","37"))
        self.assertEqual(d["page_size"],20)
        self.assertEqual(d["total"],2)
        self.assertEqual(Decimal(d["summary"]["acos"]),10)
        self.assertEqual(next(i["bid_modifier_pct"] for i in d["items"] if i["code"]=="top"),30)

    def test_empty_hour_missing_and_true_zero_are_not_interchangeable(self):
        s=session()
        s.db.execute.side_effect=[[(DAY,6,0,0,Decimal(0),0,Decimal(0))],[],[]]
        data=body(hourly(s,"21","37"))
        self.assertEqual(len(data["items"]),24)
        self.assertIsNone(data["items"][5]["spend"])
        self.assertEqual(Decimal(data["items"][6]["spend"]),0)
        self.assertEqual(data["budget"],[])

    def test_negative_impression_group_has_no_partial_metrics(self):
        s=session()
        s.db.execute.side_effect=[[],[(DAY,"negative_impressions")],[]]
        data=body(hourly(s,"21","37"))
        self.assertIn("领星曝光数据异常，待核实",data["note"])
        self.assertEqual(data["hour_issue"],"negative_impressions")
        self.assertTrue(all(r["impressions"] is None and r["spend"] is None for r in data["items"]))

    def test_only_published_underlying_ad_queries_contribute_to_terms(self):
        s=session()
        s.db.execute.side_effect=[
            [(DAY,"21","37","fixture","exact","fixture",12,3,Decimal("2"),1,Decimal("10")),
             (DAY,"21","75","other","exact","sibling",20,4,Decimal("20"),1,Decimal("20"))],
            MagicMock(),
            [(DAY,"21","37","Verified group","Verified campaign"),
             (DAY,"21","75","Unrelated group","Unrelated campaign")]]
        d=body(terms(s,"21","37"))
        self.assertEqual(d["total"],1)
        self.assertEqual(d["items"][0]["term"],"fixture")
        self.assertEqual(d["items"][0]["group_name"],"Verified group")
        self.assertEqual(d["items"][0]["campaign_name"],"Verified campaign")

    def test_negative_campaign_excluded_from_partial_scope(self):
        s=session()
        s.blocked.add((DAY,"21"))
        s.db.execute.return_value=[(DAY,"campaign","forbidden",None,"item","source",None,None,AT),
                                   (DAY,"group","retained",None,"item","source",None,None,AT)]
        d=body(negatives(s,"21","37"))
        self.assertEqual([i["text"] for i in d["items"]],["retained"])

    def test_fixture_rejects_business_port_and_remote_db(self):
        for args in (("ruiyi",5432,None),("test_fake",5432,None),("test_fake",55471,None),
                     ("test_fake",58919,"127.0.0.1")):
            db=MagicMock()
            db.execute.return_value.fetchone.return_value=args
            self.assertRaises(RuntimeError,seed,db,{})
            self.assertEqual(db.execute.call_count,1)
