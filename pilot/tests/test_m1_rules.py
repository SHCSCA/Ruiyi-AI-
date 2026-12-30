"""Negative cases and exact-source replay. No live services or business data."""
from collections import defaultdict
from datetime import datetime, date, timedelta
from unittest import TestCase

from m1_eval import backtest, daily_due
from m1_plan import boundaries, preview
from m1_proof import _receipt
from m1_rule import D, DAY, HOUR, BJ, Item, Sample, midnight, budget
from m1_rule_ads import cpc, acos, collapse, zero, pause
from m1_rule_schedule import classify, service_since, schedule
from m1_rule_terms import term, ranks, late_corrections
from m1_store import DEFAULTS


DATE = date(2026, 12, 25)
T = midnight(DATE)
CONFIG = dict(rules=DEFAULTS, overrides=[], click_waste=20)
AD = Item(DATE, ["A"], "产品", "活动", dict(campaign_id="1", ad_type="SP"))
WORD = Item(DATE, ["A"], "产品", "搜索词", dict(campaign_id="1", group_id="2", term="mix term"))
NEG = [["A"], []]


def sample(h, spend=95, clicks=35, views=1000, daily=100, identity=None):
    return Sample(T+h*HOUR, identity or str(h), D(str(spend)), clicks, views,
                  D(str(daily)) if daily is not None else None, "ENABLED")


class Budget(TestCase):
    def test_same_receipt_or_same_instant_is_one_observation(self):
        for second in (sample(6, identity="new"), sample(7, identity="6")):
            self.assertEqual(budget(AD, [sample(6), second], CONFIG)["verdict"], "waiting")

    def test_upgrade_requires_two_above_100(self):
        self.assertEqual(budget(AD, [sample(6), sample(7, 102)], CONFIG)["severity"], "P1")
        second = budget(AD, [sample(6, 100), sample(7, 102)], CONFIG)
        self.assertEqual((second["severity"], second["verdict"]), ("P0", "hit"))

    def test_exact_threshold_and_end_of_day(self):
        self.assertEqual(budget(AD, [sample(19, 90), sample(20, 90)], CONFIG)["verdict"], "hit")
        self.assertIsNone(budget(AD, [sample(20), sample(21)], CONFIG))

    def test_budget_reduction_does_not_create_emergency(self):
        result = budget(AD, [sample(6, 80), sample(7, 80, daily=70)], CONFIG)
        self.assertEqual(result["severity"], "P1")
        self.assertIn("下调", result["title"])
        third = budget(AD, [sample(6, 80), sample(7, 80, daily=70), sample(8, 80, daily=70)], CONFIG)
        self.assertIn("下调", third["title"])
        self.assertEqual(budget(AD, [sample(7, daily=None)], CONFIG)["verdict"], "waiting")

    def test_mixed_scope_disagreement(self):
        cfg = dict(CONFIG, overrides=[dict(parent_asin="B", patch={"budget_pct":85},
                                         start_date="2026-12-01", end_date="2026-12-31")])
        mixed = Item(DATE, ["A","B"], "商品", "活动", AD.scene)
        out = budget(mixed, [sample(2), sample(3)], cfg)
        self.assertEqual(out["verdict"], "waiting")
        self.assertEqual(out["parents"], ["A", "B"])

    def test_source_paths_do_not_create_independence(self):
        row = dict(endpoint=3, proof="a"*64, day=str(DATE), body_sha256=["b"*64],
                   observed_at=(T+HOUR).isoformat(), source="v6")
        first = _receipt([row], 3, DATE, T+2*HOUR)
        self.assertEqual(first, _receipt([dict(row, source="openapi", proof="c"*64)], 3, DATE, T+2*HOUR))
        self.assertIsNone(_receipt([row, row], 3, DATE, T+2*HOUR))
        self.assertIsNone(_receipt([row], 3, DATE, T))
        self.assertIsNone(_receipt([row], 3, DATE, T+2*DAY, closed=True))


