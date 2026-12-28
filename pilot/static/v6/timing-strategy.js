/* Only a click can load the selected campaign's verified history.
   A binding describes its observation date. No projected schedule. */
(() => {
  'use strict';
  const active=new WeakMap();
  const el=(tag,text,cls)=>{
    const node=document.createElement(tag);
    if(text)node.textContent=text;
    if(cls)node.className=cls;
    return node;
  };
  const check=value=>{if(!value)throw Error('invalid_strategy');};
  const fixed=value=>value.replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'').replace(/^0+(?=\d)/,'');

  function panel(data,q,card,template,pin,{money,instant,amount}){
    check(data&&Object.keys(q).every(k=>data[k]===q[k])&&data.stage===pin.stage&&
      data.published_at===pin.published_at&&data.observed_at===card.observed_at&&
      data.campaign_status===card.campaign_status&&data.daily_budget===card.daily_budget&&
      data.timezone==='America/Los_Angeles'&&data.currency==='USD'&&
      data.log_source==='lingxing-openapi'&&data.function_name==='TimingTactics'&&
      data.binding_source==='lingxing-mcp'&&Array.isArray(data.days)&&data.days.length<=7&&
      data.status===(data.days.length?'observed':'no_verified_changes'));
    const spec=data.applied_template;
    const expected={...card.template_fields,base_budget:card.base_budget};
    for(const k of ['name','status','template_type','is_valid','timezone','start_date','end_date'])
      expected[k]=template[k];
    check(Object.keys(expected).length===15&&Object.keys(spec).length===15&&
      Object.keys(expected).every(k=>expected[k]===spec[k]));
    const box=el('div');
    box.append(el('h4','美西分时预算 · '+q.observed_day+' 观测'+(card.campaign_status==='PAUSED'?' · 已暂停':'')),
      el('p','日预算 '+money(card.daily_budget)+'　模板基准 '+money(card.base_budget)+'　观测时间 '+card.observed_at.slice(11,19)));
    const patterns=new Map(),detail=el('details');
    detail.append(el('summary','查看 '+data.days.length+' 个日志日的实际变动'));
    let last;
    for(const day of data.days){
      check(day.day<=q.observed_day&&(!last||day.day<last)&&
        (!pin.operating_window?.start_date||day.day>=pin.operating_window.start_date)&&
        instant(day.received_at)&&Date.parse(day.received_at)<=Date.parse(pin.published_at)&&
        Array.isArray(day.events)&&day.events.length>0);
      last=day.day;
      let previous=-Infinity;
      for(const event of day.events){
        const {before,after,at}=event;
        check(instant(at)&&at.slice(0,10)===day.day&&Date.parse(at)>previous&&
          Date.parse(at)<=Date.parse(day.received_at)&&amount(before)&&amount(after)&&fixed(before)!==fixed(after));
        previous=Date.parse(at);
        const key=[at.slice(11,13),fixed(before),fixed(after)].join('/');
        if(!patterns.has(key))patterns.set(key,[]);
        patterns.get(key).push(at);
        detail.append(el('p',at.replace('T',' ')+'　'+money(before)+' → '+money(after)));
      }
    }
    check(Array.isArray(data.patterns)&&data.patterns.length===patterns.size);
    if(data.days.length){
      box.append(el('p','最近 '+data.days.length+' 个有分时改额记录的业务日'));
      for(const item of data.patterns){
        const {earliest,latest,before,after,days,count}=item;
        check(amount(before)&&amount(after));
        const key=[earliest.slice(0,2),fixed(before),fixed(after)].join('/');
        const stamps=patterns.get(key),minutes=stamps.map(v=>v.slice(11,16)).sort();
        check(minutes[0]===earliest&&minutes.at(-1)===latest&&stamps.length===count&&
          new Set(stamps.map(v=>v.slice(0,10))).size===days);
        patterns.delete(key);
        box.append(el('p',earliest+(latest===earliest?'':'–'+latest)+'　'+money(before)+' → '+money(after)+
          '　'+days+' 天，共 '+count+' 次'));
      }
      box.append(detail);
    }else box.append(el('p','暂无可核实的分时改额记录。'));
    box.append(el('p','仅列截至观测日该活动实测的预算变化。其他日期的操作不能证明当天绑定了此模板。'+
      '完整 7×24 计划、调幅上下限和失效回调尚未取得。','tr-sub'));
    return box;
  }

  function attach(row,pin,card,template,source,helpers){
    if(!source||!card.template_fields||!Object.hasOwn(card,'campaign_status'))return;
    const control=el('button','实测时段','tr-link tr-pattern');
    control.type='button';
    control.setAttribute('aria-expanded','false');
    row.lastElementChild.append(control);
    control.onclick=async()=>{
      if(!row.isConnected||!source.valid()||source.signal.aborted)return;
      const previous=active.get(source);
      previous?.close();
      if(previous?.control===control)return;
      const host=el('tr',null,'tr-history'),cell=el('td','正在核对分时操作…');
      cell.colSpan=row.cells.length;
      cell.setAttribute('aria-live','polite');
      cell.setAttribute('aria-busy','true');
      host.append(cell);row.after(host);
      const ctl=new AbortController();
      const close=()=>{
        ctl.abort();
        source.signal.removeEventListener('abort',close);
        control.setAttribute('aria-expanded','false');
        host.remove();
        if(active.get(source)?.control===control)active.delete(source);
      };
      source.signal.addEventListener('abort',close,{once:true});
      active.set(source,{control,close});
      control.setAttribute('aria-expanded','true');
      const current=()=>host.isConnected&&row.isConnected&&source.valid()&&!source.signal.aborted;
      const query={store_id:pin.store_id,release_id:pin.release_id,campaign_id:card.campaign_id,
        template_key:template.template_key,observed_day:card.observed_at.slice(0,10)};
      const timer=setTimeout(()=>ctl.abort(),40000);
      try{
        const res=await fetch('/api/v2/ads/timing-strategy?'+new URLSearchParams(query),
          {credentials:'same-origin',cache:'no-store',signal:ctl.signal,redirect:'error'});
        check(res.ok);
        const result=await res.json();
        if(current()&&!ctl.signal.aborted)cell.replaceChildren(panel(result,query,card,template,pin,helpers));
      }catch{
        if(current()){
          const retry=el('button','重新读取','tr-link');
          retry.type='button';
          retry.onclick=()=>{if(current()){close();control.focus({preventScroll:true});control.click();}};
          cell.replaceChildren('无法核实本版实测时段。',retry);
        }
      }finally{
        cell.setAttribute('aria-busy','false');
        clearTimeout(timer);
      }
    };
  }
  window.PilotTimingStrategy=Object.freeze({attach});
})();
