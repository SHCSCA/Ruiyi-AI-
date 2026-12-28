"""PC setup drill-down via the actual GET adapter; synthetic in-memory evidence only."""
from contextlib import nullcontext
from datetime import date,timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from v6_ad_routes import Batch,PRODUCT
from v6_deployment import DATABASE
import v6_focus as focus
import v6_focus_settings as settings
from v6_metrics import PT,bounds
from v6_release import manifest_hash
from v6_store import canonical,digest,scope_of


PATH="/api/v2/ads/focus-settings"
PARENT="B0QA000018"
CHILD="B0QA000014"
FOREIGN="B0ZZZZZZZZ"
SHOP,SID,PROFILE=SCOPE=("GOTONOVO-US",37,"99887766554433221100")
CID,GID="9800000000000000100","9800000000000000200"
DAY=date(2026,12,20)
PRIOR=DAY-timedelta(days=1)
STAMP=bounds(DAY)[0]+timedelta(hours=7,seconds=12)
EARLIER=STAMP-timedelta(minutes=7)
RELEASE=focus.MIN_RELEASE+22
Q=dict(store_id=SHOP,release_id=RELEASE,ad_type="SP",campaign_id=CID,ad_group_id=GID,
       start_date=str(PRIOR),end_date=str(PRIOR),parent_asin=PARENT,child_asin=CHILD)
BIDDING=canonical(dict(strategy="manual",adjustments=[
    dict(predicate="placementProductPage",percentage=50),dict(predicate="placementTop",percentage=0)]))


def row(**changes):
    return dict(dict(profile_id=int(PROFILE),campaign_id=int(CID),ad_group_id=int(GID),
                     state="enabled",serving_status="ELIGIBLE"),**changes)


