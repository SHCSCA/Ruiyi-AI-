/* Independent, read-only advertising receipts. No timer, implicit refresh or ad mutation. */
(() => {
  'use strict';
  const sessions=new WeakMap();
  const PT='America/Los_Angeles';
  const states={ready:'整轮已核对',stale:'待更新',pending:'已排队',unavailable:'暂无完整回执',failed:'采集失败'};
  const backfill={pending:'待补采',checked:'已核对',no_roster:'缺活动清单',failed:'补采失败'};
  const errors={
    network:'网络连接异常',provider:'领星未返回可用数据',changed:'采集期间数据变化',
    verification:'回执未通过核对',no_roster:'缺少活动清单',clock:'采集时间异常',unavailable:'采集暂不可用'
  };
  const requests={
    queued:'已提交分时与出价采集。稍后查看状态，核对完成后再更新数据。',
    coalesced:'已有采集任务，本次请求已合并。稍后查看状态。',
    cooldown:'暂未新增任务，请稍后查看状态。'
  };
  const validDay=d=>typeof d==='string'&&/^\d{4}-\d\d-\d\d$/.test(d)&&
    Number.isFinite(Date.parse(d))&&new Date(d).toISOString().slice(0,10)===d;
  const pacific=new Intl.DateTimeFormat('en-CA',{timeZone:PT,year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  function isTime(s){
    if(typeof s!=='string'||!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?-0[78]:00$/.test(s)||
       !Number.isFinite(Date.parse(s)))return false;
    // A repeated 01:00 can have two real offsets. A missing 02:00 cannot be displayed.
    const v=Object.fromEntries(pacific.formatToParts(new Date(s)).map(x=>[x.type,x.value]));
    return s.slice(0,19)===v.year+'-'+v.month+'-'+v.day+'T'+v.hour+':'+v.minute+':'+v.second;
  }
  const validCount=x=>Number.isSafeInteger(x)&&x>=0;
  const HOUR=3600000;
  function midnight(day){
    const value=day+'T00:00:00';
    for(const offset of ['-08:00','-07:00'])if(isTime(value+offset))return Date.parse(value+offset);
    return NaN;
  }
  function validHours(d){
    if(!Object.hasOwn(d,'hour_coverage'))return true;
    if(!Array.isArray(d.hour_coverage)||d.hour_coverage.length!==3)return false;
    // Derive the expected duration from real PT midnights. Subtracting wall
    // clock hours would lose a repeated 01:00 or invent a spring 02:00.
    let until=Math.floor(Date.parse(d.server_time)/HOUR)*HOUR;
    for(const [index,row] of d.hour_coverage.entries()){
      const day=new Date(Date.parse(d.day)-index*24*HOUR).toISOString().slice(0,10);
      const from=midnight(day);
      if(row?.day!==day||!validCount(row.expected)||row.expected!==(until-from)/HOUR||
         !validCount(row.covered)||row.covered>row.expected||!Array.isArray(row.missing)||
         row.missing.length>row.expected-row.covered)return false;
      let last=from-1,absent=0;
      for(const gap of row.missing){
        if(!gap||![gap.start,gap.end].every(t=>isTime(t)&&t.slice(13,-6)===':00:00'))return false;
        const start=Date.parse(gap.start),end=Date.parse(gap.end);
        // Ranges are ordered, coalesced and right-exclusive.
        if(start<=last||end<=start||end>until)return false;
        absent+=(end-start)/HOUR;
        last=end;
      }
      if(absent!==row.expected-row.covered)return false;
      until=from;
    }
    return true;
  }
  const count=n=>n.toLocaleString('en-US');
  const stamp=s=>s.slice(0,19).replace('T',' ');
  function age(when,now){
    const seconds=Math.floor((Date.parse(now)-Date.parse(when))/1000);
    if(seconds<0)return '时间待核';
    if(seconds<60)return '不足 1 分钟';
    if(seconds<3600)return Math.floor(seconds/60)+' 分钟';
    return Math.floor(seconds/3600)+' 小时 '+Math.floor(seconds%3600/60)+' 分钟';
  }
  function verify(d,opts){
    if(!d||d.store_id!==opts.store||d.stage!==opts.stage||d.release_id!==opts.release||
       d.independent_snapshot!==true||d.timezone!==PT||!validDay(d.day)||!isTime(d.server_time)||
       d.day!==d.server_time.slice(0,10)||typeof d.status!=='string'||!Object.hasOwn(states,d.status)||
       !validCount(d.interval_minutes)||d.interval_minutes===0||
       ![d.worker_online,d.pending,d.may_refresh].every(x=>typeof x==='boolean')||
       !(d.last_heartbeat===null||isTime(d.last_heartbeat))||
       !(d.request_state==null||typeof d.request_state==='string'&&Object.hasOwn(requests,d.request_state)))return false;
    if(!validHours(d))return false;
    const s=d.last_success, e=d.last_error, y=d.yesterday;
    if(d.status==='ready'&&(!s||s.day!==d.day||!d.worker_online||e||d.pending))return false;
    if(d.status==='failed'&&!e||d.status==='pending'&&!d.pending)return false;
    if(s!==null&&(!s||!validDay(s.day)||s.day>d.day||
       ![s.timing_campaigns,s.timing_budget_events,s.bid_events,s.budget_shards,s.pages].every(validCount)||
       s.pages<s.budget_shards+2||![s.started_at,s.received_at,s.committed_at].every(isTime)||
       [s.started_at,s.received_at,s.committed_at].some(x=>x.slice(0,10)!==s.day)||
       Date.parse(s.started_at)>Date.parse(s.received_at)||Date.parse(s.received_at)>Date.parse(s.committed_at)||
       Date.parse(s.committed_at)>Date.parse(d.server_time)))return false;
    if(e!==null&&(!e||!validDay(e.day)||e.day>d.day||!isTime(e.at)||typeof e.reason!=='string'||!Object.hasOwn(errors,e.reason)||
       !(e.retry_at===null||isTime(e.retry_at))))return false;
    if(!y||!validDay(y.day)||Date.parse(d.day)-Date.parse(y.day)!==86400000||
       typeof y.status!=='string'||!Object.hasOwn(backfill,y.status))return false;
    if(y.status==='checked')return isTime(y.received_at)&&y.received_at.slice(0,10)===d.day&&
       Date.parse(y.received_at)<=Date.parse(d.server_time)&&validCount(y.timing_budget_events)&&validCount(y.bid_events);
    return true;
  }

  function el(tag,cls,...children){
    const node=document.createElement(tag);
    node.className=cls;
    for(const item of children)if(item!=null&&item!==false)node.append(item);
    return node;
  }
  function key(node,k){node.setAttribute('data-pulse',k);return node;}
  const span=(cls,...xs)=>el('span',cls,...xs);
  const tag=(label,tone)=>span('ap-tag ap-'+tone,label);
  const line=(name,title,...xs)=>key(el('div','ap-line',el('strong','',title),...xs.filter(Boolean).map(x=>span('',x))),name);
  function button(k,label,primary=false){
    const node=key(el('button','ry-btn'+(primary?' ap-submit':''),label),k);
    node.type='button';
    return node;
  }
  function gapLabel({start,end}){
    const repeated=t=>t.slice(11,13)==='01'&&isTime(t.slice(0,19)+(t.endsWith('-07:00')?'-08:00':'-07:00'));
    const offset=start.slice(-6)!==end.slice(-6)||repeated(start)||repeated(end);
    const edge=t=>(t.slice(0,10)===start.slice(0,10)?t.slice(11,16):'24:00')+(offset?' UTC'+t.slice(-6):'');
    return edge(start)+(offset?' 至 ':'–')+edge(end)+(offset?'（'+(Date.parse(end)-Date.parse(start))/HOUR+' 小时）':'');
  }
  function hourPanel(days){
    const panel=key(el('section','ap-hours',el('div','ap-hours-head',el('strong','','近 3 日小时快照'),
      span('','仅统计美西已结束的小时，缺口不含结束时刻。'))),'hours');
    for(const [i,r] of days.entries()){
      const label=['今日','昨日','前日'][i]+' '+r.day;
      const total=r.expected?'已覆盖 '+r.covered+' / '+r.expected+' 小时':'尚无已结束的小时';
      const gaps=r.missing.length?span('ap-gaps',...r.missing.map((g,n)=>span('',(n?'':'缺口 ')+gapLabel(g)))):null;
      panel.append(key(el('div','ap-hour-row',span('ap-hour-date',label),span('',total),gaps),'hour-day'));
    }
    if(days.some(r=>r.missing.length))panel.append(el('div','ap-note',
      '缺口表示该时段缺少配置快照。操作日志可能后补，但无法替代当时的配置快照。'));
    return panel;
  }
  function render(d,headline,content){
    const s=d.last_success,y=d.yesterday,e=d.last_error;
    const state=states[d.status];
    const tone=d.status==='ready'?'ok':d.status==='pending'?'info':'warn';
    const received=s?'美西接收 '+stamp(s.received_at)+' · 距查询 '+age(s.received_at,d.server_time):'尚无整轮核对记录';
    const today=d.hour_coverage?.[0];
    const missed=today?today.expected-today.covered:0;
    headline.replaceChildren(el('strong','','分时与出价'),key(tag(state,tone),'status'),
      span('ap-last',received),...(!d.worker_online?[tag('采集端离线','warn')]:[]),
      ...(d.pending&&d.status!=='pending'?[tag('请求待处理','info')]:[]),
      tag('昨日'+backfill[y.status],y.status==='checked'?'ok':y.status==='pending'?'info':'warn'),
      ...(missed?[key(tag('今日缺 '+missed+' 小时快照','warn'),'hour-gap')]:[]),
      span('ap-more','详情'));
    const parts=[
      line('worker','分时与出价采集端',d.worker_online?'在线':'离线','计划每 '+d.interval_minutes+' 分钟采集一次',
        '最近联络 '+(d.last_heartbeat?stamp(d.last_heartbeat):'暂无记录'),'状态查询 '+stamp(d.server_time)),
      s?line('last','最近完整核对',s.day,'分时活动 '+count(s.timing_campaigns)+' 个',
        '预算执行 '+count(s.timing_budget_events)+' 条','出价操作 '+count(s.bid_events)+' 条',
        '预算分批 '+count(s.budget_shards)+' 批','原包 '+count(s.pages)+' 页','入库 '+stamp(s.committed_at)):
        line('last','最近完整核对','暂无完整轮次，已有独立快照仍可查阅。'),
      line('yesterday','昨日补采',y.day,backfill[y.status],y.status==='checked'&&
        ('预算执行 '+count(y.timing_budget_events)+' 条　出价操作 '+count(y.bid_events)+' 条　接收 '+stamp(y.received_at)))];
    if(e)parts.push(line('error','最近失败',e.day,errors[e.reason],'记录于 '+stamp(e.at),
      e.retry_at&&Date.parse(e.retry_at)>Date.parse(d.server_time)&&('预计重试 '+stamp(e.retry_at))));
    if(d.hour_coverage)parts.push(hourPanel(d.hour_coverage));
    parts.push(el('div','ap-note','时间均为美西时间。接收时间仅表示收到领星回包的时刻，源更新时间未提供。',
      '在线仅表示近期收到心跳。整轮核对仅涵盖分时活动、预算执行和出价操作。商品表现和广告日报请看各自的接收时间。'));
    content.replaceChildren(...parts);
  }

  async function mount(target,opts){
    if(!target.isConnected||(opts.current&&!opts.current()))return;
    const shell=key(el('section','ap-pulse'),'root');
    sessions.set(target,shell);
    const active=()=>sessions.get(target)===shell&&shell.isConnected&&(!opts.current||opts.current());
    const headline=el('summary','ap-summary');
    const content=el('div','ap-body');
    const details=key(el('details','ap-details',headline,content),'details');
    const reload=button('reload','查看状态');
    const data=button('data','更新数据');
    const trigger=button('request','采集分时与出价',true);
    reload.title='只重新读取采集状态';
    data.title='重新读取本页已入库的数据';
    trigger.title='只读采集今日分时活动、预算执行和出价操作，不调整广告投放';
    const actions=el('div','ap-actions',reload);
    const message=key(el('div','ap-msg'),'message');
    message.setAttribute('role','status');
    shell.setAttribute('aria-label','领星分时与出价采集状态');
    shell.append(details,actions,message);
    target.replaceChildren(shell);
    headline.append(el('strong','','分时与出价'),'正在读取状态…');
    let busy=false,canSubmit=false;
    function controls(){
      actions.replaceChildren(reload);
      if(typeof opts.reloadData==='function')actions.append(data);
      if(canSubmit)actions.append(trigger);
      for(const b of [reload,data,trigger])b.disabled=busy;
      shell.setAttribute('aria-busy',String(busy));
    }
    async function run(type){
      if(!active()||busy||type==='request'&&!canSubmit)return;
      busy=true;
      controls();
      message.textContent=type==='request'?'正在提交只读采集请求…':'';
      try {
        if(type==='data'){
          await opts.reloadData();
          return;
        }
        const d=type==='request'?await opts.refreshAds():await opts.request('ads/capture-status',{});
        if(!active())return;
        if(!verify(d,opts))throw Error();
        canSubmit=opts.role==='admin'&&d.worker_online&&d.may_refresh&&!d.pending&&typeof opts.refreshAds==='function';
        render(d,headline,content);
        if(type==='request'){
          message.textContent=requests[d.request_state]||'未确认提交结果，请先查看状态。';
          canSubmit=false;
        }
      }catch{
        if(!active())return;
        canSubmit=false;
        if(type==='data'){
          message.textContent='更新数据失败，请重新读取。';
        }else{
          headline.replaceChildren(el('strong','','分时与出价'),key(tag('状态待核','warn'),'status'));
          content.replaceChildren(el('div','ap-note','未取得与本店及所选版本一致的采集状态。'));
          message.textContent=type==='request'?'提交结果未知，请先查看状态，避免重复提交。':'状态暂不可用，可重新查看。';
        }
      }finally{
        busy=false;
        if(active())controls();
      }
    }
    reload.onclick=()=>run('reload');
    data.onclick=()=>run('data');
    trigger.onclick=()=>run('request');
    return run('reload');
  }
  window.PilotAdPulse=Object.freeze({mount});
})();