class Performance(TestCase):
    def test_pause_transition_and_minimum_cost(self):
        self.assertIsNone(pause(AD, ["PAUSED"], [], ""))
        out = pause(AD, ["ENABLED", "PAUSED"], [[1,1,5],[1,1,5]], "手动暂停。")
        self.assertEqual(out["severity"], "P0")
        self.assertIn("手动", out["reason"])

    def test_cpc_weighted_baseline(self):
        previous = [[1, 1, 9]] + [[1, 10, 9]]*13
        # Ratio of totals: 126/131. Average of per-day CPCs would be misleading.
        s = [sample(4, 30, 20), sample(5, 30, 20)]
        self.assertEqual(cpc(AD, s, previous, CONFIG)["verdict"], "hit")
        self.assertEqual(cpc(AD, s[:1], previous, CONFIG)["verdict"], "waiting")
        self.assertEqual(cpc(AD, s, None, CONFIG)["verdict"], "waiting")

    def test_acos_weighted_percentage_points(self):
        baseline = [[1,1,10,1,50]]*14
        recent = [[1,10,10,1,25]]*3
        self.assertEqual(acos(AD, recent, baseline, 35, CONFIG)["verdict"], "hit")
        self.assertEqual(acos(AD, recent, baseline, 40, CONFIG)["verdict"], "normal")
        self.assertEqual(acos(AD, recent, baseline, None, CONFIG)["verdict"], "waiting")
        self.assertEqual(acos(AD, [[1,10,10,1,0]]*3, baseline, 20, CONFIG)["verdict"], "waiting")

    def test_zero_withheld_or_unverified_is_never_reportable(self):
        s = [sample(4, views=0), sample(5, views=0)]
        self.assertEqual(zero(AD, s, T)["verdict"], "hit")
        self.assertEqual(zero(AD, s, T, True)["verdict"], "waiting")
        self.assertEqual(zero(AD, s, None)["verdict"], "waiting")
        self.assertEqual(zero(AD, s, T+HOUR)["verdict"], "waiting")

    def test_missing_and_negative_are_not_zero(self):
        self.assertEqual(collapse(AD, [[300]], [[1000]]*14, CONFIG)["verdict"], "hit")
        for sample_rows in (None, [[None]], [[-1]]):
            self.assertEqual(collapse(AD, sample_rows, [[1000]]*14, CONFIG)["verdict"], "waiting")

    def test_beijing_cutoff_matches_pacific_closed_day(self):
        for d in (DATE, date(2026,6,1)):
            t = datetime.combine(d+2*DAY, datetime.min.time(), BJ)+timedelta(hours=7, minutes=15)
            self.assertTrue(daily_due(t, d))
            self.assertFalse(daily_due(t-timedelta(seconds=1), d))
            self.assertFalse(daily_due(t, d+DAY))


def plan_on(day=DATE, start=360, end=600, value=25):
    return dict(field="budget", start_date="2025-01-01", end_date=None, intervals=[
        dict(mask=1 << day.weekday(), start=start, end=end, action="fixed", value=value)])


BASE = dict(campaign_id="1", baseline=10)