class Settings(TestCase):
    def setUp(self):
        self.enterContext(patch.object(focus,"active",return_value=True))
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(settings,"bound",return_value=SCOPE))
        self.ctx=dict(store_id=SHOP,sid=SID,scope_id=focus.data_scope(SID),stage="preview",release_kind="focus",
                      release_id=RELEASE,first=PRIOR,last=DAY,published=STAMP+timedelta(seconds=4),
                      batches={d:digest(str(d)) for d in (DAY,PRIOR)})
        self.ctx["manifest_sha256"]=manifest_hash("preview",SHOP,self.ctx["scope_id"],self.ctx["batches"])
        self.enterContext(patch.object(settings,"current",return_value=self.ctx))
        self.members={(DAY,a):p for p in focus.PARENTS for a in focus.members(p)}
        self.membership=self.enterContext(patch.object(settings,"_members",side_effect=lambda *a:(self.members,{})))
        self.link={(PRIOR,CID,GID):([CHILD],[CHILD])}
        self.refs={PRIOR:Batch(PRIOR,PRODUCT,"","captured",batch_id=digest("ad"),scope_id=digest("scope"),
                                     received_at=STAMP,first_received_at=STAMP,rows=2,source="response")}
        self.extra={}
        self.links=self.enterContext(patch.object(settings,"focus_links",side_effect=self.report))
        self.calls=[]
        self.data={
            48:[dict(profile_id=int(PROFILE),campaign_id=int(CID),daily_budget=Decimal("21.051"),
                     bidding=BIDDING,premium_bid_adjustment=1,state="enabled",serving_status="CAMPAIGN_STATUS_ENABLED",
                     targeting_type="manual",user_name="not in public output",portfolio_id=909090)],
            49:[row(default_bid=0)],
            50:[row(asin=CHILD,ad_id=21,sku="private sku"),row(asin=CHILD,ad_id=22,state="paused")],
            51:[row(keyword_text="  shower  ",keyword_id=1234,match_type="broad",bid=None),
                row(keyword_text="second keyword",keyword_id=1235,match_type="phrase",bid=Decimal("0.3210"))],
            52:[row(target_id=991,expression_type="manual",expression=canonical([dict(type="asinSameAs",value=FOREIGN)]),
                    resolved_expression=canonical([dict(type="asinSameAs",value=FOREIGN)]),bid="0.00"),
                row(target_id=992,expression_type="auto",expression=canonical([dict(type="queryHighRelMatches")]),
                    resolved_expression="[]",bid=None)],
        }
        self.at={i:STAMP for i in self.data}
        self.missing=set()
        self.broken=set()
        self.source={i:"response" for i in self.data}
        self.info=SimpleNamespace(dbname=DATABASE)
        self.enterContext(patch.object(settings,"connect",return_value=nullcontext(self)))
        app=FastAPI()
        app.include_router(settings.router)
        self.client=TestClient(app)

    def transaction(self):
        return nullcontext()

    def report(self,db,ctx,profile,dates,opts,*,campaign_wide):
        self.assertEqual((db,ctx,profile,dates,opts.profile_id),(self,self.ctx,PROFILE,[PRIOR],PROFILE))
        return self.link,self.refs,self.extra

    def execute(self,sql,args=None):
        if sql.startswith("SET TRANSACTION"):
            self.assertIn("REPEATABLE READ READ ONLY",sql)
            self.calls.append("snapshot")
            return
        if "SELECT b.endpoint,b.batch_id,b.scope" in sql:
            self.assertEqual(args[:2],SCOPE[:2])
            self.assertEqual(args[3:],(self.ctx["published"],self.ctx["published"],PROFILE,PROFILE))
            rows=[]
            for ep,items in self.data.items():
                path=settings.campaigns.PATHS[ep]
                if ep in self.missing or path not in args[2]:
                    continue
                scope=dict(scope_of(path,{"sid":SID}),profile_id=PROFILE)
                rows.append((path,digest(str(ep)),scope,digest(canonical(scope)),None,self.at[ep],"lx-ads/3.0.0",
                             self.source[ep],"captured" if items else "empty",1,len(items),len(items),True))
            return SimpleNamespace(fetchall=lambda:rows)
        if "WITH chosen AS" in sql:
            rows=[]
            for i,items in self.data.items():
                if digest(str(i)) in args[1]:
                    n=len(items)
                    rows.append((digest(str(i)),1,dict(sid=SID,offset=0),n,n,n,n,i not in self.broken,self.at[i]))
            return SimpleNamespace(fetchall=lambda:rows)
        self.assertEqual(sql,settings._ROWS)
        ep=next(i for i in self.data if digest(str(i))==args["batch"])
        self.calls.append(ep)
        self.assertEqual(args["campaign"],CID)
        self.assertEqual(args["roster"],ep==50)
        self.assertEqual(args["whole"],ep in (48,50))
        self.assertNotIn("asin",sql.lower())
        items=self.data[ep]
        return [(1,j,len(items),self.at[ep],canonical(w)) for j,w in enumerate(items,1)]

    def get(self,**changes):
        params={k:v for k,v in {**Q,**changes}.items() if v is not None}
        return self.client.get(PATH,params=params)

    def payload(self,**changes):
        response=self.get(**changes)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"no-store")
        return response.json()

    def test_timing_click_must_match_authorized_settings_evidence(self):
        self.assertEqual(self.get(include_timing="1").status_code,422)
        data=self.payload()
        self.assertNotIn("timing_binding",data)
        stamp=STAMP-timedelta(days=1)
        moment=stamp.astimezone(PT).isoformat(timespec="seconds")
        seen=dict(observed_at=moment,templates=[dict(name="Weekend",status=1,template_type=2,
                  timezone=PT.key,start_date=None,end_date=None,base_budget="20.0000",private="private-key")])
        original=self.execute
        def sql(statement,params=None):
            if statement!=settings._TEMPLATE_DAY:return original(statement,params)
            self.assertEqual(params,(*SCOPE,PRIOR,PRIOR,self.ctx["published"],CID))
            return SimpleNamespace(fetchall=lambda:[(PRIOR,digest("verified-clock"),stamp)])
        with patch.object(self,"execute",side_effect=sql),patch("v6_focus_timing._read",return_value=dict(observations=[seen])) as read:
            self.assertEqual(self.get(include_timing=1,evidence_id="f"*64).status_code,409)
            read.assert_not_called()
            v=self.payload(include_timing=1,evidence_id=data["evidence_id"])
            self.assertEqual(v["evidence_id"],data["evidence_id"])
            binding=v["timing_binding"]
            self.assertEqual(binding["templates"][0]["base_budget"],"20.0000")
            self.assertIsNone(binding["rule_definition"])
            self.assertNotIn("private-key",str(v))
            read.assert_called_once_with(self,SCOPE,CID,PRIOR,self.ctx["published"])
            seen["observed_at"]=STAMP.astimezone(PT).isoformat(timespec="seconds")
            self.assertEqual(self.get(include_timing=1,evidence_id=data["evidence_id"]).status_code,503)
        self.data[50][1].update(asin=FOREIGN,ad_group_id=1919,state="archived")
        restricted=self.payload()
        self.assertFalse(restricted["campaign_access"])
        self.assertEqual(self.get(include_timing=1,evidence_id=restricted["evidence_id"]).status_code,403)

    def test_snapshot_in_its_own_day_preserves_null_zero_money_types_and_product_boundaries(self):
        data=self.payload()
        self.assertTrue(data["outside_period"])
        self.assertEqual(data["snapshot_date"],str(DAY))
        self.assertEqual((data["group_access"],data["campaign_access"],data["status"]),(True,True,"ready"))
        self.assertEqual(data["basis"],"snapshot")
        self.assertIsNone(data["rule_definition"])
        self.assertEqual(data["campaign"]["daily_budget"],"21.051")
        self.assertEqual(data["campaign"]["premium_bid_adjustment"],"1")
        self.assertEqual([p["percentage"] for p in data["campaign"]["placement_adjustments"]],["50","0"])
        self.assertEqual(data["campaign"]["strategy"],"manual")
        self.assertEqual(data["group"]["default_bid"],"0")
        self.assertEqual([item["bid"] for item in data["items"]],[None,"0.3210","0.00",None])
        self.assertEqual(data["items"][0]["text"],"  shower  ")
        self.assertEqual(data["items"][2]["text"],"asinSameAs = [受限商品]")
        self.assertEqual(data["items"][3]["text"],"queryHighRelMatches")
        self.assertEqual(data["items"][0]["observed_at"],STAMP.astimezone(PT).isoformat())
        self.assertEqual([r["endpoint_id"] for r in data["coverage"]],[48,49,50,51,52])
        self.assertEqual(self.calls,["snapshot",50,48,49,51,52])
        for forbidden in (PROFILE,FOREIGN,"909090","user_name","profile_id","private sku","not in public output"):
            self.assertNotIn(forbidden,str(data))
        self.assertEqual(self.membership.call_args.args[-2:],(DAY,DAY))
        self.assertEqual(self.payload(profile_id=PROFILE),data)

    def test_mixed_sibling_only_authorizes_own_group_but_unknown_in_same_group_blocks_all(self):
        for unknown in (FOREIGN,None):
            self.data[50][1].update(asin=unknown,ad_group_id=1919,state="archived")
            self.calls.clear()
            result=self.payload()
            self.assertEqual((result["status"],result["group_access"],result["campaign_access"]),("partial",True,False))
            self.assertIsNone(result["campaign"])
            self.assertEqual(result["coverage"][0],dict(endpoint_id=48,state="restricted",observed_at=None))
            self.assertNotIn(48,self.calls)
            self.assertNotIn("21.051",str(result))
            self.data[50][1]["ad_group_id"]=int(GID)
            self.calls.clear()
            blocked=self.payload()
            self.assertEqual((blocked["reason"],blocked["items"],blocked["total"]),("ownership_unverified",[],0))
            self.assertFalse(blocked["campaign_access"] or blocked["group_access"])
            self.assertEqual(self.calls,["snapshot",50])
            self.assertIsNone(blocked["snapshot_date"])

    def test_campaign_wide_request_never_returns_group_settings_or_cross_campaign_shares(self):
        data=self.payload(ad_group_id=None)
        self.assertTrue(data["campaign_access"])
        self.assertFalse(data["group_access"])
        self.assertIsNone(data["ad_group_id"])
        self.assertIsNone(data["group"])
        self.assertEqual((data["items"],data["total"],len(data["coverage"])),([],0,2))
        self.assertEqual(self.calls,["snapshot",50,48])
        self.data[50][1].update(asin=None,ad_group_id=45)
        denied=self.payload(ad_group_id=None)
        self.assertEqual(denied["status"],"unavailable")
        self.assertIsNone(denied["campaign"])

    def test_period_proof_remains_mandatory_even_if_all_configurations_are_valid(self):
        self.link.clear()
        self.assertEqual(self.get().status_code,403)
        self.assertEqual(self.calls,["snapshot"])
        self.assertFalse(self.membership.called)
        self.assertEqual([x.kwargs["campaign_wide"] for x in self.links.call_args_list],[True,False])
        self.links.side_effect=lambda *a,**k:({} if k["campaign_wide"] else {(PRIOR,CID,GID):([CHILD],[CHILD])},
                                              self.refs,{})
        out=self.payload()
        self.assertFalse(out["campaign_access"])
        self.assertTrue(out["group_access"])
        self.assertIsNone(out["campaign"])

    def test_no_later_or_targeted_roster_can_unlock_the_snapshot(self):
        self.refs[PRIOR]=Batch(PRIOR,PRODUCT,"")
        self.extra[PRIOR]=dict(row_count=3,capture_id=digest("a"),manifest_sha256=digest("b"),
                              first_seen=STAMP,last_seen=STAMP)
        self.assertTrue(self.payload()["campaign_access"])
        self.extra[PRIOR]["last_seen"]=STAMP+timedelta(seconds=8)
        self.assertEqual(self.get().status_code,403)
        self.extra[PRIOR].update(last_seen=STAMP,targeted_children=1)
        self.assertEqual(self.get().status_code,503)

    def test_stale_incomplete_extracted_and_empty_are_separate(self):
        self.at[48]-=timedelta(days=1)
        self.broken.add(49)
        self.source[51]="extracted"
        self.data[52]=[]
        data=self.payload()
        self.assertEqual([r["state"] for r in data["coverage"]],["outdated","unverified","captured","unverified","empty"])
        self.assertEqual(data["status"],"partial")
        self.assertIsNone(data["campaign"])
        self.assertIsNone(data["group"])
        self.assertEqual(data["items"],[])
        self.source[51]="response"
        self.assertEqual(self.payload()["total"],2)
        self.missing.add(50)
        self.assertEqual(self.payload()["reason"],"snapshot_missing")
        self.missing.clear()
        self.broken.add(50)
        self.assertEqual(self.payload()["reason"],"snapshot_unverified")
        self.broken.clear()
        self.at[50]+=timedelta(minutes=1)
        self.assertEqual(self.payload()["reason"],"snapshot_unverified")

    def test_duplicate_or_cross_account_rows_and_invalid_amounts_do_not_escape(self):
        self.data[51][0]["keyword_id"]=1235
        self.data[49][0]["profile_id"]=501
        self.data[48][0]["bidding"]='{"strategy":"bad","strategy":"manual"}'
        out=self.payload()
        self.assertEqual([c["state"] for c in out["coverage"]],["unverified","unverified","captured","unverified","captured"])
        self.assertEqual(out["total"],2)
        self.data[52][0]["bid"]="-1.11"
        self.assertEqual(self.payload()["items"],[])
        self.data[50][1]["ad_id"]=21
        self.assertEqual(self.payload()["reason"],"snapshot_unverified")
        self.data[50][1].update(ad_id=22,campaign_id=914)
        self.assertEqual(self.payload()["reason"],"snapshot_unverified")

    def test_page_pin_includes_selection_and_configuration(self):
        first=self.payload(page_size=2)
        pin=first["evidence_id"]
        self.assertTrue(first["has_more"])
        self.assertRegex(pin,r"^[a-f0-9]{64}$")
        second=self.payload(page=2,page_size=2,evidence_id=pin)
        self.assertFalse(second["has_more"])
        self.assertEqual([x["kind"] for x in second["items"]],["target","target"])
        self.assertEqual(self.get(page=2,page_size=2).status_code,422)
        self.assertEqual(self.get(page=2,page_size=1,evidence_id=pin).status_code,409)
        self.data[51][1]["bid"]=Decimal("9.001")
        self.assertEqual(self.get(page=2,page_size=2,evidence_id=pin).status_code,409)

    def test_foreign_query_scope_or_release_never_reads_private_snapshots(self):
        for params,code in [(dict(store_id="other"),403),(dict(child_asin=FOREIGN),403),
                            (dict(profile_id="123"),403),(dict(ad_type="SB"),422),(dict(unassigned="true"),422),
                            (dict(parent_asin=None,child_asin=None),403),(dict(page_size=0),422),
                            (dict(start_date=str(PRIOR-timedelta(days=1))),409),(dict(campaign_access="true"),422)]:
            self.assertEqual(self.get(**params).status_code,code)
        self.assertEqual(self.client.get(PATH,params=[*Q.items(),("campaign_id",CID)]).status_code,422)
        self.ctx["manifest_sha256"]=digest("drift")
        self.assertEqual(self.get().status_code,503)
        self.assertFalse(self.links.called)
        self.assertFalse(self.membership.called)
