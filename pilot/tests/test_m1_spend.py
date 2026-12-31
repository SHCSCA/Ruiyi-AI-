"""No network or external database: signed-shaped raw pages, sealed coverage, real feed keys."""
from collections import defaultdict
from datetime import date, timedelta
import gzip
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from lx_collect_routes import Job
from m1_eval import decisions, Proofs
from m1_proof import Writer, _spend
from m1_rule import STORE, DAY, HOUR, Item, midnight
from m1_store import DEFAULTS, publish
from m1_spend_evidence import DATA, EMPTY, MISSING
from v6_store import digest, canonical, scope_of

DAY0 = date(2026, 12, 30)
START = midnight(DAY0) + timedelta(minutes=6)
CFG = dict(rules=dict(DEFAULTS, schedule=False), overrides=[])
SCOPE = (STORE, 42, "88")


class Catalog:
    def __init__(self, when=START, now=None):
        self.db = Mock()
        self.db.execute.side_effect = self.execute
        self.when = when
        self.day = when.astimezone(START.tzinfo).date()
        self.w = Writer(self.db, dict(store=STORE, sid=SCOPE[1], version=3, scope_id="pilot",
                         catalog="a"*64, day=self.day, closed=self.day-DAY, cut=when,
                         now=now or when), {"C1":"P1","C2":"P2"})
        self.w.head = {"11":dict(name="ad", parents=["P1"], state="ENABLED", budget=10, ad_type="SP")}
        self.w.spend_members = {"11":["C1"]}
        self.w.spend_portfolios = {"11":"1"}
        self.campaigns = [dict(campaign_id="11",ad_type="SP",parents=["P1"],asins=["C1"],
                          observed_day=str(self.day),status="ENABLED",daily_budget="10",portfolio_id="1",
                          groups=[dict(group_id="22",asins=["C1"],status="ENABLED")])]
        self.pages = {}
        self.headers = {}
        self.facts = []
        self.sp = []
        self.seals = [(True,)]
        self.contradiction = False
        self.mapping = {"1":"P1", "2":"P2"}
        self.totals = [("1",["P1"],0), ("2",["P2"],0)]
        self.originals = [dict(portfolio_id=k,day=str(self.day),spend="0") for k in self.mapping]
        self.signature = digest(canonical([list(SCOPE),"pilot",self.mapping]))
        self.raw(3, [])
        self.raw(48, [dict(profile_id=88,campaign_id=11,state="ENABLED",daily_budget=10,portfolio_id=1)])
        self.raw(50, [dict(profile_id=88,campaign_id=11,ad_group_id=22,ad_id=9,asin="C1")])

    def raw(self, i, rows):
        job=Job(i,SCOPE[1],str(self.day),SCOPE[2])
        params=job.request(1000,1,0,None)
        n=len(rows)
        body=canonical(dict(code=0,data=rows,total=n)).encode()
        zipped=gzip.compress(body)
        ref=digest("sample"+str(i))
        scope=scope_of(job.path,job.filters)
        scope["profile_id"]=SCOPE[2]
        self.headers[i]=[self.day,ref,job.path,digest(canonical(scope)),scope,42,"USD","v3",self.when,
                         "response","captured" if n else "empty",True,n,n,1,False]
        self.pages[ref]=[1,params,digest(canonical(params)),n,n,self.when,digest(body),zipped,
                         bytes.fromhex(digest(zipped))]
        self.w.receipts=[r for r in self.w.receipts if r["endpoint"]!=i]
        self.w.receipts.append(dict(day=str(self.day),endpoint=i,source="v6",observed_at=self.when.isoformat(),
                               proof=ref,body_sha256=[digest(body)]))

    def real_row(self, amount=0):
        self.facts=[["11",amount,0,0,10,"ENABLED",["P1"],"",""]]
        self.sp=[dict(day=str(self.day),ad_type="SP",campaign_id="11",spend=str(amount),
                      clicks=0,impressions=0)]
        self.raw(3,[dict(report_date=str(self.day),profile_id=88,campaign_id=11,impressions=0,clicks=0,cost=amount)])

    def execute(self, sql, args):
        cur=Mock()
        if "FROM w5.ad_channel_coverage" in sql:
            cur.fetchall.return_value=self.seals
        elif "FROM w5.ad_channel_day a LEFT" in sql:
            cur.fetchall.return_value=self.facts
        elif "SELECT EXISTS" in sql:
            cur.fetchone.return_value=(self.contradiction,)
        elif "FROM w5.ad_catalog_receipt" in sql:
            cur.fetchone.return_value=(self.mapping,dict.fromkeys(self.mapping),self.signature,
                                       self.sp,self.originals,self.campaigns)
        elif "FROM w5.ad_portfolio_day" in sql:
            cur.fetchall.return_value=self.totals
        elif "FROM v6.sys_batch" in sql:
            if "batch_id=ANY" in sql:
                return [h for h in self.headers.values() if h[2]==args[-2] or h[1] in args[-1]]
            return list(self.headers.values())
        elif "FROM v6.ods_response" in sql:
            return [self.pages[args[0]]]
        else:
            raise AssertionError(sql)
        return cur

    def assess(self):
        with patch("v6_lingxing_pg.bound",return_value=SCOPE),patch("w9_source_live.Relay.fetch",
                side_effect=AssertionError("network attempt")):
            covered=_spend(self.w)
        return dict(self.w.spend, covered=covered, directory=bool(self.w.head))

    def source(self,head,*,at=None,active=None):
        return SimpleNamespace(today=self.day,now=at or self.w.now,parents=self.w.parents,
             rows=defaultdict(list),checks=[],meta=lambda d:{"heads":self.w.head},
             item=lambda d,cid,h:Item(d,h["parents"],"产品","活动",dict(campaign_id=cid,ad_type="SP")),
             get=lambda kind,d,k:head if kind=="head" else {},samples=lambda d:active or {})

    def signals(self,head,*,at=None,active=None):
        return list(decisions(self.source(head,at=at,active=active), self.day, CFG, []))

    def projected(self,head,reader=Proofs,at=None):
        # The same JSON serialization, reader and sample grouping as the projector.
        self.w.put("directory","ads",self.day,dict(heads=self.w.head))
        self.w.put("head","current",self.day,dict(head,version_tag="m1.1"))
        rows=[(kind,key,day,when,parents,ref,json.loads(body))
              for _,kind,key,day,when,parents,ref,body,_ in self.w.items]
        db=Mock()
        db.execute.return_value.fetchall.return_value=sorted(rows,key=lambda r:(r[3],r[5]),reverse=True)
        return reader(db,at or self.w.now,1)


