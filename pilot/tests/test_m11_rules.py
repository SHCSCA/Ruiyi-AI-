"""Counterexamples for the M1.1 evidence-grain repair. Synthetic IDs, no connections."""
from datetime import date
from unittest import TestCase

from m1_eval import _repair_waits
from m1_rule import DAY, D, HOUR, Item, Sample, midnight
from m1_rule_ads import _daily, closed, cpc, zero
from m1_rule_terms import terms
from m1_store import DEFAULTS, publish

END = date(2026,12,28)
CFG = dict(rules=DEFAULTS, overrides=[], click_waste=25)
GROUP = "10/20"
SCOPE = ["A"]


def ad(day=END, cid="10"):
    return Item(day, SCOPE, "产品", "活动", dict(campaign_id=cid, ad_type="SP"))


def reading(views):
    return Sample(midnight(END+DAY)+22*HOUR, "22", D("7.35"), 4, views, D("10"), "ENABLED")


class Data:
    def __init__(self):
        self.today = END+2*DAY
        self.now = midnight(self.today)+HOUR
        self.parents = ["A","B","C","D"]
        self.replaying = False
        self.head = dict(name="活动", ad_type="SP", parents=SCOPE, state="PAUSED", target=30,
                         group_states={"20":dict(state="ENABLED",name="组",parents=SCOPE)})
        self.data = {}
        self.readings = {}
        for i in range(17):
            d = END-i*DAY
            self.data["daily",d] = dict(coverage={"SP":True},rows={},invalid=[],isolated=[])
            self.data["terms",d] = dict(complete=True,reported=[],members={},rows=[],negatives={})

    def get(self, kind, day, key):
        return self.data.get((kind,day),{})

    def meta(self, day):
        return dict(heads={"10":self.head},titles={"A":"产品"},targets={"C":30}) if day==self.today else {}

    def samples(self, day):
        return self.readings.get(day,{})

    def item(self, day, cid, head):
        return ad(day,cid)

    def fill(self, index, n, reference, yesterday, blocked=()):
        for offset in range(n+1):
            period = self.data["daily", END-offset*DAY]
            if offset in blocked:
                period["isolated"].append(index)
            period["rows"][index] = [reference if offset else yesterday,1,"2.50",0,"0.00",SCOPE]

    def group(self, offsets):
        for offset in offsets:
            bucket = self.data["terms", END-offset*DAY]
            bucket["members"][GROUP] = [SCOPE,["C"]]
            bucket["reported"] = [GROUP]
            bucket["negatives"][GROUP] = [SCOPE,[]]

    def weekly(self):
        # Last effective date Dec 24. The four subsequent dates have complete store reports,
        # with no group proof, no group daily row and no negative list.
        self.group((4,5,6))
        for n in range(17):
            seen = 4 if n < 4 else 5 if n < 10 else 6
            self.data["terms", END-seen*DAY]["rows"].append(
                ["10","20","term "+str(n),str(END-seen*DAY),1,"2.00",0,"0.00"])


def old_waits():
    records = []
    for cid in ("1","5"):
        records.append(ad(END,cid).result("efficiency","acos","waiting","原成本",""))
    for cid in ("1","2","3","4","5","6"):
        records.append(ad(END,cid).result("impression","collapse","waiting","原曝光",""))
    records.append(ad(END+DAY,"7").result("impression","zero","waiting","原零曝光",""))
    for n in range(17):
        scene = dict(campaign_id="10",group_id="20",ad_type="SP",term="term "+str(n))
        records.append(Item(END,SCOPE,"产品","组",scene).result("term","waste","waiting","原搜索词",""))
    for parent in ("A","B","C","D"):
        records.append(Item(END,[parent],"产品","词",{}).result("rank","rank_feed","waiting","排名",""))
    return records


def scenario():
    data = Data()
    data.weekly()
    for cid, n, median, latest, blocked in (
            ("1",16,480,104,[1]), ("2",14,378,305,[4]), ("3",10,1800,38,[]),
            ("4",14,476,929,[4]), ("5",16,494,975,[2]), ("6",10,1800,179,[])):
        data.fill(cid,n,median,latest,blocked)
    for i in range(1,8):
        data.data["daily",END-i*DAY]["rows"]["2"][0] = 377
    for n,(a,b) in enumerate((((6,"6.00"),(1,"2.00")),((6,"6.00"),(1,"3.25")),((5,"5.50"),(0,"0.00")))):
        for cid, values in zip(("1","5"), (a,b)):
            data.data["daily", END-n*DAY]["rows"][cid][1:3] = values
    data.readings[END+DAY] = {"7":[reading(483)]}
    return data


