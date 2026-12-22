/* A receipt date belongs to one publication. Never ask the provider for a refresh here. */
(() => {
  'use strict';
  const feeds=[
    ['promotion','推广商品',[['report','推广商品日报']]],
    ['terms','用户搜索词',[['keyword','关键词'],['target','商品定向']]],
    ['placements','广告位',[['report','广告位日报']]],
    ['operations','操作日志',[['campaigns','活动'],['adGroups','广告组'],['productAds','推广商品'],
      ['keywords','关键词'],['targets','商品定向'],['negativeKeywords','否定关键词'],['negativeTargets','否定投放']]]
  ];
  const source={openapi:'OpenAPI',mcp:'MCP 历史',archive:'历史原件',unknown:'来源待核'};
  const state={captured:'已收',empty:'空表',missing:'缺回执',needs_close:'待闭日回执',unverified:'待核实'};
  const reasons={day_not_ready:'当日数据尚未就绪',today_excluded:'暂不支持当日查询',
    date_range:'日期范围错误',date_argument:'日期参数错误',permission:'权限不足',
    authentication:'认证失败',rate_limit:'请求频率受限',quota:'额度受限',parameter:'参数错误',
    unclassified:'原因待核实',conflicting:'返回原因不一致'};
  const has=(o,k)=>Object.hasOwn(o,k);
  const zone='America/Los_Angeles';
  const pacific=new Intl.DateTimeFormat('sv-SE',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const clock=t=>typeof t==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-0[78]:00$/.test(t)&&
    Number.isFinite(Date.parse(t))&&pacific.format(Date.parse(t))===t.slice(0,19).replace('T',' ');
  const text=t=>t.slice(0,19).replace('T',' '),short=t=>text(t).slice(5);
  const closed=(day,n)=>new Date(Date.parse(day)-n*86400000).toISOString().slice(0,10);
  const ok=x=>{if(!x)throw Error('unverified_receipts');};
  const el=(name,klass,...parts)=>{
    const e=document.createElement(name);
    if(klass)e.className=klass;
    e.append(...parts.flat().filter(x=>x!=null&&x!==false));
    return e;
  };
  const div=(klass,...xs)=>el('div',klass,...xs);
  const sub=(...xs)=>el('span','rs-sub',...xs);
  const chip=(value,kind)=>el('span','rs-state rs-'+kind,value);
  const button=(label,handler,klass='rs-btn')=>{
    const b=el('button',klass,label);
    b.type='button';b.onclick=handler;return b;
  };
  const actual=()=>window.PilotV5?.releaseContext?.();
  function valid(x){
    return x?.store_id==='GOTONOVO-US'&&x.stage==='preview'&&x.release_kind==='focus'&&
      window.RuiyiFocus?.release_kind==='focus'&&Number.isSafeInteger(x.release_id)&&
      x.release_id>1e9&&x.release_id<2e9&&clock(x.product_received_at)&&clock(x.published_at);
  }
  function verify(d,pin){
    ok(valid(pin)&&d?.store_id===pin.store_id&&d.release_id===pin.release_id&&d.stage===pin.stage&&
      d.release_kind==='focus'&&d.timezone===zone&&d.published_at===pin.published_at&&
      clock(d.server_time)&&Date.parse(d.server_time)>=Date.parse(d.published_at)&&
      d.child_count===28&&d.parent_count===4&&Array.isArray(d.days)&&d.days.length===3);
    const end=pin.operating_window.end_date;
    ok(end===d.published_at.slice(0,10));
    for(const [i,r] of d.days.entries()){
      const checkTime=t=>clock(t)&&Date.parse(t)<=Date.parse(d.published_at)&&
        (i===0?t.slice(0,10)===r.day:t.slice(0,10)>r.day);
      ok(r?.day===closed(end,i)&&r.intraday===(i===0)&&r.product?.rows===d.child_count&&
        has(source,r.product.source)&&checkTime(r.product.received_at)&&
        (i>0||r.product.received_at===pin.product_received_at&&(!pin.product_provider||pin.product_provider===r.product.source)));
      for(const [key,,fields] of feeds){
        const items=r.feeds?.[key];
        ok(Array.isArray(items)&&items.length===fields.length&&items.every((v,j)=>
          v?.part===fields[j][0]&&has(state,v.status)&&
          (['captured','empty'].includes(v.status)?checkTime(v.received_at):v.received_at===null)));
      }
    }
  }
  // A rejection is optional, and never substitutes for a successful receipt.
  // Nothing from its envelope is rendered except the approved fields below.
  function rejectedLogs(r,cutoff){
    const byPart=new Map();
    for(const item of r.feeds.operations){
      const v=item.rejection;
      if(!['missing','unverified','needs_close'].includes(item.status)||!v||v.code!==102||
        typeof v.reason!=='string'||!has(reasons,v.reason)||!Number.isSafeInteger(v.page)||
        v.page<1||v.page>1000000||!clock(v.at)||
        (r.intraday?v.at.slice(0,10)!==r.day:v.at.slice(0,10)<=r.day)||
        Date.parse(v.at)>Date.parse(cutoff))continue;
      byPart.set(item.part,{at:v.at,label:reasons[v.reason]+' · 第 '+v.page+' 页'});
    }
    const labels=new Set([...byPart.values()].map(v=>v.label));
    return {byPart,count:byPart.size,common:labels.size===1?[...labels][0]:null};
  }
  function receiptCell(items,rejected){
    const known=items.filter(i=>i.received_at);
    const empty=known.filter(i=>i.status==='empty').length;
    let label,kind;
    if(items.length===1){
      label=state[items[0].status];
      kind=empty?'empty':known.length?'good':'gap';
    }else{
      label='已收 '+known.length+' / '+items.length;
      if(empty)label+=' · 空 '+empty;
      kind=known.length!==items.length?'gap':empty===known.length?'empty':'good';
    }
    const latest=known.map(i=>i.received_at).sort((a,b)=>Date.parse(b)-Date.parse(a))[0];
    return el('td','',chip(label,kind),latest?sub(short(latest)):!rejected&&sub('—'),
      rejected>0&&el('span','rs-rejected-count',rejected+' 项返回 102'));
  }
  function table(d){
    const body=el('tbody');
    const titles=['业务日','商品表现',...feeds.map(([,title])=>'SP '+title),''];
    const grid=el('table','',el('thead','',el('tr','',titles.map(s=>el('th','',s)))),body);
    let expanded;
    for(const r of d.days){
      const id='rs-'+r.day;
      const detail=el('tr','rs-detail');
      detail.id=id;detail.hidden=true;
      const control=button('明细',()=>{
        const on=detail.hidden;
        if(expanded)expanded();
        if(on){
          detail.hidden=false;control.setAttribute('aria-expanded','true');control.textContent='收起';
          expanded=()=>{detail.hidden=true;control.setAttribute('aria-expanded','false');control.textContent='明细';expanded=null;};
        }
      },'rs-link');
      control.setAttribute('aria-expanded','false');
      control.setAttribute('aria-controls',id);
      control.setAttribute('aria-label',r.day+' 回执明细');
      const failures=rejectedLogs(r,d.published_at);
      const cells=feeds.map(([key])=>receiptCell(r.feeds[key],key==='operations'?failures.count:0));
      const row=el('tr','',
        el('th','',r.day,sub(r.intraday?'发布时盘中':'发布时可回补')),
        el('td','',chip(r.product.rows+' 款 · '+source[r.product.source],'product'),sub(short(r.product.received_at))),
        cells,el('td','',control));
      row.dataset.receiptDay=r.day;
      const inner=div('rs-parts',feeds.map(([key,label,names])=>div('rs-part',el('strong','',label),
        key==='operations'&&failures.count>0&&div('rs-rejection-note','领星返回 102 · ',
          failures.common||'按分项查看原因和页码'),
        names.map(([code,name],j)=>{
          const s=r.feeds[key][j];
          const rejected=key==='operations'&&failures.byPart.get(code);
          if(rejected){
            const t=el('time','rs-rejected-time','拒绝 '+short(rejected.at)+' '+rejected.at.slice(-6));
            t.dateTime=rejected.at;t.title='美西 '+text(rejected.at)+' '+rejected.at.slice(-6);
            return div('rs-line',el('span','',name),el('span','rs-problem',state[s.status]),t,
              !failures.common&&el('span','rs-rejected-reason',rejected.label));
          }
          const stamp=s.received_at?short(s.received_at)+' '+s.received_at.slice(-6):'—';
          return div('rs-line',el('span','',name),el('span',s.received_at?'':'rs-problem',state[s.status]),sub(stamp));
        }))));
      const data=el('td','',inner);data.colSpan=titles.length;detail.append(data);
      body.append(row,detail);
    }
    return grid;
  }
  function render(d,pin){
    const total=d.days.reduce((n,r)=>n+feeds.reduce((a,[k])=>a+r.feeds[k].length,0),0);
    const receipt=d.days.flatMap(r=>feeds.flatMap(([k])=>r.feeds[k]));
    const n=receipt.filter(v=>v.received_at).length,empty=receipt.filter(v=>v.status==='empty').length;
    const alert=n<total;
    const summary=div('rs-summary',div('',el('b','',pin.historyPinned?'历史版本':'本页版本'),
      el('strong','','F-'+(d.release_id-1e9))),div('',el('b','','商品表现'),el('strong','',d.child_count+' 款 × 3 天')),
      div('',el('b','','SP 每日分项覆盖'),el('strong',alert?'rs-problem':'',n+' / '+total)),
      div('',el('b','','其中空表分项'),el('strong','',String(empty))));
    const line=div('rs-caption',el('strong','','截至本版发布日的 3 天'),sub('每格显示该类已收回执的最晚接收时间'));
    return [summary,line,table(d),
      div('rs-foot',alert&&div('rs-problem','部分回执尚未核实。展开明细查看涉及的类型。'),
        div('','商品表现按试点范围核对。SP 每天核对 11 项，同一份跨日报表可覆盖多天。'),
        div('','SP 共用报表仅说明接收情况，不能据此判断某款商品有投放。'),
        div('','空表表示接口返回零行。缺回执、待核实和待闭日回执均不计为已收，金额不补零。'))];
  }
  function attach(){
    const node=document.getElementById('headerLastSync'),trigger=node?.parentElement;
    if(!trigger||trigger.dataset.receiptTrigger||!valid(actual()))return;
    trigger.dataset.receiptTrigger='1';
    trigger.setAttribute('role','button');trigger.tabIndex=0;
    trigger.setAttribute('aria-haspopup','dialog');
    trigger.setAttribute('aria-label','查看本版商品和广告收件情况');
    trigger.title='点击核对本版最近三天的商品和广告回执';
    const icon=node.nextElementSibling;
    if(icon?.textContent.trim()==='i'){icon.textContent='⌄';icon.setAttribute('aria-hidden','true');}
    function open(){
      const pin=actual();
      if(!valid(pin)||document.querySelector('.rs-dialog[open]'))return;
      const modal=el('dialog','rs-dialog'),content=div('rs-content');
      const title=el('h2','','商品和广告收件情况');
      modal.setAttribute('aria-label',title.textContent);
      const close=button('×',()=>modal.close(),'rs-close');
      close.setAttribute('aria-label','关闭收件情况');
      const head=div('rs-head',div('',title,sub('GOTONOVO-US · 美西时间　发布于 '+text(pin.published_at))),close);
      modal.append(head,content);
      let active;
      const check=()=>{
        const ctx=actual();
        if(!valid(ctx)||ctx.release_id!==pin.release_id||ctx.published_at!==pin.published_at||
          ctx.store_id!==pin.store_id||ctx.historyPinned!==pin.historyPinned||ctx.role!==pin.role){
          if(modal.open)modal.close();
          return false;
        }
        return modal.open;
      };
      const load=async()=>{
        if(!check())return;
        active?.abort();
        const ctl=active=new AbortController();
        content.setAttribute('aria-busy','true');
        const msg=div('rs-loading','正在核对本版回执…');msg.setAttribute('role','status');
        content.replaceChildren(msg);
        const timer=setTimeout(()=>ctl.abort(),20000);
        try{
          const q=new URLSearchParams({store_id:pin.store_id,release_id:pin.release_id});
          const reply=await fetch('/api/v2/sync/receipts?'+q,{cache:'no-store',credentials:'same-origin',redirect:'error',signal:ctl.signal});
          if(!reply.ok)throw reply.status;
          const d=await reply.json();
          if(!check()||ctl!==active)return;
          verify(d,pin);
          content.replaceChildren(...render(d,pin));
        }catch(e){
          if(!check()||ctl!==active)return;
          const message=e===409?'此版本已不可用，请关闭窗口并查看最新版本。':
            e===403?'无权查看该版本。':e===401?'登录已过期，请重新登录。':
            '无法核实本版的回执，请重新读取。';
          const notice=div('rs-loading',message,![401,403,409].includes(e)&&button('重新读取',load));
          notice.setAttribute('role','alert');content.replaceChildren(notice);
        }finally{
          clearTimeout(timer);
          if(ctl===active)content.removeAttribute('aria-busy');
        }
      };
      const changed=()=>check();
      window.addEventListener('pilot-v6-context',changed);
      modal.onclose=()=>{
        window.removeEventListener('pilot-v6-context',changed);active?.abort();modal.remove();
        if(trigger.isConnected)trigger.focus({preventScroll:true});
      };
      modal.onclick=e=>{if(e.target===modal)modal.close();};
      document.body.append(modal);
      modal.showModal();load();
    }
    trigger.addEventListener('click',open);
    trigger.addEventListener('keydown',e=>{
      if(e.key==='Enter'||e.key===' '){e.preventDefault();open();}
    });
  }
  window.addEventListener('pilot-v6-context',attach);
})();
