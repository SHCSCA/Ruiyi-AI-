/* Product-scoped SP OpenAPI receipts. MCP keeps its own evidence, filters and counts. */
(() => {
  'use strict';
  const pt='America/Los_Angeles';
  const local=new Intl.DateTimeFormat('sv-SE',{timeZone:pt,year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const display=s=>s.slice(0,19).replace('T',' ');
  const day=s=>typeof s==='string'&&/^\d{4}-\d\d-\d\d$/.test(s)&&Number.isFinite(Date.parse(s))&&
    new Date(s).toISOString().slice(0,10)===s;
  const clock=s=>typeof s==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?-0[78]:00$/.test(s)&&
    Number.isFinite(Date.parse(s))&&local.format(Date.parse(s))===display(s);
  const id=s=>typeof s==='string'&&/^[1-9]\d{0,30}$/.test(s);
  const hash=s=>typeof s==='string'&&/^[0-9a-f]{64}$/.test(s);
  const natural=n=>Number.isSafeInteger(n)&&n>=0;
  const text=s=>s===null||typeof s==='string';
  const count=n=>n.toLocaleString('en-US');
  const check=ok=>{if(!ok)throw Error('Invalid OpenAPI operation evidence');};
  const same=(a,b,fields)=>fields.every(k=>a[k]===b[k]);
  const equal=(a,b)=>Array.isArray(a)&&Array.isArray(b)&&a.length===b.length&&a.every((v,i)=>v===b[i]);
  const unique=(a,labels)=>Array.isArray(a)&&a.length&&new Set(a).size===a.length&&
    a.every(k=>typeof k==='string'&&Object.hasOwn(labels,k));
  const categories={budget:'预算',budget_state:'预算状态',bid:'出价',state:'启停',placement:'广告位',negative:'否定',other:'其他'};
  const objects={campaign:'活动',ad_group:'广告组',product_ad:'推广商品',keyword:'关键词',
    product_target:'商品定向',auto_target:'自动投放',negative_keyword:'否定关键词',negative_target:'否定投放'};
  const actions={DAYPART_BUDGET:'分时预算',DAYPART_BID:'分时调价',BUDGET_CHANGE:'预算调整',BID_CHANGE:'出价调整',
    STATE_TOGGLE:'状态调整',NEGATIVE_ADD:'新增否定',NEGATIVE_REMOVE:'移除否定',PLACEMENT_ADJUST:'广告位调整',
    STRATEGY_CHANGE:'策略调整',OTHER:'其他操作'};
  const sources=['分时策略','网页操作','历史记录','其他来源'];
  const object=x=>x.object_type==='group'?'ad_group':x.object_type==='target'?'product_target':x.object_type;
  const campaignNegative=x=>x.object_type==='negative_keyword'&&x.campaign_negative===true;
  const owner=x=>x.object_type==='campaign'||campaignNegative(x);
  const numeric=s=>s===null||typeof s==='string'&&/^\d{1,16}(?:\.\d{1,12})?$/.test(s);
  const dayAt=(date,i)=>new Date(Date.parse(date)+86400000*i).toISOString().slice(0,10);
  const fieldKinds={'状态':'state','竞价':'bid','默认竞价':'bid','出价':'bid','预算':'budget','每日预算':'budget',
    '搜索结果顶部（首页）':'placement','搜索结果的其余位置':'placement','商品页面':'placement','亚马逊企业购':'placement',
    'SPV视频':'placement','名称':'other','匹配类型':'other','竞价策略':'other',MSKU:'other',
    '预算内标记':'budget_state','广告组合 ID':'other','开始日期':'other'};
  const negativeFilters={negative_phrase:'否定词组',negative_exact:'否定精准'};
  const filters={...categories,budget:'预算变化',budget_state:'预算状态变化',bid:'出价变化',placement:'广告位变化',
    ...negativeFilters,same:'前后值相同',unknown:'前后值待核',create:'创建',remove:'归档 / 移除'};
  const amountAction={bid:['BID_CHANGE','DAYPART_BID'],budget:['BUDGET_CHANGE','DAYPART_BUDGET']};
  const actionKind={DAYPART_BID:'bid',BID_CHANGE:'bid',DAYPART_BUDGET:'budget',BUDGET_CHANGE:'budget',
    PLACEMENT_ADJUST:'placement',STATE_TOGGLE:'state'};
  const changeActions={bid:amountAction.bid,budget:amountAction.budget,placement:['PLACEMENT_ADJUST'],
    state:['STATE_TOGGLE'],budget_state:['OTHER']};
  const normalize=x=>x.replace(/^0+(?=\d)/,'').replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'');
  // Numeric equality is exact, even for values outside Number's precision.
  // This describes two recorded values only. The API does not prove success.
  function comparison(field){
    let {before:a,after:b}=field;
    if(a==null||b==null)return null;
    const kind=field.kind||fieldKinds[field.label];
    if(['budget','bid','placement'].includes(kind)){
      if(kind==='placement'){
        if(a.endsWith('%')!==b.endsWith('%'))return null;
        a=a.replace(/%$/,'');b=b.replace(/%$/,'');
      }
      if(!numeric(a)||!numeric(b))return null;
      return normalize(a)!==normalize(b);
    }
    if(kind==='state'){
      a=a.toUpperCase();b=b.toUpperCase();
      if(![a,b].every(v=>['ENABLED','PAUSED','ARCHIVED','DELETED'].includes(v)))return null;
    }
    return a!==b;
  }
  function classify({event:e,amount,detail}){
    const fields=detail?.fields||[],kinds=new Set();
    if(object(e).startsWith('negative_'))kinds.add('negative');
    if(e.source_change==='create')kinds.add('create');
    else if(['archive','delete'].includes(e.source_change))kinds.add('remove');
    else if(e.source_change==='update'){
      const values=amount?[amount,...fields]:fields;
      for(const f of values){
        if(comparison(f)!==true)continue;
        const k=f.kind||fieldKinds[f.label];
        if((f===amount||detail.categories.includes(k))&&
          (!changeActions[k]||e.action_types.some(x=>changeActions[k].includes(x))))kinds.add(k);
      }
      if(e.action_types.includes('NEGATIVE_REMOVE'))kinds.add('remove');
      if(!values.length||detail?.omitted_fields||values.some(f=>comparison(f)===null))kinds.add('unknown');
      else if(values.every(f=>comparison(f)===false))kinds.add('same');
    }else kinds.add('unknown');
    return [...kinds];
  }
  const bases={daily:'单日回执',range:'区间回执',mixed:'单日与区间回执'};

  function ledger(data){
    const n=data.native_operations, ops=n.operations;
    check(n.source==='lingxing-openapi'&&n.stage==='preview'&&n.ad_type==='SP'&&n.independent_snapshot===true&&
      n.historical_metrics===false&&n.after_release===false&&n.timezone===pt&&typeof n.campaign_access==='boolean'&&
      id(n.campaign_id)&&id(n.group_id)&&clock(n.published_at)&&clock(n.observed_at)&&
      same(n,data,['store_id','release_id','stage','timezone','published_at','start_date','end_date',
        'ad_type','campaign_id','group_id','campaign_access'])&&day(n.start_date)&&day(n.end_date));
    const span=(Date.parse(n.end_date)-Date.parse(n.start_date))/86400000+1;
    check(span>=1&&span<=365&&Array.isArray(n.days)&&n.days.length>0&&equal(n.days,ops.days)&&
      n.first_day===n.days[0]&&n.last_day===n.days.at(-1)&&n.first_day>=n.start_date&&n.last_day<=n.end_date&&
      equal(n.intraday_days,ops.intraday_days)&&ops.observed_at===n.observed_at&&
      [n,ops].every(p=>Array.isArray(p.receipts)&&p.receipts.length===n.days.length&&
        natural(p.total)&&Array.isArray(p.items)&&p.items.length<=p.total&&p.truncated===(p.items.length<p.total)));
    const dates=new Map();
    const typed=[n,ops].some(p=>p.receipts.some(r=>Object.hasOwn(r,'basis')||Object.hasOwn(r,'empty')));
    let latest=-Infinity;
    for(const [i,date] of n.days.entries()){
      const r=n.receipts[i];
      check(day(date)&&(!i||n.days[i-1]<date)&&r.day===date&&clock(r.received_at)&&
        same(r,ops.receipts[i],['day','received_at','intraday'])&&r.received_at.slice(0,10)>=date&&
        r.intraday===(r.received_at.slice(0,10)===date)&&r.intraday===(date===n.published_at.slice(0,10)));
      if(typed)check(typeof r.basis==='string'&&Object.hasOwn(bases,r.basis)&&typeof r.empty==='boolean'&&
        (!r.empty||r.basis==='daily')&&same(r,ops.receipts[i],['basis','empty']));
      latest=Math.max(latest,Date.parse(r.received_at));
      dates.set(date,{...r,rows:0,timed:0});
    }
    check(equal(n.intraday_days,n.receipts.filter(r=>r.intraday).map(r=>r.day))&&
      latest===Date.parse(n.observed_at)&&latest<=Date.parse(n.published_at));
    // One original can appear in both projections. The two parts must agree
    // on the event, its place in the receipt and the exact advertising scope.
    const seen=new Map();
    function verify(x){
      const r=dates.get(x.day);
      check(r&&!r.empty&&hash(x.event_id)&&x.campaign_id===n.campaign_id&&x.ad_type==='SP'&&
        Object.hasOwn(objects,object(x))&&id(x.object_id)&&
        (!Object.hasOwn(x,'campaign_negative')||campaignNegative(x))&&
        (owner(x)?n.campaign_access&&x.group_id===null&&(campaignNegative(x)?
          x.object_id!==n.campaign_id&&x.group_name===null&&x.action_types?.every(t=>['NEGATIVE_ADD','NEGATIVE_REMOVE','STATE_TOGGLE','OTHER'].includes(t)):
          x.object_id===n.campaign_id):
          x.group_id===n.group_id&&(object(x)!=='ad_group'||x.object_id===n.group_id))&&
        [x.target_label,x.group_name,x.campaign_name,x.match_type].every(text)&&
        clock(x.received_at)&&clock(x.occurred_at)&&x.local_time===display(x.occurred_at)&&x.local_time.slice(0,10)===x.day&&
        Date.parse(x.occurred_at)<=Date.parse(x.received_at)&&Date.parse(x.received_at)<=Date.parse(r.received_at)&&
        natural(x.page)&&x.page>0&&natural(x.row)&&x.row>0&&x.success===null&&x.time_ambiguous===false&&
        sources.includes(x.source)&&[null,'update','create','archive','delete'].includes(x.source_change)&&
        unique(x.action_types,actions)&&
        (x.log_note==null||x.action_types.length===1&&x.action_types[0]==='OTHER'&&
          (x.log_note==='unchanged'&&x.source_change==='update'||
           x.log_note==='sp_history_no_action'&&owner(x)&&x.source_change===null))&&
        (owner(x)||!x.action_types.some(a=>['BUDGET_CHANGE','DAYPART_BUDGET','PLACEMENT_ADJUST'].includes(a)))&&
        (x.source==='分时策略'||!x.action_types.some(a=>a==='DAYPART_BID'||a==='DAYPART_BUDGET')));
    }
    for(const x of n.items){
      verify(x);
      check(!seen.has(x.event_id)&&(x.kind==='bid'||x.kind==='budget'&&owner(x))&&x.changed===null&&
        x.action_types.includes(amountAction[x.kind][x.source==='分时策略'?1:0])&&
        ['before','after'].every(k=>numeric(x[k])&&(x[k+'_basis']===null||
          x.kind==='bid'&&x[k]===null&&x[k+'_basis']==='group_default')));
      seen.set(x.event_id,{event:x,amount:x});
    }
    for(const x of ops.items){
      verify(x);
      const linked=seen.get(x.event_id);
      check(!linked?.detail&&x.shared_event===!!linked&&unique(x.categories,categories)&&natural(x.omitted_fields)&&
        Array.isArray(x.fields)&&x.fields.length<=64&&x.fields.every(f=>f&&typeof f.label==='string'&&Object.hasOwn(fieldKinds,f.label)&&
          text(f.before)&&text(f.after)&&f.changed===null&&
          (!['预算内标记','广告组合 ID','开始日期'].includes(f.label)||
            x.object_type==='campaign'&&[f.before,f.after].every(v=>v===null||
              (f.label==='预算内标记'?['true','false'].includes(v):f.label==='广告组合 ID'?id(v):/^\d{8}$/.test(v)))))&&
        (!x.categories.includes('budget_state')||x.object_type==='campaign'&&x.fields.some(f=>f.label==='预算内标记'))&&
        (owner(x)||!x.categories.some(c=>['budget','placement'].includes(c))&&
          !x.fields.some(f=>['budget','placement'].includes(fieldKinds[f.label]))));
      if(linked){
        const v=linked.event;
        check(object(x)===object(v)&&same(v,x,['day','ad_type','campaign_id','group_id','object_id','occurred_at',
          'local_time','received_at','page','row','source','source_change','target_label','match_type','group_name',
          'campaign_name'])&&equal(v.action_types,x.action_types)&&
          (comparison(v)!==true||x.categories.includes(v.kind)));
        linked.detail=x;
      }else seen.set(x.event_id,{event:x,detail:x});
    }
    const truncated=n.truncated||ops.truncated;
    check(natural(n.unique_events)&&n.unique_events>=Math.max(n.total,ops.total)&&
      n.unique_events<=n.total+ops.total&&seen.size===Math.min(n.unique_events,5000)&&
      truncated===(n.unique_events>seen.size)&&
      n.status===(truncated||n.days.length<span?'partial':seen.size?'ready':'no_record'));
    const rows=[...seen.values()];
    for(const row of rows){
      const e=row.event;
      row.kinds=classify(row);
      const r=dates.get(e.day);r.rows++;
      if(e.source==='分时策略')r.timed++;
    }
    rows.sort((a,b)=>Date.parse(b.event.occurred_at)-Date.parse(a.event.occurred_at)||
      b.event.event_id.localeCompare(a.event.event_id));
    return {n,dates,span,rows,truncated};
  }

  const el=(tag,cls,...children)=>{
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    for(const child of children.flat())if(child!=null&&child!==false)node.append(child);
    return node;
  };
  const key=(k,node)=>{node.setAttribute('data-native-op',k);return node;};
  const div=(cls,...kids)=>el('div',cls,...kids);
  const title=(...kids)=>el('strong','',...kids);
  const sub=(...kids)=>div('lsh-sub',...kids);
  const line=(...kids)=>div('lsh-line',...kids);
  const chip=(s,tone='')=>el('span','ry-tag '+tone,s);
  const space=()=>div('lsh-space');
  function button(k,label,run){
    const x=key(k,el('button','ry-btn link',label));
    x.type='button';x.onclick=run;return x;
  }
  function select(k,name,choices){
    const control=key(k,el('select',''));
    control.setAttribute('aria-label',name);
    for(const [value,label] of choices){
      const opt=el('option','',label);
      opt.value=value;control.append(opt);
    }
    control.value='';return control;
  }
  function price(e,k,original=false){
    if(e[k+'_basis']==='group_default')return '组默认竞价';
    if(e[k]===null)return null;
    if(original)return '$'+e[k];
    const [whole,decimal='']=e[k].split('.');
    return '$'+whole.replace(/^0+(?=\d)/,'')+'.'+decimal.replace(/0+$/,'').padEnd(2,'0');
  }
  const delta=(before,after)=>line(sub(before??'前值未返回'),el('span','exe-arrow','→'),title(after??'后值未返回'));
  const actionNames={create:'创建',archive:'归档',delete:'移除',update:'调整'};
  function budgetPairs(rows){
    const groups=new Map(),peers=new Map();
    for(const {event:e,detail,amount:a} of rows){
      if(!a||a.kind!=='budget'||detail||e.object_type!=='campaign'||e.source_change!=='update'||
        e.action_types.length!==1||!a.before||!a.after||!['分时策略','历史记录'].includes(e.source))continue;
      const before=normalize(a.before),after=normalize(a.after);
      if(before===after)continue;
      const key=JSON.stringify([e.campaign_id,e.object_id,e.local_time,e.occurred_at.slice(-6),before,after]);
      if(!groups.has(key))groups.set(key,[]);
      groups.get(key).push(e);
    }
    for(const group of groups.values()){
      if(group.length!==2||group[0].source===group[1].source)continue;
      peers.set(group[0].event_id,group[1]);peers.set(group[1].event_id,group[0]);
    }
    return peers;
  }
  function fieldValue(f,k){
    const v=f[k];
    if(v==null)return null;
    if(f.label==='预算内标记')return v==='true'?'是（true）':'否（false）';
    if(f.label==='开始日期')return v.slice(0,4)+'-'+v.slice(4,6)+'-'+v.slice(6);
    return v;
  }
  // The extrema are observations from the authorized rows on screen.
  // No addition, forward filling, or reconstruction of missing hours.
  function observedBudget(rows,partial,selectBudget){
    const budgets=rows.map(r=>r.amount).filter(a=>a?.kind==='budget'&&a.object_type==='campaign');
    if(!budgets.length)return null;
    let low=null,high=null;
    const scaled=x=>{const [w,d='']=x.split('.');return BigInt(w+d.padEnd(12,'0'));};
    for(const e of budgets){
      for(const side of ['before','after']){
        if(e[side]===null)continue;
        const unit=scaled(e[side]);
        const item={unit,label:price(e,side)};
        if(!low||low.unit>unit)low=item;
        if(!high||high.unit<unit)high=item;
      }
    }
    if(!low)return null;
    const missing=budgets.some(e=>e.before===null||e.after===null);
    const range=low.unit===high.unit?low.label:low.label+' – '+high.label;
    const note=partial||missing?'仅含已取得的数值':'含日志前后值';
    return key('budget-range',div('exe-budget-range',line(
      title('活动预算 · 日志所见'),title(range),
      sub(note,' · 按当前筛选，不累计'),
      space(),rows.some(r=>r.kinds.includes('budget'))&&button('budget-only',selectBudget.label,selectBudget.toggle))));
  }
  function record({event:e,detail:d,amount:a,kinds},filter,peer){
    const objectName=objects[object(e)],target=e.target_label||d?.target_label||
      (owner(e)?e.campaign_name:object(e)==='ad_group'?e.group_name:null)||objectName+(e.object_id?' '+e.object_id:'');
    const match=e.match_type||d?.match_type;
    const fields=d?.fields||[];
    const choices=Object.hasOwn(categories,filter)?fields.filter(f=>fieldKinds[f.label]===filter):fields;
    const prefer=v=>comparison(v)===(filter==='unknown'?null:true);
    const f=choices.find(prefer)||choices[0]||fields[0];
    const showAmount=a&&(filter===a.kind||!f||!Object.hasOwn(categories,filter)&&(prefer(a)||!prefer(f)));
    const primary=showAmount?
      delta(price(a,'before'),price(a,'after')):
      f?div('',sub(f.label),delta(fieldValue(f,'before'),fieldValue(f,'after'))):sub('无可对照的前后值');
    const labels=e.log_note==='sp_history_no_action'?['变更内容未提供']:
      kinds.includes('same')?['前后值相同']:e.action_types
        .filter(k=>!actionKind[k]||kinds.includes(actionKind[k]))
        .filter(k=>k!=='OTHER'||!kinds.includes('unknown')||kinds.includes('other')||kinds.includes('budget_state'))
        .map(k=>k==='OTHER'?(e.source_change!=='update'?actionNames[e.source_change]||actions[k]:
          kinds.includes('budget_state')?'预算状态':f?.label==='广告组合 ID'?'广告组合':'调整'):actions[k]);
    if(kinds.includes('unknown')&&e.log_note!=='sp_history_no_action')labels.push('前后值待核');
    if(!labels.length)labels.push('变动待核');
    const head=el('summary','exe-line',
      div('exe-when',title(e.local_time.slice(11)),sub(e.day)),
      div('exe-action',line(...labels.map(s=>chip(s,kinds.includes('negative')?'warn':'blue'))),sub(e.source,peer?' · 同秒同额':'')),
      div('exe-target',title(target),sub([campaignNegative(e)?'活动级 · 否定关键词':owner(e)?'所属活动':'组内 · '+objectName,match].filter(Boolean).join(' · '))),
      div('exe-target',primary),
      chip('结果未知'),el('span','exe-toggle','明细'));
    const body=div('exe-details',
      line(title(labels.join('、')),match&&chip(match),sub('美西 ',e.local_time,' ',e.occurred_at.slice(-6))),
      peer&&sub('另一来源「',peer.source,'」同秒记录了相同预算变化，见第 ',peer.page,' 页第 ',peer.row,' 行。两条原始日志保留，实际执行次数待核。'),
      kinds.includes('budget_state')&&sub('IN_BUDGET 是领星返回的预算内标记。此字段只表示状态，不参与预算金额统计。'),
      sub('活动 ID ',e.campaign_id,e.group_id&&'　广告组 ID '+e.group_id,e.object_id&&'　对象 ID '+e.object_id),
      a&&line(title(categories[a.kind]+'原值（USD）'),delta(price(a,'before',true),price(a,'after',true))),
      (a?.kind==='bid'||fields.some(f=>fieldKinds[f.label]==='bid'))&&
        sub('日志记录的是竞价。实际 CPC 按同期广告花费和点击次数核对。'),
      ...fields.filter(f=>!a||!['预算','每日预算','竞价','出价','默认竞价'].includes(f.label)||
        f.before!==a.before||f.after!==a.after).map(f=>line(title(f.label),delta(fieldValue(f,'before'),fieldValue(f,'after')))),
      d?.omitted_fields>0&&sub('另有 ',count(d.omitted_fields),' 个字段未展开。'),
      !match&&object(e)==='negative_keyword'&&sub('否定匹配方式待核'),
      owner(e)&&sub('活动级操作，未分摊到广告组或子体。'),
      sub('OpenAPI · 美西接收 ',display(e.received_at),' · 第 ',e.page,' 页第 ',e.row,' 行'),
      sub('操作记录标识 ',e.event_id));
    const node=key('event',el('details','exe-row'+(a?.kind==='bid'?' exe-bid':''),head,body));
    node.setAttribute('data-event-id',e.event_id);
    return node;
  }

  // A field drill-down may consult only the currently rendered, validated
  // ledger. Never infer access from the presence of a selector in the DOM.
  const selections=new WeakMap();
  const fieldSelection=data=>selections.get(data)?.()||null;
  function withheld(data){
    if(!Object.hasOwn(data,'native_withheld_days'))return new Set();
    const dates=data.native_withheld_days;
    check(data.campaign_access===true&&data.ad_type==='SP'&&data.timezone===pt&&data.stage==='preview'&&
      id(data.campaign_id)&&id(data.group_id)&&day(data.start_date)&&day(data.end_date)&&
      Array.isArray(dates)&&dates.length>0&&dates.every((d,i)=>day(d)&&
        d>=data.start_date&&d<=data.end_date&&(!i||d>dates[i-1])&&
        !data.native_operations?.days?.includes(d)&&
        ['-07:00','-08:00'].every(offset=>clock(d+'T01:30:00'+offset))));
    return new Set(dates);
  }
  const wallNote=held=>key('withheld',div('lsh-note lsh-warning',
    [...held].join('、')+' 美西时钟回拨。本活动部分日志未标明时区偏移，无法确定操作先后，暂不展示当日 OpenAPI 时间轴。'));
  // Never transfer an outcome to a native event by comparing names or
  // timestamps. Count the separately verified, daily MCP receipts only.
  function independentResults(data){
    if(data.source!=='lingxing-mcp'||data.independent_snapshot!==true||data.status!=='ready'||
        !data.campaign_access||data.start_date!==data.end_date||data.truncated!==false||
        !Array.isArray(data.items)||data.total!==data.items.length||!clock(data.observed_at))return null;
    const ids=new Set();
    const rows=data.items.filter(x=>x?.kind==='budget'&&x.source==='分时策略');
    if(!rows.length)return null;
    for(const r of rows){
      if(r.day!==data.start_date||r.campaign_id!==data.campaign_id||r.object_id!==r.campaign_id||
          r.group_id!==null||r.object_type!=='campaign'||r.ad_type!=='SP'||
          !r.event_id||ids.has(r.event_id)||r.time_ambiguous!==false||
          !clock(r.received_at)||Date.parse(r.received_at)>Date.parse(data.observed_at)||
          ![null,true,false].includes(r.success)||![null,true,false].includes(r.changed))return null;
      ids.add(r.event_id);
    }
    const n=fn=>rows.filter(fn).length;
    const ok=n(x=>x.success===true),failed=n(x=>x.success===false);
    const changed=n(x=>x.success===true&&x.changed===true);
    const same=n(x=>x.success===true&&x.changed===false);
    return key('mcp-budget-results',line(title('分时预算独立回执 '+count(rows.length)+' 条'),
      ok>0&&chip('成功 '+count(ok),'ok'),failed>0&&chip('失败 '+count(failed),'warn'),
      ok+failed<rows.length&&chip('结果待核 '+count(rows.length-ok-failed),'warn'),
      ok>0&&sub('成功回执中，金额变动 '+count(changed)+' 条，未变 '+count(same)+' 条',
        ok>changed+same?'，金额待核 '+count(ok-changed-same)+' 条':''),
      data.after_release===true&&chip('版本后采集','warn')));
  }
  function history({n,dates,span,rows,truncated},mcp,active,data,held,onScope){
    const root=key('panel',div('lsh-section exe-group-log'));
    const days=Array.from({length:span},(_,i)=>dayAt(n.end_date,-i));
    const missing=span-dates.size-held.size,live=n.intraday_days.length;
    const rangeDays=n.receipts.filter(r=>r.basis==='range'||r.basis==='mixed').length;
    function receiptState(r){
      if(!r)return '缺完整回执';
      if(!r.basis)return r.intraday?'盘中':'已核回执';
      const basis=r.empty?'单日原件为空':bases[r.basis];
      return [r.intraday&&'盘中',basis,!r.empty&&!r.rows&&(truncated?'未载入当日明细':'当日无匹配')]
        .filter(Boolean).join(' · ');
    }
    const when=select('day','美西操作日',[['','全部日期'],...days.map(d=>[d,d+(held.has(d)?' · 时区待核':!dates.has(d)?' · 缺回执':
      dates.get(d).intraday?' · 盘中':'')])]);
    const kind=select('kind','操作类型',[['','全部操作'],...Object.entries(filters)
      .filter(([k])=>n.campaign_access||!['budget','budget_state','placement'].includes(k))]);
    const source=select('source','操作来源',[['','全部来源'],...sources.map(s=>[s,s])]);
    const level=select('level','操作层级',[['','组内与所属活动'],['group','仅组内'],['campaign','仅所属活动']]);
    const query=key('search',el('input',''));
    query.type='search';query.value='';query.placeholder='对象、否定词或 ID';query.setAttribute('aria-label',query.placeholder);
    const list=key('results',div('lsh-records'));
    const coverage=key('coverage',el('details','exe-coverage',el('summary','',line(
      title('OpenAPI 操作日志'),chip('已核回执 '+dates.size+' / '+span+' 天',missing||live||held.size?'warn':'ok'),
      !!live&&chip('盘中 '+live+' 天','warn'),!!missing&&chip('缺完整回执 '+missing+' 天','warn'),
      !!held.size&&chip('时区待核 '+held.size+' 天','warn'),
      !!rangeDays&&chip('含区间回执 '+rangeDays+' 天','blue'),
      !n.campaign_access&&chip('仅组内'),space(),sub('逐日来源')))));
    const heads=['美西日','OpenAPI','美西接收','已载入操作','其中分时',''];
    const daily=days.map(d=>{
      const r=dates.get(d);
      const pick=button('pick-day','查看当日',()=>{
        if(!active())return;
        when.value=d;coverage.open=false;draw();
        when.focus?.({preventScroll:true});
      });
      const values=[d,held.has(d)?'美西回拨 · 时区待核':receiptState(r),r?display(r.received_at):'—',
        r&&(!truncated||r.rows)?count(r.rows):'—',r&&(!truncated||r.timed)?count(r.timed):'—',span>1&&r&&pick];
      return key('date-row',el('tr','',values.map(x=>el('td','',x))));
    });
    coverage.append(div('exe-calendar',el('table','',el('thead','',el('tr','',heads.map(h=>el('th','',h)))),
      el('tbody','',daily))),sub('按美西业务日列出当前范围的回执。盘中数据会更新，缺少回执不能判断当天是否有操作。'),
      !!rangeDays&&sub('区间回执覆盖多个日期。每条记录只计入实际操作日，当日无匹配不能说明整份原件为空。'));
    const reset=button('reset','重置',()=>{
      if(!active())return;
      for(const ctrl of [when,kind,source,level,query])ctrl.value='';
      draw();
    });
    const pairs=truncated?new Map():budgetPairs(rows);
    function draw(page=1){
      if(!active())return;
      if(onScope)onScope(n.campaign_access&&level.value!=='group');
      const q=query.value.trim().toLowerCase();
      const found=rows.filter(({event:e,detail:d,kinds})=>
        (!when.value||e.day===when.value)&&(!source.value||e.source===source.value)&&
        (!level.value||owner(e)===(level.value==='campaign'))&&(!kind.value||kinds.includes(kind.value)||
          Object.hasOwn(negativeFilters,kind.value)&&object(e)==='negative_keyword'&&e.match_type===negativeFilters[kind.value])&&
        (!q||[e.object_id,e.group_id,e.campaign_id].includes(q)||
          [e.target_label,e.group_name,e.campaign_name,e.match_type,
           ...(d?.fields.flatMap(f=>[f.before,f.after])||[])].some(s=>s?.toLowerCase().includes(q))));
      const absent=when.value&&!dates.has(when.value);
      const ambiguous=held.has(when.value);
      const receipt=dates.get(when.value||(span===1?n.start_date:''));
      const dayNote=receipt?.basis&&!receipt.rows?receiptState(receipt):null;
      const total=found.length,pages=Math.ceil(total/25);
      const prev=button('prev','上一页',()=>draw(page-1)),next=button('next','下一页',()=>draw(page+1));
      prev.disabled=page<=1;next.disabled=page>=pages;
      const unchanged=found.filter(r=>r.kinds.includes('same')).length;
      const visible=new Set(found.map(r=>r.event.event_id));
      const peerOf=r=>{const p=pairs.get(r.event.event_id);return p&&visible.has(p.event_id)?p:null;};
      const paired=found.filter(peerOf).length/2;
      const budget=n.campaign_access&&!absent&&level.value!=='group'&&(!kind.value||kind.value==='budget')?
        observedBudget(found,truncated||(!when.value&&(missing>0||held.size>0)),{
          label:kind.value==='budget'?'全部操作':'仅看预算变化',
          toggle:()=>{if(active()){kind.value=kind.value==='budget'?'':'budget';draw();}}
        }):null;
      const summary=key('summary',line(title(ambiguous?'时区待核':absent?'缺完整回执':'已载入 '+count(total)+' 条操作'),
        !absent&&chip('其中分时 '+count(found.filter(r=>r.event.source==='分时策略').length)+' 条','blue'),
        !absent&&unchanged>0&&chip('前后值相同 '+count(unchanged)+' 条'),
        !absent&&paired>0&&chip('同秒同额 '+count(paired)+' 对','warn'),
        when.value&&chip(when.value+' 美西'),space(),
        ...(pages>1?[prev,key('page',sub(page+' / '+pages)),next]:[])));
      const header=['美西操作时间','类型与来源','操作对象','前值 → 后值','执行结果','依据'];
      const content=total?div('exe-list',div('exe-line exe-heading',header.map(v=>el('span','',v))),
        ...found.slice((page-1)*25,page*25).map(row=>record(row,kind.value,peerOf(row)))):key('empty',div('lsh-note',
        ambiguous?'当天的活动日志无法可靠排序，可展开独立的 MCP 补充记录。':
        absent?'当天缺少完整 OpenAPI 回执，可展开 MCP 补充记录。':
          dayNote?dayNote+'。不能据此判断未发生操作。':
          truncated?'已载入的操作没有匹配项，请缩短日期查看其余记录。':
          '已载入的 OpenAPI 日志中没有匹配项，不能据此判断未发生操作。'));
      list.replaceChildren(...(budget?[budget]:[]),summary,content);
    }
    for(const ctrl of [when,level,kind,source])ctrl.onchange=()=>draw();
    query.oninput=()=>draw();
    const results=independentResults(data);
    const extra=key('mcp',el('details','exe-timing',
      el('summary','exe-timing-head',line(title('MCP 补充记录'),sub('分时与其他操作独立筛选，两处记录可能重叠，次数不相加。')),results),mcp));
    root.append(coverage,...(held.size?[wallNote(held)]:[]),
      sub('按原始日志计数，一条日志的多个字段只计一次。',pairs.size?'同秒同额的预算日志来自两个来源，执行次数待核。':'',
        results?'OpenAPI 未提供逐条执行结果。分时预算的独立回执见下方。':'OpenAPI 未提供逐条执行结果。'),
      ...(truncated?[key('truncated',div('lsh-note lsh-warning','仅载入 '+count(rows.length)+' / '+count(n.unique_events)+
        ' 条操作，逐日统计和筛选只含已载入记录。请缩短日期查看。'))]:[]),
      line(span>1&&when,n.campaign_access&&level,kind,source,query,reset),list,extra);
    draw();
    const access=n.campaign_access;
    selections.set(data,()=>active()&&root.isConnected&&{
      native:true,campaign:access,level:access?level.value:'group',day:when.value,
      negative:kind.value==='negative'||Object.hasOwn(negativeFilters,kind.value),
      filtered:!!(kind.value||source.value||query.value.trim())
    });
    return root;
  }

  function render(data,mcpPanel,active=()=>true,onScope=null){
    selections.delete(data);
    try{
      check(!data.native_operations_error);
      const held=withheld(data);
      if(!Object.hasOwn(data,'native_operations')){
        // A day-only notice is not a complete OpenAPI receipt. Preserve
        // independent MCP visibility without widening field selection.
        const access=data.campaign_access===true;
        selections.set(data,()=>active()&&mcpPanel.isConnected&&{native:false,campaign:access});
        return held.size?div('lsh-section',wallNote(held),mcpPanel):mcpPanel;
      }
      return history(ledger(data),mcpPanel,active,data,held,onScope);
    }catch{
      return div('lsh-section',key('error',div('lsh-note lsh-warning',
        'OpenAPI 操作日志暂时无法核实。下方仅展示独立的 MCP 面板。')),mcpPanel);
    }
  }
  window.PilotNativeOperations=Object.freeze({render,fieldSelection});
})();