class Matrix(TestCase):
    def test_contiguous_blocks_have_no_false_returns(self):
        plan = plan_on()
        plan["intervals"].append(dict(plan["intervals"][0], start=600, end=720, value=15))
        self.assertEqual([r["raw"] for r in boundaries(plan, BASE, DATE)], [25, 15, 10])
        plan["intervals"][1]["value"] = 25
        self.assertEqual([r["raw"] for r in boundaries(plan, BASE, DATE)], [25, 10])
        plan["intervals"][1]["start"] -= 1
        with self.assertRaises(ValueError):
            boundaries(plan, BASE, DATE)

    def test_midnight_across_week(self):
        sunday = date(2026,12,27)
        plan = plan_on(sunday, 1380, 1440)
        plan["intervals"].append(dict(plan["intervals"][0], mask=1, start=0, end=120))
        before = boundaries(plan, BASE, sunday)
        after = boundaries(plan, BASE, sunday+DAY)
        self.assertEqual([x["at"] for x in before+after], ["23:00", "02:00"])
        self.assertEqual(before[0]["next_utc"], after[0]["utc"])

    def test_calendar_exception_replaces_week(self):
        plan = plan_on()
        plan["intervals"].append(dict(mask=0, date=str(DATE), start=0, end=1440, action="base"))
        self.assertEqual(boundaries(plan, BASE, DATE), [])

    def test_dst_nonexistent_fold_and_duration(self):
        for d, minutes, hours in ((date(2026,3,8),150,23),(date(2026,11,1),90,25)):
            self.assertEqual(midnight(d+DAY)-midnight(d), hours*HOUR)
            row = boundaries(plan_on(d, minutes, 240), BASE, d)[0]
            self.assertIsNone(row["utc"])
            self.assertTrue(row["uncertain"])

    def test_binding_baselines_and_percentage_preview(self):
        plan = plan_on()
        plan["field"] = "bid"
        plan["intervals"][0].update(action="percent", value=10, cap=20)
        plan["bindings"] = [BASE, dict(campaign_id="2", baseline=19), dict(campaign_id="3", baseline=None)]
        values = preview(plan, DATE, 1)
        self.assertEqual(values[0]["expected"], "$11.00")
        self.assertEqual(values[2]["expected"], "$20.00")
        self.assertTrue(values[4]["uncertain"])

    def test_102_wait_then_recheck_or_manual_override(self):
        point = boundaries(plan_on(), BASE, DATE)[0]
        slots = [(T+h*HOUR,f"d{h}",10,"ENABLED",True) for h in (5,7,8)]
        end = T+9*HOUR
        def run(until, events=()):
            return classify(point,"budget",slots,until,events,end,30,2)
        self.assertEqual(run(None)[0], "waiting")
        self.assertEqual(run(end)[0], "hit")
        self.assertEqual(run(end, [(T+7*HOUR,"budget","manual",10,"x")])[0], "manual")
        slots[2] = (T+8*HOUR,"d8",25,"ENABLED",True)
        self.assertIn("来源", run(end)[1])
        self.assertIn("一致", run(end, [(T+6*HOUR,"budget","schedule",25,"y")])[1])

    def test_short_interval_cannot_borrow_exit_samples(self):
        point, exit_ = boundaries(plan_on(start=840,end=900), BASE, DATE)
        samples = [(T+h*HOUR+timedelta(minutes=6),str(h),25,"ENABLED",True) for h in (13,15,16)]
        result = classify(point,"budget",samples,T+18*HOUR,[],T+18*HOUR,30,2)
        self.assertEqual(result[0], "waiting")
        self.assertEqual(exit_["raw"], 10)

    def test_gap_or_replay_cannot_confirm(self):
        point = boundaries(plan_on(start=360, end=720), BASE, DATE)[0]
        for hour, proof in ((9,"9"), (8,"7")):
            slots = [(T+5*HOUR,"5",10,"ENABLED",True), (T+7*HOUR,"7",10,"ENABLED",True),
                     (T+hour*HOUR,proof,10,"ENABLED",True)]
            self.assertEqual(classify(point,"budget",slots,T+11*HOUR,[],T+11*HOUR,30,2)[0], "waiting")


class Reader:
    def __init__(self, data):
        self.today = DATE
        self.replaying = False
        self.data = data
        self.rows = defaultdict(list)

    def get(self, kind, day, key):
        return self.data.get((kind, day), {})

    def meta(self, day):
        return {}


