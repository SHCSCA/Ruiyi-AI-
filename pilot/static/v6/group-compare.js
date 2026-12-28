/* Read-only daily comparison for one verified SP group. Never sum the term
   list: it may contain both filters and only one page of the selected group. */
(() => {
  'use strict';
  const metrics={cost:'花费',sales:'广告销售额',orders:'订单',units:'件数',clicks:'点击',impressions:'曝光'};
  const fields=Object.keys(metrics);
  const filters={all:'全部日期',different:'有差异',matched:'一致',comparable:'可比日期',basis:'曝光口径不同',
    missing:'回执或指标不足',receipt:'缺回执或未核实',report_empty:'源报表为空',no_record:'本组无匹配',
    metric:'指标未返回',intraday:'盘中',unlinked:'未核关联',shared:'共享组日期',empty:'定向组空回执'};
  const status={ready:'有记录',intraday:'盘中',no_record:'无匹配',empty:'空回执',
    missing:'缺回执',unlinked:'未核关联',unavailable:'未核实'};
  const sources={openapi:'OpenAPI',account:'共用回执 · MCP',group:'定向组回执'};
  const pinned=['store_id','stage','release_id','campaign_id','group_id','ad_type',
    'start_date','end_date','timezone','currency','evidence_id','targeted_as_of'];
  const pt=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',
    day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const dayMS=86400000,pageSize=31,scale=100;
  const money=k=>k==='cost'||k==='sales';
  const integer=n=>Number.isSafeInteger(n)&&n>=0;
  const id=s=>typeof s==='string'&&/^[1-9][0-9]{0,30}$/.test(s);
  const iso=s=>typeof s==='string'&&/^\d{4}-\d\d-\d\d$/.test(s)&&Number.isFinite(Date.parse(s))&&
    new Date(s).toISOString().slice(0,10)===s;
  const time=s=>typeof s==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?-0[78]:00$/.test(s)&&
    Number.isFinite(Date.parse(s))&&pt.format(Date.parse(s))===s.slice(0,19).replace('T',' ');
  const check=ok=>{if(!ok)throw Error('group_comparison_not_verified');};
  const emptyTerms=side=>side.status==='empty'&&side.source==='group';
  const attributionLabel=n=>n===undefined?'领星默认归因':'OpenAPI '+n+' 天归因';
  const reports={group:'广告组',product:'推广商品',keyword:'关键词',target:'商品定向',
    keyword_terms:'关键词原词',target_terms:'商品定向原词'};
  const digest=s=>typeof s==='string'&&/^[a-f0-9]{64}$/.test(s);

  // Use the same maximum decimal scale as the term ledger. No rounding or
  // coercion of money, including sub-cent differences that cancel across days.
  function units(k,v,signed=false){
    if(v===null)return null;
    if(!money(k)){
      check(Number.isSafeInteger(v)&&(signed||v>=0));
      return BigInt(v);
    }
    check(typeof v==='string'&&/^-?\d{1,256}(?:\.\d{1,100})?$/.test(v));
    const [whole,part='']=v.split('.');
    return BigInt(whole+part.padEnd(scale,'0'));
  }
  function display(k,value){
    if(value==null)return '—';
    const [whole,part='']=String(value).replace(/^-/,'').split('.');
    const digits=BigInt(whole).toLocaleString('en-US');
    const sign=String(value).startsWith('-')&&units(k,value,true)!==0n?'−':'';
    return sign+(money(k)?'$'+digits+'.'+part.replace(/0+$/,'').padEnd(2,'0'):digits);
  }
  function verifyPin(data,windowDays){
    check(data&&data.ad_type==='SP'&&id(data.campaign_id)&&id(data.group_id)&&
      typeof data.store_id==='string'&&data.store_id&&['preview','verified'].includes(data.stage)&&
      integer(data.release_id)&&data.release_id>0&&typeof data.evidence_id==='string'&&
      /^[a-f0-9]{64}$/.test(data.evidence_id)&&data.currency==='USD'&&data.timezone==='America/Los_Angeles'&&
      typeof data.targeted_as_of==='string'&&
      /^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\.\d{6}\+00:00$/.test(data.targeted_as_of)&&
      iso(data.targeted_as_of.slice(0,10))&&Number.isFinite(Date.parse(data.targeted_as_of))&&
      iso(data.start_date)&&iso(data.end_date)&&Array.isArray(data.days));
    if(windowDays!==undefined){
      check([1,7,14,30].includes(windowDays)&&time(data.published_at)&&
        (data.window===undefined||data.window===windowDays)&&
        (data.attribution===undefined||data.attribution==='openapi_window'));
    }else check(data.window===undefined&&(data.attribution===undefined||data.attribution==='provider_default'));
    if(data.published_at!=null)check(time(data.published_at));
    const days=(Date.parse(data.end_date)-Date.parse(data.start_date))/dayMS+1;
    check(days>=1&&days<=365&&data.days.length===days&&
      (data.expected_days===undefined||data.expected_days===days));
    for(const [i,r] of data.days.entries()){
      check(r&&r.day===new Date(Date.parse(data.start_date)+dayMS*i).toISOString().slice(0,10)&&
        typeof r.product_matched==='boolean');
    }
  }
  function verifySide(side,row){
    check(side&&typeof side.status==='string'&&Object.hasOwn(status,side.status));
    if(['unlinked','unavailable','missing'].includes(side.status)){
      check(side.rows===null&&side.received_at===null&&side.source===null&&side.values===null);
      return;
    }
    check(row.linked&&typeof side.source==='string'&&Object.hasOwn(sources,side.source)&&time(side.received_at)&&integer(side.rows));
    const date=side.received_at.slice(0,10);
    check(side.status==='intraday'?date===row.day:date>row.day);
    if(side.rows===0){
      check(['empty','no_record','intraday'].includes(side.status)&&side.values===null);
    }else{
      check(['ready','intraday'].includes(side.status)&&side.values&&Object.keys(side.values).length===fields.length);
      for(const k of fields)units(k,side.values[k]);
    }
  }
  function verify(data,d,windowDays){
    verifyPin(data,windowDays);
    check(d&&d.basis==='whole_group'&&pinned.every(k=>d[k]===data[k])&&
      Array.isArray(d.days)&&d.days.length===data.days.length&&d.summary&&Object.keys(d.summary).length===fields.length);
    const native=windowDays!==undefined;
    if(native)check(d.window===windowDays&&d.attribution==='openapi_window');
    else check(d.window===undefined&&(d.attribution===undefined||d.attribution==='provider_default'));
    if(d.published_at!=null)check(d.published_at===data.published_at);
    const sums=Object.fromEntries(fields.map(k=>[k,{n:0,changes:0,left:0n,right:0n}]));
    for(const [i,r] of d.days.entries()){
      const card=data.days[i];
      check(r&&r.day===card.day&&r.linked===card.product_matched&&typeof r.shared==='boolean'&&
        r.difference&&Object.keys(r.difference).length===fields.length);
      verifySide(r.product,r);verifySide(r.terms,r);
      for(const side of [r.product,r.terms]){
        if(native)check(side.source===null||side.source==='openapi');
        if(side.source==='openapi')check(time(data.published_at)&&Date.parse(side.received_at)<=Date.parse(data.published_at));
      }
      if(r.product.received_at!==null){
        if(card.product_observed_at!==undefined)check(card.product_observed_at===r.product.received_at);
        if(card.product_source!==undefined)check(({openapi:'openapi',mcp:'account',group:'group'})[card.product_source]===r.product.source);
      }
      if(native&&r.product.source&&r.terms.source)check((r.product.status==='intraday')===(r.terms.status==='intraday'));
      if(r.linked&&card.term_provider!=null)check((r.terms.source==='openapi')===(card.term_provider==='openapi'));
      if(emptyTerms(r.terms)||Object.hasOwn(card,'term_empty_groups')){
        check(emptyTerms(r.terms)&&r.linked&&card.term_source==='group'&&card.term_empty_groups===1&&
          card.term_expected_groups===1&&card.term_received_groups===1&&card.status==='empty'&&card.rows===0);
      }
      if(!r.linked)check(!r.shared&&r.product.status==='unlinked'&&r.terms.status==='unlinked');
      else check(r.product.status!=='unlinked'&&r.terms.status!=='unlinked');
      if(r.terms.received_at!==null){
        check((card.received_at===undefined||r.terms.received_at===card.received_at)&&card.status!=='missing'&&
          (card.rows===undefined||card.rows===r.terms.rows)&&
          (card.status===undefined||(r.terms.status==='intraday')===(card.status==='intraday')));
      }
      for(const k of fields){
        const delta=units(k,r.difference[k],true);
        if(!r.linked||r.product.status!=='ready'||r.terms.status!=='ready'||
            r.product.values[k]===null||r.terms.values[k]===null){
          check(delta===null);
          continue;
        }
        const a=units(k,r.product.values[k]),b=units(k,r.terms.values[k]);
        check(delta===a-b);
        sums[k].n++;
        if(delta!==0n)sums[k].changes++;
        sums[k].left+=a;sums[k].right+=b;
      }
    }
    for(const k of fields){
      const t=d.summary[k],sum=sums[k];
      check(t&&t.comparable_days===sum.n&&t.different_days===sum.changes&&
        units(k,t.product)===(sum.n?sum.left:null)&&units(k,t.terms)===(sum.n?sum.right:null)&&
        units(k,t.difference,true)===(sum.n?sum.left-sum.right:null));
    }
  }
  // The directory exposes whole seconds. Compare the six original receipts
  // to the full release cutoff first, including the repeated Pacific hour.
  const micros=s=>BigInt(Date.parse(s.slice(0,19)+s.slice(-6)))*1000n+BigInt(s.slice(20,26));
  function verifyCombined(side,parts){
    for(const state of ['unavailable','missing']){
      if(parts.some(p=>p.status===state)){
        check(side.status===state);
        return;
      }
    }
    const latest=parts.map(p=>p.received_at).reduce((a,b)=>micros(a)>micros(b)?a:b);
    const rows=parts.reduce((n,p)=>n+p.rows,0);
    const state=parts[0].status==='intraday'?'intraday':rows?'ready':
      parts.some(p=>p.status==='no_record')?'no_record':'empty';
    check(side.source==='openapi'&&side.status===state&&side.rows===rows&&
      side.received_at===latest.slice(0,19)+latest.slice(-6));
    if(!rows)return;
    for(const k of fields){
      const values=parts.filter(p=>p.rows).map(p=>units(k,p.values[k]));
      const expected=values.includes(null)?null:values.reduce((n,v)=>n+v,0n);
      check(units(k,side.values[k])===expected);
    }
  }
  function sourceReports(d,r,reply){
    check(r.linked&&reply&&[...pinned,'window','attribution','basis','source_digest']
      .every(k=>Object.hasOwn(reply,k)&&reply[k]===d[k])&&reply.day===r.day&&reply.shared===r.shared&&
      digest(reply.detail_digest)&&![d.source_digest,d.evidence_id].includes(reply.detail_digest));
    const items=reply.reports,keys=Object.keys(reports);
    check(items&&Object.keys(items).length===keys.length);
    const liveDay=pt.format(Date.parse(d.targeted_as_of)).slice(0,10);
    for(const key of keys){
      check(Object.hasOwn(items,key));
      const s=items[key];
      verifySide(s,r);
      if(s.status==='missing'||s.status==='unavailable')continue;
      check(s.source==='openapi'&&/\.\d{6}-0[78]:00$/.test(s.received_at)&&
        micros(s.received_at)<=micros(d.targeted_as_of)&&(s.status==='intraday')===(r.day===liveDay));
    }
    verifyCombined(r.product,[items.product]);
    verifyCombined(r.terms,[items.keyword_terms,items.target_terms]);
    return items;
  }
  function classification(r,k){
    if(!r.linked)return 'unlinked';
    if(r.product.status==='intraday'||r.terms.status==='intraday')return 'intraday';
    if(emptyTerms(r.terms))return 'empty';
    if(r.difference[k]===null){
      if([r.product,r.terms].some(s=>s.status==='empty'))return 'report_empty';
      if([r.product,r.terms].some(s=>s.status==='no_record'))return 'no_record';
      if([r.product,r.terms].some(s=>s.status==='missing'||s.status==='unavailable'))return 'receipt';
      return 'metric';
    }
    return units(k,r.difference[k],true)===0n?'matched':k==='impressions'?'basis':'different';
  }
  const el=(tag,cls,...parts)=>{
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    node.append(...parts.flat().filter(v=>v!=null&&v!==false));
    return node;
  };
  const mark=(k,node)=>{node.setAttribute('data-cmp',k);return node;};
  const sub=(...parts)=>el('div','trp-sub',...parts);
  const strong=text=>el('strong','',text);
  const bar=(...parts)=>el('div','trp-bar',...parts);
  const tag=(text,tone='')=>el('span','trp-chip '+tone,text);
  function button(k,label){
    const b=mark(k,el('button','trp-btn',label));
    b.type='button';
    return b;
  }
  function select(k,label,items){
    const field=mark(k,el('select',''));
    field.setAttribute('aria-label',label);
    for(const [v,name] of Object.entries(items)){
      const opt=el('option','',name);opt.value=v;field.append(opt);
    }
    field.value=Object.keys(items)[0];
    return field;
  }
  function sideLabel(side,k){
    if(emptyTerms(side))return filters.empty;
    if(side.status==='empty')return '源报表为空 · 空回执';
    if(side.status==='no_record')return '有报表 · 本组无匹配';
    return side.status==='ready'&&side.values[k]===null?'指标未返回':status[side.status];
  }
  function renderSide(side,k){
    const when=side.received_at?.replace('T',' ');
    return el('td','',strong(display(k,side.values?.[k])),
      sub(side.source?sources[side.source]+' · ':'',sideLabel(side,k),side.rows==null?'':' · '+side.rows+' 行'),
      when&&sub(when));
  }
  const unit=k=>money(k)?'USD':k==='orders'?'单':k==='units'?'件':'次';
  function download(data,rows,selected){
    const side=(s,k)=>[s.values?.[k],sideLabel(s,k),sources[s.source],s.received_at,s.rows];
    const captions=name=>[name,name+'状态',name+'来源',name+'美西接收时间',name+'行数'];
    const grid=[['美西业务日','活动 ID','广告组 ID','版本','共享组','指标','单位',...captions('整组推广商品'),
      ...captions('组内全部原词'),'差额（推广商品减原词）','对照状态']];
    for(const r of rows)for(const k of selected?[selected]:fields){
      if(!selected&&classification(r,k)!=='different')continue;
      grid.push([r.day,"'"+data.campaign_id,"'"+data.group_id,data.release_id,r.shared?'是':'否',
        metrics[k],unit(k),...side(r.product,k),...side(r.terms,k),r.difference[k],filters[classification(r,k)]]);
    }
    if(!selected)check(grid.length===1+reviewMetrics.reduce((n,k)=>n+data.summary[k].different_days,0));
    if(data.window)for(const row of grid.slice(1))if(['一致','有差异'].includes(row.at(-1)))row[row.length-1]='两表'+row.at(-1);
    saveCsv(grid,['SP同组对照',data.group_id,selected?metrics[selected]:data.window?'区间两表差异':'区间全部差异',data.start_date,data.end_date],data);
  }
  function saveCsv(grid,name,data){
    // A group receipt can be added without publishing a product revision.
    // Reception time alone cannot reproduce the original query boundary.
    const label=attributionLabel(data.window);
    grid[0].push('查询开始美西日','查询截止美西日',data.window===undefined?'定向回执截止（UTC）':'版本回执截止（UTC）',
      '证据标识','归因口径','统计范围');
    for(const row of grid.slice(1))row.push(data.start_date,data.end_date,data.targeted_as_of,"'"+data.evidence_id,
      label,'同一广告组全部记录，不按商品分摊');
    const csv=grid.map(line=>line.map(v=>'"'+String(v??'').replaceAll('"','""')+'"').join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));
    const link=el('a','');
    link.href=url;
    link.download=[name[0],data.evidence_id.slice(0,12),label,...name.slice(1)].join('-')+'.csv';
    try{link.click();}finally{setTimeout(()=>URL.revokeObjectURL(url),1500);}
  }
  const parts={direct_sales:'直接销售额',indirect_sales:'间接销售额',direct_orders:'直接订单',indirect_orders:'间接订单'};
  const eligible=r=>r.linked&&[r.product,r.terms].every(s=>s.status==='ready'&&
    s.values.sales!==null&&s.values.orders!==null);
  function splitRows(d,r,reply){
    check(eligible(r)&&reply&&reply.basis==='whole_group'&&pinned.every(k=>Object.hasOwn(reply,k)&&reply[k]===d[k])&&
      reply.day===r.day&&reply.shared===r.shared);
    for(const name of ['product','terms']){
      const side=reply[name],original=r[name];
      check(side&&side.source===original.source&&side.rows===original.rows&&side.received_at===original.received_at);
      if(side.status==='missing'){
        check(Object.keys(parts).every(k=>side[k]===null));
        continue;
      }
      check(side.status==='ready');
      for(const k of ['sales','orders']){
        const a=units(k,side['direct_'+k]),b=units(k,side['indirect_'+k]);
        check(a!==null&&b!==null&&a>=0n&&b>=0n&&a+b===units(k,original.values[k]));
      }
    }
    return Object.entries(parts).map(([field,label])=>{
      const k=field.endsWith('_sales')?'sales':'orders';
      const product=reply.product[field],terms=reply.terms[field];
      let delta=null;
      if(product!==null&&terms!==null){
        const n=units(k,product)-units(k,terms);
        if(money(k)){
          const raw=(n<0n?-n:n).toString().padStart(scale+1,'0');
          delta=(n<0n?'-':'')+raw.slice(0,-scale)+'.'+raw.slice(-scale).replace(/0+$/,'').padEnd(2,'0');
        }else delta=Number(n);
      }
      return {field,label,k,product,terms,delta};
    });
  }
  function attributionDetail(node,r,d,reply,lines,active){
    const exp=button('attribution-export','导出当日拆分');
    const error=el('span','trp-error');error.setAttribute('role','alert');
    const header=bar(strong(r.day+' · 归因拆分'),r.shared&&tag('共享组，不归给单个子体'),
      el('span','trp-space'),error,exp);
    const captions=['指标','整组推广商品','组内全部原词','差额（推广 − 原词）'];
    const head=el('thead','',el('tr','',captions.map(name=>el('th','',name))));
    const rows=lines.map(({field,label,k,product,terms,delta})=>{
      const diff=delta!==null&&units(k,delta,true)!==0n;
      const row=el('tr','',el('th','',label),el('td','',display(k,product)),
        el('td','',display(k,terms)),el('td',diff?'gc-changed':'',display(k,delta)));
      row.setAttribute('data-field',field);
      return row;
    });
    const state=side=>side.status==='ready'?'已核实':'未返回拆分';
    const note=['product','terms'].filter(name=>reply[name].status==='missing')
      .map(name=>name==='product'?'整组推广商品':'组内全部原词');
    node.replaceChildren(header,el('table','gc-parts',head,el('tbody','',rows)));
    if(note.length)node.append(sub(note.join('、')+'未返回拆分，保留原对照总额，拆分差额不可比。'));
    exp.onclick=()=>{
      if(!active())return;
      try{
        const side=s=>[state(s),sources[s.source],s.received_at,s.rows];
        const cols=name=>[name+'拆分状态',name+'来源',name+'美西接收时间',name+'行数'];
        const grid=[['美西业务日','活动 ID','广告组 ID','版本','共享组','指标','单位',
          ...captions.slice(1),...cols('推广商品'),...cols('原词')]];
        for(const line of lines){
          grid.push([r.day,"'"+d.campaign_id,"'"+d.group_id,d.release_id,r.shared?'是':'否',
            line.label,money(line.k)?'USD':'单',line.product,line.terms,line.delta,...side(reply.product),...side(reply.terms)]);
        }
        saveCsv(grid,['SP同组归因拆分',d.group_id,r.day],d);
      }catch{error.textContent='导出未完成，请重新读取拆分。';}
    };
  }
  const phases={intraday:'盘中末版',next_day:'次日首版',second_day:'两日后首版',current:'查看版'};
  const phaseLabels=Object.keys(phases);
  function verifiedHistory(d,r,detail,reply){
    const now=sourceReports(d,r,reply),h=reply.history;
    check(reply.detail_digest===detail.detail_digest&&h?.day===r.day&&h.current_digest===detail.detail_digest&&
      Array.isArray(h.items)&&h.items.length<=3);
    const keys=Object.keys(reports);
    for(const key of keys){
      const a=now[key],b=detail.reports[key];
      check(['status','rows','received_at','source'].every(k=>a[k]===b[k])&&
        fields.every(k=>a.values?.[k]===b.values?.[k]));
    }
    let idx=-1,version=1e9,at=0n;
    const ids=new Set([detail.detail_digest,d.source_digest,d.evidence_id]);
    for(const item of h.items){
      const i=phaseLabels.indexOf(item.phase);
      check(i>idx&&i<3);idx=i;
      if(item.status==='unavailable'){
        check(Object.keys(item).length===2);
        continue;
      }
      const stamp=item.published_at,cutoff=item.targeted_as_of;
      const expected=new Date(Date.parse(r.day)+i*dayMS).toISOString().slice(0,10);
      check(item.status==='ready'&&integer(item.release_id)&&item.release_id>version&&item.release_id<d.release_id&&
        time(stamp)&&/\.\d{6}-0[78]:00$/.test(stamp)&&stamp.slice(0,10)===expected&&
        typeof cutoff==='string'&&/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\.\d{6}\+00:00$/.test(cutoff)&&
        iso(cutoff.slice(0,10))&&Number.isFinite(Date.parse(cutoff))&&
        micros(stamp)===micros(cutoff)&&micros(stamp)>at&&micros(stamp)<micros(d.targeted_as_of)&&
        digest(item.detail_digest)&&!ids.has(item.detail_digest)&&item.reports&&Object.keys(item.reports).length===keys.length);
      ids.add(item.detail_digest);
      at=micros(stamp);version=item.release_id;
      for(const key of keys){
        const s=item.reports[key];
        verifySide(s,r);
        if(s.status==='missing'||s.status==='unavailable')continue;
        check(s.source==='openapi'&&/\.\d{6}-0[78]:00$/.test(s.received_at)&&micros(s.received_at)<=at&&
          (s.status==='intraday')===(item.phase==='intraday'));
      }
      check(item.reports.product.rows>0&&item.reports.product.status===(i?'ready':'intraday'));
    }
    return [...h.items,{phase:'current',status:'ready',release_id:d.release_id,targeted_as_of:d.targeted_as_of,
      detail_digest:detail.detail_digest,reports:now}];
  }
  function historyView(view,r,d,rows,active){
    const metric=select('history-metric','版本对照指标',metrics);
    metric.value='sales';
    const save=button('history-export','导出版本对照');
    const version=n=>n>1e9?'F-'+(n-1e9):'#'+n;
    const table=el('table','gc-version-table');
    const error=el('span','trp-error');
    const caption=mark('history-caption',sub());
    function paint(){
      const k=metric.value;
      const heads=rows.map(x=>el('th','',phases[x.phase],
        sub(x.status==='ready'?version(x.release_id):'未核实')));
      const body=Object.entries(reports).map(([role,label])=>{
        let previous=null;
        const cells=rows.map(x=>{
          if(x.status!=='ready'){previous=null;return el('td','',sub('—'));}
          const s=x.reports[role],v=s.values?.[k]??null;
          const at=s.received_at;
          const amount=units(k,v);
          const changed=amount!==null&&previous!==null&&previous!==amount;
          previous=amount;
          const stamp=at&&el('time','',at.slice(5,10)+' '+at.slice(11,19));
          if(stamp){stamp.title=at;stamp.dateTime=at;}
          return el('td',changed?'gc-value-changed':'',strong(display(k,v)),
            v===null&&sub(s.status==='no_record'?'本组无匹配':s.rows?'指标未返回':status[s.status]),stamp&&sub(stamp));
        });
        const line=el('tr','',el('th','',label),cells);line.dataset.versionReport=role;return line;
      });
      table.replaceChildren(el('thead','',el('tr','',el('th','','来源 / '+metrics[k]),heads)),el('tbody','',body));
      caption.textContent='金额与数量来自同一业务日、同一广告组。浅橙色标出相邻列的数值变化。时间为美西接收时刻，发布版本不同也可能使用同一份回执。';
    }
    metric.onchange=()=>{if(active()&&metric.isConnected)paint();};
    save.onclick=()=>{
      if(!active()||!save.isConnected)return;
      error.textContent='';
      try{
        const grid=[['美西业务日','活动 ID','广告组 ID','查看版本','时点','时点版本','时点截止（UTC）','来源报表','状态',
          '美西接收时间','源行数',...fields.map(k=>metrics[k]+(money(k)?' USD':'')),'明细证据标识','查看版来源证据标识']];
        for(const x of rows)for(const [role,label] of Object.entries(reports)){
          const s=x.reports?.[role];
          grid.push([r.day,"'"+d.campaign_id,"'"+d.group_id,d.release_id,phases[x.phase],x.release_id,
            x.targeted_as_of,label,s?(s.status==='no_record'?'本组无匹配':status[s.status]):'未核实',
            s?.received_at,s?.rows,...fields.map(k=>s?.values?.[k]),x.detail_digest?"'"+x.detail_digest:null,"'"+d.source_digest]);
        }
        saveCsv(grid,['SP来源版本对照',d.group_id,r.day],d);
      }catch{error.textContent='导出失败，请重新打开对照。';}
    };
    view.replaceChildren(bar(metric,sub('盘中数值仅供回看，来源和版本间不累加。'),el('span','trp-space'),error,save),
      table,caption);
    paint();
  }
  function addHistory(node,r,d,detail,active,history,signal){
    if(!history||detail.reports.product.status!=='ready')return;
    const launch=button('history-open','对照历史版本');
    const back=button('history-back','返回当日来源');
    const content=mark('history-view',el('div','gc-history'));
    const panel=node.querySelector('.gc-reports');
    const daily=node.querySelector('[data-cmp=sources-export]');
    const footer=node.lastElementChild;
    const alert=node.querySelector('[data-cmp=sales-note]');
    let pending=null,previous=null;
    function reset(){
      pending?.abort();pending=null;
      panel.hidden=daily.hidden=footer.hidden=launch.hidden=false;
      if(alert)alert.hidden=false;
      content.remove();back.remove();
    }
    const alive=()=>active()&&!signal.aborted;
    signal.addEventListener('abort',reset,{once:true});
    back.onclick=()=>{if(alive()&&back.isConnected){reset();launch.focus({preventScroll:true});}};
    async function load(){
      if(!alive())return;
      pending?.abort();
      const ctl=pending=new AbortController();
      const live=()=>alive()&&pending===ctl&&content.isConnected;
      content.replaceChildren(sub('正在核对早期版本的商品归属和来源…'));
      try{
        if(!previous){
          const reply=await history(r.day,d.source_digest,detail.detail_digest,ctl.signal);
          if(!live())return;
          previous=verifiedHistory(d,r,detail,reply);
        }
        if(!previous.some(x=>x.phase!=='current'&&x.status==='ready')){
          content.replaceChildren(sub('本版没有可独立核实的历史时点。仅可查看当前来源。'));
          return;
        }
        historyView(content,r,d,previous,live);
      }catch{
        if(!live())return;
        const retry=button('history-retry','重新核对');
        retry.onclick=()=>{if(live()&&retry.isConnected)load();};
        content.replaceChildren(mark('history-error',bar('历史版本暂未核实，当日来源保持不变。',retry)));
      }
    }
    launch.onclick=()=>{
      if(!alive()||!launch.isConnected)return;
      panel.hidden=daily.hidden=footer.hidden=launch.hidden=true;
      if(alert)alert.hidden=true;
      launch.after(back);
      node.append(content);
      back.focus({preventScroll:true});load();
    };
    daily.before(launch);
  }

  function sourceDetail(node,r,d,reply,active,close,history,signal){
    const items=sourceReports(d,r,reply);
    const hide=button('sources-close','收起');
    hide.onclick=close;
    const exp=button('sources-export','导出当日来源');
    const error=el('span','trp-error');error.setAttribute('role','alert');
    const columns=['cost','orders','sales','units','clicks','impressions'];
    const captions=['来源','美西接收时间',...columns.map(k=>metrics[k])];
    const head=el('thead','',el('tr','',captions.map(label=>el('th','',label))));
    const grid=[['美西业务日','店铺','活动 ID','广告组 ID','版本','共享组','来源报表','来源代码','状态',
      '美西接收时间','源行数',...columns.map(k=>metrics[k]+(money(k)?' USD':'')),'来源证据标识','明细证据标识']];
    const rows=Object.entries(reports).map(([key,name])=>{
      const s=items[key],at=s.received_at;
      const stamp=at&&el('time','',at.slice(0,10)+' '+at.slice(-6),el('span','',at.slice(11,26)));
      if(stamp){stamp.dateTime=at;stamp.title=at;}
      const label=s.status==='no_record'?'本组无匹配':s.status==='empty'?'源报表为空':status[s.status];
      // Snapshot only verified raw numbers, timestamps and local captions.
      // Keep identifiers and the store name literal when opened by a spreadsheet.
      grid.push([r.day,"'"+d.store_id,"'"+d.campaign_id,"'"+d.group_id,d.release_id,r.shared?'是':'否',
        name,key,label,at,s.rows,...columns.map(k=>s.values?.[k]),"'"+d.source_digest,"'"+reply.detail_digest]);
      const row=el('tr','',el('th','',name,sub(label,s.rows===null?'':' · '+s.rows+' 行')),
        el('td','',stamp||'—'),columns.map(k=>el('td','',display(k,s.values?.[k]))));
      row.dataset.report=key;
      row.dataset.status=s.status;
      return row;
    });
    exp.onclick=()=>{
      if(!active()||!exp.isConnected)return;
      error.textContent='';
      try{saveCsv(grid.map(line=>line.slice()),['SP当日来源',d.group_id,r.day],d);}
      catch{error.textContent='导出未完成，请重新读取来源。';}
    };
    // A subset with smaller sales can be normal. Draw attention only to a
    // closed report exceeding both observed totals, without adding sources.
    const sales=k=>items[k].status==='ready'?units('sales',items[k].values.sales):null;
    const base=sales('group'),promoted=sales('product');
    const higher=base===null||promoted===null?[]:Object.keys(reports).filter(k=>{
      const n=sales(k);
      return n!==null&&n>base&&n>promoted;
    });
    const amount=k=>reports[k]+' '+display('sales',items[k].values.sales);
    const alert=higher.length?mark('sales-note',el('div','gc-sales-note',
      strong('广告销售额待核对'),[...higher,'group','product'].map(amount).join('，'))):null;
    node.replaceChildren(bar(strong(r.day+' · '+attributionLabel(d.window)),tag('整组'),
      r.shared&&tag('共享组'),el('span','trp-space'),error,exp,hide),
      ...(alert?[alert]:[]),
      el('table','gc-reports',head,el('tbody','',rows)),
      sub('各报表独立记录，金额和订单不相加。归因窗只影响销售额、订单和件数。— 表示未取得数值。'));
    addHistory(node,r,d,reply,active,history,signal);
  }
  function knownOutside(rows){
    // Missing metrics in real term rows are not the same as a missing
    // term report. Never attribute a group's known spend to a query.
    const affected=rows.filter(r=>r.linked&&r.product.status==='ready'&&
      ['empty','no_record','missing','unavailable'].includes(r.terms.status));
    if(!affected.length)return null;
    const known=k=>{
      const available=affected.filter(r=>r.product.values[k]!==null);
      if(!available.length)return '—';
      const n=available.reduce((s,r)=>s+units(k,r.product.values[k]),0n);
      let value=n;
      if(money(k)){
        const digits=(n<0n?-n:n).toString().padStart(scale+1,'0');
        value=(n<0n?'-':'')+digits.slice(0,-scale)+'.'+digits.slice(-scale);
      }
      return display(k,value)+(available.length===affected.length?'':'（已知 '+available.length+' 天）');
    };
    const provenance=Object.entries(sources).flatMap(([key,label])=>{
      const n=affected.filter(r=>r.product.source===key).length;
      return n?[label+' '+n+' 天']:[];
    });
    const gaps=Object.entries({empty:'原词空回执',no_record:'本组无匹配',missing:'缺原词回执',unavailable:'原词待核实'})
      .flatMap(([key,label])=>{
        const n=affected.filter(r=>r.terms.status===key).length;
        return n?[label+' '+n+' 天']:[];
      });
    const shared=affected.filter(r=>r.shared).length;
    return mark('known-outside',el('div','gc-outside',
      bar(tag('原词缺口 '+affected.length+' 天','warn'),el('span','','已结束日 · 整组推广商品'),
        el('span','','点击 ',strong(known('clicks'))),el('span','','花费 ',strong(known('cost')))),
      sub(gaps.join(' · ')+'。推广来源　'+provenance.join(' · ')+(shared?' · 含 '+shared+' 天共享组':'')+
        '。上方数值不计入可比日或差额。')));
  }
  // Search queries only record clicked terms. Keep impressions out of alerts.
  const reviewMetrics=['sales','orders','units','cost','clicks'];
  function sourceDifferences(r,items){
    const out=[];
    if(items.group.status!=='ready'||items.product.status!=='ready')return out;
    for(const k of [...reviewMetrics,'impressions']){
      const group=units(k,items.group.values[k]),product=units(k,items.product.values[k]);
      if(group===null||product===null)continue;
      if(group!==product)out.push({k,role:'group'});
      for(const role of k==='impressions'?['keyword','target']:['keyword','target','keyword_terms','target_terms']){
        const source=items[role];
        if(source.status!=='ready')continue;
        const n=units(k,source.values[k]);
        if(n===null)continue;
        if(n>group&&n>product)out.push({k,role});
        // A smaller search-term subset is ordinary. Only note lower click
        // or cost figures for a *single* observed targeting branch. Missing
        // or rejected complementary receipts are not evidence of absence.
        const other=role==='keyword'?'target':role==='target'?'keyword':null;
        if(other&&['cost','clicks'].includes(k)&&group===product&&n<group&&
           ['no_record','empty'].includes(items[other].status))out.push({k,role,lower:true});
      }
    }
    return out;
  }
  function referenceText(items,entries){
    const {k,role}=entries[0],value=display(k,items[role].values[k]);
    const extra=k==='sales'?'orders':k==='cost'?'clicks':null;
    const showCount=extra&&entries.some(e=>e.k===extra&&e.role===role);
    const quantity=key=>showCount?display(extra,items[key].values[extra])+(extra==='orders'?' 单 / ':' 次点击 / '):'';
    const group=display(k,items.group.values[k]),product=display(k,items.product.values[k]);
    const together=group===product&&quantity('group')===quantity('product');
    const label=role==='group'?'广告组 '+quantity('group')+value+' · 推广商品 '+quantity('product')+product:
      reports[role]+' '+quantity(role)+value+' · '+(together?'组和商品 '+quantity('group')+group:
        '广告组 '+quantity('group')+group+' · 推广商品 '+quantity('product')+product);
    const rest=entries.length-(showCount?2:1);
    return metrics[k]+'　'+label+(rest?'　另 '+rest+' 项':'');
  }
  function exportFlags(d,alerts,first,last){
    const grid=[['美西业务日','活动 ID','广告组 ID','版本','共享组','指标','单位','核对项','来源报表','来源值',
      '广告组','推广商品','来源接收（美西）','广告组接收（美西）','推广商品接收（美西）',
      '本批开始美西日','本批截止美西日','来源证据标识','明细证据标识']];
    for(const {row:r,detail,entries} of alerts){
      const items=detail.reports;
      for(const {k,role,lower} of entries){
        const side=items[role];
        grid.push([r.day,"'"+d.campaign_id,"'"+d.group_id,d.release_id,r.shared?'是':'否',metrics[k],unit(k),
          role==='group'?'广告组与推广商品不同':lower?'单一投放来源低于广告组和推广商品':'该来源高于广告组和推广商品',reports[role],
          side.values[k],items.group.values[k],items.product.values[k],
          side.received_at,items.group.received_at,items.product.received_at,first,last,"'"+d.source_digest,"'"+detail.detail_digest]);
      }
    }
    saveCsv(grid,['SP来源待核',d.group_id,first,last],d);
  }

  function referenceIndex(d,read,box,active,locate){
    const node=mark('reference-index',el('div','gc-reference'));
    const all=d.days;
    let controller,offset=0,loaded=false;
    let pageData=new Map();
    const cancel=()=>{controller?.abort();controller=null;loaded=false;};
    async function load(wanted=offset){
      if(!active()||!box.open||!node.isConnected)return;
      cancel();
      offset=wanted;loaded=false;pageData=new Map();
      const ctl=controller=new AbortController();
      const live=()=>active()&&box.open&&node.isConnected&&controller===ctl;
      const entries=all.slice(Math.max(0,all.length-offset-pageSize),all.length-offset);
      const first=entries[0].day,last=entries.at(-1).day;
      const controls=bar(strong('六份来源核对'),sub(first+' 至 '+last));
      if(all.length>pageSize){
        const earlier=button('reference-earlier','更早'),later=button('reference-later','较近');
        earlier.disabled=offset+pageSize>=all.length;later.disabled=offset===0;
        earlier.onclick=()=>{if(live()&&!earlier.disabled)load(offset+pageSize);};
        later.onclick=()=>{if(live()&&!later.disabled)load(offset-pageSize);};
        controls.append(earlier,later);
      }
      const info=el('div','gc-flags');
      node.replaceChildren(controls,info);
      info.setAttribute('aria-live','polite');
      info.append(sub('正在核对广告组、推广商品、投放及原词回执…'));
      try{
        const batch=await read(first,last,d.source_digest,ctl.signal);
        if(!live())return;
        check(batch?.start_date===first&&batch.end_date===last&&batch.source_digest===d.source_digest&&
          Array.isArray(batch.items)&&batch.items.length===entries.length);
        const alerts=[],validated=new Map(),hashes=new Set();
        let incomplete=0,intraday=0;
        entries.forEach((row,i)=>{
          const detail=batch.items[i];
          const items=sourceReports(d,row,detail);
          check(!hashes.has(detail.detail_digest));hashes.add(detail.detail_digest);
          const findings=sourceDifferences(row,items);
          if(findings.length)alerts.unshift({row,detail,entries:findings});
          if(Object.values(items).some(x=>x.status==='intraday'))intraday++;
          else if(items.group.status!=='ready'||items.product.status!=='ready'||
            Object.values(items).some(x=>['missing','unavailable'].includes(x.status)||
              x.status==='ready'&&reviewMetrics.some(k=>x.values[k]===null)))incomplete++;
          validated.set(row.day,detail);
        });
        pageData=validated;loaded=true;
        controls.append(tag('待核 '+alerts.length+' 天',alerts.length?'warn':''));
        if(incomplete)controls.append(tag('证据不全 '+incomplete+' 天'));
        if(intraday)controls.append(tag('盘中 '+intraday+' 天'));
        info.replaceChildren();
        if(alerts.length){
          const download=button('reference-export','导出本批待核项');
          const error=sub();
          download.onclick=()=>{
            if(!live()||!download.isConnected)return;
            try{exportFlags(d,alerts,first,last);}catch{error.textContent='导出失败，请重新核对。';}
          };
          controls.append(el('span','trp-space'),error,download);
          for(const {row,detail,entries} of alerts){
            const jump=button('reference-flag','');
            jump.dataset.day=row.day;
            jump.append(strong(row.day),el('span','',referenceText(detail.reports,entries)),el('span','','查看来源 ›'));
            jump.onclick=()=>{if(live()&&jump.isConnected)locate(row);};
            info.append(jump);
          }
        }else info.append(sub('本批可核数值未发现符合提示条件的差额。'));
        node.append(sub('比较广告组与推广商品，标出同时高于两者的来源。只有一种投放有明细时也提示偏低的花费或点击。盘中和缺值不补零。'));
      }catch{
        if(!live())return;
        const retry=button('reference-retry','重试');
        retry.onclick=()=>{if(live())load();};
        const message=mark('reference-error',bar('六份来源暂未核实，下方仅对照推广商品和原词。',retry));
        message.setAttribute('role','alert');info.replaceChildren(message);
      }
    }
    return {node,load,cancel:()=>{if(!loaded)cancel();},resume:()=>{if(!loaded)load();},get:day=>pageData.get(day)};
  }

  function render(body,d,active,attribution,box,readSources,references,history,focusDay) {
    const hasEmpty=d.days.some(r=>emptyTerms(r.terms));
    const options={...filters};
    if(readSources)Object.assign(options,{matched:'两表一致',different:'两表有差异'});
    if(!hasEmpty)delete options.empty;
    const metric=select('metric','对照指标',metrics),filter=select('filter','筛选对照日期',options);
    const prev=button('prev','上一页'),next=button('next','下一页'),exp=button('export','导出匹配日');
    const pageText=mark('page',sub()),summary=mark('summary',el('div','gc-summary'));
    const rows=mark('rows',el('tbody',''));
    const head=el('thead','',el('tr','',['美西业务日','整组推广商品','组内全部原词','差额（推广 − 原词）','对照状态']
      .map(name=>el('th','',name))));
    const table=el('div','trp-scroll gc-table',el('table','trp-table',head,rows));
    const blank=mark('empty',el('div','trp-empty','没有符合筛选的日期。'));
    const link=el('a','','亚马逊报告说明');
    link.href='https://advertising.amazon.com/help/G3HEFZYWZF84NPS9';
    link.target='_blank';link.rel='noopener noreferrer';
    const guide=sub('推广商品和原词的曝光量分别统计，保留零点击原词。曝光差额不能解释其他指标的差异，不计入异常。',link);
    const error=mark('export-error',sub());
    error.setAttribute('role','alert');
    let filtered=[],page=1,detail=null;
    const all=d.days.slice().reverse();
    const index=references&&referenceIndex(d,references,box,active,r=>{
      filter.value='all';
      show(Math.floor(all.indexOf(r)/pageSize)+1);
      const trigger=rows.querySelector('[data-cmp=sources][data-day="'+r.day+'"]');
      trigger?.click();
      trigger?.scrollIntoView({block:'nearest'});
    });
    // A zero spend gap can coexist with a real order or sales gap.
    const jumps=new Map();
    const strip=mark('differences',el('div','gc-differences',strong(readSources?'区间两表差异':'区间差异')));
    for(const k of reviewMetrics){
      const n=d.summary[k].different_days;
      if(!n)continue;
      const raw=all[0].difference[k];
      const value=all.length===1?(units(k,raw,true)>0n?'+':'')+display(k,raw):n+' 天';
      const jump=button('diff-'+k,metrics[k]+' '+value);
      jump.setAttribute('aria-label','筛选'+metrics[k]+'有差异的日期，共 '+n+' 天');
      jump.onclick=()=>{
        if(!active()||!box.open||!jump.isConnected)return;
        const clear=metric.value===k&&filter.value==='different';
        metric.value=k;
        filter.value=clear?'all':'different';
        show(1);
      };
      jumps.set(k,jump);
      strip.append(jump);
    }
    if(jumps.size){
      const exportDiff=button('diff-export',readSources?'导出两表差异':'导出区间全部差异');
      exportDiff.title='导出点击、花费和归因差额。曝光可按指标单独导出。';
      exportDiff.onclick=()=>{
        if(!active()||!box.open||!exportDiff.isConnected)return;
        error.textContent='';
        try{download(d,all,null);}catch{error.textContent='差异导出未完成，请重新读取对照。';}
      };
      strip.append(el('span','trp-space'),exportDiff);
    }
    function closeDetail(){
      if(!detail)return;
      detail.controller?.abort();
      detail.toggle.setAttribute('aria-expanded','false');
      detail.row.remove();
      detail=null;
    }
    function addDetail(r,row,cell){
      if(readSources?!r.linked:typeof attribution!=='function'||!eligible(r))return;
      const kind=readSources?'sources':'attribution',label=readSources?'来源明细':'归因拆分';
      const toggle=button(kind,label);
      toggle.setAttribute('data-day',r.day);
      toggle.setAttribute('aria-expanded','false');
      toggle.setAttribute('aria-label',r.day+' '+label);
      cell.append(toggle);
      toggle.onclick=()=>{
        if(!active()||!box.open||!row.isConnected)return;
        const closing=detail?.toggle===toggle;
        closeDetail();
        if(closing)return;
        toggle.setAttribute('aria-expanded','true');
        const node=mark(kind+'-detail',el('div','gc-breakdown'));
        const td=el('td','',node);td.colSpan=5;
        const expanded=el('tr','gc-detail',td);
        row.after(expanded);
        detail={row:expanded,toggle};
        const live=()=>active()&&box.open&&detail?.row===expanded&&expanded.isConnected;
        async function read(){
          if(!live())return;
          node.replaceChildren(sub('正在核对 '+r.day+(readSources?' 的六份来源报表…':' 的两份归因记录…')));
          node.setAttribute('aria-busy','true');
          const top=table.scrollTop;
          try{
            if(readSources)detail.controller=new AbortController();
            const reply=readSources?index?.get(r.day)??await readSources(r.day,d.source_digest,detail.controller.signal):await attribution(r.day);
            if(!live())return;
            if(readSources){
              sourceDetail(node,r,d,reply,live,()=>{
                if(!live())return;
                closeDetail();
                toggle.focus({preventScroll:true});
              },history,detail.controller.signal);
            }else attributionDetail(node,r,d,reply,splitRows(d,r,reply),live);
          }catch{
            if(!live())return;
            const retry=button(kind+'-retry','重新读取');
            retry.onclick=()=>{if(retry.isConnected)read();};
            const message=mark(kind+'-error',el('div','trp-note trp-warning',
              '当日'+label+'未能核实。若回执已更新，请重新查询原词。 ',retry));
            message.setAttribute('role','alert');
            node.replaceChildren(message);
          }finally{
            if(live()){
              node.removeAttribute('aria-busy');
              // Keep the selected day's rows in view without moving the outer
              // drawer or reclaiming the scroll position after a user scroll.
              if(top===table.scrollTop){
                const below=expanded.getBoundingClientRect().bottom-table.getBoundingClientRect().bottom;
                if(below>0)table.scrollTop+=Math.ceil(below);
              }
            }
          }
        }
        return read();
      };
    }
    function show(wanted){
      if(!active())return;
      closeDetail();
      const k=metric.value,state=filter.value;
      for(const opt of filter.children)opt.hidden=opt.value==='basis'?k!=='impressions':opt.value==='different'&&k==='impressions';
      for(const [key,jump] of jumps)jump.setAttribute('aria-pressed',String(key===k&&state==='different'));
      const stats=d.summary[k];
      const offset=k!=='impressions'&&stats.different_days>0&&units(k,stats.difference,true)===0n;
      summary.replaceChildren(strong('区间'+metrics[k]+(money(k)?'（USD）':'')),
        tag('可比 '+stats.comparable_days+' / '+all.length+' 天',stats.comparable_days===all.length?'ok':''),
        tag(k==='impressions'?'按各自报表列示，差额不预警':stats.comparable_days?(readSources?'两表差异 ':'有差异 ')+stats.different_days+' 天':'暂无可比日期',k!=='impressions'&&stats.different_days?'warn':''),
        sub('仅可比日　推广 ',strong(display(k,stats.product)),'　原词 ',strong(display(k,stats.terms)),
          '　差额 ',strong(display(k,stats.difference))),...(offset?[tag('跨日差额相抵','warn')]:[]));
      filtered=all.filter(r=>{
        const reason=classification(r,k);
        return state==='all'||state==='shared'&&r.shared||state==='comparable'&&r.difference[k]!==null||
          state==='missing'&&['receipt','report_empty','no_record','metric'].includes(reason)||reason===state;
      });
      const pages=Math.max(1,Math.ceil(filtered.length/pageSize));
      page=Math.max(1,Math.min(wanted,pages));
      prev.disabled=page<=1;next.disabled=page>=pages;
      prev.hidden=next.hidden=pages===1;
      pageText.textContent=filtered.length+' 天'+(pages>1?' · '+page+' / '+pages+' 页':'');
      exp.disabled=!filtered.length;
      exp.textContent='导出匹配日（'+filtered.length+'）';
      error.textContent='';
      rows.replaceChildren(...filtered.slice((page-1)*pageSize,page*pageSize).map(r=>{
        const type=classification(r,k);
        const cell=el('td','',tag(options[type],type==='different'?'warn':type==='matched'?'ok':''));
        const row=el('tr',type==='different'?'gc-diff':'',
          el('td','',strong(r.day),r.shared&&sub('共享组')),
          renderSide(r.product,k),renderSide(r.terms,k),
          el('td','',strong(display(k,r.difference[k]))),cell);
        if(r.linked&&r.day===focusDay){
          row.setAttribute('data-cmp-day',r.day);row.setAttribute('aria-current','date');
          row.firstElementChild.append(sub('所选来源日'));
        }
        addDetail(r,row,cell);
        return row;
      }));
      blank.hidden=!!filtered.length;table.hidden=!filtered.length;table.scrollTop=0;
    }
    prev.onclick=()=>show(page-1);next.onclick=()=>show(page+1);
    metric.onchange=()=>{if(filter.value==='basis'||filter.value==='different'&&metric.value==='impressions')filter.value='all';show(1);};
    filter.onchange=()=>show(1);
    exp.onclick=()=>{
      if(!active()||!filtered.length)return;
      try{download(d,filtered,metric.value);}catch{error.textContent='导出未完成，请重新读取对照。';}
    };
    body.replaceChildren(
      ...(index?[index.node]:[]),
      ...(jumps.size?[strip]:[]),
      bar(metric,filter,pageText,el('span','trp-space'),prev,next,exp),
      summary,
      ...[knownOutside(all)].filter(Boolean),
      sub(attributionLabel(d.window)+' · 按同一广告组的全部记录核对，不随原词筛选变化。共享组金额不能归给当前子体。'+
        (readSources?'两表仅核对所选指标，原词时间取两份回执中较晚的一份。':'两份回执接收时间可能不同，')+'盘中和缺值日期不比较。'),
      ...(hasEmpty?[sub('定向组空回执表示本组当次查询未返回原词明细，原词金额和差额留空，不计入可比日。')]:[]),
      table,blank,guide,error);
    const selected=focusDay?all.findIndex(r=>r.linked&&r.day===focusDay):-1;
    show(selected>=0?Math.floor(selected/pageSize)+1:1);
    if(selected>=0){
      const row=rows.querySelector('[aria-current=date]');
      if(row)table.scrollTop=Math.max(0,row.offsetTop-table.clientHeight/2);
    }
    if(index)index.load();
    const close=()=>{index?.cancel();closeDetail();};
    close.resume=()=>index?.resume();
    return close;
  }
  function create({data,request,current,attribution,windowDays,sources,references,history,focusDay}){
    const readSources=windowDays!==undefined&&typeof sources==='function'?sources:null;
    const box=mark('panel',el('details','gc-panel'));
    const heading=mark('open',el('summary','','同组逐日对照 · '+attributionLabel(windowDays)+' · 整组'));
    const body=mark('body',el('div','gc-body'));
    box.append(heading,body);
    const scope=readSources?[...pinned,'window','attribution','published_at']:pinned;
    const key=scope.map(k=>data?.[k]);
    let state='idle',closeDetail,dirty=false,generation=0;
    const active=()=>!dirty&&box.isConnected&&current()&&scope.every((k,i)=>data?.[k]===key[i]);
    // The outer product filter is edited independently. Hide old controls,
    // invalidate in-flight replies, and restore only on an explicit reopen.
    box.setDraftPending=value=>{
      if(!!value===dirty)return;
      dirty=!!value;
      box.hidden=dirty;
      if(!dirty)return;
      box.open=false;
      closeDetail?.();
      if(state==='loading'){
        generation++;
        state='idle';
        body.replaceChildren();
        body.removeAttribute('aria-busy');
      }
    };
    async function load(){
      if(!active()||!box.open||state==='loading'||state==='ready')return;
      const which=++generation;
      const live=()=>generation===which&&active();
      state='loading';
      body.setAttribute('aria-busy','true');
      body.replaceChildren(sub('正在核对整组的两份日报…'));
      try{
        verifyPin(data,windowDays);
        const comparison=await request();
        if(!live())return;
        verify(data,comparison,windowDays);
        if(readSources)check(digest(comparison.source_digest));
        state='ready';
        closeDetail=render(body,comparison,live,windowDays===undefined?attribution:null,box,readSources,
          readSources&&typeof references==='function'?references:null,
          readSources&&typeof history==='function'?history:null,focusDay);
      }catch{
        if(!live())return;
        state='error';
        const retry=button('retry','重新读取');retry.onclick=()=>{if(retry.isConnected&&live())return load();};
        const message=mark('error',el('div','trp-note trp-warning','同组对照未能核实，请重试。若回执已更新，请重新查询原词。 ',retry));
        message.setAttribute('role','alert');
        body.replaceChildren(message);
      }finally{if(live())body.removeAttribute('aria-busy');}
    }
    box.ontoggle=()=>{
      if(!box.open)closeDetail?.();
      else if(state==='idle')return load();
      else if(state==='ready')closeDetail?.resume();
    };
    return box;
  }
  window.PilotGroupCompare=Object.freeze({create});
})();
