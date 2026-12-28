"""The PC selection label cannot borrow the newest publication timestamp."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node.js required for PC adapter")
class ReceiptTimes(unittest.TestCase):
    def test_real_adapter_selection_and_card_rules(self):
        source = (Path(__file__).parents[1] / "static/v5-workbench.js").read_text("utf8")
        source = source.split("PilotV5.start();")[0].replace(
            "return {start, openProducts,", "return {selectionReceiptTime, trendChange, reviewNote, reviewFields, amountReview, reviewAnchor,")
        harness = """
const document={documentElement:{dataset:{v6Pg:'1'}}};
const assert=require('node:assert/strict');
const fmtFixed=(n,d,s)=>n.toFixed(2)+s;
"""
        checks = r"""
const make=(day,stamp)=>({day,captured_at:stamp,child_count:28});
const dates=Array.from({length:12},(_,i)=>'2026-12-'+String(i+1).padStart(2,'0'));
const rows=dates.map(d=>make(d,'2026-12-14T18:51:01-08:00'));
rows[10].captured_at='2026-12-15T02:35:13Z';
rows[11].captured_at='2026-12-14T23:01:35-08:00';
const times=(receipts,first=dates[0],last=dates[11],days=12)=>PilotV5.selectionReceiptTime({
  receipts,period:{start_date:first,end_date:last},days,
  data:{product_received_at:'2026-12-21T01:51:12-08:00'}
});
assert.deepEqual(times([...rows].reverse()),{label:'2026-12-14',full:'2026-12-14 18:35:13 至 23:01:35'});
assert.equal(times(rows.slice(1)),null);
assert.equal(times([rows[1],...rows.slice(1)]),null);
for(const invalid of [{child_count:null},{child_count:0},{captured_at:'2026-12-15T09:35:13'}]){
  assert.equal(times([{...rows[0],...invalid},...rows.slice(1)]),null);
}
const cross=[make('2026-12-13','2026-12-14T23:50:12-08:00'),make('2026-12-14','2026-12-16T08:05:09Z')];
assert.equal(times(cross,cross[0].day,cross[1].day,2).label,'2026-12-14 至 2026-12-16');
const fall=[make('2026-10-31','2026-11-01T01:30:00-07:00'),make('2026-11-01','2026-11-01T01:30:00-08:00')];
assert.match(times(fall,fall[0].day,fall[1].day,2).full,/GMT-7.*GMT-8/);
const ratio={display_change:'-0.11',display_change_unit:'pp',change_pct:'-0.39'};
assert.equal(PilotV5.trendChange(ratio,'acos'),'-0.11 个百分点');
assert.equal(PilotV5.trendChange({...ratio,display_change:null},'acos'),'—');
assert.equal(PilotV5.trendChange({...ratio,display_change_unit:'%'},'tacos'),'—');
assert.equal(PilotV5.trendChange({display_change:'0.58',display_change_unit:'%'},'roas'),'+0.58%');
const checked={...rows[0],captured_at:'2026-12-21T18:11:00-08:00',
  review:{checkpoint:8,scope_children:28,changed_children:1,changed_metrics:['spend','ads_sp_cost'],
    reviewed_at:'2026-12-21T18:11:00-08:00',selected_at:'2026-12-21T18:11:00-08:00'}};
assert.equal(PilotV5.reviewNote(checked),'D+8 复核 · 1 款修订');
assert.equal(PilotV5.reviewFields(checked),'广告花费、SP 花费');
assert.equal(PilotV5.amountReview({...checked,review:{...checked.review,changed_children:5,changed_amount_children:1}}),'主要金额变动 1 款');
assert.equal(PilotV5.amountReview({...checked,review:{...checked.review,changed_amount_children:0}}),'主要金额未变');
const unchanged={...rows[0],review:{checkpoint:3,scope_children:28,changed_children:0,
    reviewed_at:'2026-12-21T18:11:00-08:00'}};
assert.equal(PilotV5.reviewNote(unchanged),'D+3 固化 · 无变化');
assert.equal(times([unchanged],dates[0],dates[0],1).full,'2026-12-14 18:51:01');
const mixed={...checked,review:{...checked.review,checkpoint:-1,scope_children:8,
    mixed_source:true,oldest_at:rows[0].captured_at}};
assert.equal(times([mixed],dates[0],dates[0],1).label,'2026-12-14 至 2026-12-21');
assert.equal(PilotV5.reviewNote(mixed),'手动复核 · 8 款中 1 款修订');
const sibling={...mixed,child_count:1,review:{...mixed.review,changed_children:0,scope_children:0,
     reviewed_at:null,checkpoint:null,mixed_source:false,selected_at:rows[0].captured_at}};
assert.equal(PilotV5.reviewNote(sibling),'');
assert.equal(times([sibling],dates[0],dates[0],1).full,'2026-12-14 18:51:01');
assert.equal(times([{...sibling,review:{...sibling.review,oldest_at:'bogus'}}],dates[0],dates[0],1),null);
// Navigate by Pacific version clock, never the current machine clock.
const plan=(rows,at='2026-12-22T10:22:21-08:00')=>PilotV5.reviewAnchor(rows[0].day,rows.at(-1).day,at,rows);
assert.equal(plan(rows).date,'2026-12-07');
assert.match(plan(rows).note,/D\+15.*2026-12-22 18:35/);
assert.match(plan(rows,'2026-12-23T02:35:00Z').label,/到期/);
assert.equal(plan([{day:'2026-12-09'}]).date,'2026-12-09');
assert.match(plan([{day:'2026-12-09'}]).note,/D\+15.*2026-12-24/);
assert.match(plan([{day:'2026-12-19'}]).note,/D\+3.*2026-12-22 18:35/);
assert.match(plan([{day:'2026-10-22'}]).label,/已过/);
assert.match(plan([{day:'2026-10-23'}]).note,/D\+60/);
assert.match(plan([{...checked,day:'2026-12-13'}],'2026-12-21T18:20:00-08:00').note,/D\+15/);
assert.equal(plan([{day:'2026-12-23'}]),null);
assert.equal(plan(rows,'broken'),null);
"""
        result = subprocess.run(["node","-"],input=harness+source+checks,encoding="utf8",
                                capture_output=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
