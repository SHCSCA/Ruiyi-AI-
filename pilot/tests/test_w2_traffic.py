"""W2 product-level traffic, no network or real data."""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest import TestCase

from test_v6_focus_recheck_rules import projection
import v6_focus as focus
from v6_focus_recheck_rules import compare
from v6_matrix_traffic import _child, _rates
from v6_metrics import InvalidEvidence
import v6_parent_traffic as native
from v6_product_traffic_source import _values
import v6_traffic_fields as fields


DAY = date(2026,12,1)
NEXT = DAY + timedelta(days=1)
PARENT = sorted(focus.PARENTS)[0]


def sample(**override):
    return {**dict(amount=D("10"),spend=D("1.00"),ad_sales_amount=D("3"),order_items=1,volume=3,
                   ad_order_quantity=1,ads_sales_volume_quantity=1,natural_orders=0,impressions=20,clicks=4,
                   sessions_total=0,page_views_total=7,unit_session_percentage=None,cvr=D("1"),
                   volume_cvr=D("3"),ad_cvr=D(".25"),ad_ctr=D(".2"),ad_cpc=D(".25"),
                   stock=0,dos=None,created=DAY),**override}


def row(n):
    ad = SimpleNamespace(order_items=n,volume=3*n,total_sales=str(10*n),spend=str(n),ad_sales=str(3*n),
                         ad_clicks=4*n,impressions=20*n,ad_orders=n,ad_units=n)
    return SimpleNamespace(advertising=ad)


class Traffic(TestCase):
    def test_browser_aliases_and_independent_units_metric(self):
        old=dict(sessions_browser=0,page_views_browser=4,unit_session_percentage="0.131")
        new=dict(sessions="0",page_views="4",unit_sessions_percentage="0.131")
        self.assertEqual(fields.normalized(new),fields.normalized(old))
        self.assertEqual(_values(old)["sessions"],0)
        self.assertEqual(_values(old)["page_views"],4)
        self.assertIsNone(_values(old)["cvr"])
        self.assertIsNone(fields.normalized(dict(cvr=1,volume_cvr=3))["unit_session_percentage"])
        for bad in (dict(new,sessions_browser=1),dict(new,page_views_browser=None),
                    dict(new,unit_session_percentage=".2"),dict(new,sessions_total=10,sessions_mobile=9)):
            with self.assertRaises(InvalidEvidence):
                fields.normalized(bad)

    def test_missing_schema_is_not_a_revision_but_known_values_are_comparable(self):
        a,b=projection(),projection()
        for key in fields.ALIASES:
            a[0].pop(key)
        self.assertEqual(compare(a,b),{})
        a[0].update(sessions=0,page_views=0,unit_sessions_percentage="0")
        self.assertEqual(compare(a,b),{})
        c=deepcopy(b)
        c[0].update(sessions_browser=2,page_views_browser=3,unit_session_percentage=D(".25"))
        self.assertEqual(compare(b,c),{b[0]["child_asin"]:sorted(fields.ALIASES)})

    def test_tie_and_returned_zero_denominator_are_not_recalculated(self):
        single=row(1)
        _child(single,{DAY:sample()},DAY,DAY)
        t=single.advertising.traffic
        self.assertEqual((t["cvr"],t["volume_cvr"],single.fba_available),("100","300",0))
        self.assertIn("分母为零",t["warnings"]["volume_cvr"])
        one=sample(sessions_total=32,cvr=D(".0312"))
        source=_rates(one,32,one)
        self.assertEqual(source["cvr"],"3.1200")
        self.assertEqual(_rates(one,32)["cvr"],"3.13")
        self.assertIn("超过 100%",fields.notices(t,1,4)["volume_cvr"])

    def test_period_uses_complete_totals_not_mean_rates(self):
        item=row(2)
        entries={DAY:sample(),NEXT:sample(sessions_total=8,page_views_total=19,cvr=D(".125"),stock=8)}
        _child(item,entries,DAY,NEXT)
        t=item.advertising.traffic
        self.assertEqual((t["cvr"],t["volume_cvr"],t["ad_cvr"]),("25.00","75.00","25.00"))
        self.assertEqual((item.fba_available,t["page_views_total"]),(8,"26"))
        entries[DAY]["sessions_total"]=None
        _child(item,entries,DAY,NEXT)
        self.assertIsNone(item.advertising.traffic["cvr"])
        self.assertIsNone(item.advertising.traffic["volume_cvr"])

    def test_only_native_parent_receipt_with_exact_control_totals_is_usable(self):
        facts={DAY:(1,2,3,4,5)}
        valid={(PARENT,DAY):(len(focus.members(PARENT)),0,5,facts[DAY])}
        self.assertEqual(native.totals(PARENT,facts,valid),(0,5,None))
        self.assertEqual(native.totals(PARENT,facts,{})[:2],(None,None))
        self.assertEqual(native.totals(PARENT,{DAY:(1,2,3,5,4)},valid)[:2],(None,None))

    def test_precreation_requires_real_dates_and_missing_is_not_zero(self):
        item=row(1)
        _child(item,{NEXT:sample(created=NEXT)},DAY,NEXT)
        self.assertEqual(item.advertising.traffic["before_creation_days"],1)
        self.assertEqual(item.advertising.traffic["missing_days"],0)
        _child(item,{NEXT:sample(created=None)},DAY,NEXT)
        self.assertEqual(item.advertising.traffic["missing_days"],1)
        self.assertIsNone(item.advertising.traffic["sessions_total"])
        self.assertEqual(fields.created_day("2026-12-02T06:00:00Z"),DAY)
        self.assertIsNone(fields.created_day("2026-12-02 06:00:00"))
        self.assertIsNone(fields.created_day("no-date"))

    def test_matrix_markup_preserves_large_counts_and_flags_anomalies(self):
        source=Path(__file__).resolve().parents[1]/"static"/"v6"/"matrix-targets.js"
        code="""const window={};const assert=require("node:assert/strict");\n"""+source.read_text("utf8")+"""
        const render=traffic=>window.PilotMatrixTargets.traffic({advertising:{traffic}}, String);
        const child=render({sessions_total:"0",page_views_total:"9007199254740993",
            cvr:"1",volume_cvr:"300",natural_orders:-1,natural_share:"-25.00",warnings:{cvr:"分母为零"}});
        assert.equal(child.traffic,"0 / 9,007,199,254,740,993");
        assert.ok(child.conversion.includes("300.00%")&&child.conversion.includes("分母为零"));
        assert.equal(child.natural,"-1 / -25.00%");
        const parent=render({source_note:"缺父体流量原件"});
        assert.ok(parent.traffic.includes("— / —")&&parent.traffic.includes("缺父体流量原件"));
        """
        subprocess.run(["node","-"],input=code,encoding="utf8",check=True,timeout=20)
