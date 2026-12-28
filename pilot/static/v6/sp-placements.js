/* Campaign-only SP position evidence, shared by the daily and group views. */
(() => {
  'use strict';
  const whole=new Intl.NumberFormat('en-US');
  const placementLabels={
    'TOP OF SEARCH ON-AMAZON':'搜索结果顶部','DETAIL PAGE ON-AMAZON':'商品详情页',
    'OTHER ON-AMAZON':'其余搜索位置','OFF AMAZON':'站外','OFF-AMAZON':'站外'
  };
  const placementStates={ready:'有明细',intraday:'盘中',empty:'广告位日报为空表',
    no_record:'日报无本活动记录',missing:'缺广告位日报回执',unavailable:'广告位日报待核实'};
  const placeKeys=['impressions','clicks','cost','orders','units','sales'];
  const placeFields=['曝光','点击','花费','订单','件数','广告销售额'];
  // Publication amounts are decimal strings. Keep both subtotals and
  // differences exact and verify each displayed rate at half-up precision.
  const placeUnits=v=>{
    const [whole,frac='']=String(v).split('.');
    return BigInt(whole+frac.padEnd(30,'0'));
  };
  const placeDelta=(n,currency)=>{
    const abs=n<0n?-n:n;
    const text=abs.toString().padStart(31,'0');
    const fraction=text.slice(-30).replace(/0+$/,'').padEnd(2,'0');
    return (n<0n?'−':n>0n?'+':'')+(currency?'$':'')+whole.format(abs/10n**30n)+(currency?'.'+fraction:'');
  };
  function verifyPlacementDays(data,days,first,last){
    const check=v=>{if(!v)throw Error('invalid_placement_receipt');};
    const f=window.PilotTermReport.figures;
    check(data.ad_type==='SP'&&data.currency==='USD'&&data.timezone==='America/Los_Angeles'&&
      [1,7,14,30].includes(data.window)&&f.id(data.campaign_id)&&f.hash(data.evidence_id)&&
      f.pacificStamp(data.published_at)&&f.iso(first)&&f.iso(last)&&first<=last&&last<=data.published_at.slice(0,10)&&
      Array.isArray(days)&&days.length===1+(Date.parse(last)-Date.parse(first))/86400000&&days.length<=365);
    function metrics(item){
      const v=item.values;
      for(const k of placeKeys)check(v[k]===null||(['cost','sales'].includes(k)?
        typeof v[k]==='string'&&/^\d{1,36}(?:\.\d{1,24})?$/.test(v[k]):Number.isSafeInteger(v[k])&&v[k]>=0));
      for(const [key,top,base,scale] of [['cpc','cost','clicks',1n],['acos','cost','sales',100n],['roas','sales','cost',1n]]){
        const rate=item.display[key];
        if(v[top]==null||v[base]==null||!placeUnits(v[base]))check(rate===null);
        else{
          const den=placeUnits(v[base]),n=(placeUnits(v[top])*scale*200n+den)/(den*2n);
          check(rate===String(n/100n)+'.'+String(n%100n).padStart(2,'0'));
        }
      }
    }
    days.forEach((entry,i)=>{
      const live=data.published_at.startsWith(entry.day);
      check(entry.day===new Date(Date.parse(first)+86400000*i).toISOString().slice(0,10)&&
        typeof entry.status==='string'&&Object.hasOwn(placementStates,entry.status)&&Array.isArray(entry.items));
      if(['missing','unavailable'].includes(entry.status)){
        check(entry.received_at===null&&entry.source===null&&entry.rows===null&&entry.total===null&&!entry.items.length);
        return;
      }
      check(entry.source==='openapi'&&f.pacificStamp(entry.received_at)&&
        Date.parse(entry.received_at)<=Date.parse(data.published_at)&&
        (live?entry.received_at.startsWith(entry.day):entry.received_at.slice(0,10)>entry.day)&&
        entry.rows===entry.items.length);
      if(!entry.rows){
        check(['empty','no_record'].includes(entry.status)&&entry.total===null);return;
      }
      check(entry.status===(live?'intraday':'ready'));
      const codes=new Set();
      for(const part of entry.items){
        const code=part.placement;
        check(typeof code==='string'&&/^[a-zA-Z][a-zA-Z0-9 .()/_-]{0,95}$/.test(code)&&
          code.trim()===code&&!codes.has(code));
        codes.add(code);metrics(part);
      }
      metrics(entry.total);
      for(const key of placeKeys){
        const values=entry.items.map(row=>row.values[key]);
        const total=entry.total.values[key];
        check(values.some(x=>x===null)?total===null:
          total!==null&&values.reduce((n,x)=>n+placeUnits(x),0n)===placeUnits(total));
      }
    });
  }
  function panel(ui,data,days,live,campaign=null){
    const {div,row,space,sub,strong,note,chip,action,mark,el,selector,num,time,download,budgetPrice,table}=ui;
    const detail=campaign!==null,first=detail?data.performance_day:data.start_date,last=detail?first:data.end_date;
    const frame=mark('placement-panel',el(detail?'details':'section','vp-places'));
    try{
      if(detail?data.basis!=='whole_campaign':data.placement_scope!=='campaign_only')throw Error('invalid_placement_scope');
      verifyPlacementDays(data,days,first,last);
    }catch{
      const warn=note('广告位报表未通过核验。其他来源仍按各自回执展示。');
      if(detail)frame.append(el('summary','','活动广告位 · 待核实'));
      frame.append(warn);frame.open=true;return frame;
    }
    const title=detail?'活动广告位':'所属活动的广告位';
    const body=div('vp-place-body'),head=row(strong(title),chip(data.window+' 天归因'));
    const amounts=v=>[num(v.impressions),num(v.clicks),budgetPrice(v.cost),num(v.orders),num(v.units),budgetPrice(v.sales)];
    const readable=code=>Object.hasOwn(placementLabels,code.toUpperCase())?placementLabels[code.toUpperCase()]:code;
    const list=days.flatMap(d=>(d.rows?d.items:[null]).map(item=>({d,item})));
    const save=mark('placement-export',action(days.length>1?'导出区间广告位':'导出广告位',()=>{
      if(!live()||!save.isConnected)return;
      const source={page:1,page_size:list.length,total:list.length,items:list};
      download(save,'SP活动广告位-'+data.campaign_id+'-'+first+'-'+last,
        ['店铺','版本','版本发布时间（美西）','美西业务日','活动 ID','统计范围','归因窗（天）','状态',
          '回执接收（美西）','广告位','广告位原值','曝光','点击','花费 USD','CPC USD','订单','件数',
          '广告销售额 USD','ACOS %','ROAS','数据来源','证据编号'],source,null,
        x=>x.d.day+'/'+(x.item?.placement||''),({d,item})=>{
          const v=item?.values,rate=item?.display;
          return [data.store_id,data.release_id,data.published_at,d.day,data.campaign_id,'整个活动',data.window,
            placementStates[d.status],d.received_at,item&&readable(item.placement),item?.placement,v?.impressions,
            v?.clicks,v?.cost,rate?.cpc,v?.orders,v?.units,v?.sales,rate?.acos,rate?.roas,
            d.source?'领星 OpenAPI':'',"'"+data.evidence_id];
        });
    },'vp-soft'));
    function draw(day){
      const d=days.find(item=>item.day===day);
      if(!d)return;
      const bar=row(strong(d.day),chip(placementStates[d.status],d.status==='ready'?'vp-green':'vp-warn'),
        d.received_at&&sub('美西接收 '+time(d.received_at)),space(),save);
      body.replaceChildren(bar);
      if(!d.rows){body.append(sub('此日期没有可核实的广告位明细，金额保持空白。'));return;}
      const line=(label,item)=>{
        const v=amounts(item.values);
        return [label,...v.slice(0,3),budgetPrice(item.display.cpc),...v.slice(3),
          item.display.acos===null?'—':item.display.acos+'%',item.display.roas??'—'];
      };
      const rows=d.items.map(item=>{
        const name=readable(item.placement);
        const tag=el('span','vp-place-label',name);
        tag.title=item.placement;
        return line(tag,item);
      });
      rows.push(line(strong('广告位合计'),d.total));
      body.append(mark('placement-table',table(['广告位','曝光','点击','花费','CPC','订单','件数','广告销售额','ACOS','ROAS'],rows)));
      const hint=data.window===1&&d.items.some(i=>i.values.sales===null||i.values.orders===null);
      if(hint)body.append(sub('1 天归因的部分订单或销售额未返回，相关指标留空。'));
      body.append(sub('仅列该活动已返回的位置。金额按整活动统计，不分摊给组或商品。调幅和策略见独立配置快照。'));
    }
    if(detail){
      const d=days[0],diff=[];
      if(campaign.values&&d.total){
        placeKeys.forEach((k,i)=>{
          const a=d.total.values[k],b=campaign.values[k];
          if(a==null||b==null)return;
          const gap=placeUnits(a)-placeUnits(b);
          if(gap!==0n)diff.push(placeFields[i]+' '+placeDelta(gap,['cost','sales'].includes(k)));
        });
      }
      const summary=el('summary','',strong(title),sub(d.rows?d.rows+' 个位置 · 花费 '+budgetPrice(d.total.values.cost):
        placementStates[d.status]));
      if(diff.length)summary.append(mark('placement-gap',chip('广告位合计 − 活动日报　'+diff.join('　'),'vp-warn')));
      frame.append(summary,body);
    }else{
      const seen=days.filter(r=>r.rows).length;
      head.append(sub('有明细 '+seen+' / '+days.length+' 天'),space());
      if(days.length>1){
        const choices=[...days].reverse().map(d=>[d.day,d.day+' · '+(d.rows?d.rows+' 个位置':placementStates[d.status])]);
        head.append(mark('placement-day',selector('广告位业务日',choices,last,draw)));
      }
      frame.append(head,body);
    }
    draw(last);
    return frame;
  }

  window.PilotSPPlacements=Object.freeze({panel});
})();
