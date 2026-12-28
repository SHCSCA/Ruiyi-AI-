/* Daily search-term reports use their own Lingxing snapshots and attribution. */
(() => {
  'use strict';
  const sessions = new WeakMap();
  const iso = v => typeof v==='string' && /^\d{4}-\d\d-\d\d$/.test(v) &&
    Number.isFinite(Date.parse(v)) && new Date(v).toISOString().slice(0,10)===v;
  const id = v => typeof v==='string' && /^[1-9]\d{0,30}$/.test(v);
  const count = n => n.toLocaleString('en-US');
  const natural = n => Number.isSafeInteger(n) && n>=0;
  const check = ok => {if (!ok) throw Error('invalid search-term evidence');};
  const subDay = (d,n) => new Date(Date.parse(d)-86400000*n).toISOString().slice(0,10);
  function el(tag,cls,...children) {
    const x=document.createElement(tag);
    if (cls) x.className=cls;
    for (const y of children.flat()) if (y!=null && y!==false) x.append(y);
    return x;
  }
  const div=(cls,...xs)=>el('div',cls,...xs);
  const bar=(...xs)=>div('trp-bar',...xs);
  const sub=(...xs)=>div('trp-sub',...xs);
  const strong=(...xs)=>el('strong','',...xs);
  const space=()=>div('trp-space');
  const chip=(txt,cls='')=>el('span','trp-chip '+cls,txt);
  const note=(txt,warn=false)=>div(warn?'trp-note trp-warning':'trp-note',txt);
  const key=(node,k)=>{node.setAttribute('data-trp',k);return node;};
  function button(k,label,run,cls='') {
    const x=key(el('button','trp-btn '+cls,label),k);
    x.type='button';
    x.onclick=run;
    return x;
  }
  function input(k,label,value,type='search') {
    const x=key(el('input',''),k);
    x.setAttribute('aria-label',label);
    x.placeholder=label;
    x.type=type;
    x.value=value;
    return x;
  }
  function grid(k,head,cells) {
    const cols=el('thead','',el('tr','',head.map(label=>el('th','',label))));
    const rows=el('tbody','',cells.map(row=>el('tr','',row.map(cell=>el('td','',cell??'—')))));
    return key(div('trp-scroll',el('table','trp-table',cols,rows)),k);
  }

  const hash=v=>typeof v==='string' && /^[a-f0-9]{64}$/.test(v);
  const stamp=v=>v?v.slice(0,19).replace('T',' '):'—';
  const time=v=>typeof v==='string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?-0[78]:00$/.test(v) && Number.isFinite(Date.parse(v));
  const width=(a,b)=>(Date.parse(b)-Date.parse(a))/86400000+1;
  const validRange=(a,b,max)=>iso(a)&&iso(b)&&width(a,b)>0&&width(a,b)<=max;
  const types=['SP','SB','SD'];
  const fields=['impressions','clicks','cost','cpc','orders','units','sales','acos','roas'];
  const titles=['曝光','点击','花费','实际 CPC','订单','销量','广告销售额','ACOS','ROAS'];
  const counts=new Set(['impressions','clicks','orders','units']);
  const validValue=(k,v)=>v===null || (counts.has(k)?natural(v):
    typeof v==='string' && /^-?\d{1,256}(?:\.\d{1,100})?$/.test(v));
  const measured=m=>m && ['source','ratio_of_sums'].includes(m.basis) && fields.every(k=>validValue(k,m[k]));
  const labels={ready:'有记录',missing:'缺回执',no_record:'无匹配',empty:'报表为空',intraday:'盘中'};
  // An intraday report with zero original rows is evidence of an empty
  // snapshot, unlike a missing receipt or a filter that returned no hits.
  const liveEmpty=r=>r.status==='intraday'&&r.rows===0;
  const returnedEmpty=d=>d.covered_days>0&&d.days.every(r=>r.status==='missing'||r.rows===0);
  const metricLabel=m=>m.basis==='source'?'领星原行':'按金额汇总';
  // ACOS is already in percentage points. Round only the displayed value, in decimal.
  const denom={acos:'sales',roas:'cost',cpc:'clicks'};
  function problem(m,k) {
    if (!m||!Object.hasOwn(denom,k)) return '';
    const v=m[denom[k]];
    if (v==null) return '分母缺失';
    if (/^-?0+(?:\.0+)?$/.test(String(v))) return '零分母';
    return String(v).startsWith('-')?'负分母':'';
  }
  function decimalText(m,k,grouping=false) {
    if (problem(m,k)) return null;
    const v=m?.[k];
    if (v==null) return null;
    if (counts.has(k)) return grouping?count(v):String(v);
    const [a,b='']=v.replace(/^-/,'').split('.');
    const z=BigInt(a+b.padEnd(2,'0').slice(0,2))+(b[2]>='5'?1n:0n);
    const number=(grouping?count(z/100n):String(z/100n))+'.'+String(z%100n).padStart(2,'0');
    return (v.startsWith('-')&&z?'-':'')+number;
  }
  function show(m,k) {
    const text=decimalText(m,k,true);
    if(text==null)return '—';
    if(counts.has(k))return text;
    const number=text.replace(/^-/,'');
    return (text.startsWith('-')?'−':'')+(k==='acos'?number+'%':k==='roas'?number:'$'+number);
  }
  function figure(m,k) {
    const reason=problem(m,k);
    const name=titles[fields.indexOf(k)];
    if (reason && m.basis==='source' && m[k]!=null) {
      const unit=k==='acos'?'%':k==='roas'?'':' USD';
      return key(el('details','trp-raw',el('summary','', '— · '+reason+' ›'),
        sub(name+' 领星原值 '+m[k]+unit+'，不作为有效比率。')),'source-value');
    }
    const val=el('span','',reason?'— · '+reason:show(m,k));
    if (Object.hasOwn(denom,k)) val.title=name+' · '+metricLabel(m)+(m[k]==null?' · 未返回':'');
    return val;
  }
  function choice(k,label,values,value) {
    const node=key(el('select',''),k);
    node.setAttribute('aria-label',label);
    for (const [v,caption] of values) {
      const option=el('option','',caption);
      option.value=v;
      node.append(option);
    }
    node.value=value;
    return node;
  }
  const size=25;
  function pager(page,total,go,prefix='') {
    const n=Math.max(1,Math.ceil(total/size));
    const prev=button(prefix+'prev','上一页',()=>go(page-1));
    const next=button(prefix+'next','下一页',()=>go(page+1));
    prev.disabled=page===1;
    next.disabled=page>=n;
    return bar(prev,key(el('span','trp-page',page+' / '+count(n)),prefix+'page'),next);
  }
  const validPage=(n,p,rows)=>natural(n) && Array.isArray(rows) && p<=Math.max(1,Math.ceil(n/size)) &&
    rows.length===Math.max(0,Math.min(size,n-(p-1)*size));
  const text=v=>typeof v==='string' && !!v.trim();
  const hasMetrics=q=>q.traffic==='CLICKS_NO_ORDERS'||Object.keys(q).some(k=>/_(min|max)$/.test(k));
  const incomplete=r=>r.product_incomplete===true;
  const scopedDay=r=>r.product_source==='group'||r.term_source==='group';
  const missingGroups=r=>scopedDay(r)&&r.term_received_groups<r.term_expected_groups;
  const emptyGroups=r=>r.term_source==='group'&&r.term_empty_groups>0;
  const onlyEmpty=r=>emptyGroups(r)&&r.term_empty_groups===r.term_received_groups;
  const emptyScope='定向组空回执仅表示该组当次查询未返回原词明细，不能判断点击或花费为零，也不代表其他组为空。';
  const missingTerm=item=>item.term_group_received===false;
  const hasGroupStamp=item=>Object.hasOwn(item,'term_group_received_at');
  const groupStamp=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',year:'numeric',
    month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  const pacificStamp=s=>time(s)&&groupStamp.format(Date.parse(s))===stamp(s);
  // A receipt can contain no *authorized* rows even when it held other terms.
  // This is separate from the product/term link for a particular group.
  // In the pilot the shared report count is projected onto approved groups.
  // Zero visible rows cannot establish that the underlying report was empty.
  const projected=d=>!!d.product&&window.RuiyiFocus?.enabled===true;
  const provider=r=>r?.term_provider==='openapi'?'OpenAPI':r?.term_provider==='mcp'?'MCP':'';
  const nativeMetrics=m=>m.basis==='ratio_of_sums'&&['clicks','cost','orders','sales','units'].every(k=>m[k]!=null);
  const unverified=(d,r)=>!!(d.product&&!r.product_matched&&(incomplete(r)||d.group_id||projected(d)));
  const sameTerm=(a,b)=>['term_id','query','ad_type','campaign_id','group_id','observed_days',
    'source_rows','first_observed','last_observed'].every(k=>a[k]===b[k]) &&
    [...fields,'basis'].every(k=>a.metrics[k]===b.metrics[k]);

  function verifyLinks(d) {
    const p=d.product;
    const attributed=d.days.some(day=>Object.hasOwn(day,'product_source'));
    const counts=['openapi_days','mcp_days','mcp_intraday_days','mcp_after_release_days'];
    const groupDays=d.days.filter(r=>r.product_source==='group').length;
    const termDays=d.days.filter(r=>r.term_source==='group').length;
    const scoped=groupDays>0||termDays>0;
    if(scoped){
      check(attributed&&['partial','unavailable'].includes(d.status)&&time(d.published_at)&&
        p.group_days===groupDays&&p.term_group_days===termDays);
    }else check(!Object.hasOwn(p,'group_days')&&!Object.hasOwn(p,'term_group_days'));
    if(!attributed){
      // Legacy payloads have no source-by-day extension. Never label them MCP.
      check(counts.every(k=>!Object.hasOwn(p,k)));
      return;
    }
    const supplements=[];
    for(const day of d.days){
      const source=day.product_source,stamp=day.product_observed_at;
      check(typeof day.product_intraday==='boolean'&&typeof day.product_after_release==='boolean');
      if(!['captured','empty'].includes(day.product_status)){
        check(source===null && stamp===null && !day.product_matched && !day.product_intraday && !day.product_after_release);
        continue;
      }
      check(day.product_status!=='empty'||!day.product_matched);
      if(source==='openapi'){
        check(!day.product_after_release&&(stamp===null||time(stamp)));
      }else{
        check((source==='mcp'||source==='group')&&time(stamp)&&time(d.published_at)&&stamp.slice(0,10)>=day.day&&
          day.product_intraday===(stamp.slice(0,10)===day.day));
        if(source==='group')check(day.product_status==='captured'&&!day.product_intraday&&pacificStamp(stamp));
        // Public stamps have second precision. A later receipt can share its
        // displayed second with publication.
        const delta=Date.parse(stamp)-Date.parse(d.published_at);
        check(delta===0||day.product_after_release===(delta>0));
        if(source==='mcp')supplements.push(day);
      }
    }
    if(scoped||supplements.length||counts.some(k=>Object.hasOwn(p,k))){
      check(counts.every(k=>natural(p[k]))&&p.mcp_days===supplements.length&&
        p.openapi_days+p.mcp_days+groupDays===p.covered_days&&
        p.mcp_intraday_days===supplements.filter(r=>r.product_intraday).length&&
        p.mcp_after_release_days===supplements.filter(r=>r.product_after_release).length);
    }
  }

  function verify(d,opts,q,selected) {
    if(q.targeted_as_of!=null){
      check(typeof d?.targeted_as_of==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00$/.test(d.targeted_as_of)&&
        Number.isFinite(Date.parse(d.targeted_as_of))&&
        (q.targeted_as_of==='latest'||d.targeted_as_of===q.targeted_as_of));
    }else check(d?.targeted_as_of==null);
    check(d && d.store_id===opts.store && d.stage===opts.stage && d.release_id===opts.release &&
      d.independent_snapshot===true && ['lingxing-mcp','lingxing-openapi','lingxing-mixed'].includes(d.source) &&
      d.attribution==='provider_default' &&
      d.timezone==='America/Los_Angeles' && d.currency==='USD' && hash(d.evidence_id) &&
      (!q.evidence_id || q.evidence_id===d.evidence_id) && d.page===q.page && d.page_size===size &&
      d.ad_type===q.ad_type && (d.campaign_id??'')===(q.campaign_id??'') &&
      (d.group_id??'')===(q.group_id??'') && (d.search??'')===(q.search??'') &&
      d.start_date===q.start_date && d.end_date===q.end_date &&
      ['ready','empty','partial','unavailable'].includes(d.status) &&
      d.expected_days===width(q.start_date,q.end_date) && d.days?.length===d.expected_days);
    if(Object.hasOwn(d,'metric_filter_blocked')){
      check(typeof d.metric_filter_blocked==='boolean');
      if(d.metric_filter_blocked)check(!selected&&hasMetrics(q)&&!q.include_partial&&
        ['partial','unavailable'].includes(d.status)&&d.total===0);
    }
    const typed=d.source!=='lingxing-mcp';
    if(typed)check(opts.product&&d.ad_type==='SP'&&time(d.published_at));
    let closed=0,live=0,native=0,latest=-Infinity;
    const days=new Map();
    for(const row of d.days) {
      check(row && iso(row.day) && row.day>=q.start_date && row.day<=q.end_date && !days.has(row.day));
      // Product membership and the term report may come from different
      // providers. A targeted roster alone never unlocks an OpenAPI group.
      if(typed){
        check(Object.hasOwn(row,'term_provider')&&(row.status==='missing'?row.term_provider===null:
          ['openapi','mcp'].includes(row.term_provider)&&pacificStamp(row.received_at)));
        if(row.term_provider==='openapi'){
          check(row.product_matched&&row.product_status==='captured'&&['openapi','mcp'].includes(row.product_source)&&
            !Object.hasOwn(row,'term_source')&&Date.parse(row.received_at)<=Date.parse(d.published_at));
          native++;
        }
      }else check(!Object.hasOwn(row,'term_provider'));
      check(!Object.hasOwn(row,'term_group_received')&&!Object.hasOwn(row,'term_group_empty')&&!hasGroupStamp(row)&&
        (!Object.hasOwn(row,'term_source')||row.term_source==='group'));
      if(Object.hasOwn(row,'term_empty_groups')){
        const n=row.term_empty_groups;
        check(emptyGroups(row)&&natural(n)&&row.product_matched&&n<=row.term_received_groups&&
          (onlyEmpty(row)?row.rows===0&&row.status==='empty':
            row.status==='ready'&&row.rows>=row.term_received_groups-n));
      }
      if(scopedDay(row)){
        const expected=row.term_expected_groups,received=row.term_received_groups;
        check(opts.product&&incomplete(row)&&natural(expected)&&natural(received)&&received<=expected&&
          (!q.group_id||expected<=1)&&(!row.product_matched||expected>0)&&
          (!row.rows||received>0)&&
          (row.status==='missing'?received===0:row.term_source==='group'?pacificStamp(row.received_at):received===expected));
      }else check(!Object.hasOwn(row,'term_expected_groups')&&!Object.hasOwn(row,'term_received_groups'));
      if(Object.hasOwn(row,'product_incomplete')){
        check(opts.product&&typeof row.product_incomplete==='boolean'&&
          (!incomplete(row)||['partial','unavailable'].includes(d.status)&&
            (!row.product_matched||row.product_status==='captured')));
      }
      if(row.status==='missing') check(row.received_at===null && row.rows===null);
      else {
        check(time(row.received_at) && natural(row.rows) &&
          (row.status==='intraday'?row.day===row.received_at.slice(0,10):row.day<row.received_at.slice(0,10)));
        latest=Math.max(latest,Date.parse(row.received_at));
        if(row.status==='intraday') live++;
        else {
          check(row.status===(row.rows?'ready':'empty'));
          closed++;
        }
      }
      days.set(row.day,row);
    }
    check(closed+live===d.covered_days && (d.closed_days==null||d.closed_days===closed) &&
      (d.intraday_days==null||d.intraday_days===live) &&
      (d.covered_days?time(d.observed_at)&&Date.parse(d.observed_at)===latest:d.observed_at===null) &&
      (!['ready','empty'].includes(d.status)||closed===d.expected_days) &&
      (d.covered_days>0)===(d.status!=='unavailable'));
    if(typed)check(native>0&&(d.source==='lingxing-openapi'?native===d.covered_days:native<d.covered_days));
    const p=opts.product;
    if (p) {
      const a=d.product;
      check(a && a.channel==='SP' && a.supported===true && a.metrics_basis==='group_on_linked_days' &&
        (a.child_asin??null)===(p.child_asin??null) && (a.parent_asin??null)===(p.parent_asin??null) &&
        a.category===p.category && a.unassigned===p.unassigned &&
        d.days.every(r=>typeof r.product_matched==='boolean' && text(r.product_status)) &&
        a.covered_days===d.days.filter(r=>['captured','empty'].includes(r.product_status)).length &&
        a.matched_days===d.days.filter(r=>r.product_matched).length &&
        a.available_days===d.days.filter(r=>r.product_matched&&r.status!=='missing').length &&
        a.matched_days<=a.covered_days);
      verifyLinks(d);
    } else check(!d.product);
    const validChildren=x=>natural(x.product_count) && Array.isArray(x.child_asins) &&
      x.child_asins.length>0 && x.child_asins.length<=x.product_count &&
      x.child_asins.every(id=>/^[A-Z0-9]{10}$/.test(id) && (!p.child_asin || p.child_asin===id)) &&
      x.child_asins.length===new Set(x.child_asins).size;
    const scoped=x=>!p || (x.ad_type==='SP' && validChildren(x) && x.shared===(x.product_count>1) &&
      Array.isArray(x.linked_dates) && x.linked_dates.length===x.observed_days &&
      x.linked_dates.every((day,i)=>days.get(day)?.product_matched && days.get(day).rows>0 &&
        (!i || x.linked_dates[i-1]<day)) && x.linked_dates[0]===x.first_observed &&
      x.linked_dates.at(-1)===x.last_observed && Array.isArray(x.match_types));
    const term=x=>x && scoped(x) && hash(x.term_id) && text(x.query) && id(x.campaign_id) && id(x.group_id) &&
      types.includes(x.ad_type) && (q.ad_type==='ALL'||q.ad_type===x.ad_type) &&
      (!q.campaign_id||x.campaign_id===q.campaign_id) && (!q.group_id||x.group_id===q.group_id) &&
      natural(x.source_rows) && natural(x.observed_days) && x.source_rows>=x.observed_days &&
      x.observed_days>0 && x.observed_days<=d.covered_days && x.first_observed<=x.last_observed &&
      [x.first_observed,x.last_observed].every(day=>days.get(day)?.rows>0) && measured(x.metrics)&&
      (!typed||!x.linked_dates.every(day=>days.get(day).term_provider==='openapi')||nativeMetrics(x.metrics));
    if(!selected) {
      check(validPage(d.total,q.page,d.items) && (!['empty','unavailable'].includes(d.status)||!d.total));
      const ids=new Set();
      for (const x of d.items) {
        check(term(x) && !ids.has(x.term_id));
        ids.add(x.term_id);
      }
      return;
    }
    check(term(d.term) && sameTerm(d.term,selected) && d.term.term_id===q.term_id &&
      d.detail_date===q.detail_date && days.has(d.detail_date) &&
      d.items?.length===d.expected_days && d.total===d.expected_days &&
      validPage(d.target_total,q.page,d.targets));
    if (p) check(d.daily_basis==='whole_group' && d.term.product_count===selected.product_count &&
      ['child_asins','linked_dates','match_types'].every(k=>d.term[k].join('|')===selected[k].join('|')));
    const dates=new Set(), observed=[], children=new Set();
    let rows=0;
    for (const item of d.items) {
      const rec=days.get(item.day);
      check(rec && !dates.has(item.day) &&
        !['term_source','term_expected_groups','term_received_groups','term_empty_groups'].some(k=>Object.hasOwn(item,k))&&
        (!Object.hasOwn(item,'term_provider')||typed&&item.term_provider===rec.term_provider));
      dates.add(item.day);
      if(Object.hasOwn(item,'term_group_empty')){
        check(item.term_group_empty===true&&emptyGroups(rec)&&item.term_group_received===true&&
          item.linked===true&&item.status==='empty'&&item.source_rows===0&&item.metrics===null&&
          hasGroupStamp(item));
      }else check(!onlyEmpty(rec)||!item.term_group_received);
      // Older snapshots carried the day card timestamp even if the selected
      // group had no receipt. New missing rows must have no group values at all.
      const missingReceipt=missingTerm(item)&&hasGroupStamp(item);
      if(scopedDay(rec)&&rec.product_matched){
        check(typeof item.term_group_received==='boolean'&&
          (item.term_group_received?item.linked&&rec.term_received_groups>0&&rec.status!=='missing':
            item.metrics===null&&(!item.linked||missingGroups(rec))));
        if(missingReceipt){
          check(item.term_group_received_at===null&&item.received_at===null&&
            item.status==='missing'&&item.source_rows===null);
        }else if(hasGroupStamp(item)){
          const at=item.term_group_received_at;
          check(pacificStamp(at)&&Date.parse(at)<=Date.parse(rec.received_at)&&
            (rec.status==='intraday'?at.slice(0,10)===rec.day:at.slice(0,10)>rec.day));
        }
      }else check(!Object.hasOwn(item,'term_group_received')&&!hasGroupStamp(item));
      if(!missingReceipt)check(item.received_at===rec.received_at);
      if(p) check((item.product_source??null)===(rec.product_source??null) &&
        typeof item.linked==='boolean' && (item.linked?rec.product_matched && validChildren(item):
        item.product_count===null && item.child_asins?.length===0));
      if (item.metrics!==null) {
        if(p&&(window.RuiyiFocus?.enabled===true||incomplete(rec)))check(item.linked);
        check(['ready','intraday'].includes(item.status) && item.status===rec.status &&
          measured(item.metrics) && natural(item.source_rows) && item.source_rows>0 && item.source_rows<=rec.rows&&
          (rec.term_provider!=='openapi'||nativeMetrics(item.metrics)));
        if (!p||item.linked) {
          // A group may advertise different children on different days.
          // Only a day with this exact query contributes to the list's choices.
          if(p){
            check(item.product_count<=selected.product_count&&
              item.child_asins.every(asin=>selected.child_asins.includes(asin)));
            for(const asin of item.child_asins)children.add(asin);
          }
          observed.push(item.day);
          rows+=item.source_rows;
        }
      } else if(!missingReceipt) {
        check(item.status===(item.term_group_empty?'empty':rec.status==='ready'?'no_record':rec.status) &&
          item.source_rows===(item.status==='missing'?null:0));
      }
      if (item.day===d.detail_date) check(d.target_total===(item.source_rows??0));
    }
    observed.sort();
    if(p) check(observed.join('|')===selected.linked_dates.join('|')&&children.size===selected.child_asins.length);
    check(rows===selected.source_rows && observed.length===selected.observed_days &&
      observed[0]===selected.first_observed && observed.at(-1)===selected.last_observed);
    const evidence=new Set();
    const reordered=days.get(d.detail_date).term_provider==='openapi';
    for (const row of d.targets) {
      const k=row.page+'-'+row.row;
      check(['keyword','target','other'].includes(row.target_type) && measured(row.metrics) &&
        (!reordered||row.target_type!=='other'&&nativeMetrics(row.metrics))&&
        natural(row.page) && row.page>0 && natural(row.row) && row.row>=2 && row.row<=201 && !evidence.has(k));
      evidence.add(k);
    }
  }

  // Product membership is the origin of this list, even if no search
  // terms were reported. Never derive a group from a visible word row.
  const dayMetrics={clicks:'点击',cost:'花费',orders:'订单',sales:'广告销售额',units:'件数',impressions:'曝光'};
  const dailySources={openapi:'OpenAPI',account:'MCP 共用',group:'MCP 定向组'};
  const peerKeys=['store_id','release_id','stage','ad_type','start_date','end_date','targeted_as_of',
    'evidence_id','currency','timezone','attribution'];
  const groupKey=row=>row.campaign_id+'/'+row.group_id;
  function groupStatus(s){
    if(s.status==='empty')return s.source==='group'?'定向组空回执':'源报表为空';
    return {ready:'有明细',intraday:'盘中',no_record:'本组无匹配',missing:'缺回执',unavailable:'待核实'}[s.status];
  }
  function checkGroupPage(parent,p,day,page){
    check(p&&peerKeys.every(k=>p[k]===parent[k])&&p.attribution==='provider_default'&&
      p.ad_type==='SP'&&p.basis==='whole_group'&&iso(day)&&p.day===day&&p.page===page&&
      p.page_size===20&&natural(p.total)&&p.total>0&&page>=1&&page<=Math.ceil(p.total/20)&&
      Array.isArray(p.items)&&p.items.length===Math.min(20,p.total-(page-1)*20));
    const card=parent.days.find(r=>r.day===day);
    check(card?.product_matched===true);
    if(natural(card.term_expected_groups))check(p.total===card.term_expected_groups);
    const seen=new Set();
    for(const r of p.items){
      check(id(r.campaign_id)&&id(r.group_id)&&!seen.has(groupKey(r))&&typeof r.shared==='boolean');
      seen.add(groupKey(r));
      for(const k of ['product','terms']){
        const s=r[k];
        check(s&&typeof s.status==='string'&&['ready','intraday','empty','no_record','missing','unavailable'].includes(s.status));
        if(s.status==='missing'||s.status==='unavailable'){
          check(s.source===null&&s.received_at===null&&s.rows===null&&s.values===null);
          continue;
        }
        check(typeof s.source==='string'&&Object.hasOwn(dailySources,s.source)&&natural(s.rows)&&
          pacificStamp(s.received_at)&&s.received_at.slice(0,10)>=day&&
          (s.received_at.slice(0,10)===day)===(s.status==='intraday'));
        if(s.source==='group')check(Date.parse(s.received_at)<=Date.parse(parent.targeted_as_of));
        const at=k==='terms'?card.received_at:card.product_observed_at;
        if(s.source!=='group')check(s.received_at===at);
        else check(at&&Date.parse(s.received_at)<=Date.parse(at));
        if(!s.rows)check(s.values===null&&['empty','no_record','intraday'].includes(s.status));
        else check(['ready','intraday'].includes(s.status)&&s.values&&Object.keys(s.values).length===6&&
          Object.keys(dayMetrics).every(m=>Object.hasOwn(s.values,m)&&validValue(m,s.values[m])));
      }
    }
  }
  // Preserve the provider's decimal strings in the export and use integer
  // arithmetic for a signed difference. Partial and live inputs stay blank.
  function groupDifference(r,k){
    const m=r.product,n=r.terms;
    if(m.status!=='ready'||n.status!=='ready'||m.values[k]===null||n.values[k]===null)return null;
    if(counts.has(k))return String(m.values[k]-n.values[k]);
    const [x,y]=[m.values[k],n.values[k]];
    const size=Math.max(2,...[x,y].map(s=>s.split('.')[1]?.length||0));
    const scaled=s=>{const [a,b='']=s.split('.');return BigInt(a+b.padEnd(size,'0'));};
    const value=scaled(x)-scaled(y),digits=String(value<0n?-value:value).padStart(size+1,'0');
    return (value<0n?'−':'')+digits.slice(0,-size)+'.'+digits.slice(-size);
  }
  function dayExports(parent,day,items){
    const cols=Object.entries(dayMetrics);
    const header=['店铺','商品版本','美西业务日','选择的父 ASIN','选择的子 ASIN','活动 ID','广告组 ID','共享组',
      '推广商品来源','推广商品状态','推广商品接收（美西）','原词来源','原词状态','原词接收（美西）',
      ...cols.flatMap(([k,name])=>{
        const unit=counts.has(k)?'':' USD';
        return ['推广商品'+name+unit,'原词'+name+unit,name+'差额'+unit];
      }),'查询开始美西日','查询截止美西日','定向回执截止（UTC）','证据编号','统计口径'];
    const vals=s=>[dailySources[s.source],groupStatus(s),s.received_at];
    const grid=[header,...items.map(r=>[parent.store_id,parent.release_id,day,parent.product.parent_asin,parent.product.child_asin,
      "'"+r.campaign_id,"'"+r.group_id,r.shared?'是':'否',...vals(r.product),...vals(r.terms),
      ...cols.flatMap(([k])=>[r.product.values?.[k],r.terms.values?.[k],groupDifference(r,k)?.replace('−','-')]),
      parent.start_date,parent.end_date,parent.targeted_as_of,"'"+parent.evidence_id,'整组 · 领星默认归因 · 推广商品减原词'])];
    const text=grid.map(row=>row.map(x=>'"'+String(x??'').replaceAll('"','""')+'"').join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff',text],{type:'text/csv;charset=utf-8'}));
    const a=el('a','');a.href=url;a.download='SP来源组-'+day+'-'+parent.evidence_id.slice(0,12)+'.csv';
    try{a.click();}finally{setTimeout(()=>URL.revokeObjectURL(url),1200);}
  }
  function groupDayPanel(data,current,request,selectGroup){
    const host=key(div('trp-group-day'),'group-day-panel');
    host.hidden=true;
    let previous=null,ctl=null;
    const cancel=()=>{
      ctl?.abort();ctl=null;host.hidden=true;host.replaceChildren();
      previous?.setAttribute('aria-expanded','false');previous=null;
    };
    function open(day,trigger){
      if(!current()||!trigger.isConnected||!data.days.some(r=>r.day===day&&r.product_matched))return;
      cancel();previous=trigger;trigger.setAttribute('aria-expanded','true');host.hidden=false;
      const pages=new Map();
      let total=null;
      const close=button('group-day-close','收起',()=>{
        if(current()&&close.isConnected){cancel();trigger.focus({preventScroll:true});}
      },'trp-link');
      const capacity=()=>Math.ceil(total/20);
      async function piece(page,signal){
        if(pages.has(page))return pages.get(page);
        const value=await request(day,page,signal);
        check(!signal.aborted&&current());
        checkGroupPage(data,value,day,page);
        if(total===null)total=value.total;
        check(value.total===total);
        const keys=new Set([...pages.values()].flatMap(s=>s.items.map(groupKey)));
        check(!value.items.some(r=>keys.has(groupKey(r))));
        pages.set(page,value);
        return value;
      }
      const title=strong(day+' · 已核实来源组');
      const cents=(s,k)=>s.values?.[k]==null?'—':(counts.has(k)?count(s.values[k]):'$'+s.values[k]);
      const gap=r=>['sales','orders','clicks','cost','units'].filter(k=>{
        const v=groupDifference(r,k);
        return v!==null&&!/^0(?:\.0+)?$/.test(v);
      });
      const info=(s,terms=false)=>div('trp-receipt-note',chip(terms&&s.status==='missing'?'缺原词回执':groupStatus(s),s.status==='ready'?'ok':'warn'),
        s.source&&sub(dailySources[s.source]+' · '+stamp(s.received_at)));
      async function showPage(page){
        if(!current()||!host.isConnected||previous!==trigger)return;
        ctl?.abort();const token=ctl=new AbortController();
        const live=()=>!token.signal.aborted&&token===ctl&&current()&&host.isConnected&&previous===trigger;
        host.replaceChildren(bar(title,space(),close),sub('正在核对推广商品与原词回执…'));
        try{
          const reply=await piece(page,token.signal);
          if(!live())return;
          const error=sub();error.setAttribute('role','alert');
          const prev=button('group-day-prev','上一页',()=>{if(live()&&prev.isConnected)showPage(page-1);});
          const next=button('group-day-next','下一页',()=>{if(live()&&next.isConnected)showPage(page+1);});
          prev.disabled=page===1;next.disabled=page===capacity();
          const save=button('group-day-export','导出当日全部组',async()=>{
            if(!save.isConnected||save.disabled||!live())return;
            save.disabled=true;error.textContent='';
            try{
              const all=[];
              for(let i=1;i<=capacity();i++){
                if(!live())return;
                all.push(...(await piece(i,token.signal)).items);
              }
              if(!live())return;
              check(all.length===total&&new Set(all.map(groupKey)).size===total);
              dayExports(data,day,all);
            }catch{if(live())error.textContent='导出未完成，请重新核对当日回执。';}
            finally{if(live())save.disabled=false;}
          },'trp-monitor');
          const text=bar(title,sub(total+' 个组'),space(),error,save,prev,sub(page+' / '+capacity()),next,close);
          const lines=reply.items.map(r=>{
            const inspect=button('group-day-select','只看本组',()=>{
              if(live()&&inspect.isConnected)selectGroup(r,day);
            },'trp-link');
            const diff=gap(r);
            const result=diff.length?chip(dayMetrics[diff[0]]+'有差异','warn'):
              r.product.status==='ready'&&r.terms.status==='ready'&&
              ['sales','orders','clicks','cost','units'].every(k=>groupDifference(r,k)!==null)?chip('点击、花费和归因一致','ok'):sub('不可完整比较');
            const split=k=>div('trp-group-value',strong(cents(r.product,k)),sub(cents(r.terms,k)));
            return [div('trp-group-ident',strong(r.group_id),sub('活动 '+r.campaign_id),
              r.shared&&chip('共享组','warn')),info(r.product),info(r.terms,true),split('clicks'),split('cost'),
              split('orders'),split('sales'),div('',result,div('',inspect))];
          });
          const table=grid('group-day-rows',['广告组 ID / 活动','推广商品回执','原词回执','点击','花费','订单','广告销售额','对照'],lines);
          table.querySelectorAll('tbody tr').forEach((row,i)=>row.dataset.groupId=reply.items[i].group_id);
          host.replaceChildren(text,
            sub('每列上行为整组推广商品，下行为整组原词。按领星默认归因，不受原词筛选影响，不分摊至商品。缺少明细留空。'),
            table);
        }catch{
          if(!live())return;
          const notice=key(note('来源组证据未通过核对，原词列表保持不变。请重新读取。',true),'group-day-error');
          notice.setAttribute('role','alert');
          host.replaceChildren(bar(title,space(),close),notice);
        }
      }
      return showPage(1);
    }
    function trigger(row){
      if(!row.product_matched)return '—';
      const node=button('group-day-open','查看来源组',()=>open(row.day,node),'trp-link');
      node.setAttribute('data-day',row.day);node.setAttribute('aria-expanded','false');
      node.setAttribute('aria-label',row.day+' 查看来源组');
      return node;
    }
    return {host,trigger,cancel};
  }

  function coverage(d,groupDay=null) {
    const dates=[...d.days].sort((a,b)=>b.day.localeCompare(a.day));
    const pending=d.expected_days-d.covered_days, live=dates.filter(x=>x.status==='intraday').length;
    const partial=dates.filter(incomplete).length;
    const emptyLive=dates.filter(r=>liveEmpty(r)&&!incomplete(r)&&!unverified(d,r)).length;
    const emptyLiveLabel=projected(d)?'原词盘中无匹配':'原词盘中空回执';
    const tip=d.metric_filter_blocked?'区间回执未齐':returnedEmpty(d)?emptyLive?'盘中空回执':'已取报表为空':d.status==='unavailable'?'未取得原词日报':
      d.status==='partial'?'仅列已观察小计':d.status==='empty'?'当前查询无匹配':'原词日报已覆盖';
    const adState={captured:'已采集',empty:'空回执',missing:'缺报表',intraday_only:'仅盘中',unprojected:'未核明细',conflict:'有冲突',unsupported:'未接入'};
    const p=d.product;
    const groups=dates.filter(scopedDay);
    const linkage=r=>{
      const source=r.product_source==='group'?'定向组名册':r.product_source==='openapi'?'OpenAPI':r.product_source==='mcp'?'MCP':'';
      return div('',source?strong(source+' · '+(r.product_intraday?'盘中':adState[r.product_status])):adState[r.product_status]||'待核',
        r.product_observed_at&&sub(stamp(r.product_observed_at),r.product_after_release?' · 发布后':''));
    };
    const trial=window.RuiyiFocus?.enabled===true;
    const hideCount=trial||partial>0;
    const association=r=>scopedDay(r)&&r.product_matched&&d.group_id?'本组已关联':incomplete(r)?(r.product_matched?'部分来源组已核实':'来源组归属未核实'):
      r.product_matched?'已关联':['captured','empty'].includes(r.product_status)?'无商品匹配':'未核实';
    const receiptState=r=>r.status==='missing'?labels.missing:onlyEmpty(r)?'定向组空回执':missingGroups(r)&&!r.rows?'部分组原词未取':unverified(d,r)?
      (r.status==='intraday'?'已收盘中回执':'已收原词回执'):
      projected(d)&&!r.rows&&!r.term_source?(liveEmpty(r)?'盘中无匹配':'已核范围无匹配'):
      incomplete(r)&&!r.rows?'已核范围无匹配':liveEmpty(r)?'盘中空回执':labels[r.status];
    const groupCoverage=r=>!scopedDay(r)?(r.status==='missing'?'缺原词回执':'共用原词回执'):div('',
      r.status==='missing'?'缺原词回执':r.term_source==='group'?'定向组原词':'共用原词回执',
      sub(r.term_expected_groups?'已取 '+r.term_received_groups+' / '+r.term_expected_groups+' 组':'无可核实来源组',
        emptyGroups(r)?' · 其中 '+count(r.term_empty_groups)+' 组空回执':''));
    const evidence=key(el('details','trp-receipts',
      el('summary','',groups.length?'逐日回执':'原词日报 · '+count(d.covered_days)+' / '+count(d.expected_days)+' 天',
        groupDay&&' · 查看来源组'),
      grid('receipts',['美西业务日','原词日报',...(hideCount?[]:['全店原始行数']),groups.length?'当日汇总接收（美西）':'回执接收时间（美西）',...(p?['推广商品报表','商品关联']:[]),
        ...(groups.length?['原词来源组覆盖']:[]),...(groupDay?['核对']:[])],dates.map(r=>
        [r.day,provider(r)?provider(r)+' · '+receiptState(r):receiptState(r),...(hideCount?[]:[r.rows===null?'—':count(r.rows)]),stamp(r.received_at),
          ...(p?[linkage(r),association(r)]:[]),...(groups.length?[groupCoverage(r)]:[]),
          ...(groupDay?[groupDay.trigger(r)]:[])]))),'coverage');
    if(groupDay){
      evidence.append(groupDay.host);
      evidence.ontoggle=()=>{if(!evidence.open)groupDay.cancel();};
    }
    if (p) {
      const span=(label,n)=>n>0?label+' '+count(n)+' 天':'';
      const join=(...parts)=>parts.filter(Boolean).join(' · ');
      const origin=d.source!=='lingxing-mcp'&&key(sub(join('原词',
        span('OpenAPI',dates.filter(r=>r.term_provider==='openapi').length),
        span('MCP',dates.filter(r=>r.term_provider==='mcp').length),
        groups.length&&span('缺回执',pending))),'term-sources');
      const method=join(span('OpenAPI',p.openapi_days??dates.filter(r=>r.product_source==='openapi').length),span('MCP 补充',p.mcp_days),
        span('推广商品盘中',p.mcp_intraday_days));
      const later=join(span('推广商品发布后采集',p.mcp_after_release_days),
        d.after_release&&'原词日报含版本发布后采集的数据');
      if(groups.length){
        // A group-only roster is a valid scope, not a missing account report.
        // Count product and term receipts separately; the dates may overlap.
        const short=groups.filter(r=>missingGroups(r)&&r.status!=='missing').length;
        const empty=groups.filter(emptyGroups).length;
        const uncertain=dates.filter(r=>incomplete(r)&&(!scopedDay(r)||!r.product_matched)).length;
        const productLive=dates.filter(r=>r.product_intraday).length;
        const gap=join(span('来源组原词未取齐',short),span('商品关联待核',uncertain),
          span('推广商品盘中',productLive),span('原词盘中',live-emptyLive),span(emptyLiveLabel,emptyLive));
        const source=(id,name,n,scoped)=>{
          const label=join(name,span('定向',scoped),span('共用',n-scoped),span('缺回执',d.expected_days-n));
          return key(n<d.expected_days?chip(label,'warn'):sub(label),id);
        };
        evidence.append(
          key(sub('定向组名册 ',count(p.group_days),' 天 · 定向组原词 ',count(p.term_group_days),' 天。已取小计不能代表整店。'),'group-scope'),
          sub(join('推广商品回执 '+count(p.covered_days)+' / '+count(d.expected_days)+' 天',method,
            '原词日报 '+count(d.covered_days)+' / '+count(d.expected_days)+' 天',
            '可核对的关联日 '+count(p.available_days)+' 天',later)));
        return div('trp-basis',
          key(bar(strong(d.group_id?'SP 本组回执':'SP 关联组回执'),
            chip('商品已关联 '+count(p.matched_days)+' / '+count(d.expected_days)+' 天',p.matched_days<d.expected_days?'warn':''),
            source('product-sources','推广商品',p.covered_days,p.group_days),
            origin||source('term-sources','原词',d.covered_days,p.term_group_days),gap&&chip(gap,'warn'),space(),evidence),
          'scope-summary'),
          key(sub('美西时间 · USD · 仅含已核实关联日的组内原词小计，按领星默认归因，不分摊给子体。'),'partial-scope'),
          empty>0&&key(sub('有定向组空回执的日期 ',count(empty),' 天。',emptyScope),'empty-groups'));
      }
      return div('trp-basis',bar(strong('SP 推广商品'),chip(p.covered_days+' / '+d.expected_days+' 天有回执',
          !partial&&p.covered_days===d.expected_days&&!d.days.some(r=>r.product_intraday)?'ok':'warn'),
          method&&sub((origin?'商品关联 · ':'共用 · ')+method),origin,sub('可核对商品与原词的关联日 ',p.available_days,' 天'),
          pending>0&&chip(span('原词缺回执',pending),'warn'),
          emptyLive>0&&chip(emptyLiveLabel+' '+emptyLive+' 天','warn'),space(),evidence),
        partial>0&&key(note('部分来源组未核实，以下仅含已核实的关联日。涉及 '+count(partial)+' 个美西日。',true),'partial-scope'),
        sub('美西时间 · USD · 推广商品记录只用于按日关联。金额来自组内原词日报，采用领星默认归因，不分摊给子体。',later));
    }
    return div('trp-basis',
      bar(strong(d.start_date+' 至 '+d.end_date),chip(tip,d.status==='partial'||!d.covered_days?'warn':'ok'),
        d.after_release===true && chip('版本发布后采集','warn'),
        pending?sub('原词日报未取得 ',count(pending),' 天'):null,
        live&&!returnedEmpty(d)?sub('盘中 ',count(live),' 天',emptyLive?' · 其中 '+emptyLive+' 天为空回执':''):null,
        space(),sub(d.observed_at?'美西接收至 '+stamp(d.observed_at):'接收时间未取得'),evidence),
      sub('美西时间 · USD · 领星报表默认归因。原词日报与广告操作日志独立采集，覆盖日期可能不同。'));
  }

  const pair=(m,a,b)=>div('trp-values',div('trp-primary-value',figure(m,a)),sub(figure(m,b)));
  const numeric=m=>[pair(m,'impressions','clicks'),pair(m,'cost','cpc'),pair(m,'orders','units'),
    strong(show(m,'sales')),pair(m,'acos','roas')];
  const metricsHead=['曝光 / 点击','花费 / CPC','订单 / 销量','广告销售额','ACOS / ROAS'];
  function group(x) {
    const g=div('trp-group',strong(x.group_name||'组 '+x.group_id),
      sub(x.campaign_name===x.group_name?'组 ID '+x.group_id:x.campaign_name||'活动 '+x.campaign_id));
    g.title='活动 ID '+x.campaign_id+'　广告组 ID '+x.group_id;
    return g;
  }
  const matchNames={EXACT:'精准',PHRASE:'词组',BROAD:'广泛',TARGET:'商品定向',UNKNOWN:'待核'};
  function monitor(term,join) {
    if (!join) return null;
    if (term.query==='原词含受限信息'||window.RuiyiFocus?.enabled===true&&term.query.includes('[受限商品]'))
      return sub('原词受限，无法加入');
    if (term.query.length>160 || /[\x00-\x1f\x7f]/.test(term.query)) return sub('请手动维护 160 字内的核心词');
    return button('join','加入核心词',()=>join(term),'trp-monitor');
  }
  function directory(d,go,open,join,download,review,compare,source) {
    if(d.metric_filter_blocked&&d.days.some(scopedDay))return key(note(
      '定向组仅覆盖已核实的关联日。请在“更多条件”中勾选“允许按已取得小计筛选”后再查询，缺失值不参与匹配。',true),'metric-blocked');
    if(d.metric_filter_blocked)return key(note('所选区间的回执未齐或仍在盘中，暂不能按完整区间筛选。'+
      '请缩小日期范围，或在“更多条件”中勾选“允许按已取得小计筛选”后再查询。缺失值不参与匹配。',true),'metric-blocked');
    const limited=d.product&&(d.days.some(incomplete)||d.group_id&&d.days.some(r=>!r.product_matched));
    const lead=bar(strong(source?'各组表现':'客户搜索原词'),
                   d.total>0&&sub(count(d.total),' 个组词组合 · 同词在不同广告组分别统计'),space(),
                   d.total>0 && download,d.total>0 && pager(d.page,d.total,go));
    if (!d.total) {
      const msg = d.status==='unavailable'?'所选时间没有可用回执，不能据此判断是否有搜索。':
        projected(d)&&!d.product.available_days&&d.product.matched_days>0?
          '已核实商品关联的日期缺少原词回执，其他日期的回执不能证明这些日期有没有搜索词。':
        limited&&!d.product.available_days?'已收到原词回执，但未核实来源组与该商品的关联，不能判断是否有搜索词。':
        projected(d)&&!d.product.matched_days?'已收到原词回执，所选商品没有匹配的来源组，不能判断是否有搜索词。':
        d.days.some(missingGroups)?'来源组的原词回执尚未取齐，不能据此判断缺回执的组是否有搜索词。':
        d.days.some(onlyEmpty)&&returnedEmpty(d)?'已核实的定向组原词回执为空。未取得的明细保留为空，不计作零投放。':
        limited?'已核实的关联日未匹配到符合条件的原词。未核实的来源组不参与判断。':
        d.product&&d.group_id&&returnedEmpty(d)?'已取得的回执中，该来源组没有匹配的原词。'+
          (d.covered_days<d.expected_days?'其余日期缺回执。':'')+'不能据此判断搜索量为零。':
        projected(d)&&returnedEmpty(d)?'已取得的回执中，该商品的关联组没有匹配的原词。不能据此判断搜索量为零。':
        returnedEmpty(d)?(d.days.some(liveEmpty)?'已收到盘中空回执，暂未返回客户搜索原词。':
          '已取得的原词报表均为空。')+(d.covered_days<d.expected_days?'其余日期缺回执。':'')+
          '不能据此判断搜索量为零。':
        d.product && !d.product.available_days?'当前商品与搜索词日报缺少可核对的关联日，不能据此判断没有搜索。':
        d.status==='partial'?'已接收的记录中未匹配到搜索词。区间回执尚不完整。':'此范围没有匹配的搜索词。';
      return div('trp-stack',lead,key(div('trp-empty',msg),'empty'));
    }
    const rows=d.items.map(x=>{
      const b=button('term',source?x.group_name||'组 '+x.group_id:x.query,()=>open(x),'trp-term');
      b.setAttribute('aria-label',x.query+' · '+(x.group_name||x.group_id)+' · 查看逐日表现');
      b.setAttribute('data-term-id',x.term_id);
      const association=d.product&&bar(x.shared?chip('共享组 · '+x.product_count+' 款','warn'):null,
        sub(x.match_types?.map(v=>matchNames[v]||'待核').join('、')));
      const actions=div('trp-actions',button('open','逐日表现 ›',()=>open(x),'trp-link'),monitor(x,join));
      const observed=sub(count(x.observed_days),' 天 · ',count(x.source_rows),' 行 · ',metricLabel(x.metrics));
      if(source){
        b.title='活动 ID '+x.campaign_id+'　广告组 ID '+x.group_id;
        return [div('trp-word',bar(b,source.campaign_id===x.campaign_id&&source.group_id===x.group_id&&chip('原广告组','ok')),
          sub(x.campaign_name||'活动 '+x.campaign_id),x.group_name&&sub('组 ID ',x.group_id)),
          div('',observed,association),...numeric(x.metrics),actions];
      }
      const one=review&&!d.group_id&&button('only-group','只看该组',()=>review.select(x),'trp-link');
      const peers=compare&&x.query!=='原词含受限信息'&&!x.query.includes('[受限商品]')&&
        !/[\x00-\x1f\x7f]/.test(x.query)&&Array.from(x.query).length<=160&&
        button('same-word','同词跨组',()=>compare(x),'trp-link trp-peers');
      if(peers){
        peers.title='在当前商品和日期内精确查找原词，暂时清除广告组及其他筛选';
        peers.setAttribute('aria-label',x.query+' · 同词跨组');
      }
      return [div('trp-word',b,bar(chip(x.ad_type==='SB'?'SB 含视频':x.ad_type),observed)),
        div('',group(x),peers?bar(one,peers):one,association),...numeric(x.metrics),actions];
    });
    const identityHead=source?['广告组 / 活动','记录与匹配方式']:['原词 / 有记录天数','广告组 / 活动'];
    return div('trp-stack',lead,grid('list',[...identityHead,...metricsHead,'查看'],rows),
      sub(d.source==='lingxing-mcp'?
        '指标仅统计该组该原词的已归档行。单条保留领星直返比率，跨行按金额合计计算，未返回的值显示 —。':
        '按领星默认归因逐日取数。OpenAPI 及跨行比率按合计金额计算，缺值显示 —。'));
  }

  const unlinkedDay=(d,item,receipt)=>item.linked===false&&
    (window.RuiyiFocus?.enabled===true||incomplete(receipt)||d.group_id&&!item.metrics);
  const dateState=(d,item,receipt)=>item.term_group_empty?'本组空回执':
    missingTerm(item)?item.linked===false?'未核关联':'本组缺回执':item.status==='missing'?labels.missing:
    unlinkedDay(d,item,receipt)?'未核关联':incomplete(receipt)&&!item.metrics?'已核无匹配':
      projected(d)&&!item.metrics&&item.status==='empty'?'本组无匹配':
      projected(d)&&liveEmpty(receipt)?'盘中无匹配':
      liveEmpty(receipt)?'盘中空回执':
      item.status==='intraday'&&!item.metrics?'盘中无匹配':labels[item.status];
  function calendar(d,chosen,metric,choose,changeMetric,insights=false) {
    const sorted=[...d.items].sort((a,b)=>a.day.localeCompare(b.day));
    const receipts=new Map(d.days.map(r=>[r.day,r]));
    const picker=choice('metric','日历显示指标',fields.map((k,i)=>[k,titles[i]]),metric);
    picker.onchange=()=>changeMetric(picker.value);
    const cells=key(div('trp-cells'),'calendar');
    const days=['周一','周二','周三','周四','周五','周六','周日'];
    const seen=insights?sorted.map(r=>r.metrics&&!problem(r.metrics,metric)&&r.metrics[metric]!=null?
      Number(r.metrics[metric]):null):[];
    const peak=Math.max(0,...seen);
    for(const s of days)cells.append(div('trp-week',s));
    for(let i=0;i<(new Date(d.start_date).getUTCDay()+6)%7;i++)cells.append(div('trp-spacer-cell'));
    for (const [index,r] of sorted.entries()) {
      const receipt=receipts.get(r.day);
      const state=dateState(d,r,receipt);
      const value=r.metrics?problem(r.metrics,metric)||show(r.metrics,metric):state;
      const point=button('day',[bar(el('span','',r.day.slice(5).replace('-','/')),
        r.status==='intraday'&&r.metrics&&el('span','trp-live','盘中')),strong(value)],
        ()=>choose(r.day),'trp-day');
      point.setAttribute('data-date',r.day);
      point.setAttribute('data-status',r.status);
      point.setAttribute('aria-pressed',String(r.day===chosen));
      if(peak>0&&seen[index]!==null&&seen[index]>=0){
        const fill=el('i','trp-trend');
        fill.setAttribute('aria-hidden','true');
        fill.style.width=Math.min(100,seen[index]/peak*100)+'%';
        point.append(fill);
      }
      if(d.product)point.setAttribute('data-linked',String(r.linked));
      const origin=r.linked&&!missingTerm(r)&&provider(receipt);
      if(origin)point.setAttribute('data-term-provider',receipt.term_provider);
      if(scopedDay(receipt)&&receipt.product_matched)point.setAttribute('data-term-received',String(r.term_group_received));
      point.title=[r.day,state,d.product&&(r.linked?'已核商品关联':unlinkedDay(d,r,receipt)?'未核商品关联':'仅整组'),
        origin&&'原词 '+origin,
        r.term_group_received_at&&'本组美西接收 '+stamp(r.term_group_received_at),
        r.metrics?titles[fields.indexOf(metric)]+' '+value:''].filter(Boolean).join(' · ');
      point.setAttribute('aria-label',point.title);
      cells.append(point);
    }
    return div('trp-calendar',bar(strong('每日表现'),space(),picker),cells);
  }

  function selectedDay(d,item,choose) {
    const previous=button('day-prev','前一天',()=>choose(subDay(item.day,1)));
    const next=button('day-next','后一天',()=>choose(subDay(item.day,-1)));
    previous.disabled=item.day===d.start_date;
    next.disabled=item.day===d.end_date;
    const receipt=d.days.find(r=>r.day===item.day),blank=liveEmpty(receipt);
    const unknown=unlinkedDay(d,item,receipt);
    const head=bar(strong(item.day),chip(dateState(d,item,receipt),item.status==='ready'?'ok':'warn'),space(),previous,next);
    const channel=item.product_source==='group'?' · 定向组名册':item.product_source==='mcp'?' · MCP':item.product_source==='openapi'?' · OpenAPI':'';
    if (d.product)head.append(chip(item.linked?'商品关联日'+channel:
      unknown?'未核商品关联':'整组 · 未核商品关联',item.linked?'ok':'warn'));
    if(item.linked&&!missingTerm(item)&&provider(receipt))head.append(key(chip('原词 · '+provider(receipt)),'day-provider'));
    const source=receipt.term_source==='group'?'定向组原词 · ':scopedDay(receipt)?'共用原词回执 · ':'';
    const received=missingTerm(item)?key(sub(unknown?'未核实该组当日原词回执。':'该组当日原词回执未取得。'),'group-missing'):
      item.term_group_received_at?key(sub(source+'本组美西接收 '+stamp(item.term_group_received_at)+
        ' '+item.term_group_received_at.slice(-6)),'group-time'):
      scopedDay(receipt)&&item.received_at?key(sub(source+'当日汇总美西接收 '+stamp(item.received_at)+
        '，未单列本组接收时刻。'),'group-aggregate'):
      sub(item.received_at?'美西接收 '+stamp(item.received_at):'没有该日回执');
    const why={missing:'该日没有完整来源，不能判断是否有匹配。',
      empty:'该日报表为空，没有原词明细。',no_record:'该日报表有记录，此组未匹配到这条原词。',
      intraday:blank?'已收到盘中空回执，暂未返回客户搜索原词。不能据此判断搜索量为零。':'盘中报表有数据，未匹配到这条原词。'};
    if(!item.metrics){
      const reason=item.term_group_empty?emptyScope:missingTerm(item)?'其他组的记录不能证明该组没有匹配原词。':
        item.status==='missing'?why.missing:unknown?
        '已收到当日原词回执，但未核实该商品与来源组的关联，不能判断是否有该原词。':
        projected(d)&&(blank||item.status==='empty')?'已收到共用原词回执，在已核实的来源组中没有匹配的原词明细。':
        incomplete(receipt)?'在已核实的来源组中未匹配到这条原词，其他组不参与判断。':why[item.status];
      return key(div('trp-focus',head,received,note(reason,unknown||item.status==='missing')),'selected');
    }
    return key(div('trp-focus',head,received,
      div('trp-stats',fields.map((k,i)=>div('',sub(titles[i]),div('trp-primary-value',figure(item.metrics,k))))),
      sub('该组该词 · ',count(item.source_rows),' 条原始行 · ',metricLabel(item.metrics))),'selected');
  }

  function targets(d,item,go) {
    const names={keyword:'关键词',target:'商品定向',other:'其他投放'};
    const merged=d.days.find(r=>r.day===item.day)?.term_provider==='openapi';
    const head=bar(strong(item.day+' · 投放明细'),sub('共 ',count(d.target_total),' 行'),space(),
      d.target_total>size && pager(d.page,d.target_total,go,'target-'));
    const rows=d.targets.map(x=>[
      div('trp-word',strong(x.target_text||x.target_id||'未提供投放对象'),sub(names[x.target_type],x.target_id?' · '+x.target_id:''),sub(metricLabel(x.metrics))),
      x.match_type||'—',...numeric(x.metrics),merged?sub('第 ',count((BigInt(x.page)-1n)*200n+BigInt(x.row)-1n),' 条'):
        sub('第 ',count(x.page),' 页 ',count(x.row),' 行')]);
    return div('trp-stack',head,grid('targets',['投放对象','匹配方式',...metricsHead,merged?'合并序号':'原包位置'],rows),
      sub('明细来自所选日期与原词。出价与实际 CPC 含义不同，不能由该词表现推断操作效果。'));
  }

  function reportFilters(product) {
    const ranges={spend:'花费（USD）',clicks:'点击',orders:'订单',acos:'ACOS（%）'};
    const options={
      search_mode:[['contains','包含原词'],['exact','精确查找']],
      match_type:[['ALL','全部匹配方式'],['EXACT','精准'],['PHRASE','词组'],['BROAD','广泛'],['TARGET','商品定向']],
      traffic:[['ALL','全部流量'],['CLICKS_NO_ORDERS','有点击无订单']]
    };
    if(product)options.shared=[['ALL','全部关联'],['SHARED','共享组'],['SINGLE','单商品组']];
    const choices=Object.fromEntries(Object.entries(options).map(([k,v])=>[k,choice(k,v[0][1],v,v[0][0])]));
    const fields={},advanced=key(el('details','trp-more',el('summary','','更多条件')),'advanced');
    const partial=input('include_partial','允许按已取得小计筛选','true','checkbox');
    partial.checked=false;
    const form=div('trp-filter-grid');
    for (const [k,label] of Object.entries(ranges)) {
      const create=(bound,caption)=>{
        const key=k+'_'+bound;
        const node=fields[key]=input(key,label+caption,'','number');
        node.min=0;node.step=['orders','clicks'].includes(k)?'1':'any';node.placeholder=caption;
        return node;
      };
      form.append(div('',label,bar(create('min','下限'),'至',create('max','上限'))));
    }
    advanced.append(form,bar(el('label','trp-bar',partial,'允许按已取得小计筛选'),
      sub('“有点击无订单”和数值条件默认只查完整区间。勾选后，回执不齐时仅按已取得的小计筛选，缺失值不参与匹配。')),
      sub('精确查找保留大小写和空格。匹配方式用于查找原词，命中后保留该组该词的全部投放。'));
    const scaled=value=>{
      const [whole,part='']=value.split('.');
      return BigInt(whole+part.padEnd(18,'0'));
    };
    return {
      choices:Object.values(choices),advanced,
      controls:[...Object.values(choices),...Object.values(fields),partial],
      restore(q){
        for(const [k,n] of Object.entries(choices))n.value=q[k]||options[k][0][0];
        for(const [k,n] of Object.entries(fields))n.value=q[k]??'';
        partial.checked=q.include_partial===true;
      },
      read(q){
        for(const [k,n] of Object.entries(choices)){
          if(n.value!==options[k][0][0]||product&&k!=='traffic')q[k]=n.value;
        }
        for(const [k,n] of Object.entries(fields)){
          const integer=n.step==='1';
          const format=integer?/^[0-9]{1,19}$/:/^(?:[0-9]{1,24}(?:\.[0-9]{1,18})?|\.[0-9]{1,18})$/;
          if(n.validity?.badInput||n.value!==''&&!format.test(n.value)){
            advanced.open=true;
            return ranges[k.split('_')[0]]+(integer?'请输入非负整数。':'请输入有效非负数。');
          }
          if(n.value!=='')q[k]=n.value;
        }
        for(const [k,label] of Object.entries(ranges)) {
          const low=q[k+'_min'],high=q[k+'_max'];
          if(low && high && scaled(low)>scaled(high)){
            advanced.open=true;
            return label+'下限不能高于上限。';
          }
        }
        if(hasMetrics(q)&&partial.checked)q.include_partial=true;
        return '';
      }
    };
  }

  async function mount(panel,opts,initial={}) {
    if (!panel.isConnected || (opts.current&&!opts.current())) return;
    const root=div('trp');
    sessions.set(panel,root);
    panel.replaceChildren(root);
    panel.removeAttribute('aria-busy');
    let ticket=0, metric='cost', pinned=null,gaps,groupProof=new Map(),wordOrigin=null;
    function verifyPage(d,q,term){
      verify(d,opts,q,term);
      if(!opts.product)return;
      if(wordOrigin){
        const {query,source,published}=wordOrigin;
        check(q.search_mode==='exact'&&q.search===source.query&&!q.group_id&&!q.campaign_id&&
          q.start_date===query.start_date&&q.end_date===query.end_date&&q.targeted_as_of===query.targeted_as_of&&
          d.published_at===published);
        if(!term){
          const groups=new Set();
          for(const item of d.items){
            const identity=item.campaign_id+'/'+item.group_id;
            check(item.query===source.query&&!groups.has(identity));
            groups.add(identity);
          }
        }
      }
      const days=JSON.stringify([d.source,...d.days.filter(r=>incomplete(r)||Object.hasOwn(r,'term_provider')).map(r=>
        scopedDay(r)||Object.hasOwn(r,'term_provider')?
        [r.day,r.product_source,r.product_observed_at,r.product_after_release,r.product_matched,
          r.term_source,r.term_expected_groups,r.term_received_groups,r.term_empty_groups,r.status,r.received_at,r.rows,
          r.term_provider,r.product_status,r.product_intraday,incomplete(r)]:[r.day]).sort()]);
      if(q.evidence_id)check(days===gaps);
      else {gaps=days;groupProof=new Map();}
      if(term){
        const received=JSON.stringify(d.items.filter(r=>Object.hasOwn(r,'term_group_received'))
          .map(r=>[r.day,r.term_group_received,r.term_group_empty,r.linked,hasGroupStamp(r),r.term_group_received_at]).sort());
        if(groupProof.has(q.term_id))check(groupProof.get(q.term_id)===received);
        else groupProof.set(q.term_id,received);
      }
    }
    const active=()=>sessions.get(panel)===root && root.isConnected && (!opts.current||opts.current());
    const current=n=>n===ticket && active();
    const fixed=initial.ad_type && initial.ad_type!=='ALL'?initial.ad_type:null;
    const bounded=initial.start_date!=null||initial.end_date!=null;
    const end=bounded?initial.end_date:opts.last;
    const start=bounded?initial.start_date:iso(end)?subDay(end,6):null;
    const bad=()=>{root.replaceChildren(note('店铺版本或广告组范围无效，请重新选择。',true));};
    const focus=window.RuiyiFocus;
    if(focus?.enabled===true){
      const p=opts.product;
      if(fixed!=='SP'||(p?(!p.child_asin&&!p.parent_asin||p.child_asin&&!focus.children.includes(p.child_asin)||
          p.parent_asin&&!focus.parents.includes(p.parent_asin)):(!id(initial.campaign_id)||!id(initial.group_id)))){
        root.replaceChildren(note('请先从商品矩阵选择试点商品或已核实的 SP 广告组。'));
        return;
      }
    }
    if (!opts.store||!opts.stage||!Number.isSafeInteger(opts.release)||opts.release<=0||
        !iso(start)||!iso(end)||start>end||(fixed&&!types.includes(fixed))||
        initial.campaign_id!=null&&!id(initial.campaign_id)||
        initial.group_id!=null&&(!id(initial.group_id)||!id(initial.campaign_id))) return bad();

    const extra=opts.product||opts.insights?reportFilters(!!opts.product):null;
    // The SP group drawer pins both IDs and its original date window.
    // The server verifies ownership on every day before aggregating the year.
    const groupDaily=bounded&&fixed==='SP'&&id(initial.campaign_id)&&id(initial.group_id);
    const maxDays=extra||groupDaily?365:62;
    const mayNarrow=!!opts.product&&!initial.campaign_id&&!initial.group_id;
    let productGroup=null,groupOrigin=null,openGroupDay=null;
    const from=input('from','美西开始日期',start,'date');
    const to=input('to','美西结束日期',end,'date');
    if(bounded) {from.min=to.min=start;from.max=to.max=end;}
    const type=choice('type','广告类型',[['ALL','全部广告'],...types.map(v=>[v,v==='SB'?'SB 含视频':v])],fixed||'ALL');
    type.disabled=!!fixed;
    const search=input('search','搜索原词包含的文字','');
    search.maxLength=160;
    if(opts.insights?.filters){
      const saved=opts.insights.filters;
      type.value=fixed||saved.ad_type||'ALL';search.value=saved.search||'';
      extra.restore(saved);
    }
    const submit=button('apply','查询',e=>{e?.preventDefault();return apply();},'trp-primary');
    submit.type='submit';
    const reset=button('reset','重置',()=>{
      if(wordOrigin)return;
      from.value=start;to.value=end;type.value=fixed||'ALL';search.value='';extra?.restore({});
      productGroup=groupOrigin=null;
      return apply();
    },'trp-link');
    const form=extra?el('form',opts.insights?'trp-bar trp-browse':'trp-bar',
      extra.choices[0],search,opts.insights&&!fixed&&type,...extra.choices.slice(1),submit,reset,extra.advanced,
      ...(opts.insights?[
        initial.group_id&&button('all-groups','取消组筛选',opts.insights.clear,'trp-monitor'),
        initial.group_id&&button('group-log','查看本组操作 ›',opts.insights.timeline,'trp-link')]:[])):
      el('form','trp-bar',strong('搜索词日报'),sub('美西日期'),from,sub('至'),to,type,search,submit,reset);
    if(opts.product) extra.advanced.append(bar(sub('在所选日期内缩小范围'),from,sub('至'),to));
    form.onsubmit=e=>{e.preventDefault();return apply();};
    const scope=[opts.product?null:fixed,opts.insights?.name,initial.campaign_id&&'活动 ID '+initial.campaign_id,
                 initial.group_id&&'广告组 ID '+initial.group_id].filter(Boolean);
    const feedback=key(div('trp-error'),'message');
    feedback.setAttribute('role','status');
    const results=key(div('trp-stack'),'results');
    const filters=div('trp-filters',form,feedback,scope.length?sub('限定范围　',scope.join(' · ')):null);
    const controls=opts.product?[from,to,type,search,...extra.controls]:[];
    const draftKey=()=>JSON.stringify(controls.map(x=>x.type==='checkbox'?x.checked:[x.value,!!x.validity?.badInput]));
    let checkDraft=null,appliedDraft,appliedQuery;
    const undo=button('undo-filter','撤销筛选修改',()=>{
      if(!active()||filters.hidden||!appliedQuery||undo.hidden)return;
      restore(appliedQuery);checkDraft?.();
    },'trp-link');
    const draftHint=bar('筛选条件已修改，请先点击“查询”或撤销修改，再查看原词、翻页或导出。',undo);
    undo.hidden=true;
    function draftNotice(dirty){
      undo.hidden=!dirty;
      if(dirty){
        if(!draftHint.isConnected)feedback.replaceChildren(draftHint);
      }else feedback.replaceChildren();
      if(groupBack)groupBack.disabled=dirty;
      return !dirty;
    }
    for(const control of controls)control.oninput=control.onchange=()=>checkDraft?.();
    const groupScope=mayNarrow&&bar();
    let groupBack;
    if(groupScope)filters.append(groupScope);
    const peerHeader=key(div('trp-heading trp-peer-heading'),'peer-header');
    peerHeader.hidden=true;
    function resume(origin){
      restore(origin.query);
      extra.advanced.open=origin.advanced;
      gaps=origin.gaps;
      groupProof=origin.groupProof;
      return load(origin.query,null,null,origin);
    }
    function header(detail){
      filters.hidden=!!detail||!!wordOrigin;
      peerHeader.hidden=!!detail||!wordOrigin;
      peerHeader.replaceChildren();
      if(peerHeader.hidden)return;
      const origin=wordOrigin,{source,query}=origin;
      const back=button('peer-back','← 返回原筛选',()=>{
        if(wordOrigin!==origin||!back.isConnected||!active())return;
        wordOrigin=null;
        return resume(origin);
      },'trp-link');
      peerHeader.append(bar(back,chip('同词跨组'),key(strong(source.query),'peer-query'),space(),
        sub(query.start_date+' 至 '+query.end_date+' · 美西')),
        sub('仅查当前商品。按原文精确匹配，保留大小写和空格。已暂时清除广告组、投放方式和其他筛选。'));
    }
    function displayGroup(){
      if(!groupScope)return;
      groupBack=null;
      groupScope.replaceChildren();
      groupScope.hidden=!productGroup;
      if(!productGroup)return;
      const back=groupBack=button('all-groups','返回商品全部组',()=>{
        if(!back.isConnected||filters.hidden||!active()||checkDraft&&!checkDraft())return;
        const origin=groupOrigin;
        productGroup=groupOrigin=null;
        if(!origin)return apply();
        // Different group scopes have different evidence IDs and day gaps.
        // Revalidate the original page at its own cutoff before showing it.
        displayGroup();
        return resume(origin);
      },'trp-link');
      groupScope.append(sub('活动 ID ',productGroup.campaign_id,'　广告组 ID ',productGroup.group_id),back);
    }
    root.append(filters,peerHeader,results);
    function apply() {
      if(wordOrigin)return;
      checkDraft=null;
      undo.hidden=true;
      displayGroup();
      const a=from.value,b=to.value;
      if (!validRange(a,b,maxDays) || bounded&&(a<start||b>end) || search.value.length>160) {
        ticket++;
        results.replaceChildren();
        panel.removeAttribute('aria-busy');
        feedback.textContent='请选取有效的起止日，最多 '+maxDays+' 天。'+(bounded?'范围须在原查询日期内。':'')+
          (search.value.length>160?'搜索文字最多 160 个字符。':'');
        return;
      }
      feedback.textContent='';
      const q={start_date:a,end_date:b,ad_type:fixed||type.value,page:1,page_size:size};
      const issue=extra?.read(q);
      if(issue){ticket++;results.replaceChildren();panel.removeAttribute('aria-busy');feedback.textContent=issue;return;}
      if (initial.campaign_id) q.campaign_id=initial.campaign_id;
      if (initial.group_id) q.group_id=initial.group_id;
      if (initial.profile_id) q.profile_id=initial.profile_id;
      if(productGroup)Object.assign(q,productGroup);
      if (search.value) q.search=search.value;
      if(groupOrigin)q.targeted_as_of=groupOrigin.query.targeted_as_of;
      else if(opts.product&&focus?.release_kind==='focus'&&window.PilotGroupCompare?.create)
        q.targeted_as_of=initial.targeted_as_of||'latest';
      if(opts.product)restore(q);
      opts.insights?.remember?.(q);
      return load(q);
    }
    function restore(q) {
      from.value=q.start_date;to.value=q.end_date;
      type.value=q.ad_type;search.value=q.search||'';extra?.restore(q);
      appliedQuery=q;appliedDraft=draftKey();undo.hidden=true;
      feedback.textContent='';
    }
    function list(data,q,returnTerm,preserveDraft=false) {
      const n=++ticket;
      // A response must not erase text or dates edited after dispatch.
      header(false);
      if(!preserveDraft)restore(q);
      if (extra) {
        const narrower=q.start_date!==start||q.end_date!==end;
        const values=Object.keys(q).filter(k=>/_(min|max)$/.test(k));
        const summary=extra.advanced.querySelector?.('summary');
        if(summary)summary.textContent='更多条件'+(narrower?' · '+q.start_date+' 至 '+q.end_date:'')+
          (values.length?' · '+values.length+' 项数值条件':'')+
          (hasMetrics(q)?q.include_partial?' · 允许小计':' · 仅完整区间':'');
      }
      pinned={...q,evidence_id:data.evidence_id,...(data.targeted_as_of?{targeted_as_of:data.targeted_as_of}:{})};
      const canLeave=()=>current(n)&&checkDraft();
      const jump=page=>canLeave()&&load({...pinned,page});
      const open=term=>{
        if(!canLeave())return;
        const offset=results.querySelector?.('[data-trp="list"]')?.scrollTop;
        metric='cost';
        return load({...pinned,page:1,term_id:term.term_id,detail_date:term.last_observed},term,
          ()=>list(data,q,{id:term.term_id,offset}));
      };
      const applied=appliedDraft;
      let exporting=false,revision=0,dirty=false;
      const download=opts.exportTerms&&button('export','导出筛选结果',async()=>{
        if(!current(n)||exporting||!checkDraft())return;
        const startRevision=revision;
        const unchanged=()=>current(n)&&revision===startRevision&&draftKey()===applied;
        exporting=true;
        try{
          await opts.exportTerms(download,data,async page=>{
            if(!unchanged())throw Error('changed');
            const params={...pinned,page};
            const chunk=await opts.request('ads/product-terms',params);
            if(!unchanged())throw Error('changed');
            verifyPage(chunk,params);
            return chunk;
          });
        }finally{
          exporting=false;
          if(current(n))checkDraft();
        }
      },'trp-monitor');
      const locked=[];
      let comparison,groupDay;
      checkDraft=()=>{
        if(!current(n))return false;
        const changed=draftKey()!==applied;
        if(changed&&!dirty)revision++;
        dirty=changed;
        comparison?.setDraftPending?.(dirty);
        if(dirty)groupDay?.cancel();
        if(download)download.disabled=dirty||exporting;
        for(const [node,disabled] of locked)node.disabled=disabled||dirty;
        return draftNotice(dirty);
      };
      const remember=term=>{
        const table=results.querySelector?.('[data-trp="list"]');
        const main=panel.closest?.('main');
        return {query:pinned,gaps,groupProof,advanced:extra.advanced.open,id:term.term_id,
          offset:table?.scrollTop,left:table?.scrollLeft,mainTop:main?.scrollTop,total:data.total,
          ids:data.items.map(row=>row.term_id)};
      };
      // A caller-bound group is an authorization boundary. Only the main
      // product list and its reversible "only this group" filter may widen.
      const compare=mayNarrow&&!wordOrigin&&q.ad_type==='SP'?term=>{
        if(!canLeave())return;
        wordOrigin={...remember(term),source:term,published:data.published_at};
        const query={start_date:pinned.start_date,end_date:pinned.end_date,ad_type:'SP',
          search_mode:'exact',search:term.query,match_type:'ALL',shared:'ALL',page:1,page_size:size};
        if(pinned.profile_id)query.profile_id=pinned.profile_id;
        if(pinned.targeted_as_of)query.targeted_as_of=pinned.targeted_as_of;
        return load(query);
      }:null;
      const review=mayNarrow&&!wordOrigin?{select:term=>{
        if(!canLeave())return;
        if(pinned.targeted_as_of)groupOrigin=remember(term);
        restore(q);
        productGroup={campaign_id:term.campaign_id,group_id:term.group_id};
        return apply();
      }}:opts.insights;
      const join=opts.join&&(term=>canLeave()&&opts.join(term));
      const basis=hasMetrics(q)&&!data.metric_filter_blocked&&q.include_partial&&data.status==='partial'?
        key(note('回执未齐或仍在盘中，仅按已取得的小计筛选。缺失值不参与匹配。',true),'metric-partial'):null;
      comparison=opts.product&&data.ad_type==='SP'&&data.campaign_id&&data.group_id&&
        data.targeted_as_of&&window.PilotGroupCompare?.create&&window.PilotGroupCompare.create({
          data,current:()=>current(n),focusDay:groupOrigin?.receiptDay,request:async()=>{
            check(current(n));
            const query={...pinned,page:1,compare_group:'1'};
            const payload=await opts.request('ads/product-terms',query);
            check(current(n)&&payload.comparison?.targeted_as_of===data.targeted_as_of);
            verifyPage(payload,query);
            return payload.comparison;
          },
          attribution:async day=>{
            check(current(n)&&data.days.some(row=>row.day===day&&row.product_matched));
            const query={...pinned,page:1,compare_group:'1',attribution_date:day};
            const payload=await opts.request('ads/product-terms',query);
            check(current(n)&&payload.group_attribution?.day===day&&
              payload.group_attribution.targeted_as_of===data.targeted_as_of);
            verifyPage(payload,query);
            return payload.group_attribution;
          }
        });
      if(mayNarrow&&!wordOrigin&&data.ad_type==='SP'&&data.targeted_as_of&&
        !data.campaign_id&&!data.group_id&&focus?.release_kind==='focus'&&data.days.some(r=>r.product_matched)){
        const scoped={...pinned};
        groupDay=groupDayPanel(data,canLeave,async(day,page,signal)=>{
          check(canLeave()&&!signal.aborted);
          const query={...scoped,page:1,source_groups_day:day,source_groups_page:page};
          const payload=await opts.request('ads/product-terms',query,signal);
          check(canLeave()&&!signal.aborted&&payload?.published_at===data.published_at);
          window.PilotV5?.verifyFocus?.(payload);
          verifyPage(payload,query);
          return payload.group_day;
        },(row,day)=>{
          if(!canLeave())return;
          groupOrigin={...remember({}),receiptDay:day};
          restore(q);
          productGroup={campaign_id:row.campaign_id,group_id:row.group_id};
          return apply();
        });
        openGroupDay=groupDay;
      }
      results.replaceChildren(coverage(data,groupDay),...(comparison?[comparison]:[]),...(basis?[basis]:[]),
        directory(data,jump,open,join,download,review,compare,wordOrigin?.source));
      if(comparison&&groupOrigin?.receiptDay)comparison.open=true;
      if(opts.product){
        const selector=['prev','next','term','open','join','only-group','same-word','group-day-open'].map(k=>'[data-trp="'+k+'"]').join(',');
        for(const node of results.querySelectorAll?.(selector)||[])locked.push([node,node.disabled]);
      }
      checkDraft();
      if (returnTerm) {
        if(returnTerm.receiptDay&&groupDay){
          const control=results.querySelector?.('[data-trp="group-day-open"][data-day="'+returnTerm.receiptDay+'"]');
          if(control){control.closest('details').open=true;control.focus({preventScroll:true});}
        }
        const table=results.querySelector?.('[data-trp="list"]');
        if (table) table.scrollTop=returnTerm.offset||0;
        const term=results.querySelector?.('[data-term-id="'+returnTerm.id+'"]');
        if(returnTerm.query){
          if(table)table.scrollLeft=returnTerm.left||0;
          const main=panel.closest?.('main');
          if(main&&returnTerm.mainTop!=null)main.scrollTop=returnTerm.mainTop;
          const control=returnTerm.source?'same-word':'only-group';
          term?.closest?.('tr')?.querySelector('[data-trp="'+control+'"]')?.focus({preventScroll:true});
        }else term?.focus({preventScroll:true});
      }
    }
    function detail(d,q,term,back,date=d.detail_date) {
      const n=++ticket;
      header(true);
      const within=day=>current(n)&&day>=q.start_date&&day<=q.end_date;
      const selected=d.items.find(r=>r.day===date);
      const choose=day=>{
        if(!within(day)||date===day)return;
        const target=d.items.find(r=>r.day===day);
        if (day===d.detail_date||!target.metrics) return detail(d,q,term,back,day);
        return load({...q,page:1,detail_date:day},term,back);
      };
      const jump=page=>current(n)&&load({...q,page,detail_date:date},term,back);
      const change=k=>{if(current(n)){metric=k;detail(d,q,term,back,date);}};
      const prev=button('back','← 返回列表',()=>current(n)&&back(),'trp-link');
      const daily=d.product&&selected.linked&&selected.metrics?{...term,child_asins:selected.child_asins,product_count:selected.product_count,
        shared:selected.product_count>1}:null;
      const group=opts.groupDay&&!daily&&window.PilotTermGroupDay?.prepare(d,selected);
      const monitorDay=d.product&&!daily ? opts.join&&sub('当日无可核对的商品原词记录，不能加入监控。') :
        monitor(daily||term,opts.join&&(word=>current(n)&&opts.join(word)));
      const showGroup=()=>{
        if(!current(n)||!daily&&!group?.valid())return;
        const revision=++ticket;
        const body=key(div(''),'term-execution');
        let dispose;
        const backToDay=button('term-return','← 返回原词当日表现',()=>{
          if(!current(revision))return;
          dispose?.();
          detail(d,q,term,back,date);
        },'trp-link');
        results.replaceChildren(bar(backToDay,strong(date+' · 美西'),strong(term.query)),
          note(daily?'以下为来源广告组及所属活动的独立操作，不能据此认定针对这条原词或该商品。':group.message),body);
        dispose=daily?opts.groupDay(body,daily,date,d.published_at):group.open(body,opts.groupDay,note);
      };
      const title=div('trp-heading',
        bar(prev,chip(term.ad_type==='SB'?'SB 含视频':term.ad_type),key(strong(term.query),'word'),space(),sub(count(term.observed_days),opts.product?' 天有关联记录':' 天有记录'),monitorDay,
          (daily||group)&&opts.groupDay&&time(d.published_at)&&button(daily?'term-log':'group-day-log','查看当日来源组操作 ›',showGroup,'trp-monitor'),
          opts.insights&&button('term-log','查看 '+date.slice(5).replace('-','/')+' 本组操作 ›',()=>current(n)&&
            opts.openTimeline({...term,profile_id:initial.profile_id},
              {start:opts.insights.period.start_date,end:opts.insights.period.end_date,day:date}),'trp-monitor')),
        sub(term.campaign_name||'活动',' · ',term.campaign_id,'　/　',term.group_name||'广告组',' · ',term.group_id));
      if(d.product)title.append(note('这里展示 '+q.start_date+' 至 '+q.end_date+(window.RuiyiFocus?.enabled===true?
        ' 已核实试点关联日的组内原词表现，未关联日不展示。':' 整组原词表现。仅标记“关联”的日期计入列表小计。'),true));
      results.replaceChildren(title,coverage(d),
        div('trp-daily',calendar(d,date,metric,choose,change,!!opts.insights),selectedDay(d,selected,choose)),
        ...(selected.metrics?[targets(d,selected,jump)]:[]));
      const cells=results.querySelector?.('.trp-cells');
      const active=cells?.querySelector('[aria-pressed=true]');
      if (active && active.offsetTop+active.offsetHeight>cells.clientHeight)
        cells.scrollTop=active.offsetTop+active.offsetHeight-cells.clientHeight;
    }
    async function load(q,term,back,origin) {
      openGroupDay?.cancel();openGroupDay=null;
      const n=++ticket;
      header(!!term);
      // Preserve the actual controls, including partially typed invalid numbers,
      // during reads, failed retries and page changes.
      checkDraft=opts.product&&!term&&!wordOrigin?
        ()=>current(n)&&draftNotice(draftKey()!==appliedDraft):null;
      checkDraft?.();
      panel.setAttribute('aria-busy','true');
      const cancel=()=>{if(current(n)){panel.removeAttribute('aria-busy');back();}};
      const loading=sub('正在核对搜索词报表…');
      loading.setAttribute('role','status');
      results.replaceChildren(term?bar(button('back','← 返回列表',cancel,'trp-link'),loading):loading);
      try {
        const d=await opts.request(opts.product?'ads/product-terms':'ads/mcp-terms',q);
        if (!current(n)) return;
        if(focus?.enabled===true)window.PilotV5?.verifyFocus?.(d);
        verifyPage(d,q,term);
        if(origin)check(d.total===origin.total&&d.items.length===origin.ids.length&&
          d.items.every((item,i)=>item.term_id===origin.ids[i]));
        panel.removeAttribute('aria-busy');
        if (term) detail(d,q,term,back);
        else list(d,q,origin,!!checkDraft&&draftKey()!==appliedDraft);
      } catch(error) {
        if (!current(n)) return;
        panel.removeAttribute('aria-busy');
        const msg=note(error?.name==='FocusDenied'?'商品或广告组归属超出试点范围，请返回重新选择。':
          '搜索词回执未能核对，已停止显示。快照可能已更新，请重新查询。',true);
        msg.setAttribute('role','alert');
        const pinnedRead=opts.product&&(q.evidence_id||q.targeted_as_of&&q.targeted_as_of!=='latest');
        const again=()=>{if(current(n)&&(!checkDraft||checkDraft())){
          // Revalidate the same ordered rows and receipt cutoff on every retry.
          if(origin)return resume(origin);
          if(opts.product||wordOrigin)return load(q,term,back);
          restore(q);return apply();
        }};
        const latest=pinnedRead&&!term&&!wordOrigin&&!groupOrigin&&!initial.targeted_as_of&&
          button('latest','按当前筛选查最新',()=>current(n)&&apply(),'trp-link');
        results.replaceChildren(msg,bar(term&&button('back','← 返回列表',cancel,'trp-link'),
          button('retry',pinnedRead?'按原回执重试':'重新查询',again),latest));
      }
    }
    return apply();
  }
  // Each choice has one server-side ranking, page sequence and evidence ID.
  // A linked single day remembers its containing period for the return trip.
  async function review(panel,opts) {
    if(window.RuiyiFocus?.enabled===true){
      panel.replaceChildren(note('请先从商品矩阵选择试点商品，再查看搜索词。'));
      return;
    }
    if(!iso(opts.start)||!iso(opts.end)||opts.end<opts.start)throw Error('invalid period');
    const segments=[];
    for(let last=opts.end;last>=opts.start;){
      const first=subDay(last,61);
      segments.push({start_date:first>opts.start?first:opts.start,end_date:last});
      last=subDay(first,1);
    }
    let selected=opts.scope,revision=0,filters;
    let single=selected?.day;
    const periods=new Map();
    if(segments.length>1&&validRange(opts.start,opts.end,365)){
      periods.set('all',{start_date:opts.start,end_date:opts.end});
    }
    segments.forEach((s,i)=>periods.set(String(i),s));
    const from=selected?.start??opts.start,to=selected?.end??opts.end;
    check(iso(from)&&iso(to)&&from<=to&&from>=opts.start&&to<=opts.end&&
      (single==null||iso(single)&&single>=from&&single<=to));
    let index=[...periods].find(([,s])=>s.start_date===from&&s.end_date===to)?.[0];
    if(index===undefined&&validRange(from,to,365)){
      index='linked';
      periods.set(index,{start_date:from,end_date:to});
    }
    if(index===undefined){
      const anchor=single||to;
      index=String(segments.findIndex(s=>anchor>=s.start_date&&anchor<=s.end_date));
    }
    check(periods.has(index));
    opts.caption.textContent='按客户原词和来源组查看每日表现';
    opts.toolbar.replaceChildren();
    if(periods.size>1){
      const choices=[...periods].map(([i,s])=>[i,(i==='all'?'整个区间 · ':i==='linked'?'来源区间 · ':'')+
        s.start_date+' 至 '+s.end_date]);
      const select=choice('segment','搜索词报表分段',choices,index);
      select.onchange=()=>{
        if(!opts.current()||!periods.has(select.value))return;
        single=null;index=select.value;return render();
      };
      opts.toolbar.append(sub('统计范围'),select);
    }
    const expand=button('expand-span','查看整段',()=>{single=null;return render();},'trp-monitor');
    opts.toolbar.append(expand);
    function render(){
      if(!opts.current())return;
      const token=++revision,current=()=>opts.current()&&token===revision;
      const period=periods.get(index);
      expand.hidden=!single||period.start_date===period.end_date;
      const initial=single?{start_date:single,end_date:single}:{...period};
      if(selected){
        check(id(selected.group_id)&&id(selected.campaign_id)&&types.includes(selected.ad_type));
        Object.assign(initial,{campaign_id:selected.campaign_id,group_id:selected.group_id,ad_type:selected.ad_type});
        if(selected.profile_id)initial.profile_id=selected.profile_id;
      }
      return mount(panel,{...opts,current,insights:{
        period,name:selected?.group_name||selected?.group,filters,
        remember:q=>{
          if(current())filters={...q,ad_type:selected?filters?.ad_type||'ALL':q.ad_type};
        },
        timeline:()=>current()&&selected&&opts.openTimeline(selected,
          {start:period.start_date,end:period.end_date,day:single}),
        select:row=>{if(current()){selected=row;return render();}},
        clear:()=>{if(current()){selected=null;return render();}}
      }},initial);
    }
    return render();
  }
  // The two independent default-attribution reports share only scalar
  // formatting and validation. They never combine monetary values.
  window.PilotTermReport=Object.freeze({mount,review,
    figures:Object.freeze({measured,figure,show,problem,decimalText,fields:Object.freeze([...fields]),time,iso,id,hash,natural,pacificStamp})});
})();
