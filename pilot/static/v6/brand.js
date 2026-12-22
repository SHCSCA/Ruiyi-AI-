/* Pinned product allocation, related campaign performance, and all-store checks
   have different scopes. Keep their records, labels and totals separate. */
(() => {
  'use strict';
  const fields=['shared_ads_sb_cost','shared_ads_sbv_cost','shared_ads_sb_sales','shared_ads_sbv_sales'];
  const moneyKeys=['cost','sales'];
  const kinds={SB:'SB',SBV:'SBV',MIXED:'混合格式',UNKNOWN:'类型待核'};
  const creativeName=s=>({VIDEO:'视频',PRODUCT_COLLECTION:'商品集',MANUAL_COLLECTION:'手动商品集'}[s.toUpperCase()]||s);
  const daily={ready:'有关联',missing:'缺活动日报',empty:'空报表',no_record:'无匹配创意',intraday:'盘中',pending:'待指标'};
  const pendingDays=x=>Object.hasOwn(x,'pending_days')?x.pending_days:0;
  const pendingRows=x=>Object.hasOwn(x,'pending_rows')?x.pending_rows:0;
  const partialDays=x=>Object.hasOwn(x,'partial_days')?x.partial_days:0;
  const partial=x=>Object.hasOwn(x,'partial_report')?x.partial_report:false;
  const exposureRows=x=>Object.hasOwn(x,'exposure_only_rows')?x.exposure_only_rows:0;
  const exposureDays=x=>Object.hasOwn(x,'exposure_only_days')?x.exposure_only_days:0;
  const incomplete=x=>x.status==='pending'||exposureRows(x)>0;
  const require=ok=>{if(!ok)throw Error('brand evidence mismatch');};
  const same=(a,b,keys)=>keys.every(k=>(a[k]??null)===(b[k]??null));
  const scalar=v=>typeof v==='string'&&/^-?\d{1,200}(?:\.\d{1,100})?$/.test(v);
  const vector=v=>v&&fields.every(k=>v[k]===null||scalar(v[k]));
  const numeric=n=>typeof n==='number'&&Number.isSafeInteger(n)&&n>=0;
  // Validate before formatting so a one-cent discrepancy cannot disappear in a sum.
  function agrees(total,components){
    if(!components.length||components.some(x=>x===null))return total===null;
    if(total===null)return false;
    const parts=[total,...components].map(x=>String(x).split('.'));
    const scale=Math.max(...parts.map(([,f])=>f?.length||0));
    const [target,...terms]=parts.map(([i,f=''])=>BigInt(i+f.padEnd(scale,'0')));
    return target===terms.reduce((a,b)=>a+b,0n);
  }
  function compare(c){
    require(c?.scope==='store'&&vector(c.product)&&(c.campaign===null||vector(c.campaign))&&
      Array.isArray(c.blocked_fields)&&c.blocked_fields.every(k=>fields.includes(k)&&c.difference?.[k]==null)&&
      (c.difference===null||vector(c.difference))&&(c.unsplit_campaigns===null||numeric(c.unsplit_campaigns))&&
      [c.unsplit_cost,c.unsplit_sales].every(x=>x===null||scalar(x)));
    if(c.difference)for(const k of fields)if(c.difference[k]!==null){
      require(c.product[k]!==null&&c.campaign?.[k]!=null&&agrees(c.product[k],[c.difference[k],c.campaign[k]]));
    }
  }
  const heldFields=['impressions','clicks','spends','sales','orders','ad_units'];
  const currencyField=k=>k==='spends'||k==='sales';
  function checkReview(r,f){
    const h=r.held_review;
    require(r.status==='missing'&&h&&h.day===r.day&&f.time(h.checked_at)&&
      h.checked_at.slice(0,10)>r.day&&scalar(h.product_spend)&&
      [h.campaign_count,h.group_count,h.matched,h.different_count].every(numeric)&&
      Array.isArray(h.items)&&h.different_count>0&&h.items.length===h.different_count&&
      h.matched+h.different_count===h.campaign_count&&h.group_count>=h.campaign_count);
    // A later independent review may post-date publication. Validate the
    // actual Pacific offset (including DST), not the browser's local date.
    const clock=new Intl.DateTimeFormat('en-CA',{timeZone:'America/Los_Angeles',year:'numeric',
      month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
    const t=Object.fromEntries(clock.formatToParts(new Date(h.checked_at)).map(p=>[p.type,p.value]));
    require(h.checked_at.slice(0,19)===t.year+'-'+t.month+'-'+t.day+'T'+t.hour+':'+t.minute+':'+t.second);
    const store=r.store_comparison;
    require(store.campaign===null&&store.difference===null&&
      agrees(h.product_spend,[store.product.shared_ads_sb_cost,store.product.shared_ads_sbv_cost]));
    function validateMetrics(metrics,detail){
      let different=false;
      for(const k of heldFields){
        const pair=metrics?.[k];
        require(pair&&Object.hasOwn(pair,'campaign')&&Object.hasOwn(pair,'group'));
        const {campaign,group}=pair;
        if(k==='ad_units'&&(campaign===null||group===null)){
          require([campaign,group].every(v=>v===null||numeric(v)));
          continue;
        }
        if(currencyField(k)){
          require(scalar(campaign)&&scalar(group));
          different||=!agrees(campaign,[group]);
        }else{
          require(numeric(campaign)&&numeric(group));
          different||=campaign!==group;
        }
      }
      if(detail)require(different);
    }
    validateMetrics(h.metrics,false);
    const ids=new Set();
    let groups=0;
    for(const x of h.items){
      require(x&&f.id(x.campaign_id)&&!ids.has(x.campaign_id)&&typeof x.campaign_name==='string'&&
        x.campaign_name.trim()&&typeof x.linked==='boolean'&&Array.isArray(x.group_ids)&&
        x.group_ids.length>0&&x.group_ids.every(f.id)&&new Set(x.group_ids).size===x.group_ids.length);
      ids.add(x.campaign_id);
      groups+=x.group_ids.length;
      validateMetrics(x.metrics,true);
    }
    require(groups+h.matched<=h.group_count&&(h.matched>0||groups===h.group_count));
  }
  function verify(d,options,q,previous,selected){
    const {pin,selected:scope,values,figures:f,conversion}=options;
    const dates=1+(Date.parse(pin.end_date)-Date.parse(pin.start_date))/86400000;
    const pageKeys=['observed_at','after_release','published_at','expected_days','covered_days',
      'closed_days','intraday_days','matched_days','allocation_days','status','total','evidence_id'];
    require(d&&f&&same(d,pin,['store_id','release_id','stage','start_date','end_date'])&&
      same(d,scope,['child_asin','parent_asin','category','unassigned'])&&
      (scope.parent_asin||scope.child_asin)&&d.timezone==='America/Los_Angeles'&&d.currency==='USD'&&
      d.source==='lingxing-mcp'&&d.attribution==='provider_default'&&d.ad_type==='SB'&&d.independent_snapshot===true&&
      d.window==null&&f.hash(d.evidence_id)&&f.time(d.published_at)&&
      dates>=1&&dates<=365&&dates===d.expected_days&&d.days?.length===dates&&
      numeric(d.total)&&d.page===q.page&&d.page_size===q.page_size&&d.has_more===(d.page*d.page_size<d.total)&&
      (d.detail_id??null)===(q.detail_id??null)&&(!q.evidence_id||d.evidence_id===q.evidence_id)&&
      Array.isArray(d.items)&&d.items.length===(selected?1:Math.max(0,Math.min(d.page_size,d.total-(d.page-1)*d.page_size))));
    if(previous)require(same(d,previous,pageKeys)&&pendingDays(d)===pendingDays(previous)&&
      partialDays(d)===partialDays(previous)&&['days','allocation','store_comparison'].every(
      key=>JSON.stringify(d[key])===JSON.stringify(previous[key])));
    const inventory=new Map(),alloc=[];
    let covered=0,live=0,matched=0,latest=0,after=false,rows=0;
    let waiting=0,linkedPending=0,pendingCount=0;
    let mixed=0,withExposure=0,exposureCount=0,withMeasures=0;
    let conversionDays=0,conversionCount=0;
    for(const r of d.days){
      require(r&&f.iso(r.day)&&r.day>=d.start_date&&r.day<=d.end_date&&!inventory.has(r.day)&&
        Object.hasOwn(daily,r.status)&&f.time(r.product_received_at)&&Date.parse(r.product_received_at)<=Date.parse(d.published_at)&&
        numeric(r.product_count)&&
        (r.product_count?vector(r.allocation):r.allocation===null));
      if(r.product_count){
        require(!scope.child_asin||r.product_count===1);
        alloc.push(r.allocation);
      }
      // A store receipt can be partial even when every matching campaign
      // has its numbers. Only the scoped exposure-only rows are excluded.
      const exposed=exposureRows(r),missing=conversion.rows(r);
      require(typeof partial(r)==='boolean'&&numeric(exposed)&&numeric(missing)&&exposed+missing<=(r.source_rows??0)&&
        (partial(r)?r.status==='intraday'&&r.store_comparison?.campaign===null&&r.store_comparison?.difference===null:
          !exposed&&!missing));
      if(missing)conversionDays++;
      conversionCount+=missing;
      if(partial(r))mixed++;
      if(exposed)withExposure++;
      exposureCount+=exposed;
      if(r.status!=='pending'&&r.source_rows>exposed)withMeasures++;
      if(r.status==='missing')require(r.received_at===null&&r.source_rows===null&&r.after_release===null);
      else{
        require(f.time(r.received_at)&&numeric(r.source_rows)&&typeof r.after_release==='boolean');
        const delta=Date.parse(r.received_at)-Date.parse(d.published_at);
        require(delta===0||r.after_release===(delta>0));
        if(r.status==='pending'){
          require(r.received_at.slice(0,10)>=r.day&&r.store_comparison?.campaign===null&&
            r.store_comparison?.difference===null);
          waiting++;
          if(r.source_rows)linkedPending++;
          pendingCount+=r.source_rows;
        }else if(r.status==='intraday'){
          require(r.received_at.slice(0,10)===r.day);
          live++;
        }else require(r.received_at.slice(0,10)>r.day&&(r.status==='ready')===(r.source_rows>0));
        if(r.source_rows)matched++;
        rows+=r.source_rows;
        latest=Math.max(latest,Date.parse(r.received_at));
        after||=r.after_release;
        covered++;
      }
      compare(r.store_comparison);
      if(Object.hasOwn(r,'held_review'))checkReview(r,f);
      inventory.set(r.day,r);
    }
    require(covered===d.covered_days&&live===d.intraday_days&&waiting===pendingDays(d)&&mixed===partialDays(d)&&
      covered-live-waiting===d.closed_days&&matched===d.matched_days&&
      (covered?f.time(d.observed_at)&&Date.parse(d.observed_at)===latest&&after===d.after_release:
        d.observed_at===null&&d.after_release===null)&&['ready','empty','partial','unavailable'].includes(d.status)&&
      d.allocation_days===alloc.length&&(alloc.length?vector(d.allocation):d.allocation===null)&&
      d.status===(!covered?'unavailable':covered-live-waiting<dates?'partial':matched?'ready':'empty')&&
      !!d.total===!!matched);
    require(d.allocation||fields.every(k=>values[k]==null));
    if(d.allocation)for(const k of fields){
      require(agrees(d.allocation[k],alloc.map(a=>a[k])));
      if(values[k]!=null)require(agrees(d.allocation[k],[values[k]]));
    }
    if(d.store_comparison!=null){
      require(d.closed_days===dates);
      compare(d.store_comparison);
    }
    const campaign=x=>Object.hasOwn(kinds,x.kind)&&numeric(x.product_count)&&numeric(x.matched_product_count)&&
      x.matched_product_count>0&&x.matched_product_count<=x.product_count&&
      (!scope.child_asin||x.matched_product_count===1)&&x.shared===(x.product_count>1)&&
      (x.state===null||typeof x.state==='string')&&(x.template_count===null||numeric(x.template_count))&&
      Array.isArray(x.creative_types)&&x.creative_types.every(t=>typeof t==='string');
    const measured=(x,priced)=>conversion.valid(x.metrics,priced,conversion.rows(x))&&(priced>0?f.measured(x.metrics)&&
      x.metrics.basis===(priced===1?'source':'ratio_of_sums'):x.metrics===null);
    const ids=new Set(),campaigns=new Set();
    for(const x of d.items){
      const held=pendingDays(x),exposure=exposureDays(x),priced=x.observed_days-held;
      const missing=conversion.rows(x);
      require(f.hash(x.id)&&f.id(x.campaign_id)&&!ids.has(x.id)&&!campaigns.has(x.campaign_id)&&
        (x.campaign_name===null||typeof x.campaign_name==='string')&&x.scope==='campaign'&&
        numeric(x.observed_days)&&x.observed_days>0&&x.observed_days<=matched&&x.source_rows===x.observed_days&&
        numeric(held)&&held===pendingRows(x)&&numeric(exposure)&&exposure<=withExposure&&exposure<=held&&
        missing===conversion.days(x)&&missing<=conversionDays&&
        priced-missing<=rows-pendingCount-exposureCount-conversionCount&&
        held-exposure<=linkedPending&&numeric(priced)&&priced<=withMeasures&&measured(x,priced)&&
        x.first_observed<=x.last_observed&&inventory.get(x.first_observed)?.source_rows>0&&
        inventory.get(x.last_observed)?.source_rows>0&&campaign(x));
      ids.add(x.id);campaigns.add(x.campaign_id);
      if(!selected)continue;
      require(same(x,selected,['id','campaign_id','campaign_name','kind','product_count','matched_product_count','state',
        'first_observed','last_observed','observed_days','template_count','source_rows'])&&
        held===pendingDays(selected)&&pendingRows(x)===pendingRows(selected)&&exposure===exposureDays(selected)&&
        missing===conversion.rows(selected)&&missing===conversion.days(selected)&&
        (x.metrics?same(x.metrics,selected.metrics,[...f.fields,'basis']):selected.metrics===null)&&
        x.creative_types.join('|')===selected.creative_types.join('|')&&
        Array.isArray(x.days)&&x.days.length===dates);
      const found=[],seen=new Set();
      for(const item of x.days){
        const r=inventory.get(item.day);
        require(r&&!seen.has(item.day)&&same(r,item,['received_at','after_release'])&&
          partial(item)===partial(r)&&numeric(exposureRows(item))&&exposureRows(item)<=exposureRows(r)&&
          numeric(conversion.rows(item))&&conversion.rows(item)<=conversion.rows(r)&&
          exposureRows(item)+conversion.rows(item)<=(item.source_rows??0)&&
          item.source_rows-exposureRows(item)-conversion.rows(item)<=r.source_rows-exposureRows(r)-conversion.rows(r)&&
          (r.status==='missing'?item.source_rows===null:item.source_rows===0||item.source_rows===1)&&
          item.status===(r.status==='ready'&&!item.source_rows?'no_record':r.status));
        seen.add(item.day);
        if(item.source_rows){
          require(r.source_rows>0&&campaign(item)&&measured(item,incomplete(item)?0:1)&&
            (incomplete(item)||r.source_rows>exposureRows(r)));
          found.push(item);
        }else require(item.metrics===null&&item.product_count===null&&item.matched_product_count===null&&item.shared===null);
      }
      const ordered=found.map(v=>v.day).sort();
      const known=found.filter(v=>!incomplete(v));
      require(found.filter(v=>exposureRows(v)>0).length===exposure);
      require(known.filter(v=>conversion.rows(v)>0).length===missing);
      require(found.length===x.observed_days&&known.length===priced&&ordered[0]===x.first_observed&&ordered.at(-1)===x.last_observed&&
        (!priced||[...moneyKeys,'impressions','clicks','orders','units'].every(k=>agrees(x.metrics[k],known.map(r=>r.metrics[k])))));
    }
    const listed=d.items.reduce((n,x)=>n+conversion.rows(x),0);
    require(listed<=conversionCount);
    if(!selected&&d.page===1&&!d.has_more)require(listed===conversionCount&&d.items.reduce((n,x)=>n+x.source_rows,0)===rows&&
      d.items.reduce((n,x)=>n+exposureDays(x),0)===exposureCount&&
      d.items.reduce((n,x)=>n+pendingRows(x),0)===pendingCount+exposureCount);
  }
  function mount(panel,options){
    const {ui,figures:f,pin,selected,conversion}=options;
    const {el,div,row,sub,strong,space,action,link,chip,selector,table,pager,note,stateName,time,num}=ui;
    const mark=(name,node)=>{node.setAttribute('data-brand',name);return node;};
    const metricTitle=['SB 花费','SBV 花费','SB 销售额','SBV 销售额'];
    const exposureText='曝光 0 · 其余待返回';
    const dayLabel=r=>exposureRows(r)?exposureText:conversion.rows(r)?'盘中 · 转化待返回':
      r.status==='pending'?(r.source_rows?'有关联 · 待指标':'无匹配创意 · 待指标'):
      r.status==='intraday'?(r.source_rows?'盘中 · 有关联':'盘中 · 无匹配'):daily[r.status];
    function pendingLabel(x){
      const waiting=conversion.days(x)?chip((x.observed_days>1?num(conversion.days(x))+' 天':'')+'转化待返回','vp-warn'):null;
      if(!pendingDays(x))return waiting;
      if(exposureDays(x))return div('',chip((x.observed_days>1?exposureDays(x)+' 天':'')+exposureText,'vp-warn'),
        waiting,x.metrics&&sub('已返回小计 · ',num(x.observed_days-pendingDays(x)),' 天'));
      return div('',chip(x.metrics?'已返回小计 · '+pendingDays(x)+' 天待指标':'指标待返回','vp-warn'),waiting);
    }
    const money=(v,precise=false)=>{
      if(v==null)return '—';
      const formatted=f.show({cost:v},'cost');
      const exact=precise&&/\.\d{2}\d*[1-9]/.test(v)||/^-?0\.0+[1-9]/.test(v)&&formatted.endsWith('$0.00');
      const node=el('span','br-money',exact?(v.startsWith('-')?'−$'+v.slice(1):'$'+v):formatted);
      node.title='原值 '+v+' USD';
      return node;
    };
    const productName=selected.child_asin?'本子体':'本父体';
    const sorted=entries=>[...entries].sort((a,b)=>b.day.localeCompare(a.day));
    const stats=x=>x.metrics?
      [strong(money(x.metrics.cost)),money(x.metrics.sales),num(x.metrics.orders)+' / '+num(x.metrics.units)]:['—','—','—'];
    const sharing=x=>x.product_count==null?'—':div('',
      chip(x.shared?'共享 '+num(x.product_count)+' 款':'1 款',x.shared?'vp-warn':'vp-green'),
      x.shared&&sub('本范围命中 ',num(x.matched_product_count),' 款'));
    const creatives=x=>div('',x.template_count==null?'模板数未提供':num(x.template_count)+' 个模板',
      sub(x.creative_types.map(creativeName).join('、')||'创意类型未提供'));
    const coverage=r=>row(chip('活动日报 '+r.covered_days+' / '+r.expected_days+' 天',
      r.closed_days<r.expected_days?'vp-warn':'vp-green'),
      pendingDays(r)>0&&chip('待指标 '+pendingDays(r)+' 天','vp-warn'),
      partialDays(r)>0?chip('盘中 · 部分指标待返回','vp-warn'):
        r.intraday_days>0&&chip('含盘中 '+num(r.intraday_days)+' 天','vp-warn'),
      r.after_release&&chip('含版本发布后采集','vp-warn'),space(),
      sub(r.observed_at?'美西接收至 '+time(r.observed_at):'尚未取得活动日报'));
    function dailyTable(host,entries,headers,cells,choices=[]){
      const rows=sorted(entries),body=div('br-day-body'),size=14;
      const filter=choices.length&&selector('逐日范围',[['all','全部日期'],...choices.map(([k,label])=>[k,label])],
        'all',()=>show(1));
      function show(page) {
        const predicate=choices.find(([k])=>k===filter?.value)?.[2];
        const visible=predicate?rows.filter(predicate):rows;
        body.replaceChildren(table(headers,visible.slice((page-1)*size,page*size).map(cells),'筛选范围内没有匹配日期。'),
          ...(visible.length>size?[pager({page,total:visible.length,page_size:size},show)]:[]));
      }
      if(filter)host.append(row(space(),filter));
      host.append(body);show(1);
    }
    function disclosure(name,label,help,render){
      const content=div('br-reveal');
      const toggle=mark(name,el('details','br-expand',
        el('summary','',strong(label),sub(help)),content));
      let built=false;
      toggle.ontoggle=()=>{if(toggle.open&&!built&&options.current()){render(content);built=true;}};
      return toggle;
    }
    function heldReview(r){
      const h=r.held_review;
      const columns=['口径','曝光','点击','花费','销售额','订单','件数'];
      const values=(metrics,side)=>heldFields.map(k=>{
        const value=metrics[k][side];
        return currencyField(k)?money(value,true):num(value);
      });
      return disclosure('held-review','全店品牌差异待核 · '+r.day,
        num(h.different_count)+' 个活动有差异 · 未计入正式日报',container=>{
          const linked=h.items.filter(x=>x.linked).length;
          const head=div('vp-pad',row(chip('全店 · SB + SBV','vp-warn'),strong('产品表现品牌分摊花费 '),
            money(h.product_spend,true),space(),sub('复核接收时间（美西） ',h.checked_at.replace('T',' '))),
            sub('全店 ',num(h.campaign_count),' 个活动、',num(h.group_count),' 个广告组。',num(h.matched),
                ' 个活动的可比指标一致，',num(h.different_count),' 个有差异，其中 ',num(linked),' 个与所选商品有创意关联。'),
            sub('以下是全店活动和广告组两份报表的原值，金额单位 USD。仅供复核，未计入正式日报，也不分摊给所选商品。'));
          const totals=table(columns,[['活动报表',...values(h.metrics,'campaign')],
            ['广告组报表',...values(h.metrics,'group')]]);
          const detail=h.items.map(x=>{
            const groups=values(x.metrics,'group');
            return [div('br-name',strong(x.campaign_name),sub('活动 ID ',x.campaign_id),
                sub('该活动涉及的广告组 ID ',x.group_ids.join('、')),
                chip(x.linked?'创意关联所选商品':'未见与所选商品的创意关联')),
              div('',strong('活动'),sub('广告组合计')),
              ...values(x.metrics,'campaign').map((v,i)=>div('',strong(v),sub(groups[i])))];
          });
          container.append(head,totals,div('vp-pad',strong('差异活动明细'),sub('每项上行为活动，下行为该活动下的广告组合计。未返回的件数显示为 —。')),
            table(['活动及广告组',...columns],detail));
        });
    }
    function product(d) {
      const a=d.allocation;
      const totals=['SB','SBV'].map((name,i)=>div('br-amount-card',
        row(strong(name+' 分摊花费'),space(),strong(money(a?.[fields[i]]))),
        row(sub(name+' 分摊销售额'),space(),money(a?.[fields[i+2]]))));
      const complete=d.allocation_days===d.expected_days;
      const heading=row(strong(productName+'品牌分摊'),chip('领星产品表现','vp-green'),space(),
        chip('有记录 '+d.allocation_days+' / '+d.expected_days+' 天',complete?'vp-green':'vp-warn'));
      const days=disclosure('allocation-days','逐日分摊','按美西业务日查看来源',container=>{
        dailyTable(container,d.days,['美西日期','子体数',...metricTitle,'产品回包时间'],r=>[
          div('',strong(r.day),!r.allocation&&sub('无商品记录')),num(r.product_count),
          ...fields.map(k=>money(r.allocation?.[k])),time(r.product_received_at)]);
      });
      return mark('product',div('vp-card br-product',div('vp-pad',heading,div('br-amounts',totals),
        sub(complete?'同一商品、日期和版本的领星分摊原值。':
          '仅合计有商品记录的日期。无商品记录或金额未返回时保留空值。',
          '活动级金额只供核对，不再次摊给商品。')),days));
    }

    function storeCheck(d) {
      function column(c,k) {
        const blocked=c.blocked_fields.includes(k);
        const gap=blocked?null:c.difference?.[k];
        const delta=gap!=null&&!/^-?0(?:\.0+)?$/.test(gap);
        const report=money(c.campaign?.[k],true);
        return div('br-triplet',money(c.product[k],true),blocked?
          div('',report,sub(c.campaign?.[k]==null?'未拆分，缺少可比金额':'已分类小计，另有未拆分活动')):report,
          div(delta?'br-difference':'',money(gap,true)));
      }
      function comparison(r) {
        const c=r.store_comparison;
        const noReport=!c.campaign;
        const label=partial(r)?'部分指标待返回':r.status==='pending'?'活动指标待返回':noReport?(r.status==='empty'?'活动报表为空':'缺活动对照'):
          r.status==='intraday'?'盘中':c.unsplit_campaigns?'含未拆分活动':'已取日报';
        const timestamps=el('details','br-unsplit',el('summary','','接收时间'),
          sub('商品 ',time(r.product_received_at)),sub('活动 ',r.received_at?time(r.received_at):'未取得'));
        return [div('',strong(r.day),sub(label),timestamps,c.unsplit_campaigns>0&&el('details','br-unsplit',
          el('summary','','未拆分 ',num(c.unsplit_campaigns),' 个'),sub('花费 ',money(c.unsplit_cost),' · 销售 ',money(c.unsplit_sales)))),
          div('br-triplet',sub('全店分摊'),sub(c.blocked_fields.length?'活动金额':'活动合计'),strong('差额')),
          ...fields.map(k=>column(c,k))];
      }
      return disclosure('store','全店逐日核对','全店所有商品与品牌活动，不限当前 ASIN 或品类',container=>{
        container.append(div('vp-pad',row(chip('全店范围','vp-warn'),strong('全店分摊 − 同日已分类活动合计')),
          sub('SB 和 SBV 分别比较。创意类型未拆分且金额非零或未知时，受影响的差额保留为空。缺失不按零计算。'),
          sub('产品表现与活动日报独立采集。快照时间不同，差异不代表所选商品分摊错误。')));
        dailyTable(container,d.days,['美西日期','全店口径',...metricTitle],comparison,[
          ['gap','仅有可比差额',r=>fields.some(k=>{
            const v=r.store_comparison.difference?.[k];return v!=null&&!/^-?0(?:\.0+)?$/.test(v);
          })],
          ['missing','缺少可比金额',r=>fields.some(k=>r.store_comparison.difference?.[k]==null)]
        ]);
      });
    }
    function timing(x){
      const id=x.campaign_id,seq=ticket;
      const body=div('vp-pad');
      const read=mark('read-timing',action('查看分时模板',async()=>{
        if(!active(seq)||read.disabled)return;
        read.disabled=true;
        body.replaceChildren(sub('正在核实该活动的分时快照…'));
        try{
          const r=await options.timing(id);
          if(!active(seq))return;
          require(r&&same(r,pin,['store_id','release_id','stage'])&&r.campaign_id===id&&r.ad_type==='SB'&&
            r.timezone==='America/Los_Angeles'&&r.source==='lingxing-mcp'&&r.basis==='independent_snapshot'&&
            r.historical_metrics===false&&Array.isArray(r.items));
          if(['no_record','unavailable','empty'].includes(r.status)){
            body.replaceChildren(sub('当前快照未取得该活动的模板，不能推断历史期间未启用策略。'));
            return;
          }
          require(['ready','partial'].includes(r.status)&&r.campaign_count===1&&r.template_count===r.items.length&&
                  Number.isFinite(Date.parse(r.observed_at)));
          const rows=r.items.map(t=>{
            require(t.campaign_count===1&&Array.isArray(t.ad_types)&&t.ad_types.length===1&&t.ad_types[0]==='SB'&&
                (t.base_value==null||scalar(t.base_value))&&
                [t.name,t.timezone,t.start_date,t.end_date].every(v=>v==null||typeof v==='string'));
            return [strong(t.name||'名称未提供'),t.timezone||'—',
              div('',t.start_date||'—',sub(t.end_date||'—')),money(t.base_value,true)];
          });
          body.replaceChildren(row(strong('分时模板快照'),space(),sub('美西接收 ',time(r.observed_at))),
            rows.length?table(['模板','时区','生效起止（源值）','基准预算'],rows):sub('模板明细未返回'),
            sub('快照独立于当前选期。基准预算不代表分时实际预算。完整时段、调幅、上下限和失效回调尚未取得。'));
        }catch{
          if(active(seq))body.replaceChildren(sub('本次未能核实该活动模板，请重新读取。'));
        }finally{read.disabled=false;}
      },'vp-soft'));
      return div('br-timing',row(read,sub('按活动读取最近一次已核实的工具快照')),body);
    }
    function detailCard(d,x){
      const dates=div('br-dates');
      const head=div('vp-pad',row(strong(x.campaign_name||'活动 '+x.campaign_id),
        chip(kinds[x.kind]),chip('整场表现','vp-warn'),pendingLabel(x)),
        sub('活动 ID ',x.campaign_id,'　·　',x.observed_days,' 天创意命中　·　共享范围按命中日去重'),
        row(sharing(x),creatives(x),space(),sub('最后命中日 ',x.last_observed,'　',stateName(x.state))),
        note('仅展示创意关联日的整场指标。模板数与状态来自查询时快照，不代表当天执行记录。'));
      dailyTable(dates,x.days,['美西日期','广告类型 / 状态','涉及商品','整场花费','整场销售额','订单 / 件数','模板与创意'],
        r=>[div('',strong(r.day),sub(dayLabel(r)),r.after_release&&sub('发布后采集'),
          r.received_at&&el('details','br-unsplit',el('summary','','接收时间'),sub(time(r.received_at)))),
          r.source_rows?div('',chip(kinds[r.kind]),sub(stateName(r.state))):'—',
          sharing(r),...stats(r),r.source_rows?creatives(r):'—'],[
          ['observed','创意命中日',r=>r.source_rows>0],
          ['pending','待指标',incomplete],
          ...(conversion.days(x)?[['conversion','转化待返回',r=>conversion.rows(r)>0]]:[]),
          ['absent','有日报未命中',r=>r.source_rows===0],
          ['missing','未取得日报',r=>r.status==='missing']
        ]);
      return mark('campaign-days',div('vp-card br-detail',head,dates,timing(x)));
    }
    let ticket=0;
    const active=n=>options.current()&&n===ticket&&panel.isConnected;
    const root=mark('root',div('br-body'));
    const body=div('br-list-container');
    const undo=mark('back',link('← 返回品牌分摊',()=>restore()));
    const update=mark('reload',action('重新读取',()=>start(),'vp-soft'));
    const view=div('br-detail-view');
    const detailBar=row(undo,space(),sub('美西时间 · USD'));
    view.hidden=true;
    root.append(body,view);
    panel.replaceChildren(root);
    let lastScroll=0,origin=null;
    function restore(){
      ticket++;view.replaceChildren();view.hidden=true;body.hidden=false;
      panel.removeAttribute('aria-busy');
      panel.scrollTop=lastScroll;
      if(origin?.isConnected)origin.focus({preventScroll:true});
    }
    function pending(host,msg){
      const block=div('vp-progress',msg);
      block.setAttribute('role','status');
      host.replaceChildren(block);panel.setAttribute('aria-busy','true');
    }
    function failed(host){
      const error=div('vp-empty','当前商品、日期或分摊回执未能核实，请重新读取。',
        mark('retry',action('重读本商品',start,'vp-soft')));
      error.setAttribute('role','alert');
      host.replaceChildren(error);
    }
    function list(d){
      const head=div('vp-pad',row(strong('创意关联的品牌活动'),chip('整场金额','vp-warn'),space(),
          sub(d.total>0?num(d.total)+' 个关联活动':'本期暂无可核实关联'),update),
        coverage(d),sub(d.days.some(r=>conversion.rows(r)>0)?'转化待返回时保留已知花费，销售额、订单和件数暂不合计。':
          d.days.some(r=>exposureRows(r)>0)?'部分活动只返回了 0 次曝光，其他指标暂缺。':pendingDays(d)?'已收到活动和创意清单，金额暂缺。':'',
          '按领星默认归因汇总关联日期的整场表现。单品花费请看上方分摊。'));
      const msg=!d.covered_days?'本期未取得品牌活动日报，产品表现中的分摊仍可查。':
        '已取得的创意中没有可核对的商品关联，不能推断该商品没有品牌分摊。';
      const entries=d.items.map(item=>{
        const open=()=>detail(d,item);
        return [div('br-name',link(item.campaign_name||'活动 '+item.campaign_id,open),sub('ID ',item.campaign_id),pendingLabel(item)),
          div('',chip(kinds[item.kind]),sub(num(item.observed_days),' 天命中')),
          sharing(item),...stats(item),mark('campaign',action('逐日表现',open,'vp-soft'))];
      });
      return mark('campaigns',div('vp-card br-list',head,
        table(['品牌活动','类型','涉及商品','整场花费','整场销售额','订单 / 件数','操作'],entries,msg),
        d.total>20&&pager(d,page=>load(page,d))));
    }
    async function detail(d,item){
      const n=++ticket;
      origin=document.activeElement;lastScroll=panel.scrollTop;
      body.hidden=true;view.hidden=false;
      const part=div('');view.replaceChildren(detailBar,part);panel.scrollTop=0;
      const q={page:d.page,page_size:20,evidence_id:d.evidence_id,detail_id:item.id};
      pending(part,'正在核对活动逐日回执…');
      try{
        const response=await options.request(q);
        if(!active(n))return;
        verify(response,options,q,d,item);
        part.replaceChildren(detailCard(response,response.items[0]));
      }catch{if(active(n))failed(part);}
      finally{if(active(n))panel.removeAttribute('aria-busy');}
    }
    async function load(page,prior){
      const n=++ticket;
      const q={page,page_size:20};
      if(prior)q.evidence_id=prior.evidence_id;
      const target=prior?body.querySelector('[data-brand=campaigns]'):body;
      pending(target,'正在核对商品分摊与品牌活动…');
      try{
        const data=await options.request(q);
        if(!active(n))return;
        verify(data,options,q,prior);
        if(prior)target.replaceWith(list(data));
        else body.replaceChildren(product(data),...sorted(data.days).filter(r=>r.held_review).map(heldReview),
          list(data),storeCheck(data));
      }catch{if(active(n))failed(target);}
      finally{if(active(n))panel.removeAttribute('aria-busy');}
    }
    function start(){
      if(!options.current())return;
      body.hidden=false;view.hidden=true;view.replaceChildren();panel.scrollTop=0;
      return load(1);
    }
    return start();
  }
  window.PilotBrandAllocation=Object.freeze({mount});
})();