class Grain(TestCase):
    def test_483_trumps_hourly_isolation_and_one_receipt(self):
        self.assertEqual(zero(ad(),[reading(483)],None,True)["verdict"], "normal")
        self.assertEqual(zero(ad(),[reading(0)],None,True)["verdict"], "waiting")
        self.assertEqual(zero(ad(),[reading(-1)],None,False)["verdict"], "waiting")

    def test_hourly_isolation_does_not_invalidate_daily_amounts(self):
        data = Data()
        data.fill("10",16,1600,300,[0,1,7])
        for i in range(3):
            data.data["daily",END-i*DAY]["rows"]["10"][1:5] = [10,12,1,20]
        for i in range(3,17):
            data.data["daily",END-i*DAY]["rows"]["10"][1:5] = [10,2,1,20]
        self.assertEqual({r["rule"]:r["verdict"] for r in closed(data,END,CFG)},
                         {"acos":"hit","collapse":"hit"})
        table = _daily(data,ad(),END-DAY,14,(1,2))
        self.assertEqual(len(table),14)
        s = [Sample(midnight(END)+h*HOUR,str(h),D("40"),20,300,D("50"),"ENABLED") for h in (1,2)]
        self.assertEqual(cpc(ad(),s,table,CFG)["verdict"],"hit")

    def test_observation_window_is_short_only_when_all_channels_are_complete(self):
        data = Data()
        data.fill("10",10,1000,40)
        result = {r["rule"]:r for r in closed(data,END,CFG)}
        self.assertTrue(result["collapse"]["not_applicable"])
        self.assertEqual(result["collapse"]["verdict"], "normal")
        # Missing channel, missing legacy proof, negative value and mixed-scope mismatch
        # each override the short-history exemption. The order of the gaps must not matter.
        for bad in ({"coverage":{"SP":False}}, {}, {"coverage":{"SB":True}},
                    {"coverage":{"SP":True},"rows":{"10":[-1,1,1,0,0,SCOPE]}},
                    {"coverage":{"SP":True},"rows":{"10":[12,1,1,0,0,["A","B"]]}},
                    {"coverage":{"SP":True},"invalid":["10"]}):
            with self.subTest(bad=bad):
                data.data["daily", END-14*DAY] = bad
                result = {r["rule"]:r for r in closed(data,END,CFG)}
                self.assertEqual(result["collapse"]["verdict"], "waiting")

    def test_prior_period_coverage_missing_never_triggers_cpc(self):
        data = Data()
        data.fill("10",10,1000,40)
        samples = [Sample(midnight(END)+h*HOUR,str(h),D("40"),20,0,D("50"),"ENABLED") for h in (1,2)]
        window = _daily(data,ad(),END-DAY,14,(1,2))
        self.assertEqual(cpc(ad(),samples,window,CFG)["verdict"],"normal")
        data.data["daily",END-11*DAY]["coverage"]["SP"] = False
        window = _daily(data,ad(),END-DAY,14,(1,2))
        self.assertEqual(cpc(ad(),samples,window,CFG)["verdict"],"waiting")


