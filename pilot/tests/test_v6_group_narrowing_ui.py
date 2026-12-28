"""Offline DOM replay of product list → group → original page, including live intake."""
import json
import shutil
import unittest
from unittest.mock import patch

import test_v6_scoped_words_ui as scoped
import test_v6_term_report_ui as terms


SCENE = scoped.SETUP + r"""
const cut='2026-12-18T07:51:45.000000+00:00',later='2026-12-18T07:56:55.420153+00:00';
const main={scrollTop:0};
let focused=null,valid=true,latest=cut,mutate=()=>{},hold=null,releaseNext;
window.PilotGroupCompare={create:()=>null};
Node.prototype.querySelector=function(key){
  const field=key.match(/^\[data-trp="(.+)"\]$/);
  if(field)return this.all(field[1])[0];
  const id=key.match(/^\[data-term-id="(.+)"\]$/);
  if(id)return this.all('term').find(t=>t.attrs['data-term-id']===id[1]);
};
Node.prototype.closest=function(key){
  if(key==='main')return main;
  for(let cursor=this;cursor;cursor=cursor.parent)if(cursor.tag===key)return cursor;
};
Node.prototype.focus=function(opts){
  assert.ok(this.isConnected);assert.equal(opts.preventScroll,true);focused=this;
};
const settings={search:'  Tea  Cup ',search_mode:'exact',match_type:'BROAD',shared:'SINGLE',
  clicks_min:'1',traffic:'CLICKS_NO_ORDERS',include_partial:true};
const request=async(path,q)=>{
  assert.equal(path,'ads/product-terms');
  calls.push({...q});
  const d=sample(q,!!q.group_id);
  d.targeted_as_of=q.targeted_as_of==='latest'?latest:q.targeted_as_of;
  d.evidence_id=q.group_id?ident(17):fingerprint;
  if(!q.group_id&&!q.term_id){
    d.items=Array.from({length:q.page===1?25:16},(_,i)=>{
      const chosen=q.page===2&&i===9;
      return {...query,query:settings.search,term_id:chosen?query.term_id:ident(100*q.page+i),
        group_id:chosen?g:String(777+100*q.page+i)};
    });
    d.total=41;d.has_more=q.page===1;
  }else if(q.term_id){
    d.term.query=settings.search;
  }else d.items[0].query=settings.search;
  mutate(d,q);
  if(hold?.(q))await new Promise(resolve=>releaseNext=resolve);
  return d;
};
const fromProduct=()=>window.PilotTermReport.mount(host,{...opts,product:select,
  current:()=>valid,request},{ad_type:'SP',start_date:dates[0],end_date:dates.at(-1)});
const prepare=async()=>{
  await fromProduct();assert.equal(calls.at(-1).targeted_as_of,'latest');
  for(const [k,v] of Object.entries(settings)){
    if(k==='include_partial')at(k).checked=v;
    else change(k,v);
  }
  await press('apply');await press('next');
  const q=calls.at(-1);
  assert.equal(q.targeted_as_of,cut);
  assert.equal(q.evidence_id,fingerprint);assert.equal(q.page,2);
  assert.equal(host.all('term').length,16);
  main.scrollTop=145;at('list').scrollTop=225;at('list').scrollLeft=70;at('advanced').open=true;
  latest=later;
  return q;
};
"""

