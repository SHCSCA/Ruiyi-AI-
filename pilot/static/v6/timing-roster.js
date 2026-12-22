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
  function verify(data,pin){
    const owner=membership(pin);
    const when=data.observed_day??pin.day;
    check(typeof when==='string'&&wall(when+' 12:00:00')&&when<=pin.day);
    check(same(data,pin)&&data.day===pin.day&&data.timezone===zone&&data.currency==='USD'&&
      data.basis==='observed_bindings'&&data.rule_definition===null&&Array.isArray(data.templates)&&
      (data.status==='ready'||data.status==='unavailable'&&!data.templates.length));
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

  function render(box,pin,data,select,campaignId){
    if(!data.templates.length){
      box.replaceChildren(div('tr-empty','本版暂无可核实的模板绑定记录，无法判断是否已启用分时预算。'));
      return;
    }
    // A campaign link is exact and product-scoped. Free-text search is not proof of a binding.
    const target=campaignId===undefined?null:data.templates.find(t=>
      t.campaigns.some(c=>c.campaign_id===campaignId&&matches(pin,c)));
    if(campaignId!==undefined&&!target){
      const reset=button('tr-link','查看全部',()=>render(box,pin,data,select));
      box.replaceChildren(div('tr-empty','本版无可核实绑定，无法确认当前商品的这条广告是否已启用分时预算。',reset));
      reset.focus({preventScroll:true});
      return;
    }
    const total=data.templates.reduce((n,t)=>n+t.campaigns.length,0);
    const summary=(templates,activities)=>templates+' 个模板 · '+activities+' 个活动';
    const rank=c=>c.campaign_id===campaignId?2:Number(matches(pin,c));
    const product=selected(pin.child_asin)||selected(pin.parent_asin);
    const input=el('input','tr-query');
    input.type='search';input.placeholder='模板名、活动名、活动 ID 或 ASIN';
    input.setAttribute('aria-label','搜索模板、活动或 ASIN');
    const tally=div('tr-tally');tally.setAttribute('aria-live','polite');
    const left=div('tr-left'),right=div('tr-right');
    right.id='tr-activities';
    const all=button('', '整个试点',()=>scope(false));
    const mine=button('', '当前商品',()=>scope(true));
    const tools=div('tr-tools',product&&div('tr-switch',all,mine),input,tally);
    const stage=div('tr-stage',left,right);
    const foot=div('tr-foot','仅显示已核实的模板绑定和观测时点预算。未取得完整分时排期，模板名称不能证明执行时段。');
    let focused=false;
    function scope(next){
      focused=next;
      all.setAttribute('aria-pressed',String(!next));mine.setAttribute('aria-pressed',String(next));
      update();
    }
    function update(){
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
        if(active)active.control.setAttribute('aria-expanded','false');
        if(active===g){
          active=null;right.replaceChildren(div('tr-empty','选择左侧模板查看应用活动。'));return;
        }
        active=g;g.control.setAttribute('aria-expanded','true');
        const {t,items}=g;
        const name=el('strong','',t.name||'未返回模板名称');
        name.title=name.textContent;
        const used=items.filter(c=>c.serving_status==='CAMPAIGN_OUT_OF_BUDGET').length;
        const countLabel=filtered?'当前匹配 '+items.length+' / 试点已核实 '+t.campaigns.length:'应用活动 '+items.length;
        const header=div('tr-detail',div('',name,sub('有效期 ',t.start_date,' 至 ',t.end_date,' · 美西')),
          div('tr-count',countLabel,used>0&&el('span','tr-spent',(filtered?'匹配中 ':'本模板 ')+used+' 个预算用尽')));
        right.replaceChildren(header,div('tr-scroll',table(items,pin,select,campaignId)));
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
      show(groups[0]);
    }
    input.addEventListener('input',update);
    input.addEventListener('keydown',e=>{
      if(e.key==='Escape'){e.preventDefault();box.closest('dialog').close();}
    });
    box.replaceChildren(tools,stage,foot);
    scope(false);input.focus({preventScroll:true});
  }

  function open({pin:source,origin,read,onSelect,campaignId}){
    if(document.querySelector('dialog.troster[open]'))return;
    const pin={...source},initial=live();
    const modal=el('dialog','troster');
    const content=div('tr-content');
    const close=button('tr-close','×',()=>modal.close());
    close.setAttribute('aria-label','关闭分时策略');
    const heading=el('h2','','分时策略',el('span','','SP 分时预算'));
    modal.setAttribute('aria-label','分时策略');
    const header=div('tr-head',heading,sub('本版观测日 ',pin.day,' · 美西 · F-'+(pin.release_id-1e9)),close);
    modal.append(header,content);
    let request,disposed=false;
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
    async function load(){
      if(!valid())return changed();
      request?.abort();
      const ctl=request=new AbortController();
      content.setAttribute('aria-busy','true');
      const loading=div('tr-empty','正在读取本版分时预算模板…');loading.setAttribute('role','status');
      content.replaceChildren(loading);
      const timer=setTimeout(()=>ctl.abort(),25000);
      try{
        membership(pin);
        const d=await read(ctl.signal);
        if(!valid()||ctl!==request)return;
        check(!ctl.signal.aborted);
        verify(d,pin);
        if(d.observed_day&&d.observed_day!==pin.day){
          header.querySelector('.tr-sub').textContent='历史观测 '+d.observed_day+' · 美西 · F-'+(pin.release_id-1e9)+' · 当日绑定可能已变更';
        }
        render(content,pin,d,choose,campaignId);
      }catch(e){
        if(!valid()||ctl!==request)return;
        const refresh=[401,403,409].includes(e?.status);
        const alert=div('tr-empty',refresh?'本版暂无访问权限，请关闭后核对当前版本。':'本版分时策略暂时无法核实。',
          !refresh&&button('tr-link','重新读取',load));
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