class TermGroups(TestCase):
    def test_paused_campaign_or_group_no_daily_row_is_not_an_outage(self):
        data = scenario()
        for activity, group in (("PAUSED","ENABLED"),("ENABLED","PAUSED"),("ARCHIVED","ENABLED")):
            data.head["state"] = activity
            data.head["group_states"]["20"]["state"] = group
            output = list(terms(data,END,CFG))
            self.assertFalse(any(r["verdict"] in ("waiting","hit") for r in output))
            self.assertTrue(any(r.get("not_applicable") for r in output))

    def test_active_group_has_one_signal_for_17_terms(self):
        data = scenario()
        data.head["state"] = "ENABLED"
        for mode in ("membership", "negative", "missing_report"):
            with self.subTest(mode=mode):
                if mode == "negative":
                    data.group((0,1,2,3))
                    data.data["terms", END]["negatives"] = {}
                if mode == "missing_report":
                    data.head["state"] = "PAUSED"
                    data.data["terms", END].update(complete=False, reported=[])
                pending = [r for r in terms(data,END,CFG) if r["verdict"]=="waiting"]
                self.assertEqual([r["rule"] for r in pending], ["term_group_feed"])
                self.assertNotIn("term",pending[0]["scene"])

    def test_recent_first_seen_is_immature_not_missing(self):
        data = Data()
        data.head["state"] = "ENABLED"
        data.group(range(14))
        data.data["terms", END]["rows"] = [["10","20","word",str(END),50,35,0,0]]
        self.assertFalse(any(r["verdict"] in ("waiting","hit") for r in terms(data,END,CFG)))
        data.data["terms", END]["rows"][0][3] = str(END-4*DAY)
        self.assertEqual([r["rule"] for r in terms(data,END,CFG) if r["verdict"]=="hit"], ["waste"])

    def test_same_scope_and_exact_raw_word_stay_distinct(self):
        data = Data()
        data.head["state"] = "ENABLED"
        data.group(range(14))
        data.data["terms", END]["rows"] = [
            ["10","20",t,str(END-13*DAY),25,20,0,0] for t in ("term","Term")]
        records = [r for r in terms(data,END,CFG) if r["verdict"]=="hit"]
        self.assertEqual(len({r["key"] for r in records}), 2)


class Transition(TestCase):
    def test_before_new_daily_gate_recheck_26_and_leave_four_rank_feeds(self):
        data = scenario()
        before = old_waits()
        output = list(_repair_waits(data,before,[],CFG))
        self.assertEqual(len(before),30)
        self.assertEqual(len(output),26)
        self.assertEqual({r["key"] for r in output},{r["key"] for r in before[:26]})
        self.assertEqual({r["verdict"] for r in output},{"normal"})
        self.assertTrue(all(r["not_applicable"] for r in output))
        self.assertEqual(list(_repair_waits(data,before,output,CFG)),[])

    def test_do_not_retire_without_matching_evidence_or_override_current_hit(self):
        data = scenario()
        data.readings.clear()
        data.data["terms", END]["complete"] = False
        data.data["daily", END-14*DAY]["coverage"]["SP"] = False
        data.data["daily", END-1*DAY]["rows"]["5"][1] = -1
        old = old_waits()
        actual = list(_repair_waits(data,old,[dict(old[0],verdict="hit")],CFG))
        self.assertFalse(any(r["category"]!="term" for r in actual))
        self.assertEqual([r["rule"] for r in actual if r["verdict"]=="waiting"],["term_group_feed"])
        self.assertFalse(any(r["title"]=="暂停后暂无新投放" for r in actual))

    def test_active_old_gap_moved_to_one_group_before_gate_without_new_hits(self):
        data = scenario()
        data.head["state"] = "ENABLED"
        before = [r for r in old_waits() if r["rule"]=="waste"]
        output = list(_repair_waits(data,before,[],CFG))
        self.assertEqual(len(output),18)
        self.assertEqual(sum(r["title"]=="已合并核查" for r in output),17)
        self.assertEqual([r["rule"] for r in output if r["verdict"]=="waiting"],["term_group_feed"])
        self.assertFalse(any(r["verdict"]=="hit" for r in output))

    def test_no_deletes_and_single_event_for_each_retirement(self):
        before = old_waits()
        repaired = list(_repair_waits(scenario(),before,[],CFG))
        class Memory:
            def __init__(self):
                self.rows = {row["key"]:row for row in before}
                self.events = []
            def execute(self,sql,args):
                if "subject,public_id" in sql:
                    return [(k,k,1,"pending",r["verdict"],r,r["parents"],r["category"],False)
                            for k,r in self.rows.items()]
                if "SET admitted=" in sql:
                    self.rows[args[-1]] = args[7].obj
                elif "INSERT INTO alerting.incident_event" in sql:
                    self.events.append(args)
                elif "SET workflow='pending'" not in sql and "max(snooze_until)" not in sql:
                    raise AssertionError(sql)
                return []
        db = Memory()
        publish(db,scenario().now,repaired)
        publish(db,scenario().now,repaired)
        self.assertEqual(len(db.rows),30)
        self.assertEqual(len(db.events),26)
        self.assertEqual(sum(r["verdict"]=="waiting" for r in db.rows.values()),4)