@unittest.skipUnless(shutil.which('node'), 'requires Node.js')
class PinnedProductGroups(unittest.TestCase):
    def scene(self,body):
        terms.DailySearchReport.run_js(self,SCENE+body)

    def test_exact_peers_preserve_verbatim_query_cutoff_and_restore_page(self):
        self.scene(r"""
const original=await prepare();
const stale=at('same-word',9);
await press('same-word',9);
const peer=calls.at(-1);
assert.deepEqual(peer,{start_date:dates[0],end_date:dates.at(-1),page:1,page_size:25,
  ad_type:'SP',search_mode:'exact',search:'  Tea  Cup ',match_type:'ALL',shared:'ALL',targeted_as_of:cut});
assert.equal(text('peer-query'),settings.search);
assert.match(text('peer-header'),/大小写和空格.*清除广告组/);
assert.equal(host.all('term').length,25);
assert.ok(!at('only-group')&&!at('same-word'));
await press('next');
assert.deepEqual(calls.at(-1),{...peer,page:2,evidence_id:fingerprint});
assert.match(text('list'),/原广告组/);
await press('open',9);assert.ok(at('word'),text('results'));
assert.equal(text('word'),settings.search);
assert.equal(calls.at(-1).term_id,query.term_id);
await press('back');
assert.equal(text('peer-query'),settings.search);
main.scrollTop=0;
await press('peer-back');
assert.deepEqual(calls.at(-1),original);
assert.equal(host.all('term').length,16);
assert.equal(at('advanced').open,true);
assert.equal(at('list').scrollTop,225);assert.equal(at('list').scrollLeft,70);assert.equal(main.scrollTop,145);
assert.equal(focused,at('same-word',9));
for(const [k,v] of Object.entries(settings))assert.equal(k==='include_partial'?at(k).checked:at(k).value,v,k);
const count=calls.length;await stale.onclick();assert.equal(calls.length,count);
""")

    def test_exact_peers_from_narrowed_group_keep_both_return_points_and_invalidate_late_reply(self):
        self.scene(r"""
const original=await prepare();
await press('only-group',9);
const narrow={...calls.at(-1),evidence_id:ident(17)};
at('list').scrollTop=37;
const cross=q=>!q.group_id&&q.search_mode==='exact'&&q.match_type==='ALL';
hold=cross;
const pending=press('same-word');
assert.ok(at('peer-back')&&releaseNext);
assert.ok(cross(calls.at(-1))&&!calls.at(-1).campaign_id&&!calls.at(-1).evidence_id);
assert.equal(calls.at(-1).targeted_as_of,cut);
await press('peer-back');
assert.deepEqual(calls.at(-1),narrow);
assert.equal(at('list').scrollTop,37);
releaseNext();await pending;
assert.equal(host.all('term').length,1);
assert.ok(!at('peer-back')&&at('all-groups'));
hold=null;
await press('same-word');
assert.equal(host.all('term').length,25);
await press('peer-back');assert.deepEqual(calls.at(-1),narrow);
await press('all-groups');assert.deepEqual(calls.at(-1),original);
""")

    def test_peer_rejects_broader_results_and_never_opens_fixed_or_redacted_scope(self):
        self.scene(r"""
for(const fault of ['case','space','group','child','release','cutoff','published','denied']){
  latest=cut;mutate=()=>{};
  const original=await prepare();
  mutate=(d,q)=>{
    if(q.match_type!=='ALL')return;
    if(fault==='denied')throw Object.assign(Error('private'),{name:'FocusDenied'});
    if(fault==='case')d.items[0].query=d.items[0].query.toLowerCase();
    if(fault==='space')d.items[1].query=d.items[1].query.trim();
    if(fault==='group')d.items[1].group_id=d.items[0].group_id;
    if(fault==='child')d.product.child_asin='B099999999';
    if(fault==='release')d.release_id++;
    if(fault==='cutoff')d.targeted_as_of=later;
    if(fault==='published')d.published_at=atTime;
  };
  await press('same-word',9);
  assert.ok(at('retry')&&!at('term')&&!at('export')&&at('peer-back'),fault);
  await press('peer-back');assert.deepEqual(calls.at(-1),original);
}
delete window.PilotGroupCompare;
await mount(()=>{},true);
assert.ok(at('term')&&!at('same-word'));
for(const hidden of ['原词含受限信息','X [受限商品]','x'.repeat(161),'line\nbreak']){
  await mount(d=>{d.items[0].query=hidden;});
  assert.ok(at('term')&&!at('same-word'));
}
""")

    def test_unapplied_text_date_and_numeric_drafts_block_export_even_in_flight(self):
        self.scene(r"""
const exported=[],aborted=[];
await window.PilotTermReport.mount(host,{...opts,product:select,request,
  exportTerms:async(button,data,read)=>{
    try{await read(2);exported.push(data.search);}
    catch{aborted.push('changed');}
  }},{ad_type:'SP',start_date:dates[0],end_date:dates.at(-1)});
const button=at('export');
for(const [key,edit] of [['search',' Tea '],['from',dates[1]],['to',dates[5]],['match_type','EXACT'],
  ['shared','SINGLE'],['search_mode','exact'],['traffic','CLICKS_NO_ORDERS'],['spend_max','8.20']]){
  const ctrl=at(key),was=ctrl.value;
  ctrl.value=edit;ctrl.oninput();
  assert.equal(button.disabled,true,key);
  assert.match(text('message'),/查询.*导出/);
  const before=calls.length;
  await button.onclick();assert.equal(calls.length,before);
  ctrl.value=was;ctrl.onchange();
  assert.equal(button.disabled,false,key);
}
at('include_partial').checked=true;at('include_partial').onchange();
assert.ok(button.disabled);
at('include_partial').checked=false;at('include_partial').onchange();
at('search').value='  Tea  Cup '; // Also catch a programmatic edit without an event.
await button.onclick();assert.ok(button.disabled&&!exported.length);
await press('apply');assert.equal(text('message'),'');assert.ok(!at('export').disabled);
hold=q=>q.page===2;
const pending=press('export');assert.ok(releaseNext);
change('search','draft');
releaseNext();await pending;
assert.ok(at('export').disabled&&!exported.length&&aborted.length===1);
hold=null;await press('reset');assert.ok(!at('export').disabled);
await press('export');assert.deepEqual(exported,['']);
hold=q=>q.page===1;
change('search','submitted');const flight=press('apply');
change('search','edited while loading');change('from',dates[1]);
releaseNext();await flight;
assert.equal(at('search').value,'edited while loading');
assert.equal(at('from').value,dates[1]);
assert.ok(at('export').disabled);assert.match(text('message'),/查询.*导出/);
change('search','submitted');change('from',dates[0]);
assert.ok(!at('export').disabled);
""")

    def test_narrow_and_back_revalidate_cutoff_filters_and_original_list(self):
        self.scene(r"""
const page=await prepare();
const stale=at('only-group',9);
await press('only-group',9);
const selected=calls.at(-1);
assert.equal(selected.page,1);
assert.equal(selected.group_id,g);assert.equal(selected.campaign_id,c);
assert.equal(selected.targeted_as_of,cut);assert.ok(!selected.evidence_id);
for(const [k,v] of Object.entries(settings))assert.equal(selected[k],v,k);
assert.equal(host.all('term').length,1);
await press('term');
assert.ok(at('word'),text('results'));
assert.equal(calls.at(-1).targeted_as_of,cut);
assert.equal(calls.at(-1).evidence_id,ident(17));
await press('back');
change('search','other');at('advanced').open=false;
await press('apply');
assert.equal(calls.at(-1).search,'other');
assert.equal(calls.at(-1).targeted_as_of,cut);
const back=at('all-groups');
main.scrollTop=0;
await press('all-groups');
assert.deepEqual(calls.at(-1),page);
assert.equal(host.all('term').length,16);
for(const [k,v] of Object.entries(settings))assert.equal(k==='include_partial'?at(k).checked:at(k).value,v,k);
assert.equal(at('advanced').open,true);
assert.equal(main.scrollTop,145);assert.equal(at('list').scrollTop,225);assert.equal(at('list').scrollLeft,70);
assert.ok(focused===at('only-group',9));
const count=calls.length;stale.onclick();back.onclick();assert.equal(calls.length,count);
await press('prev');assert.equal(calls.at(-1).targeted_as_of,cut);
assert.equal(calls.at(-1).evidence_id,fingerprint);
await press('reset');assert.equal(calls.at(-1).targeted_as_of,'latest');
assert.equal(calls.at(-1).evidence_id,undefined);
""")

    def test_drift_and_refused_narrow_never_retry_latest_implicitly(self):
        self.scene(r"""
for(const fault of ['cutoff','release','child','refused']){
  latest=cut;mutate=()=>{};
  const original=await prepare();
  mutate=(d,q)=>{
    if(!q.group_id)return;
    if(fault==='refused')throw Error('changed');
    if(fault==='cutoff')d.targeted_as_of=later;
    if(fault==='release')d.release_id++;
    if(fault==='child')d.product.child_asin='B000000002';
  };
  await press('only-group',9);
  assert.ok(at('retry')&&!at('term')&&!at('export'),fault);
  await press('retry');assert.equal(calls.at(-1).targeted_as_of,cut);
  assert.ok(at('retry')&&!at('term'));
  await press('all-groups');assert.deepEqual(calls.at(-1),original);
  assert.equal(host.all('term').length,16);
}
for(const fault of ['cutoff','release','evidence','rows','calendar','refused']){
  latest=cut;mutate=()=>{};
  const original=await prepare();await press('only-group',9);
  const n=calls.length;
  mutate=d=>{
    if(fault==='refused')throw Error('not authorized');
    if(fault==='cutoff')d.targeted_as_of=later;
    if(fault==='release')d.release_id++;
    if(fault==='evidence')d.evidence_id=ident(20);
    if(fault==='rows')d.items.reverse();
    if(fault==='calendar')d.days[4].term_expected_groups++;
  };
  await press('all-groups');
  assert.equal(calls.length,n+1);assert.deepEqual(calls.at(-1),original);
  assert.ok(at('retry')&&!at('term')&&!at('join')&&!at('export'),fault);
}
""")

    def test_failed_return_retries_the_original_page_cutoff_rows_and_focus(self):
        self.scene(r"""
for(const [enter,back] of [['only-group','all-groups'],['same-word','peer-back']]){
  latest=cut;mutate=()=>{};
  const original=await prepare();
  await press(enter,9);
  mutate=d=>d.items.reverse();
  await press(back);
  assert.ok(at('retry')&&!at('term'));
  assert.match(text('retry'),/原回执/);
  const stale=at('latest');
  assert.ok(stale);
  await press('retry');
  assert.deepEqual(calls.at(-1),original);
  assert.ok(at('retry')&&!at('export')&&!at('term'));
  mutate=()=>{};
  await press('retry');
  assert.deepEqual(calls.at(-1),original);
  assert.equal(host.all('term').length,16);
  assert.equal(at('list').scrollTop,225);
  assert.equal(at('list').scrollLeft,70);
  assert.equal(focused,at(enter,9));
  const n=calls.length;
  await stale.onclick();
  assert.equal(calls.length,n);
  await press(enter,9);
  mutate=d=>{d.evidence_id=ident(300);};
  await press(back);
  mutate=()=>{};
  await press('latest');
  const fresh=calls.at(-1);
  assert.equal(fresh.targeted_as_of,'latest');
  assert.equal(fresh.page,1);assert.equal(fresh.evidence_id,undefined);
  for(const [k,v] of Object.entries(settings))assert.equal(fresh[k],v,k);
  assert.equal(host.all('term').length,25);
}
""")

    def test_detail_and_page_retry_do_not_jump_to_a_new_list_or_a_different_group(self):
        self.scene(r"""
const original=await prepare();
mutate=()=>{throw Error('temporary');};
await press('open',9);
const details=calls.at(-1);
assert.ok(at('back')&&at('retry')&&!at('latest'));
mutate=()=>{};
await press('retry');
assert.deepEqual(calls.at(-1),details);
assert.ok(at('word'));
await press('back');
mutate=()=>{throw Error('temporary');};
await press('prev');
assert.ok(at('retry')&&at('latest'));
mutate=()=>{};
await press('retry');
assert.deepEqual(calls.at(-1),{...original,page:1});
await press('next');await press('only-group',9);
const grouped={...calls.at(-1),evidence_id:ident(17)};
await press('same-word');
mutate=()=>{throw Error('temporary');};
await press('peer-back');
assert.ok(at('retry')&&!at('latest'));
mutate=()=>{};
await press('retry');assert.deepEqual(calls.at(-1),grouped);
await press('all-groups');assert.deepEqual(calls.at(-1),original);
""")

    def test_product_drafts_survive_all_list_actions_and_can_be_reverted_or_applied(self):
        self.scene(r"""
const exports=[],joined=[];
await window.PilotTermReport.mount(host,{...opts,product:select,request,join:t=>joined.push(t),
  exportTerms:async(b,d)=>exports.push(d.search)},{ad_type:'SP',start_date:dates[0],end_date:dates.at(-1)});
const original=calls.length;
change('search',' NEW FILTER ');change('spend_max','10.00');change('from',dates[1]);
for(const key of ['next','open','term','same-word','only-group','join','export']){
  const control=at(key);assert.ok(control,key);
  await control.onclick();
  assert.equal(calls.length,original);
  assert.equal(at('search').value,' NEW FILTER ');
  assert.equal(at('spend_max').value,'10.00');
  assert.equal(at('from').value,dates[1]);
  assert.match(text('message'),/查询.*撤销.*翻页.*导出/);
  assert.ok(at('export').disabled);
}
assert.deepEqual(exports,[]);assert.deepEqual(joined,[]);
await press('undo-filter');
assert.equal(at('search').value,'');assert.equal(at('from').value,dates[0]);
assert.equal(at('spend_max').value,'');assert.equal(text('message'),'');
assert.ok(!at('export').disabled&&!at('undo-filter'));
await press('next');await press('only-group',9);
const before=calls.length;
change('search','pending');
await at('all-groups').onclick();
assert.equal(calls.length,before);
assert.equal(at('search').value,'pending');assert.ok(at('export').disabled);
await press('apply');
assert.equal(calls.at(-1).search,'pending');assert.equal(calls.at(-1).group_id,g);
assert.ok(!at('export').disabled&&!at('undo-filter'));
await press('export');assert.deepEqual(exports,['pending']);
""")

    def test_draft_while_failed_read_is_pending_cannot_be_erased_by_retry(self):
        self.scene(r"""
await prepare();
hold=q=>q.page===1;
mutate=d=>{d.evidence_id=ident(400);};
const wait=press('prev');
change('search','unsent');change('spend_max','3.2');
releaseNext();await wait;
assert.ok(at('retry')&&at('undo-filter'));
const n=calls.length;
await at('retry').onclick();assert.equal(calls.length,n);
assert.equal(at('search').value,'unsent');assert.equal(at('spend_max').value,'3.2');
await press('undo-filter');
assert.equal(at('search').value,settings.search);assert.equal(at('spend_max').value,'');
hold=null;mutate=()=>{};
await press('retry');
assert.equal(calls.at(-1).targeted_as_of,cut);
assert.equal(calls.at(-1).evidence_id,fingerprint);
assert.ok(at('term')&&!at('retry'));
""")

    def test_reset_new_window_and_late_responses_cannot_restore_old_group(self):
        self.scene(r"""
const original=await prepare();hold=q=>!!q.group_id;
const pending=press('only-group',9);
assert.ok(releaseNext&&at('all-groups'));
await press('all-groups');assert.deepEqual(calls.at(-1),original);
releaseNext();await pending;assert.equal(host.all('term').length,16);assert.ok(!at('all-groups'));
hold=null;await press('only-group',9);
hold=q=>!q.group_id&&q.page===2;
const waiting=press('all-groups');await press('reset');
releaseNext();await waiting;
assert.equal(host.all('term').length,25);assert.ok(!at('all-groups'));
assert.equal(calls.at(-1).targeted_as_of,'latest');
hold=null;await press('only-group');
assert.equal(calls.at(-1).targeted_as_of,later);
const n=calls.length;
valid=false;await press('all-groups');
assert.equal(calls.length,n);
""")

    def test_shared_report_zero_projected_rows_does_not_mean_the_report_was_empty(self):
        from test_v6_focus_link_integrity import FocusLinkIntegrity, LAST, terms as backend
        from v6_data_routes import public

        source=FocusLinkIntegrity()
        self.addCleanup(source.doCleanups)
        source.setUp()
        first,last=source.rows
        def read():
            return public(source.read(group=None,campaign=None))
        # Real _focus_counts on two nine-row account reports. No approved
        # product group, then one with zero matching rows, then disjoint days.
        source.rows=[]
        unlinked=read()
        self.assertEqual(unlinked["product"]["matched_days"],0)
        self.assertEqual([d["rows"] for d in unlinked["days"]],[0,0])
        source.rows=[last]
        linked=read()
        self.assertEqual(linked["product"]["available_days"],1)
        source.rows=[first]
        with patch.object(backend,"_period",return_value=backend._period(None,None,[LAST])):
            disjoint=read()
        self.assertEqual((disjoint["product"]["matched_days"],disjoint["product"]["available_days"]),(1,0))
        batch=json.dumps([unlinked,linked,disjoint],ensure_ascii=False)
        terms.DailySearchReport.run_js(self,"const batch="+batch+";"+r"""
for(const [i,data] of batch.entries()){
  const p=data.product;
  window.RuiyiFocus={enabled:true,parents:[p.parent_asin],children:[p.child_asin]};
  await window.PilotTermReport.mount(host,{
    ...opts,store:data.store_id,stage:data.stage,release:data.release_id,product:p,request:async()=>data
  },{ad_type:'SP',start_date:data.start_date,end_date:data.end_date});
  assert.ok(!at('retry')&&!at('term')&&!at('export'),text('results'));
  assert.doesNotMatch(text('results'),/均为空|报表为空|0 个组词组合|全店原始行数/);
  if(i===0){
    assert.match(text('empty'),/没有匹配的来源组/);
    assert.match(text('receipts'),/已收原词回执.*无商品匹配/);
  }
  if(i===1){
    assert.match(text('empty'),/关联组没有匹配的原词/);
    assert.match(text('receipts'),/已核范围无匹配/);
  }
  if(i===2)assert.match(text('empty'),/商品关联的日期缺少原词回执/);
}
""")

    def test_no_group_link_does_not_assert_missing_receipt_or_zero_activity(self):
        self.scene(r"""
await mount((d,q)=>{
  d.targeted_as_of=cut;
  precise(d,q);
  if(q.term_id)Object.assign(d.items[3],{linked:false,child_asins:[],product_count:null});
});
await press('term');await press('day',3);
assert.match(at('day',3).textContent,/未核关联/);
assert.match(text('selected'),/未核实该组当日原词回执/);
assert.doesNotMatch(text('selected'),/本组缺回执|已核无匹配|报表为空/);
assert.ok(!at('join')&&!at('targets')&&!at('term-log'));
""")
