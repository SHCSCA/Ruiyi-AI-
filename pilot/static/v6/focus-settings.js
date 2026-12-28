/* Read-only SP settings. The selected period establishes the product link.
   The independently dated snapshot must never be applied to historical days. */
(() => {
  'use strict';
  const size=25,zone='America/Los_Angeles';
  const titles={48:'活动设置',49:'广告组设置',50:'推广商品归属',51:'关键词',52:'投放目标'};
  const receipts={captured:'已核实',empty:'空回执',no_match:'未匹配',missing:'缺回执',
    unverified:'待核实',outdated:'快照已过期',restricted:'未开放'};
  const reasons={ownership_unverified:'商品归属尚未核实，仅展示已开放范围。',
    snapshot_missing:'本版缺少投放设置快照。',snapshot_unverified:'本版快照尚未核实。',
    partial_settings:'部分设置暂不可用。'};
  const placement={placementTop:'搜索结果首页顶部',placementRestOfSearch:'其余搜索位置',
    placementProductPage:'商品页面',siteAmazonBusiness:'企业购',
    PLACEMENT_TOP:'搜索结果首页顶部',PLACEMENT_REST_OF_SEARCH:'其余搜索位置',
    PLACEMENT_PRODUCT_PAGE:'商品页面',SITE_AMAZON_BUSINESS:'企业购'};
  const strategy={manual:'固定竞价',legacyForSales:'动态竞价 · 只降低',autoForSales:'动态竞价 · 提高和降低',
    MANUAL:'固定竞价',LEGACY_FOR_SALES:'动态竞价 · 只降低',AUTO_FOR_SALES:'动态竞价 · 提高和降低'};
  const status={enabled:'已启用',paused:'已暂停',archived:'已归档',disabled:'已停用',active:'已启用'};
  const serving={CAMPAIGN_STATUS_ENABLED:'活动已启用',CAMPAIGN_PAUSED:'活动已暂停',
    AD_GROUP_PAUSED:'广告组已暂停',AD_GROUP_STATUS_ENABLED:'广告组已启用',
    TARGETING_CLAUSE_ARCHIVED:'投放已归档',TARGETING_CLAUSE_PAUSED:'投放已暂停',
    TARGETING_CLAUSE_STATUS_LIVE:'可投放',CAMPAIGN_ARCHIVED:'活动已归档',ENDED:'已结束',
    CAMPAIGN_OUT_OF_BUDGET:'预算已用尽',ELIGIBLE:'符合投放条件'};
  const match={broad:'广泛匹配',phrase:'词组匹配',exact:'精准匹配',manual:'手动投放',auto:'自动投放'};
  const el=(tag,cls,...parts)=>{
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    node.append(...parts.flat().filter(x=>x!=null&&x!==false));
    return node;
  };
  const div=(cls,...parts)=>el('div',cls,...parts);
  const small=(...parts)=>div('vfs-sub',...parts);
  const bold=(...parts)=>el('strong','',...parts);
  const line=(...parts)=>div('vfs-line',...parts);
  const spacer=()=>div('vp-spacer');
  const chip=(label,ok)=>el('span','vfs-chip'+(ok?' vfs-ok':''),label);
  const label=(map,x)=>x&&Object.hasOwn(map,x)?map[x]:x||'未返回';
  const lower=(map,x)=>x&&Object.hasOwn(map,x.toLowerCase())?map[x.toLowerCase()]:x||'未返回';
  const check=ok=>{if(!ok)throw Error('settings_scope_changed');};
  const id=x=>typeof x==='string'&&/^[1-9]\d{0,30}$/.test(x);
  const word=x=>x===null||typeof x==='string';
  const number=x=>typeof x==='string'&&/^\d{1,24}(?:\.\d{1,18})?$/.test(x);
  const date=x=>typeof x==='string'&&/^\d{4}-\d\d-\d\d$/.test(x)&&Number.isFinite(Date.parse(x))&&
    new Date(x).toISOString().slice(0,10)===x;
  const pacific=new Intl.DateTimeFormat('sv-SE',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const stamp=x=>typeof x==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?-0[78]:00$/.test(x)&&
    Number.isFinite(Date.parse(x))&&pacific.format(Date.parse(x)).replace(' ','T')===x.slice(0,19);
  const time=x=>x.slice(0,19).replace('T',' ');
  const missing=()=>el('span','vfs-unknown','未返回');
  // Format exact USD strings, including any sub-cent precision supplied by the source.
  function money(x){
    if(x===null)return missing();
    check(number(x));
    const [whole,part='']=x.split('.');
    return '$'+whole.replace(/\B(?=(\d{3})+(?!\d))/g,',')+'.'+part.padEnd(2,'0');
  }
  function percent(x){
    if(x===null)return missing();
    check(number(x));
    return (/[1-9]/.test(x)?'+':'')+x+'%';
  }
  function scopeOf({pin,scope}){
    const keys=['parent_asin','child_asin','ad_type','campaign_id','ad_group_id','profile_id'];
    const out={category:scope.category||'ALL'};
    for(const key of keys)if(scope[key]!=null)out[key]=scope[key];
    const focus=window.RuiyiFocus;
    check(focus?.enabled&&focus.release_kind==='focus'&&pin.stage==='preview'&&pin.store_id&&
      Number.isSafeInteger(pin.release_id)&&date(pin.start_date)&&date(pin.end_date)&&pin.start_date<=pin.end_date&&
      out.ad_type==='SP'&&id(out.campaign_id)&&(!('profile_id' in out)||id(out.profile_id))&&
      (!('ad_group_id' in out)||id(out.ad_group_id))&&(out.parent_asin||out.child_asin)&&
      (!('parent_asin' in out)||focus.parents?.includes(out.parent_asin))&&
      (!('child_asin' in out)||focus.children?.includes(out.child_asin)));
    return out;
  }
  function validate(d,pin,q,previous){
    const group=!!q.ad_group_id,ids=group?[48,49,50,51,52]:[48,50];
    check(d&&['store_id','stage','release_id','start_date','end_date'].every(k=>d[k]===pin[k])&&
      ['ad_type','category','campaign_id','ad_group_id','child_asin','parent_asin'].every(k=>d[k]===(q[k]??null))&&
      (!q.profile_id||d.profile_id==null||d.profile_id===q.profile_id)&&d.timezone===zone&&d.currency==='USD'&&
      d.basis==='snapshot'&&d.source==='lingxing-openapi'&&d.rule_definition===null&&stamp(d.published_at)&&
      (!pin.published_at||pin.published_at===d.published_at)&&['ready','partial','unavailable'].includes(d.status)&&
      (d.reason===null||Object.hasOwn(reasons,d.reason))&&typeof d.group_access==='boolean'&&
      typeof d.campaign_access==='boolean'&&(!d.group_access||group)&&
      typeof d.evidence_id==='string'&&/^[a-f0-9]{64}$/.test(d.evidence_id)&&
      (!previous||d.evidence_id===q.evidence_id&&['published_at','total','snapshot_date','campaign_access','group_access']
        .every(k=>d[k]===previous[k])));
    const day=d.snapshot_date;
    check(day===null?d.outside_period===null:date(day)&&d.outside_period===(day<pin.start_date||day>pin.end_date));
    check(Array.isArray(d.coverage)&&d.coverage.length===ids.length);
    const byId={};
    d.coverage.forEach((r,i)=>{
      check(r.endpoint_id===ids[i]&&Object.hasOwn(receipts,r.state)&&
        (r.observed_at===null||stamp(r.observed_at))&&(r.state!=='restricted'||r.observed_at===null));
      byId[r.endpoint_id]=r;
    });
    check((day!==null)===(d.campaign_access||d.group_access)&&(day!==null)===(d.status!=='unavailable')&&
      (day!==null)===(byId[50].state==='captured')&&(d.campaign_access||byId[48].state==='restricted')&&
      (d.group_access||!group||[49,51,52].every(k=>byId[k].state==='restricted')));
    for(const r of d.coverage){
      if(r.state==='captured'||r.observed_at!==null)check(stamp(r.observed_at)&&
        r.observed_at.slice(0,10)===day&&Date.parse(r.observed_at)<=Date.parse(d.published_at));
    }
    const visible=(o,k)=>byId[k]?.state==='captured'&&stamp(o.observed_at)&&
      o.observed_at.slice(0,10)===day&&Date.parse(o.observed_at)<=Date.parse(byId[k].observed_at)&&
      word(o.state)&&word(o.serving_status);
    const c=d.campaign,g=d.group;
    check((c!==null)===(byId[48].state==='captured')&&(g!==null)===(byId[49]?.state==='captured'));
    if(c!==null){
      check(d.campaign_access&&visible(c,48)&&word(c.strategy)&&word(c.targeting_type)&&
        (c.premium_bid_adjustment==null||number(c.premium_bid_adjustment))&&Array.isArray(c.placement_adjustments));
      for(const row of c.placement_adjustments)check(typeof row.placement==='string'&&row.placement.length);
    }
    if(g!==null)check(group&&d.group_access&&visible(g,49));
    const offset=(q.page-1)*size;
    check(d.page===q.page&&d.page_size===size&&Number.isSafeInteger(d.total)&&d.total>=0&&
      (d.total===0?offset===0:offset<d.total&&d.group_access&&day&&d.status!=='unavailable')&&
      Array.isArray(d.items)&&d.items.length===Math.min(size,d.total-offset)&&d.has_more===(offset+size<d.total));
    const seen=new Set();
    for(const t of d.items){
      const key=t.kind+'/'+t.target_id;
      check(['keyword','target'].includes(t.kind)&&id(t.target_id)&&!seen.has(key)&&
        visible(t,t.kind==='keyword'?51:52)&&word(t.text)&&word(t.match_type)&&word(t.resolved_text??null));
      seen.add(key);
    }
    return byId;
  }
  function button(text,disabled,handler){
    const b=el('button','vp-soft',text);
    b.type='button';b.disabled=disabled;b.onclick=handler;return b;
  }
  function unavailable(name,record,allowed){
    const why=allowed?receipts[record.state]:'未开放';
    return line(bold(name),chip(why),small(allowed?'此快照缺少可核实的设置。':'未核实该层级的全部关联商品均在试点范围内。'));
  }
  function state(o){
    const configured=chip(lower(status,o.state),['enabled','active'].includes(o.state?.toLowerCase()));
    const same=o.state?.toLowerCase()==='enabled'&&['CAMPAIGN_STATUS_ENABLED','AD_GROUP_STATUS_ENABLED'].includes(o.serving_status)||
      o.state?.toLowerCase()==='paused'&&['CAMPAIGN_PAUSED','AD_GROUP_PAUSED','TARGETING_CLAUSE_PAUSED'].includes(o.serving_status);
    const servingText=small(o.serving_status?label(serving,o.serving_status):'投放状态未返回');
    (same?configured:servingText).title='投放状态原文 · '+(o.serving_status||'未返回');
    return line(configured,!same&&servingText);
  }
  function field(name,value){return div('vfs-field',small(name),bold(value));}
  function section(name,o,...parts){
    return el('section','vfs-block',line(bold(name),state(o),spacer(),small('采集于 ',time(o.observed_at))),...parts);
  }
  // Optional, already-authorized campaign snapshot fields. Keep the raw
  // over-budget clock separate from the verified Pacific receipt timestamp.
  function campaignFacts(data,source='openapi'){
    if(data==null)return null;
    const feedback=()=>small('活动补充字段待核实。');
    if(typeof data!=='object'||Array.isArray(data))return feedback();
    const facts=div('ry-campaign-facts');
    facts.setAttribute('data-campaign-facts',source);
    const row=(...parts)=>div('ry-cf-row',...parts);
    const hint=value=>el('span','ry-cf-label',value);
    const cell=(title,value)=>div('ry-cf-value',hint(title),bold(value));
    const dates=[data.start_date,data.end_date].map(v=>date(v)?v:null);
    const t=data.last_over_budget_at;
    const wall=typeof t==='string'&&date(t.slice(0,10))&&
      /^\d{4}-\d\d-\d\d (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(t);
    if(dates.some(Boolean)||wall){
      facts.append(row(dates[0]&&cell('活动开始',dates[0]),dates[1]&&cell('活动结束',dates[1]),
        wall&&cell('最近超预算（原文，未标时区）',t)));
    }
    const bids=data.audience_adjustments;
    if(Array.isArray(bids)&&bids.length&&bids.length<=64&&bids.every(b=>
      b&&b.type==='AUDIENCE_SEGMENT'&&number(b.percentage)&&Array.isArray(b.segments)&&
      b.segments.length>0&&b.segments.length<=64&&b.segments.every(v=>v==='BEHAVIOR_DYNAMIC'))){
      facts.append(row(hint('受众竞价'),bids.map(b=>{
        const value=el('span','ry-cf-adjust',bold(percent(b.percentage)),el('span','','BEHAVIOR_DYNAMIC'));
        value.title='领星受众分段类型 · BEHAVIOR_DYNAMIC。调幅单独列示，不与广告位调幅相加。';
        return value;
      })));
    }else{
      const label=bids==null?'未返回或无法核实':Array.isArray(bids)&&!bids.length?'本次返回空列表':'待核实';
      facts.append(row(hint('受众竞价'),label));
    }
    if(source==='mcp'){
      const used=data.snapshot_spend,left=data.remaining_budget,over=data.over_budget;
      const balance=typeof left==='string'&&number(left.startsWith('-')?left.slice(1):left);
      const known=typeof data.strategy==='string'&&Object.hasOwn(strategy,data.strategy);
      if(known||number(used)||balance||typeof over==='boolean'){
        const info=row(known&&cell('竞价策略',strategy[data.strategy]),number(used)&&cell('快照已花费',money(used)),
          balance&&cell('快照剩余预算',left.startsWith('-')?'−'+money(left.slice(1)):money(left)),
          typeof over==='boolean'&&el('span',over?'ry-cf-over':'ry-cf-ok',over?'已超预算':'未超预算'));
        info.title='该次观测的原始返回值。跨小时不可累加。';
        facts.append(info);
      }
    }
    return facts;
  }
  function campaign(d,byId){
    const c=d.campaign;
    if(!c)return unavailable('广告活动',byId[48],d.campaign_access);
    return section('广告活动',c,div('vfs-fields',
      field('日预算',money(c.daily_budget)),field('竞价策略',label(strategy,c.strategy)),
      field('投放方式',lower(match,c.targeting_type))),
      div('vfs-adjust',small('广告位调幅'),c.placement_adjustments.length?
        c.placement_adjustments.map(r=>div('',label(placement,r.placement),' ',bold(percent(r.percentage)))):
        small('未返回广告位设置')),campaignFacts(c.campaign_facts));
  }
  function targets(d,byId,go,drill){
    const title=line(bold('关键词与投放目标'),...[51,52].map(k=>chip(titles[k]+' · '+
      receipts[byId[k].state],byId[k].state==='captured')));
    if(!d.total)return div('vfs-block',title,small('暂无可展示的投放记录。空回执或未匹配均不能证明该组没有投放。'));
    title.append(spacer(),small('可见 ',d.total,' 条'));
    if(d.total>size)title.append(button('上一页',d.page===1,()=>go(d.page-1)),
      el('span','',d.page+' / '+Math.ceil(d.total/size)),button('下一页',!d.has_more,()=>go(d.page+1)));
    const head=el('thead','',el('tr','',['类型','关键词或投放表达式','匹配方式','配置状态 / 投放状态','单独出价','采集时间（美西）']
      .map(name=>el('th','',name))));
    const rows=d.items.map(t=>el('tr','',
      el('td','',t.kind==='keyword'?'关键词':'投放目标'),
      el('td','',el('span','vfs-text',t.text||'未返回'),t.resolved_text&&t.resolved_text!==t.text&&small('解析结果 ',t.resolved_text),
        line(small('ID ',t.target_id),drill&&drill(t))),
      el('td','',lower(match,t.match_type)),el('td','',state(t)),
      el('td','',bold(money(t.bid))),el('td','',time(t.observed_at))));
    const table=el('table','',head,el('tbody','',rows));
    table.setAttribute('aria-label','组内关键词与投放目标');
    return div('vfs-block',title,small('单独出价未返回时保留空缺，不以组默认出价补齐。'),div('vfs-list',table));
  }
  function render(d,byId,go,drill,binding){
    const details=el('details','vfs-proof',el('summary','','查看采集依据'),
      d.coverage.map(r=>line(titles[r.endpoint_id],small(receipts[r.state]),
        r.observed_at&&small(time(r.observed_at)))));
    if(d.campaign?.premium_bid_adjustment!=null)details.append(line('竞价调整原值（单位待核）',d.campaign.premium_bid_adjustment));
    const selected=d.start_date===d.end_date?d.start_date:d.start_date+' 至 '+d.end_date;
    const title=line(bold('投放快照'),chip('只读'),small('领星 OpenAPI · 美西时间 · USD'),spacer(),
      d.snapshot_date&&bold(d.snapshot_date),d.outside_period&&chip('快照在所选区间外'));
    const context=d.status==='unavailable'?null:small(d.ad_group_id?'按整项活动和广告组展示':'按整项活动展示',
      '采集时点的设置，无法推算历史生效预算、单品实际出价或分时规则。');
    const content=[div('vfs-context',title,d.outside_period&&small('所选日期 ',selected),context,
      d.reason&&div('vfs-note',reasons[d.reason]))];
    if(d.status!=='unavailable')content.push(campaign(d,byId));
    if(d.campaign_access&&binding)content.push(binding);
    if(d.ad_group_id&&d.status!=='unavailable'){
      content.push(d.group?section('广告组',d.group,line(small('默认出价'),bold(money(d.group.default_bid)))):
        unavailable('广告组',byId[49],d.group_access));
      if(d.group_access)content.push(targets(d,byId,go,drill));
    }
    return [...content,details];
  }
  function mount(root,options){
    const panel=div('vfs');
    root.replaceChildren(panel);
    const {pin,scope}=options;
    const binding=()=>JSON.stringify([pin.store_id,pin.stage,pin.release_id,pin.start_date,pin.end_date,pin.published_at,scope]);
    const key=binding();
    const active=()=>panel.isConnected&&options.current()&&key===binding();
    let serial=0;
    async function load(page,previous){
      if(!active())return;
      const token=++serial,live=()=>token===serial&&active();
      panel.setAttribute('aria-busy','true');
      try{
        const args={...scopeOf(options),page,page_size:size,...(previous?{evidence_id:previous.evidence_id}:{})};
        if(!previous)panel.replaceChildren(small('正在读取投放快照…'));
        const data=await options.request({...args});
        if(!live())return;
        scopeOf(options);
        const byId=validate(data,pin,args,previous);
        const feature=window.PilotTargetDays;
        const drill=feature&&options.targetDays&&data.group_access?t=>{
          const b=button('逐日表现',false,()=>{
            if(live()&&b.isConnected&&!panel.hidden)feature.open(panel,b,data,t,options,live);
          });
          b.classList.add('vfs-daily');
          b.setAttribute('data-target-days',t.target_id);
          b.setAttribute('aria-label','查看'+(t.kind==='keyword'?'关键词':'投放目标')+' '+t.target_id+' 逐日表现');
          return b;
        }:null;
        const binding=feature&&options.targetDays&&data.campaign_access?
          feature.binding(data,args,options,live):null;
        panel.replaceChildren(...render(data,byId,n=>{if(live())return load(n,data);},drill,binding));
      }catch(error){
        if(!live())return;
        const denied=error?.name==='FocusDenied';
        const alert=line(denied?'此商品与投放范围的关联尚未核实，设置未开放。':'暂未取得与当前商品、日期和版本一致的投放快照。',
          !denied&&button('重新读取',false,()=>{if(live())return load(1);}));
        alert.setAttribute('role','alert');
        panel.replaceChildren(alert);
      }finally{
        if(live())panel.removeAttribute('aria-busy');
      }
    }
    return load(1);
  }
  window.PilotFocusSettings=Object.freeze({mount,campaignFacts});
})();
