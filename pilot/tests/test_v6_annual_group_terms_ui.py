"""PC group drawer: authorize all dates, then show one server-side annual result."""
from datetime import timedelta
import json
import shutil
import unittest
from unittest.mock import patch

from fastapi import HTTPException
import test_v6_mcp_terms as data
import test_v6_term_report_ui as ui
import v6_ad_routes as ad
import v6_focus as focus
import v6_mcp_product as product
import v6_mcp_terms as terms
import v6_product_terms as membership
from v6_data_routes import public
from v6_metrics import bounds
from v6_store import digest


class AnnualGroup(unittest.TestCase):
    def test_real_scope_gate_includes_every_day_and_rejects_one_unauthorized_day(self):
        # Do not stub require_focus_group or focus_links. The synthetic PG
        # cursor supplies dated SP linkage evidence and one sealed term day.
        first=data.FIRST
        dates=[first+timedelta(days=i) for i in range(365)]
        last=dates[-1]
        sid=data.SCOPE[1]
        ctx=dict(data.CTX,first=first,last=last,release_kind="focus",release_id=focus.MIN_RELEASE,
                 published=bounds(last)[1]+timedelta(hours=2),scope_id=focus.data_scope(sid),
                 batches={d:digest(str(d)) for d in dates})
        child=sorted(focus.CHILDREN)[0]
        proof=[(d,"90","91",True,[child],[child]) for d in dates]
        term=data.term(day=last)
        db=data.database([data.receipt(last)],[(1,*term)],[(None,*term),(last,*term)],
                         [("keyword","tap","broad","1",1,2,*data.METRICS)])
        original=db.execute.side_effect
        def execute(sql,args=None):
            if "WITH product_ads" in sql:
                self.assertEqual((args["first"],args["last"],args["campaign"],args["grp"]),
                                 (first,last,"90","91"))
                self.assertIn("v6.focus_release_day",sql)
                return iter(proof)
            if "SELECT w.day,count(*)" in sql:
                self.assertEqual((args[0],args[2],args[3]),([last],["90"],["91"]))
                return iter([(last,1)])
            return original(sql,args)
        db.execute.side_effect=execute
        refs={(d,ad.PRODUCT,""):ad.Batch(d,ad.PRODUCT,"","captured",digest(str(d)),"linked",source="response")
              for d in dates}
        qualifiers=dict(ad_type="SP",campaign_id="90",group_id="91",profile_id=data.SCOPE[2])
        with patch.object(focus,"active",return_value=True),patch.object(focus,"independent",return_value=True), \
             patch.object(membership,"select_batches",return_value=refs),patch.object(product,"selected",return_value={}):
            report=terms.read(db,ctx,first,last,**qualifiers)
            windows=[c.args[1][3:5] for c in db.execute.call_args_list if c.args[0]==terms._BATCHES]
            self.assertEqual(len(windows),6)
            self.assertEqual(sum((b-a).days+1 for a,b in windows),365)
            self.assertEqual((report["expected_days"],report["total"],report["covered_days"]),(365,1,1))
            args=dict(**qualifiers,evidence_id=report["evidence_id"],term_id=report["items"][0]["term_id"],
                      detail_date=last)
            detail=terms.read(db,ctx,first,last,**args)
            self.assertEqual((len(detail["items"]),detail["target_total"]),(365,1))
            proof.pop(198)
            for query in (qualifiers,args):
                with self.assertRaises(HTTPException) as denied:
                    terms.read(db,ctx,first,last,**query)
                self.assertEqual(denied.exception.status_code,403)
            with self.assertRaises(HTTPException) as denied:
                terms.read(db,ctx,first,last+timedelta(days=1),**qualifiers)
            self.assertEqual(denied.exception.status_code,422)
        if not shutil.which("node"):
            self.skipTest("requires Node.js")
        records=json.dumps(public([report,detail]),ensure_ascii=False)
        ui.DailySearchReport.run_js(self,"const records="+records+r""";
const [report,detail]=records;
window.RuiyiFocus={enabled:true};
const initial={ad_type:'SP',campaign_id:'90',group_id:'91',
  start_date:report.start_date,end_date:report.end_date};
await open(q=>q.term_id?detail:report,initial,{store:report.store_id,release:report.release_id});
assert.equal(calls.length,1);
assert.deepEqual(calls[0],{...initial,page:1,page_size:25});
assert.equal(at('type').disabled,true);
assert.equal(host.all('term').length,1);
assert.equal(at('all-groups'),undefined);
await press('term');
assert.equal(host.all('day').length,365);
assert.equal(calls.at(-1).evidence_id,report.evidence_id);
assert.equal(calls.at(-1).group_id,'91');
assert.equal(calls.at(-1).detail_date,report.end_date);
await press('back');
change('from',report.end_date);
await press('apply');
assert.equal(calls.at(-1).start_date,report.end_date);
assert.equal(calls.at(-1).campaign_id,'90');
await press('reset');
assert.deepEqual(calls.at(-1),calls[0]);
""")

    @unittest.skipUnless(shutil.which("node"),"requires Node.js")
    def test_only_fixed_sp_group_changes_and_never_retries_with_a_wider_scope(self):
        ui.DailySearchReport.run_js(self,r"""
const year={start_date:'2025-12-16',end_date:'2026-12-15'};
const locked={...year,campaign_id:c,group_id:g,ad_type:'SP'};
const deny=()=>{throw Object.assign(new Error('denied'),{name:'FocusDenied'});};
for(const selection of [year,{...year,ad_type:'SP',campaign_id:c},{...locked,ad_type:'SB'}]){
  await open(deny,selection);
  assert.match(text('message'),/62 天/);
}
assert.equal(calls.length,0);
window.RuiyiFocus={enabled:true};
await open(deny,{...locked,start_date:'2025-12-15'});
assert.match(text('message'),/365 天/);
assert.equal(calls.length,0);
await open(deny,{...locked,group_id:undefined});
assert.equal(calls.length,0);
await open(deny,locked);
assert.equal(calls.length,1);
assert.match(text('results'),/超出试点范围/);
assert.ok(!at('term')&&!at('all-groups'));
await press('retry');
assert.deepEqual(calls[1],calls[0]);
change('from','2025-12-15');await press('apply');
assert.equal(calls.length,2);
change('from','2026-10-14');await press('apply');
assert.equal(calls.length,3);
assert.deepEqual(calls.at(-1),{...locked,start_date:'2026-10-14',page:1,page_size:25});
""")
