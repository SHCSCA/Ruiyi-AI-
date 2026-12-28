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
  const receiptTime=t=>short(t)+(t.slice(11,13)==='01'&&clock(t.slice(0,-6)+
    (t.endsWith('-07:00')?'-08:00':'-07:00'))?' '+t.slice(-6):'');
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
    const byPart=new Map(),recovered=new Map();
    for(const item of r.feeds.operations){
      const retained=!!item.received_at;
      const recovery=item.recovered_after_rejection;
      if(recovery!=null&&(!retained||item.rejection!=null||item.latest_failed_refresh!=null))continue;
      const v=recovery??(retained?item.latest_failed_refresh:item.rejection);
      if(!v||v.code!==102||
        typeof v.reason!=='string'||!has(reasons,v.reason)||!Number.isSafeInteger(v.page)||
        v.page<1||v.page>1000000||!clock(v.at)||
        (r.intraday?v.at.slice(0,10)!==r.day:![closed(r.day,-1),closed(r.day,-2)].includes(v.at.slice(0,10)))||
        (retained&&(recovery!=null?Date.parse(v.at)>=Date.parse(item.received_at):
          Date.parse(v.at)<=Date.parse(item.received_at)))||
        Date.parse(v.at)>Date.parse(cutoff))continue;
      const target=recovery!=null?recovered:byPart;
      target.set(item.part,{at:v.at,retained,label:reasons[v.reason]+' · 第 '+v.page+' 页'});
    }
    const labels=new Set([...byPart.values()].map(v=>v.label));
    const retained=[...byPart.values()].filter(v=>v.retained).length;
    return {byPart,recovered,count:byPart.size,retained,common:labels.size===1?[...labels][0]:null};
  }
  function receiptCell(items,rejected,retained){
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
    return el('td','',chip(label,kind),latest?sub(receiptTime(latest)):!rejected&&sub('—'),
      rejected>retained&&el('span','rs-rejected-count',(rejected-retained)+' 项返回 102'),
      retained>0&&el('span','rs-rejected-count',retained+' 项刷新被拒'));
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
      const cells=feeds.map(([key])=>receiptCell(r.feeds[key],key==='operations'?failures.count:0,
        key==='operations'?failures.retained:0));
      const row=el('tr','',
        el('th','',r.day,sub(r.intraday?'发布时盘中':'发布时可回补')),
        el('td','',chip(r.product.rows+' 款 · '+source[r.product.source],'product'),sub(receiptTime(r.product.received_at))),
        cells,el('td','',control));
      row.dataset.receiptDay=r.day;
      const inner=div('rs-parts',feeds.map(([key,label,names])=>div('rs-part',el('strong','',label),
        key==='operations'&&failures.count>0&&div('rs-rejection-note','领星返回 102 · ',
          failures.common||'按分项查看原因和页码',failures.retained>0&&sub('刷新被拒的分项保留上次回执。')),
        names.map(([code,name],j)=>{
          const s=r.feeds[key][j];
          const rejected=key==='operations'&&failures.byPart.get(code);
          if(rejected){
            const t=el('time','rs-rejected-time','拒绝 '+short(rejected.at)+' '+rejected.at.slice(-6));
            t.dateTime=rejected.at;t.title='本库登记 · 美西 '+text(rejected.at)+' '+rejected.at.slice(-6);
            if(rejected.retained){
              const old=short(s.received_at)+' '+s.received_at.slice(-6);
              return div('rs-line',el('span','',name),el('span','',state[s.status]),sub(old),
                el('span','rs-rejected-reason','刷新被拒 · '+short(rejected.at)+' '+rejected.at.slice(-6),
                  !failures.common&&sub(rejected.label)));
            }
            return div('rs-line',el('span','',name),el('span','rs-problem',s.receipt_state==='temporary_rejection'?'临时拒绝 · '+state[s.status]:state[s.status]),t,
              !failures.common&&el('span','rs-rejected-reason',rejected.label));
          }
          const stamp=s.received_at?short(s.received_at)+' '+s.received_at.slice(-6):'—';
          const recovery=key==='operations'&&failures.recovered.get(code);
          const note=recovery&&div('rs-recovered',
            el('span','',s.status==='empty'?'曾返回 102，后续已收空表':'曾返回 102，后续已收'),
            el('span','',recovery.label),el('span','','拒绝登记 '+short(recovery.at)+' '+recovery.at.slice(-6)));
          return div('rs-line',el('span','',name),el('span',s.received_at?'':'rs-problem',s.status==='empty'&&s.receipt_state==='normal_empty'?'正常空表':state[s.status]),sub(stamp),note);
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
    const stale=d.days.reduce((sum,r)=>sum+rejectedLogs(r,d.published_at).retained,0);
    const summary=div('rs-summary',div('',el('b','',pin.historyPinned?'历史版本':'本页版本'),
      el('strong','','F-'+(d.release_id-1e9))),div('',el('b','','商品表现'),el('strong','',d.child_count+' 款 × 3 天')),
      div('',el('b','','SP 每日分项覆盖'),el('strong',alert?'rs-problem':'',n+' / '+total)),
      div('',el('b','','其中空表分项'),el('strong','',String(empty))));
    const line=div('rs-caption',el('strong','','截至本版发布日的 3 天'),sub('每格显示该类已收回执的最晚接收时间'));
    return [summary,line,table(d),
      div('rs-foot',alert&&div('rs-problem','部分回执尚未核实。展开明细查看涉及的类型。'),
        stale>0&&div('rs-problem','有 '+stale+' 个分项后续刷新被拒。已收数量包含此前有效回执，金额与操作按实际接收时点查看。'),
        d.days.some(r=>rejectedLogs(r,d.published_at).count)&&div('','拒绝时间为本库登记时刻，按美西时间显示。'),
        div('','商品表现按试点范围核对。SP 每天核对 11 项，同一份跨日报表可覆盖多天。'),
        div('','SP 共用报表仅说明接收情况，不能据此判断某款商品有投放。'),
        div('','空表表示接口返回零行。缺回执、待核实和待闭日回执均不计为已收，金额不补零。'))];
  }
  const stages=[3,8,15,30,60];
  const beijing=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',
    day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const reviewStates={
    no_record:['本版无回执','empty'],
    scheduled:['未到计划时间','empty'],pending:['本版暂无结果','gap'],unverified:['待核实','gap'],
    unchanged:['核对无变化','good'],revised:['已修订','revised'],outside:['超出入库范围','empty']
  };
  const labels={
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
  const totals=['amount','spend','ad_sales_amount'];
  const isDay=d=>typeof d==='string'&&/^\d{4}-\d\d-\d\d$/.test(d)&&Number.isFinite(Date.parse(d))&&closed(d,0)===d;
  const version=n=>Number.isSafeInteger(n)&&n>1e9&&n<2e9;
  const edition=n=>'F-'+(n-1e9);
  const decimal=s=>typeof s==='string'&&/^-?\d{1,70}(?:\.\d{1,70})?$/.test(s);
  const fieldUnit=k=>k==='seller_skus'?'msku':['acos','tacos'].includes(k)?'%':
    k==='spend'||/(amount|_cost|_sales|_price|_cpc)$/.test(k)?'USD':'number';
  function viewValue(s,unit,delta=false){
    if(s===null)return '未返回';
    let [integer,frac='']=s.replace(/^-/,'').split('.');
    frac=frac.replace(/0+$/,'').padEnd(['USD','%'].includes(unit)?2:0,'0');
    const nonzero=/[1-9]/.test(s);
    const sign=!nonzero?'':s.startsWith('-')?'−':delta?'+':'';
    return sign+(unit==='USD'?'$':'')+BigInt(integer).toLocaleString('en-US')+
      (frac?'.'+frac:'')+(unit==='%'?'%':unit==='msku'?' 个':'');
  }
  function verifyNet(r){
    // Compare the three independent totals without adding channel allocations.
    ok(r.net&&Object.keys(r.net).length===totals.length);
    for(const k of totals){
      const values=r.changes.flatMap(c=>c.fields.filter(f=>f.key===k));
      const net=r.net[k];
      ok(decimal(net)&&values.every(f=>decimal(f.before)&&decimal(f.after)));
      const digits=Math.max(...[net,...values.flatMap(f=>[f.before,f.after])].map(v=>v.split('.')[1]?.length||0));
      const scale=v=>{
        const [a,b='']=v.split('.');
        return BigInt(a+b.padEnd(digits,'0'));
      };
      ok(values.reduce((sum,f)=>sum+scale(f.after)-scale(f.before),0n)===scale(net));
    }
  }
  const pairKeys=[...totals,'order_items','volume','clicks','ad_order_quantity','ads_sales_volume_quantity',
    'acos','tacos','roas'];
  const amountKeys=new Set(totals);
  const required=new Set([...totals,'order_items','volume']);
  const scale70=v=>{
    const [a,b='']=v.split('.');
    return BigInt(a+b.padEnd(70,'0'));
  };
  const sameValue=(a,b)=>a===null||b===null?a===b:scale70(a)===scale70(b);
  function difference(before,after){
    const n=scale70(after)-scale70(before);
    const digits=(n<0n?-n:n).toString().padStart(71,'0');
    return (n<0n?'-':'')+digits.slice(0,-70)+'.'+digits.slice(-70).replace(/0+$/,'').padEnd(2,'0');
  }
  function verifyPairs(r,d,owners){
    // Older servers only supplied changed fields. They can display them,
    // but must not manufacture the other products or a full-day download.
    if(!['products','before_published_at','after_published_at'].some(k=>has(r,k)))return;
    const a=r.before_published_at,b=r.after_published_at;
    ok(clock(a)&&clock(b)&&Date.parse(a)<=Date.parse(r.checked_at)&&Date.parse(b)<=Date.parse(d.published_at)&&
      (r.from_id===r.to_id?a===b:Date.parse(r.checked_at)<=Date.parse(b))&&
      Array.isArray(r.products)&&r.products.length===owners.size);
    const changes=new Map(r.changes.map(c=>[c.child_asin,c.fields]));
    const seen=new Set();
    for(const p of r.products){
      ok(owners.has(p?.child_asin)&&owners.get(p.child_asin)===p.parent_asin&&!seen.has(p.child_asin));
      seen.add(p.child_asin);
      const fields=changes.get(p.child_asin)||[];
      for(const part of [p.before,p.after]){
        ok(part&&Object.keys(part).length===pairKeys.length&&pairKeys.every(k=>has(part,k)&&
          (decimal(part[k])||!required.has(k)&&part[k]===null)));
      }
      for(const k of pairKeys){
        const field=fields.find(f=>f.key===k);
        const changed=!sameValue(p.before[k],p.after[k]);
        ok(changed===!!field&&(!changed||sameValue(field.before,p.before[k])&&sameValue(field.after,p.after[k])));
      }
    }
  }
  function exportPairs(d,r){
    const names={acos:'ACOS%',tacos:'TACOS%'};
    const header=['店铺','美西业务日','复核执行日','复核节点','修订前版本','修订后版本','父 ASIN','子 ASIN',
      '变动字段',...pairKeys.flatMap(k=>{
        const name=names[k]||labels[k];
        return [name+'（前）',name+'（后）',...(amountKeys.has(k)?[name+'净变化']:[])];
      }),'修订前发布时间（美西）','修订后发布时间（美西）','核对时间（美西）','查看版本','币种'];
    const changes=new Map(r.changes.map(c=>[c.child_asin,c.fields.map(f=>f.label).join('、')]));
    const items=r.products.map(p=>[d.store_id,r.day,r.run_day??d.run_day,'D+'+r.checkpoint,r.from_id,r.to_id,
      p.parent_asin,p.child_asin,changes.get(p.child_asin)||'无变化',
      ...pairKeys.flatMap(k=>[p.before[k],p.after[k],...(amountKeys.has(k)?[difference(p.before[k],p.after[k])]:[])]),
      r.before_published_at,r.after_published_at,r.checked_at,d.release_id,'USD']);
    const csv=[header,...items].map(line=>line.map(v=>'"'+String(v??'').replaceAll('"','""')+'"').join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\uFEFF',csv],{type:'text/csv;charset=utf-8'}));
    const link=el('a');
    link.href=url;
    link.download=['商品复核',r.day,'D+'+r.checkpoint,edition(r.from_id),edition(r.to_id),'28款'].join('-')+'.csv';
    try{link.click();}finally{setTimeout(()=>URL.revokeObjectURL(url),1500);}
  }
  function verifyReviews(d,pin,asked,business=false){
    const end=pin.operating_window?.end_date;
    ok(valid(pin)&&d?.store_id===pin.store_id&&d.stage===pin.stage&&d.release_id===pin.release_id&&
      d.release_kind==='focus'&&d.timezone===zone&&d.published_at===pin.published_at&&
      d.parent_count===4&&d.child_count===28&&d.last_day===end&&end===pin.published_at.slice(0,10)&&
      isDay(d.first_day)&&Array.isArray(d.items)&&d.items.length===stages.length);
    if(business){
      ok(!has(d,'run_day')&&!has(d,'run_days')&&isDay(asked)&&d.report_date===asked&&
        d.first_day===pin.operating_window.start_date&&asked>=d.first_day&&asked<=end);
    }else{
      ok(!has(d,'report_date')&&isDay(d.run_day)&&d.first_day>=closed(end,364)&&d.first_day<=d.run_day&&d.run_day<=end&&
        d.run_day===(asked||end)&&Array.isArray(d.run_days)&&
        d.run_days.every((v,i,a)=>isDay(v)&&v>=d.first_day&&v<=end&&(!i||v<a[i-1])));
    }
    const m=window.RuiyiFocus;
    const owners=new Map();
    ok(m.enabled===true&&m.pairs&&Array.isArray(m.parents)&&new Set(m.parents).size===4&&m.parents.length===4&&
      Array.isArray(m.children)&&new Set(m.children).size===28&&m.children.length===28);
    const asin=v=>typeof v==='string'&&/^[A-Z0-9]{10}$/.test(v);
    for(const p of m.parents){
      ok(asin(p)&&Array.isArray(m.pairs[p])&&m.pairs[p].length>0);
      for(const c of m.pairs[p]){
        ok(asin(c)&&!owners.has(c)&&m.children.includes(c));
        owners.set(c,p);
      }
    }
    ok(owners.size===m.children.length);
    for(const [index,r] of d.items.entries()){
      const run=business?closed(asked,-stages[index]):d.run_day;
      ok(r?.checkpoint===stages[index]&&r.day===closed(run,r.checkpoint)&&typeof r.status==='string'&&
        has(reviewStates,r.status)&&Array.isArray(r.changes)&&r.changes.length<=owners.size);
      if(business){
        ok(r.run_day===run&&clock(r.planned_at)&&r.planned_at.slice(0,19)===run+'T18:35:00'&&r.status!=='outside');
        const planned=Date.parse(r.planned_at)>Date.parse(d.published_at);
        if(['scheduled','pending','no_record'].includes(r.status)){
          ok(r.status===(planned?'scheduled':run===end?'pending':'no_record'));
        }else ok(run<=end);
      }else ok(!has(r,'planned_at')&&!has(r,'run_day')&&r.status!=='no_record');
      if(!business&&(r.status==='scheduled'||r.status==='pending')){
        const early=d.run_day===end&&d.published_at.slice(11,19)<'18:35:00';
        ok((r.status==='scheduled')===early);
      }
      const revised=r.status==='revised';
      if(!revised&&r.status!=='unchanged'){
        ok(r.checked_at===null&&r.from_id===null&&r.to_id===null&&r.net===null&&!r.changes.length&&
          !['products','before_published_at','after_published_at'].some(k=>has(r,k)));
        continue;
      }
      ok((business||d.run_days.includes(run))&&clock(r.checked_at)&&r.checked_at.slice(0,10)===run&&
        Date.parse(r.checked_at)<=Date.parse(d.published_at)&&
        version(r.from_id)&&version(r.to_id)&&r.from_id<=r.to_id&&r.to_id<=pin.release_id&&
        revised===(r.changes.length>0)&&(!revised||r.to_id>r.from_id));
      const seen=new Set();
      for(const c of r.changes){
        ok(owners.has(c?.child_asin)&&owners.get(c.child_asin)===c.parent_asin&&!seen.has(c.child_asin)&&
          Array.isArray(c.fields)&&c.fields.length&&c.fields.length<=Object.keys(labels).length);
        seen.add(c.child_asin);
        const keys=new Set();
        for(const f of c.fields){
          ok(typeof f.key==='string'&&has(labels,f.key)&&!keys.has(f.key)&&f.label===labels[f.key]&&
            f.unit===fieldUnit(f.key)&&[f.before,f.after].every(v=>v===null||decimal(v)));
          keys.add(f.key);
          if(f.unit==='msku')ok([f.before,f.after].every(v=>v!==null&&/^\d+$/.test(v)));
          else ok(viewValue(f.before,f.unit)!==viewValue(f.after,f.unit));
        }
      }
      verifyNet(r);
      verifyPairs(r,d,owners);
    }
  }
  function changesTable(r,live){
    const body=el('tbody');
    for(const c of r.changes){
      c.fields.forEach((f,i)=>{
        const row=el('tr');
        if(!i){
          const product=el('th','',c.child_asin,sub('父体 '+c.parent_asin));
          const links=div('rs-versions');
          for(const [kind,label,version] of [['before','修订前',r.from_id],['after','修订后',r.to_id]]){
            const link=el('a','',label+' '+edition(version));
            link.dataset.rs=kind;
            link.href='/workbench?'+new URLSearchParams({view:'overview',detail:c.child_asin,
              start_date:r.day,end_date:r.day,release_id:version});
            link.target='_blank';link.rel='noopener noreferrer';
            link.title='打开 '+r.day+' '+c.child_asin+' 的'+label+'商品详情';
            link.onclick=e=>{if(!live(link))e.preventDefault();};
            links.append(link);
          }
          product.append(links);
          product.rowSpan=c.fields.length;row.append(product);
        }
        row.append(el('td','',labels[f.key],f.unit==='msku'&&sub('编码集合变更，展示数量')),
          el('td','rs-num',viewValue(f.before,f.unit)),el('td','rs-num',viewValue(f.after,f.unit)));
        body.append(row);
      });
    }
    return div('rs-change-list',el('table','',el('thead','',el('tr','',el('th','','子 ASIN'),
      el('th','','变动字段'),el('th','rs-num','修订前'),el('th','rs-num','修订后'))),body));
  }
  function reviewTable(d,live){
    const body=el('tbody');
    const business=has(d,'report_date');
    let collapse;
    const amounts=totals.map(k=>el('th','rs-num',labels[k],business&&sub('净变化')));
    const grid=el('table','rs-review-grid',el('thead','',el('tr','',el('th','','复核节点'),
      el('th','',business?'现行计划 · 美西':'业务日'),el('th','','本版结果'),...amounts,el('th','','核对时间 / 版本'),el('th','',''))),body);
    if(business)grid.classList.add('rs-business-grid');
    for(const r of d.items){
      const action=el('td');
      const node='D+'+r.checkpoint+(r.checkpoint===3?' 固化':r.checkpoint===60?' 末次':'');
      const fields=r.changes.flatMap(c=>c.fields.map(f=>f.key));
      const kind=fields.every(k=>k==='seller_skus')?'仅 MSKU':
        fields.some(k=>totals.includes(k))?'主要金额变动':'主要金额未变';
      const status=el('td','',chip(...reviewStates[r.status]),r.changes.length?sub(r.changes.length+' 个子体 · '+kind):null);
      const planned=business?el('td','',text(r.planned_at).slice(0,16),sub('北京 '+beijing.format(Date.parse(r.planned_at)))):el('td','',r.day);
      const row=el('tr','',el('th','',node),planned,status,
        totals.map(k=>el('td','rs-num',r.net?viewValue(r.net[k],'USD',true):'—')),
        el('td','',r.checked_at?short(r.checked_at):'—',r.checked_at&&sub(edition(r.from_id)+
          (r.from_id===r.to_id?'':' → '+edition(r.to_id)))),action);
      row.dataset.checkpoint=String(r.checkpoint);
      if(business&&r===d.items.find(v=>v.status==='scheduled'||v.status==='pending')){
        row.classList.add('rs-upcoming');
      }
      body.append(row);
      if(r.products){
        const save=button('导出对照',()=>{
          if(!live(save))return;
          try{exportPairs(d,r);}
          catch{save.textContent='重试导出';save.title='本次未能导出，请重试。';}
        },'rs-export');
        save.dataset.rs='export-pairs';
        save.title=r.day+' · 导出 28 款商品核对前后的金额、订单和比率';
        save.setAttribute('aria-label',r.day+(business?' D+'+r.checkpoint:'')+' 导出对照');
        action.append(save);
      }
      if(!r.changes.length)continue;
      const detail=el('tr','rs-detail');
      const contents=el('td');contents.colSpan=8;
      detail.id='rs-change-'+r.checkpoint;detail.hidden=true;detail.append(contents);body.append(detail);
      const control=button('明细',()=>{
        const opening=detail.hidden;
        if(collapse)collapse();
        if(opening){
          contents.replaceChildren(changesTable(r,live));
          detail.hidden=false;control.textContent='收起';control.setAttribute('aria-expanded','true');
          collapse=()=>{detail.hidden=true;control.textContent='明细';control.setAttribute('aria-expanded','false');collapse=null;};
        }
      },'rs-link');
      control.setAttribute('aria-expanded','false');control.setAttribute('aria-controls',detail.id);
      control.setAttribute('aria-label',r.day+(business?' D+'+r.checkpoint:'')+' 修订明细');action.append(control);
    }
    return grid;
  }
  function renderBusiness(d,load,live){
    const input=tagged('business-date',el('input','rs-date'));
    input.type='date';input.min=d.first_day;input.max=d.last_day;input.value=d.report_date;
    input.setAttribute('aria-label','业务日（美西）');
    input.onchange=()=>{
      if(!isDay(input.value)||!input.validity.valid){input.value=d.report_date;return;}
      if(input.value!==d.report_date)load(input.value);
    };
    const prev=button('前一天',()=>load(closed(d.report_date,1)));
    const next=button('后一天',()=>load(closed(d.report_date,-1)));
    prev.disabled=input.value===input.min;next.disabled=input.value===input.max;
    const tools=div('rs-tools',el('label','','业务日（美西）',input),prev,next);
    const done=d.items.filter(r=>r.checked_at).length;
    const due=d.items.find(r=>['pending','scheduled'].includes(r.status));
    const label=due?(due.status==='pending'?'本版尚无结果 · ':'下一计划 · ')+
      'D+'+due.checkpoint+'　美西 '+text(due.planned_at).slice(0,16):
      d.items.at(-1).checked_at?'已核实 D+60 末次复核':d.items.at(-1).run_day<d.last_day?'自动复核期已过':'请查看各节点回执';
    const later=d.items.filter(r=>r.status==='scheduled').length;
    const caption=div('rs-caption',el('strong','',label),sub(edition(d.release_id)+' · 已核实 '+done+' 项 · 未到期 '+later+' 项'));
    return [tools,caption,reviewTable(d,live),div('rs-foot',
      div('','金额为四个父体下 28 款商品的合计净变化（美元）。计划栏按现行规则推算，实际核对以回执为准。'),
      div('','本版无回执表示截至本版发布时没有可核实的自动复核记录。超过 D+60 停止自动复核，管理员仍可按商品复核近一年。'))];
  }
  function renderReviews(d,load,live){
    const input=el('input','rs-date');
    input.type='date';input.value=d.run_day;input.min=d.first_day;input.max=d.last_day;
    input.setAttribute('aria-label','复核执行日（美西）');
    input.onchange=()=>{
      if(!isDay(input.value)||!input.validity.valid){input.value=d.run_day;return;}
      if(input.value!==d.run_day)load(input.value);
    };
    const latest=d.run_days[0];
    const quick=latest&&latest!==d.run_day&&button('最近记录 '+latest,()=>load(latest));
    const reset=d.run_day!==d.last_day&&latest!==d.last_day&&button('回到本版日',()=>load(d.last_day),'rs-link');
    const count=d.items.filter(r=>r.checked_at).length;
    const tools=div('rs-tools',el('label','','复核执行日（美西）',input),quick,reset);
    const caption=div('rs-caption',el('strong','','已核实 '+count+' / 5 个节点'),sub('金额列为 28 个子体合计净变化（美元）'));
    return [tools,caption,reviewTable(d,live),div('rs-foot',
      d.items.some(r=>r.products)&&div('','导出对照含该业务日全部 28 款商品。点明细里的版本链接，可在新标签页查看该款当日数据。'),
      div('','美西 18:35 首次计划核对。业务日后第 3 天固化，第 8、15、30、60 天自动复核，超过 60 天不再自动复核。'),
      div('','只显示截至本版发布时已核实的自动复核记录。横线表示没有可核实的数值。'))];
  }
  // The selected day is local to this drawer. The administrator shortcut
  // only prefills a review form. It does not submit or approve anything.
  const trailKeys=[...totals,'acos','tacos','roas'];
  const trailKind=k=>k===-1?'人工复核':k===0?'专项核对':'D+'+k+(k===3?' 固化':' 复核');
  const tagged=(name,node)=>{node.dataset.rs=name;return node;};
  function verifyTrail(d,pin,child,asked){
    const inside=v=>isDay(v)&&v>=pin.start_date&&v<=pin.end_date;
    ok(valid(pin)&&window.RuiyiFocus.children.includes(child)&&
      ['store_id','release_id','stage','release_kind','published_at','start_date','end_date'].every(k=>d[k]===pin[k])&&
      d.timezone===zone&&d.currency==='USD'&&d.child_asin===child&&inside(d.report_date)&&
      (!asked||d.report_date===asked)&&Array.isArray(d.review_dates)&&d.review_dates.length<=366&&
      d.review_dates.every((day,i,a)=>inside(day)&&(!i||a[i-1]>day))&&Array.isArray(d.items)&&
      ['empty','unverified','ready'].includes(d.status)&&(d.status==='ready')===(d.items.length>0)&&
      (d.status==='unverified'||d.review_dates.includes(d.report_date)===(d.status==='ready')));
    let newer=null;
    const unique=new Set();
    for(const r of d.items){
      const k=r.checkpoint,manual=k===-1,changed=r.fields?.length>0;
      const signature=[k,r.from_id,r.to_id,r.checked_at].join('/');
      ok(!unique.has(signature)&&[-1,0,...stages].includes(k)&&
        isDay(r.run_day)&&r.run_day>=d.report_date&&r.run_day<=pin.published_at.slice(0,10)&&
        (k<=0||closed(r.run_day,k)===d.report_date)&&clock(r.checked_at)&&
        clock(r.before_published_at)&&clock(r.after_published_at)&&r.before_published_at.slice(0,10)>=d.report_date&&
        version(r.from_id)&&version(r.to_id)&&r.from_id<=r.to_id&&r.to_id<=pin.release_id&&
        (!changed||r.from_id<r.to_id)&&Array.isArray(r.fields)&&r.fields.length<=Object.keys(labels).length);
      unique.add(signature);
      const checked=Date.parse(r.checked_at),before=Date.parse(r.before_published_at),after=Date.parse(r.after_published_at);
      const age=(Date.parse(r.run_day)-Date.parse(d.report_date))/86400000;
      const queryAge=(Date.parse(r.checked_at.slice(0,10))-Date.parse(d.report_date))/86400000;
      ok((!manual||age<=365&&queryAge>=3&&queryAge<=age)&&(k!==0||age>=3&&age<=60));
      ok(before<=after&&after<=Date.parse(pin.published_at)&&checked<=Date.parse(pin.published_at)&&
        (r.from_id===r.to_id?before===after&&!manual:checked<=after)&&
        (manual?r.after_published_at.slice(0,10)===r.run_day:
          before<=checked&&r.checked_at.slice(0,10)===r.run_day));
      verifyTrailValues(r,newer);
      newer=r;
    }
  }
  function verifyTrailValues(r,newer){
    const seen=new Set();
    for(const f of r.fields){
      ok(typeof f.key==='string'&&has(labels,f.key)&&f.label===labels[f.key]&&!seen.has(f.key)&&
        f.unit===fieldUnit(f.key)&&[f.before,f.after].every(v=>v===null||decimal(v)));
      if(f.unit==='msku')ok([f.before,f.after].every(v=>typeof v==='string'&&/^\d+$/.test(v)));
      else ok(!sameValue(f.before,f.after));
      seen.add(f.key);
    }
    for(const side of [r.before,r.after]){
      ok(side&&Object.keys(side).length===trailKeys.length&&trailKeys.every(key=>has(side,key)&&
        (decimal(side[key])||!amountKeys.has(key)&&side[key]===null)));
    }
    for(const key of trailKeys){
      const a=r.before[key],b=r.after[key],f=r.fields.find(v=>v.key===key);
      ok(f?sameValue(a,f.before)&&sameValue(b,f.after):sameValue(a,b));
      if(newer)ok(sameValue(newer.before[key],b));
    }
    if(newer)ok(r.to_id<=newer.from_id);
  }
  function rollingTrail(d){
    if(!has(d,'rolling')&&!has(d,'rolling_dates'))return {items:[],dates:[]};
    try{
      const {rolling_dates:dates,rolling:{status,items}}=d;
      const inside=s=>clock(s)&&s.slice(0,10)>=d.report_date&&s.slice(0,10)<=closed(d.report_date,-2)&&
        Date.parse(s)<=Date.parse(d.published_at);
      ok(Array.isArray(dates)&&dates.length<=366&&dates.every((v,i)=>isDay(v)&&v>=d.start_date&&v<=d.end_date&&
        (!i||v<dates[i-1]))&&['empty','ready','unverified'].includes(status)&&Array.isArray(items)&&
        (status==='ready')===!!items.length&&(status==='unverified'||dates.includes(d.report_date)===!!items.length));
      let newer;
      for(const r of items){
        ok(!has(r,'checkpoint')&&!has(r,'checked_at')&&version(r.from_id)&&version(r.to_id)&&
          r.from_id<r.to_id&&r.to_id<=d.release_id&&Array.isArray(r.fields)&&r.fields.length>0&&
          r.fields.length<=Object.keys(labels).length&&r.fields.every(f=>f.key!=='seller_skus')&&
          [r.before_published_at,r.after_published_at,r.before_received_at,r.after_received_at].every(inside));
        const early=Date.parse(r.before_received_at),late=Date.parse(r.after_received_at);
        ok(early<late&&early<=Date.parse(r.before_published_at)&&Date.parse(r.before_published_at)<=late&&
          late<=Date.parse(r.after_published_at)&&(!newer||late<=Date.parse(newer.before_received_at)));
        verifyTrailValues(r,newer);
        newer=r;
      }
      return {items,dates,failed:status==='unverified'};
    }catch{return {items:[],dates:[],failed:true};}
  }
  function trailFields(r){
    return [...trailKeys.map(key=>({key,label:labels[key],unit:fieldUnit(key),before:r.before[key],after:r.after[key]})),
      ...r.fields.filter(f=>!trailKeys.includes(f.key))];
  }
  const ratioBase={acos:'ad_sales_amount',tacos:'amount',roas:'spend'};
  function trailBasis(side,key){
    const base=ratioBase[key];
    return base&&side[key]!==null&&sameValue(side[base],'0')?
      labels[base]+'为零，保留领星直返值':'';
  }
  function trailCell(side,field,value){
    const note=trailBasis(side,field.key);
    const cell=el('td','',viewValue(value,field.unit));
    if(note)cell.append(el('span','rs-basis-note',note));
    return cell;
  }
  function trailLink(d,id,tag,label,active){
    const day=d.report_date;
    const query=new URLSearchParams({view:'overview',detail:d.child_asin,start_date:day,end_date:day});
    if(id!=null)query.set('release_id',id);
    const a=tagged(tag,el('a','rs-trail-link',label));
    a.href='/workbench?'+query;
    a.target='_blank';a.rel='noopener noreferrer';
    a.title=d.child_asin+' · '+day+' · '+label+'（新标签页）';
    a.onclick=a.onauxclick=event=>{if(!active(a)||a.origin!==location.origin)event.preventDefault();};
    return a;
  }
  function exportTrail(d,recent){
    const lines=[['店铺','子 ASIN','美西业务日','查看版本','复核类型','执行日（美西）','实际核对时间（美西）',
      '前版','后版','前版发布时间（美西）','后版发布时间（美西）','字段','单位','核对前','核对后','字段有变化',
      '滚动更新前接收（美西）','滚动更新后接收（美西）','核对前口径提示','核对后口径提示']];
    for(const r of [...d.items,...recent.items]){
      const rolling=!has(r,'checkpoint');
      for(const f of trailFields(r)){
        lines.push([d.store_id,d.child_asin,d.report_date,d.release_id,rolling?'滚动更新':trailKind(r.checkpoint),r.run_day,
          r.checked_at,r.from_id,r.to_id,r.before_published_at,r.after_published_at,f.label,
          f.unit==='msku'?'MSKU 数量':f.unit,f.before,f.after,r.fields.some(item=>item.key===f.key)?'是':'否',
          rolling?r.before_received_at:null,rolling?r.after_received_at:null,
          trailBasis(r.before,f.key),trailBasis(r.after,f.key)]);
      }
    }
    const csv=lines.map(row=>row.map(v=>'"'+String(v??'').replaceAll('"','""')+'"').join(',')).join('\r\n');
    const a=el('a'),url=URL.createObjectURL(new Blob(['\uFEFF',csv],{type:'text/csv;charset=utf-8'}));
    a.href=url;a.download=['单品复核',d.child_asin,d.report_date,edition(d.release_id)].join('-')+'.csv';
    try{a.click();}finally{setTimeout(()=>URL.revokeObjectURL(url),1500);}
  }
  function trailEntry(d,r,first,active,rolling=false){
    const entry=tagged(rolling?'rolling-entry':'trail-entry',el('details','rs-trail-entry'));
    const changed=!!r.fields.length;
    const status=changed?r.fields.length+' 项变动':'本款未变';
    const table=el('table','',el('thead','',el('tr','',el('th','','指标'),
      el('th','',rolling?'更新前':'核对前'),el('th','',rolling?'更新后':'核对后'))));
    const body=el('tbody');
    for(const f of trailFields(r)){
      const keyChanged=r.fields.some(v=>v.key===f.key);
      const row=el('tr',keyChanged?'rs-delta':'',el('th','',f.label,f.unit==='msku'&&sub('编码集合变化，显示数量')),
        trailCell(r.before,f,f.before),trailCell(r.after,f,f.after));
      row.dataset.metric=f.key;body.append(row);
    }
    table.append(body);
    const from=edition(r.from_id),to=edition(r.to_id);
    const release=r.from_id===r.to_id?from:from+' → '+to;
    const stamp=s=>s.slice(0,19).replace('T',' ')+' '+s.slice(-6);
    const info=rolling?div('rs-clock',div('','前次接收　'+stamp(r.before_received_at)),
      div('','本次接收　'+stamp(r.after_received_at)),div('','本次发布　'+stamp(r.after_published_at))):
      div('rs-clock',div('','核对　'+stamp(r.checked_at)),
      r.from_id===r.to_id?div('','沿用 '+from+'，本次未发新版'):
        div('','发布　'+stamp(r.after_published_at)));
    const key=rolling&&['spend','ad_sales_amount','amount'].find(k=>!sameValue(r.before[k],r.after[k]));
    const badge=key?({spend:'花费',ad_sales_amount:'广告销售',amount:'销售额'})[key]+' '+
      viewValue(difference(r.before[key],r.after[key]),'USD',true):status;
    const one=r.from_id===r.to_id;
    const links=div('rs-trail-versions',
      !one&&trailLink(d,r.from_id,'trail-before','查看前版 '+from,active),
      trailLink(d,r.to_id,'trail-after',(one?'查看该版 ':'查看后版 ')+to,active));
    entry.append(el('summary','',el('strong','',rolling?'滚动更新':trailKind(r.checkpoint)),
      el('span','',release),el('span',changed?'rs-touched':'rs-same',badge)),info,links,table);
    entry.open=first;
    return entry;
  }
  function createTrail({pin,child,active,reviewBounds,onReviewDay}){
    if(!valid(pin)||!isDay(pin.start_date)||!isDay(pin.end_date)||pin.start_date>pin.end_date||
      !window.RuiyiFocus.children?.includes(child)||typeof active!=='function')return null;
    const box=el('details','rs-product-trail'),body=tagged('trail-body',div('rs-trail-body'));
    const trigger=tagged('product-trail',el('summary','','本款复核记录',sub('含业务日及随后两日的滚动变化')));
    box.append(trigger,body);
    let request=null,selected;
    const live=ctl=>ctl===request&&box.isConnected&&box.open&&active();
    const hint=msg=>div('rs-trail-hint',msg);
    const clear=()=>{request?.abort();request=null;body.replaceChildren();body.removeAttribute('aria-busy');};
    function render(d,ctl){
      const input=tagged('trail-date',el('input',''));
      input.type='date';input.min=pin.start_date;input.max=pin.end_date;input.value=d.report_date;
      input.setAttribute('aria-label','本款复核业务日（美西）');
      const recent=rollingTrail(d);
      const dates=[...new Set([...d.review_dates,...recent.dates])].sort().reverse();
      const last=dates.filter(day=>day<d.report_date)[0];
      const next=dates.filter(day=>day>d.report_date).at(-1);
      const choose=day=>{if(day&&live(ctl)&&input.isConnected)load(day);};
      input.onchange=()=>{
        if(!isDay(input.value)||!input.validity.valid){input.value=d.report_date;return;}
        if(input.value!==d.report_date)choose(input.value);
      };
      const jump=(when,title)=>{
        if(!when)return null;
        const b=tagged('trail-quick',button(title,()=>choose(when),'rs-trail-link'));
        b.title=title+'有复核记录的日期 '+when;
        return b;
      };
      const toolbar=div('rs-trail-actions',el('label','','业务日 ',input),jump(last,'上次'),jump(next,'下次'));
      const current=node=>{
        if(!live(ctl)||!node.isConnected||!body.contains(node)||input.value!==d.report_date)return false;
        const ctx=actual();
        return valid(ctx)&&window.RuiyiFocus.children?.includes(child)&&
          ['store_id','stage','release_id','role','published_at','historyPinned','scope_id','start_date','end_date']
            .every(k=>ctx[k]===pin[k]);
      };
      if(d.items.length||recent.items.length){
        const save=tagged('trail-export',button('导出全部',()=>{
          if(!current(save))return;
          try{exportTrail(d,recent);}catch{save.textContent='重试导出';}
        },'rs-trail-link'));
        save.setAttribute('aria-label','导出本款当日复核记录');
        save.title='包含该款当日已核实的全部复核与滚动变化';
        toolbar.append(save);
      }
      body.replaceChildren(toolbar);
      const day=d.report_date;
      const canReview=()=>pin.role==='admin'&&isDay(reviewBounds?.first)&&isDay(reviewBounds.last)&&
        typeof reviewBounds.pinned==='boolean'&&reviewBounds.first<=day&&day<=reviewBounds.last;
      if(canReview()){
        const pinned=reviewBounds.pinned||pin.historyPinned===true;
        const open=pinned?trailLink(d,null,'trail-review-latest','查看最新版本复核',node=>current(node)&&canReview()):
          typeof onReviewDay==='function'&&tagged('trail-review-day',button('复核这一天',()=>{
            if(current(open)&&canReview()&&!reviewBounds.pinned)onReviewDay(day);
          },'rs-trail-link'));
        if(open)body.append(div('rs-trail-admin',sub(day+' · '+(pinned?'历史版本':'仅此子体')),open));
      }
      if(d.status==='unverified')body.append(hint('该日复核记录未通过核验。'));
      if(d.items.length)body.append(...d.items.map((r,i)=>trailEntry(d,r,i===0,current)));
      if(recent.failed)body.append(hint('该日滚动更新未通过核验，暂不展示。'));
      if(recent.items.length){
        const monetary=recent.items.filter(r=>r.fields.some(f=>amountKeys.has(f.key)));
        const entries=div('rs-roll-list');
        let only=recent.items.length>6&&monetary.length>0&&monetary.length<recent.items.length;
        const change=tagged('rolling-filter',button('',()=>{
          if(!live(ctl)||!change.isConnected)return;
          only=!only;showUpdates();
        },'rs-trail-link'));
        function showUpdates(){
          const rows=only?monetary:recent.items;
          change.textContent=only?'显示全部变化':'仅金额变化';
          entries.replaceChildren(...rows.map((r,i)=>trailEntry(d,r,!d.items.length&&!i,current,true)));
        }
        body.append(div('rs-rolling-caption',el('span','','滚动更新 '+recent.items.length+' 次 · 金额变化 '+monetary.length+' 次'),
          monetary.length>0&&monetary.length<recent.items.length&&change),entries);
        showUpdates();
      }
      if(!d.items.length&&!recent.items.length){
        if(d.status==='empty'&&!recent.failed)body.append(hint('本版没有该款当日的生效复核记录或已核实滚动变化。'));
      }else body.append(hint('仅列本款已核实的记录。滚动更新按该业务日及随后两日的发布版本对照。渠道明细不重复加总。'));
    }
    async function load(day){
      if(!box.isConnected||!box.open||!active())return;
      clear();
      const ctl=request=new AbortController();
      const params=new URLSearchParams({store_id:pin.store_id,release_id:pin.release_id,child_asin:child,
        start_date:pin.start_date,end_date:pin.end_date});
      if(day)params.set('report_date',day);
      body.setAttribute('aria-busy','true');body.replaceChildren(hint('正在核对本款记录…'));
      const timer=setTimeout(()=>ctl.abort(),25000);
      try{
        const reply=await fetch('/api/v2/sync/product-reviews?'+params,
          {credentials:'same-origin',cache:'no-store',redirect:'error',signal:ctl.signal});
        if(!reply.ok)throw reply.status;
        const d=await reply.json();
        if(!live(ctl))return;
        ok(!ctl.signal.aborted);
        verifyTrail(d,pin,child,day);
        selected=d.report_date;
        render(d,ctl);
      }catch(e){
        if(!live(ctl))return;
        const alert=hint([401,403,409].includes(e)?'版本或访问权限已变更，请重新打开商品。':'未能核实本款复核记录。');
        alert.setAttribute('role','alert');
        if(![401,403,409].includes(e))alert.append(button('重新读取',()=>{if(live(ctl))load(day);},'rs-trail-link'));
        body.replaceChildren(alert);
      }finally{
        clearTimeout(timer);
        if(live(ctl))body.removeAttribute('aria-busy');
      }
    }
    box.ontoggle=()=>box.open?load(selected):clear();
    box.dispose=clear;
    return box;
  }
  window.PilotProductTrail=Object.freeze({create:createTrail});

  // One child only. Keep the direct browser fields and the independent
  // provider totals. Missing counts cannot be filled from another device.
  const trafficCounts={
    sessions_total:'会话数',sessions:'浏览器会话数',sessions_mobile:'移动应用会话数',
    page_views_total:'浏览量',page_views:'浏览器浏览量',page_views_mobile:'移动应用浏览量',
    order_items:'订单量',volume:'销量',ad_order_quantity:'广告订单量',clicks:'广告点击量'
  };
  const trafficRates={
    cvr:['订单转化率','order_items','sessions_total'],
    volume_cvr:['销量转化率','volume','sessions_total'],
    ad_cvr:['广告转化率','ad_order_quantity','clicks']
  };
  const trafficColumns={...trafficCounts,...Object.fromEntries(
    Object.entries(trafficRates).map(([key,[label]])=>[key,label+'%']))};
  const trafficSources={openapi:'OpenAPI',mcp:'MCP'};
  function verifyTraffic(d,pin,child){
    const size=(Date.parse(pin.end_date)-Date.parse(pin.start_date))/86400000+1;
    ok(valid(pin)&&window.RuiyiFocus.children.includes(child)&&
      ['store_id','stage','release_kind','release_id','published_at','start_date','end_date'].every(k=>d[k]===pin[k])&&
      d.child_asin===child&&d.timezone===zone&&size>=1&&size<=366&&Array.isArray(d.days)&&d.days.length===size&&
      d.basis===(size===1?'source':'ratio_of_sums'));
    function values(v){
      ok(v&&Object.keys(v).length===Object.keys(trafficColumns).length);
      for(const k of Object.keys(trafficColumns)){
        ok(has(v,k)&&(v[k]===null||typeof v[k]==='string'&&
          (has(trafficCounts,k)?/^\d{1,70}$/:/^\d{1,70}(?:\.\d{1,70})?$/).test(v[k])));
      }
    }
    values(d.summary);
    const published=pin.published_at.slice(0,10);
    for(const [i,r] of d.days.entries()){
      ok(r.day===closed(pin.start_date,-i)&&typeof r.source==='string'&&has(trafficSources,r.source)&&
        clock(r.received_at)&&Date.parse(r.received_at)<=Date.parse(pin.published_at)&&
        (r.day===published?r.received_at.slice(0,10)===r.day:r.received_at.slice(0,10)>r.day));
      values(r.values);
      for(const k of Object.keys(trafficCounts))ok(r.values[k]===null||BigInt(r.values[k])<2n**63n);
      for(const metric of ['sessions','page_views']){
        const [browser,mobile,total]=[metric,metric+'_mobile',metric+'_total'].map(k=>r.values[k]);
        if(![browser,mobile,total].includes(null))ok(BigInt(browser)+BigInt(mobile)===BigInt(total));
      }
    }
    const s=d.summary;
    if(size===1){
      for(const k of Object.keys(trafficColumns))ok(sameValue(s[k],d.days[0].values[k]));
      return;
    }
    for(const k of Object.keys(trafficCounts)){
      if(d.days.some(r=>r.values[k]===null))ok(s[k]===null);
      else ok(s[k]!==null&&d.days.reduce((n,r)=>n+BigInt(r.values[k]),0n)===BigInt(s[k]));
    }
    // Check the percentage to hundredths, half up, without floating
    // point division. A source day's percentage is never recomputed.
    for(const [k,[,top,bottom]] of Object.entries(trafficRates)){
      if(s[top]===null||s[bottom]===null||BigInt(s[bottom])===0n)ok(s[k]===null);
      else{
        const n=BigInt(s[top]),den=BigInt(s[bottom]);
        const cents=(n*20000n+den)/(2n*den);
        ok(s[k]!==null&&scale70(s[k])===cents*10n**68n);
      }
    }
  }
  function exportTraffic(d){
    const rows=[['店铺','子 ASIN','查看版本','发布时间（美西）','开始美西日','截止美西日',
      '美西业务日','来源','接收时间（美西）',...Object.values(trafficColumns)]];
    for(const r of d.days)rows.push([d.store_id,d.child_asin,d.release_id,d.published_at,d.start_date,
      d.end_date,r.day,trafficSources[r.source],r.received_at,...Object.keys(trafficColumns).map(k=>r.values[k])]);
    const csv=rows.map(row=>row.map(x=>'"'+String(x??'').replaceAll('"','""')+'"').join(',')).join('\r\n');
    const a=el('a'),url=URL.createObjectURL(new Blob(['\uFEFF',csv],{type:'text/csv;charset=utf-8'}));
    a.href=url;
    a.download=['流量与转化',d.child_asin,d.start_date,d.end_date,edition(d.release_id)].join('-')+'.csv';
    try{a.click();}finally{setTimeout(()=>URL.revokeObjectURL(url),1500);}
  }
  function trafficTable(v,daily){
    const num=k=>v[k]===null?(daily?'未返回':'缺值'):viewValue(v[k],'number');
    const table=(titles,rows)=>el('table','',el('thead','',el('tr','',titles.map(t=>el('th','',t)))),
      el('tbody','',rows));
    const devices=table(['流量','合计','浏览器','移动应用'],
      [['sessions','会话数'],['page_views','浏览量']].map(([k,title])=>el('tr','',
        el('th','',title),[k+'_total',k,k+'_mobile'].map(key=>el('td','',num(key))))));
    const rates=table(['转化指标','分子 / 分母',daily?'领星原值':'区间转化率'],Object.entries(trafficRates).map(([k,[label,a,b]])=>{
      const absent=v[a]===null||v[b]===null;
      const zero=v[b]!==null&&BigInt(v[b])===0n;
      const value=v[k]!==null?viewValue(v[k],'%'):daily?'未返回':absent?'缺值':'—';
      return el('tr','',el('th','',label,sub(trafficCounts[a]+' / '+trafficCounts[b])),
        el('td','',num(a)+' / '+num(b)),el('td','',el('strong','',value),zero?sub('分母为零'):Number(v[k])>100&&sub(daily?'超过 100%，保留原值':'区间转化率超过 100%')));
    }));
    return [devices,rates];
  }
  function createTraffic({pin,child,active}){
    if(!valid(pin)||!isDay(pin.start_date)||!isDay(pin.end_date)||pin.start_date>pin.end_date||
      (Date.parse(pin.end_date)-Date.parse(pin.start_date))/86400000>=366||
      pin.start_date<pin.operating_window?.start_date||pin.end_date>pin.published_at.slice(0,10)||
      !window.RuiyiFocus.children?.includes(child)||
      !/^[A-Z0-9]{10}$/.test(child)||typeof active!=='function')return null;
    const box=el('details','rs-product-trail rs-traffic');
    const body=tagged('traffic-body',div('rs-traffic-body'));
    box.append(tagged('traffic-trigger',el('summary','','流量与转化',sub('本款 · 会话与浏览量'))),body);
    let request,disposed=false;
    const visible=()=>!disposed&&box.open&&box.isConnected&&active();
    const live=ctl=>ctl===request&&visible();
    function clear(){
      request?.abort();request=null;body.replaceChildren();body.removeAttribute('aria-busy');
    }
    function render(d,ctl){
      const many=d.days.length>1,last=d.days.length-1;
      const save=tagged('traffic-export',button('导出逐日',()=>{
        if(!live(ctl)||!save.isConnected)return;
        try{exportTraffic(d);}catch{save.textContent='重试导出';}
      },'rs-trail-link'));
      save.title='导出本款所选区间逐日原值（百分数已换算，空值留空）';
      const period=tagged('traffic-period',button('区间合计',()=>show(null),'rs-trail-link'));
      const daily=tagged('traffic-daily',button('逐日核对',()=>show(selected),'rs-trail-link'));
      const summary=tagged('traffic-summary',div('rs-traffic-values'));
      const proof=tagged('traffic-day',div('rs-traffic-values'));
      const input=tagged('traffic-date',el('input',''));
      input.type='date';input.min=d.start_date;input.max=d.end_date;input.setAttribute('aria-label','美西流量日期');
      let selected=last;
      const prev=tagged('traffic-prev',button('前一天',()=>show(selected-1),'rs-trail-link'));
      const next=tagged('traffic-next',button('后一天',()=>show(selected+1),'rs-trail-link'));
      const dates=div('rs-trail-actions rs-traffic-dates',prev,input,next);
      input.onchange=()=>{
        if(!input.validity.valid||!isDay(input.value)){input.value=d.days[selected].day;return;}
        show((Date.parse(input.value)-Date.parse(d.start_date))/86400000);
      };
      const note=msg=>div('rs-trail-hint',msg);
      if(many){
        const missing=Object.values(d.summary).some(v=>v===null);
        summary.append(...trafficTable(d.summary,false),
          note('区间转化率按合计数相除。'+(missing?'缺少任一日的基础数则标「缺值」，分母为零时不计算。':'')));
      }
      function show(index){
        if(!live(ctl))return;
        const byDay=index!==null;
        if(byDay&&(!Number.isInteger(index)||index<0||index>last))return;
        period.setAttribute('aria-pressed',String(!byDay));daily.setAttribute('aria-pressed',String(byDay));
        summary.hidden=byDay;proof.hidden=!byDay;dates.hidden=!byDay||!many;
        if(!byDay)return;
        selected=index;
        const r=d.days[index];
        input.value=r.day;prev.disabled=!index;next.disabled=index===last;
        const stamp=el('time','',text(r.received_at)+' '+r.received_at.slice(-6));
        stamp.dateTime=r.received_at;
        const sentinel=Object.entries(trafficRates).some(([k,[,,b]])=>r.values[k]!==null&&r.values[b]==='0');
        proof.replaceChildren(...trafficTable(r.values,true),note(sentinel?
          '分母为零时保留领星原值。多日转化率按区间合计数计算。':
          '单日转化率为领星原值，未返回的指标不补零。'),
          div('rs-traffic-clock',trafficSources[r.source]+' · 美西接收 ',stamp));
      }
      const range=many?d.start_date+' 至 '+d.end_date:d.start_date;
      const partial=d.end_date===d.published_at.slice(0,10);
      body.replaceChildren(div('rs-trail-actions',many?[period,daily]:el('strong','','单日原值'),save),
        div('rs-traffic-range',range+' · 美西'+(partial?(many?' · 含盘中':' · 盘中'):'')),dates,summary,proof);
      show(many?null:last);
    }
    async function load(){
      if(!visible())return;
      clear();
      const ctl=request=new AbortController();
      const params=new URLSearchParams({store_id:pin.store_id,release_id:pin.release_id,child_asin:child,
        start_date:pin.start_date,end_date:pin.end_date});
      body.setAttribute('aria-busy','true');body.replaceChildren(div('rs-trail-hint','正在核对本款流量…'));
      const timer=setTimeout(()=>ctl.abort(),25000);
      try{
        const reply=await fetch('/api/v2/sync/product-traffic?'+params,
          {credentials:'same-origin',cache:'no-store',redirect:'error',signal:ctl.signal});
        if(!reply.ok)throw reply.status;
        const d=await reply.json();
        if(!live(ctl))return;
        ok(!ctl.signal.aborted);
        verifyTraffic(d,pin,child);
        render(d,ctl);
      }catch(e){
        if(!live(ctl))return;
        const refresh=[401,403,409].includes(e);
        const alert=div('rs-trail-hint',refresh?'版本或访问权限已变更，请重新打开商品。':'未能核实本款流量与转化。');
        alert.setAttribute('role','alert');
        if(!refresh)alert.append(button('重新读取',()=>{if(live(ctl))load();},'rs-trail-link'));
        body.replaceChildren(alert);
      }finally{
        clearTimeout(timer);
        if(live(ctl))body.removeAttribute('aria-busy');
      }
    }
    box.ontoggle=()=>box.open?load():clear();
    box.dispose=()=>{disposed=true;clear();};
    return box;
  }
  window.PilotProductTraffic=Object.freeze({create:createTraffic});
  function attach(){
    const node=document.getElementById('headerLastSync'),trigger=node?.parentElement;
    if(!trigger||trigger.dataset.receiptTrigger||!valid(actual()))return;
    trigger.dataset.receiptTrigger='1';
    trigger.setAttribute('role','button');trigger.tabIndex=0;
    trigger.setAttribute('aria-haspopup','dialog');
    trigger.setAttribute('aria-label','查看本版商品和广告收件情况');
    trigger.title='点击查看本版最近三天的商品和广告回执、历史复核记录';
    const icon=node.nextElementSibling;
    if(icon?.textContent.trim()==='i'){icon.textContent='⌄';icon.setAttribute('aria-hidden','true');}
    function open(requestedDate=null,origin=trigger){
      const pin=actual();
      if(!valid(pin)||document.querySelector('.rs-dialog[open]'))return;
      const first=pin.operating_window?.start_date,last=pin.operating_window?.end_date;
      const within=day=>isDay(day)&&isDay(first)&&day>=first&&day<=last;
      if(requestedDate!==null&&!within(requestedDate))return;
      let business=requestedDate!==null;
      let selected=business?requestedDate:within(pin.end_date)?pin.end_date:last,run;
      const modal=el('dialog','rs-dialog');
      const title=el('h2','','商品和广告收件情况');
      modal.setAttribute('aria-label',title.textContent);
      const close=button('×',()=>modal.close(),'rs-close');
      close.setAttribute('aria-label','关闭收件情况');
      const head=div('rs-head',div('',title,sub('GOTONOVO-US · 美西时间　发布于 '+text(pin.published_at))),close);
      const nav=div('rs-tabs');
      nav.setAttribute('role','tablist');nav.setAttribute('aria-label','查看发布记录');
      const tabs=[],panels=[];
      let active,current=0;
      ['收件情况','历史复核'].forEach((name,index)=>{
        const tab=button(name,()=>select(index),'rs-tab'),panel=div('rs-content');
        tab.id='rs-tab-'+index;panel.id='rs-panel-'+index;
        tab.setAttribute('role','tab');tab.setAttribute('aria-controls',panel.id);
        panel.setAttribute('role','tabpanel');panel.setAttribute('aria-labelledby',tab.id);
        tab.onkeydown=e=>{
          if(!['ArrowRight','ArrowLeft','Home','End'].includes(e.key))return;
          e.preventDefault();
          const next=e.key==='Home'?0:e.key==='End'?1:1-index;
          tabs[next].focus();select(next);
        };
        tabs.push(tab);panels.push(panel);nav.append(tab);
      });
      const byRun=tagged('by-run',button('按执行日',()=>mode(false),'rs-mode'));
      const byBusiness=tagged('by-business',button('按业务日',()=>mode(true),'rs-mode'));
      const reviewBody=div('rs-results');
      const switcher=div('rs-picker',byRun,byBusiness);
      const modeHelp=sub();
      panels[1].append(div('rs-toggle',switcher,modeHelp),reviewBody);
      const setMode=()=>{
        byRun.setAttribute('aria-pressed',String(!business));
        byBusiness.setAttribute('aria-pressed',String(business));
        modeHelp.textContent=business?'查看一天的数据何时固化、复核和修订':'查看同一执行日的五个业务日';
      };
      setMode();
      modal.append(head,nav,...panels);
      const check=()=>{
        const ctx=actual();
        if(!valid(ctx)||ctx.release_id!==pin.release_id||ctx.published_at!==pin.published_at||
          ctx.store_id!==pin.store_id||ctx.historyPinned!==pin.historyPinned||ctx.role!==pin.role||
          ctx.operating_window?.start_date!==first||ctx.operating_window?.end_date!==last||
          ctx.start_date!==pin.start_date||ctx.end_date!==pin.end_date){
          active?.abort();
          if(modal.open)modal.close();
          return false;
        }
        return modal.open;
      };
      function mode(next){
        if(!check()||current!==1||business===next)return;
        business=next;setMode();load();
      }
      function select(index){
        if(!check())return;
        if(current!==index){
          active?.abort();
          panels[current].removeAttribute('aria-busy');
        }
        current=index;
        title.textContent=index?'商品表现自动复核':'商品和广告收件情况';
        modal.setAttribute('aria-label',title.textContent);
        tabs.forEach((tab,i)=>{
          tab.tabIndex=i===index?0:-1;
          tab.setAttribute('aria-selected',String(i===index));
          panels[i].hidden=i!==index;
        });
        modal.scrollTop=0;
        if(!panels[index].dataset.ready&&(!active||active.signal.aborted))load();
      }
      const load=async requested=>{
        if(!check())return;
        active?.abort();
        const ctl=active=new AbortController();
        const index=current,content=panels[index],body=index?reviewBody:content;
        const byDay=index===1&&business;
        const day=index?(requested??(byDay?selected:run)):undefined;
        if(index&&byDay)selected=day;
        else if(index)run=day;
        const fresh=()=>check()&&current===index&&active===ctl;
        delete content.dataset.ready;
        content.setAttribute('aria-busy','true');
        const msg=div('rs-loading',index?'正在读取本版复核记录…':'正在核对本版回执…');msg.setAttribute('role','status');
        body.replaceChildren(msg);
        const timer=setTimeout(()=>ctl.abort(),20000);
        try{
          const q=new URLSearchParams({store_id:pin.store_id,release_id:pin.release_id});
          if(index&&day)q.set(byDay?'report_date':'run_day',day);
          const reply=await fetch('/api/v2/sync/'+(index?'reviews':'receipts')+'?'+q,
            {cache:'no-store',credentials:'same-origin',redirect:'error',signal:ctl.signal});
          if(!reply.ok)throw reply.status;
          const d=await reply.json();
          if(!fresh())return;
          ok(!ctl.signal.aborted);
          if(index)verifyReviews(d,pin,day,byDay);else verify(d,pin);
          const live=node=>node.isConnected&&content.contains(node)&&!content.hidden&&
            current===index&&content.dataset.ready==='1'&&check();
          body.replaceChildren(...(byDay?renderBusiness(d,load,live):index?renderReviews(d,load,live):render(d,pin)));
          if(index&&day)body.querySelector('.rs-date').focus({preventScroll:true});
          content.dataset.ready='1';
        }catch(e){
          if(!fresh())return;
          const message=e===409?'此版本已不可用，请关闭窗口并查看最新版本。':
            e===403?'无权查看该版本。':e===401?'登录已过期，请重新登录。':
            index?'无法核实本版的复核记录，请重新读取。':'无法核实本版的回执，请重新读取。';
          const notice=div('rs-loading',message,![401,403,409].includes(e)&&button('重新读取',()=>load(day)));
          notice.setAttribute('role','alert');body.replaceChildren(notice);
        }finally{
          clearTimeout(timer);
          if(ctl===active){content.removeAttribute('aria-busy');active=null;}
        }
      };
      const changed=()=>check();
      window.addEventListener('pilot-v6-context',changed);
      modal.onclose=()=>{
        window.removeEventListener('pilot-v6-context',changed);active?.abort();modal.remove();
        if(origin.isConnected)origin.focus({preventScroll:true});
      };
      modal.onclick=e=>{if(e.target===modal)modal.close();};
      document.body.append(modal);
      modal.showModal();select(business?1:0);
    }
    window.PilotReviewCalendar=Object.freeze({
      open:(day,release,from)=>{
        if(from?.isConnected&&isDay(day)&&actual()?.release_id===release)open(day,from);
      }
    });
    trigger.addEventListener('click',()=>open());
    trigger.addEventListener('keydown',e=>{
      if(e.key==='Enter'||e.key===' '){e.preventDefault();open();}
    });
  }
  window.addEventListener('pilot-v6-context',attach);
})();