def legacy_check(reader, decide):
    c=Catalog()
    head=c.assess()
    old=c.projected(head,reader)
    feed,=list(decide(old,c.day,CFG,[]))
    current,=c.signals(head)
    assert feed["key"]==current["key"] and feed["verdict"]=="waiting"
    assert not old.samples(c.day) and current["verdict"]=="normal"
    c=Catalog()
    c.real_row(11)
    previous=START-timedelta(minutes=1)
    c.w.put("spend","SP",c.day,dict(rows={"11":[10,0,0,10,"ENABLED",["P1"]]},
            setting_at=previous.isoformat(),setting_digest="a"*64),proof="b"*64,at=previous)
    head=c.assess()
    assert head["spend_status"]==DATA and head["covered"]
    # Re-evaluation beyond the empty receipt TTL must preserve actual alerts.
    old=c.projected(head,reader,START+3*HOUR)
    observed=list(decide(old,c.day,CFG,[]))
    assert any(s["rule"]=="spend" and s["severity"]=="P0" and s["verdict"]=="hit" for s in observed)
    assert observed==list(decisions(old,c.day,CFG,[]))
    return dict(old_empty=feed["verdict"],current_empty=current["verdict"],same_key=True,same_real_p0=True)


class Empty(TestCase):
    def test_confirmed_empty_keeps_compatibility_and_creates_no_campaign_sample(self):
        c=Catalog()
        head=c.assess()
        self.assertEqual((head["spend_status"],head["covered"],c.w.items),(EMPTY,False,[]))
        self.assertEqual(head["scoped_counts"],dict(campaigns=1,native=0,normalized=0,joined=0))
        feed,=c.signals(head)
        self.assertEqual((feed["rule"],feed["verdict"]),("spend_feed","normal"))
        self.assertIn("$0.00",feed["reason"])

    def test_ttl_uses_source_not_projection_and_checks_evaluation_again(self):
        c=Catalog(now=START+2*HOUR-timedelta(microseconds=1))
        near=c.assess()
        self.assertEqual(near["spend_status"], EMPTY)
        self.assertEqual(c.signals(near)[0]["verdict"],"normal")
        c.w.now+=timedelta(microseconds=1)
        c.w.args["cut"]=c.w.now
        first=c.assess()
        self.assertEqual(first["spend_status"], EMPTY)
        self.assertEqual(c.signals(first)[0]["verdict"],"normal")
        c.w.now+=timedelta(microseconds=1)
        c.w.args["cut"]=c.w.now
        late=c.assess()
        self.assertEqual(late["spend_status"], MISSING)
        self.assertEqual(first["spend_source_ref"],late["spend_source_ref"])
        for current in (first,late):
            feed,=c.signals(current)
            self.assertEqual(feed["verdict"],"waiting")
            self.assertEqual(feed["reason"],"花费数据尚未更新，上次更新为美西 00:06")

    def test_missing_duplicate_or_failed_seals_and_bad_directory(self):
        for seal in ([],[(False,)],[(True,),(True,)],[(None,)]):
            c=Catalog()
            c.seals=seal
            self.assertEqual(c.assess()["spend_status"], MISSING)
        for change in (lambda c:c.w.head.clear(),lambda c:c.w.spend_members.clear(),
                       lambda c:c.w.spend_members.update({"11":["C2"]}),
                       lambda c:c.w.head["11"].update(budget=9),
                       lambda c:c.raw(48,[dict(profile_id=88,campaign_id=11,state="ENABLED",
                                               daily_budget=10,portfolio_id=2)]),
                       lambda c:c.w.head["11"].update(parents=["P2"]),
                       lambda c:c.w.head["11"].update(state="PAUSED")):
            c=Catalog()
            change(c)
            self.assertEqual(c.assess()["spend_status"], MISSING)

    def test_pinned_settings_not_latest_but_report_must_remain_current(self):
        for ep in (3,48,50):
            c=Catalog()
            newer=list(c.headers[ep])
            newer[1]=digest("newer")
            newer[8]=c.w.now=START+timedelta(minutes=9)
            c.w.args["cut"]=c.w.now
            c.headers["newer"]=newer
            self.assertEqual(c.assess()["spend_status"],MISSING if ep==3 else EMPTY)

    def test_pilot_inventory_not_full_store_and_missing_pilot_is_not_empty(self):
        c=Catalog()
        c.raw(48,[dict(profile_id=88,campaign_id=11,state="ENABLED",daily_budget=10,portfolio_id=1),
                  dict(profile_id=88,campaign_id=14,state="PAUSED",daily_budget=12,portfolio_id=2)])
        c.raw(50,[dict(profile_id=88,campaign_id=11,ad_group_id=22,ad_id=9,asin="C1"),
                  dict(profile_id=88,campaign_id=14,ad_group_id=23,ad_id=10,asin="C2")])
        c.campaigns.append(dict(ad_type="SD",campaign_id="55"))
        self.assertEqual(c.assess()["spend_status"],EMPTY)
        c.campaigns.append(dict(campaign_id="14",ad_type="SP",parents=["P2"],asins=["C2"],
                           observed_day=str(c.day),status="PAUSED",daily_budget="12",portfolio_id="2",
                           groups=[dict(group_id="23",asins=["C2"],status="PAUSED")]))
        self.assertEqual(c.assess()["spend_status"],MISSING)
        c.w.head["14"]=dict(name="ad2",parents=["P2"],state="PAUSED",budget=12,ad_type="SP")
        c.w.spend_members["14"]=["C2"]
        c.w.spend_portfolios["14"]="2"
        self.assertEqual(c.assess()["spend_status"],EMPTY)

    def test_approved_inventory_mismatch_and_portfolio_optional(self):
        for change in (lambda c:c.campaigns.clear(),lambda c:c.campaigns.append(c.campaigns[0]),
                       lambda c:c.campaigns[0].update(status="PAUSED"),
                       lambda c:c.campaigns[0].update(parents=["P2"]),
                       lambda c:c.campaigns[0].update(asins=["C2"]),
                       lambda c:c.campaigns[0].update(observed_day=str(c.day-DAY)),
                       lambda c:c.campaigns[0].update(daily_budget="11"),
                       lambda c:c.campaigns[0].update(portfolio_id=None),
                       lambda c:c.w.spend_portfolios.update({"11":None}),
                       lambda c:c.campaigns[0].update(groups=[])):
            c=Catalog()
            change(c)
            self.assertEqual(c.assess()["spend_status"],MISSING)
        c=Catalog()
        c.raw(48,[dict(profile_id=88,campaign_id=11,state="ENABLED",daily_budget=10,portfolio_id=0)])
        c.campaigns[0]["portfolio_id"]=None
        c.w.spend_portfolios["11"]=None
        self.assertEqual(c.assess()["spend_status"],EMPTY)

    def test_real_correction_does_not_hide_data_and_same_receipt_cannot_change(self):
        c=Catalog()
        c.real_row(11)
        c.w.spend_history=[(START-timedelta(minutes=1),"a"*64,dict(rows={"11":["12",0,0,10,"ENABLED",["P1"]]}))]
        head=c.assess()
        self.assertEqual(head["spend_status"],DATA)
        c.w.spend_history=[(START,head["spend_source_ref"],dict(rows={"11":["11",0,0,"10","ENABLED",["P1"]]},
                           setting_digest=head["setting_ref"]))]
        self.assertEqual(c.assess()["spend_status"],DATA)
        c.w.spend_history[0][2]["rows"]["11"][0]="12"
        self.assertEqual(c.assess()["spend_status"],MISSING)

    def test_latest_data_survives_ttl_and_legacy_empty_contract(self):
        def old_contract(source,day,config,plans):
            if not source.get("head",day,"current")["covered"] or not source.samples(day):
                yield Item(day,source.parents,"授权产品","广告活动",{}).result(
                    "budget","spend_feed","waiting","广告花费待同步","等待")
            else:
                yield from decisions(source,day,config,plans)
        self.assertTrue(legacy_check(Proofs,old_contract)["same_real_p0"])

    def test_malformed_receipt_absent_pages_and_wrong_dates(self):
        for i in (3,48,50):
            for mutate in (
                    lambda c,r:c.w.receipts.remove(r),
                    lambda c,r:c.w.receipts.append(r),
                    lambda c,r:r.update(day=str(c.day-DAY)),
                    lambda c,r:r.update(observed_at=(c.when-DAY).isoformat()),
                    lambda c,r:r.update(observed_at=(c.when+DAY).isoformat()),
                    lambda c,r:r.update(source="openapi"),
                    lambda c,r:r.update(body_sha256=["b"*64]),
                    lambda c,r:r.update(proof="b"*64),
                    lambda c,r:c.headers[i].__setitem__(14,2),
                    lambda c,r:c.headers[i].__setitem__(15,True),
                    lambda c,r:c.headers[i].__setitem__(11,False),
                    lambda c,r:c.headers[i].__setitem__(9,"replay"),
                    lambda c,r:c.headers[i].__setitem__(12,8),
                    lambda c,r:c.pages[r["proof"]].__setitem__(0,3),
                    lambda c,r:c.pages[r["proof"]].__setitem__(6,"c"*64),
                    lambda c,r:c.pages[r["proof"]].__setitem__(2,"c"*64)):
                c=Catalog()
                mutate(c,next(r for r in c.w.receipts if r["endpoint"]==i))
                self.assertEqual(c.assess()["spend_status"],MISSING)

    def test_nonempty_foreign_reports_do_not_certify_zero(self):
        for cid in (11,12,99):
            c=Catalog()
            c.raw(3,[dict(profile_id=88,campaign_id=cid,report_date=str(c.day),cost=1)])
            self.assertEqual(c.assess()["spend_status"],MISSING)
        c=Catalog()
        c.raw(50,[dict(profile_id=88,campaign_id=11,ad_group_id=22,ad_id=9,asin="X")])
        self.assertEqual(c.assess()["spend_status"],MISSING)

    def test_mapping_empty_missing_unmatched_and_positive(self):
        for rows in ([],[("1",["P1"],0)],[("1",["P1"],0),("1",["P1"],0)],
                     [("1",["P1"],1),("2",["P2"],0)],[("1",["P2"],0),("2",["P1"],0)]):
            c=Catalog()
            c.totals=rows
            self.assertEqual(c.assess()["spend_status"],MISSING)
        for change in (lambda c:c.originals[0].update(spend="2"),lambda c:c.mapping.clear(),
                       lambda c:setattr(c,"signature","0"*64),lambda c:setattr(c,"contradiction",True)):
            c=Catalog()
            change(c)
            self.assertEqual(c.assess()["spend_status"],MISSING)

    def test_positive_to_empty_and_reused_spend_cannot_reprice(self):
        c=Catalog()
        c.w.spend_history=[(START-HOUR,"a"*64,dict(rows={"11":["1",2,4,5,"ENABLED",["P1"]]}))]
        self.assertEqual(c.assess()["spend_status"],MISSING)
        c=Catalog()
        c.real_row(1)
        first=c.assess()
        c.w.spend_history=[(START,first["spend_source_ref"],dict(rows={"11":["1"]},setting_digest="bad"))]
        self.assertEqual(c.assess()["spend_status"],MISSING)

    def test_data_requires_all_rows_including_real_zero(self):
        c=Catalog()
        c.real_row()
        head=c.assess()
        self.assertEqual((head["spend_status"],head["covered"],len(c.w.items)),(DATA,True,1))
        for change in (lambda c:c.sp.clear(),lambda c:c.facts.clear(),lambda c:c.facts[0].__setitem__(6,None),
                       lambda c:c.facts[0].__setitem__(1,-1),lambda c:c.facts[0].__setitem__(2,None),
                       lambda c:c.facts[0].__setitem__(5,"PAUSED"),lambda c:c.facts.append(c.facts[0])):
            c=Catalog()
            c.real_row()
            change(c)
            self.assertEqual(c.assess()["spend_status"],MISSING)
            self.assertFalse(c.w.items)

    def test_no_reuse_when_legacy_head_empty_or_current_proof_mismatched(self):
        c=Catalog()
        for head in (dict(covered=False),dict(covered=True),dict(c.assess(),spend_status=DATA,covered=True)):
            self.assertEqual(c.signals(head)[0]["verdict"],"waiting")
        head=c.assess()
        self.assertEqual(c.signals(head,active={"11":[1]})[0]["verdict"],"waiting")

    def test_waiting_retires_same_key_once_then_expiry_reopens(self):
        c=Catalog()
        head=c.assess()
        old=Item(c.day,c.w.parents,"授权产品","广告活动",{}).result(
            "budget","spend_feed","waiting","广告花费待同步","等待")
        key=old["key"]
        state=[old]
        events=[]
        def execute(query,args):
            if "subject,public_id" in query:
                return [(key,"existing",1+len(events),"pending",state[0]["verdict"],
                         state[0],c.w.parents,"budget",False)]
            if "SET admitted=" in query:
                self.assertFalse(args[0])
                self.assertEqual(args[-1],"existing")
                self.assertEqual(args[7].obj["key"],key)
                state[0]=args[7].obj
            elif "INSERT INTO alerting.incident_event" in query:
                events.append(args)
            elif "SET workflow='pending'" not in query and "max(snooze_until)" not in query:
                raise AssertionError(query)
            return []
        db=SimpleNamespace(execute=execute)
        for now in (START,START+HOUR,START+3*HOUR):
            publish(db,now,c.signals(head,at=now))
        self.assertEqual(len(events),2)
        self.assertEqual([e[-2] if isinstance(e[-2],str) else e[6] for e in events],["normal","waiting"])
        self.assertEqual(state[0]["verdict"],"waiting")
