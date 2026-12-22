/* One pinned observation, filtered locally. No live provider or ad mutations. */
(() => {
  'use strict';
  const zone='America/Los_Angeles';
  const pt=new Intl.DateTimeFormat('sv-SE',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const instant=t=>typeof t==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-0[78]:00$/.test(t)&&
    Number.isFinite(Date.parse(t))&&pt.format(Date.parse(t))===t.slice(0,19).replace('T',' ');
  const wall=t=>typeof t==='string'&&/^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(t)&&
    ['-07:00','-08:00'].some(s=>instant(t.replace(' ','T')+s));
  const check=ok=>{if(!ok)throw Error('invalid_timing_roster');};
  const amount=x=>typeof x==='string'&&/^\d{1,16}(?:\.\d{1,12})?$/.test(x);
  function money(x){
    if(x===null)return '—';
    const [whole,fraction='']=x.split('.');
    return '$'+whole.replace(/\B(?=(\d{3})+(?!\d))/g,',')+'.'+fraction.replace(/0+$/,'').padEnd(2,'0');
  }
  const name=v=>v===null||typeof v==='string'&&v.trim()!==''&&v.length<=500;
  const list=xs=>Array.isArray(xs)&&xs.length>0&&xs.length===new Set(xs).size;
  const same=(a,b)=>a&&b&&['store_id','stage','release_id','published_at'].every(k=>a[k]===b[k]);
  const live=()=>window.PilotV5?.releaseContext?.();
  const selected=v=>v&&v!=='ALL'?v:null;
  const matches=(p,c)=>selected(p.child_asin)?c.children.includes(p.child_asin):
    !!selected(p.parent_asin)&&c.parents.includes(p.parent_asin);
  function membership(pin){
    const m=window.RuiyiFocus,child=selected(pin.child_asin),parent=selected(pin.parent_asin);
    check(pin.store_id==='GOTONOVO-US'&&pin.stage==='preview'&&Number.isSafeInteger(pin.release_id)&&
      pin.release_id>1e9&&pin.release_id<2e9&&instant(pin.published_at)&&pin.day===pin.published_at.slice(0,10));
    check(m?.release_kind==='focus'&&m.enabled===true&&list(m.parents)&&list(m.children)&&
      m.parents.length===4&&m.children.length===28&&m.pairs);
    const owner=new Map();
    for(const p of m.parents){
      check(typeof p==='string'&&/^[A-Z0-9]{10}$/.test(p)&&list(m.pairs[p]));
      for(const c of m.pairs[p]){
        check(typeof c==='string'&&/^[A-Z0-9]{10}$/.test(c)&&m.children.includes(c)&&!owner.has(c));
        owner.set(c,p);
      }
    }
    check(owner.size===m.children.length&&(!child||owner.has(child))&&(!parent||m.parents.includes(parent))&&
      (!child||!parent||owner.get(child)===parent));
    return owner;
  }
  const calendarDay=value=>typeof value==='string'&&wall(value+' 12:00:00');
  function verify(data,pin,requested){
    const owner=membership(pin);
    const when=data.observed_day??pin.day;
    const first=pin.operating_window?.start_date;
    check(calendarDay(when)&&when<=pin.day&&(!first||when>=first)&&
      (data.first_day===undefined||calendarDay(data.first_day)&&data.first_day<=when&&(!first||data.first_day===first)));
    if(requested!==undefined){
      check(data.requested_day===requested&&calendarDay(requested)&&requested<=pin.day&&
        (!data.first_day||data.first_day<=requested)&&(!first||requested>=first)&&
        (data.status==='ready'?data.observed_day===requested:data.observed_day==null));
    }else check(data.requested_day==null);
    if(data.membership_basis!==undefined)check(data.membership_basis==='daily_product_report'&&
      requested!==undefined&&requested<pin.day);
    check(same(data,pin)&&data.day===pin.day&&data.timezone===zone&&data.currency==='USD'&&
      data.basis==='observed_bindings'&&data.rule_definition===null&&Array.isArray(data.templates)&&
      (data.status==='ready'&&data.templates.length||data.status==='unavailable'&&!data.templates.length));
    const templates=new Set(),campaigns=new Set();
    for(const t of data.templates){
      check(typeof t.template_key==='string'&&/^[0-9a-f]{64}$/.test(t.template_key)&&!templates.has(t.template_key)&&
        name(t.name)&&t.template_type===2&&t.status===1&&t.is_valid===1&&t.timezone===zone&&
        wall(t.start_date)&&wall(t.end_date)&&t.start_date<=t.end_date&&Array.isArray(t.campaigns)&&t.campaigns.length);
      templates.add(t.template_key);
      for(const c of t.campaigns){
        check(typeof c.campaign_id==='string'&&/^[1-9]\d{0,30}$/.test(c.campaign_id)&&!campaigns.has(c.campaign_id)&&
          name(c.campaign_name)&&list(c.parents)&&list(c.children)&&
          c.children.every(id=>owner.has(id)&&c.parents.includes(owner.get(id)))&&
          c.parents.every(p=>c.children.some(id=>owner.get(id)===p))&&amount(c.base_budget)&&
          (c.daily_budget===null||amount(c.daily_budget))&&
          ['CAMPAIGN_OUT_OF_BUDGET','CAMPAIGN_STATUS_ENABLED',null].includes(c.serving_status)&&
          ['snapshot','hour','refresh'].includes(c.phase)&&instant(c.observed_at)&&c.observed_at.slice(0,10)===when&&
          Date.parse(c.observed_at)<=Date.parse(pin.published_at));
        const date=c.observed_at.slice(0,19).replace('T',' ');
        check(t.start_date<=date&&date<=t.end_date);
        campaigns.add(c.campaign_id);
      }
    }
  }

  const el=(tag,cls,...parts)=>{
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    node.append(...parts.flat().filter(v=>v!==null&&v!==undefined&&v!==false));
    return node;
  };
  const div=(cls,...parts)=>el('div',cls,...parts);
  const sub=(...parts)=>el('span','tr-sub',...parts);
  const button=(cls,label,click)=>{
    const node=el('button',cls,label);node.type='button';node.onclick=click;return node;
  };
  function table(items,pin,select,campaignId){
    const cols=['广告活动','归属父体','当时日预算','模板基准','当时状态','美西观测',''];
    const body=el('tbody');
    for(const c of items){
      const current=matches(pin,c),target=c.campaign_id===campaignId;
      const spent=c.serving_status==='CAMPAIGN_OUT_OF_BUDGET';
      const state=c.serving_status===null?'—':el('span',spent?'tr-spent':'tr-enabled',spent?'预算用尽':'可投放');
      const view=button('tr-link','查看广告',()=>select(c));
      view.setAttribute('aria-label','查看广告活动 '+c.campaign_id);
      const heading=el('strong','tr-campaign',c.campaign_name||'活动 '+c.campaign_id);
      heading.title=heading.textContent;
      const at=el('time','',c.observed_at.slice(11,19));
      at.dateTime=c.observed_at;at.title=c.observed_at.replace('T',' ');
      const row=el('tr',current?'tr-current':'',
        el('td','',heading,sub(c.campaign_name&&c.campaign_id,current&&el('span','tr-mark',target?'当前活动':'当前商品'))),
        el('td','',c.parents.map(p=>div('',p))),
        el('td','tr-number',money(c.daily_budget)),el('td','tr-number',money(c.base_budget)),
        el('td','',state),el('td','',at,sub(c.phase==='snapshot'?'补充快照':c.phase==='hour'?'定时快照':'刷新快照')),
        el('td','',view));
      row.dataset.campaignId=c.campaign_id;
      if(target){
        row.classList.add('tr-target');
        row.setAttribute('aria-current','true');
      }
      body.append(row);
    }
    return el('table','',el('thead','',el('tr','',cols.map((s,i)=>
      el('th',[2,3].includes(i)?'tr-number':'',s)))),body);
  }

  // A template is a point-in-time selection, never attribution for older events.
  const originText={schedule:'分时调整',manual:'手动修改',other:'其他来源'};
  const logText={received:'未见预算调整',empty:'接口返回空表',restricted:'未核实当日商品关联',
    missing:'缺操作回执',ambiguous:'时间顺序待核',unverified:'回执待核实',needs_close:'待闭日回执'};
  const received=l=>l.status==='received'||l.status==='empty';
  const shiftDay=(d,n)=>new Date(Date.parse(d)+n*86400000).toISOString().slice(0,10);
  const md=d=>d.slice(5,10).replace('-','/');
  const normalized=n=>n.replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'').replace(/^0+(?=\d)/,'');
  function logTime(stamp,withDay=false){
    const zonePart=stamp.slice(-6);
    const repeated=instant(stamp.slice(0,19)+(zonePart==='-08:00'?'-07:00':'-08:00'));
    const label=(withDay?md(stamp)+' ':'')+stamp.slice(11,19)+(repeated?' '+zonePart:'');
    const time=el('time','',label);
    time.dateTime=stamp;time.title='美西 '+stamp.replace('T',' ');
    return time;
  }
  function verifyLogs(data,pin,q,ids,period){
    check(same(data,pin)&&data.currency==='USD'&&data.timezone===zone&&
      ['observed_day','template_key','start_date','end_date'].every(k=>data[k]===q[k])&&
      Array.isArray(data.items)&&data.items.length===ids.length);
    const validAt=s=>instant(s)&&Date.parse(s)<=Date.parse(pin.published_at);
    data.items.forEach((item,i)=>{
      check(item.campaign_id===ids[i]&&Array.isArray(item.days)&&item.days.length===period.length);
      item.days.forEach(({day,intraday,log:l},j)=>{
        check(day===period[j]&&intraday===(day===pin.day)&&l&&Object.hasOwn(logText,l.status)&&
          Array.isArray(l.events)&&(!l.events.length||l.status==='received')&&(!intraday||l.status!=='needs_close'));
        check(received(l)?validAt(l.received_at)&&(intraday?l.received_at.startsWith(day):l.received_at.slice(0,10)>day):
          l.received_at===null);
        let last=-Infinity;
        for(const e of l.events){
          const stamp=Date.parse(e.at);
          check(instant(e.at)&&e.at.slice(0,10)===day&&stamp>last&&stamp<=Date.parse(l.received_at)&&
            Object.hasOwn(originText,e.origin)&&amount(e.before)&&amount(e.after)&&
            e.changed===(normalized(e.before)!==normalized(e.after)));
          last=stamp;
        }
        const r=l.rejection||l.latest_failed_refresh;
        if(r){
          check((received(l)?!l.rejection&&Date.parse(r.at)>Date.parse(l.received_at):
            !l.latest_failed_refresh&&['missing','unverified','needs_close'].includes(l.status))&&
            r.code===102&&validAt(r.at)&&Number.isSafeInteger(r.page)&&r.page>0&&r.page<=1000000);
          const delta=(Date.parse(r.at.slice(0,10))-Date.parse(day))/86400000;
          check(intraday?delta===0:delta===1||delta===2);
        }
      });
    });
  }
  function logExport(pin,t,day,rows){
    const entry=[['版本','模板名称（观测时）','模板观测时间（美西）','活动编号','广告活动（观测时）',
      '父 ASIN（观测时）','子 ASIN（观测时）','观测时基准 USD','观测时日预算 USD','日志日期（美西）',
      '业务日状态','操作回执','日志接收时间（美西）','操作时间（美西）','来源','调整前 USD','调整后 USD',
      '是否改额','后续刷新被拒登记（美西）','缺失回执拒绝登记（美西）']];
    for(const [c,l] of rows){
      const status=l.status==='received'&&l.events.length?'已收到':logText[l.status];
      for(const e of l.events.length?l.events:[null]){
        entry.push(['F-'+(pin.release_id-1e9),t.name,c.observed_at,c.campaign_id,c.campaign_name,
          c.parents.join(' / '),c.children.join(' / '),c.base_budget,c.daily_budget,day,
          day===pin.day?'盘中':'历史',status,l.received_at,e?.at,e&&originText[e.origin],e?.before,e?.after,
          e?(e.changed?'是':'否'):null,l.latest_failed_refresh?.at,l.rejection?.at]);
      }
    }
    const cell=v=>{
      let s=String(v??'');
      if(/^[\s\u0000-\u001f]*[=+@\-\t\r]/.test(s)||/^\d{14,}$/.test(s))s="'"+s;
      return '"'+s.replaceAll('"','""')+'"';
    };
    const csv=entry.map(row=>row.map(cell).join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));
    const a=el('a','');a.href=url;a.download='分时预算操作-'+day+'-F'+(pin.release_id-1e9)+'.csv';
    document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  function logTable(rows,pin,select,campaignId,observed,day){
    const body=el('tbody');
    for(const [c,l] of rows){
      const title=el('strong','tr-campaign',c.campaign_name||c.campaign_id);
      title.title=title.textContent;
      const ops=div('tr-ops');
      for(const e of l.events){
        ops.append(div('tr-event',logTime(e.at),el('span','tr-kind tr-'+e.origin,originText[e.origin]),
          el('strong','',money(e.before)+' → '+money(e.after)),
          !e.changed&&el('span','tr-unchanged','金额未变')));
      }
      if(!l.events.length)ops.append(el('span',received(l)?'tr-sub':'tr-log-gap',logText[l.status]));
      if(l.received_at)ops.append(sub('日志接收 ',logTime(l.received_at,true)));
      const r=l.rejection||l.latest_failed_refresh;
      if(r)ops.append(div('tr-log-gap',l.latest_failed_refresh?'刷新被拒，保留上次回执 · ':'',
        '领星返回 102 · 登记 ',logTime(r.at,true)));
      const view=button('tr-link','查看广告',()=>select(c));
      view.setAttribute('aria-label','查看广告活动 '+c.campaign_id);
      const link=matches(pin,c);
      const tr=el('tr',link?'tr-current':'',
        el('td','',title,sub(c.campaign_name&&c.campaign_id,link&&el('span','tr-mark',
          campaignId===c.campaign_id?'当前活动':'当前商品')),sub(c.parents.join(' / '))),
        el('td','tr-number',el('strong','',money(c.base_budget)),sub(money(c.daily_budget)),sub(logTime(c.observed_at))),
        el('td','',ops),el('td','',view));
      tr.dataset.campaignId=c.campaign_id;
      if(c.campaign_id===campaignId){tr.classList.add('tr-target');tr.setAttribute('aria-current','true');}
      body.append(tr);
    }
    return el('table','tr-log-table',el('thead','',el('tr','',el('th','','广告活动 / 归属父体'),
      el('th','tr-number',md(observed)+' 观测',sub('基准 / 日预算')),
      el('th','',md(day)+' 预算操作 · 美西'+(day===pin.day?' · 盘中':'')),el('th','',''))),body);
  }
  function logSummary(rows){
    const stats={schedule:0,manual:0,other:0,same:0};
    let covered=0;
    for(const [,l] of rows){
      if(received(l))covered++;
      for(const e of l.events)stats[e.changed?e.origin:'same']++;
    }
    return div('tr-log-summary',el('span',covered<rows.length?'tr-log-gap':'',
      '已收回执 '+covered+' / '+rows.length+' 个活动'),
      !covered?'暂无可核实的操作记录':[
        el('span','','分时改额 '+stats.schedule+' 次'),el('span','','手动改额 '+stats.manual+' 次'),
        stats.other>0&&el('span','','其他改额 '+stats.other+' 次'),el('span','','金额未变 '+stats.same+' 次')]);
  }

  // Bounded, per-dialog memory. Changes to the observation, product, role or
  // version always discard the data. Never fetch logs on a roster-only visit.
  function logPanel(pin,data,select,campaignId,source){
    const {readLogs,signal,valid}=source;
    const observed=data.observed_day||pin.day,first=pin.start_date,last=pin.end_date;
    const cache=new Map();
    let week=last,chosen=week,inflight;
    const cancel=()=>{inflight?.abort();inflight=null;};
    signal.addEventListener('abort',cancel,{once:true});
    function show(host,t,items,page=0){
      cancel();
      const onScreen=()=>host.isConnected&&!signal.aborted&&valid();
      if(!onScreen())return;
      const pageSize=20,offset=page*pageSize;
      const visible=items.slice(offset,offset+pageSize);
      const ids=visible.map(c=>c.campaign_id).sort();
      const dates=Array.from({length:7},(_,i)=>shiftDay(week,-i)).filter(d=>d>=first);
      const bar=div('tr-log-bar',el('span','','日志日'));
      function move(n){
        const step=shiftDay(week,n);
        week=step>last?last:step;
        chosen=week;
        show(host,t,items,page);
      }
      if(shiftDay(last,-6)>first){
        const older=button('tr-link tr-log-older','‹',()=>move(-7));
        older.disabled=dates.at(-1)===first;older.setAttribute('aria-label','更早七天');
        bar.append(older);
      }
      const tabs=dates.map(d=>{
        const b=button('tr-log-day',md(d),()=>{
          if(!onScreen())return;
          chosen=d;
          paint();
        });
        b.dataset.day=d;b.title=d+' 美西'+(d===pin.day?' · 盘中':'');
        b.setAttribute('aria-label',b.title);
        return b;
      });
      bar.append(...tabs);
      if(shiftDay(last,-6)>first){
        const newer=button('tr-link tr-log-newer','›',()=>move(7));
        newer.disabled=week===last;newer.setAttribute('aria-label','较近七天');
        bar.append(newer);
      }
      const download=button('tr-link tr-log-export',items.length>pageSize?'导出本页当日':'导出当日');
      download.disabled=true;bar.append(download);
      const status=div('tr-log-stats'),scroll=div('tr-scroll');
      status.setAttribute('aria-live','polite');
      host.replaceChildren(bar,status,scroll);
      if(items.length>pageSize){
        const prev=button('tr-link','上一页',()=>show(host,t,items,page-1));
        const next=button('tr-link','下一页',()=>show(host,t,items,page+1));
        prev.disabled=!page;next.disabled=offset+pageSize>=items.length;
        host.append(div('tr-log-pages',prev,'本页 '+(offset+1)+'–'+(offset+visible.length)+' / '+items.length,next));
      }
      const key=t.template_key+'/'+week;
      let records=cache.get(key);
      const ready=()=>records&&ids.every(id=>records.has(id));
      function paint(){
        tabs.forEach(tab=>tab.setAttribute('aria-pressed',String(tab.dataset.day===chosen)));
        if(!ready())return;
        const index=dates.indexOf(chosen);
        const rows=visible.map(c=>[c,records.get(c.campaign_id)[index].log]);
        status.replaceChildren(logSummary(rows));
        scroll.replaceChildren(logTable(rows,pin,select,campaignId,observed,chosen));
        scroll.scrollTop=0;
        const day=chosen;
        download.disabled=false;
        download.onclick=()=>{
          if(onScreen()&&download.isConnected&&day===chosen)logExport(pin,t,day,rows);
        };
      }
      paint();
      if(ready())return;
      const ctl=inflight=new AbortController();
      status.textContent='正在核对活动归属和操作日志…';
      const query={store_id:pin.store_id,release_id:pin.release_id,observed_day:observed,template_key:t.template_key,
        start_date:dates.at(-1),end_date:week,campaign_ids:ids.join(',')};
      const timer=setTimeout(()=>ctl.abort(),40000);
      async function fetchLogs(){
        try{
          const result=await readLogs(ctl.signal,{...query});
          if(ctl!==inflight||!onScreen())return;
          check(!ctl.signal.aborted);
          verifyLogs(result,pin,query,ids,dates);
          if(!records||records.size+ids.length>80)records=new Map();
          if(cache.size>=3&&!cache.has(key))cache.delete(cache.keys().next().value);
          for(const item of result.items)records.set(item.campaign_id,item.days);
          cache.set(key,records);
          paint();
        }catch(e){
          if(ctl!==inflight||!onScreen())return;
          const expired=[401,403,409].includes(e?.status);
          const retry=button('tr-link tr-log-retry','重新读取',()=>show(host,t,items,page));
          const message=div('tr-log-gap',expired?'请重新打开分时策略，核对商品和版本。':'暂时无法核实本版操作日志。',
            !expired&&retry);
          message.setAttribute('role','alert');
          status.replaceChildren(message);
        }finally{
          clearTimeout(timer);
          if(inflight===ctl)inflight=null;
        }
      }
      fetchLogs();
    }
    return {show,cancel};
  }

  function render(box,pin,data,select,campaignId,filters,logSource){
    if(!data.templates.length){
      const label=data.requested_day?data.requested_day+' 当日':'本版';
      box.replaceChildren(div('tr-empty',label+'暂无可核实的模板绑定记录，无法判断使用了哪个模板。'+
        '请在对应广告的「预算与操作」查看已收到的调整记录和快照。'));
      return;
    }
    // A campaign link is exact and product-scoped. Free-text search is not proof of a binding.
    const target=campaignId===undefined?null:data.templates.find(t=>
      t.campaigns.some(c=>c.campaign_id===campaignId&&matches(pin,c)));
    if(campaignId!==undefined&&!target){
      const reset=button('tr-link','查看全部',()=>{
        if(!reset.isConnected)return;
        filters.mine=false;filters.query='';
        render(box,pin,data,select,undefined,filters,logSource);
      });
      const label=data.requested_day?data.requested_day+' 当日':'本版';
      box.replaceChildren(div('tr-empty',label+'无可核实绑定。请在该广告的「预算与操作」查看已收到的调整记录和快照。',reset));
      reset.focus({preventScroll:true});
      return;
    }
    const total=data.templates.reduce((n,t)=>n+t.campaigns.length,0);
    const summary=(templates,activities)=>templates+' 个模板 · '+activities+' 个活动';
    const rank=c=>c.campaign_id===campaignId?2:Number(matches(pin,c));
    const product=selected(pin.child_asin)||selected(pin.parent_asin);
    const input=el('input','tr-query');
    input.type='search';input.placeholder='模板名、活动名、活动 ID 或 ASIN';
    input.value=filters.query;
    input.setAttribute('aria-label','搜索模板、活动或 ASIN');
    const tally=div('tr-tally');tally.setAttribute('aria-live','polite');
    const left=div('tr-left'),right=div('tr-right');
    right.id='tr-activities';
    const all=button('', '整个试点',()=>scope(false));
    const mine=button('', '当前商品',()=>scope(true));
    const tools=div('tr-tools',product&&div('tr-switch',all,mine),input,tally);
    const stage=div('tr-stage',left,right);
    const foot=div('tr-foot',data.membership_basis==='daily_product_report'?
      '历史关联按当日推广商品报表，仅列已核实的商品，不代表全部投放设置。':'仅显示已核实的模板绑定和观测时点预算。',
      '未取得完整分时排期，模板名称不能证明执行时段。');
    const logs=logSource&&logPanel(pin,data,select,campaignId,logSource);
    const bindingNote=foot.textContent;
    let focused=false,logging=false,selectedKey;
    function scope(next){
      focused=filters.mine=next;
      all.setAttribute('aria-pressed',String(!next));mine.setAttribute('aria-pressed',String(next));
      update();
    }
    function update(){
      logs?.cancel();
      filters.query=input.value;
      const q=input.value.trim().toLowerCase();
      const filtered=focused||q!=='';
      const match=s=>typeof s==='string'&&s.toLowerCase().includes(q);
      const groups=data.templates.map(t=>{
        const items=t.campaigns.filter(c=>(!focused||matches(pin,c))&&
          (!q||match(t.name)||[c.campaign_id,c.campaign_name,...c.parents,...c.children].some(match)))
          .sort((a,b)=>rank(b)-rank(a));
        return {t,items};
      }).filter(g=>g.items.length).sort((a,b)=>Number(b.t===target)-Number(a.t===target));
      const count=groups.reduce((n,g)=>n+g.items.length,0);
      tally.textContent=(filtered?'匹配 '+summary(groups.length,count)+' / ':'')+
        '试点已核实 '+summary(data.templates.length,total);
      stage.hidden=!count;
      left.replaceChildren(el('strong','tr-caption','分时预算模板'));
      right.replaceChildren();
      box.querySelector('.tr-empty')?.remove();
      if(!count){
        const reset=button('tr-link','查看全部',()=>{input.value='';scope(false);input.focus();});
        stage.after(div('tr-empty',q?'未找到匹配的模板或活动。':'当前商品暂无可核实的绑定记录。',reset));
        return;
      }
      let active;
      function show(g){
        logs?.cancel();
        if(active)active.control.setAttribute('aria-expanded','false');
        if(active===g){
          active=null;right.replaceChildren(div('tr-empty','选择左侧模板查看应用活动。'));return;
        }
        active=g;g.control.setAttribute('aria-expanded','true');
        const {t,items}=g;
        selectedKey=t.template_key;
        const name=el('strong','',t.name||'未返回模板名称');
        name.title=name.textContent;
        const used=items.filter(c=>c.serving_status==='CAMPAIGN_OUT_OF_BUDGET').length;
        const countLabel=filtered?'当前匹配 '+items.length+' / 试点已核实 '+t.campaigns.length:'应用活动 '+items.length;
        const header=div('tr-detail',div('',name,sub('有效期 ',t.start_date,' 至 ',t.end_date,' · 美西')),
          div('tr-count',countLabel,used>0&&el('span','tr-spent',(filtered?'匹配中 ':'本模板 ')+used+' 个预算用尽')));
        const bindings=button('tr-show-bindings','应用广告',()=>switchMode(false));
        const operations=button('tr-show-logs','操作日志',()=>switchMode(true));
        if(logs)header.append(div('tr-switch tr-log-mode',bindings,operations));
        function switchMode(next){
          if(active!==g||!right.isConnected)return;
          logs?.cancel();
          logging=next;
          bindings.setAttribute('aria-pressed',String(!next));
          operations.setAttribute('aria-pressed',String(next));
          header.querySelector('.tr-count').hidden=next;
          foot.textContent=next?'按观测日选取活动，日志按活动编号和美西业务日核对。操作时间不能证明计划时段或当日模板归属。':bindingNote;
          if(!next){
            right.replaceChildren(header,div('tr-scroll',table(items,pin,select,campaignId)));
            return;
          }
          const host=div('tr-log-view');
          right.replaceChildren(header,host);
          logs.show(host,t,items);
        }
        switchMode(logging);
      }
      for(const g of groups){
        const current=g.items.some(c=>matches(pin,c));
        const includesTarget=g.items.some(c=>c.campaign_id===campaignId);
        const size=filtered?g.items.length+' / '+g.t.campaigns.length:g.items.length;
        const label=div('',el('strong','',g.t.name||'未返回模板名称'),
          sub(size+' 个活动',current&&el('span','tr-mark',includesTarget?'含当前活动':'含当前商品')));
        const b=g.control=button('tr-template',label,()=>show(g));
        b.setAttribute('aria-expanded','false');b.setAttribute('aria-controls',right.id);
        left.append(b);
      }
      left.scrollTop=0;
      show(groups.find(g=>g.t.template_key===selectedKey)||groups[0]);
    }
    input.addEventListener('input',update);
    input.addEventListener('keydown',e=>{
      if(e.key==='Escape'){e.preventDefault();box.closest('dialog').close();}
    });
    box.replaceChildren(tools,stage,foot);
    scope(filters.mine);
    if(!data.requested_day)input.focus({preventScroll:true});
  }

  function open({pin:source,origin,read,readLogs,onSelect,campaignId}){
    if(document.querySelector('dialog.troster[open]'))return;
    const pin={...source},initial=live();
    const modal=el('dialog','troster');
    const content=div('tr-content');
    const close=button('tr-close','×',()=>modal.close());
    close.setAttribute('aria-label','关闭分时策略');
    const heading=el('h2','','分时策略',el('span','','SP 分时预算'));
    modal.setAttribute('aria-label','分时策略');
    const stamp=sub();
    const header=div('tr-head',heading,stamp,close);
    const filters={query:'',mine:false};
    const input=el('input','tr-date');
    input.type='date';input.max=pin.day;input.min=pin.operating_window?.start_date||'';
    input.setAttribute('aria-label','美西观测日');
    const latest=button('tr-link tr-latest','本版最近',()=>load());
    const period=calendarDay(pin.start_date)&&calendarDay(pin.end_date)&&pin.start_date<=pin.end_date&&
      pin.end_date<=pin.day&&pin.start_date>=input.min;
    const end=period&&button('tr-link tr-period','区间末日',()=>load(pin.end_date));
    const caption=period?sub('查看广告仍按原表现区间 ',pin.start_date,' 至 ',pin.end_date):null;
    const dates=div('tr-dates',el('label','','美西观测日',input),latest,end,caption);
    modal.append(header,dates,content);
    let request,disposed=false,shown='';
    input.onchange=()=>{
      if(!calendarDay(input.value)||!input.validity.valid){input.value=shown;return;}
      load(input.value);
    };
    function dispose(){
      if(disposed)return;
      disposed=true;request?.abort();
      window.removeEventListener('pilot-v6-context',changed);
      modal.remove();
      if(origin?.isConnected)origin.focus({preventScroll:true});
    }
    function valid(){
      const ctx=live();
      return !disposed&&modal.open&&same(ctx,pin)&&ctx.release_kind==='focus'&&ctx.role===initial?.role&&
        ctx.historyPinned===initial?.historyPinned&&ctx.scope_id===initial?.scope_id&&
        ctx.start_date===initial?.start_date&&ctx.end_date===initial?.end_date&&ctx.view===initial?.view&&
        ctx.category===initial?.category&&ctx.parent_asin===initial?.parent_asin&&ctx.child_asin===initial?.child_asin&&
        (!ctx.operating_window||ctx.operating_window.end_date===pin.day);
    }
    function changed(){
      if(!valid()){modal.close();dispose();}
    }
    function choose(c){
      if(!valid())return changed();
      modal.close();dispose();onSelect(c);
    }
    async function load(requested){
      if(!valid())return changed();
      request?.abort();
      const ctl=request=new AbortController();
      const suffix=' · 美西 · F-'+(pin.release_id-1e9);
      input.value=shown=requested||'';
      stamp.textContent=(requested?'查询 '+requested:'本版最近')+suffix;
      latest.disabled=!requested;
      if(end)end.disabled=requested===pin.end_date;
      content.setAttribute('aria-busy','true');
      const loading=div('tr-empty','正在读取本版分时预算模板…');loading.setAttribute('role','status');
      content.replaceChildren(loading);
      const timer=setTimeout(()=>ctl.abort(),25000);
      try{
        membership(pin);
        const d=await read(ctl.signal,requested);
        if(!valid()||ctl!==request)return;
        check(!ctl.signal.aborted);
        verify(d,pin,requested);
        if(d.first_day)input.min=d.first_day;
        const day=d.observed_day||(d.status==='ready'?pin.day:null);
        input.value=shown=requested||day||'';
        stamp.textContent=(day?(day===pin.day?'本版观测日 ':'历史观测 ')+day:
          requested?'查询 '+requested:'本版暂无可核实观测')+suffix;
        const logSource=period&&typeof readLogs==='function'&&(!d.first_day||pin.start_date>=d.first_day)?
          {readLogs,signal:ctl.signal,valid:()=>ctl===request&&valid()}:null;
        render(content,pin,d,c=>{if(ctl===request&&!ctl.signal.aborted)choose(c);},campaignId,filters,logSource);
      }catch(e){
        if(!valid()||ctl!==request)return;
        const refresh=[401,403,409].includes(e?.status);
        const alert=div('tr-empty',refresh?'本版暂无访问权限，请关闭后核对当前版本。':'本版分时策略暂时无法核实。',
          !refresh&&button('tr-link','重新读取',()=>{if(ctl===request)load(requested);}));
        alert.setAttribute('role','alert');content.replaceChildren(alert);
      }finally{
        clearTimeout(timer);
        if(ctl===request)content.removeAttribute('aria-busy');
      }
    }
    modal.onclose=dispose;
    modal.addEventListener('click',e=>{if(e.target===modal)modal.close();});
    window.addEventListener('pilot-v6-context',changed);
    document.body.append(modal);modal.showModal();load();
  }
  window.PilotTimingRoster=Object.freeze({open});
})();
