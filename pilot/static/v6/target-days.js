/* A configuration snapshot identifies an object, never its historical bid or spend. */
(()=>{
  'use strict';
  const create=(tag,cls,...children)=>{
    const el=document.createElement(tag);
    if(cls)el.className=cls;
    el.append(...children.flat().filter(x=>x!==null&&x!==undefined&&x!==false));
    return el;
  };
  const div=(cls,...xs)=>create('div',cls,...xs),strong=x=>create('strong','',x);
  const line=(...xs)=>div('vfs-line',...xs),small=(...xs)=>div('vfs-sub',...xs);
  const chip=(label,strong=false)=>create('span','vfs-chip'+(strong?' vfs-ok':''),label);
  const spacer=()=>div('vp-spacer');
  const mark=(key,node)=>{node.dataset.td=key;return node;};
  function button(label,action,key){
    const n=mark(key,create('button','vp-soft',label));
    n.type='button';n.onclick=action;return n;
  }
  const statuses={ready:'有明细',intraday:'盘中',no_match:'未匹配',empty:'空回执',unlinked:'归属未核实',
    missing:'未采集',unverified:'待核实'};
  const types={keyword:'关键词',target:'商品定位'};
  const matches={phrase:'词组匹配',exact:'精准匹配',broad:'广泛匹配',manual:'手动投放',auto:'自动投放'};
  const keys=['store_id','stage','release_id','published_at','start_date','end_date','timezone','currency',
              'ad_type','parent_asin','child_asin','campaign_id','ad_group_id','category'];
  const check=ok=>{if(!ok)throw Error('target_evidence_mismatch');};
  const stamp=t=>typeof t==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-0[78]:00$/.test(t)&&
    Number.isFinite(Date.parse(t))&&pacific.format(Date.parse(t)).replace(' ','T')===t.slice(0,19);
  const pacific=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',
    day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const hash=x=>typeof x==='string'&&/^[0-9a-f]{64}$/.test(x);
  const uint=n=>Number.isSafeInteger(n)&&n>=0;
  const number=new Intl.NumberFormat('en-US');
  const scalar=10n**18n;
  function value(x){
    check(typeof x==='string'&&/^\d{1,38}(?:\.\d{1,18})?$/.test(x));
    const [whole,fraction='']=x.split('.');
    return BigInt(whole+fraction.padEnd(18,'0'));
  }
  const show=(x,prefix='',suffix='')=>{
    if(x===null)return '—';
    const [whole,fraction='']=x.split('.');
    return prefix+number.format(BigInt(whole))+'.'+fraction.replace(/0+$/,'').padEnd(2,'0')+suffix;
  };
  function cents(x,top,bottom,percent=1n){
    if(!bottom)return check(x===null);
    const n=(top*percent*200n+bottom)/(2n*bottom);
    check(value(x)===n*(scalar/100n));
  }
  const counts=['impressions','clicks','orders','units'];
  function measures(m){
    check(m&&counts.every(k=>uint(m[k])));
    const cost=value(m.cost),sales=value(m.sales);
    cents(m.cpc,cost,BigInt(m.clicks)*scalar);
    cents(m.acos,cost,sales,100n);cents(m.roas,sales,cost);
    return [...counts.map(k=>BigInt(m[k])),cost,sales];
  }
  function verify(d,s,t){
    const n=1+(Date.parse(s.end_date)-Date.parse(s.start_date))/86400000;
    check(d&&keys.every(k=>d[k]===s[k])&&s.stage==='preview'&&s.ad_type==='SP'&&s.group_access===true&&
      s.source==='lingxing-openapi'&&d.source===s.source&&s.currency==='USD'&&s.timezone==='America/Los_Angeles'&&
      s.items.some(x=>x===t)&&d.kind===t.kind&&d.target_id===t.target_id&&d.endpoint_id===(t.kind==='keyword'?7:8)&&
      d.attribution==='provider_default'&&d.basis==='target_on_linked_days'&&d.settings_evidence_id===s.evidence_id&&
      d.settings_page===s.page&&d.settings_page_size===s.page_size&&hash(d.evidence_id)&&
      n>=1&&n<=365&&Array.isArray(d.days)&&d.days.length===n&&d.expected_days===n);
    const totals=[0n,0n,0n,0n,0n,0n];
    let linked=0,observed=0,intraday=0;
    d.days.forEach((r,i)=>{
      const day=new Date(Date.parse(d.start_date)+86400000*i).toISOString().slice(0,10);
      check(r?.day===day&&Object.hasOwn(statuses,r.status)&&typeof r.intraday==='boolean');
      if(r.status!=='unlinked')linked++;
      if(['unlinked','missing','unverified'].includes(r.status))check(!r.intraday&&r.received_at===null);
      else check(stamp(r.received_at)&&Date.parse(r.received_at)<=Date.parse(d.published_at)&&
        r.received_at.slice(0,10)>=day&&r.intraday===(r.received_at.slice(0,10)===day)&&
        r.intraday===(day===d.published_at.slice(0,10)));
      if(r.status==='ready'||r.status==='intraday'){
        check((r.status==='intraday')===r.intraday);
        measures(r.metrics).forEach((v,k)=>{totals[k]+=v;});
        observed++;if(r.intraday)intraday++;
      }else check(r.metrics===null);
    });
    check(linked&&linked===d.linked_days&&observed===d.observed_days&&intraday===d.intraday_days&&
      d.status===(!observed?'unavailable':intraday||observed<n?'partial':'ready'));
    if(observed)check(measures(d.summary).every((v,i)=>v===totals[i]));
    else check(d.summary===null);
  }
  function binding(settings,args,options,active){
    const child=div('vtd-observation');
    const box=mark('templates',create('details','vfs-proof vtd-binding',
      create('summary','','查看分时模板绑定记录'),child));
    let pending=false,done=false;
    async function run(){
      if(!active()||!box.isConnected||pending||done||!box.open)return;
      pending=true;
      child.replaceChildren(small('正在核对本期模板记录…'));
      try{
        const reply=await options.request({...args,evidence_id:settings.evidence_id,include_timing:1});
        if(!active()||!box.isConnected)return;
        const b=reply.timing_binding;
        check(keys.every(k=>settings[k]===reply[k])&&reply.campaign_access&&
          reply.evidence_id===settings.evidence_id&&reply.rule_definition===null);
        if(b===null){
          child.replaceChildren(small('所选日期没有可核实的活动模板绑定记录，无法判断是否启用分时策略。'));
          done=true;return;
        }
        check(b&&b.source==='lingxing-mcp'&&b.basis==='observed_binding'&&hash(b.evidence_id)&&
          b.rule_definition===null&&stamp(b.received_at)&&b.day===b.received_at.slice(0,10)&&
          b.day>=settings.start_date&&b.day<=settings.end_date&&
          Date.parse(b.received_at)<=Date.parse(settings.published_at)&&Array.isArray(b.templates));
        const snapshot=b.phase==='snapshot';
        check(snapshot?b.status==='partial':!Object.hasOwn(b,'phase')&&!Object.hasOwn(b,'status'));
        const rows=b.templates.map(r=>{
          check(['name','timezone','start_date','end_date'].every(k=>r[k]===null||typeof r[k]==='string')&&
            ['template_type','status'].every(k=>r[k]===null||uint(r[k])));
          if(r.base_budget!==null)value(r.base_budget);
          return div('vtd-spec',line(strong(r.name||'未提供模板名称'),spacer(),
            small('模板基准预算'),strong(show(r.base_budget,'$'))),
            line('生效区间',r.start_date||'未返回',' 至 ',r.end_date||'未返回'),
            small('时区 ',r.timezone||'未返回','　状态码 ',r.status??'—','　类型码 ',r.template_type??'—'),
            window.PilotExecution?.templateEvidence?.(r));
        });
        const at=b.received_at.slice(0,19).replace('T',' ');
        child.replaceChildren(snapshot?line(chip('补充快照'),small('领星 MCP · 美西观测 ',at)):
          small('领星 MCP · 区间内最近一次关联 · 美西观测 ',at),
          small('只显示当时的模板绑定情况，不能证明策略已执行。实际调整请查看操作日志。'),
          ...rows,...(!rows.length?[small('该次观测未返回关联模板。')]:[]),
          small('未取得分时段明细、调幅及回调规则，不能由模板名称推算。'));
        done=true;
      }catch{
        if(active()&&box.isConnected)child.replaceChildren(line('模板回执暂未核实。',button('重试',run,'retry-timing')));
      }finally{pending=false;}
    }
    box.ontoggle=run;
    return box;
  }
  function download(d,list){
    const lines=[['美西业务日','子 ASIN','父 ASIN','广告活动 ID','广告组 ID','投放类型','投放 ID','日报状态','盘中',
      '曝光','点击','花费 USD','实际 CPC USD','订单','件数','归因销售额 USD','ACOS %','ROAS','美西接收时刻',
      '归因口径','版本','设置依据','日报依据']];
    for(const r of list){
      const m=r.metrics;
      lines.push([r.day,d.child_asin,d.parent_asin,"'"+d.campaign_id,"'"+d.ad_group_id,types[d.kind],"'"+d.target_id,
        statuses[r.status],r.intraday?'是':'否',m?.impressions,m?.clicks,m?.cost,m?.cpc,m?.orders,m?.units,
        m?.sales,m?.acos,m?.roas,r.received_at,'已核关联日的整组投放对象 · 领星默认归因',d.release_id,
        "'"+d.settings_evidence_id,"'"+d.evidence_id]);
    }
    const content=lines.map(row=>row.map(v=>'"'+String(v??'').replaceAll('"','""')+'"').join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff',content],{type:'text/csv;charset=utf-8'}));
    const a=create('a','');a.href=url;a.download=['投放逐日',d.target_id,d.start_date,d.end_date].join('-')+'.csv';
    document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),15000);
  }
  function render(root,d,current){
    const m=d.summary,rows=[...d.days].reverse();
    const fields=div('vtd-stats');
    if(m)for(const [k,v] of [['花费',show(m.cost,'$')],['点击',number.format(m.clicks)],['实际 CPC',show(m.cpc,'$')],
      ['归因销售额',show(m.sales,'$')],['ACOS',show(m.acos,'','%')],['ROAS',show(m.roas)]])
      fields.append(div('',small(k),strong(v)));
    const status=d.status==='ready'?'区间合计':m?'有值日小计':'暂无投放明细';
    const select=mark('filter',create('select',''));
    select.setAttribute('aria-label','逐日记录状态');
    const filters=[['all','全部日期',()=>true],['seen','有投放明细',r=>!!r.metrics],['unknown','缺来源或归属',r=>r.received_at===null],
      ['empty','空回执或未匹配',r=>r.received_at!==null&&!r.metrics],['live','盘中',r=>r.intraday]];
    for(const [key,label] of filters)select.add(new Option(label,key));
    const table=create('table',''),body=mark('rows',create('tbody',''));
    table.setAttribute('aria-label','投放逐日表现');
    table.append(create('thead','',create('tr','',['美西日 / 状态','曝光 / 点击','花费 / CPC','订单 / 件数','归因销售额','ACOS / ROAS']
      .map(s=>create('th','',s)))),body);
    const list=div('vfs-list vtd-list',table),info=small(),page=small();
    let filtered=[],index=0;
    const prev=button('上一页',()=>draw(index-1),'prev'),next=button('下一页',()=>draw(index+1),'next');
    const save=button('导出明细',()=>{if(current()&&filtered.length)download(d,filtered);},'export');
    const money=x=>show(x,'$');
    const cell=(...xs)=>create('td','',...xs);
    function draw(to){
      filtered=rows.filter(filters.find(x=>x[0]===select.value)[2]);
      const pages=Math.ceil(filtered.length/25);
      index=Math.min(Math.max(0,to),Math.max(pages-1,0));
      prev.hidden=next.hidden=page.hidden=pages<2;prev.disabled=!index;next.disabled=index+1>=pages;
      save.disabled=!filtered.length;page.textContent=(index+1)+' / '+pages;info.textContent=filtered.length+' 天';
      body.replaceChildren(...filtered.slice(index*25,index*25+25).map(r=>{
        const x=r.metrics;
        const state=statuses[r.status]+(r.intraday&&r.status!=='intraday'?' · 盘中':'');
        const date=cell(strong(r.day),small(state));
        if(r.received_at)date.title='美西接收 '+r.received_at.slice(0,19).replace('T',' ');
        return create('tr','',date,...(x?[cell(number.format(x.impressions),small(number.format(x.clicks))),
          cell(strong(money(x.cost)),small(money(x.cpc))),cell(x.orders+' / '+x.units),cell(money(x.sales)),
          cell(show(x.acos,'','%'),small(show(x.roas)))]:Array.from({length:5},()=>cell('—'))));
      }));
      if(!filtered.length){const v=cell('没有符合筛选条件的日期。');v.colSpan=6;body.append(create('tr','',v));}
      list.scrollTop=0;
    }
    select.onchange=()=>draw(0);
    root.replaceChildren(line(strong(status),chip(d.observed_days+' / '+d.expected_days+' 天有明细',d.status==='ready'),
      small('关联 ',d.linked_days,' 天',d.intraday_days?' · 含盘中 '+d.intraday_days+' 天':'')),...(m?[fields]:[]),
      line(select,info,spacer(),prev,page,next,save),list,
      small('按已核实商品关联日展示同组投放对象的表现，不分摊至单品。空回执、未匹配和未核实日期不计为零。'),
      create('details','vfs-proof',create('summary','','查看取数依据'),small('OpenAPI #',d.endpoint_id,
        ' · 领星默认归因 · 美西日期 · USD。实际 CPC 按花费除以点击计算。状态筛选只影响明细与导出。'),
        small('日报依据 ',d.evidence_id)));
    draw(0);
  }
  function open(panel,trigger,s,t,options,live){
    if(panel.hidden||!live()||!s.group_access)return;
    const owner=panel.parentElement,scroll=panel.closest('.vp-body'),position=scroll?.scrollTop;
    const list=panel.querySelector('.vfs-list'),offset=list?.scrollTop;
    const root=mark('drill',div('vfs vtd')),slot=div('vtd-main');
    let serial=0;
    const current=()=>live()&&root.isConnected&&owner.contains(root);
    function close(){
      if(!current())return;
      serial++;root.remove();panel.hidden=false;
      if(scroll)scroll.scrollTop=position;if(list)list.scrollTop=offset;
      trigger.focus({preventScroll:true});
    }
    const back=button('← 返回投放设置',close,'back');
    const match=Object.hasOwn(matches,t.match_type)?matches[t.match_type]:t.match_type||'未返回';
    root.append(line(back,spacer(),chip(types[t.kind]),chip(match),small(s.start_date,' 至 ',s.end_date,' · 美西')),
      div('vtd-identity',strong(t.text||'投放对象 '+t.target_id),small('ID ',t.target_id,' · 组 ',s.ad_group_id),
        small('设置快照 ',t.observed_at.slice(0,19).replace('T',' '),' · 单独出价 ',t.bid==null?'未返回':show(t.bid,'$'))),slot);
    panel.hidden=true;owner.append(root);if(scroll)scroll.scrollTop=0;back.focus({preventScroll:true});
    async function load(){
      if(!current())return;
      const n=++serial;
      slot.replaceChildren(small('正在核对逐日记录…'));
      try{
        const reply=await options.targetDays({kind:t.kind,target_id:t.target_id,settings_page:s.page,
          settings_page_size:s.page_size,settings_evidence_id:s.evidence_id});
        if(!current()||serial!==n)return;
        verify(reply,s,t);render(slot,reply,current);
      }catch{
        if(current()&&serial===n)slot.replaceChildren(line('该对象的逐日数据暂未核实，请重试或返回设置刷新。',
          button('重试',load,'retry')));
      }
    }
    load();
  }
  window.PilotTargetDays=Object.freeze({open,binding});
})();
