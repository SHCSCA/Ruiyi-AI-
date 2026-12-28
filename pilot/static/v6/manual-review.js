/* A single administrator decision on a server-owned, release-pinned product job.
 * Only its opaque id survives closing the dialog. Never persist the token or data. */
(() => {
  'use strict';
  const api='/api/v2/product-review', dayMs=86400000;
  const validDay=x=>typeof x==='string'&&/^\d{4}-\d\d-\d\d$/.test(x)&&
    Number.isFinite(Date.parse(x))&&new Date(x).toISOString().slice(0,10)===x;
  const shift=(x,n)=>new Date(Date.parse(x)+n*dayMs).toISOString().slice(0,10);
  const days=(a,b)=>1+(Date.parse(b)-Date.parse(a))/dayMs;
  const release=x=>Number.isSafeInteger(x)&&x>1e9&&x<2e9;
  const edition=x=>'F-'+(x-1e9);
  const hash=x=>typeof x==='string'&&/^[a-f0-9]{64}$/.test(x);
  const asin=x=>typeof x==='string'&&/^[A-Z0-9]{10}$/.test(x);
  const check=ok=>{if(!ok)throw Error('review_binding');};
  const element=(tag,cls,...items)=>{
    const n=document.createElement(tag);
    if(cls)n.className=cls;
    n.append(...items.flat().filter(v=>v!==false&&v!=null));
    return n;
  };
  const box=(cls,...xs)=>element('div',cls,...xs),line=(...xs)=>box('mr-line',...xs);
  const small=(...xs)=>box('mr-sub',...xs),title=x=>element('strong','',x),gap=()=>box('mr-gap');
  const note=(s,warning=false)=>box(warning?'mr-note mr-warn':'mr-note',s);
  const button=(key,text,action,cls='')=>{
    const b=element('button',cls,text);b.type='button';b.dataset.mr=key;b.onclick=action;return b;
  };
  const fields={
    amount:'销售额',spend:'广告花费',ad_sales_amount:'广告销售额',order_items:'订单量',volume:'销量',
    ads_sp_cost:'SP 花费',ads_sd_cost:'SD 花费',shared_ads_sb_cost:'SB 分摊花费',shared_ads_sbv_cost:'SBV 分摊花费',
    acos:'ACOS',tacos:'TACOS',roas:'ROAS',clicks:'点击',impressions:'曝光',ad_order_quantity:'广告订单',
    ads_sales_volume_quantity:'广告销量',natural_orders:'自然订单',direct_ad_sales:'直接广告销售额',
    b2b_amount:'B2B 销售额',b2b_volume:'B2B 销量',b2b_order_items:'B2B 订单量',
    promotion_amount:'促销销售额',promotion_volume:'促销销量',promotion_order_items:'促销订单量',
    sessions_total:'会话数',sessions_browser:'浏览器会话数',sessions_mobile:'移动端会话数',
    page_views_total:'页面浏览量',page_views_browser:'浏览器浏览量',page_views_mobile:'移动端浏览量',
    unit_session_percentage:'商品会话转化率（原值）',volume_cvr:'销量转化率（原值）',
    ads_sp_sales:'SP 销售额',ads_sd_sales:'SD 销售额',shared_ads_sb_sales:'SB 分摊销售额',shared_ads_sbv_sales:'SBV 分摊销售额',
    ad_cvr:'广告转化率（原值）',ad_cpc:'广告 CPC',ad_ctr:'广告点击率（原值）',avg_customer_price:'客单价',seller_skus:'MSKU'
  };
  function formatted(k,x){
    if(k==='seller_skus'){
      check(Array.isArray(x)&&x.every(v=>typeof v==='string'&&v.trim())&&new Set(x).size===x.length);
      return x.length?x.join('、'):'无';
    }
    if(x===null)return '未返回';
    check((typeof x==='string'||Number.isSafeInteger(x))&&/^-?\d{1,70}(\.\d{1,70})?$/.test(String(x)));
    // Shift the decimal point in text. Differences beyond two places must stay visible.
    const s=String(x),percentage=k==='acos'||k==='tacos';
    const currency=/(amount|_cost|_sales|_price|_cpc)$/.test(k)||k==='spend';
    let [a,b='']=s.replace(/^-/,'').split('.');
    if(percentage){a+=b.padEnd(2,'0').slice(0,2);b=b.slice(2);}
    b=b.replace(/0+$/,'').padEnd(currency||percentage||k==='roas'?2:0,'0');
    return (s.startsWith('-')?'−':'')+(currency?'$':'')+BigInt(a).toLocaleString('en-US')+
      (b?'.'+b:'')+(percentage?'%':'');
  }
  // Only changes to the three totals contribute. Channel-level fields and
  // rolling dates must not be added a second time, or averaged into a ratio.
  function moneyChanges(rows){
    const parts=[];
    for(const k of ['amount','spend','ad_sales_amount']){
      const pairs=rows.filter(r=>Object.hasOwn(r.fields,k)).map(r=>r.fields[k]);
      if(!pairs.length)continue;
      if(pairs.some(pair=>pair.includes(null))){parts.push(fields[k]+'有缺值');continue;}
      const digits=Math.max(2,...pairs.flat().map(v=>String(v).split('.')[1]?.length||0));
      const units=v=>{
        const [whole,fraction='']=String(v).split('.');
        return BigInt(whole+fraction.padEnd(digits,'0'));
      };
      const diff=pairs.reduce((n,[a,b])=>n+units(b)-units(a),0n);
      const raw=String(diff<0n?-diff:diff).padStart(digits+1,'0');
      const text=raw.slice(0,-digits)+'.'+raw.slice(-digits);
      parts.push(fields[k]+' '+(diff<0n?'−':diff>0n?'+':'')+formatted(k,text));
    }
    return parts.join('　');
  }
  const states=['queued','running','preview','confirmed','applied','unchanged','cancelled','failed','expired'];
  const waiting=['queued','running','confirmed'];
  const pacific=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',
    day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const stamp=t=>t.slice(0,19).replace('T',' ');
  const receipt=t=>typeof t==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-0[78]:00$/.test(t)&&
    Number.isFinite(Date.parse(t))&&pacific.format(Date.parse(t))===stamp(t);
  function verify(d,s,expected){
    check(d&&hash(d.job_id)&&(!expected.job_id||d.job_id===expected.job_id)&&states.includes(d.state)&&
      d.parent_asin===s.parent_asin&&d.child_asin===s.child_asin&&release(d.base_release_id)&&
      (!expected.base_release_id||expected.base_release_id===d.base_release_id)&&
      validDay(d.first_day)&&validDay(d.last_day)&&d.first_day<=d.last_day&&d.last_day<s.today&&
      (!expected.first_day||d.first_day===expected.first_day&&d.last_day===expected.last_day)&&
      d.total_days===days(d.first_day,d.last_day)&&d.total_days<=365&&Number.isInteger(d.checked_days)&&
      d.checked_days>=0&&d.checked_days<=d.total_days&&Array.isArray(d.changes)&&
      d.changes.length<=d.checked_days*s.members.length);
    // A task can cross Pacific midnight while it is waiting for a review.
    // Only the exact leading dates already proved unchanged may age out.
    const editable=waiting.includes(d.state)||d.state==='preview';
    const hasClear=Object.hasOwn(d,'prior_unchanged_days');
    const clear=hasClear?d.prior_unchanged_days:0;
    if(editable){
      const aged=Math.min(d.total_days,Math.max(0,days(d.first_day,shift(s.today,-365))-1));
      check(d.first_day>=s.first&&d.last_day<=s.last&&d.base_release_id<=s.release_id&&
        Number.isInteger(clear)&&clear===aged&&clear<=3&&clear<=d.checked_days&&
        d.changes.length<=(d.checked_days-clear)*s.members.length);
    }else check(!hasClear);
    if(Object.hasOwn(d,'valid_until_pt')){
      const limit=d.valid_until_pt;
      check(editable&&typeof limit==='string'&&/^\d{4}-\d\d-\d\d (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(limit)&&
        validDay(limit.slice(0,10))&&limit.slice(0,10)>=s.today&&limit.slice(0,10)<=shift(s.today,3));
    }
    if(d.state==='preview')check(hash(d.token));
    if(d.state==='applied')check(release(d.result_release_id)&&d.result_release_id>d.base_release_id);
    if(['preview','confirmed','applied','unchanged'].includes(d.state)){
      check(d.checked_days===d.total_days&&(d.state==='unchanged')===(d.changes.length===0));
    }
    const seen=new Set(),times=new Map();
    const timed=d.changes.some(r=>r&&Object.hasOwn(r,'checked_at'));
    for(const r of d.changes){
      check(validDay(r?.day)&&r.day>=d.first_day&&r.day<=d.last_day&&(!editable||r.day>=s.min)&&
        s.members.includes(r.child_asin)&&
        typeof r.can_apply==='boolean'&&(!r.can_apply||r.day<=shift(s.today,-3))&&
        !seen.has(r.day+r.child_asin)&&r.fields&&typeof r.fields==='object'&&Object.keys(r.fields).length>0);
      seen.add(r.day+r.child_asin);
      if(timed){
        check(receipt(r.checked_at)&&r.day<r.checked_at.slice(0,10)&&
          (!r.can_apply||r.day<=shift(r.checked_at.slice(0,10),-3))&&
          (!times.has(r.day)||times.get(r.day)===r.checked_at));
        times.set(r.day,r.checked_at);
      }
      for(const [name,pair] of Object.entries(r.fields)){
        check(Object.hasOwn(fields,name)&&Array.isArray(pair)&&pair.length===2&&
          formatted(name,pair[0])!==formatted(name,pair[1]));
      }
    }
    return d;
  }
  const memory=new Map(),pending=new Map();
  const remember=(key,id)=>{
    if(id)memory.set(key,id);else memory.delete(key);
    try{if(id)sessionStorage.setItem(key,id);else sessionStorage.removeItem(key);}catch{}
  };
  function recall(key){
    if(memory.has(key))return memory.get(key);
    try{const id=sessionStorage.getItem(key);if(hash(id))return id;}catch{}
    return null;
  }
  async function request(s,kind,expected,body){
    const create=kind==='create',active=kind==='active',get=kind==='get'||active;
    if(!create&&!active)check(hash(expected.job_id));
    const path=api+(create?'':active?'/active/'+(s.parent_asin||s.child_asin):'/'+expected.job_id+(get?'':'/'+kind));
    const response=await fetch(path,{method:get?'GET':'POST',cache:'no-store',credentials:'same-origin',
      redirect:'error',referrerPolicy:'no-referrer',signal:AbortSignal.timeout(30000),
      ...(get?{}:{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});
    if(response.status===409&&response.headers?.get('X-Review-Conflict')==='stale-preview')throw 'stale';
    if(!response.ok)throw response.status;
    const payload=await response.json();
    if(active&&payload?.state==='none'){
      check(Object.keys(payload).length===1);
      return null;
    }
    const d=verify(payload,s,expected);
    if(active){
      check((waiting.includes(d.state)||d.state==='preview'||d.state==='expired')&&
        d.base_release_id<=s.release_id&&d.last_day<=s.last);
    }
    if(kind==='cancel')check(d.state==='cancelled');
    if(kind==='confirm')check(['confirmed','applied'].includes(d.state));
    // Polling an older, closed dialog must never resurrect its previous job.
    if(create)remember(s.key,d.job_id);
    return d;
  }
  function binding(opts){
    const f=window.RuiyiFocus,ctx=window.PilotV5?.releaseContext?.();
    check(ctx?.role==='admin'&&ctx.stage==='preview'&&ctx.store_id==='GOTONOVO-US'&&
      release(opts.release_id)&&ctx.release_id===opts.release_id&&f?.enabled&&f.release_kind==='focus'&&
      Array.isArray(f.parents)&&Array.isArray(f.children)&&validDay(opts.start_date)&&
      validDay(opts.end_date)&&opts.start_date<=opts.end_date);
    const p=opts.parent_asin??null,c=opts.child_asin??null;
    check((p===null)!==(c===null));
    const members=p!==null?f.pairs?.[p]:[c];
    check((p===null||asin(p)&&f.parents.includes(p))&&Array.isArray(members)&&members.length&&
      members.every(x=>asin(x)&&f.children.includes(x))&&new Set(members).size===members.length);
    const today=ctx.server_today,last=ctx.last_closed,first=ctx.operating_window?.start_date;
    check(validDay(today)&&validDay(first)&&validDay(last)&&last<today);
    const min=first>shift(today,-365)?first:shift(today,-365);
    check(min<=last);
    // The review trail shows a specific receipt. Its date may never be
    // silently clamped to another date or replaced by a remembered job.
    if(opts.exact_day)check(!!c&&!ctx.historyPinned&&ctx.operating_window.end_date===today&&
      opts.start_date===opts.end_date&&opts.start_date>=min&&opts.start_date<=last);
    const end=opts.end_date>last?last:opts.end_date<min?min:opts.end_date;
    const start=opts.start_date<min?min:opts.start_date>end?end:opts.start_date;
    return {parent_asin:p,child_asin:c,members:[...members],first,min,last,today,start,end,release_id:opts.release_id,
      clipped:start!==opts.start_date||end!==opts.end_date,
      key:'ruiyi.review.v1.'+ctx.store_id+'.'+(p?'parent.':'child.')+(p||c)};
  }
  let closePrevious=null;
  function open(opts){
    let s;
    try{s=binding(opts);}catch{return false;}
    closePrevious?.();
    const dialog=element('dialog','mr-dialog'),top=box('mr-top'),body=box('mr-body'),bar=box('mr-bar');
    dialog.setAttribute('aria-label','复核此商品');
    dialog.append(top,body,bar);
    let timer,serial=0;
    const close=()=>{
      ++serial;clearTimeout(timer);window.removeEventListener('pilot-v6-context',changed);
      if(dialog.open)dialog.close();
      dialog.remove();
      if(closePrevious===close)closePrevious=null;
    };
    const changed=()=>{
      try{
        const fresh=binding(opts);
        if(fresh.today!==s.today||fresh.key!==s.key)close();
      }catch{close();}
    };
    closePrevious=close;
    window.addEventListener('pilot-v6-context',changed);
    dialog.oncancel=e=>{e.preventDefault();close();};
    dialog.onclose=()=>{if(dialog.isConnected)close();};
    document.body.append(dialog);
    const label=s.parent_asin?'父体 '+s.parent_asin+' · '+s.members.length+' 个子体':'子体 '+s.child_asin;
    function step(index,...content){
      const steps=box('mr-steps');
      ['确认范围','逐日核对','查看差异'].forEach((name,i)=>{
        if(i)steps.append(element('hr'));
        const item=element('span',i===index?'on':i<index?'done':'',element('b','',i<index?'✓':i+1),name);
        if(index===i)item.setAttribute('aria-current','step');
        steps.append(item);
      });
      const x=button('close','×',close,'mr-close');x.setAttribute('aria-label','关闭复核窗口');
      top.replaceChildren(line(element('h2','','复核此商品'),element('span','mr-tag','管理员'),gap(),x),
        small('GOTONOVO-US · 美国站　/　'+label+'　/　美西时间'),steps);
      body.replaceChildren(...content);
      body.scrollTop=0;
    }
    const primary=(key,name,action)=>button(key,name,action,'mr-primary');
    const dismiss=()=>button('dismiss','关闭',close);
    const refresh=()=>primary('latest','刷新查看最新版本',()=>{
      const target=new URL(location.href);target.searchParams.delete('release_id');location.assign(target.href);
    });
    function select(preserve=false){
      clearTimeout(timer);if(preserve!==true)remember(s.key,null);
      const form=element('form','mr-panel'),choices=box('mr-choices'),summary=box('mr-note');
      const boundary=note('',true);
      boundary.dataset.mr='window';
      const since=element('input'),until=element('input');
      for(const el of [since,until]){
        el.type='date';el.required=true;el.min=s.min;el.max=s.last;
      }
      since.dataset.mr='start';until.dataset.mr='end';
      const submit=primary('create','开始复核',()=>form.requestSubmit());
      const status=small();
      status.setAttribute('role','status');
      const recover=button('recover','找回进行中的复核',async()=>{
        if(!form.isConnected||recover.disabled)return;
        const turn=++serial;
        recover.disabled=true;validate();
        status.textContent='正在查找当前账号的复核任务…';
        try{
          binding(opts);
          const d=await request(s,'active',{});
          if(turn!==serial||!dialog.open||!form.isConnected)return;
          binding(opts);
          if(!d){
            status.textContent='当前账号没有此商品进行中的复核，可以直接开始新复核。';
            return;
          }
          remember(s.key,d.job_id);
          show(d);
        }catch(error){
          if(turn!==serial||!dialog.open||!form.isConnected)return;
          failure(Number.isInteger(error)?error:0);
        }finally{
          if(turn===serial&&form.isConnected){recover.disabled=false;validate();}
        }
      });
      function validate(){
        const a=since.value,b=until.value;
        const ok=validDay(a)&&validDay(b)&&a>=s.min&&b<=s.last&&a<=b;
        boundary.hidden=true;
        submit.disabled=!ok||recover.disabled;
        for(const item of choices.children)item.setAttribute('aria-pressed',String(item.dataset.from===a&&item.dataset.to===b));
        if(!ok){summary.textContent='请选择 '+s.min+' 至 '+s.last+' 内的有效日期。';return;}
        const n=days(a,b),rolling=Math.max(0,days(a>shift(s.today,-2)?a:shift(s.today,-2),b));
        summary.textContent=n+' 个已结束日，共 '+(n*s.members.length)+' 条子体日记录。'+
          (rolling?'其中 '+rolling+' 天仍在滚动更新，仅供预览，不参与修订。':'确认后仅修订核实有差异的历史记录。');
        const expires=shift(a,366);
        if(expires<=shift(s.today,2)){
          boundary.textContent='若 '+a+' 尚未核实或有差异，任务最迟于美西 '+expires+
            ' 00:00:00 到期。最早日已核实无变化时可继续，任务最长有效 48 小时。';
          boundary.hidden=false;
        }
      }
      const dates=(a,b)=>{since.value=a;until.value=b;validate();};
      for(const [key,name,a,b] of [['period',opts.exact_day?'所选业务日':'当前区间',s.start,s.end],
        ['recent','近 60 天',shift(s.today,-60)>s.min?shift(s.today,-60):s.min,s.last],
        ['year','近一年',s.min,s.last]]){
        const option=button(key,name,()=>dates(a,b));option.dataset.from=a;option.dataset.to=b;
        option.disabled=a>b;choices.append(option);
      }
      since.oninput=until.oninput=validate;
      form.append(title('日期范围'),choices,line(element('label','','开始日期',since),element('label','','结束日期',until)),
        small('可选 '+s.min+' 至 '+s.last+'，不含美西今天。'+(s.clipped?'已将当前区间调整至可选范围。':'')),summary,boundary);
      const scope=box('mr-panel',title('复核对象'),small(label),
        box('mr-chips',s.members.map(v=>element('span','mr-tag',v))));
      step(0,scope,form,box('mr-panel',title('领星商品表现'),small('测试服按所选商品和日期逐日复核。可关闭窗口，稍后从同一商品继续查看。'),
        small('先预览差异，管理员确认后再修订。不修改广告投放设置或其他商品。'),
        line(recover,status)));
      dates(s.start,s.end);
      bar.replaceChildren(small('当前商品版本 '+edition(s.release_id)),gap(),dismiss(),submit);
      form.onsubmit=e=>{
        e.preventDefault();validate();if(submit.disabled||!form.isConnected)return;
        if(pending.has(s.key)){
          status.textContent='此商品的上次请求仍在处理中，请稍后找回任务。';
          return;
        }
        const {parent_asin,child_asin,release_id}=s;
        start('create',{base_release_id:release_id,first_day:since.value,last_day:until.value},
          {release_id,parent_asin,child_asin,start_date:since.value,end_date:until.value});
      };
    }
    function exportChanges(d,matching,confirming){
      const mode=confirming?'待确认修订':d.state==='applied'?'已发布复核':'复核预览';
      const lines=[['店铺','当前步骤','父 ASIN','子 ASIN','复核起始日','复核截止日','美西业务日','核对时刻（美西）',
        '基准版本','发布版本','字段','单位','原值','领星复核值','处理范围']];
      const unit=k=>k==='seller_skus'?'MSKU 列表':k==='acos'||k==='tacos'?'%':k==='roas'?'数值':
        /(amount|_cost|_sales|_price|_cpc)$/.test(k)||k==='spend'?'USD':'原值';
      const csvValue=(k,v)=>v===null?'':k==='seller_skus'?JSON.stringify(v):
        unit(k)==='%'?formatted(k,v).replace(/[,%]/g,'').replace('−','-'):String(v);
      for(const r of matching){
        const action=!r.can_apply?'仅预览':confirming?'将修订':d.state==='applied'?'已修订':'可修订';
        for(const k of Object.keys(fields)){
          if(!Object.hasOwn(r.fields,k))continue;
          const [a,b]=r.fields[k];
          lines.push(['GOTONOVO-US',mode,s.parent_asin,r.child_asin,d.first_day,d.last_day,r.day,
            r.checked_at,edition(d.base_release_id),d.state==='applied'?edition(d.result_release_id):'',
            fields[k],unit(k),csvValue(k,a),csvValue(k,b),action]);
        }
      }
      const cell=value=>{
        let text=String(value??'');
        if(/^[\s\u0000-\u001f]*[=+@-]/.test(text)&&!/^-[0-9]+(?:\.[0-9]+)?$/.test(text))text="'"+text;
        return '"'+text.replaceAll('"','""')+'"';
      };
      const csv=lines.map(row=>row.map(cell).join(',')).join('\r\n');
      const url=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));
      const a=element('a');a.href=url;
      a.download=mode+'-'+(s.parent_asin||s.child_asin)+'-'+d.first_day+'-'+d.last_day+'-'+edition(d.base_release_id)+'.csv';
      document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),2000);
    }
    function preview(d,confirming=false){
      const eligible=d.changes.filter(r=>r.can_apply);
      const count=new Set(eligible.map(r=>r.day)).size;
      const total=eligible.reduce((v,r)=>v+Object.keys(r.fields).length,0);
      const pending=d.changes.length-eligible.length;
      const summary=box('mr-panel',title(confirming?'确认修订所选商品？':d.state==='applied'?'修订已发布':'逐日差异'),
        small(range(d)),box('mr-stats',
          box('',small('有差异的子体日'),title(d.changes.length+' 条')),
          box('',small(d.state==='applied'?'已修订的历史日':'可修订的历史日'),title(count+' 天')),
          box('',small('仅预览的子体日'),title(pending+' 条'))));
      const amounts=moneyChanges(eligible);
      if(amounts)summary.append(box('mr-amounts','历史日净变化　'+amounts));
      const listed=confirming?eligible:d.changes;
      const panel=box('mr-panel'),filters=line(title(confirming?'本次修订明细':'差异明细'),gap());
      const child=element('select'),type=element('select');
      child.setAttribute('aria-label','筛选变动子体');type.setAttribute('aria-label','筛选修订范围');
      child.add(new Option('全部变动子体',''));
      for(const id of [...new Set(d.changes.map(r=>r.child_asin))].sort())child.add(new Option(id,id));
      type.add(new Option('全部差异',''));type.add(new Option('可修订','yes'));type.add(new Option('仅预览','no'));
      if(!confirming&&s.parent_asin)filters.append(child);
      if(!confirming&&pending)filters.append(type);
      const save=button('export',confirming?'导出全部待确认项':'导出筛选结果');
      filters.append(save);
      const table=element('table'),rows=element('tbody'),page=line();
      table.append(element('thead','',element('tr','',['美西日 / 子 ASIN','字段','原值','领星复核值','处理'].map(text=>element('th','',text)))),rows);
      const draw=(n=0)=>{
        const matching=listed.filter(r=>(!child.value||r.child_asin===child.value)&&
          (!type.value||r.can_apply===(type.value==='yes'))).sort((a,b)=>b.day.localeCompare(a.day));
        const prev=button('prev','上一页',()=>draw(n-1)),next=button('next','下一页',()=>draw(n+1));
        const size=10,pages=Math.max(1,Math.ceil(matching.length/size));
        save.disabled=!matching.length;
        save.onclick=()=>{
          if(!dialog.open||!save.isConnected||!matching.length)return;
          try{
            const current=binding(opts);
            if(current.today!==s.today||current.key!==s.key)return close();
            exportChanges(d,matching,confirming);
          }catch{save.textContent='重试导出';}
        };
        prev.disabled=n===0;next.disabled=n+1>=pages;
        page.replaceChildren(small((confirming?'本次共 ':'筛选后 ')+matching.length+' 条子体日'),gap(),
          ...(pages>1?[prev,small((n+1)+' / '+pages),next]:[]));
        rows.replaceChildren();
        if(table.parentElement)table.parentElement.scrollTop=0;
        for(const r of matching.slice(n*size,n*size+size)){
          const keys=Object.keys(fields).filter(k=>Object.hasOwn(r.fields,k));
          const cell=(...items)=>{const td=element('td','',...items);td.rowSpan=keys.length;return td;};
          keys.forEach((k,i)=>{
            const pair=r.fields[k];
            rows.append(element('tr',i?'':'mr-day',
              !i&&cell(title(r.day),small(r.child_asin),r.checked_at&&small('美西核对 ',stamp(r.checked_at),' ',r.checked_at.slice(-6))),
              element('td','',fields[k]),
              element('td','',formatted(k,pair[0])),element('td','mr-value',formatted(k,pair[1])),
              !i&&cell(element('span',r.can_apply?'mr-tag':'mr-sub',
                !r.can_apply?'仅预览':d.state==='applied'?'已修订':confirming?'将修订':'可修订'))));
          });
        }
        if(!matching.length){const td=element('td','','没有匹配的变动');td.colSpan=5;rows.append(element('tr','',td));}
      };
      child.onchange=type.onchange=()=>draw();draw();
      panel.append(filters,small(confirming?'已列出全部待提交的变化字段，金额单位 USD。':
        '金额单位 USD。仅列出变化字段，筛选只改变显示范围。'),box('mr-table',table),page);
      if(listed.some(r=>r.fields.natural_orders?.some(x=>String(x).startsWith('-')))){
        panel.append(small('自然订单沿用领星原值。出现负数时，请对照同日的总订单和广告归因订单。'));
      }
      if(pending&&!confirming)summary.append(note('最近两个已结束日继续滚动更新，标为「仅预览」的差异不会写入。'));
      const message=count+' 个历史日，'+eligible.length+' 条子体日记录，'+total+' 个字段。';
      if(confirming){
        summary.append(note(label+'。本次将提交全部可修订差异，共 '+message+'不含仅预览的日期，不修改其他商品或广告投放。',true));
        // Keep the final decision away from the first click's position.
        // A double click on “确认修订” must never approve the preview.
        summary.append(line(small('提交后无法取消。'),gap(),
          primary('apply','确认提交修订',()=>start('confirm',d,{token:d.token}))));
        step(2,summary,panel);
        bar.replaceChildren(button('back','返回核对',()=>preview(d)),gap());
      }else if(d.state==='applied'){
        summary.append(note('已发布至 '+edition(d.result_release_id)+'。刷新工作台可查看最新版本。'));
        step(2,summary,panel);
        bar.replaceChildren(button('again','重新复核',select),gap(),dismiss(),refresh());
      }else{
        step(2,summary,panel);
        bar.replaceChildren(small(count?'修订全部可修订记录，共 '+message:'本次仅供预览，没有可修订的历史日。'),gap(),
          button('cancel','取消复核',()=>start('cancel',d,{})),dismiss());
        if(count)bar.append(primary('confirm','确认修订',()=>preview(d,true)));
      }
    }
    function range(d){
      return d.first_day+' 至 '+d.last_day+' · '+d.total_days+' 天 · 基于 '+edition(d.base_release_id)+
        (d.valid_until_pt?' · 当前有效至美西 '+d.valid_until_pt:'')+
        (d.prior_unchanged_days?'。最早的 '+d.prior_unchanged_days+' 天已移出近一年，已核实无变化，不参与修订。':'');
    }
    function show(d){
      if(waiting.includes(d.state)){
        const progress=element('progress');progress.max=d.total_days;progress.value=d.checked_days;
        const submitted=d.state==='confirmed';
        const card=box('mr-panel',title(submitted?'已确认，等待发布':d.state==='queued'?'已加入复核队列':'正在逐日核对'),
          small(range(d)),progress,line('已核对 '+d.checked_days+' / '+d.total_days+' 天',gap(),
            title(Math.floor(100*d.checked_days/d.total_days)+'%')),
          note(submitted?'尚未发布，当前金额仍以原版本为准。':'测试服正在处理。关闭窗口后，可从此商品继续查看进度。'));
        card.setAttribute('role','status');
        step(submitted?2:1,card);
        bar.replaceChildren(button('poll','刷新进度',()=>start('get',d)),gap(),
          ...(!submitted?[button('cancel','取消复核',()=>start('cancel',d,{}))]:[]),dismiss());
        timer=setTimeout(()=>start('get',d),5000);
      }else if(d.state==='preview'||d.state==='applied')preview(d);
      else{
        const names={unchanged:'所选区间未发现差异',cancelled:'复核已取消',expired:'复核已过期',failed:'复核未完成'};
        const replaced=['expired','failed'].includes(d.state)&&d.reason==='manual_review_changed';
        const outside=d.state==='expired'&&d.reason==='manual_review_window';
        const newer=d.state==='expired'&&d.reason==='manual_review_superseded';
        const message=replaced?'原日期数据已换版或复核依据已变化，本次未修订。请基于最新版本重新复核。':
          outside?'未核实或有差异的日期已超出近一年范围。请重新选择日期并复核。':
          newer?'领星有更新的核对结果，旧预览已失效。请重新复核。':
          d.state==='failed'?'本次未修订。请检查当前版本和复核服务后重试。':'本次没有修改商品数据。';
        step(2,box('mr-panel',title(names[d.state]),small(range(d)),
          note(message,replaced||outside||newer||d.state==='failed')));
        bar.replaceChildren(gap(),dismiss(),...(replaced?[refresh()]:[]),primary('again','重新复核',select));
      }
    }

    function failure(status,id){
      const messages={401:'登录已失效，请重新登录。',403:'仅管理员可在指定试点商品中使用复核。',404:'找不到该复核任务，请重新发起。',
        stale:'复核依据已变化，旧预览不能提交。请刷新到最新版本后重新复核。',
        409:'版本或任务状态已变化，或同一商品已有任务。请刷新后再核对。',422:'商品、版本或日期不在允许范围内，请核对后重试。'};
      step(id?1:0,box('mr-panel',title('无法确认复核状态'),
        note(messages[status]||'复核服务或回执暂不可用。请稍后核对进度，系统不会自动重发操作。',true)));
      bar.replaceChildren(dismiss(),gap());
      if(id&&![401,403,404].includes(status))bar.append(button('retry','重新查询',()=>start('get',{job_id:id})));
      if((!id||status===404)&&![401,403].includes(status))bar.append(button('again','重新选择',select));
      if(status===409||status===401||status==='stale')bar.append(refresh());
    }
    async function start(kind,expected,bodyData){
      clearTimeout(timer);
      const turn=++serial;
      if(kind!=='get'||!body.childElementCount){
        step(kind==='confirm'?2:1,box('mr-panel',small(kind==='get'?'正在读取上次任务…':'正在提交请求…')));
        bar.replaceChildren(gap(),dismiss());
      }
      try{
        binding(opts);
        const promise=pending.get(s.key)||request(s,kind,expected,bodyData);
        if(kind!=='get')pending.set(s.key,promise);
        let d;
        try{d=await promise;}finally{if(pending.get(s.key)===promise)pending.delete(s.key);}
        if(turn!==serial||!dialog.open)return;
        binding(opts);
        show(d);
      }catch(error){
        if(turn!==serial||!dialog.open)return;
        const status=Number.isInteger(error)||error==='stale'?error:0;
        if([401,403,404].includes(status))remember(s.key,null);
        failure(status,expected.job_id);
      }
    }
    const id=recall(s.key);
    if(opts.exact_day)select(true);
    else if(id||pending.has(s.key))start('get',{job_id:id});else select();
    dialog.showModal();
    return true;
  }
  window.PilotManualReview=Object.freeze({open});
})();
