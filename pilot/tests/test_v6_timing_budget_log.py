"""Offline route and authorization tests for a dated template's campaign log."""
from contextlib import nullcontext
from copy import deepcopy
from datetime import timedelta
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import test_v6_focus_settings as sample
import v6_ad_routes as ads
import v6_focus as focus
import v6_timing_budget_log as service
from v6_metrics import InvalidEvidence, PT, bounds
from v6_release import manifest_hash
from v6_store import digest


DAY=sample.DAY
DAY_STEP=timedelta(days=1)
START=DAY-6*DAY_STEP
OBS=START-DAY_STEP
PERIOD=[DAY-n*DAY_STEP for n in range(7)]
PARENT=sample.PARENT
OTHER=next(p for p in sorted(focus.PARENTS) if p!=PARENT)
IDS=["10000000000000001","10000000000000002","9"]
KEY=digest("example template")
ARGS=dict(store_id=sample.SHOP,release_id=str(sample.RELEASE),observed_day=str(OBS),
          start_date=str(START),end_date=str(DAY),template_key=KEY,campaign_ids=",".join(IDS))
URL="/api/v2/ads/timing-budget-log"


def local(at):
    return at.astimezone(PT).isoformat(timespec="seconds")


def campaign(cid,parents):
    return dict(campaign_id=cid,parents=sorted(parents),observed_at=local(bounds(OBS)[0]),
                children=sorted(min(focus.members(p)) for p in parents),
                daily_budget="99",base_budget="300",campaign_name="private-label")


def template(key,items):
    return dict(template_key=key,name="duplicate name",timezone=PT.key,template_type=2,
                is_valid=1,status=1,campaigns=items)


