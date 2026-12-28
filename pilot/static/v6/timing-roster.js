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
  const activityStates={
    CAMPAIGN_STATUS_ENABLED:{label:'可投放',badge:'tr-enabled'},
    CAMPAIGN_OUT_OF_BUDGET:{label:'预算用尽',badge:'tr-spent'},
    CAMPAIGN_PAUSED:{label:'已暂停',badge:'tr-paused'}
  };
  const activityLabel=c=>activityStates[c?.serving_status]?.label??null;
  const paused=c=>c?.serving_status==='CAMPAIGN_PAUSED';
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
        checkFields(c);
        check(typeof c.campaign_id==='string'&&/^[1-9]\d{0,30}$/.test(c.campaign_id)&&!campaigns.has(c.campaign_id)&&
          name(c.campaign_name)&&list(c.parents)&&list(c.children)&&
          c.children.every(id=>owner.has(id)&&c.parents.includes(owner.get(id)))&&
          c.parents.every(p=>c.children.some(id=>owner.get(id)===p))&&amount(c.base_budget)&&
          (c.daily_budget===null||amount(c.daily_budget))&&
          (c.serving_status===null||typeof c.serving_status==='string'&&Object.hasOwn(activityStates,c.serving_status))&&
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
  function table(items,pin,select,campaignId,template,source){
    const cols=['广告活动','归属父体','当时日预算','模板基准','当时状态','美西观测',''];
    const body=el('tbody');
    for(const c of items){
      const current=matches(pin,c),target=c.campaign_id===campaignId;
      const status=activityStates[c.serving_status];
      const state=status?el('span',status.badge,status.label):'—';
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
      body.append(row);window.PilotTimingStrategy?.attach(row,pin,c,template,source,{money,instant,amount});
    }
    return el('table','',el('thead','',el('tr','',cols.map((s,i)=>
      el('th',[2,3].includes(i)?'tr-number':'',s)))),body);
  }

  // A template is a point-in-time selection, never attribution for older events.
  const originText={schedule:'分时调整',manual:'手动修改',other:'其他来源'};
  const campaignState={enabled:'已启用',paused:'已暂停'};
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
        if(Object.hasOwn(l,'state_events')){
          check(l.status==='received'&&Array.isArray(l.state_events)&&l.state_events.length>0);
          let previous=-Infinity;
          for(const e of l.state_events){
            check(e&&Object.keys(e).length===4&&instant(e.at)&&e.at.slice(0,10)===day&&
              typeof e.origin==='string'&&Object.hasOwn(originText,e.origin)&&
              typeof e.before==='string'&&Object.hasOwn(campaignState,e.before)&&
              typeof e.after==='string'&&Object.hasOwn(campaignState,e.after)&&e.before!==e.after);
            const at=Date.parse(e.at);
            check(at>=previous&&at<=Date.parse(l.received_at));
            previous=at;
          }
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
  const codes={base_value_type:'基准类型码',range_type:'范围码',base_strategy:'基准策略码'};
  const amounts={base_bid:'基准竞价 USD',base_top_percentage:'搜索首页顶部 %',
    base_product_page_percentage:'商品页面 %',base_rest_search_percentage:'其余搜索位置 %'};
  const fieldNames={...codes,...amounts};
  const fieldKeys=Object.keys(fieldNames);
  const values=c=>fieldKeys.map(k=>c?.template_fields?.[k]??null);
  function checkFields(c){
    if(!Object.hasOwn(c,'template_fields'))return; // older publications without the extra projection
    const f=c.template_fields;
    check(f&&typeof f==='object'&&!Array.isArray(f)&&Object.keys(f).length===fieldKeys.length);
    for(const k of fieldKeys){
      check(Object.hasOwn(f,k));
      if(f[k]!==null)check(Object.hasOwn(codes,k)?
        Number.isSafeInteger(f[k])&&f[k]>=0&&f[k]<=999:
        typeof f[k]==='string'&&/^\d{1,24}(?:\.\d{1,18})?$/.test(f[k]));
    }
  }
  const csvRoles=['模板名称','有效期起（美西）','有效期止（美西）','模板类型码','状态码','有效性码',
    '活动名称','父 ASIN','子 ASIN','观测时间（美西）','模板基准 USD','观测日预算 USD',...Object.values(fieldNames)];
  const csvFacts=(t,c)=>c?[t.name,t.start_date,t.end_date,t.template_type,t.status,t.is_valid,c.campaign_name,
    c.parents.join(' / '),c.children.join(' / '),c.observed_at,c.base_budget,c.daily_budget,...values(c)]:
    Array(csvRoles.length).fill(null);
  function bindingCsv(pin,t,items,observed){
    saveRows([['版本','活动编号',...csvRoles,'观测时活动状态'],...items.map(c=>
      ['F-'+(pin.release_id-1e9),c.campaign_id,...csvFacts(t,c),activityLabel(c)])],'分时预算绑定-'+observed,pin);
  }
  function fieldTable(items){
    const body=el('tbody');
    for(const c of items){
      const label=el('strong','tr-campaign',c.campaign_name||c.campaign_id);
      label.title=label.textContent;
      const tr=el('tr','',el('td','',label,sub(c.campaign_id),
        paused(c)&&el('span','tr-paused','观测时已暂停')),
        values(c).map((v,i)=>el('td','',v===null?'—':String(v)+(i>3?'%':''))));
      tr.dataset.campaignId=c.campaign_id;
      body.append(tr);
    }
    return el('table','tr-fields',el('thead','',el('tr','',
      ['广告活动','基准类型码','范围码','基准策略码','基准竞价 USD','首页顶部','商品页面','其余搜索位置']
        .map(s=>el('th','',s)))),body);
  }
  function changes(t,c,prior){
    const {template:old,receipt:earlier}=prior||{};
    const edits=[];
    const unknown=[];
    if(earlier){
      if(old.template_key!==t.template_key)edits.push('模板关联改变');
      if(old.start_date!==t.start_date||old.end_date!==t.end_date)edits.push('有效期改变');
      if(normalized(earlier.base_budget)!==normalized(c.base_budget))edits.push('基准预算改变');
      for(const k of fieldKeys){
        const a=earlier.template_fields?.[k],b=c.template_fields?.[k];
        if(a==null||b==null){unknown.push(fieldNames[k]);continue;}
        if(normalized(String(a))!==normalized(String(b)))edits.push(fieldNames[k]+'改变');
      }
    }
    const daily=earlier?.daily_budget==null||c.daily_budget===null?null:
      normalized(earlier.daily_budget)!==normalized(c.daily_budget);
    const setting=edits.length?edits.join('、'):!earlier?'上次无绑定证据':
      unknown.length?'可比项未见变化':'所列设定相同';
    const price=daily===null?'观测预算待核':daily?'观测预算不同':'观测预算相同';
    return {t,c,old,earlier,edits,unknown,daily,setting,price};
  }
  function pairTable(rows,oldDay,nowDay,inspect){
    const body=el('tbody');
    const pair=(previous,current,diff)=>el('td','tr-number'+(diff?' tr-new-value':''),
      el('span','',previous==null?'—':money(previous)),el('span','tr-arrow',' → '),el('strong','',money(current)));
    for(const pairData of rows){
      const {c,old,earlier,edits,unknown,setting,price}=pairData;
      const label=el('strong','tr-campaign',c.campaign_name||c.campaign_id);
      label.title=label.textContent;
      const changed=!!earlier&&normalized(earlier.base_budget)!==normalized(c.base_budget);
      const logs=earlier&&inspect&&button('tr-link tr-inspect-log','核对操作',()=>inspect(pairData,logs));
      if(logs)logs.setAttribute('aria-label','核对预算操作 '+c.campaign_id);
      const identity=div('tr-pair-id',sub(c.campaign_id),logs);
      // Campaign status is observed independently of the template and its budget.
      const status=(paused(earlier)||paused(c))&&div('tr-compare-status',
        '活动状态 ',activityLabel(earlier)||'—',' → ',activityLabel(c)||'—');
      if(status)status.title='上次观测 → 本次观测。活动状态不计入设定变化。';
      const line=el('tr','',el('td','',label,identity,status),el('td','',earlier?old.name||'名称未返回':'—',
        earlier&&sub(earlier.observed_at.slice(11,19))),pair(earlier?.base_budget,c.base_budget,changed),
        pair(earlier?.daily_budget,c.daily_budget,false),el('td','',
          el('span',edits.length?'tr-update':earlier?'':'tr-missing',setting),
          earlier&&sub(price,unknown.length?' · '+unknown.length+' 项缺值':'')));
      if(unknown.length)line.lastElementChild.title='未能对照 '+unknown.join('、');
      line.dataset.campaignId=c.campaign_id;
      body.append(line);
    }
    const period=md(oldDay)+' → '+md(nowDay);
    return el('table','tr-deltas',el('thead','',el('tr','',el('th','','广告活动'),el('th','','之前的模板'),
      el('th','tr-number','基准预算',sub(period)),el('th','tr-number','观测日预算',sub(period)),el('th','','对照结果'))),body);
  }
  function intervalView(host,pin,pair,source,close,cache){
    const {t,c,old,earlier}=pair;
    const first=earlier.observed_at.slice(0,10),last=c.observed_at.slice(0,10);
    const start=Date.parse(earlier.observed_at),end=Date.parse(c.observed_at);
    const period=el('span','tr-interval-range',earlier.observed_at.slice(0,19).replace('T',' ')+' → '+
      c.observed_at.slice(0,19).replace('T',' ')+' 美西');
    const back=button('tr-link tr-interval-back','‹ 返回对照',()=>{if(live()){dispose();close();}});
    const save=button('tr-link tr-interval-export','导出本页');
    const earlierWeek=button('tr-link tr-interval-older','更早',()=>show(shiftDay(week,-7)));
    const laterWeek=button('tr-link tr-interval-newer','较近',()=>show(shiftDay(week,7)));
    const title=el('strong','tr-campaign',c.campaign_name||c.campaign_id);
    title.title=title.textContent;
    const top=div('tr-evidence-bar',back,title,sub('活动 '+c.campaign_id));
    const summary=div('tr-log-stats');
    summary.setAttribute('aria-live','polite');
    const area=div('tr-scroll');
    const hint=sub('仅列两次观测时刻之间的活动预算日志，不能证明模板修改时间。');
    host.replaceChildren(top,div('tr-evidence-bar',period,earlierWeek,laterWeek,save),summary,area,hint);
    let week=last,call=null;
    const live=()=>host.isConnected&&source.valid()&&!source.signal.aborted;
    function dispose(){call?.abort();call=null;}
    function render(records){
      const header=['版本','活动编号','广告活动','上次模板','本次模板','观测开始（美西）','观测截止（美西）',
        '上次基准 USD','本次基准 USD','美西业务日','日志状态','日志接收时间（美西）','边界同秒待核条数',
        '操作时间（美西）','来源','调整前 USD','调整后 USD','是否改额'];
      const lines=[header],body=el('tbody');
      let changed=0,same=0,boundary=0,receivedDays=0;
      for(const {day,log:l} of records){
        const observed=l.events.filter(e=>Date.parse(e.at)>start&&Date.parse(e.at)<end);
        const ambiguous=l.events.filter(e=>[start,end].includes(Date.parse(e.at))).length;
        boundary+=ambiguous;
        if(received(l))receivedDays++;
        const label=l.status==='received'?(observed.length?'已收回执':'区间内未见预算记录'):logText[l.status];
        const cells=div('tr-ops');
        for(const e of observed){
          if(e.changed)changed++;else same++;
          cells.append(div('tr-event tr-interval-event',logTime(e.at),el('span','tr-kind tr-'+e.origin,originText[e.origin]),
            el('strong','',money(e.before)+' → '+money(e.after)),!e.changed&&el('span','tr-unchanged','金额未变')));
        }
        if(!observed.length)cells.append(el('span',received(l)?'tr-sub':'tr-log-gap',label));
        if(ambiguous)cells.append(div('tr-log-gap','边界同秒待核 '+ambiguous+' 条，不计入区间'));
        const evidence=l.latest_failed_refresh||l.rejection;
        if(evidence)cells.append(div('tr-log-gap',l.latest_failed_refresh?'刷新被拒，保留上次回执 · ':'',
          '领星返回 102 · ',logTime(evidence.at,true)));
        body.append(el('tr','',el('th','',day),el('td','',cells),
          el('td','',l.received_at?logTime(l.received_at,true):'—')));
        // Count the day's unresolved boundary records once even when
        // there are several confirmed events on the same CSV date.
        for(const [index,e] of (observed.length?observed:[null]).entries()){
          lines.push(['F-'+(pin.release_id-1e9),c.campaign_id,c.campaign_name,old.name,t.name,earlier.observed_at,c.observed_at,
            earlier.base_budget,c.base_budget,day,label,l.received_at,index===0?ambiguous:null,e?.at,e&&originText[e.origin],e?.before,e?.after,
            e?(e.changed?'是':'否'):null]);
        }
      }
      summary.textContent='本页 '+receivedDays+' / '+records.length+' 天有回执　·　'+
        (receivedDays?'预算变化 '+changed+' 次　·　金额未变 '+same+' 条':'暂无可核实的操作')+
        (boundary?'　·　边界同秒待核 '+boundary+' 条':'');
      area.replaceChildren(el('table','tr-interval-table',el('thead','',el('tr','',
        el('th','','美西日期'),el('th','','实际预算记录'),el('th','','接收时间（美西）'))),body));
      save.disabled=false;
      save.onclick=()=>{
        if(live()&&save.isConnected&&!save.disabled)saveRows(lines,'期间预算-'+c.campaign_id+'-'+week,pin);
      };
    }
    async function show(stop){
      if(!live()||stop<first||stop>last)return;
      call?.abort();
      const ctl=call=new AbortController();
      week=stop;
      const dates=Array.from({length:7},(_,i)=>shiftDay(stop,-i)).filter(day=>day>=first);
      earlierWeek.disabled=dates.at(-1)===first;
      laterWeek.disabled=week===last;
      earlierWeek.hidden=laterWeek.hidden=shiftDay(last,-6)<=first;
      save.disabled=true;save.onclick=null;
      summary.textContent='正在核对所选活动的日期归属和预算记录…';
      area.replaceChildren();
      const q={store_id:pin.store_id,release_id:pin.release_id,observed_day:last,template_key:t.template_key,
        start_date:dates.at(-1),end_date:week,campaign_ids:c.campaign_id};
      const key=JSON.stringify(q);
      const timer=setTimeout(()=>ctl.abort(),40000);
      try{
        const result=cache.get(key)??await source.readLogs(ctl.signal,{...q});
        if(!live()||ctl!==call)return;
        check(!ctl.signal.aborted);
        verifyLogs(result,pin,q,[c.campaign_id],dates);
        if(cache.size>=20&&!cache.has(key))cache.delete(cache.keys().next().value);
        cache.set(key,result);
        render(result.items[0].days);
      }catch{
        if(!live()||ctl!==call)return;
        const fail=div('tr-log-gap','暂时无法核实该活动的预算日志。',button('tr-link','重新读取',()=>show(week)));
        fail.setAttribute('role','alert');summary.replaceChildren(fail);
      }finally{clearTimeout(timer);}
    }
    show(last);back.focus({preventScroll:true});
    return dispose;
  }

  function priorPanel(pin,data,source){
    const now=data.observed_day;
    const earliest=data.first_day,latest=shiftDay(now,-1);
    let request,selectedDay=null,onlyChanges=false;
    const saved=new Map(),logCache=new Map();
    let closeInterval;
    function cancel(){closeInterval?.();closeInterval=null;request?.abort();request=null;}
    source.signal.addEventListener('abort',cancel,{once:true});
    function verifyPrior(snapshot,day){
      check(snapshot?.first_day===earliest);
      if(day){
        check(!Object.hasOwn(snapshot,'before_day')&&!Object.hasOwn(snapshot,'search_first_day'));
        verify(snapshot,pin,day);
      }else{
        const floor=shiftDay(now,-30)<earliest?earliest:shiftDay(now,-30);
        check(snapshot.before_day===now&&snapshot.search_first_day===floor);
        if(snapshot.status==='ready'){
          check(calendarDay(snapshot.observed_day)&&snapshot.observed_day>=floor&&snapshot.observed_day<now);
          verify(snapshot,pin,snapshot.observed_day);
        }else{
          check(snapshot.requested_day===undefined&&snapshot.observed_day===undefined);
          verify(snapshot,pin);
        }
      }
    }
    async function show(host,t,items){
      cancel();
      const ctl=request=new AbortController();
      const live=()=>host.isConnected&&source.valid()&&request===ctl&&!source.signal.aborted;
      const day=selectedDay;
      const key=day||'prior';
      const choose=el('input','tr-date tr-compare-date');
      choose.type='date';choose.min=earliest;choose.max=latest;
      choose.setAttribute('aria-label','选择较早的美西观测日');
      choose.value=day||'';
      const prev=button('tr-link tr-prev-verified','上次观测',()=>{
        if(live()){selectedDay=null;show(host,t,items);}
      });
      prev.disabled=!day;prev.title='在本次观测日之前 30 天内查找最近有绑定记录的一天';
      const bar=div('tr-evidence-bar',el('label','','对照日',choose),prev,sub('→ '+now+' · 美西'));
      const message=div('tr-log-stats','正在核对两次观测…');
      host.replaceChildren(bar,message);
      choose.onchange=()=>{
        if(!live())return;
        if(!calendarDay(choose.value)||!choose.validity.valid){choose.value=day||saved.get(key)?.observed_day||'';return;}
        selectedDay=choose.value;show(host,t,items);
      };
      const timer=setTimeout(()=>ctl.abort(),30000);
      try{
        const result=saved.get(key)??await (day?source.read(ctl.signal,day):source.readPrior(ctl.signal,now));
        if(!live())return;
        check(!ctl.signal.aborted);
        verifyPrior(result,day);
        if(saved.size>=5&&!saved.has(key))saved.delete(saved.keys().next().value);
        saved.set(key,result);
        if(result.status!=='ready'){
          message.textContent=(day?day:result.search_first_day+' 至 '+latest)+' 无可核实的绑定记录。可选择其他日期，不能据此判断广告启停。';
          return;
        }
        const previous=result.observed_day;
        choose.value=previous;
        const map=new Map();
        for(const template of result.templates){
          for(const receipt of template.campaigns)map.set(receipt.campaign_id,{template,receipt});
        }
        const rows=items.map(c=>changes(t,c,map.get(c.campaign_id)));
        const changed=rows.filter(r=>r.edits.length);
        const only=el('input','tr-compare-changed');
        only.type='checkbox';only.checked=onlyChanges;
        const exp=button('tr-link tr-comparison-export','导出对照');
        bar.append(el('label','',only,'只看设定变化'),exp);
        message.textContent=previous+' → '+now+'　·　'+rows.length+' 个活动　·　设定变化 '+changed.length+
          ' 个　·　观测预算不同 '+rows.filter(x=>x.daily).length+' 个　·　上次无证据 '+rows.filter(x=>!x.earlier).length+' 个';
        const area=div('tr-scroll');host.append(area);
        function inspect(row,origin){
          if(!live()||!origin.isConnected||!row.earlier)return;
          const scroll=area.scrollTop,slot=div('tr-interval');
          host.replaceChildren(slot);
          closeInterval=intervalView(slot,pin,row,source,()=>{
            if(!live()||!slot.isConnected)return;
            closeInterval=null;
            host.replaceChildren(bar,message,area);
            area.scrollTop=scroll;
            if(origin.isConnected)origin.focus({preventScroll:true});
          },logCache);
        }
        function draw(){
          const visible=only.checked?changed:rows;
          exp.disabled=!visible.length;
          area.replaceChildren(visible.length?pairTable(visible,previous,now,source.readLogs?inspect:null):
            div('tr-empty','没有可核实的设定变化。'));
          exp.onclick=()=>{
            if(!live()||!exp.isConnected||!visible.length)return;
            const grid=[['版本','活动编号','对照日','观测日','设定变化','观测预算对照',
              ...csvRoles.map(v=>'上次'+v),...csvRoles.map(v=>'本次'+v),'上次活动状态','本次活动状态']];
            for(const r of visible)grid.push(['F-'+(pin.release_id-1e9),r.c.campaign_id,previous,now,
              r.setting,r.price,...csvFacts(r.old,r.earlier),...csvFacts(t,r.c),
              activityLabel(r.earlier),activityLabel(r.c)]);
            saveRows(grid,'分时预算对照-'+previous+'-'+now,pin);
          };
        }
        only.onchange=()=>{if(live()){onlyChanges=only.checked;draw();}};
        draw();
      }catch{
        if(!live())return;
        message.setAttribute('role','alert');
        message.replaceChildren('无法核实该次观测。',button('tr-link','重新读取',()=>{if(live())show(host,t,items);}));
      }finally{clearTimeout(timer);}
    }
    return {show,cancel};
  }

  // Only the daily activity log interleaves state and budget operations.
  // Interval comparisons continue to use the original budget events alone.
  function dailyOperations(log){
    const entries=log.events.map(e=>({e,state:false}));
    if(log.state_events){
      for(const e of log.state_events)entries.push({e,state:true});
      entries.sort((a,b)=>Date.parse(a.e.at)-Date.parse(b.e.at));
    }
    return entries;
  }
  function logExport(pin,t,day,rows){
    const entry=[['版本','模板名称（观测时）','模板观测时间（美西）','活动编号','广告活动（观测时）',
      '父 ASIN（观测时）','子 ASIN（观测时）','观测时基准 USD','观测时日预算 USD','日志日期（美西）',
      '业务日状态','操作回执','日志接收时间（美西）','操作时间（美西）','来源','调整前 USD','调整后 USD',
      '是否改额','后续刷新被拒登记（美西）','缺失回执拒绝登记（美西）',
      ...Object.values(fieldNames).map(label=>'观测时'+label),'观测时活动状态','调整前活动状态','调整后活动状态']];
    for(const [c,l] of rows){
      const actions=dailyOperations(l);
      const status=actions.length?'已收到':logText[l.status];
      for(const {e,state} of actions.length?actions:[{}]){
        entry.push(['F-'+(pin.release_id-1e9),t.name,c.observed_at,c.campaign_id,c.campaign_name,
          c.parents.join(' / '),c.children.join(' / '),c.base_budget,c.daily_budget,day,
          day===pin.day?'盘中':'历史',status,l.received_at,e?.at,e&&originText[e.origin],
          state?null:e?.before,state?null:e?.after,e&&!state?(e.changed?'是':'否'):null,
          l.latest_failed_refresh?.at,l.rejection?.at,...values(c),activityLabel(c),
          state?campaignState[e.before]:null,state?campaignState[e.after]:null]);
      }
    }
    saveRows(entry,'分时预算操作-'+day,pin);
  }
  function saveRows(entry,name,pin){
    const cell=v=>{
      let s=String(v??'');
      if(/^[\s\u0000-\u001f]*[=+@\-\t\r]/.test(s)||/^\d{14,}$/.test(s))s="'"+s;
      return '"'+s.replaceAll('"','""')+'"';
    };
    const csv=entry.map(row=>row.map(cell).join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));
    const a=el('a','');a.href=url;a.download=name+'-F'+(pin.release_id-1e9)+'.csv';
    document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  function logTable(rows,pin,select,campaignId,observed,day){
    const body=el('tbody');
    const hasStates=rows.some(([,l])=>l.state_events?.length);
    for(const [c,l] of rows){
      const title=el('strong','tr-campaign',c.campaign_name||c.campaign_id);
      title.title=title.textContent;
      const ops=div('tr-ops');
      const actions=dailyOperations(l);
      for(const {e,state} of actions){
        const detail=state?'活动 '+campaignState[e.before]+' → '+campaignState[e.after]:
          money(e.before)+' → '+money(e.after);
        ops.append(div(state?'tr-event tr-state-event':'tr-event',logTime(e.at),
          el('span','tr-kind tr-'+e.origin,originText[e.origin]),el('strong','',detail),
          !state&&!e.changed&&el('span','tr-unchanged','金额未变')));
      }
      if(actions.some(({e},i)=>i>0&&actions[i-1].e.at===e.at))ops.append(sub('同秒记录先后顺序未核实。'));
      if(!actions.length)ops.append(el('span',received(l)?'tr-sub':'tr-log-gap',logText[l.status]));
      if(l.received_at)ops.append(sub('日志接收 ',logTime(l.received_at,true)));
      const r=l.rejection||l.latest_failed_refresh;
      if(r)ops.append(div('tr-log-gap',l.latest_failed_refresh?'刷新被拒，保留上次回执 · ':'',
        '领星返回 102 · 登记 ',logTime(r.at,true)));
      const view=button('tr-link','查看广告',()=>select(c,day));
      view.setAttribute('aria-label','查看广告活动 '+c.campaign_id);
      view.title='定位 '+day+' 的预算、操作和表现';
      const link=matches(pin,c);
      const tr=el('tr',link?'tr-current':'',
        el('td','',title,sub(c.campaign_name&&c.campaign_id,link&&el('span','tr-mark',
          campaignId===c.campaign_id?'当前活动':'当前商品')),sub(c.parents.join(' / '))),
        el('td','tr-number',el('strong','',money(c.base_budget)),sub(money(c.daily_budget)),sub(logTime(c.observed_at)),
          paused(c)&&el('span','tr-paused','活动已暂停')),
        el('td','',ops),el('td','',view));
      tr.dataset.campaignId=c.campaign_id;
      if(c.campaign_id===campaignId){tr.classList.add('tr-target');tr.setAttribute('aria-current','true');}
      body.append(tr);
    }
    return el('table','tr-log-table',el('thead','',el('tr','',el('th','','广告活动 / 归属父体'),
      el('th','tr-number',md(observed)+' 观测',sub('基准 / 日预算')),
      el('th','',md(day)+(hasStates?' 预算与活动启停':' 预算操作')+' · 美西'+(day===pin.day?' · 盘中':'')),el('th','',''))),body);
  }
  function logSummary(rows){
    const stats={schedule:0,manual:0,other:0,same:0,states:0};
    let covered=0;
    for(const [,l] of rows){
      if(received(l))covered++;
      stats.states+=l.state_events?.length??0;
      for(const e of l.events)stats[e.changed?e.origin:'same']++;
    }
    return div('tr-log-summary',el('span',covered<rows.length?'tr-log-gap':'',
      '已收回执 '+covered+' / '+rows.length+' 个活动'),
      !covered?'暂无可核实的操作记录':[
        el('span','','分时改额 '+stats.schedule+' 次'),el('span','','手动改额 '+stats.manual+' 次'),
        stats.other>0&&el('span','','其他改额 '+stats.other+' 次'),el('span','','金额未变 '+stats.same+' 次'),
        stats.states>0&&el('span','tr-state-total','活动启停 '+stats.states+' 条')]);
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
    const logs=logSource?.readLogs&&logPanel(pin,data,select,campaignId,logSource);
    const prior=logSource?.readPrior&&calendarDay(data.first_day)&&calendarDay(data.observed_day)&&
      data.first_day<data.observed_day?priorPanel(pin,data,logSource):null;
    const bindingNote=foot.textContent;
    let focused=false,mode='bindings',selectedKey,showFields=false;
    function scope(next){
      focused=filters.mine=next;
      all.setAttribute('aria-pressed',String(!next));mine.setAttribute('aria-pressed',String(next));
      update();
    }
    function update(){
      logs?.cancel();
      prior?.cancel();
      filters.query=input.value;
      const q=input.value.trim().toLowerCase();
      const filtered=focused||q!=='';
      const match=s=>typeof s==='string'&&s.toLowerCase().includes(q);
      const groups=data.templates.map(t=>{
        const items=t.campaigns.filter(c=>(!focused||matches(pin,c))&&
          (!q||match(t.name)||[c.campaign_id,c.campaign_name,...c.parents,...c.children].some(match)))
          .sort((a,b)=>rank(b)-rank(a));
        return {t,items,pausedCount:items.filter(paused).length};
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
        prior?.cancel();
        if(active)active.control.setAttribute('aria-expanded','false');
        if(active===g){
          active=null;right.replaceChildren(div('tr-empty','选择左侧模板查看应用活动。'));return;
        }
        active=g;g.control.setAttribute('aria-expanded','true');
        const {t,items,pausedCount}=g;
        selectedKey=t.template_key;
        const name=el('strong','',t.name||'未返回模板名称');
        name.title=name.textContent;
        const used=items.filter(c=>c.serving_status==='CAMPAIGN_OUT_OF_BUDGET').length;
        const countLabel=filtered?'当前匹配 '+items.length+' / 试点已核实 '+t.campaigns.length:'应用活动 '+items.length;
        const header=div('tr-detail',div('',name,sub('有效期 ',t.start_date,' 至 ',t.end_date,' · 美西')),
          div('tr-count',countLabel,used>0&&el('span','tr-spent',(filtered?'匹配中 ':'本模板 ')+used+' 个预算用尽'),
            pausedCount>0&&el('span','tr-paused',pausedCount+' 个已暂停')));
        const bindings=button('tr-show-bindings','应用广告',()=>switchMode('bindings'));
        const operations=button('tr-show-logs','操作日志',()=>switchMode('logs'));
        const compare=button('tr-compare-bindings','观测对照',()=>switchMode('compare'));
        if(logs||prior)header.append(div('tr-switch tr-log-mode',bindings,prior&&compare,logs&&operations));
        const counts=header.querySelector('.tr-count');
        function switchMode(next){
          if(active!==g||!right.isConnected)return;
          logs?.cancel();prior?.cancel();
          mode=next;
          bindings.setAttribute('aria-pressed',String(next==='bindings'));
          operations.setAttribute('aria-pressed',String(next==='logs'));
          compare.setAttribute('aria-pressed',String(next==='compare'));
          foot.textContent=bindingNote;
          if(next==='bindings'){
            const observed=data.observed_day||pin.day;
            const area=div('tr-scroll');
            const fields=button('tr-link tr-binding-fields','模板原值',()=>{showFields=!showFields;draw();});
            const save=button('tr-link tr-binding-export','导出绑定',()=>{
              if(!save.isConnected||!logSource?.valid()||logSource.signal.aborted)return;
              bindingCsv(pin,t,items,observed);
            });
            const toolbar=div('tr-evidence-bar',counts,fields,save);
            function draw(){
              fields.setAttribute('aria-pressed',String(showFields));
              fields.textContent=showFields?'返回活动':'模板原值';
              foot.textContent=showFields?'按活动展示领星模板原值，代码不推断含义。— 表示未返回或无法核实。零值不代表投放出价或广告位调幅。':bindingNote;
              if(pausedCount)foot.textContent+='已暂停的广告活动在观测时仍有模板绑定记录。';
              area.replaceChildren(showFields?fieldTable(items):table(items,pin,select,campaignId,t,logSource));
            }
            if(!logSource){header.append(counts);right.replaceChildren(header,area);}
            else right.replaceChildren(header,toolbar,area);
            draw();
            return;
          }
          if(next==='compare'){
            const host=div('tr-comparison');
            foot.textContent='按本次筛选的活动编号对照。上次观测在此前 30 天内查找，实际变更时刻应查看日志。两次预算不同不能证明策略有变。';
            right.replaceChildren(header,host);prior.show(host,t,items);
            return;
          }
          foot.textContent='按观测日选取活动，日志按活动编号和美西业务日核对。操作时间不能证明计划时段或当日模板归属。';
          const host=div('tr-log-view');
          right.replaceChildren(header,host);
          logs.show(host,t,items);
        }
        switchMode(mode);
      }
      for(const g of groups){
        const current=g.items.some(c=>matches(pin,c));
        const includesTarget=g.items.some(c=>c.campaign_id===campaignId);
        const size=filtered?g.items.length+' / '+g.t.campaigns.length:g.items.length;
        const label=div('',el('strong','',g.t.name||'未返回模板名称'),
          sub(size+' 个活动',current&&el('span','tr-mark',includesTarget?'含当前活动':'含当前商品')),
          g.pausedCount>0&&el('span','tr-paused',g.pausedCount+' 个已暂停'));
        const b=g.control=button('tr-template',label,()=>show(g));
        b.setAttribute('aria-expanded','false');b.setAttribute('aria-controls',right.id);
        left.append(b);
      }
      left.scrollTop=0;
      show(groups.find(g=>g.t.template_key===selectedKey)||groups[0]);
    }
    input.addEventListener('input',update);
    box.replaceChildren(tools,stage,foot);
    scope(filters.mine);
    if(!data.requested_day)input.focus({preventScroll:true});
  }

  function open({pin:source,origin,read,readLogs,readPrior,onSelect,campaignId}){
    if(document.querySelector('dialog.troster[open]'))return;
    const pin={...source},initial=live();
    const modal=el('dialog','troster');
    const content=div('tr-content');
    const close=button('tr-close','×',finish);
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
    // The browser posts the dialog close event later. Cancel both evidence
    // readers synchronously, before an old reply or a new dialog can win.
    function finish(){
      if(disposed)return;
      if(modal.open)modal.close();
      dispose();
    }
    function valid(){
      const ctx=live();
      return !disposed&&modal.open&&same(ctx,pin)&&ctx.release_kind==='focus'&&ctx.role===initial?.role&&
        ctx.historyPinned===initial?.historyPinned&&ctx.scope_id===initial?.scope_id&&
        ctx.start_date===initial?.start_date&&ctx.end_date===initial?.end_date&&ctx.view===initial?.view&&
        ctx.category===initial?.category&&ctx.parent_asin===initial?.parent_asin&&ctx.child_asin===initial?.child_asin&&
        (!ctx.operating_window||ctx.operating_window.end_date===pin.day);
    }
    function changed(){if(!valid())finish();}
    function choose(c,day){
      if(!valid())return changed();
      finish();onSelect(c,day);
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
        const canLog=period&&typeof readLogs==='function'&&(!d.first_day||pin.start_date>=d.first_day);
        const logSource=canLog||typeof readPrior==='function'?{read,readLogs:canLog?readLogs:null,
          readPrior:typeof readPrior==='function'?readPrior:null,signal:ctl.signal,valid:()=>ctl===request&&valid()}:null;
        render(content,pin,d,(c,day)=>{if(ctl===request&&!ctl.signal.aborted)choose(c,day);},campaignId,filters,logSource);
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
    modal.oncancel=e=>{e.preventDefault();finish();};
    modal.addEventListener('keydown',e=>{
      if(e.key==='Escape'&&!e.isComposing){
        e.preventDefault();e.stopPropagation();finish();
      }
    },true);
    modal.addEventListener('click',e=>{if(e.target===modal)finish();});
    window.addEventListener('pilot-v6-context',changed);
    // Pin a campaign opened for one report day, including on historical releases.
    document.body.append(modal);modal.showModal();
    load(campaignId!==undefined&&period&&pin.start_date===pin.end_date?pin.end_date:undefined);
  }
  window.PilotTimingRoster=Object.freeze({open});
})();