class SearchAndRank(TestCase):
    def test_terms_missing_reports_and_negative(self):
        def waste(n, neg):
            return list(term(WORD, ((20,20,0,0), None), n, DATE-5*DAY, neg, 30, CONFIG))[0]["verdict"]
        self.assertEqual(waste(5, NEG), "hit")
        self.assertEqual(waste(4, NEG), "waiting")
        self.assertEqual(waste(5, None), "waiting")
        self.assertEqual(waste(6, [["A"],[["词组否定","mix"]]]), "normal")

    def test_new_word_must_have_a_proven_first_day(self):
        def growth(first, prior):
            return list(term(WORD, ((20,20,4,100),prior), 6, first, NEG, 30, CONFIG))[-1]
        self.assertIn("新词",growth(DATE-5*DAY,(0,0,0,0))["title"])
        self.assertEqual(growth(DATE-15*DAY,(0,0,0,0))["verdict"],"normal")
        self.assertEqual(growth(DATE-15*DAY,(10,10,2,50))["verdict"],"hit")
        self.assertEqual(growth(DATE-15*DAY,None)["verdict"],"waiting")

    def test_late_attribution_revokes_only_the_exact_original_group_term(self):
        rule = WORD.result("term","waste","hit","test","")
        report = dict(members={"1/2":[["A"],["C"]]},rows=[["1","2","Mix term",str(DATE),1,2,1,3]])
        source = Reader({("terms",DATE):report})
        self.assertEqual(list(late_corrections(source,[rule])), [])
        report["rows"][0][2] = "mix term"
        out = list(late_corrections(source,[rule]))[0]
        self.assertEqual((out["key"],out["verdict"]), (rule["key"],"revoked"))

    def test_organic_and_ad_rank_independent_and_adjacent(self):
        a = ["C","A","mix term",1,2,1,3,"a"]
        b = ["C","A","mix term",2,3,1,4,"b"]
        source = Reader({("ranks",DATE-DAY):dict(rows=[a]), ("ranks",DATE):dict(rows=[b])})
        self.assertEqual([r["rule"] for r in ranks(source, DATE, CONFIG) if r["verdict"]=="hit"], ["organic"])
        del source.data["ranks",DATE-DAY]
        self.assertFalse(any(r["verdict"]=="hit" for r in ranks(source, DATE, CONFIG)))
        b[3:5] = [None,None]
        self.assertFalse(any(r["verdict"]=="hit" for r in ranks(source, DATE, CONFIG)))

    def test_stale_active_template_becomes_waiting_never_an_execution_alert(self):
        source = Reader({})
        source.parents = ["A"]
        plan = dict(plan_on(), revision=1, plan_key="key",
                    bindings=[dict(BASE, parents=["A"], observed_day=str(DATE-DAY), proof="old")])
        records = list(schedule(source, DATE, [plan], CONFIG))
        self.assertEqual([(r["rule"],r["verdict"]) for r in records], [("binding_missing_budget","waiting")])
        self.assertNotIn("campaign_id", records[0]["scene"])
        plan["end_date"] = str(DATE-DAY)
        self.assertEqual(list(schedule(source, DATE, [plan], CONFIG)), [])
        plan["end_date"] = None
        plan["field"] = "bid"
        self.assertEqual(list(schedule(source, DATE, [plan], CONFIG)), [])

    def test_service_gap_blocks_zero_exposure(self):
        source = Reader({("operation", DATE):dict(complete=True,until=(T+6*HOUR).isoformat())})
        source.rows["slot",DATE] = [(T+h*HOUR,str(h),dict(rows={"1":[10,"ENABLED",True,["A"]]}),["A"],"SP")
                                     for h in (1,2,4,5)]
        self.assertEqual(service_since(source,AD,T+5*HOUR),T+4*HOUR)


class Replay(TestCase):
    def test_draft_equals_saved_when_unchanged_real_inputs_only(self):
        def f(kind, key, data, h=0):
            return kind,key,DATE,T+h*HOUR,["A"],str(h),dict(data,_scope=1)

        class DB:
            def execute(self, sql, params):
                if not sql.lstrip().startswith("WITH candidates"):
                    raise AssertionError("Expected a read-only proof query")
                return self

            def fetchall(self):
                return [f("head","current",dict(covered=True),10),
                        f("directory","ads",dict(heads={"1":dict(parents=["A"],name="test",ad_type="SP")}),9),
                        *[f("spend","SP",dict(rows={"1":["91",9,20,"100","ENABLED",["A"]]},
                                           setting_at=(T+h*HOUR).isoformat()),h) for h in (8,7)]]

        cfg = dict(rules=dict.fromkeys(DEFAULTS,False))
        cfg["rules"].update(budget=True,budget_pct=90,hours_left=4)
        before = backtest(DB(),T+2*DAY,7,cfg,[])
        self.assertEqual(before,backtest(DB(),T+2*DAY,7,cfg,[]))
        self.assertEqual(before["hits"],1)
        cfg["rules"]["budget_pct"]=95
        self.assertEqual(backtest(DB(),T+2*DAY,7,cfg,[])["hits"],0)
