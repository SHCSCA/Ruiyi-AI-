/* Independent store-day evidence. Never alters the published overview metrics. */
(() => {
  'use strict';
  const sessions=new WeakMap();
  const names={SP:'ads_sp_cost',SB:'shared_ads_sb_cost',SBV:'shared_ads_sbv_cost',SD:'ads_sd_cost'};
  const labels={matched:'一致',different:'有差异',missing:'缺日报',pending:'指标待返回',
    partial:'部分回包',unsplit:'类型未拆分',empty:'无日报明细',unavailable:'金额不全'};
  const pt='America/Los_Angeles';
  const clock=new Intl.DateTimeFormat('en-CA',{timeZone:pt,year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  function check(ok){if(!ok)throw Error('inconsistent_cost_evidence');}
  function validTime(value,day){
    if(typeof value!=='string'||!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?-0[78]:00$/.test(value)||
       value.slice(0,10)<day||!Number.isFinite(Date.parse(value)))return false;
    const p=Object.fromEntries(clock.formatToParts(new Date(value)).map(x=>[x.type,x.value]));
    return value.slice(0,19)===p.year+'-'+p.month+'-'+p.day+'T'+p.hour+':'+p.minute+':'+p.second;
  }
  // Use a common integer scale, including sub-cent differences and trailing
  // zeros. Never pass currency strings through binary floating point.
  function amount(value){
    if(value===null)return null;
    check(typeof value==='string'&&/^-?\d{1,200}(?:\.\d{1,100})?$/.test(value));
    const [whole,fraction='']=value.split('.');
    return BigInt(whole+fraction.padEnd(100,'0'));
  }
  const scale=10n**100n;
  function dollars(n,signed=false){
    const sign=n<0n?'−':signed&&n>0n?'+':'';
    const a=n<0n?-n:n,whole=a/scale;
    const decimals=String(a%scale).padStart(100,'0').replace(/0+$/,'').padEnd(2,'0');
    return sign+'$'+whole.toLocaleString('en-US')+'.'+decimals;
  }
  function verify(data,pin){
    check(data&&typeof pin.store_id==='string'&&pin.store_id&&Number.isSafeInteger(pin.release_id)&&pin.release_id>0&&
      ['preview','verified'].includes(pin.stage)&&typeof pin.day==='string'&&/^\d{4}-\d\d-\d\d$/.test(pin.day)&&
      Number.isFinite(Date.parse(pin.day))&&new Date(pin.day).toISOString().slice(0,10)===pin.day&&
      ['store_id','release_id','stage','day','product_received_at'].every(k=>data[k]===pin[k])&&
      data.timezone===pt&&data.currency==='USD'&&data.scope==='store'&&validTime(data.product_received_at,pin.day)&&
      Array.isArray(data.channels)&&data.channels.length===4);
    for(const [i,channel] of Object.keys(names).entries()){
      const row=data.channels[i];
      check(row?.channel===channel&&typeof row.status==='string'&&Object.hasOwn(labels,row.status));
      const product=amount(row.product_cost),report=amount(row.report_cost),difference=amount(row.difference);
      check(product===amount(pin.ad_costs[names[channel]]));
      const status=row.status;
      if(channel==='SD'||status==='missing'){
        check(row.report_received_at===null&&report===null&&difference===null&&
          (channel!=='SD'||status==='unavailable'));
        continue;
      }
      check(validTime(row.report_received_at,pin.day));
      if(status==='matched'||status==='different'){
        check(product!==null&&report!==null&&difference===product-report&&(status==='matched')===(difference===0n));
      }else{
        check(difference===null);
        if(status==='unavailable')check(product===null||report===null);
        else if(status!=='partial'||channel!=='SP')check(report===null);
        if(status==='unsplit')check(channel!=='SP');
      }
    }
    const [,sb,video]=data.channels;
    check(sb.report_received_at===video.report_received_at);
    for(const state of ['missing','pending','partial','unsplit'])check((sb.status===state)===(video.status===state));
  }

  function el(tag,cls,...items){
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    node.append(...items.filter(v=>v!=null));
    return node;
  }
  function mark(node,key){node.setAttribute('data-cost-check',key);return node;}
  function money(value,signed=false){
    return value===null?'—':dollars(amount(value),signed);
  }
  function receipt(value,day,short=false){
    const text=value.slice(short?5:0,19).replace('T',' ');
    const node=el(short?'small':'span','',(value.startsWith(day)?'盘中 ':'')+text);
    node.title='美西接收 '+value.replace('T',' ');
    return node;
  }
  function todaySummary(rows){
    const different=rows.filter(r=>r.status==='different');
    const missing=rows.filter(r=>r.status!=='different'&&r.status!=='matched');
    if(missing.length){
      const known=different.map(r=>r.channel+' 差额 '+money(r.difference,true));
      const unknown=missing.map(r=>r.channel+' '+labels[r.status]);
      return {state:'incomplete',message:[...known,...unknown,'三渠道合计暂不可比'].join(' · ')};
    }
    if(!different.length)return {state:'matched',message:'三渠道花费与产品表现一致'};
    const total=k=>rows.reduce((sum,r)=>sum+amount(r[k]),0n);
    const product=total('product_cost'),report=total('report_cost');
    const comparison=product===report?'渠道差额相抵，合计差额 '+dollars(0n):
      '差额 '+dollars(product-report,true);
    return {state:'different',message:'产品表现 '+dollars(product)+' · 独立日报 '+dollars(report)+' · '+comparison};
  }
  function evidence(data,rows=data.channels){
    const table=mark(el('table','ov-cost-table'),'table');
    table.setAttribute('aria-label','全店各渠道广告费用核对，美元');
    const headers=['渠道','产品表现','独立日报','差额'];
    const body=el('tbody');
    table.append(el('thead','',el('tr','',...headers.map(t=>el('th','',t)))),body);
    for(const r of rows){
      const status=r.channel==='SD'?'无独立日报':labels[r.status];
      const name=el('th','',r.channel);
      name.setAttribute('scope','row');
      const row=el('tr','',name,el('td','',money(r.product_cost)),
        el('td','',money(r.report_cost),r.report_received_at&&receipt(r.report_received_at,data.day,true)),
        el('td','',money(r.difference,true),el('small','',status)));
      row.setAttribute('data-channel',r.channel);
      row.setAttribute('data-result',r.status);
      body.append(row);
    }
    const caption=el('div','ov-cost-caption','产品表现接收 ',receipt(data.product_received_at,data.day),
      el('span','','美西时间 · USD'));
    const different=rows.some(r=>r.status==='different');
    return [caption,table,
      el('p','ov-cost-note','差额按产品表现减独立日报计算。',different?'差异原因尚未核实。':null),
      el('p','ov-cost-note','总览采用领星产品表现，独立日报不参与 ACOS、TACOS、ROAS 计算。')];
  }

  function mount(host,opts){
    sessions.get(host)?.();
    const pin={store_id:opts.store_id,release_id:opts.release_id,stage:opts.stage,day:opts.day,
      product_received_at:opts.product_received_at,ad_costs:{...opts.ad_costs}};
    const today=opts.today===true;
    const result=el('span',today?'':'ov-cost-count');
    const toggle=mark(el('summary','',el('strong','',today?'盘中广告花费 · SP、SB、SBV':'核对独立广告日报'),result,
      el('span','ov-cost-day','全店 · '+pin.day)),'toggle');
    const content=mark(el('div','ov-cost-content'),'content');
    const details=mark(el('details','ov-cost-check',toggle,content),'root');
    host.replaceChildren(details);
    let state='idle',controller=null;
    const dialog=host.closest('dialog');
    const closed=()=>{if(!dialog.open)dispose();};
    const active=()=>sessions.get(host)===dispose&&details.isConnected&&opts.current();
    function dispose(){
      if(sessions.get(host)!==dispose)return;
      sessions.delete(host);
      controller?.abort();
      dialog?.removeEventListener('close',closed);
    }
    sessions.set(host,dispose);
    dialog?.addEventListener('close',closed);
    async function read(){
      if(!active()||state==='loading'||state==='done')return;
      const op=controller=new AbortController();
      state='loading';
      content.setAttribute('aria-busy','true');
      if(today)result.textContent='独立日报核对中…';
      const loading=el('div','ov-cost-caption','正在读取独立广告日报…');
      loading.setAttribute('role','status');
      content.replaceChildren(loading);
      try{
        const data=await opts.request(op.signal);
        if(op.signal.aborted||!active())return;
        verify(data,pin);
        if(today){
          const rows=data.channels.filter(r=>r.channel!=='SD');
          check(data.product_received_at.startsWith(pin.day)&&
            rows.every(r=>!r.report_received_at||r.report_received_at.startsWith(pin.day)));
          const info=todaySummary(rows);
          content.replaceChildren(...evidence(data,rows));
          result.textContent=info.message;
          result.className=info.state==='different'?'ov-cost-count':'';
          details.setAttribute('data-check-state',info.state);
        }else{
          const count=data.channels.filter(r=>r.status==='different').length;
          content.replaceChildren(...evidence(data));
          result.textContent=count?count+' 项有差异':'';
        }
        state='done';
      }catch{
        if(op.signal.aborted||!active())return;
        state='failed';
        opts.failed?.();
        if(today){
          result.textContent='独立日报未能核实，展开重试';
          details.setAttribute('data-check-state','unavailable');
        }
        const retry=mark(el('button','','重试'),'retry');
        retry.type='button';
        retry.onclick=()=>{if(state==='failed')read();};
        const error=el('div','ov-cost-error','未能核实本店当日的广告日报。',retry);
        error.setAttribute('role','alert');
        content.replaceChildren(error);
      }finally{
        if(controller===op){
          controller=null;
          if(!op.signal.aborted&&active())content.setAttribute('aria-busy','false');
        }
      }
    }
    details.ontoggle=()=>{if(details.open&&state==='idle')read();};
    if(today)requestAnimationFrame(()=>{if(state==='idle')read();});
    return dispose;
  }
  window.PilotAdCostCheck=Object.freeze({mount});
})();
