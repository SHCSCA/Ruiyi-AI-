"""V1 retains its pilot denominators until the verified PG series replaces it."""
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import daily_period_logs as ledger
from overview_evidence import DailyFact


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT.parent / "prototype" / "index.html"
ADAPTER = ROOT / "static" / "v5-workbench.js"


def period_response(second_ad_sales="30", listing=True):
    first, last = date(2026, 2, 10), date(2026, 2, 11)
    child = SimpleNamespace(child_asin="B000000001")
    parent = SimpleNamespace(parent_asin="B000000002", children=[child])
    matrix = SimpleNamespace(parents=[parent], lingxing_sid=7 if listing else None, settlement=None)
    report = SimpleNamespace(
        facts={
            first: {child.child_asin: DailyFact(total_sales="20", spend="2", ad_sales="10")},
            last: {child.child_asin: DailyFact(total_sales="80", spend="8", ad_sales=second_ad_sales)},
        },
        settlement_status=None, last_sync=datetime.fromisoformat("2026-02-12T09:30:02+00:00"))
    context = {"currency": "USD", "store_id": "S1", "parent_asin": "ALL", "category": "ALL"}
    listing_basis = {
        "listing_as_of": "2026-02-12T09:29:01+00:00",
        "parents": {parent.parent_asin: {child.child_asin, "B000000003"}},
        "days": {day: {parent.parent_asin: {"total_sales": Decimal("100"), "total_orders": 2, "total_units": 3}}
                 for day in (first, last)}}
    with (patch.object(ledger, "daily_scope", return_value=("ready", matrix, [(parent, child)], context)),
          patch.object(ledger, "load_evidence", return_value=("ready", report)),
          patch.object(ledger, "previous_business_day", return_value=last),
          patch.object(ledger.parent_sales, "sales_by_parent", return_value=listing_basis)):
        response = ledger.period_logs(granularity="week", paired=True, compare_base="t2",
                                      start_date=str(first), end_date=str(last))
    return json.loads(response.body)


class PeriodBasisTest(unittest.TestCase):
    def test_full_listing_overlays_only_sales_and_keeps_exact_operands(self):
        data = period_response()
        row = data["items"][0]
        self.assertEqual(data["sales_scope"], "lingxing_parents")
        self.assertEqual(data["last_sync_pst"], "2026-02-12T01:30:02-08:00")
        self.assertEqual(data["parent_comparison"][0]["listing_only"], ["B000000003"])
        self.assertEqual([row[k] for k in ("sales", "pilot_sales", "spend", "ad_sales")],
                         ["200.0000", "100.0000", "10.0000", "40.0000"])
        self.assertEqual([row[k] for k in ("acos", "roas", "tacos")], ["25.00", "4.00", "10.00"])

    def test_pilot_only_period_with_partial_ad_evidence(self):
        data = period_response(second_ad_sales=None, listing=False)
        self.assertEqual(data["sales_scope"], "published_pilot")
        row = data["items"][0]
        self.assertEqual(row["sales"], row["pilot_sales"])
        self.assertEqual(row["covered_days"]["pilot_sales"], 2)
        self.assertEqual(row["covered_days"]["ad_sales"], 1)
        self.assertIsNone(row["ad_sales"])
        self.assertIsNone(row["acos"])
        self.assertIsNone(row["roas"])
        self.assertEqual(row["tacos"], "10.00")


