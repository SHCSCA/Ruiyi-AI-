/* Read-only, independent Lingxing operation receipts on the PC reconciliation page. */
(() => {
  'use strict';
  const sessions = new WeakMap();
  const pageSize = 25;
  const kinds = {budget:'预算', bid:'出价'};
  const objects = {campaign:'广告活动', group:'广告组', keyword:'关键词', target:'商品定向',
    auto_target:'自动投放', product_target:'商品投放', other:'其他对象'};
  const changes = {changed:'已变更', same:'金额未变', unknown:'变动待核', failed:'执行失败', pending:'结果待核'};
  const state = x => x.success===null ? 'pending' : !x.success ? 'failed' :
    x.changed === true ? 'changed' : x.changed === false ? 'same' : 'unknown';
  const campaignLevel = x => x.object_type==='campaign' && x.group_id===null;
  const levels = [['both','组内与所属活动'],['group','仅组内']];
  const count = x => x.toLocaleString('en-US');
  const stamp = s => s.replace('T',' ').slice(0,19);
  const id = x => typeof x === 'string' && /^[1-9]\d{0,30}$/.test(x);
  const day = s => typeof s === 'string' && /^\d{4}-\d\d-\d\d$/.test(s);
  const amount = s => s === null || (typeof s === 'string' && /^\d{1,30}(?:\.\d{1,30})?$/.test(s));
  const money = s => {
    if (s === null) return '—';
    // Round half up in decimal. Never convert provider money or IDs to Number.
    const [whole, frac=''] = s.split('.');
    const cents = BigInt(whole+frac.padEnd(2,'0').slice(0,2)) + (frac[2]>='5'?1n:0n);
    return '$'+count(cents/100n)+'.'+String(cents%100n).padStart(2,'0');
  };
  const price = (x,side,raw=false) => x[side+'_basis']==='group_default' ? '广告组默认竞价' :
    raw ? x[side]??'未返回' : money(x[side]);
  function el(tag, cls, ...children) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    for (const child of children.flat()) {
      if (child !== null && child !== undefined && child !== false) node.append(child);
    }
    return node;
  }
  const div = (cls,...xs) => el('div',cls,...xs);
  const line = (...xs) => div('lsh-line',...xs);
  const sub = (...xs) => div('lsh-sub',...xs);
  const title = (...xs) => el('strong','',...xs);
  const chip = (text, tone='') => el('span','ry-tag '+tone,text);
  const space = () => div('lsh-space');
  const note = (text, warn=false) => div('lsh-note'+(warn?' lsh-warning':''),text);
  const key = (node, name) => {node.setAttribute('data-exec',name);return node;};
  function button(name, text, run, cls='') {
    const node = key(el('button','ry-btn '+cls,text),name);
    node.type='button';
    node.onclick=run;
    return node;
  }
  function input(name, hint, initial='', type='search') {
    const node = key(el('input'),name);
    node.type=type;
    node.setAttribute('aria-label',hint);
    node.placeholder=hint;
    node.value=initial;
    return node;
  }
  function select(name, label, values, initial='') {
    const node = key(el('select'),name);
    node.setAttribute('aria-label',label);
    for (const [value,text] of values) {
      const option = el('option','',text);
      option.value=value;
      node.append(option);
    }
    node.value=initial;
    return node;
  }

  function verify(data, opts, initial) {
    if (!data || data.store_id!==opts.store || data.release_id!==opts.release || data.stage!==opts.stage) return false;
    if(Object.hasOwn(data,'campaign_access')&&(typeof data.campaign_access!=='boolean'||
        !id(initial.group_id)||!id(initial.campaign_id)||initial.ad_type!=='SP'||
        !same(data,initial,['start_date','end_date','group_id','campaign_id','ad_type'])||
        !data.items?.every(x=>x?.ad_type==='SP'&&x.campaign_id===initial.campaign_id&&
          (data.campaign_access?x.group_id===initial.group_id||campaignLevel(x):
            x.group_id===initial.group_id&&x.kind==='bid'&&
              ['keyword','target','auto_target','product_target','group'].includes(x.object_type)))))return false;
    for (const k of ['ad_type','campaign_id','group_id','start_date','end_date']) {
      if (data[k] && initial[k] && data[k]!==initial[k]) return false;
    }
    if (data.status==='unavailable') return true;
    if (!['ready','partial','empty','no_record'].includes(data.status) || data.timezone!=='America/Los_Angeles' ||
        data.independent_snapshot!==true || data.historical_metrics===true || typeof data.after_release!=='boolean' ||
        typeof data.truncated!=='boolean' || !Number.isSafeInteger(data.total) || !Array.isArray(data.items) ||
        data.total<data.items.length || (!data.truncated && data.status==='ready' && data.total!==data.items.length) ||
        (['empty','no_record'].includes(data.status) && data.items.length) ||
        (data.items.length && (!day(data.first_day) || !day(data.last_day) || data.first_day>data.last_day)) ||
        typeof data.observed_at!=='string' || !data.observed_at) return false;
    const ids = new Set();
    return data.items.every(x => {
      if (!x || typeof x.event_id!=='string' || !x.event_id || ids.has(x.event_id)) return false;
      ids.add(x.event_id);
      return day(x.day) && x.day>=data.first_day && x.day<=data.last_day &&
        (!data.start_date || x.day>=data.start_date) && (!data.end_date || x.day<=data.end_date) &&
        /^\d{4}-\d\d-\d\d (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(x.local_time) && x.local_time.slice(0,10)===x.day &&
        id(x.campaign_id) && (x.group_id===null || id(x.group_id)) && ['SP','SB','SD'].includes(x.ad_type) &&
        Object.hasOwn(kinds,x.kind) && Object.hasOwn(objects,x.object_type) && typeof x.source==='string' &&
        (x.object_type!=='campaign'||campaignLevel(x)) &&
        (x.object_id===undefined||x.object_id===null||id(x.object_id)) &&
        (x.target_label==null||typeof x.target_label==='string') &&
        (x.time_ambiguous===undefined||typeof x.time_ambiguous==='boolean') &&
        ['before','after'].every(k=>x[k+'_basis']==null||
          x[k+'_basis']==='group_default'&&x.kind==='bid'&&x[k]===null) &&
        [true,false,null].includes(x.success) && [true,false,null].includes(x.changed) &&
        (x.changed===null||x.success===true&&x.before!==null&&x.after!==null) && amount(x.before) && amount(x.after) &&
        Number.isSafeInteger(x.page) && x.page>0 && Number.isSafeInteger(x.row) && x.row>0 && x.received_at;
    });
  }

  function summary(rows,groupOnly) {
    const successes = rows.filter(x=>x.success===true);
    const campaigns = new Set(rows.map(r=>r.ad_type+'|'+r.campaign_id)).size;
    const failed=rows.filter(x=>x.success===false).length;
    const pending=rows.filter(x=>x.success===null).length;
    const tile = (name, n, info) => div('lsh-tile', sub(name), title(count(n)+' 条'), sub(info));
    function amounts(kind) {
      const items = successes.filter(x=>x.kind===kind);
      const n = v => count(items.filter(x=>state(x)===v).length);
      return tile(kinds[kind]+'执行成功',items.length,'变更 '+n('changed')+' · 未变 '+n('same')+' · 待核 '+n('unknown'));
    }
    const timed = successes.filter(x=>x.source==='分时策略');
    return key(div('lsh-tiles',
      tile('筛选结果',rows.length,count(campaigns)+' 个活动 · 失败 '+count(failed)+' · 结果待核 '+count(pending)),
      !groupOnly&&amounts('budget'),amounts('bid'),
      tile('分时策略执行成功',timed.length,(groupOnly?'':'预算 '+count(timed.filter(x=>x.kind==='budget').length)+
        ' · ')+'出价 '+count(timed.filter(x=>x.kind==='bid').length))),'summary');
  }

  function record(x, focus, initial) {
    const kind = kinds[x.kind], status = state(x);
    const campaignAction=campaignLevel(x);
    const group=x.group_name||(x.group_id?'广告组 '+x.group_id:'');
    const subject = campaignAction ? (x.kind==='budget'?'活动共享预算':'所属活动出价') :
      [group,x.object_type==='group'&&group?'':objects[x.object_type]].filter(Boolean).join(' · ');
    const campaign = x.campaign_name || '活动 '+x.campaign_id;
    const label = x.target_label || '';
    const result = x.success===null?'结果待核':x.success?'执行成功':'执行失败';
    const summaryLine = el('summary','exe-line',
      div('exe-when',title(x.local_time.slice(11)),sub(x.day),x.time_ambiguous&&chip('时刻待核','warn')),
      div('exe-action',chip(kind,x.kind==='bid'?'blue':'ok'),sub(x.source)),
      div('exe-target',title(chip(x.ad_type),' ',campaign),sub(subject,label?' · '+label:'')),
      div('exe-prices',el('span','',price(x,'before')),el('span','exe-arrow','→'),title(price(x,'after'))),
      chip(changes[status],status==='changed'?'blue':status==='same'?'':'warn'),
      el('span','exe-toggle','证据'));
    const details = key(el('details','exe-row exe-'+x.kind,summaryLine,
      div('exe-details',
        line(title(objects[x.object_type]),chip(x.source),chip(result,x.success?'ok':'warn'),
          x.match_type && sub('匹配方式 ',x.match_type),space(),
          !initial.group_id && button('only-campaign','看同活动',()=>focus(x,false),'link'),
          !initial.group_id && x.group_id && button('only-group','看同组',()=>focus(x,true),'link')),
        sub('活动 ID ',x.campaign_id, x.group_id?'　广告组 ID '+x.group_id:'', label?'　对象 '+label:'',
          x.object_id&&!['campaign','group'].includes(x.object_type)?'　对象 ID '+x.object_id:''),
        sub(kind+'原值 ',price(x,'before',true),' → ',price(x,'after',true),
          x.before_basis||x.after_basis?'　无法核实数值差额。':'',
          campaignAction?(x.kind==='budget'?'　预算属于活动，不能按广告组分摊。':'　活动级出价，不能认作组内调价。'):''),
        x.time_ambiguous&&sub('美西夏令时结束时该时刻出现两次，无法确认实际先后。'),
        sub('美西接收 ',stamp(x.received_at),'　原包第 ',String(x.page),' 页第 ',String(x.row),' 行'),
        sub('事件 ',x.event_id)
      )),'event');
    key(summaryLine,'evidence');
    return details;
  }

  const opKinds={state:'状态',negative:'否定',placement:'广告位',bid:'出价',budget:'预算',name:'名称修改',other:'其他'};
  const operationPlacements=['搜索结果顶部（首页）','搜索结果的其余位置','商品页面','亚马逊企业购','SPV视频'];
  const changedField=(x,f)=>x.success===true&&f.changed===true&&f.before!=null&&f.after!=null;
  function operationMatches(x,choice){
    switch(choice){
      case 'placement_changed':return x.categories.includes('placement')&&
        x.fields.some(f=>operationPlacements.includes(f.label)&&changedField(x,f));
      case 'state':case 'state_changed':return x.categories.includes('state')&&
        x.fields.some(f=>f.label==='状态'&&changedField(x,f)&&f.before.toUpperCase()!==f.after.toUpperCase());
      case 'negative_phrase':return x.categories.includes('negative')&&x.object_type==='negative_keyword'&&
        ['否定词组','否定词组匹配'].includes(x.match_type);
      case 'negative_exact':return x.categories.includes('negative')&&x.object_type==='negative_keyword'&&
        ['否定精准','否定精确','否定精准匹配','否定精确匹配'].includes(x.match_type);
      default:return !choice||x.categories.includes(choice);
    }
  }
  const opObjects={campaign:'广告活动',profile:'广告账号',portfolio:'广告组合',ad_group:'广告组',
    product_ad:'推广商品',keyword:'关键词',product_target:'商品投放',auto_target:'自动投放',
    audience:'受众',negative_keyword:'否定关键词',negative_target:'否定投放',other:'其他对象'};
  function verifiedOperations(data,initial) {
    const ops=data.operations;
    const dateOK=s=>day(s)&&Number.isFinite(Date.parse(s))&&new Date(s).toISOString().slice(0,10)===s;
    const clock=s=>typeof s==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-0[78]:00$/.test(s)&&
      dateOK(s.slice(0,10))&&Number.isFinite(Date.parse(s));
    const text=s=>typeof s==='string'&&s.trim().length>0;
    const natural=n=>Number.isSafeInteger(n)&&n>=0;
    const first=data.start_date,last=data.end_date;
    if(!ops||data.source!=='lingxing-mcp'||data.timezone!=='America/Los_Angeles'||
        data.independent_snapshot!==true||data.historical_metrics!==false||
        data.status==='unavailable'&&(data.total!==0||data.items?.length!==0)||
        !same(data,initial,['start_date','end_date','campaign_id','group_id'])||
        (data.ad_type??null)!==(initial.ad_type==='ALL'?null:initial.ad_type??null)||
        initial.group_id&&!initial.campaign_id||
        !dateOK(first)||!dateOK(last)||first>last||
        !Array.isArray(ops.days)||!ops.days.length||
        !ops.days.every((d,i)=>dateOK(d)&&(!i||d>ops.days[i-1])&&d>=first&&d<=last)||
        !clock(ops.observed_at)||!Array.isArray(ops.items)||!natural(ops.total)||
        ops.items.length>ops.total||ops.truncated!==(ops.total>ops.items.length))return false;
    const known=new Map(data.items.map(x=>[x.event_id,x]));
    const dates=new Set(ops.days),seen=new Set();
    if(ops.intraday_days!==undefined&&!Array.isArray(ops.intraday_days))return false;
    if(ops.receipts!==undefined&&(!Array.isArray(ops.receipts)||ops.receipts.length!==ops.days.length||
        !ops.receipts.every((r,i)=>r?.day===ops.days[i]&&clock(r.received_at)&&
          r.received_at.slice(0,10)>=r.day&&Date.parse(r.received_at)<=Date.parse(ops.observed_at)&&
          r.intraday===(ops.intraday_days||[]).includes(r.day)&&r.intraday===(r.received_at.slice(0,10)===r.day))))return false;
    const receiptClock=new Map((ops.receipts||[]).map(r=>[r.day,Date.parse(r.received_at)]));
    if(ops.days.at(-1)>ops.observed_at.slice(0,10)||ops.intraday_days!==undefined&&
      (!Array.isArray(ops.intraday_days)||!ops.intraday_days.every(d=>dates.has(d))||
        new Set(ops.intraday_days).size!==ops.intraday_days.length))return false;
    return ops.items.every(x=>{
      if(!x||typeof x.event_id!=='string'||!/^[a-f0-9]{64}$/.test(x.event_id)||seen.has(x.event_id))return false;
      seen.add(x.event_id);
      const primary=known.get(x.event_id);
      return dates.has(x.day)&&typeof x.local_time==='string'&&x.local_time.slice(0,10)===x.day&&
        /^\d{4}-\d\d-\d\d (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(x.local_time)&&
        typeof x.time_ambiguous==='boolean'&&clock(x.received_at)&&x.received_at.slice(0,10)>=x.day&&
        Date.parse(x.received_at)<=Date.parse(ops.observed_at)&&
        (!ops.receipts||Date.parse(x.received_at)<=receiptClock.get(x.day))&&natural(x.page)&&x.page>0&&natural(x.row)&&x.row>0&&
        ['SP','SB','SD','UNKNOWN'].includes(x.ad_type)&&(!data.ad_type||data.ad_type===x.ad_type)&&
        [x.campaign_id,x.group_id,x.object_id].every(k=>k===null||id(k))&&
        (!data.campaign_id||x.campaign_id===data.campaign_id)&&
        (!data.group_id||x.group_id===data.group_id||campaignLevel(x))&&
        Object.hasOwn(opObjects,x.object_type)&&(x.object_type!=='campaign'||campaignLevel(x))&&
        [x.campaign_name,x.group_name,x.target_label,x.match_type].every(s=>s===null||typeof s==='string')&&
        [true,false,null].includes(x.success)&&['网页操作','分时策略','其他来源'].includes(x.source)&&
        Array.isArray(x.categories)&&x.categories.length>0&&
        x.categories.every(c=>typeof c==='string'&&Object.hasOwn(opKinds,c))&&new Set(x.categories).size===x.categories.length&&
        (data.campaign_access!==false||x.group_id===data.group_id&&
          ['ad_group','product_ad','keyword','product_target','auto_target','negative_keyword','negative_target','audience'].includes(x.object_type)&&
          !x.categories.some(c=>c==='placement'||c==='budget')&&Array.isArray(x.fields)&&
          !x.fields.some(f=>operationPlacements.includes(f?.label)||['预算','每日预算'].includes(f?.label)))&&
        x.shared_event===!!primary&&(!primary||same(x,primary,['day','local_time','ad_type','campaign_id','group_id','success','source'])&&
          (x.object_id==null||primary.object_id==null||x.object_id===primary.object_id))&&
        natural(x.omitted_fields)&&Array.isArray(x.fields)&&x.fields.every(f=>f&&text(f.label)&&
          [f.before,f.after].every(s=>s===null||typeof s==='string')&&[true,false,null].includes(f.changed));
    });
  }

  function extraRecord(x,intraday,choice) {
    const subject=x.target_label||opObjects[x.object_type];
    const level=campaignLevel(x)?'活动级':x.group_id?'广告组内':opObjects[x.object_type];
    const result=x.success===null?'结果待核':x.success?'执行成功':'执行失败';
    const value=s=>s?.trim()?s:'未返回';
    const tags=x.categories.map(k=>chip(opKinds[k],k==='negative'?'warn':'blue'));
    const eligible=f=>choice.startsWith('placement')?operationPlacements.includes(f.label):
      choice.startsWith('state')?f.label==='状态':true;
    const change=x.fields.find(f=>eligible(f)&&changedField(x,f))||
      x.fields.find(f=>eligible(f)&&(f.label==='状态'||operationPlacements.includes(f.label)));
    const heading=key(el('summary','exe-line',
      div('exe-when',title(x.local_time.slice(11)),sub(x.day),intraday&&chip('仅盘中','warn'),
        x.time_ambiguous&&chip('时刻待核','warn')),
      div('exe-action',...tags,sub(x.source)),
      div('exe-target',title(chip(x.ad_type==='UNKNOWN'?'类型待核':x.ad_type),' ',subject),
        sub(level,x.match_type?' · '+x.match_type:''),
        change&&sub(change.label,'　',value(change.before),' → ',value(change.after))),
      div('exe-target',x.campaign_name||x.campaign_id||'活动未返回',
        sub(x.group_name||x.group_id||(campaignLevel(x)?'所属活动操作':''))),
      chip(result,x.success?'ok':'warn'),el('span','exe-toggle','详情')),'ops-evidence');
    const fields=x.fields.map(f=>{
      const paired=f.before?.trim()&&f.after?.trim();
      const label=!paired||f.changed===null?'变动待核':f.changed?'前后值不同':'前后值相同';
      return line(title(f.label),sub('原值 ',value(f.before),'　后值 ',value(f.after)),chip(label));
    });
    return key(el('details','exe-row',heading,div('exe-details',
      line(title(opObjects[x.object_type]),x.target_label&&sub(x.target_label),x.match_type&&sub('匹配方式 ',x.match_type),
        x.shared_event&&chip('与预算或出价为同一操作','warn')),
      sub('活动 ID ',x.campaign_id||'未返回',x.group_id?'　广告组 ID '+x.group_id:'',x.object_id?'　对象 ID '+x.object_id:''),
      campaignLevel(x)&&sub('所属活动的操作，不计作组内操作。'),
      fields.length?fields:sub('未返回可展示的前后值。'),
      x.omitted_fields>0&&sub('另有 ',count(x.omitted_fields),' 个字段未展开。'),
      x.time_ambiguous&&sub('美西夏令时结束时该时刻出现两次，无法确认实际先后。'),
      sub('美西操作 ',x.local_time,'　美西接收 ',stamp(x.received_at),'　原包第 ',String(x.page),' 页第 ',String(x.row),' 行'),
      sub('事件 ',x.event_id))),'ops-event');
  }

  function operationPanel(data,active) {
    const ops=data.operations;
    const kind=select('ops-kind','补充操作类型',[['','全部类型'],['state_changed','已确认状态变化'],
      ['placement_changed','已确认广告位调整'],['negative_phrase','否定词组'],['negative_exact','否定精准'],
      ...Object.entries(opKinds)].filter(([v])=>data.campaign_access!==false||!['placement_changed','placement','budget'].includes(v)));
    const query=input('ops-search','关键词、活动、组名或 ID');
    const counter=key(sub(''),'ops-count'),list=key(div('exe-list'),'ops-list');
    const a=data.start_date,b=data.end_date;
    const intraday=new Set(ops.intraday_days||[]);
    const scope=range(a,b)+' · 已核 '+ops.days.length+' / '+span(a,b)+' 天'+
      (intraday.size?'，其中 '+intraday.size+' 天仅盘中':'');
    const gap=span(a,b)>ops.days.length;
    const when=ops.days.map(d=>d+(intraday.has(d)?'（仅盘中）':'')).join('、');
    const view=key(el('details','lsh-title',
      key(el('summary','',title(data.campaign_access===false?'组内启停与否定':'启停、否定与广告位'),'　',chip(scope,gap||intraday.size?'warn':'blue'),counter),'operations-toggle'),
      sub('美西已核日期　',when,'　接收至 ',stamp(ops.observed_at)),
      gap&&note('区间内只有部分日期取得补充回执，缺少回执的日期无法判断是否有操作。',true),
      ops.truncated&&note('仅载入 '+count(ops.items.length)+' / '+count(ops.total)+' 条，筛选与统计限于已载入记录。',true),
      sub('同一操作可能有多个类型，本栏按事件去重。与预算或出价记录不相加。仅有后值无法确认发生变更。'),
      line(kind,query,button('ops-reset','清除操作筛选',()=>{kind.value=query.value='';render();},'link')),
      list),'operations');
    let rows=[],selected='';
    function render(page=1) {
      if(!active())return;
      const term=query.value.trim().toLowerCase();
      const found=rows.filter(x=>operationMatches(x,kind.value)&&(!term||
        [x.object_id,x.campaign_id,x.group_id].includes(term)||
        [x.target_label,x.campaign_name,x.group_name,x.match_type].some(s=>s?.toLowerCase().includes(term))||
        x.fields.some(f=>['名称','关键词','否定关键词','否定词','MSKU'].includes(f.label)&&
          [f.before,f.after].some(s=>s?.toLowerCase().includes(term)))));
      const shared=found.filter(x=>x.shared_event).length;
      const missing=selected&&!ops.days.includes(selected);
      counter.textContent=missing?'当日未取得补充回执':found.length?
        '已载入范围匹配 '+count(found.length)+' 条'+(shared?'，其中 '+count(shared)+' 条也见于预算或出价':''):'已取得的回执中无匹配记录';
      const start=(page-1)*pageSize;
      list.replaceChildren(...(found.length?[
        found.length>pageSize&&buttons({page,total:found.length,page_size:pageSize},render,'ops'),
        ...found.slice(start,start+pageSize).map(row=>extraRecord(row,intraday.has(row.day),kind.value))
      ].filter(Boolean):[note((missing?'当日没有可核对的回执。':'当前筛选没有匹配记录。')+'缺少记录不能证明没有操作。')]));
    }
    kind.onchange=query.oninput=()=>render();
    return {view,update(items,date){rows=items;selected=date;render();}};
  }

  const placementLabels={top:'搜索顶部',product:'商品页面',rest:'其余位置',business:'企业购'};
  const servingLabels={CAMPAIGN_OUT_OF_BUDGET:'预算已用尽',CAMPAIGN_PAUSED:'活动已暂停',
    CAMPAIGN_STATUS_ENABLED:'活动已启用'};
  // Snapshots attest to a moment, not an executed change. A repeated local
  // hour on a Pacific DST transition is two different UTC hours.
  function timingDay(date) {
    const pt='America/Los_Angeles';
    const clock=new Intl.DateTimeFormat('sv-SE',{timeZone:pt,year:'numeric',month:'2-digit',day:'2-digit',
      hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
    const midnight=d=>{
      const wanted=d+' 00:00:00';
      return ['-07:00','-08:00'].map(zone=>Date.parse(d+'T00:00:00'+zone)).find(ms=>clock.format(ms)===wanted);
    };
    const start=midnight(date),stop=midnight(new Date(Date.parse(date)+86400000).toISOString().slice(0,10));
    return {pt,clock,start,stop};
  }
  function checkTiming(data,t) {
    const {pt,clock,start,stop}=timingDay(t.day);
    const text=s=>s===null||typeof s==='string';
    const code=n=>n===null||Number.isSafeInteger(n)&&n>=0&&n<=999;
    const natural=n=>Number.isSafeInteger(n)&&n>=0;
    const percent=s=>s===null||typeof s==='string'&&/^-?\d{1,30}(?:\.\d{1,30})?$/.test(s);
    check(data.campaign_access===true&&data.start_date===data.end_date&&day(t.day)&&t.day===data.start_date&&
      t.timezone===pt&&t.ad_type==='SP'&&id(t.campaign_id)&&id(t.group_id)&&
      same(t,data,['ad_type','group_id','campaign_id','timezone'])&&t.basis==='campaign_snapshot'&&
      ['ready','partial','no_record','unavailable'].includes(t.status)&&Array.isArray(t.observations)&&
      t.observations.length<=25&&[t.covered_hours,t.observed_hours].every(natural));
    if(t.status==='unavailable'&&t.expected_hours===null){
      check(!t.observations.length&&!t.covered_hours&&!t.observed_hours);
      return [];
    }
    check(natural(t.expected_hours)&&t.observed_hours<=t.covered_hours&&t.covered_hours<=t.expected_hours&&
      t.expected_hours<=(stop-start)/3600000&&
      (['no_record','unavailable'].includes(t.status)?!t.observations.length:t.observations.length>0)&&
      (t.status!=='ready'||t.covered_hours===t.expected_hours));
    const hours=new Set();
    let closed=0,closedSnapshots=0;
    for(const x of t.observations){
      const at=x.observed_at,ms=Date.parse(at),hour=Math.floor((ms-start)/3600000);
      check(typeof at==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-0[78]:00$/.test(at)&&ms>=start&&ms<stop&&
        clock.format(ms)===stamp(at)&&!hours.has(hour)&&['hour','refresh','snapshot'].includes(x.phase)&&
        typeof x.is_open_hour==='boolean'&&(x.is_open_hour?hour===t.expected_hours:hour<t.expected_hours)&&
        natural(x.page)&&x.page>0&&natural(x.row)&&x.row>0&&
        (x.campaign_state===null||Object.hasOwn(states,x.campaign_state))&&
        (x.serving_status===null||Object.hasOwn(servingLabels,x.serving_status))&&
        amount(x.daily_budget)&&amount(x.base_budget)&&(x.budget===undefined||amount(x.budget))&&
        (x.budget_type===undefined||text(x.budget_type))&&x.placements&&
        ['top','product','rest'].every(k=>percent(x.placements[k]))&&
        (x.placements.business===undefined||percent(x.placements.business))&&
        Array.isArray(x.templates)&&x.templates.every(v=>v&&text(v.name)&&code(v.status)&&code(v.template_type)&&
          text(v.start_date)&&text(v.end_date)&&text(v.timezone)&&amount(v.base_budget)));
      hours.add(hour);
      // Supplementary observations occupy gaps only. They cannot certify an hourly run.
      if(x.phase==='snapshot'){
        check(t.status==='partial'&&(data.published_at===undefined||ms<=Date.parse(data.published_at)));
        if(!x.is_open_hour)closedSnapshots++;
      }else if(!x.is_open_hour)closed++;
    }
    check(closed===t.observed_hours&&t.covered_hours+closedSnapshots<=t.expected_hours);
    return [...t.observations].sort((a,b)=>Date.parse(b.observed_at)-Date.parse(a.observed_at));
  }

  function timingHours(t,rows,proof,budget,describe) {
    const {clock,start,stop}=timingDay(t.day);
    const total=(stop-start)/3600000;
    const labels=Array.from({length:total},(_,i)=>clock.format(start+i*3600000).slice(11,13));
    const bySlot=new Map(rows.map((x,n)=>[Math.floor((Date.parse(x.observed_at)-start)/3600000),n]));
    const strip=key(div('exe-hour-strip'),'timing-hours');
    strip.setAttribute('role','group');
    strip.setAttribute('aria-label','美西每小时活动预算快照');
    const buttons=[];
    const select=n=>{
      proof.forEach((item,i)=>{item.hidden=i!==n;item.open=i===n;});
      buttons.forEach(([node,i])=>node.setAttribute('aria-pressed',String(i===n)));
      describe(rows[n]);
    };
    for(let slot=0;slot<total;slot++){
      const n=bySlot.get(slot), hour=labels[slot];
      const label=labels.indexOf(hour)===labels.lastIndexOf(hour)?hour:
        hour+(slot===labels.indexOf(hour)?'①':'②');
      const x=rows[n];
      if(!x){
        const caption=slot<t.expected_hours?'无该活动快照':slot===t.expected_hours?'未结束':'未到';
        const gap=key(div('exe-hour-gap',el('span','',label),el('strong','','—')),'timing-gap');
        gap.title=label+' 时 · '+caption;
        gap.setAttribute('aria-label',gap.title);
        strip.append(gap);
        continue;
      }
      const field=x.daily_budget??(x.budget_type==='daily'?x.budget:null);
      const value=field==null?'未返':money(field).replace(/\.00$/,'');
      const snapshot=x.phase==='snapshot';
      const node=key(el('button','exe-hour-slot',el('span','',label+(snapshot?' 补':'')),el('strong','',value)),'timing-slot');
      node.type='button';
      node.setAttribute('aria-pressed',String(n===0));
      node.title=stamp(x.observed_at)+' '+x.observed_at.slice(19)+(snapshot?' · 补充快照':'')+
        ' · '+budget(x)+(x.is_open_hour?' · 本小时未结束':'');
      node.setAttribute('aria-label',node.title);
      node.onclick=()=>select(n);
      proof[n].hidden=n!==0;
      buttons.push([node,n]);
      strip.append(node);
    }
    return div('exe-hour-box',sub('美西时点 · 点击小时查看原件。— 表示没有该活动的快照，不代表预算为零。'),strip);
  }

  const templateCodes={is_valid:'有效性码',base_value_type:'基准类型码',range_type:'范围码',base_strategy:'基准策略码'};
  const templateNumbers={base_bid:['基准竞价',' USD'],base_top_percentage:['搜索首页顶部','%'],
    base_product_page_percentage:['商品页面','%'],base_rest_search_percentage:['其余搜索位置','%']};
  function templateEvidence(v){
    if(![...Object.keys(templateCodes),...Object.keys(templateNumbers)].some(k=>Object.hasOwn(v,k)))return null;
    const values=[];
    for(const [key,name] of Object.entries(templateCodes)){
      const raw=v[key];
      if(raw!=null&&(!Number.isInteger(raw)||raw<0||raw>999))return note('模板原始代码待核对。',true);
      values.push(div('',sub(name),title(raw==null?'—':String(raw))));
    }
    for(const [key,[name,suffix]] of Object.entries(templateNumbers)){
      const raw=v[key];
      if(raw!=null&&!amount(raw))return note('模板基准值待核对。',true);
      values.push(div('',sub(name),title(raw==null?'—':raw+suffix)));
    }
    return key(el('details','exe-template-proof',el('summary','','核对模板原始字段'),
      div('exe-spec-grid',values),sub('— 表示未返回或无法核实。零值按原件保留，实际出价和广告位调整请查看操作日志。')),
      'template-facts');
  }

  function dayBudget(data){
    const x=data.day_budget;
    if(!x||data.campaign_access!==true||data.start_date!==data.end_date)return null;
    try{
      const code=v=>v===null||typeof v==='string'&&/^[A-Za-z][A-Za-z0-9_-]{0,95}$/.test(v);
      const sameDay=t=>momentOk(t,x.day)&&t.slice(0,10)===x.day&&Date.parse(t)<=Date.parse(data.published_at);
      check(x.source==='lingxing-openapi'&&x.basis==='day_snapshot'&&x.currency==='USD'&&
            x.rule_definition===null&&day(x.day)&&x.day===data.start_date&&x.ad_type==='SP'&&
            x.timezone==='America/Los_Angeles'&&same(x,data,['release_id','campaign_id','group_id','ad_type','timezone'])&&
            id(x.campaign_id)&&id(x.group_id)&&sameDay(x.observed_at)&&sameDay(x.roster_observed_at)&&
            amount(x.daily_budget)&&amount(x.default_bid)&&[x.state,x.group_state,x.strategy].every(code)&&
            (x.group_observed_at===null?x.group_state===null&&x.default_bid===null:sameDay(x.group_observed_at))&&
            Array.isArray(x.placement_adjustments)&&x.placement_adjustments.length<=64&&
            x.placement_adjustments.every(r=>r.placement&&code(r.placement)&&amount(r.percentage)));
      const place={placementTop:'搜索首页顶部',placementProductPage:'商品页面',
        placementRestOfSearch:'其余搜索位置',siteAmazonBusiness:'企业购'};
      const items=x.placement_adjustments.filter(r=>Object.hasOwn(place,r.placement)&&r.percentage!==null);
      const state=val=>Object.hasOwn(states,val)?states[val]:'状态待核';
      return key(el('details','exe-day-price',
        el('summary','',line(title('当日投放快照'),chip(state(x.state)),sub('日预算'),title(money(x.daily_budget)),
          sub('组默认出价'),title(money(x.default_bid)),space(),sub('美西 ',stamp(x.observed_at),' · OpenAPI'))),
        line(sub('广告位加价'),title(items.map(r=>place[r.placement]+' '+r.percentage+'%').join(' · ')||'未取得')),
        sub('活动状态 ',x.state||'未返回','　竞价策略 ',x.strategy||'未返回','　广告组状态 ',x.group_state||'未返回'),
        window.PilotFocusSettings?.campaignFacts?.(x.campaign_facts,'openapi'),
        sub('美西接收　活动 ',stamp(x.observed_at),'　广告组 ',x.group_observed_at?stamp(x.group_observed_at):'未取得',
          '　商品归属 ',stamp(x.roster_observed_at)),
        sub('只表示该日采集时看到的设置。全天调整见下方日志，组默认出价不等于实际 CPC。')),'openapi-day-budget');
    }catch{
      return key(note('所选日的投放快照未通过核对，已隐藏快照金额。',true),'openapi-day-error');
    }
  }

  function timingCard(data) {
    const t=data.timing_observations;
    let rows;
    try{rows=checkTiming(data,t);}catch{
      return key(note('活动快照范围或回执未通过核对，仅展示独立操作记录。',true),'timing-error');
    }
    const snapshots=rows.filter(x=>x.phase==='snapshot').length;
    const coverage=t.expected_hours===null?'覆盖待核':'已结束 '+t.expected_hours+' 小时 · 已核 '+t.covered_hours+
      ' 小时 · 有本活动观测 '+t.observed_hours+' 小时'+(snapshots?' · 另有补充快照 '+snapshots+' 次，不计入小时覆盖':'');
    if(!rows.length)return key(div('lsh-title',line(title('分时模板 · 小时快照'),sub(coverage)),
      sub(t.status==='no_record'?'已核回执中没有该活动的快照。':
        data.day_budget?'未取得该日分时模板的小时快照。':'未取得可核对的活动快照。','不能据此判断未投放。')),'timing-summary');
    const budget=x=>x.daily_budget!==null?'日预算 '+money(x.daily_budget):
      x.budget_type==='daily'&&x.budget!=null?'活动预算字段（日） '+money(x.budget):'日预算未返回';
    const priceText=x=>x==null?'未返回':x+' USD';
    const placements=x=>Object.entries(placementLabels).filter(([k])=>x.placements[k]!=null)
      .map(([k,label])=>label+' '+x.placements[k]+'%').join(' · ')||'未返回';
    const state=x=>Object.hasOwn(states,x.campaign_state)?states[x.campaign_state]:x.campaign_state||'状态未返回';
    const serving=x=>Object.hasOwn(servingLabels,x.serving_status)?servingLabels[x.serving_status]:x.serving_status;
    const when=x=>x.observed_at.slice(11,19)+' '+x.observed_at.slice(19);
    const heading=key(el('summary','exe-timing-head'),'timing-summary');
    // Only compare confirmed operations on this very campaign and business
    // date. The time of a snapshot is not the time the budget took effect.
    const budgets=data.items.filter(e=>e.kind==='budget'&&campaignLevel(e)&&e.campaign_id===t.campaign_id&&
      e.day===t.day&&e.time_ambiguous===false&&e.changed===true&&e.success===true&&e.before!=null&&e.after!=null);
    const describe=x=>{
      const sameState=(x.campaign_state==='enabled'&&x.serving_status==='CAMPAIGN_STATUS_ENABLED')||
        (x.campaign_state==='paused'&&x.serving_status==='CAMPAIGN_PAUSED');
      const later=budgets.filter(e=>e.local_time>stamp(x.observed_at)).sort((a,b)=>b.local_time.localeCompare(a.local_time));
      const latest=later[0], tie=latest&&later[1]?.local_time===latest.local_time;
      const hint=latest?key(line(chip('快照后仍有预算调整','warn'),
        sub('本日已核 ',count(later.length),' 条后续变更'),
        tie?sub('同秒多条，顺序待核'):title(latest.local_time.slice(11),'　',money(latest.before),' → ',money(latest.after)),
        sub(tie?'请查操作时间轴':latest.source)),'timing-later'):null;
      heading.replaceChildren(
        line(title('活动快照 · 分时模板'),t.status==='partial'&&chip(x.phase==='snapshot'?'补充快照':'部分观测','warn'),chip(state(x)),
          !sameState&&serving(x)&&chip(serving(x),x.serving_status==='CAMPAIGN_OUT_OF_BUDGET'?'warn':'blue'),
          title(budget(x)),sub('基准预算 ',money(x.base_budget)),space(),
          sub(x===rows[0]?'最近观测 · 美西 ':'所选时点 · 美西 ',when(x),x.is_open_hour?' · 当前小时未结束':'')),
        sub('广告位加价　',placements(x)),...(hint?[hint]:[]),sub(coverage,' · 未提供完整排期'),
        x.phase==='snapshot'&&sub('补充快照只显示当时的模板绑定情况，不能证明策略已执行。实际调整请查看操作日志。'));
    };
    describe(rows[0]);
    const proof=rows.map(x=>key(el('details','lsh-note',
      el('summary','',when(x),' · ',x.phase==='snapshot'?'补充快照':x.phase==='hour'?'定时':'刷新',x.is_open_hour?' · 未结束':'',
        ' · ',state(x),' · ',budget(x),' · 模板 ',String(x.templates.length),' 个'),
      sub('观测 ',stamp(x.observed_at),' ',x.observed_at.slice(19),'　原包第 ',String(x.page),' 页第 ',String(x.row),' 行'),
      sub('活动状态 ',x.campaign_state||'未返回','　投放状态 ',x.serving_status||'未返回'),
      sub('日预算原值 ',priceText(x.daily_budget),'　基准预算 ',priceText(x.base_budget)),
      (x.budget!=null||x.budget_type)&&sub('活动预算字段 ',priceText(x.budget),'　预算类型 ',x.budget_type||'未返回'),
      sub('广告位加价　',placements(x)),
      window.PilotFocusSettings?.campaignFacts?.(x.campaign_facts,'mcp'),
      x.templates.length?x.templates.map(v=>key(div('',
        line(title(v.name||'模板名称未返回'),sub('状态码 ',String(v.status??'—'),' · 类型码 ',String(v.template_type??'—'))),
        sub('有效期 ',v.start_date||'—',' 至 ',v.end_date||'—',' · ',v.timezone||'时区未返回',
          ' · 模板基准预算 ',priceText(v.base_budget)),templateEvidence(v)),'timing-template')):sub('该次观测未返回模板。')
    ),'timing-observation'));
    return key(el('details','lsh-title exe-timing',heading,timingHours(t,rows,proof,budget,describe),
      proof,sub(snapshots?'同一小时优先显示完整采集记录。“补”仅表示当时的快照。':
        '每小时保留最近一次有效观测。实际调整时间以操作记录为准。')),'timing');
  }

  // Only join receipts from the same approved SP group, across their
  // already-verified ledger identities. Scope checks always precede filtering.
  const verdicts={changed:'已变更',same:'前后相同',unknown:'变动待核',failed:'执行失败',pending:'结果待核'};
  const pacificClock=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',
    day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const momentOk=(s,d)=>typeof s==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-0[78]:00$/.test(s)&&
    Number.isFinite(Date.parse(s))&&s.slice(0,10)>=d&&pacificClock.format(Date.parse(s))===stamp(s);
  const amountLabels={budget:['预算','每日预算'],bid:['竞价','出价','默认竞价']};
  const evidenceLabels={...amountLabels,state:['状态'],placement:operationPlacements};
  // Scope both the verdict and the visible evidence to the selected type.
  // A changed budget on a multi-field receipt says nothing about placements.
  function assess(entry,choice=''){
    const {base,detail,event,fields}=entry;
    const scope=choice.replace(/_changed$/,'');
    const labels=evidenceLabels[scope];
    const values=labels?fields.filter(f=>labels.includes(f.label)):fields;
    const amount=base&&(!labels||scope===base.kind)?base:null;
    const paired=f=>f.before?.trim()&&f.after?.trim();
    const changed=new Set(values.filter(f=>paired(f)&&changedField(event,f)).map(f=>f.label));
    if(amount?.changed&&!values.some(f=>amountLabels[amount.kind].includes(f.label)&&changed.has(f.label)))
      changed.add(kinds[amount.kind]);
    const unchanged=(amount||values.length)&&(!amount||amount.changed===false)&&
      (!detail?.omitted_fields||labels&&amount)&&values.every(f=>paired(f)&&f.changed===false);
    const result=event.success===false?'failed':event.success!==true?'pending':
      changed.size?'changed':unchanged?'same':'unknown';
    return {...entry,result,values,amount,changed:[...changed],judged:labels?opKinds[scope]:'整条操作'};
  }
  function mergeHistory(data,extra) {
    const all=new Map();
    if(data.status!=='unavailable')for(const event of data.items)all.set(event.event_id,{base:event});
    if(extra)for(const event of extra.items){
      const entry=all.get(event.event_id)||{};
      entry.detail=event;
      all.set(event.event_id,entry);
    }
    return Array.from(all.values(),({base,detail})=>{
      const event=base||detail;
      const fields=detail?.fields||[];
      const categories=[...new Set([...(base?[base.kind]:[]),...(detail?.categories||[]).filter(k=>k!=='state'||operationMatches(detail,k))])];
      const projected=detail||event;
      const target=projected.target_label||projected.group_name||projected.campaign_name||'对象未返回';
      return assess({base,detail,event,target,match:projected.match_type,fields,categories});
    });
  }
  function timelineEntry(entry,intraday) {
    const {event:e,base,detail,fields,categories,result,target,match,values,amount}=entry;
    const owner=campaignLevel(e);
    const subject=owner?(base?.kind==='budget'?'活动共享预算':'所属活动'):'广告组内';
    const field=values.find(f=>changedField(e,f))||
      values.find(f=>f.label==='状态'||operationPlacements.includes(f.label))||values[0];
    const amountFirst=amount&&(amount.changed||!field||!changedField(e,field));
    const change=amountFirst?line(sub(price(base,'before')),el('span','exe-arrow','→'),title(price(base,'after'))):
      field?div('',sub(field.label),line(sub(field.before??'原值未返回'),el('span','exe-arrow','→'),title(field.after??'后值未返回'))):
        sub('没有可核实的前后值');
    const subjectType=opObjects[detail?.object_type]||objects[e.object_type]||'对象';
    const actions=categories.map(k=>chip(opKinds[k],k==='negative'?'warn':k==='budget'?'ok':'blue'));
    const header=key(el('summary','exe-line',
      div('exe-when',title(e.local_time.slice(11)),sub(e.day),e.time_ambiguous&&chip('时刻待核','warn')),
      div('exe-action',line(...actions),sub(e.source)),
      div('exe-target',title(target),sub(subject,' · ',subjectType,match&&' · '+match)),
      div('exe-target',change),
      chip(verdicts[result],result==='changed'?'ok':result==='same'?'':'warn'),el('span','exe-toggle','证据')),'evidence');
    const proof=(name,x)=>x&&sub(name,' · 美西接收 ',stamp(x.received_at),' · 第 ',String(x.page),' 页第 ',String(x.row),' 行');
    const row=key(el('details','exe-row'+(base?' exe-'+base.kind:''),header,div('exe-details',
      line(title(target),match&&chip(match),chip(e.success==null?'结果待核':e.success?'执行成功':'执行失败',e.success?'ok':'warn'),
        detail&&intraday.has(e.day)&&chip('补充回执仅盘中','warn')),
      sub('活动 ID ',e.campaign_id,e.group_id?'　广告组 ID '+e.group_id:'',e.object_id?'　对象 ID '+e.object_id:''),
      base&&sub(kinds[base.kind],'原值 ',price(base,'before',true),' → ',price(base,'after',true),
        base.before_basis||base.after_basis?' · 缺少数值，无法计算差额。':''),
      ...fields.map(f=>line(title(f.label),sub(f.before??'原值未返回',' → ',f.after??'后值未返回'),
        chip(!f.before||!f.after||f.changed===null?'变动待核':f.changed?'前后值不同':'前后值相同'))),
      detail?.omitted_fields>0&&sub('另有 ',count(detail.omitted_fields),' 个字段未展开。'),
      owner&&sub('活动级记录，不分摊到单个广告组或子体。'),
      e.time_ambiguous&&sub('美西夏令时结束时该时刻出现两次，无法确认实际先后。'),
      proof('预算与出价',base),proof('启停、否定等',detail),
      sub('事件核验码 ',e.event_id))),'event');
    row.setAttribute('data-event-id',e.event_id);
    return row;
  }
  function saveTimeline(rows,data) {
    const protect=v=>{
      const s=String(v??'').replace(/[\r\n\t]/g,' ');
      return '"'+((/^\s*[+=@\-＝＋－＠]/.test(s)?"'":'')+s).replaceAll('"','""')+'"';
    };
    const cells=[['美西日','操作时间（美西）','时刻重复待核','商品版本','活动 ID','广告组 ID','操作层级','操作来源','操作类型',
      '对象 ID','操作对象','匹配方式','执行结果','判定范围','变动判定','已确认变更字段','金额类型','前值 USD','后值 USD','其他原始字段（前值 → 后值）',
      '金额回执接收时间','金额页','金额行','其他操作接收时间','其他页','其他行','事件核验码']];
    const asId=v=>v?"'"+v:'';
    for(const {event:e,base,detail,result,target,match,categories,fields,judged,changed} of rows){
      cells.push([e.day,e.local_time,e.time_ambiguous?'是':'否',data.release_id,asId(e.campaign_id),asId(e.group_id),
        campaignLevel(e)?'所属活动':'广告组内',e.source,categories.map(k=>opKinds[k]).join(' / '),asId(e.object_id),target,
        match,e.success===true?'成功':e.success===false?'失败':'待核',judged,verdicts[result],changed.join(' / '),base&&kinds[base.kind],
        base&&price(base,'before',true),base&&price(base,'after',true),
        fields.map(f=>f.label+' '+(f.before??'原值未返回')+' → '+(f.after??'后值未返回')).join(' | '),
        base?.received_at,base?.page,base?.row,detail?.received_at,detail?.page,detail?.row,asId(e.event_id)]);
    }
    const csv=cells.map(r=>r.map(protect).join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));
    const link=el('a','');link.href=url;
    link.download=['SP操作时间轴',data.group_id,data.start_date,data.end_date].join('-')+'.csv';
    try{link.click();}finally{setTimeout(()=>URL.revokeObjectURL(url),1500);}
  }
  function coverageLine(data,ops,scope,dayValue) {
    const first=dayValue||data.start_date,last=dayValue||data.end_date,n=span(first,last);
    const area=key(el('details','exe-coverage'),'coverage');
    const slots=data.amount_receipts;
    const budget=scope!=='group'&&data.campaign_access;
    const extraLabel=scope==='group'?'启停与否定':'启停、否定与广告位';
    const valid=!data.coverage_error&&Array.isArray(slots)&&slots.length===span(data.start_date,data.end_date)&&
      slots.every((x,i)=>x?.day===new Date(Date.parse(data.start_date)+86400000*i).toISOString().slice(0,10)&&
        (data.campaign_access||x.budget===null)&&['budget','bid'].every(k=>x[k]===null||momentOk(x[k],x.day)));
    const meta=new Map((valid?slots:[]).map(r=>[r.day,r]));
    const other=new Map((ops?.receipts||[]).map(r=>[r.day,r.received_at]));
    const covered=new Set(ops?.days||[]),live=new Set(ops?.intraday_days||[]);
    const dates=Array.from({length:n},(_,i)=>new Date(Date.parse(last)-86400000*i).toISOString().slice(0,10));
    const lines=[];
    const status=(name,hits,intraday,invalid)=>{
      const desc=invalid?'待核':!hits?'未取得':hits+' / '+n+' 天'+(intraday?' · '+intraday+' 天盘中':'');
      lines.push(chip(name+' '+desc,invalid||hits<n||intraday?'warn':'ok'));
    };
    for(const k of budget?['budget','bid']:['bid']){
      const found=dates.filter(d=>meta.get(d)?.[k]);
      status(k==='budget'?'分时预算':'全账户出价查询',found.length,found.filter(d=>meta.get(d)[k].startsWith(d)).length,
        data.coverage_error||slots&&!valid);
    }
    const related=dates.filter(d=>covered.has(d));
    status(extraLabel,related.length,related.filter(d=>live.has(d)).length,
      data.operations_error||data.operations&&!ops);
    const heading=el('summary','',line(title('操作回执'),...lines,space(),sub('按日核对')));
    const columns=['美西日',...(budget?['分时预算']:[]),'出价',extraLabel];
    const cells=dates.map(d=>{
      const stampFor=k=>meta.get(d)?.[k]||(data.coverage_error||!valid&&slots?'待核':'未取得');
      const extra=other.get(d)||(covered.has(d)?'已取得':data.operations_error||data.operations&&!ops?'待核':'未取得');
      return el('tr','',[d,...(budget?[stampFor('budget')]:[]),stampFor('bid'),extra].map(v=>el('td','',v)));
    });
    area.append(heading,sub('按美西时间显示标准查询的接收时刻。定向查询仍可提供记录，缺少回执、空回执和盘中数据都不能证明全天无操作。'),
      div('exe-calendar',el('table','',el('thead','',el('tr','',columns.map(c=>el('th','',c)))),el('tbody','',cells))));
    return area;
  }

  function groupLedger(data,initial,active,problem,timing,options){
    const root=div('lsh-section exe-group-log');
    const groupOnly=!data.campaign_access;
    const ops=data.operations&&!data.operations_error&&verifiedOperations(data,initial)?data.operations:null;
    const missing=!!(data.operations_error||data.operations&&!ops);
    const all=mergeHistory(data,ops);
    const primary=new Set(data.items.map(x=>x.event_id));
    const intraday=new Set(ops?.intraday_days||[]);
    const chooseDay=data.start_date!==data.end_date&&!options.directoryCalendar;
    const when=input('day','只筛选已载入的操作日期','','date');
    when.min=data.start_date;when.max=data.end_date;
    const level=select('level','操作层级',groupOnly?[levels[1]]:[...levels,['campaign','仅所属活动']],groupOnly?'group':'both');
    if(groupOnly)level.disabled=true;
    const source=select('source','操作来源',[['','全部来源'],...[...new Set(all.map(x=>x.event.source))].map(s=>[s,s])]);
    const kind=select('kind','操作类型',[
      ['','全部操作类型'],['budget','预算'],['bid','出价'],['state','状态'],['state_changed','已确认状态变化'],
      ['negative','全部否定'],['negative_phrase','否定词组'],['negative_exact','否定精准'],
      ['placement','广告位'],['placement_changed','已确认广告位调整'],['name','名称修改'],['other','其他']
    ].filter(([v])=>!groupOnly||v!=='budget'&&!v.startsWith('placement')));
    const change=select('change','变动判定',[['','全部变动'],...Object.entries(verdicts)]);
    const order=select('order','时间顺序',[['desc','最新在前'],['asc','最早在前']],'desc');
    const query=input('query','操作对象、否定词或 ID');
    const exportBtn=button('export','导出筛选结果',()=>{
      if(!active()||!rows.length||exportBtn.disabled)return;
      try{saveTimeline(rows,data);}catch{error.textContent='导出失败，请重新读取当日回执。';}
    });
    const error=sub();error.setAttribute('role','status');
    const metrics=key(div('exe-counts'),'summary'),coverage=div(''),result=div('lsh-records');
    const reset=button('reset','重置',()=>{
      for(const node of [when,source,kind,change,query])node.value='';
      level.value=groupOnly?'group':'both';order.value='desc';render();
    },'link');
    if(groupOnly)root.append(key(note('仅核实组内记录。活动预算、广告位与其他组记录未开放。'),'group-only'));
    if(timing)root.append(timing);
    if(problem)root.append(problem);
    if(missing)root.append(note(data.operations_error==='range_too_large'?
      '补充操作过多，请缩短日期。':data.operations_error==='operation_query_timeout'?
      '其他操作查询超时，已保留可核实的金额记录。':'其他操作回执未通过核验，已保留可核实的金额记录。',true));
    if(data.truncated||ops?.truncated)root.append(note('本次仅载入部分记录，筛选、统计与导出限于已载入的操作。',true));
    if(chooseDay)root.append(sub('日期只筛选已载入的操作。查当天活动快照，请从逐日表现选择单日。'));
    root.append(coverage);
    let rows=[];
    function render(requested=1){
      if(!active())return;
      error.textContent='';
      if(groupOnly)level.value='group';
      if(timing)timing.hidden=level.value==='group';
      const date=chooseDay&&when.value&&when.value>=data.start_date&&when.value<=data.end_date?when.value:'';
      coverage.replaceChildren(coverageLine(data,ops,level.value,date));
      const q=query.value.trim().toLowerCase();
      rows=all.filter(item=>{
        const {event:e,detail,fields,categories,target,match}=item;
        if(level.value==='campaign'&&!campaignLevel(e)||level.value==='group'&&campaignLevel(e)||
          date&&e.day!==date||source.value&&source.value!==e.source)return false;
        if(kind.value&&!categories.includes(kind.value)&&!(detail&&operationMatches(detail,kind.value)))return false;
        return !q||[e.object_id,e.campaign_id,e.group_id,detail?.object_id].includes(q)||
          [target,match,(detail||e).group_name,(detail||e).campaign_name,
            ...fields.filter(f=>['名称','关键词','否定关键词','否定词','MSKU'].includes(f.label)).flatMap(f=>[f.before,f.after])]
            .some(v=>v?.toLowerCase().includes(q));
      }).map(x=>kind.value?assess(x,kind.value):x).filter(x=>!change.value||change.value===x.result);
      const direction=order.value==='asc'?1:-1;
      rows.sort((a,b)=>direction*a.event.local_time.localeCompare(b.event.local_time)||
        a.event.event_id.localeCompare(b.event.event_id));
      const total=rows.length,pages=Math.max(1,Math.ceil(total/pageSize)),page=Math.max(1,Math.min(requested,pages));
      const prev=button('prev','上一页',()=>render(page-1)),next=button('next','下一页',()=>render(page+1));
      prev.disabled=page<=1;next.disabled=page>=pages;
      exportBtn.disabled=!total;
      const n=filter=>count(rows.filter(filter).length);
      const related=n(x=>x.detail&&primary.has(x.event.event_id));
      const complete=ops&&!ops.truncated&&ops.receipts&&
        (date?ops.days.includes(date)&&!intraday.has(date):
          ops.days.length===span(data.start_date,data.end_date)&&!intraday.size);
      const negatives=n(x=>x.categories.includes('negative'));
      const negativeCount=complete?negatives:negatives==='0'?'—':negatives+'（小计）';
      metrics.replaceChildren(title('已载入 · 去重 ',count(total),' 条'),
        chip('已变更 '+n(x=>x.result==='changed'),'ok'),
        chip('未变 '+n(x=>x.result==='same')),chip('待核 '+n(x=>['unknown','pending'].includes(x.result)),'warn'),
        chip('失败 '+n(x=>x.result==='failed')),
        sub('分时策略 '+n(x=>x.event.source==='分时策略')+' · 否定 '+negativeCount+
          (related!=='0'?' · 双回执 '+related:'')));
      const list=key(div('exe-list'),'list');
      if(total){
        const labels=['美西操作时间','类型与来源','操作对象','操作前 → 操作后','变动判定','回执'];
        list.append(key(div('exe-line exe-heading',labels.map(s=>el('span','',s))),'heading'),
          ...rows.slice((page-1)*pageSize,page*pageSize).map(x=>timelineEntry(x,intraday)));
      }else list.append(div('ry-empty','当前筛选范围没有匹配的操作记录。'));
      result.replaceChildren(line(metrics,space(),order,...(pages>1?[prev,key(sub(page+' / '+pages),'page'),next]:[])),list);
    }
    for(const el of [level,when,source,kind,change,order])el.onchange=()=>render();
    query.oninput=()=>render();
    if(all.length){
      root.append(line(chooseDay&&when,!groupOnly&&level,kind,source,change,query,reset,space(),exportBtn),
        result,error,sub('同一操作可能同时涉及出价与启停，合计只计一次。缺少前值不能确认变动，出价不等于实际 CPC。'));
    }else if(!problem||ops)root.append(note('已取得的回执中没有该范围的可展示操作，不能据此判断未发生。'));
    render();
    return root;
  }

  function view(data, initial, active, externalLevel, problem, fromReport,options) {
    const root=div('lsh-section'),box = div('lsh-section');
    const groupOnly=data.campaign_access===false;
    const timing=data.campaign_access===true&&data.start_date===data.end_date?
      (data.timing_error?key(note('活动快照未通过核对。',true),'timing-error'):
        data.timing_observations?timingCard(data):null):null;
    if(!externalLevel&&initial.group_id&&typeof data.campaign_access==='boolean'&&
        (options?.directoryCalendar||data.product_scope||window.RuiyiFocus?.release_kind==='focus')){
      const price=dayBudget(data);
      const facts=price||timing?div('lsh-section',price,timing):null;
      const separate=facts&&data.native_operations&&window.PilotNativeOperations;
      const supplement=groupLedger(data,initial,active,problem,separate?null:facts,options);
      const ledger=window.PilotNativeOperations?.render(data,supplement,active,
        separate?visible=>{facts.hidden=!visible;}:null)??supplement;
      return separate?div('lsh-section',facts,ledger):ledger;
    }
    let ops;
    if(data.operations_error||Object.hasOwn(data,'operations')){
      if(!data.operations_error&&verifiedOperations(data,initial))ops=operationPanel(data,active);
      else root.append(note(data.operations_error==='range_too_large'?
        '区间操作过多，请缩短日期':'其他操作回执未通过核验',true));
    }
    const type = initial.ad_type && initial.ad_type!=='ALL' ? initial.ad_type : '';
    const fixed = [type,initial.campaign_id && '活动 ID '+initial.campaign_id,
      initial.group_id && '广告组 ID '+initial.group_id].filter(Boolean);
    const first=data.start_date||[data.first_day,ops&&data.operations.days[0]].filter(Boolean).sort()[0];
    const last=data.end_date||[data.last_day,ops&&data.operations.days.at(-1)].filter(Boolean).sort().at(-1);
    const scope = !first?'操作回执':first===last?first:first+' 至 '+last;
    if(problem)box.append(problem);
    else box.append(div('lsh-title',
      line(title(scope),chip(groupOnly?'组内出价':ops?'预算与出价 · 独立操作快照':'独立操作快照','blue'),data.after_release && chip('版本发布后采集','warn'),space(),
        sub('美西接收至 ',stamp(data.observed_at))),
      !groupOnly&&sub('分时预算按已取回的活动查询，竞价按已归档的操作查询。缺少某类记录不代表没有发生。'),
      data.items.length>0 && sub('有记录的日期　',data.first_day,
        data.last_day===data.first_day?'':' 至 '+data.last_day,
        ' · 共 ',count(new Set(data.items.map(x=>x.day)).size),' 天，按操作编号去重。')));
    if(groupOnly)root.append(key(note('仅组内 · 所属活动未核实为试点独占，不展示活动预算、模板及其他组操作。'),'group-only'));
    else if(fixed.length&&!fromReport)root.append(note('限定范围　'+fixed.join(' · ')+
      (initial.group_id?'。所属活动的操作单独标明，预算未分摊到广告组。':'')));
    if(timing)root.append(timing);
    if (!problem&&(data.status==='partial' || data.truncated)) {
      box.append(note('仅显示部分回执，当前载入 '+count(data.items.length)+' / '+count(data.total)+' 条。统计与筛选仅限已载入的记录。',true));
    }
    if (!problem&&!data.items.length) {
      box.append(note(ops?'该范围没有可展示的预算或出价记录，不能据此判断未发生。':
        '该范围没有可展示的操作记录。请以已归档的领星回执为准。'));
    }
    if (!ops&&(problem||!data.items.length)){root.append(box);return root;}
    const date = input('day','美西操作日期','','date');
    date.min=first;date.max=last;
    const campaign = input('campaign','活动名称或 ID',initial.campaign_id||'');
    const group = input('group','广告组名称或 ID',initial.group_id||'');
    const channel = select('ad-type','广告类型',[['','全部广告'],...['SP','SB','SD'].map(v=>[v,v]),
      ...(ops&&data.operations.items.some(x=>x.ad_type==='UNKNOWN')?[['UNKNOWN','类型待核']]:[])],type);
    campaign.disabled=!!initial.campaign_id;
    group.disabled=!!initial.group_id;
    channel.disabled=!!type;
    const source = select('source','操作来源',[['','全部来源'],...[...new Set(data.items.map(x=>x.source))].map(v=>[v,v])]);
    const kind = select('kind','操作类型',[['','全部操作'],...Object.entries(kinds)]);
    const change = select('change','变更状态',[['','全部状态'],...Object.entries(changes)]);
    const accessLevels=groupOnly?[levels[1]]:data.campaign_access===true&&initial.group_id?
      [...levels,['campaign','仅所属活动']]:levels;
    const level = externalLevel||select('level','操作层级',accessLevels,groupOnly?'group':'both');
    if(groupOnly){level.value='group';level.disabled=true;}
    const order = select('order','时间顺序',[['desc','最新在前'],['asc','最早在前']],'desc');
    const metrics = div(''), results = div('lsh-records');
    let page = 1;
    const reset = () => {
      campaign.value=initial.campaign_id||'';
      group.value=initial.group_id||'';
      channel.value=type;
      for (const node of [date,source,kind,change]) node.value='';
      if(!externalLevel)level.value=groupOnly?'group':'both';
      order.value='desc';
      page=1;
      render();
    };
    const focus = (x, byGroup) => {
      campaign.value=x.campaign_id;
      group.value=byGroup?x.group_id:'';
      channel.value=x.ad_type;
      for (const node of [source,kind,change]) node.value='';
      page=1;
      render();
    };
    const match = (idValue,name,term) => !term || (/^\d+$/.test(term)
      ? idValue===term : (name||'').toLowerCase().includes(term));
    function render() {
      if (!active()) return;
      if(groupOnly)level.value='group';
      if(timing)timing.hidden=level.value==='group';
      const c = initial.campaign_id || campaign.value.trim().toLowerCase();
      const g = initial.group_id || group.value.trim().toLowerCase();
      const inGroup = x => x.group_id!==null && match(x.group_id,x.group_name,g);
      const campaignKey = x => x.ad_type+'|'+x.campaign_id;
      const belongs = x=>(!type||x.ad_type===type) && (!channel.value||x.ad_type===channel.value) &&
        match(x.campaign_id,x.campaign_name,c);
      const budget=data.items.filter(belongs),other=ops?data.operations.items.filter(belongs):[];
      // Resolve parent activities before applying date or operation filters.
      const parentKeys = new Set(g ? [...budget,...other].filter(x=>x.campaign_id&&x.ad_type!=='UNKNOWN'&&inGroup(x)).map(campaignKey) : []);
      const fromScope = c && g && c===initial.campaign_id && g===initial.group_id &&
        (!initial.ad_type || initial.ad_type==='ALL' || channel.value===initial.ad_type);
      const scoped = x=>
        ((level.value!=='campaign'&&inGroup(x)) || (level.value!=='group' && (!g ||
          (campaignLevel(x) && (fromScope || parentKeys.has(campaignKey(x))))))) &&
        (!date.value || x.day===date.value);
      if(ops)ops.update(other.filter(scoped),date.value);
      if(!data.items.length)return;
      const matches = budget.filter(x=>scoped(x) && (!source.value || x.source===source.value) &&
        (!kind.value || x.kind===kind.value) && (!change.value || state(x)===change.value));
      const direction = order.value==='asc'?1:-1;
      matches.sort((a,b)=>direction*a.local_time.localeCompare(b.local_time) || a.page-b.page || a.row-b.row ||
          a.event_id.localeCompare(b.event_id));
      const pages = Math.max(1,Math.ceil(matches.length/pageSize));
      const prev = button('prev','上一页',()=>{if (page>1) {page--;render();}});
      const next = button('next','下一页',()=>{if (page<pages) {page++;render();}});
      prev.disabled=page<=1;
      next.disabled=page>=pages;
      const pager = line(title('操作时间轴'),sub('美西时间 · 金额 USD · 共 ',count(matches.length),' 条'),
        g && matches.some(campaignLevel) && chip('含所属活动操作','blue'),space(),order,prev,key(el('span','',page+' / '+pages),'page'),next);
      metrics.replaceChildren(summary(matches,groupOnly));
      const list = key(div('exe-list'),'list');
      if (matches.length) {
        const labels=['操作时间','类型与来源','活动 / 广告组与对象','操作前　→　操作后','变更状态','回执'];
        const header = key(div('exe-line exe-heading',labels.map(label=>el('span','',label))),'heading');
        list.append(header,...matches.slice((page-1)*pageSize,page*pageSize).map(x=>record(x,focus,initial)));
      } else {
        list.append(div('ry-empty','当前筛选没有匹配记录。仅展示已归档的领星操作，缺少记录不能证明未发生。'));
      }
      results.replaceChildren(pager,list);
    }
    const filters = line(!externalLevel&&first!==last&&date,!type&&channel,!initial.campaign_id&&campaign,!initial.group_id&&group,
      !externalLevel&&level,...(!ops?[source,!groupOnly&&kind,change]:[]),button('reset','清除筛选',reset,'link'));
    for (const input of [campaign,group]) input.oninput=()=>{page=1;render();};
    for (const choice of [date,channel,source,kind,change,order,level]) choice.onchange=()=>{page=1;render();};
    if(ops){
      if(!externalLevel||data.items.length)root.append(filters);
      root.append(ops.view);
    }
    root.append(box);
    if(data.items.length)box.append(ops?line(source,!groupOnly&&kind,change):filters,metrics,
      sub('保留金额未变的执行记录。出价为操作时的设置值，实际 CPC 需查看效果报表。'),results);
    render();
    return root;
  }

  async function mount(panel, opts, initial={}) {
    if (!panel.isConnected || (opts.current && !opts.current())) return;
    if(window.RuiyiFocus?.enabled===true&&
        (initial.ad_type!=='SP'||!id(initial.campaign_id)||!id(initial.group_id))){
      panel.replaceChildren(note('请先从试点商品选择已核实的 SP 广告组。'));
      return;
    }
    const shell = div('exe');
    sessions.set(panel,shell);
    panel.replaceChildren(shell);
    const active = () => sessions.get(panel)===shell && shell.isConnected && (!opts.current||opts.current());
    const errorBox = msg => {
      const message = note(msg,true);
      message.setAttribute('role','alert');
      return div('lsh-section',message,line(button('retry','重新读取',()=>{
        if (active()) return mount(panel,opts,initial);
      })));
    };
    const problem=msg=>shell.replaceChildren(errorBox(msg));
    panel.setAttribute('aria-busy','true');
    shell.replaceChildren(sub('正在读取领星操作回执…'));
    try {
      if (['campaign_id','group_id'].some(k=>initial[k]!=null&&initial[k]!==''&&!id(initial[k])) ||
          ![null,undefined,'','ALL','SP','SB','SD'].includes(initial.ad_type)) {
        return problem('活动、广告组或广告类型的筛选条件无效，已停止显示。');
      }
      const data = await opts.request('ads/execution-evidence',{});
      if (!active()) return;
      if(window.RuiyiFocus?.enabled===true){
        window.PilotV5?.verifyFocus?.(data);
        if(typeof data.campaign_access!=='boolean'||!same(data,initial,['start_date','end_date','campaign_id','group_id','ad_type'])||
            !data.items?.every(x=>x.ad_type==='SP'&&x.campaign_id===initial.campaign_id&&
              (x.group_id===initial.group_id||campaignLevel(x))))
          return problem('广告组范围不一致，已停止展示。');
      }
      if (!verify(data,opts,initial)) return problem('回执与当前店铺、版本或明细不一致，已停止显示。');
      if (data.status==='unavailable') {
        const reason = {
          missing_source_schema:'当前库尚未提供领星操作回执。',
          outside_profile:'该广告账号不在本次领星操作归档范围内。',
          missing_execution_receipts:'当前查询范围尚未取得领星预算与出价回执。缺少记录不能证明未发生。',
          invalid_execution_receipt:'领星操作回执未通过完整性核验，已停止显示。',
          receipt_too_large:'单批回执超过可核验的明细上限，暂不显示。'
        };
        const message=Object.hasOwn(reason,data.reason)?reason[data.reason]:'当前暂时无法核实领星操作回执。';
        if(data.reason==='missing_source_schema'&&initial.group_id&&initial.ad_type==='SP'&&
            window.RuiyiFocus?.release_kind==='focus'&&typeof data.campaign_access==='boolean'&&
            (data.native_operations||data.campaign_access&&data.native_receipt_days?.length))
          return shell.replaceChildren(view(data,initial,active,opts.executionLevel,
            errorBox('当前库尚未提供 MCP 补充记录。'),opts.fromReport,opts));
        if(['missing_execution_receipts','invalid_execution_receipt','receipt_too_large'].includes(data.reason)&&
            (Object.hasOwn(data,'operations')||data.operations_error||Object.hasOwn(data,'campaign_access')))
          return shell.replaceChildren(view(data,initial,active,opts.executionLevel,errorBox(message),opts.fromReport,opts));
        return problem(message);
      }
      shell.replaceChildren(view(data,initial,active,opts.executionLevel,null,opts.fromReport,opts));
    } catch(error) {
      if (active()) problem(error?.name==='FocusDenied'?
        opts.fromReport&&initial.start_date!==initial.end_date?'整段日期未能核实试点独占归属，请从逐日表现选择具体日期。':
          '未核实为试点独占广告组，无法查看操作。请返回选择其他组。':
        '操作回执读取失败，请稍后重试。');
    } finally {
      if (active()) panel.removeAttribute('aria-busy');
    }
  }
  // OpenAPI gives us a group timeline. The independent budget and bid feed
  // covers a different set of events, so it has its own view and no shared total.
  const actionLabels={DAYPART_BUDGET:'分时预算',BUDGET_CHANGE:'预算调整',DAYPART_BID:'分时调价',
    BID_CHANGE:'调整出价',PLACEMENT_ADJUST:'广告位调幅',STATE_TOGGLE:'启停',
    NEGATIVE_ADD:'新增否定',NEGATIVE_REMOVE:'移除否定',STRATEGY_CHANGE:'竞价策略',OTHER:'其他操作'};
  const origins={DAYPARTING:'分时执行',MANUAL:'手动操作',API_LOG:'平台日志',AUTO_RULE:'自动规则'};
  const states={enabled:'已启用',paused:'已暂停',archived:'已归档'};
  const groupIdentity=r=>[r.profile_id,r.ad_type,r.campaign_id,r.ad_group_id].join('/');
  const same=(obj,scope,keys)=>keys.every(k=>(obj[k]??null)===(scope[k]??null));
  const check=ok=>{if(!ok)throw Error('review scope mismatch');};
  const channels=['SP','SB','SD'];
  const span=(a,b)=>(Date.parse(b)-Date.parse(a))/86400000+1;
  const range=(a,b)=>a===b?a:a+' 至 '+b;
  const placementBefore='PLACEMENT_BEFORE_ONLY';
  const placementLabel='广告位原值待核';
  const placements={PLACEMENT_REST_OF_SEARCH:'其余搜索结果',PLACEMENT_PRODUCT_PAGE:'商品详情页',
    PLACEMENT_PRODUCT_PAGES:'商品详情页',PLACEMENT_TOP:'搜索结果顶部',PLACEMENT_TOP_OF_SEARCH:'搜索结果顶部'};
  const fieldName=code=>Object.hasOwn(placements,code)?placements[code]:code;
  function placementFields(context,only) {
    if(!context)return null;
    if(context.oversized)return sub('原始日志过长，补充字段未展开。');
    const fields=context.before_only.filter(f=>Object.hasOwn(placements,f.code));
    const hidden=context.truncated||context.before_only_total>context.before_only.length;
    if(!fields.length&&!hidden)return null;
    const items=fields.map(f=>{
      const missing=f.value==null||/^(?:null)?$/i.test(String(f.value).trim());
      const raw=f.value_truncated?'原值未完整展开':missing?'原值未返回':String(f.value);
      return line(sub(fieldName(f.code),f.occurrence>1?' · 第 '+f.occurrence+' 次':''),title(raw),
        sub('新值未返回'));
    });
    return key(div('',fields.length>0&&title(only?'原始字段':'广告位原值待核'),items,
      hidden&&sub('部分原始字段未完整展开。'),
      fields.length>0&&sub('仅记录操作前的原文，无法确认广告位是否调整。')),'placement-originals');
  }
  function operation(x) {
    const only=x.action_type===placementBefore;
    const neg=x.action_type.startsWith('NEGATIVE')||x.object_type?.startsWith('NEGATIVE');
    const change=only?placementLabel:x.action_label||actionLabels[x.action_type]||x.action_type;
    const kind=String(x.negative_match_type||'').toLowerCase().replace(/[_\s-]/g,'');
    const mode=({negativeexact:'精准否定',negativephrase:'词组否定',exact:'精准否定',phrase:'词组否定'})[kind];
    const name=x.object_name||x.negative_details?.text||(neg?'否定对象未返回':x.object_id||'对象未返回');
    const monetary=['BID_CHANGE','BUDGET_CHANGE','DAYPART_BID','DAYPART_BUDGET'].includes(x.action_type);
    const presented=v=>{
      if(v==null||v===''||v==='null')return '—';
      if(monetary&&amount(String(v)))return money(String(v));
      return states[String(v).toLowerCase()]||String(v);
    };
    const before=presented(x.before_value),after=presented(x.after_value);
    const row=el('summary','rev-event-line',
      div('rev-event-time',title(x.occurred_at.slice(11,19)),sub(x.day.slice(5).replace('-','/'))),
      div('rev-event-tag',chip(change,only||neg?'warn':monetary?'ok':'blue'),
        sub(x.level==='campaign'?(x.action_type.includes('BUDGET')?'活动预算':'所属活动'):'广告组内',
            only?(x.source_kind==='extracted'?' · 提取件':' · 原始回包'):'')),
      div('rev-event-name',title(name),
        sub([neg&&(mode||x.negative_match_type||'匹配待核'),
          x.action_type==='PLACEMENT_ADJUST'&&fieldName(x.field_changed),origins[x.execution_source]||x.execution_source,
          x.possible_duplicate&&'疑似重复',x.cross_source_candidate&&'跨来源相似'].filter(Boolean).join(' · '))),
      only?sub('新值未返回'):before==='—'&&after==='—'?sub(x.context_note==='create'?'创建记录':'未返回前后值'):
        div('rev-event-values',el('span','',before),el('span','exe-arrow','→'),title(after)),
      el('span','exe-toggle','详情'));
    const match=x.negative_match_type||'未返回';
    const fields=div('rev-event-detail',
      line(title(change),chip(x.function_name||x.execution_source||'来源待核'),sub(stamp(x.occurred_at),' 美西 ',x.occurred_at.slice(19))),
      sub('对象 ',x.object_id||'未返回',x.field_changed?'　字段 '+fieldName(x.field_changed):''),
      neg&&sub('否定匹配 ',mode||match,x.negative_details?.match_source==='operate_before'?' · 移除前记录':''),
      !only&&sub('原值 ',x.before_value??'未返回','　后值 ',x.after_value??'未返回'),
      placementFields(x.source_context,only),
      x.cross_source_candidate&&sub('相似事件 ',x.cross_source_candidate.event_id,'，保留两条来源。'),
      sub('批次 ',x.batch_id,'　事件 ',x.event_id));
    return key(el('details','rev-event',row,fields),'log-row');
  }
  function checkPage(data,page,size) {
    check(data.page===page&&data.page_size===size&&Number.isSafeInteger(data.total)&&data.total>=0&&
      Array.isArray(data.items)&&data.items.length===Math.max(0,Math.min(size,data.total-(page-1)*size)));
  }
  function buttons(data,run,prefix) {
    const last=Math.max(1,Math.ceil(data.total/data.page_size));
    const prev=button(prefix+'-prev','上一页',()=>run(data.page-1));
    const next=button(prefix+'-next','下一页',()=>run(data.page+1));
    prev.disabled=data.page<=1;
    next.disabled=data.page>=last;
    return line(prev,sub(data.page+' / '+count(last)),next);
  }
  function failure(host,retry){
    const warning=note('未能核对当前范围的记录，请重试。',true);
    warning.setAttribute('role','alert');
    host.replaceChildren(warning,line(button('retry','重新读取',retry)));
  }
  function validGroup(r,q) {
    return r&&id(r.profile_id)&&id(r.campaign_id)&&id(r.ad_group_id)&&channels.includes(r.ad_type)&&
      (q.ad_type==='ALL'||r.ad_type===q.ad_type)&&['profile_id','campaign_id','ad_group_id'].every(
        k=>!q[k]||r[k]===q[k]);
  }
  function checkLog(data,q) {
    checkPage(data,q.page,q.page_size);
    check(same(data,q,['start_date','end_date','profile_id','campaign_id','ad_group_id','ad_type','window'])&&
      /^[0-9a-f]{64}$/.test(data.evidence_id)&&(!q.evidence_id||data.evidence_id===q.evidence_id)&&
      data.timezone==='America/Los_Angeles'&&data.currency==='USD'&&
      ['ready','empty','partial','unavailable'].includes(data.status)&&
      (!['empty','unavailable'].includes(data.status)||data.total===0));
    const only=q.placement_before===true;
    if(only){
      check(q.ad_type==='SP'&&!q.action_type&&data.placement_before===true&&
        data.record_kind==='placement_before'&&data.include_campaign===q.include_campaign);
    }else{
      check((data.placement_before===undefined||data.placement_before===false)&&
        data.record_kind!=='placement_before'&&
        (data.include_campaign===undefined||data.include_campaign===q.include_campaign));
    }
    const ids=new Set();
    for(const x of data.items){
      check(x&&['campaign','group'].includes(x.level)&&(q.include_campaign||x.level==='group')&&
        x.event_id&&!ids.has(x.event_id)&&x.batch_id&&day(x.day)&&x.day>=q.start_date&&x.day<=q.end_date&&
        typeof x.occurred_at==='string'&&x.occurred_at.slice(0,10)===x.day&&
        /-0[78]:00$/.test(x.occurred_at)&&Number.isFinite(Date.parse(x.occurred_at))&&
        typeof x.action_type==='string'&&(!q.action_type||x.action_type===q.action_type));
      check((x.action_type===placementBefore)===only);
      const ctx=x.source_context;
      if(only){
        check(x.context_note==='before_only'&&!Object.hasOwn(x,'before_value')&&!Object.hasOwn(x,'after_value')&&ctx&&
          ['response','extracted'].includes(x.source_kind)&&
          id(x.object_id)&&typeof x.object_type==='string'&&x.object_type&&
          (x.object_type!=='CAMPAIGN'||x.level==='campaign')&&
          typeof x.event_id==='string'&&x.event_id.startsWith(x.batch_id+':')&&
          /^[a-f0-9]{64}:[1-9]\d*:[1-9]\d*:1$/.test(x.event_id));
      }
      if(ctx){
        check(Array.isArray(ctx.before_only)&&ctx.before_only.length<=32&&
          typeof ctx.truncated==='boolean'&&typeof ctx.oversized==='boolean');
        if(ctx.oversized){
          check(ctx.truncated&&!ctx.before_only.length&&ctx.before_only_total===null);
        }else{
          check(Number.isSafeInteger(ctx.before_only_total)&&ctx.before_only_total>=ctx.before_only.length&&
            (ctx.truncated||ctx.before_only_total===ctx.before_only.length));
        }
        if(only){
          check((ctx.oversized||ctx.before_only.length>0)&&Array.isArray(ctx.initial_fields)&&
            !ctx.initial_fields.length&&(ctx.initial_fields_total===0||ctx.initial_fields_total===null));
        }
        const positions=new Set();
        for(const f of ctx.before_only){
          const hidden=f&&f.code===null&&f.value===null&&f.code_truncated&&f.value_truncated&&ctx.truncated;
          check(f&&(hidden||typeof f.code==='string'&&(!only||Object.hasOwn(placements,f.code)))&&
            Number.isSafeInteger(f.source_index)&&f.source_index>0&&!positions.has(f.source_index)&&
            Number.isSafeInteger(f.occurrence)&&f.occurrence>0&&typeof f.code_truncated==='boolean'&&
            typeof f.value_truncated==='boolean'&&(!(f.code_truncated||f.value_truncated)||ctx.truncated)&&
            (f.value===null||typeof f.value==='string'&&[...f.value].length<=512));
          positions.add(f.source_index);
        }
      }
      ids.add(x.event_id);
    }
    check(Array.isArray(data.coverage));
    const dates=new Set();
    for(const r of data.coverage){
      check(day(r.day)&&r.day>=q.start_date&&r.day<=q.end_date&&!dates.has(r.day)&&
        Number.isSafeInteger(r.available)&&Number.isSafeInteger(r.required)&&r.available>=0&&
        r.required>=r.available&&r.required>0);
      dates.add(r.day);
    }
    check(data.coverage.length===span(q.start_date,q.end_date));
  }
  function logCoverage(result) {
    const days=result.coverage,covered=days.filter(r=>r.available>0);
    const partial=covered.filter(r=>r.available<r.required).length;
    const missing=days.length-covered.length;
    const stamp=r=>r.day.slice(5).replace('-','/');
    let description=days.length===1?stamp(days[0])+(missing?' 未取得操作日志':partial?' 仅部分类别有日志':' 已取得操作日志'):
      !covered.length?'所选 '+days.length+' 天均未取得操作日志':
      covered.length===1?'仅 '+stamp(covered[0])+' 有操作日志，另 '+missing+' 天未取得':
      missing?'已取得 '+covered.length+' 天操作日志，另 '+missing+' 天未取得':
      '操作日志已覆盖 '+days.length+' 天';
    if(partial&&days.length>1)description+=' · '+partial+' 天仅部分类别';
    const datesWithRows=new Set(result.items.map(r=>r.day));
    const lines=days.slice().reverse().map(r=>{
      const incomplete=r.available<r.required;
      const empty=r.status==='empty'||(result.items.length===result.total&&!datesWithRows.has(r.day));
      const state=!r.available?'未取得日志':r.status==='empty'?'已取空报表':
        (incomplete?'部分类别':'类别已齐')+(empty?' · 已取范围无匹配':datesWithRows.has(r.day)?' · 有匹配':'');
      return line(title(r.day),chip(state,incomplete?'warn':''),sub(r.available+' / '+r.required+' 类'));
    });
    const element=key(el('details','rev-coverage',
      el('summary','',chip(description,missing||partial?'warn':'ok'),el('span','','逐日依据')),
      div('rev-proof',...lines)),'log-coverage');
    return {element,covered};
  }
  function groupLog(container,opts,active,row) {
    let sequence=0,execution=false;
    const choices=[['','全部操作'],...Object.entries(actionLabels)];
    if(row.ad_type==='SP')choices.push([placementBefore,placementLabel]);
    const action=select('log-action','操作类型',choices);
    const level=select('log-level','操作层级',levels,'both');
    const dates=[];
    for(let n=Date.parse(opts.end);n>=Date.parse(opts.start);n-=86400000){
      const day=new Date(n).toISOString().slice(0,10);
      dates.push([day,day]);
    }
    const days=select('log-day','操作日期',[['','全部日期'],...dates],opts.scope?.day||'');
    days.hidden=opts.start===opts.end;
    const expand=button('whole-span','查看整段',()=>{days.value='';return show();},'link');
    const jump=()=>active()&&opts.openTerms(row,{start:opts.start,end:opts.end,day:days.value||undefined});
    const switchSource=button('group-execution','本组预算与出价',()=>{
      if(!active())return;
      execution=!execution;
      return show();
    },'link');
    const head=div('rev-focus',
      line(chip(row.ad_type,'blue'),sub(row.campaign_name===row.name?'广告组与活动同名':row.campaign_name||'活动 '+row.campaign_id)),
      line(title(row.name||'组 '+row.ad_group_id),space(),switchSource,button('to-terms','看本组搜索词 ›',jump,'link')),
      sub('广告组 ',row.ad_group_id,'　活动 ',row.campaign_id));
    const host=div('rev-log-host');
    const controls=line(action,level,days,expand);
    container.replaceChildren(head,controls,host);
    action.onchange=days.onchange=()=>show();
    async function show(page=1,pin) {
      if(!active())return;
      const token=++sequence;
      const live=()=>active()&&token===sequence;
      expand.hidden=days.hidden||!days.value;
      expand.title=range(opts.start,opts.end);
      action.hidden=execution;
      switchSource.textContent=execution?'返回本组操作日志':'本组预算与出价';
      switchSource.setAttribute('aria-pressed',String(execution));
      // The independent feed has its own event identifiers and totals. Only
      // the group, date and level survive a source change.
      if(execution){
        level.onchange=null;
        const scope={ad_type:row.ad_type,campaign_id:row.campaign_id,group_id:row.ad_group_id,
          start_date:days.value||opts.start,end_date:days.value||opts.end};
        return mount(host,{...opts,current:live,executionLevel:level,request:async path=>{
          const data=await opts.request(path,{...scope,profile_id:row.profile_id});
          check(live()&&same(data,scope,Object.keys(scope))&&
            data.items.every(x=>x.ad_type===scope.ad_type&&x.campaign_id===scope.campaign_id&&
              (x.group_id===scope.group_id||campaignLevel(x))));
          return data;
        }},scope);
      }
      level.onchange=()=>show();
      const args={profile_id:row.profile_id,campaign_id:row.campaign_id,ad_group_id:row.ad_group_id,
        ad_type:row.ad_type,window:7,start_date:days.value||opts.start,end_date:days.value||opts.end,
        page,page_size:pageSize,include_campaign:level.value==='both'};
      const only=action.value===placementBefore;
      if(only)args.placement_before=true;
      else if(action.value)args.action_type=action.value;
      if(pin)args.evidence_id=pin;
      host.setAttribute('aria-busy','true');
      host.replaceChildren(sub('正在核对所选广告组的操作…'));
      try{
        const result=await opts.request('ads/timeline',args);
        if(!live())return;
        checkLog(result,args);
        const {element,covered}=logCoverage(result);
        const summary=line(element,covered.length>0&&sub(count(result.total),only?' 条来源日志':' 条字段记录'),space(),
          result.total>pageSize&&buttons(result,next=>live()&&show(next,result.evidence_id),'events'));
        const info=only?sub('每条来源日志仅列一次。缺少新值的字段不计入已确认的调幅次数。',
          args.include_campaign?'所属活动的记录由活动下各组共享。':''):
          result.items.length?sub('美西时间倒序。一次操作可涉及多个字段。',args.include_campaign?'活动预算由所属广告组共享，不计作本组花费。':''):null;
        const blank=!result.items.length&&div('rev-empty',title(covered.length?
          (only?'已取得的日志中没有匹配的广告位原值':'已取得的日志中无匹配操作'):'所选日期没有可核对的操作日志'),
          sub(covered.length===result.coverage.length&&!covered.some(r=>r.available<r.required)?
            '可调整操作类型或层级。':'未取得日志的日期或类别无法判断是否有操作。',!expand.hidden?'可点“查看整段”检查其他日期。':''));
        const list=div('rev-stream',result.items.map(operation));
        host.replaceChildren(summary,...(info?[info]:[]),blank||list);
      }catch{
        if(live())failure(host,()=>live()&&show());
      }finally{if(live())host.removeAttribute('aria-busy');}
    }
    return show();
  }

  function groupBrowser(panel,opts,active) {
    const search=input('group-query','活动、组、关键词或 ID');
    search.maxLength=160;
    let linked=opts.scope;
    const type=select('group-type','广告类型',[['ALL','全部广告'],...channels.map(t=>[t,t])],linked?.ad_type||'ALL');
    const reset=button('clear-groups','重置',()=>{if(active()){linked=null;search.value='';type.value='ALL';load();}},'link');
    const submit=button('find-groups','搜索',()=>load(),'ry-cta');
    const left=div('rev-groups'),right=div('rev-events');
    const rail=div('rev-rail',line(title('广告组'),space(),type,reset),line(search,submit),left);
    panel.replaceChildren(div('exe rev-grid',rail,right));
    let reader=0,selection=0;
    type.onchange=()=>{linked=null;load();};
    search.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();linked=null;load();}};
    submit.onclick=()=>{linked=null;load();};
    function pick(row,button,live){
      if(!live())return;
      const n=++selection;
      for(const el of left.querySelectorAll('[data-exec="select-group"]'))el.setAttribute('aria-pressed',String(el===button));
      const local=linked?{...opts,start:linked.start||opts.start,end:linked.end||opts.end}: {...opts,scope:null};
      return groupLog(right,local,()=>live()&&n===selection,row);
    }
    async function load(page=1,term=search.value.trim()){
      if(!active())return;
      const n=++reader;
      const live=()=>n===reader&&active();
      const args={ad_type:type.value,search:term,start_date:opts.start,end_date:opts.end,
        window:7,page,page_size:20};
      if(linked){
        args.start_date=linked.start||opts.start;
        args.end_date=linked.end||opts.end;
        args.campaign_id=linked.campaign_id;
        args.ad_group_id=linked.group_id;
        if(linked.profile_id)args.profile_id=linked.profile_id;
      }
      left.setAttribute('aria-busy','true');
      left.replaceChildren(sub('正在读取广告组…'));
      right.replaceChildren(sub('选中广告组后在这里查看操作。'));
      try{
        const d=await opts.request('ads/groups',args);
        if(!live())return;
        checkPage(d,page,args.page_size);
        check(d.meta?.level==='groups'&&same(d.meta,args,['start_date','end_date','campaign_id',
          'ad_group_id','profile_id','ad_type','window'])&&
          !d.meta.child_asin&&!d.meta.parent_asin&&(!linked||d.total<=1)&&
          d.items.every(r=>validGroup(r,args))&&new Set(d.items.map(groupIdentity)).size===d.items.length);
        const segment=args.start_date!==opts.start||args.end_date!==opts.end;
        const label=sub(linked?'原词来源组 · '+(segment?range(args.start_date,args.end_date)+' · ':'')+'重置查看全部':
          '共 '+count(d.total)+' 个广告组');
        if(!d.items.length){
          left.replaceChildren(label);
          right.replaceChildren(note(linked?'当前版本无法核实此原词的来源组，未扩大范围。':'没有符合条件的广告组，请调整筛选。'));
          return;
        }
        const list=div('rev-group-list');
        const nodes=d.items.map(r=>{
          const node=button('select-group',[line(chip(r.ad_type),sub(states[String(r.state).toLowerCase()]||'状态待核')),
            title(r.name||'组 '+r.ad_group_id),sub(r.campaign_name===r.name?'组 ID '+r.ad_group_id:r.campaign_name||'活动 '+r.campaign_id)],()=>pick(r,node,live),'rev-group');
          node.title=[r.name||r.ad_group_id,r.campaign_name||r.campaign_id].join(' · ');
          return node;
        });
        list.append(...nodes);
        left.replaceChildren(label,list,...(d.total>20?[buttons(d,next=>live()&&load(next,term),'groups')]:[]));
        await pick(d.items[0],nodes[0],live);
      } catch {
        if(live())failure(left,()=>live()&&load(1,term));
      }finally{if(live())left.removeAttribute('aria-busy');}
    }
    return load();
  }
  async function review(panel,opts){
    if(window.RuiyiFocus?.enabled===true){
      panel.replaceChildren(note('请先从商品矩阵选择试点商品，再查看广告组操作。'));
      return;
    }
    const group=button('by-group','按广告组',()=>display('groups'));
    const execution=button('by-execution','全店预算与出价',()=>display('execution'));
    opts.toolbar.replaceChildren(group,execution);
    const today=opts.start===opts.today&&opts.end===opts.today;
    if(!today)opts.toolbar.append(button('today','看今日',opts.openToday,'link'));
    let revision=0;
    function display(mode){
      if(!opts.current())return;
      const n=++revision,active=()=>opts.current()&&revision===n;
      group.setAttribute('aria-pressed',String(mode==='groups'));
      execution.setAttribute('aria-pressed',String(mode==='execution'));
      if(mode==='groups'){
        opts.caption.textContent='按组查看操作日志，预算与出价内可核对启停、否定和广告位回执';
        return groupBrowser(panel,opts,active);
      }
      opts.caption.textContent='分时预算与出价，可另查启停、否定和广告位回执';
      const pulse=div(''),body=div('rev-execution');
      panel.replaceChildren(pulse,body);
      if(window.PilotAdPulse)window.PilotAdPulse.mount(pulse,{...opts,current:active,
        reloadData:()=>active()&&display('execution')}).catch(()=>{});
      const scope={start_date:opts.start,end_date:opts.end};
      return mount(body,{...opts,current:active,request:async (path,args)=>{
        const result=await opts.request(path,{...args,...scope});
        check(same(result,scope,['start_date','end_date']));
        return result;
      }},scope);
    }
    return display((today||opts.executionOnly)&&!opts.scope?'execution':'groups');
  }
  window.PilotExecution = Object.freeze({mount,review,templateEvidence});
})();
