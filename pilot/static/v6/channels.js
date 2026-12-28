/* Product-channel evidence comes only from the pinned Lingxing ASIN report. */
(() => {
  'use strict';
  const labels={SP:'SP',SD:'SD',SB:'SB 分摊',SBV:'SBV 分摊'};
  const keys=Object.keys(labels);
  const costs=['ads_sp_cost','ads_sd_cost','shared_ads_sb_cost','shared_ads_sbv_cost'];
  const pieces=['cost','sales'];
  const el=(tag,cls,...xs)=>{
    const n=document.createElement(tag);
    if(cls)n.className=cls;
    n.append(...xs.flat().filter(x=>x!==undefined&&x!==null&&x!==false));
    return n;
  };
  const div=(cls,...xs)=>el('div',cls,...xs);
  const sub=(...xs)=>div('vp-sub',...xs);
  const bold=(...xs)=>el('strong','',...xs);
  const mark=(key,n)=>{n.dataset.ch=key;return n;};
  const button=(key,title,fn,cls='')=>{
    const b=mark(key,el('button',cls,title));b.type='button';b.onclick=fn;return b;
  };
  const requireValid=ok=>{if(!ok)throw Error('渠道数据与当前商品或所选日期不一致，请重新读取。');};
  const uint=n=>Number.isSafeInteger(n)&&n>=0;
  const scale=10n**24n;
  const cents=scale/100n;
  function value(v){
    if(v===null)return null;
    const x=typeof v==='string'&&/^(-?)(\d{1,54})(?:\.(\d{1,24}))?$/.exec(v);
    requireValid(x);
    return (x[1]?-1n:1n)*BigInt(x[2]+(x[3]||'').padEnd(24,'0'));
  }
  const sum=seq=>seq.includes(null)?null:seq.reduce((a,b)=>a+b,0n);
  const abs=x=>x<0n?-x:x;
  function round(a,b){
    return ((a<0n)!==(b<0n)?-1n:1n)*((2n*abs(a)+abs(b))/(2n*abs(b)));
  }
  const ratio=(a,b,m)=>a===null||b===null||b===0n?null:round(a*m*100n,b)*cents;
  const whole=new Intl.NumberFormat('en-US');
  const fmt=(v,prefix='$',suffix='')=>{
    if(v===null)return '—';
    const x=round(value(v),cents);
    return (x<0n?'−':'')+prefix+whole.format(abs(x)/100n)+'.'+String(abs(x)%100n).padStart(2,'0')+suffix;
  };
  const pacific=new Intl.DateTimeFormat('en-CA',{timeZone:'America/Los_Angeles',hourCycle:'h23',
    year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'});
  function stamp(t){
    if(typeof t!=='string'||!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-0[78]:00$/.test(t)||
       !Number.isFinite(Date.parse(t)))return false;
    const v=Object.fromEntries(pacific.formatToParts(new Date(t)).map(p=>[p.type,p.value]));
    return [v.year,v.month,v.day].join('-')+'T'+[v.hour,v.minute,v.second].join(':')===t.slice(0,19);
  }
  function validateAmounts(item,n){
    requireValid(item&&item.channels&&Object.keys(item.channels).length===4);
    for(const k of keys){
      const m=item.channels[k];
      requireValid(m);
      const cost=value(m.cost),sales=value(m.sales);
      requireValid(value(m.acos)===ratio(cost,sales,100n)&&value(m.roas)===ratio(sales,cost,1n));
    }
    for(const k of pieces){
      const x=item[k+'_check'],total=value(item[k]),parts=sum(keys.map(c=>value(item.channels[c][k])));
      const diff=total===null||parts===null?null:total-parts;
      requireValid(x&&uint(x.missing_rows)&&uint(x.different_rows)&&x.missing_rows+x.different_rows<=n&&
        x.status===(x.different_rows?'different':x.missing_rows?'missing':'matched')&&
        value(x.difference)===diff&&(diff===null)===(x.missing_rows>0));
      if(diff!==null)requireValid(diff!==0n?x.different_rows>0:x.different_rows!==1);
    }
  }
  function validate(data,{pin,scope,values,expectedChildren}){
    const n=(Date.parse(pin.end_date)-Date.parse(pin.start_date))/86400000+1;
    requireValid(data&&data.release_id===pin.release_id&&data.store_id===pin.store_id&&data.stage===pin.stage&&
      data.start_date===pin.start_date&&data.end_date===pin.end_date&&data.release_kind==='focus'&&
      data.currency==='USD'&&data.timezone==='America/Los_Angeles'&&data.source==='lingxing_product_asin'&&
      (data.parent_asin??null)===(scope.parent_asin??null)&&(data.child_asin??null)===(scope.child_asin??null)&&
      data.category===(scope.category||'ALL')&&data.child_count===expectedChildren&&
      uint(expectedChildren)&&expectedChildren>0&&(!scope.child_asin||expectedChildren===1)&&
      stamp(data.published_at)&&/^\d{4}-\d\d-\d\d$/.test(data.last_closed)&&
      (!pin.published_at||pin.published_at===data.published_at)&&(!pin.last_closed||pin.last_closed===data.last_closed)&&
      data.last_closed===new Date(Date.parse(data.published_at.slice(0,10))-86400000).toISOString().slice(0,10)&&
      pin.end_date<=data.published_at.slice(0,10)&&
      n>=1&&n<=365&&data.expected_days===n&&Array.isArray(data.days)&&data.days.length===n);
    const total=data.summary;
    validateAmounts(total,n*expectedChildren);
    const checks={cost:'spend',sales:'ad_sales_amount'};
    data.days.forEach((row,i)=>{
      requireValid(row.day===new Date(Date.parse(pin.start_date)+i*86400000).toISOString().slice(0,10)&&
        row.child_count===expectedChildren&&row.intraday===(row.day>data.last_closed)&&
        stamp(row.received_at)&&Date.parse(row.received_at)<=Date.parse(data.published_at)&&
        (row.intraday?row.received_at.slice(0,10)===row.day:row.received_at.slice(0,10)>row.day));
      validateAmounts(row,expectedChildren);
    });
    for(const k of pieces){
      requireValid(value(total[k])===value(values[checks[k]])&&
        value(total[k])===sum(data.days.map(d=>value(d[k]))));
      for(const code of keys)requireValid(value(total.channels[code][k])===sum(data.days.map(d=>value(d.channels[code][k]))));
      for(const prop of ['missing_rows','different_rows']){
        requireValid(total[k+'_check'][prop]===data.days.reduce((s,d)=>s+d[k+'_check'][prop],0));
      }
    }
    keys.forEach((c,i)=>requireValid(value(total.channels[c].cost)===value(values[costs[i]])));
  }
  function issues(r){
    return pieces.some(k=>r[k+'_check'].status!=='matched');
  }
  function reason(r){
    const out=[];
    for(const k of pieces){
      const x=r[k+'_check'],label=k==='cost'?'花费':'广告销售额';
      if(x.different_rows)out.push(label+'有 '+x.different_rows+' 个子体日不符'+
        (x.difference===null?'':value(x.difference)===0n?'，差额相抵':'，差额 '+fmt(x.difference)));
      if(x.missing_rows)out.push(label+'缺 '+x.missing_rows+' 个子体日');
    }
    return out.join(' · ');
  }
  function download(d,selected,rows){
    const codes=selected?[selected]:keys;
    const columns=['美西日期','范围','父 ASIN','子 ASIN','版本','美西采集时间','状态','商品广告花费 USD','商品广告销售额 USD',
      ...codes.flatMap(k=>['花费 USD','广告销售额 USD','ACOS %','ROAS'].map(s=>labels[k]+' '+s)),
      '花费核对','广告销售额核对'];
    const list=[columns];
    for(const r of rows){
      list.push([r.day,d.child_asin?'子体':'父体',d.parent_asin,d.child_asin,'F-'+(d.release_id-1000000000),r.received_at,
        r.intraday?'盘中':'已结束',r.cost,r.sales,...codes.flatMap(k=>{
          const m=r.channels[k];return [m.cost,m.sales,m.acos,m.roas];
        }),...pieces.map(p=>({matched:'一致',missing:'缺值',different:'差异'}[r[p+'_check'].status]))]);
    }
    saveSheet(list,['商品渠道',d.child_asin||d.parent_asin,d.start_date,d.end_date,selected||'全部']);
  }
  function saveSheet(list,name){
    const csv=list.map(row=>row.map(x=>{
      const s=x==null?'':String(x);
      return '"'+(/^[=+@\-\s]/.test(s)&&!/^-\d+(\.\d+)?$/.test(s)?"'":'')+s.replaceAll('"','""')+'"';
    }).join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));
    const a=el('a');a.href=url;
    a.download=name.join('-')+'.csv';
    a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);
  }
  function render(root,options,d){
    const total=d.summary;
    const shown=mark('rows',el('tbody')),heads=el('thead');
    const blank=div('ch-blank','当前筛选没有匹配日期。');
    const grid=div('ch-grid',el('table','',heads,shown),blank);
    const stats=div('ch-head',div('',sub('商品广告花费'),bold(fmt(total.cost))),
      div('',sub('商品广告归因销售额'),bold(fmt(total.sales))),
      div('ch-right',bold(d.expected_days+' 个美西日'),sub('领星商品表现 · '+d.child_count+' 个子体')));
    const overview=mark('summary',div('ch-overview',stats));
    const bands=div('ch-bands');
    const cards={};
    const line=(a,b)=>div('ch-line',el('span','',a),bold(b));
    let channel=null,page=1,filtered=[];
    const optionsList=[['all','全部日期'],['spend','有花费'],['sales','有广告销售额'],['no-sales','有花费无广告销售额'],['check','渠道与总额待核对']];
    const filter=mark('filter',el('select'));
    filter.setAttribute('aria-label','筛选美西日');
    optionsList.forEach(([k,name])=>filter.add(new Option(name,k)));
    filter.onchange=()=>change(1);
    const all=button('all','全部渠道',()=>pick(null),'ch-all');
    const exp=button('export','导出明细',()=>{if(options.current()&&filtered.length)download(d,channel,filtered);},'vp-soft');
    exp.title='导出当前渠道与条件下的全部匹配日期，一日一行';
    const caption=div('ch-caption'),counter=mark('counter',el('span',''));
    counter.setAttribute('aria-live','polite');
    const prev=button('prev','上一页',()=>change(page-1)),next=button('next','下一页',()=>change(page+1));
    const gap=div('ch-notice',reason(total));
    const hint=el('details','ch-help',el('summary','','渠道归因说明'),
      div('','SP、SD 使用商品对应金额。SB、SBV 使用领星分摊到商品的金额。费用和广告销售额均取商品表现，不叠加整场活动或独立广告日报。'),
      div('','渠道 ACOS 和 ROAS 按同一渠道原始金额合计后相除。分母为零或数据缺失时显示横线。明细按美西业务日展示，盘中数据可能变化。'),
      div('','花费与销售额分别按子体和日期核对。有差异时保留领星的商品总额，差额按商品减去四渠道合计计算。'));
    for(const [k,label] of Object.entries(labels)){
      const item=total.channels[k];
      const b=button('channel-'+k,'',()=>pick(channel===k?null:k),'ch-card ch-'+k);
      b.title='查看'+label+'逐日表现，再点一次返回全部渠道';
      b.append(div('ch-label',el('i'),bold(label)),el('span','ch-amount',fmt(item.cost)),
        line('广告销售额',fmt(item.sales)),div('ch-rates',line('ACOS',fmt(item.acos,'','%')),line('ROAS',fmt(item.roas,''))));
      cards[k]=b;bands.append(b);
    }
    overview.append(bands);
    const owner=div('ch-toolbar',bold('逐日表现'),all,filter,counter,div('ch-fill'),prev,next,exp);
    const panel=div('ch-panel',owner,caption,grid);
    const summaryNotice=issues(total)?gap:null;
    root.replaceChildren(overview,...(summaryNotice?[summaryNotice]:[]),panel,hint);
    const td=(...xs)=>el('td','',...xs);
    const pair=m=>td(bold(fmt(m.cost)),sub(fmt(m.sales)));
    const view=r=>channel?r.channels[channel]:r;
    function pick(k){
      channel=k;
      all.setAttribute('aria-pressed',String(!k));
      keys.forEach(code=>cards[code].setAttribute('aria-pressed',String(code===k)));
      change(1);
    }
    function change(p){
      if(!options.current())return;
      filtered=d.days.filter(r=>{
        const m=view(r);
        switch(filter.value){
          case 'spend':return value(m.cost)>0n;
          case 'sales':return value(m.sales)>0n;
          case 'no-sales':return value(m.cost)>0n&&value(m.sales)===0n;
          case 'check':return issues(r);
          default:return true;
        }
      }).reverse();
      const pages=Math.max(1,Math.ceil(filtered.length/31));
      page=Math.max(1,Math.min(p,pages));
      counter.textContent=filtered.length+' 天'+(pages>1?' · '+page+' / '+pages+' 页':'');
      prev.disabled=page<=1;next.disabled=page>=pages;
      prev.hidden=next.hidden=pages===1;exp.disabled=!filtered.length;
      caption.textContent=channel?labels[channel]+' · 渠道金额与比率':'全部渠道 · 上行广告花费，下行广告销售额';
      const columns=channel?['美西日期','广告花费','广告销售额','ACOS','ROAS','采集时间（美西）']:
        ['美西日期','商品合计',...Object.values(labels)];
      heads.replaceChildren(el('tr','',columns.map(h=>el('th','',h))));
      const body=filtered.slice((page-1)*31,page*31).map(r=>{
        const m=view(r),at=r.received_at.slice(0,19).replace('T',' ');
        const info=td(bold(r.day),r.intraday&&el('span','ch-now','盘中'),
          issues(r)?sub(reason(r)):!channel&&sub('采集 '+at.slice(5)));
        const cells=channel?[td(fmt(m.cost)),td(fmt(m.sales)),td(fmt(m.acos,'','%')),td(fmt(m.roas,'')),td(at)]:
          [pair(m),...keys.map(code=>pair(m.channels[code]))];
        const tr=el('tr',issues(r)?'ch-issue':'',info,cells);
        tr.title='美西采集 '+at+(issues(r)?' · '+reason(r):'');
        return tr;
      });
      shown.replaceChildren(...body);blank.hidden=!!body.length;
      grid.scrollTop=0;
    }
    pick(null);
  }
  // The publication and the independent ad snapshot have different clocks.
  // Only a second read of the exact same product ledger can extend the drawer.
  const boundFields=['store_id','release_id','stage','release_kind','published_at','currency','timezone',
    'start_date','end_date','parent_asin','child_asin','category','child_count','expected_days','last_closed'];
  // The two daily reports may use different providers on the same day.
  const commonSources={openapi:'OpenAPI',account:'MCP 共用'};
  const promoSources={...commonSources,targeted:'MCP 定向商品'};
  const termSources={...commonSources,group:'MCP 定向组'};
  const states={ready:'有明细',empty:'空回执',pending:'待指标',no_record:'无匹配',missing:'缺日报',intraday:'盘中'};
  function verifyCoverage(c,d){
    requireValid(c&&c.basis==='product_sp_coverage'&&boundFields.every(k=>Object.hasOwn(c,k)&&
      (c[k]??null)===(d[k]??null))&&typeof c.evidence_id==='string'&&/^[a-f0-9]{64}$/.test(c.evidence_id)&&
      typeof c.as_of==='string'&&/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\.\d{6}\+00:00$/.test(c.as_of)&&
      Date.parse(c.as_of)>=Date.parse(d.published_at)&&
      new Date(c.as_of).toISOString().slice(0,23)===c.as_of.slice(0,23)&&
      Array.isArray(c.days)&&c.days.length===d.days.length);
    const seen=(at,r)=>stamp(at)&&at.slice(0,10)>=r.day&&Date.parse(at)<=Date.parse(c.as_of);
    c.days.forEach((r,i)=>{
      const previous=d.days[i],s=r.promotion,t=r.terms;
      requireValid(r.day===previous.day&&r.received_at===previous.received_at&&r.intraday===previous.intraday&&
        s&&t&&s.children===d.child_count&&typeof s.status==='string'&&Object.hasOwn(states,s.status)&&
        ['compared','different','positive_missing'].every(k=>uint(s[k]))&&s.different<=s.compared&&
        s.compared+s.positive_missing<=s.children&&value(s.product_cost)===value(previous.channels.SP.cost));
      if(s.source===null)requireValid(s.received_at===null&&s.status==='missing'&&s.rows===null);
      else{
        requireValid(typeof s.source==='string'&&Object.hasOwn(promoSources,s.source)&&s.status!=='missing'&&
          uint(s.rows)&&seen(s.received_at,r));
        if(s.status!=='pending'){
          requireValid((s.status==='intraday')===(s.received_at.slice(0,10)===r.day)&&
            (s.status==='intraday'||(s.status==='ready')===(s.rows>0)));
        }
        if(s.source==='targeted')requireValid(s.status==='ready');
      }
      if(s.compared){
        requireValid(['ready','intraday'].includes(s.status)&&s.rows>=s.compared&&s.comparable_cost!==null&&
          s.report_cost!==null&&value(s.difference)===value(s.comparable_cost)-value(s.report_cost)&&
          (value(s.difference)!==0n?s.different>0:s.different!==1)&&
          (s.compared<s.children||value(s.comparable_cost)===value(s.product_cost)));
      }else requireValid(s.comparable_cost===null&&s.report_cost===null&&s.difference===null);
      if(Object.hasOwn(s,'changes')){
        const asins=new Set();
        requireValid(Array.isArray(s.changes)&&s.changes.length===s.different&&s.different>0);
        for(const x of s.changes){
          requireValid(x&&/^[A-Z0-9]{10}$/.test(x.child_asin)&&!asins.has(x.child_asin)&&
            (!c.child_asin||x.child_asin===c.child_asin)&&window.RuiyiFocus?.children?.includes(x.child_asin)&&
            value(x.product_cost)!=null&&value(x.report_cost)!=null&&value(x.difference)!==0n&&
            value(x.product_cost)-value(x.report_cost)===value(x.difference));
          asins.add(x.child_asin);
          if(Object.hasOwn(x,'previous')){
            const p=x.previous;
            requireValid(s.source==='openapi'&&r.intraday&&s.status==='intraday'&&p&&stamp(p.received_at)&&
              p.received_at.slice(0,10)===r.day&&Date.parse(p.received_at)<Date.parse(s.received_at)&&
              value(p.cost)!=null&&[p.clicks,p.current_clicks,p.changed_groups].every(uint)&&p.changed_groups<=s.rows&&
              (p.changed_groups||p.clicks===p.current_clicks&&value(p.cost)===value(x.report_cost)));
          }
        }
        requireValid(sum(s.changes.map(x=>value(x.difference)))===value(s.difference));
      }
      requireValid(['linked','with_rows','empty','no_match','missing'].every(k=>uint(t[k]))&&
        t.linked===t.with_rows+t.empty+t.no_match+t.missing&&typeof t.partial==='boolean'&&typeof t.intraday==='boolean');
      if(t.source===null)requireValid(t.rows===null&&t.received_at===null&&!t.intraday&&t.linked===t.missing);
      else{
        requireValid(typeof t.source==='string'&&Object.hasOwn(termSources,t.source)&&
          t.linked>t.missing&&uint(t.rows)&&t.rows>=t.with_rows&&
          !!t.rows===!!t.with_rows&&seen(t.received_at,r)&&t.intraday===(t.received_at.slice(0,10)===r.day));
        if(t.source==='group')requireValid(t.partial&&!t.intraday&&!t.no_match);
        else requireValid(!t.missing&&(!t.empty||t.empty===t.linked));
      }
      // These are account receipt facts only. Never turn them into a group
      // or a zero-row product result when there is no verified group link.
      if(Object.hasOwn(s,'account_empty')){
        requireValid(s.account_empty===true&&s.source==='openapi'&&s.rows===0&&s.compared===0&&
          s.status===(r.intraday?'intraday':'empty')&&!t.linked&&!t.partial&&t.source===null&&
          Date.parse(s.received_at)<=Date.parse(c.published_at));
      }
      if(Object.hasOwn(t,'account_receipt')){
        const a=t.account_receipt;
        requireValid(s.account_empty===true&&a&&a.source==='openapi'&&a.state==='empty'&&
          a.intraday===r.intraday&&[a.keyword_received_at,a.target_received_at,a.received_at].every(at=>
            seen(at,r)&&Date.parse(at)<=Date.parse(c.published_at)&&(at.slice(0,10)===r.day)===r.intraday)&&
          Date.parse(a.received_at)===Math.max(Date.parse(a.keyword_received_at),Date.parse(a.target_received_at)));
      }
    });
  }

  // Differences can be sub-cent, including opposite child differences with
  // an exact zero net amount. Never round the sign or infer a missing value.
  function moneyExact(v){
    if(v===null)return '—';
    const x=value(v),digits=(abs(x)%scale).toString().padStart(24,'0').replace(/0+$/,'').padEnd(2,'0');
    return (x<0n?'−':'')+'$'+whole.format(abs(x)/scale)+'.'+digits;
  }
  const subset=s=>s.compared>0&&s.compared<s.children;
  const live=r=>r.intraday||r.promotion.status==='intraday'||r.terms.intraday;
  const exactMatch=r=>r.promotion.compared===r.promotion.children&&!r.promotion.different&&
    !r.intraday&&r.promotion.status==='ready';
  function spendState(r){
    const s=r.promotion;
    if(s.different)return value(s.difference)===0n?'子体差额相抵':'花费有差异';
    if(s.positive_missing)return '正花费缺明细';
    if(s.account_empty)return '账户空回执';
    if(subset(s))return '仅可比小计';
    if(exactMatch(r))return '一致';
    if(s.compared)return '盘中可比';
    if(s.status==='ready')return '金额待核';
    return states[s.status];
  }
  function wordState(t){
    if(t.account_receipt)return '账户原词空回执';
    if(!t.linked)return t.partial?'来源组待核':'无已核关联组';
    const labels=[];
    if(t.with_rows)labels.push(t.with_rows+' 组有明细');
    if(t.missing)labels.push(t.missing+' 组缺回执');
    if(t.empty)labels.push(t.empty+' 组空回执');
    if(t.no_match)labels.push(t.no_match+' 组无匹配');
    return labels.join(' · ');
  }
  function downloadCoverage(c,rows){
    const expanded=rows.some(r=>r.promotion.changes?.length);
    const accounts=rows.some(r=>r.promotion.account_empty);
    const list=[['美西业务日','店铺','父 ASIN','子 ASIN','品类','商品版本','商品状态','商品接收时间（美西）',
      '商品 SP 花费 USD','推广日报来源','推广日报状态','推广日报接收时间（美西）','本商品推广行数','子体数',
      '可比子体数','正花费缺明细子体数','差异子体数','商品可比花费 USD','日报可比花费 USD',
      '差额（商品减日报）USD','SP 核对','搜索词来源','搜索词最近接收时间（美西）','原词盘中','仅已核范围',
      '已核关联组数','有原词明细组数','明确空回执组数','无匹配组数','缺原词回执组数','已核原词明细行数',
      '原词回执',...(expanded?['差异子体（商品 SP / 推广日报 / 差额，USD）','同日上次推广日报（美西时刻 / USD / 点击变化）']:[]),
      ...(accounts?['推广日报账户空回执','账户原词回执','关键词原词接收时间（美西）','商品定位原词接收时间（美西）']:[]),
      '查询开始美西日','查询截止美西日','查询时点（UTC）','证据标识']];
    const yes=v=>v?'是':'否';
    for(const r of rows){
      const s=r.promotion,t=r.terms;
      list.push([r.day,c.store_id,c.parent_asin,c.child_asin,c.category,c.release_id,r.intraday?'盘中':'已结束',
        r.received_at,s.product_cost,promoSources[s.source],states[s.status],s.received_at,s.rows,s.children,
        s.compared,s.positive_missing,s.different,s.comparable_cost,s.report_cost,s.difference,spendState(r),
        termSources[t.source],t.received_at,t.source?yes(t.intraday):null,yes(t.partial),t.linked,t.with_rows,
        t.empty,t.no_match,t.missing,t.rows,wordState(t),...(expanded?[
          (s.changes||[]).map(x=>[x.child_asin,x.product_cost,x.report_cost,x.difference].join(' / ')).join('；'),
          (s.changes||[]).filter(x=>x.previous).map(x=>[x.child_asin,x.previous.received_at,x.previous.cost,
            x.previous.clicks+' → '+x.previous.current_clicks].join(' / ')).join('；')
        ]:[]),...(accounts?[s.account_empty?'OpenAPI · 空回执':null,
          t.account_receipt?'OpenAPI · 两份均空':s.account_empty?'待核实':null,
          t.account_receipt?.keyword_received_at,t.account_receipt?.target_received_at]:[]),
        c.start_date,c.end_date,c.as_of,"'"+c.evidence_id]);
    }
    saveSheet(list,['逐日覆盖',c.child_asin||c.parent_asin,c.start_date,c.end_date,c.evidence_id.slice(0,12)]);
  }

  function renderCoverage(node,c,active){
    const all=c.days.slice().reverse();
    const choices=[
      ['all','全部日期',()=>true],
      ['different','SP 花费差异',r=>r.promotion.different>0],
      ['positive-missing','正花费缺明细',r=>r.promotion.positive_missing>0],
      ['terms-missing','缺原词回执',r=>r.terms.missing>0],
      ['terms-empty','原词空回执',r=>r.terms.empty>0||!!r.terms.account_receipt],
      ['terms-account-empty','账户原词空回执',r=>!!r.terms.account_receipt],
      ['terms-unmatched','原词无匹配',r=>r.terms.no_match>0],
      ['terms-partial','原词仅已核范围',r=>r.terms.partial],
      ['terms-unlinked','无已核关联组',r=>!r.terms.linked],
      ['subset','SP 仅可比小计',r=>subset(r.promotion)],
      ['missing','SP 缺日报',r=>r.promotion.status==='missing'],
      ['empty','SP 空回执',r=>r.promotion.status==='empty'||!!r.promotion.account_empty],
      ['unmatched','SP 无匹配',r=>r.promotion.status==='no_record'],
      ['pending','SP 待指标',r=>r.promotion.status==='pending'],
      ['matched','SP 已结束且一致',exactMatch],
      ['intraday','含盘中回执',live]
    ];
    const filter=mark('coverage-filter',el('select'));
    filter.setAttribute('aria-label','筛选逐日覆盖状态');
    const summary=mark('coverage-summary',div('ch-gauges'));
    const buttons=new Map();
    const filters=new Map();
    for(const [key,name,predicate] of choices){
      const count=all.filter(predicate).length;
      filter.add(new Option(name+' · '+count+' 天',key));
      filters.set(key,predicate);
      if(buttons.size>=5)continue;
      const b=button('coverage-'+key,'',()=>{
        if(!active())return;
        filter.value=filter.value===key?'all':key;
        draw(1);
      },'ch-gauge');
      b.append(sub(name),bold(String(count)),el('span','',' 天'));
      b.classList.toggle('ch-flag',count>0&&key!=='all');
      buttons.set(key,b);
      summary.append(b);
    }
    const counter=mark('coverage-counter',el('span','ch-counter'));
    counter.setAttribute('aria-live','polite');
    const prev=button('coverage-prev','上一页',()=>draw(page-1));
    const next=button('coverage-next','下一页',()=>draw(page+1));
    const exp=button('coverage-export','导出匹配日',()=>{
      if(!active()||exp.disabled||!filtered.length)return;
      error.textContent='';
      try{downloadCoverage(c,filtered);}catch{error.textContent='导出失败，请重新打开渠道明细。';}
    },'vp-soft');
    exp.title='导出当前筛选的全部匹配日期，每天一行，保留回执时点和证据标识。';
    const label=div('ch-toolbar',filter,counter,div('ch-fill'),prev,next,exp);
    const note=div('ch-caption','金额为 USD，差额按相同子体的商品 SP 花费减推广日报花费计算。各项天数可重叠。');
    const head=el('thead','',el('tr','',['美西业务日','商品 SP 花费','推广日报花费','可比差额','SP 核对','搜索词回执']
      .map(k=>el('th','',k))));
    const rows=mark('coverage-rows',el('tbody'));
    const blank=mark('coverage-empty',div('ch-blank','当前筛选没有匹配日期。'));
    const grid=div('ch-grid ch-coverage-grid',el('table','',head,rows),blank);
    const error=el('span','ch-csv-error');
    error.setAttribute('role','alert');
    const help=mark('coverage-proof',el('details','ch-help',
      el('summary','','统计说明与查询时点'),
      div('','商品金额按本版领星商品表现展示。父体只有部分子体可比时，日报和差额只取双方有金额的子体。正花费缺明细指商品 SP 有花费、日报未提供该子体的金额。'),
      div('','原词只核对已确认关联的广告组。空回执表示查询未返回明细，无匹配表示共用报表有记录但未匹配本组，缺回执和横线均不补零。'),
      all.some(r=>r.promotion.account_empty)&&div('','账户原词空回执表示关键词和商品定位两份 OpenAPI 报表在采集时均为空。没有已核关联组，商品原词行数留空。'),
      div('','接收时间按美西时间显示。查询时点（UTC） ',c.as_of),div('','证据标识 ',c.evidence_id)));
    let page=1,filtered=[];
    const cell=(...parts)=>el('td','',...parts);
    const dateTime=t=>t?t.slice(5,19).replace('T',' '):'';
    function line(r){
      const s=r.promotion,t=r.terms;
      const changed=s.different>0;
      const matched=exactMatch(r);
      const gap=s.positive_missing>0;
      const timePart=(label,at)=>at?sub(label,dateTime(at)):null;
      const spNotes=[];
      if(s.children>1&&s.different)spNotes.push(s.different+' 款有差异');
      if(s.children>1&&gap)spNotes.push(s.positive_missing+' 款缺明细');
      if(subset(s))spNotes.push(s.compared+'/'+s.children+' 款可比');
      const account=t.account_receipt;
      const wordNotes=account?['OpenAPI','无已核关联组',...(account.intraday?['盘中']:[])]:
        [t.source&&termSources[t.source],t.with_rows&&t.rows+' 行',t.partial&&'仅已核范围',
        t.intraday&&'盘中',s.account_empty&&'账户原词回执待核实'].filter(Boolean);
      const state=el('span','vp-chip '+(changed||gap?'vp-warn':matched?'vp-green':''),spendState(r));
      const date=cell(bold(r.day),r.intraday&&el('span','ch-now','盘中'),timePart('商品 ',r.received_at));
      const report=cell(bold(moneyExact(s.report_cost)),
        sub([promoSources[s.source],subset(s)?'可比小计':states[s.status]].filter(Boolean).join(' · ')),
        timePart('',s.received_at));
      const word=cell(bold(wordState(t)),wordNotes.length?sub(wordNotes.join(' · ')):null,
        timePart(account?'最近 ':'',account?.received_at||t.received_at));
      for(const [node,at] of [[date,r.received_at],[report,s.received_at],[word,t.received_at]]){
        if(at)node.title='美西接收 '+at.replace('T',' ');
      }
      if(account)word.title='关键词 '+dateTime(account.keyword_received_at)+' 美西\n商品定位 '+dateTime(account.target_received_at)+' 美西';
      if(t.missing)word.className='ch-terms-gap';
      const diff=cell(bold(moneyExact(s.difference)),subset(s)&&sub('仅可比小计'));
      if(changed)diff.className='ch-difference';
      const product=cell(bold(moneyExact(s.product_cost)),subset(s)&&sub('可比 ',moneyExact(s.comparable_cost)));
      const status=cell(state,spNotes.length?sub(spNotes.join(' · ')):null);
      const tr=el('tr','',date,product,report,diff,status,word);
      if(!s.changes?.length)return tr;
      const expand=button('changes','查看差异',()=>{
        if(!active())return;
        detail.hidden=!detail.hidden;
        expand.textContent=detail.hidden?'查看差异':'收起差异';
        expand.setAttribute('aria-expanded',String(!detail.hidden));
      },'ch-diff-action');
      expand.setAttribute('aria-label',r.day+' 差异明细');expand.setAttribute('aria-expanded','false');
      status.replaceChildren(expand,...(spNotes.length?[sub(spNotes.join(' · '))]:[]));
      if(value(s.difference)===0n)status.append(sub('子体差额相抵'));
      const parts=s.changes.map(x=>{
        const p=x.previous;
        return div('ch-diff-row',bold(x.child_asin),
          div('',sub('商品 SP'),bold(moneyExact(x.product_cost))),
          div('',sub('推广日报'),bold(moneyExact(x.report_cost))),
          div('ch-diff-net',sub('商品减日报'),bold(moneyExact(x.difference))),
          p?div('',sub('同日上次推广日报 · '+p.received_at.slice(11,19)+' 美西'),
            moneyExact(p.cost)+' · 点击 '+p.clicks+' → '+p.current_clicks+' · '+p.changed_groups+' 个组有变化'):
            sub('暂无同日、同投放范围的上一份可比回执'));
      });
      const content=cell(div('ch-diff-list',...parts,sub('两份报表独立接收，差异不改写商品指标。上次记录仅用于对照。')));
      content.colSpan=6;
      const detail=mark('change-detail',el('tr','ch-diff-detail',content));detail.hidden=true;
      return [tr,detail];
    }
    function draw(wanted,initial=false){
      if(!initial&&!active())return;
      filtered=all.filter(filters.get(filter.value));
      const pages=Math.max(1,Math.ceil(filtered.length/31));
      page=Math.max(1,Math.min(wanted,pages));
      for(const [k,b] of buttons)b.setAttribute('aria-pressed',String(k===filter.value));
      prev.hidden=next.hidden=pages===1;
      prev.disabled=page<=1;next.disabled=page>=pages;
      counter.textContent=filtered.length+' 天'+(pages>1?' · '+page+' / '+pages+' 页':'');
      exp.disabled=!filtered.length;
      exp.textContent='导出匹配日（'+filtered.length+'）';
      error.textContent='';
      rows.replaceChildren(...filtered.slice((page-1)*31,page*31).flatMap(line));
      blank.hidden=!!filtered.length;
      grid.scrollTop=0;
    }
    filter.onchange=()=>draw(1);
    node.replaceChildren(summary,div('ch-panel',label,note,error,grid),help);
    draw(1,true);
  }

  const reportSources={brand:{id:41,name:'品牌分摊参考 · SB + SBV',short:'SB + SBV 分摊'},sd:{id:21,name:'SD 展示广告',short:'SD'}};
  const reportStates={different:'金额不同',partial:'部分可比',missing:'未采集',unverified:'原件待核',
    empty:'原件为空',no_match:'无匹配',matched:'金额相同',intraday:'盘中'};
  const brandNote='商品分摊依赖领星费用设置。广告模块分摊只作对照，不计为商品数据错误，也不替换商品表现。';
  const sdNote='按 SD 推广商品日报单独列示花费、归因销售额与订单，仅对照已匹配的商品明细。';
  const finalReport=r=>r.status==='matched'||r.status==='different';
  const offsetting=r=>r.status==='different'&&value(r.cost_difference)===0n&&value(r.sales_difference)===0n;
  // Bind the added ledger to the *publication*, not to the later SP query clock.
  // This source resolves SB and SBV together. It cannot validate either alone.
  function reportRows(c,d){
    const reports=c.channel_reports;
    requireValid(reports&&reports.source==='lingxing-openapi'&&reports.through===c.published_at&&
      typeof reports.evidence_id==='string'&&/^[a-f0-9]{64}$/.test(reports.evidence_id)&&
      Array.isArray(reports.days)&&reports.days.length===c.expected_days);
    const rows=[];
    for(let i=d.days.length-1;i>=0;i--){
      const source=reports.days[i],product=d.days[i];
      requireValid(source?.day===product.day);
      for(const [key,{id}] of Object.entries(reportSources)){
        const x=source[key];
        requireValid(x?.endpoint_id===id&&typeof x.status==='string'&&Object.hasOwn(reportStates,x.status)&&
          x.basis===(key==='brand'?'allocation_reference':'product_ad')&&
          x.children===d.child_count&&[x.matched_children,x.compared,x.different].every(uint)&&
          x.different<=x.compared&&x.compared<=x.matched_children&&x.matched_children<=x.children);
        for(const k of pieces){
          const channels=key==='brand'?['SB','SBV']:['SD'];
          const total=sum(channels.map(t=>value(product.channels[t][k])));
          requireValid(total===value(x['product_'+k]));
          if(finalReport(x))requireValid(total!==null&&x[k]!==null&&value(x[k+'_difference'])===total-value(x[k]));
          else requireValid(x[k+'_difference']===null);
        }
        if(['missing','unverified'].includes(x.status)){
          requireValid(x.received_at===null&&x.rows===null&&x.intraday===false);
        }else{
          requireValid(stamp(x.received_at)&&uint(x.rows)&&x.received_at.slice(0,10)>=source.day&&
            Date.parse(x.received_at)<=Date.parse(reports.through)&&
            x.intraday===(product.intraday||x.received_at.slice(0,10)===source.day)&&
            (x.rows===0)===['empty','no_match'].includes(x.status));
        }
        if(x.rows){
          requireValid(x.rows>=x.matched_children&&x.matched_children>0&&
            [x.cost,x.sales,x.orders].every(v=>v!==null&&value(v)>=0n)&&
            x.status===(x.compared<x.children?'partial':x.intraday?'intraday':x.different?'different':'matched'));
          // Only brand allocations carry fractional orders. Keep original
          // decimal strings for display/export, including explicit SD zeros.
          if(key==='sd')requireValid(/^\d+(?:\.0+)?$/.test(x.orders));
          if(x.product_cost!==null&&x.product_sales!==null)requireValid(x.compared===x.matched_children);
          else requireValid(x.compared<x.children);
          if(finalReport(x)){
            const diff=value(x.cost_difference)!==0n||value(x.sales_difference)!==0n;
            requireValid(diff?x.different>0:x.different!==1);
          }
        }else requireValid(!x.matched_children&&x.cost===null&&x.sales===null&&x.orders===null);
        rows.push({...x,key,day:source.day,product_at:product.received_at,product_live:product.intraday});
      }
    }
    return rows;
  }

  function downloadReports(c,rows,source,filter){
    const r=c.channel_reports;
    const list=[['美西业务日','渠道','日报来源','接口编号','对照状态','日报盘中回执','商品花费 USD','商品归因销售额 USD',
      '日报花费 USD','日报归因销售额 USD','日报订单','花费账面差额（商品减日报）USD','归因销售额账面差额（商品减日报）USD',
      '子体数','匹配子体数','可比子体数','原值不同的子体数','已匹配明细行数','商品接收时间（美西）','日报接收时间（美西）','口径说明',
      '商品状态','店铺','父 ASIN','子 ASIN','品类','起始美西日','截止美西日','版本','版本截止（美西）','来源证据标识','覆盖证据标识']];
    for(const x of rows){
      list.push([x.day,reportSources[x.key].name,r.source,x.endpoint_id,reportStates[x.status],
        x.received_at?x.intraday?'是':'否':null,x.product_cost,x.product_sales,x.cost,x.sales,x.orders,
        x.cost_difference,x.sales_difference,x.children,x.matched_children,x.compared,x.different,x.rows,
        x.product_at,x.received_at,x.key==='brand'?brandNote:sdNote,x.product_live?'盘中':'已结束',
        c.store_id,c.parent_asin,c.child_asin,c.category,c.start_date,c.end_date,c.release_id,
        r.through,"'"+r.evidence_id,"'"+c.evidence_id]);
    }
    saveSheet(list,['渠道逐日对照',c.child_asin||c.parent_asin,c.start_date,c.end_date,source,filter,r.evidence_id.slice(0,12)]);
  }

  function renderReports(node,c,rows,active){
    const sources=mark('reports-source',el('select')),filter=mark('reports-filter',el('select'));
    sources.setAttribute('aria-label','筛选渠道日报来源');
    filter.setAttribute('aria-label','筛选品牌和展示广告状态');
    sources.add(new Option('全部渠道','all'));
    for(const [key,s] of Object.entries(reportSources))sources.add(new Option(s.name+' · #'+s.id,key));
    const choices=[
      ['all','全部记录',()=>true],['different','金额不同',x=>x.status==='different'],
      ['partial','部分可比',x=>x.status==='partial'],['gap','未采或待核',x=>x.rows===null],
      ['intraday','含盘中回执',x=>x.intraday],
      ...['matched','empty','no_match','missing','unverified'].map(k=>[k,reportStates[k],x=>x.status===k])
    ];
    const gauges=mark('reports-summary',div('ch-gauges'));
    const counter=mark('reports-counter',el('span','ch-counter'));
    counter.setAttribute('aria-live','polite');
    let page=1,filtered=[],selection;
    const prev=button('reports-prev','上一页',()=>draw(page-1)),next=button('reports-next','下一页',()=>draw(page+1));
    const error=el('span','ch-csv-error');
    error.setAttribute('role','alert');
    const exp=button('reports-export','导出匹配项',()=>{
      if(!active()||exp.disabled||!filtered.length||selection!==sources.value+'/'+filter.value)return;
      error.textContent='';
      try{downloadReports(c,filtered,sources.value,filter.value);}
      catch{error.textContent='导出失败，请重新打开渠道明细。';}
    },'vp-soft');
    exp.title='导出所选渠道和状态的全部匹配项，保留原始精度和来源证据。';
    const header=['美西业务日','渠道与来源','商品表现','日报金额','账面差额','日报订单','对照状态'];
    const note=mark('reports-basis',div('ch-caption ch-basis'));
    const body=mark('reports-rows',el('tbody'));
    const blank=mark('reports-empty',div('ch-blank','当前渠道和状态下没有匹配记录。'));
    const grid=div('ch-grid ch-reports-grid',el('table','',
      el('thead','',el('tr','',header.map(t=>el('th','',t)))),body),blank);
    const help=mark('reports-proof',el('details','ch-help',
      el('summary','','对照口径与来源证据'),
      div('','品牌分摊参考 · SB + SBV，仅对照两者合计，保留分摊订单的小数。SD 单独列示。日报金额不再分摊，也不重复计入商品表现。'),
      div('','原件为空表示该次查询返回空表。无匹配表示原件有明细，但未命中本商品。未采集、待核和横线均不补零。'),
      div('','所有子体的两项金额均可比且已结束，才列账面差额。子体差额相抵仍标记为金额不同。部分可比时日报只列已取得的明细小计。'),
      div('','领星 OpenAPI · 版本截止 ',c.channel_reports.through.replace('T',' '),' 美西'),
      div('','来源证据标识 ',c.channel_reports.evidence_id)));
    const cell=(...xs)=>el('td','',...xs);
    const pair=(a,b)=>cell(bold(moneyExact(a)),sub(moneyExact(b)));
    function line(x){
      const label=reportSources[x.key];
      const date=cell(bold(x.day),sub(x.product_live?'商品盘中':'商品接收'),sub(x.product_at.slice(5,19).replace('T',' ')));
      date.title='商品美西接收 '+x.product_at.replace('T',' ');
      const channel=cell(bold(label.short),sub('OpenAPI #'+label.id),
        x.received_at&&sub(x.received_at.slice(5,19).replace('T',' ')));
      channel.className='ch-source ch-'+(x.key==='brand'?'SB':'SD');
      if(x.received_at)channel.title='日报美西接收 '+x.received_at.replace('T',' ');
      const report=pair(x.cost,x.sales),diff=pair(x.cost_difference,x.sales_difference);
      if(x.status==='different')diff.className='ch-difference';
      const orders=cell(x.orders===null?'—':x.orders.replace(/(\.\d*?[1-9])0+$|\.0+$/,'$1'));
      const tag=el('span','vp-chip '+(x.status==='matched'?'vp-green':
        ['different','partial','missing','unverified'].includes(x.status)?'vp-warn':''),reportStates[x.status]);
      const check=cell(tag,x.intraday&&x.status!=='intraday'&&sub('盘中'),
        x.status==='partial'&&sub(x.compared+'/'+x.children+' 款可比 · 小计'),
        x.status==='different'&&sub(offsetting(x)?'子体差额相抵':x.different+' 款金额不同'));
      const tr=el('tr','',date,channel,pair(x.product_cost,x.product_sales),report,diff,orders,check);
      tr.dataset.source=x.key;tr.dataset.status=x.status;
      return tr;
    }
    const buttons=new Map();
    for(const [k,name] of choices.slice(0,5)){
      const b=button('reports-'+k,'',()=>{
        if(!active())return;
        filter.value=filter.value===k?'all':k;draw(1);
      });
      b.append(sub(name),bold(''),el('span','',' 条'));
      buttons.set(k,b);gauges.append(b);
    }
    function counts(){
      const selected=rows.filter(x=>sources.value==='all'||x.key===sources.value);
      note.replaceChildren(sources.value==='sd'?bold('SD 展示广告 · OpenAPI #21'):bold(reportSources.brand.name),
        sources.value==='sd'?sdNote:brandNote);
      const state=filter.value||'all';
      filter.replaceChildren();
      for(const [k,name,match] of choices){
        const n=selected.filter(match).length,b=buttons.get(k);
        filter.add(new Option(name+' · '+n+' 条',k));
        if(b){
          b.querySelector('strong').textContent=String(n);
          b.classList.toggle('ch-flag',n>0&&!['all','intraday'].includes(k));
        }
      }
      filter.value=state;
    }
    function draw(target,initial=false){
      if(!initial&&!active())return;
      const rule=choices.find(([k])=>k===filter.value);
      if(!rule)return;
      filtered=rows.filter(x=>(sources.value==='all'||sources.value===x.key)&&rule[2](x));
      selection=sources.value+'/'+filter.value;
      for(const [k,b] of buttons)b.setAttribute('aria-pressed',String(k===filter.value));
      const pages=Math.max(1,Math.ceil(filtered.length/30));
      page=Math.max(1,Math.min(target,pages));
      prev.hidden=next.hidden=pages===1;
      prev.disabled=page===1;next.disabled=page===pages;
      counter.textContent=filtered.length+' 条'+(pages>1?' · '+page+' / '+pages+' 页':'');
      exp.disabled=!filtered.length;
      error.textContent='';
      body.replaceChildren(...filtered.slice((page-1)*30,page*30).map(line));
      blank.hidden=!!filtered.length;
      grid.scrollTop=0;
    }
    sources.onchange=()=>{if(active()){counts();draw(1);}};
    filter.onchange=()=>draw(1);
    node.replaceChildren(gauges,div('ch-panel',div('ch-toolbar',sources,filter,counter,div('ch-fill'),prev,next,exp),
      note,div('ch-caption','上行为花费，下行为归因销售额（USD）。账面差额按商品表现减日报金额计算。'),error,grid),help);
    counts();draw(1,true);
  }


  function withCoverage(root,options,d){
    const amounts=mark('amount-panel',div('ch-view')),calendar=mark('coverage-panel',div('ch-view'));
    const a=button('amount-tab','渠道金额',()=>show(false)),b=button('coverage-tab','逐日覆盖',()=>show(true));
    const nav=div('ch-tabs',a,b),heading=div('ch-heading',nav);
    nav.setAttribute('role','group');
    nav.setAttribute('aria-label','商品渠道视图');
    const fresh=()=>options.current()&&nav.isConnected;
    const active=()=>fresh()&&!calendar.hidden;
    let state='idle',generation=0,switcher;
    function show(coverage){
      if(!fresh())return;
      a.setAttribute('aria-pressed',String(!coverage));b.setAttribute('aria-pressed',String(coverage));
      amounts.hidden=coverage;calendar.hidden=!coverage;
      if(switcher)switcher.hidden=!coverage;
      if(coverage&&state==='idle')load();
    }
    function install(reply,id){
      const current=()=>active()&&generation===id;
      if(!Object.hasOwn(reply,'channel_reports'))return renderCoverage(calendar,reply,current);
      let rows;
      try{rows=reportRows(reply,d);}
      catch{
        // An invalid optional extension must not suppress valid SP evidence.
        renderCoverage(calendar,reply,current);
        const issue=mark('reports-error',div('ch-notice','品牌与展示广告回执暂未通过核验，下方仅展示 SP。'));
        issue.setAttribute('role','alert');calendar.prepend(issue);
        return;
      }
      const sp=mark('coverage-sp',div('ch-view')),reports=mark('coverage-reports',div('ch-view'));
      const primary=button('sp-tab','SP',()=>pick(false)),other=button('reports-tab','品牌 / 展示',()=>pick(true));
      switcher=div('ch-tabs ch-scopes',primary,other);
      switcher.hidden=calendar.hidden;
      switcher.setAttribute('role','group');switcher.setAttribute('aria-label','逐日覆盖渠道');
      function pick(brand,initial=false){
        if(!initial&&!current())return;
        primary.setAttribute('aria-pressed',String(!brand));other.setAttribute('aria-pressed',String(brand));
        sp.hidden=brand;reports.hidden=!brand;
      }
      renderCoverage(sp,reply,()=>current()&&!sp.hidden);
      renderReports(reports,reply,rows,()=>current()&&!reports.hidden);
      calendar.replaceChildren(sp,reports);heading.append(switcher);pick(false,true);
    }
    async function load(){
      if(!active()||state==='loading')return;
      const id=++generation;
      state='loading';
      calendar.setAttribute('aria-busy','true');
      calendar.replaceChildren(div('ch-loading','正在核对商品、推广日报和原词回执…'));
      try{
        const reply=await options.coverage();
        if(!fresh()||id!==generation)return;
        verifyCoverage(reply,d);
        install(reply,id);window.PilotEvidenceNotes?.archive(calendar,reply);
        state='ready';
      }catch(error){
        if(!fresh()||id!==generation)return;
        state='failed';
        if(error?.name==='FocusDenied'){
          const denied=mark('coverage-error',div('ch-notice','当前商品的可见范围已变化，请关闭后重新选择。'));
          denied.setAttribute('role','alert');
          root.replaceChildren(denied);
          return;
        }
        const retry=button('coverage-retry','重新读取',()=>{if(retry.isConnected)load();});
        const message=mark('coverage-error',div('ch-notice','未能核实本商品、版本和日期的覆盖情况，请重新读取。 ',retry));
        message.setAttribute('role','alert');
        calendar.replaceChildren(message);
      }finally{
        if(fresh()&&id===generation)calendar.removeAttribute('aria-busy');
      }
    }
    root.replaceChildren(heading,amounts,calendar);
    show(false);
    render(amounts,{...options,current:()=>fresh()&&!amounts.hidden},d);
  }

  const mounts=new WeakMap();
  async function mount(root,options){
    if(!options.current())return;
    const original=options,token={};
    mounts.set(root,token);
    const binding=()=>JSON.stringify([original.pin.store_id,original.pin.stage,original.pin.release_id,
      original.pin.start_date,original.pin.end_date,original.scope.parent_asin,original.scope.child_asin,
      original.scope.category,original.expectedChildren]);
    const key=binding();
    options={...options,current:()=>mounts.get(root)===token&&original.current()&&key===binding()};
    root.setAttribute('aria-busy','true');
    root.replaceChildren(div('ch-loading','正在核对商品与渠道金额…'));
    try{
      const d=await options.request();
      if(!options.current())return;
      validate(d,options);
      if(typeof options.coverage==='function')withCoverage(root,options,d);
      else render(root,options,d);
    }catch{
      if(!options.current())return;
      root.replaceChildren(mark('error',div('ch-notice','未取得与当前商品、版本和日期一致的渠道明细。 ',
        button('retry','重新读取',()=>{if(options.current())return mount(root,original);}))));
    }finally{
      if(options.current())root.removeAttribute('aria-busy');
    }
  }
  window.PilotChannels=Object.freeze({mount});
})();