@unittest.skipUnless(shutil.which("node"), "Node.js is required to exercise the V5 adapter")
class MetricBasisTest(unittest.TestCase):
    """Evaluate the production card and drawer code without starting the application."""

    def run_js(self, checks):
        html = TEMPLATE.read_text(encoding="utf-8")
        adapter = ADAPTER.read_text(encoding="utf-8").split("PilotV5.start();")[0]
        adapter = adapter.replace("return {start, openProducts,", "return {metricBasis, drawChart, auditEvidence, pacificTime,")
        script = """
          const assert = require('node:assert/strict');
          const nodes = {lxMetricCardsGrid:{}, pilotBasisTitle:{}, pilotBasisBody:{}, pilotMetricBasis:{showModal(){}}};
          const document = {getElementById: id=>nodes[id], documentElement:{dataset:{},hasAttribute:()=>true}};
          const MATRIX_COLS = [], pilotMode = true, state = {chartCompareMode:'metric',selectedMetrics:['sales']};
        """
        for start, end in [("const LX_METRICS =", "const MATRIX_COLS ="),
                           ("function fmtMoney(", "let trendChartInstance"),
                           ("function renderLxMetricCards(", "function toggleMetricCard(")]:
            script += html[html.index(start):html.index(end, html.index(start))] + "\n"
        script += adapter + "\nconst ledger = " + json.dumps(period_response()) + ";\n" + checks
        result = subprocess.run(["node", "-"], input=script, capture_output=True,
                                encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_daily_evidence_display_and_card_state(self):
        self.run_js(r"""
          const basis = PilotV5.metricBasis(ledger, true);
          assert.match(basis.warning, /不可直接比较/);
          assert.equal(basis.values.tacos, 10);
          PilotV5.openMetricBasis('tacos', basis);
          const body = nodes.pilotBasisBody.innerHTML;
          assert.ok(body.includes('$10.00 ÷ $100.00 × 100%'));
          assert.ok(body.includes('$40.00 ÷ $10.00'));
          assert.ok(body.includes('2026-02-12 01:30:02'));
          assert.ok(!body.includes('$10.00 ÷ $200.00'));
          assert.equal(PilotV5.pacificTime('2026-07-01T08:04:11Z'), '2026-07-01 01:04:11');
          assert.equal(PilotV5.pacificTime('2026-07-01T08:04:11'), '—');
        """)

    def test_overview_uses_total_inputs_even_when_a_daily_denominator_is_zero(self):
        self.run_js(r"""
          const row = ledger.items[0];
          const summary = {...ledger, ...row, window_days:2, pilot_sales_totals:{sales:row.pilot_sales},
            cards:Object.keys(row.covered_days).map(metric=>({metric,value:row[metric],
              observed_days:row.covered_days[metric],covered_days:1}))};
          const basis = PilotV5.metricBasis(summary);
          PilotV5.drawChart(basis);
          const cards = nodes.lxMetricCardsGrid.innerHTML;
          assert.equal((cards.match(/class="pilot-metric-i"/g)||[]).length, 8);
          assert.ok(cards.includes("event.stopPropagation();PilotV5.openMetricBasis('acos')"));
          assert.ok(cards.includes('25.00%') && cards.includes('10.00%') && cards.includes('>4.00</div>'));
          const card = metric => summary.cards.find(c => c.metric === metric);
          card('tacos').value = '5.00';
          assert.equal(PilotV5.metricBasis(summary).notes.tacos, '比率待核对');
          summary.pilot_sales_totals.sales = null;
          assert.equal(PilotV5.metricBasis(summary).values.tacos, null);
          Object.assign(card('ad_sales'), {value:null, observed_value:'10.00', observed_days:1});
          assert.equal(PilotV5.metricBasis(summary).values.adSales, null);
          assert.equal(PilotV5.metricBasis(summary).values.acos, null);
          Object.assign(card('ad_sales'), {value:'0.00',observed_days:2});
          card('roas').value = '0.00';
          const zero = PilotV5.metricBasis(summary);
          assert.equal(zero.notes.acos, '分母为零');
          assert.equal(zero.values.roas, 0);
        """)

    def test_intraday_and_sales_audit_cannot_imply_verified_ads(self):
        self.run_js(r"""
          const intraday = PilotV5.metricBasis({status:'intraday_provisional',window_days:1,
            today_observation:{child_count:1,basis:'listing_parent_sales'},
            cards:[{metric:'sales',value:'0',observed_days:1}]});
          assert.equal(intraday.values.sales,0);
          assert.equal(intraday.values.acos,null);
          assert.equal(intraday.notes.spend,'暂无当日广告');
          assert.equal(PilotV5.auditEvidence({}).badge, '—');
          const annual = {discrepancies:0,checks:[{name:'父体',compared:10,matched:10}]};
          assert.equal(PilotV5.auditEvidence({annual}).badge,'仅销售');
          annual.checks[0].matched = 9;
          assert.equal(PilotV5.auditEvidence({annual}).badge,'有差异');
        """)