class BudgetLog(TestCase):
    def setUp(self):
        self.db=MagicMock()
        self.db.info.dbname=service.DATABASE
        self.db.transaction.side_effect=lambda:nullcontext()
        self.conn=self.enterContext(patch.object(service,"connect",return_value=nullcontext(self.db)))
        self.enterContext(patch.object(focus,"independent",return_value=True))
        self.enterContext(patch.object(service,"bound",return_value=sample.SCOPE))
        self.ctx=dict(store_id=sample.SHOP,sid=sample.SID,release_id=sample.RELEASE,
                      release_kind="focus",scope_id=focus.data_scope(sample.SID),stage="preview",
                      published=sample.STAMP,intraday=True,first=OBS,last=DAY,
                      batches={d:digest(str(d)) for d in [*PERIOD,OBS]})
        self.ctx["manifest_sha256"]=manifest_hash("preview",sample.SHOP,self.ctx["scope_id"],self.ctx["batches"])
        self.current=self.enterContext(patch.object(service,"current",return_value=self.ctx))
        self.parents=[campaign(IDS[0],[PARENT]),campaign(IDS[1],[PARENT,OTHER]),campaign(IDS[2],[OTHER])]
        self.data=dict(store_id=sample.SHOP,release_id=sample.RELEASE,day=DAY,published_at=sample.STAMP,
                       requested_day=OBS,observed_day=OBS,status="ready",stage="preview",currency="USD",
                       timezone=PT.key,basis="observed_bindings",rule_definition=None,
                       templates=[template(KEY,self.parents),template(digest("another"),[campaign("53",[PARENT])])])
        self.roster=self.enterContext(patch.object(service.roster,"read",return_value=self.data))
        self.active=self.enterContext(patch.object(service.directory,"_active",side_effect=self.activity))
        self.logs=self.enterContext(patch.object(service.ledger,"read",side_effect=self.log))
        self.reject=self.enterContext(patch.object(service,"attach",side_effect=self.attach))
        app=FastAPI()
        app.include_router(service.router)
        self.client=self.enterContext(TestClient(app))

    def activity(self,db,ctx,q,ids):
        self.assertIs(db,self.db)
        self.assertIs(ctx,self.ctx)
        self.assertEqual((q.store_id,q.profile_id,q.ad_type,q.campaign_id,q.ad_group_id,q.category),
                         (sample.SHOP,sample.PROFILE,"SP",None,None,"ALL"))
        self.assertEqual((q.start_date,q.end_date),(START,DAY))
        if q.parent_asin==PARENT:
            self.assertEqual(ids,set(IDS[:2]))
            return {IDS[0]:{DAY,START},IDS[1]:{DAY,START}}
        self.assertEqual((q.parent_asin,ids),(OTHER,set(IDS[1:])))
        return {IDS[1]:{START,START+DAY_STEP}}

    def log(self,db,ctx,scope,cid,approved,*,include_states):
        self.assertIs(include_states,True)
        self.assertEqual(scope,sample.SCOPE)
        self.assertEqual(approved,{DAY,START} if cid==IDS[0] else {DAY,START,START+DAY_STEP})
        self.assertNotEqual(cid,IDS[2])
        result={DAY:service.ledger._blank("missing"),START:dict(status="received",
                received_at=local(bounds(START)[1]),events=[dict(at=local(bounds(START)[0]),origin="schedule",
                before="1.00",after="20.0001",changed=True,raw="private")],ids=["private"])}
        if cid==IDS[1]:
            result[START]["state_events"]=[dict(at=local(bounds(START)[0]),origin="manual",
                                               before="enabled",after="paused",raw="private")]
            result[START+DAY_STEP]=dict(status="empty",received_at=local(bounds(START+DAY_STEP)[1]),events=[])
        return result

    def attach(self,db,ctx,profile,parts):
        self.assertEqual(profile,sample.PROFILE)
        self.assertEqual(set(parts),{(d,"campaigns") for d in (DAY,START,START+DAY_STEP)})
        base=dict(code=102,reason="parameter",page=1)
        parts[DAY,"campaigns"]["rejection"]=dict(base,at=sample.STAMP)
        parts[START,"campaigns"]["latest_failed_refresh"]=dict(base,at=bounds(START)[1]+timedelta(seconds=1))

    def test_one_exact_roster_and_one_parent_proof_per_scope(self):
        reply=self.client.get(URL,params=ARGS)
        self.assertEqual(reply.status_code,200,reply.text)
        self.assertEqual(reply.headers["cache-control"],"no-store")
        self.db.execute.assert_called_once_with("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        self.roster.assert_called_once_with(self.db,self.ctx,OBS)
        self.assertEqual(self.active.call_count,2)
        self.assertEqual(self.logs.call_count,2)
        self.assertEqual(self.reject.call_count,1)
        d=reply.json()
        self.assertEqual(set(d),{"store_id","release_id","stage","published_at","timezone","currency",
                                 "observed_day","template_key","start_date","end_date","items"})
        self.assertEqual((d["observed_day"],d["template_key"],d["published_at"]),(str(OBS),KEY,local(sample.STAMP)))
        self.assertEqual([item["campaign_id"] for item in d["items"]],IDS)
        for i,item in enumerate(d["items"]):
            self.assertEqual([v["day"] for v in item["days"]],list(map(str,PERIOD)))
            self.assertEqual([v["intraday"] for v in item["days"]],[True]+[False]*6)
            if i==2:
                self.assertTrue(all(r["log"]==service.ledger._blank("restricted") for r in item["days"]))
                continue
            today=item["days"][0]["log"]
            self.assertEqual((today["status"],today["rejection"]["code"]),("missing",102))
            closed=item["days"][-1]["log"]
            self.assertEqual((closed["status"],closed["events"][0]["after"]),("received","20.0001"))
            if i:
                self.assertEqual(closed["state_events"],[dict(at=local(bounds(START)[0]),origin="manual",
                                                               before="enabled",after="paused")])
            else:
                self.assertNotIn("state_events",closed)
            self.assertIn("latest_failed_refresh",closed)
            self.assertEqual(item["days"][-2]["log"]["status"],"empty" if i else "restricted")
        for value in ("private","base_budget","daily_budget","profile_id",sample.PROFILE,PARENT,OTHER):
            self.assertNotIn(value,reply.text)

    def test_unsupported_parameters_do_not_open_a_database_transaction(self):
        for key in ARGS:
            opts={k:v for k,v in ARGS.items() if k!=key}
            self.assertEqual(self.client.get(URL,params=opts).status_code,422)
            self.assertEqual(self.client.get(URL,params=[*ARGS.items(),(key,ARGS[key])]).status_code,422)
        invalid=("","9,10","11,11","1, 2","21,","0","001","-1","1"*32,"１２",
                 ",".join(sorted(str(i) for i in range(1,22))))
        for raw in invalid:
            self.assertEqual(self.client.get(URL,params=dict(ARGS,campaign_ids=raw)).status_code,422)
        for opts in (dict(template_key=KEY.upper()),dict(template_key="1"*63),dict(release_id="0"+ARGS["release_id"]),
                     dict(child_asin=sample.CHILD),dict(start_date=str(OBS)),dict(end_date=str(OBS)),
                     dict(start_date="20261214"),dict(end_date="2026-12-20T00:00:00"),
                     dict(observed_day="20261213"),dict(observed_day="2026-02-30")):
            self.assertEqual(self.client.get(URL,params=dict(ARGS,**opts)).status_code,422,opts)
        self.assertEqual(self.client.post(URL,params=ARGS).status_code,405)
        self.assertEqual(self.client.get(URL,params=dict(ARGS,store_id="other")).status_code,403)
        with patch.object(focus,"independent",return_value=False):
            self.assertEqual(self.client.get(URL,params=ARGS).status_code,403)
        self.conn.assert_not_called()

    def test_foreign_or_repeated_binding_cannot_leak_any_campaign(self):
        for opts in (dict(campaign_ids="53"),dict(campaign_ids="53,9"),dict(campaign_ids=sample.PROFILE),
                     dict(template_key=digest("another")),dict(observed_day=str(START))):
            self.assertEqual(self.client.get(URL,params=dict(ARGS,**opts)).status_code,403)
        for modify in (lambda d:d.update(status="unavailable",templates=[]),
                       lambda d:d.update(release_id=d["release_id"]-1),
                       lambda d:d.update(observed_day=START),
                       lambda d:d["templates"][1]["campaigns"].append(self.parents[0]),
                       lambda d:d["templates"][0].update(is_valid=0),
                       lambda d:d["templates"][0]["campaigns"][0].update(children=[sample.FOREIGN]),
                       lambda d:d["templates"][0]["campaigns"][0].update(parents=[OTHER]),
                       lambda d:d["templates"][0]["campaigns"][0].update(observed_at=local(sample.STAMP))):
            data=deepcopy(self.data)
            modify(data)
            self.roster.return_value=data
            r=self.client.get(URL,params=ARGS)
            self.assertEqual(r.status_code,403,r.text)
            self.assertNotIn("private",r.text)
        self.active.assert_not_called()
        self.logs.assert_not_called()

    def test_unknown_or_unverified_dates_never_become_empty_events(self):
        self.logs.side_effect=InvalidEvidence("private")
        self.reject.side_effect=None
        r=self.client.get(URL,params=ARGS)
        self.assertEqual(r.status_code,200,r.text)
        items=r.json()["items"]
        self.assertEqual(items[0]["days"][0]["log"],service.ledger._blank("unverified"))
        self.assertEqual(items[2]["days"][0]["log"],service.ledger._blank("restricted"))
        self.assertNotIn("private",r.text)
        self.active.side_effect=None
        for invalid in ({"53":{DAY}},{IDS[1]:{OBS}}):
            self.active.return_value=invalid
            self.assertEqual(self.client.get(URL,params=ARGS).status_code,503)

    def test_drift_or_an_unavailable_release_never_falls_back_to_latest(self):
        for opts in (dict(observed_day=str(OBS-DAY_STEP)),dict(end_date=str(DAY+DAY_STEP),start_date=str(DAY))):
            self.assertEqual(self.client.get(URL,params=dict(ARGS,**opts)).status_code,409)
        with patch.dict(self.ctx,manifest_sha256=digest("other")):
            self.assertEqual(self.client.get(URL,params=ARGS).status_code,503)
        self.current.side_effect=InvalidEvidence("focus_release_unavailable")
        self.assertEqual(self.client.get(URL,params=ARGS).status_code,409)
        self.roster.assert_not_called()
        self.logs.assert_not_called()

    def test_exact_twenty_ids_on_one_day_and_no_grants(self):
        selected=sorted(str(600+i) for i in range(20))
        self.data["templates"]=[template(KEY,[campaign(cid,[PARENT]) for cid in selected])]
        self.active.side_effect=None
        self.active.return_value={}
        q=dict(ARGS,campaign_ids=",".join(selected),start_date=str(DAY))
        r=self.client.get(URL,params=q)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual([item["campaign_id"] for item in r.json()["items"]],selected)
        self.active.assert_called_once()
        self.logs.assert_not_called()
        self.reject.assert_not_called()

    def test_batch_lookup_only_shares_descriptors_inside_one_exact_snapshot(self):
        key=(DAY,ads.LOG,"campaigns")
        batch=ads.Batch(*key)
        fetch=self.enterContext(patch.object(ads,"_select_batches",return_value={key:batch}))
        def select(db=self.db,ctx=self.ctx,start=START,profile=sample.PROFILE,role=ads.LOG):
            return ads.select_batches(db,ctx,start,DAY,profile,[role])
        with ads.repeated_selection(self.db,self.ctx):
            first=select()
            first.clear()
            self.assertEqual(select(),{key:batch})
            self.assertEqual(fetch.call_count,1)
            for changes in (dict(db=MagicMock()),dict(ctx=dict(self.ctx)),dict(start=DAY),
                            dict(profile="707070"),dict(role=ads.PRODUCT)):
                select(**changes)
            self.assertEqual(fetch.call_count,6)
            with self.assertRaises(InvalidEvidence):
                with ads.repeated_selection(self.db,self.ctx):
                    select()
                    raise InvalidEvidence("abort_inner_read")
            self.assertEqual(select(),{key:batch})
            self.assertEqual(fetch.call_count,7)
        select()
        with ads.repeated_selection(self.db,self.ctx):
            select()
        self.assertEqual(fetch.call_count,9)

    def test_failed_evidence_is_not_reused_or_taken_from_another_read(self):
        fetch=self.enterContext(patch.object(ads,"_select_batches",side_effect=[InvalidEvidence("bad"),{},{}]))
        args=self.db,self.ctx,START,DAY,sample.PROFILE,[ads.LOG]
        with self.assertRaisesRegex(ValueError,"closed"):
            with ads.repeated_selection(self.db,self.ctx):
                with self.assertRaises(InvalidEvidence):
                    ads.select_batches(*args)
                self.assertEqual(ads.select_batches(*args),{})
                self.assertEqual(ads.select_batches(*args),{})
                raise ValueError("closed")
        self.assertEqual(ads.select_batches(*args),{})
        self.assertEqual(fetch.call_count,3)
