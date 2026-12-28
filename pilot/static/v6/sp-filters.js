/* PC filters for one product's SP report. Matching, ordering and export are
   based on the server selection, never the rows of the current page. */
(() => {
  'use strict';
  const choices = {
    config_state: ['state','快照状态',{ALL:'全部快照状态',enabled:'已启用',paused:'已暂停',archived:'已归档',unknown:'状态待核'}],
    period_status: ['status','数据范围',{ALL:'全部数据范围',complete:'完整区间',partial:'部分记录',pending:'待返回',config:'仅配置'}],
    amount_basis: ['basis','数值筛选口径',{complete:'仅完整区间',observed:'包含已观测小计'}],
    order_by: ['order','排序',{cost_desc:'花费降序',cost_asc:'花费升序',orders_desc:'订单降序',
      acos_desc:'ACOS 降序',sales_desc:'广告销售额降序',name_asc:'名称升序'}]
  };
  const limits = {cost:'花费（USD）',orders:'订单数',acos:'ACOS（%）'};
  const defaults = Object.fromEntries(Object.entries(choices).map(([key,[,,options]])=>[key,Object.keys(options)[0]]));
  const decimal = /^(?:[0-9]{1,24}(?:\.[0-9]{1,4})?|\.[0-9]{1,4})$/;
  const integer = /^[0-9]{1,19}$/;
  const scale = value => {
    const [whole,fraction='']=value.split('.');
    return BigInt((whole||'0')+fraction.padEnd(4,'0'));
  };
  const same = (a,b) => Object.keys(a).length===Object.keys(b).length&&Object.keys(a).every(k=>a[k]===b[k]);
  const node = (tag,cls,...content) => {
    const el=document.createElement(tag);
    if(cls)el.className=cls;
    el.append(...content);
    return el;
  };
  const mark = (key,el) => {el.dataset.sf=key;return el;};
  const button = (key,text,cls) => {
    const el=mark(key,node('button',cls,text));
    el.type='button';
    return el;
  };
  function parse(raw) {
    const filters={};
    const keyword=(raw.keyword||'').trim();
    if(keyword){
      if([...keyword].length>120||/[\p{C}\p{Z}]/u.test(keyword.replaceAll(' ','')))
        return {error:'名称或 ID 最多 120 个可显示字符。',field:'keyword'};
      filters.keyword=keyword;
    }
    for(const [key,[,name,options]] of Object.entries(choices)){
      const value=raw[key]??defaults[key];
      if(!Object.hasOwn(options,value))return {error:'请重新选择'+name+'。',field:key};
      if(value!==defaults[key])filters[key]=value;
    }
    for(const [key,label] of Object.entries(limits)){
      const min='min_'+key,max='max_'+key;
      for(const field of [min,max]){
        const value=raw[field];
        if(value===undefined||value==='')continue;
        if(!(key==='orders'?integer:decimal).test(value)){
          return {field,error:label+(key==='orders'?'需为 19 位以内的非负整数。':'需为非负数，整数最多 24 位，小数最多 4 位。')};
        }
        filters[field]=value;
      }
      if(filters[min]&&filters[max]&&scale(filters[min])>scale(filters[max]))
        return {error:label+'下限不能高于上限。',field:min};
    }
    return {filters};
  }
  function label(key,value) {
    if(key==='keyword')return '搜索 · '+value;
    if(choices[key])return choices[key][1]+' · '+choices[key][2][value];
    const [edge,measure]=key.split('_');
    return limits[measure]+(edge==='min'?' ≥ ':' ≤ ')+value;
  }
  let sequence=0;
  function create({data,current,apply,download,session={}}) {
    const form=mark('toolbar',node('form','sf-toolbar'));
    const groups=data.level==='groups';
    const entity=groups?'广告组':'活动';
    form.setAttribute('aria-label','SP 推广商品日报 · '+entity+'筛选');
    form.noValidate=true;
    form.autocomplete='off';
    const original=data.filters;
    const chosen=data.selection_id;
    const total=data.total;
    if(!['groups','campaigns'].includes(data.level)||!original||Array.isArray(original)||
       typeof original!=='object'||!Object.values(original).every(v=>typeof v==='string')||
       !same(parse(original).filters||{invalid:true},original)||
       typeof chosen!=='string'||!chosen||!Number.isSafeInteger(total)||total<0||
       !Number.isSafeInteger(data.unfiltered_total)||data.unfiltered_total<total){
      form.append(mark('error',node('span','sf-error','未能核对筛选范围，请重新读取日报。')));
      return form;
    }
    const applied={...original};
    const position=JSON.stringify([data.store_id,data.stage,data.release_id,data.start_date,data.end_date,
      data.parent_asin,data.child_asin,data.category,!!data.unassigned,data.level,data.campaign_id,data.ad_group_id]);
    const saved=()=>session.spFilters?.get(position);
    const active=()=>form.isConnected&&current()&&chosen===data.selection_id&&total===data.total&&same(data.filters,applied);
    const fields={};
    function input(key,caption,placeholder,type='text'){
      const el=fields[key]=mark(key,node('input'));
      el.type=type;
      el.placeholder=placeholder;
      el.setAttribute('aria-label',caption);
      return el;
    }
    for(const [key,[marker,caption,items]] of Object.entries(choices)){
      const select=fields[key]=mark(marker,node('select'));
      select.setAttribute('aria-label',caption);
      for(const [value,name] of Object.entries(items))select.add(new Option(name,value));
    }
    const keyword=input('keyword',entity+'或关联名称、ID',groups?'组名、活动名或 ID':'活动、广告组名称或 ID','search');
    const submit=button('submit','查询','vp-primary');
    submit.type='submit';
    const advanced=button('advanced','高级筛选','vp-soft');
    const reset=button('reset','重置','vp-link');
    const save=button('save','保存方案','vp-soft');
    const restore=button('restore','恢复方案','vp-soft');
    const exp=button('export',total?'导出全部匹配（'+total.toLocaleString('en-US')+'）':'导出全部匹配','vp-teal');
    save.title='仅保留本次商品和当前位置的一个方案，再次保存会替换。';
    restore.title='恢复并查询此前在此位置保存的条件。';
    const ranges=mark('ranges',node('div','sf-ranges'));
    ranges.id='sf-ranges-'+(++sequence);
    advanced.setAttribute('aria-controls',ranges.id);
    function expand(open){
      ranges.hidden=!open;
      advanced.setAttribute('aria-expanded',String(open));
      advanced.textContent=open?'收起筛选':'高级筛选';
    }
    expand(false);
    for(const [key,name] of Object.entries(limits)){
      const min=input('min_'+key,name+'下限','下限'),max=input('max_'+key,name+'上限','上限');
      min.inputMode=max.inputMode=key==='orders'?'numeric':'decimal';
      ranges.append(node('div','sf-range',node('span','',name),node('div','sf-pair',min,'至',max)));
    }
    ranges.append(node('label','sf-range','数值筛选口径',fields.amount_basis),
      node('div','vp-sub sf-guide','上下限均含边界。默认只筛完整区间。选择包含小计时按已返回的值筛选，缺值不当作 0，广告销售额不大于 0 时 ACOS 不参与筛选。'));
    const tags=mark('tags',node('div','sf-tags'));
    const feedback=mark('feedback',node('span','vp-sub sf-feedback'));
    const error=mark('error',node('span','sf-error'));
    feedback.setAttribute('role','status');
    error.setAttribute('role','alert');
    error.id='sf-error-'+sequence;
    const hint=node('div','vp-sub sf-hint',groups?'按本组或所属活动的名称、ID 查找。':'组名或组 ID 只定位活动，保留当前商品在该活动的合计。',
      '状态取自快照。');
    const actions=node('div','sf-actions',save,restore,exp);
    form.append(node('div','sf-line',node('div','sf-query',keyword,submit),fields.config_state,
      fields.period_status,fields.order_by,advanced,reset,actions),ranges,tags,
      node('div','sf-info',hint,feedback,error));
    const chips=[];
    let busy=false,exportFailed=false;
    const write=filters=>{
      for(const [key,field] of Object.entries(fields))field.value=filters[key]??defaults[key]??'';
    };
    const read=()=>parse(Object.fromEntries(Object.entries(fields).map(([k,v])=>[k,v.value])));
    function sync(message='',issue=''){
      const draft=read(),changed=!!draft.error||!same(draft.filters,applied);
      for(const field of Object.values(fields)){
        field.disabled=busy;
        field.removeAttribute('aria-invalid');
        field.removeAttribute('aria-describedby');
      }
      advanced.disabled=submit.disabled=reset.disabled=save.disabled=busy;
      restore.disabled=busy||!saved();
      exp.disabled=busy||changed||!total||exportFailed;
      for(const chip of chips)chip.disabled=busy||changed;
      error.hidden=!issue;
      error.textContent=issue;
      feedback.textContent=issue?'':message||(changed?'条件未应用，请先查询或重置。':'');
      feedback.hidden=!feedback.textContent;
    }
    function checked(){
      const result=read();
      if(!result.error)return result.filters;
      sync('',result.error);
      const field=fields[result.field];
      if(ranges.contains(field))expand(true);
      field.setAttribute('aria-invalid','true');
      field.setAttribute('aria-describedby',error.id);
      field.focus();
      return null;
    }
    async function update(filters){
      if(busy||!active()||!filters)return;
      write(filters);
      busy=true;
      sync('正在查询…');
      let failed=false;
      try{await apply({...filters});}
      catch{failed=true;}
      finally{
        busy=false;
        if(form.isConnected)sync('',failed?'筛选未完成，请重新读取日报。':'');
      }
    }
    for(const [key,value] of Object.entries(applied)){
      const text=label(key,value);
      const chip=button('remove-'+key,text+' ×','vp-filter-chip');
      chip.setAttribute('aria-label','移除'+text);
      chip.onclick=()=>{
        const next={...applied};
        delete next[key];
        return update(next);
      };
      chips.push(chip);
    }
    if(chips.length){
      tags.append(node('span','vp-sub','匹配 '+total.toLocaleString('en-US')+' / '+
        data.unfiltered_total.toLocaleString('en-US')+' 个'+entity),...chips);
    }else tags.hidden=true;
    form.oninput=form.onchange=()=>{if(!busy&&active())sync();};
    form.onsubmit=e=>{
      e.preventDefault();
      if(!busy&&active())return update(checked());
    };
    advanced.onclick=()=>{if(!busy&&active())expand(ranges.hidden);};
    reset.onclick=()=>{if(!busy&&active()){expand(false);return update({});}};
    save.onclick=()=>{
      if(busy||!active())return;
      const draft=checked();
      if(!draft)return;
      if(!session.spFilters)session.spFilters=new Map();
      session.spFilters.set(position,{...draft});
      sync('方案已保存，仅本次有效。'+(same(draft,applied)?'':'条件尚未应用。'));
    };
    restore.onclick=()=>{if(!busy&&active()&&saved())return update(saved());};
    exp.onclick=async()=>{
      if(!active()||busy||!total||exportFailed)return;
      const draft=checked();
      if(!draft)return;
      if(!same(draft,applied))return sync();
      busy=true;
      sync('正在导出全部匹配记录…');
      try{exportFailed=await download()===false;}
      catch{exportFailed=true;}
      finally{
        busy=false;
        if(form.isConnected)sync(exportFailed?'':'已生成全部匹配记录。',exportFailed?'导出未完成，请重新读取日报后再导出。':'');
      }
    };
    write(applied);
    sync();
    return form;
  }
  window.PilotSpFilters=Object.freeze({create});
})();
