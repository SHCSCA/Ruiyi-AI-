/* Exact daily comparisons for the ASINs listed in a merchant export.
   Browser only. Calls into the host request the published directory and its integer positions. */
(() => {
  'use strict';
  const m=window.PilotSourceMatch;
  const extra={
    impressions:'展示',ads_sp_cost:'SP广告费',shared_ads_sb_cost:'SB广告费',
    shared_ads_sbv_cost:'SBV广告费',ads_sd_cost:'SD广告费',ads_sp_sales:'SP广告销售额',
    shared_ads_sb_sales:'SB广告销售额',shared_ads_sbv_sales:'SBV广告销售额',ads_sd_sales:'SD广告销售额',
    ads_sales_volume_quantity:'广告销量',ad_order_quantity:'广告订单量',
    ad_direct_sales_amount:'直接成交销售额',nature_order_items:'自然订单量'
  };
  const names={...m.labels,...extra,sku:'MSKU',scope:'范围',record:'日记录',origin:'原包'};
  const fields=[...m.metrics,...Object.keys(extra)];
  const integers=new Set(['volume','clicks','order_items','impressions','ads_sales_volume_quantity','ad_order_quantity','nature_order_items']);
  const ratios={acos:['spend','ad_sales_amount',10000n],tacos:['spend','amount',10000n],roas:['ad_sales_amount','spend',100n]};
  const totals=fields.filter(k=>!Object.hasOwn(ratios,k));
  const keyOf=(day,id)=>day+'/'+id;
  const check=(v,t)=>{if(!v)throw Error(t)};
  const convert=(v,k,u)=>m.parse(v,integers.has(k)?'clicks':k in ratios?k:'amount',u);
  const places=(v,k)=>m.round(v,integers.has(k)?'clicks':k);
  const format=(v,k)=>m.format(v,integers.has(k)?'clicks':k);
  const normalizeSKU=v=>String(v??'').trim();
  const sampleValue=(v,k)=>format(places(v,k),k);
  const ordered=(first,last)=>{
    const a=Date.parse(first),b=Date.parse(last);
    check(a<=b&&b-a<=365*86400000,'业务日区间需在 1 至 366 天内。');
    const days=[];
    for(let t=a;t<=b;t+=86400000)days.push(new Date(t).toISOString().slice(0,10));
    return days;
  };
  function prepare(book) {
    const header=m.detect(book.rows),titles=book.rows[header],map=m.candidates(titles);
    const bare=m.inspect(book,header,map);
    for(const k of ['day',...m.required])check(k in map,'多日对账需要明确的“'+names[k]+'”列。');
    for(const [k,label] of Object.entries({...extra,sku:'MSKU'})){
      const columns=titles.flatMap((name,i)=>m.normal(name)===m.normal(label)?[i]:[]);
      check(columns.length<=1,'有多个“'+label+'”列，请核对文件。');
      if(columns.length===1)map[k]=columns[0];
    }
    const keys=fields.filter(k=>k in map);
    check(new Set(Object.values(map)).size===Object.keys(map).length,'同一个表头不能对应多个字段。');
    for(const k of keys){
      const original=m.clean(titles[map[k]]);
      if(!['acos','tacos'].includes(k))check(!/%|占比|百分比/.test(original),'不能把百分数列作为'+names[k]+'。');
    }
    const rows=[],unique=new Set(),ids=new Set(),dates=new Set(),stores=new Set(),sids=new Set();
    let placeholders=0;
    for(let i=header+1;i<book.rows.length;i++){
      const cells=book.rows[i],line=book.rowNumbers[i];
      if(!cells.some(v=>m.clean(v)))continue;
      const field=k=>m.clean(cells[map[k]]);
      const require=(v,t)=>check(v,'文件第 '+line+' 行，'+t);
      const id=field('child_asin').toUpperCase(),day=m.day(field('day'));
      require(day,'缺少有效的业务日期。');
      require(id==='-'||/^[A-Z0-9]{10}$/.test(id),'需要单个子 ASIN。只接受按日子体明细，不混入合计。');
      const key=keyOf(day,id);
      require(!unique.has(key),'与其他行的日期、子 ASIN 重复，不能叠加金额。');
      unique.add(key);
      if('store'in map){require(field('store'),'店铺缺失。');stores.add(field('store').toUpperCase())}
      if('sid'in map){require(field('sid'),'店铺编号缺失。');sids.add(field('sid'))}
      require(stores.size<=1&&sids.size<=1,'不能混合多个店铺。');
      if('marketplace'in map)require(['美国','美国站','US','USA','AMAZON.COM','UNITED STATES'].includes(field('marketplace').toUpperCase()),'美国站以外的记录。');
      if('currency'in map)require(['USD','美元','US$','美金'].includes(field('currency').toUpperCase()),'币种不符。');
      if('start'in map||'end'in map)require(m.day(field('start'))===day&&m.day(field('end'))===day,'开始日期和结束日期必须与业务日一致。');
      if(id==='-'){
        for(const k of totals.filter(k=>k in map)){
          const v=convert(cells[map[k]],k);
          require(v===0n||v==null&&!m.required.includes(k),'占位行含有贡献值或缺少必要金额。');
        }
        placeholders++;continue;
      }
      dates.add(day);ids.add(id);
      const skuText='sku'in map?String(cells[map.sku]??'').trim():null;
      const parent='parent_asin'in map?field('parent_asin').toUpperCase():undefined;
      rows.push({id,day,key,line,cells,skuText,parent:['','-','—'].includes(parent)?null:parent});
    }
    check(rows.length,'未找到有效子体明细。');
    const known=Array.from(dates).sort(),start=known[0],end=known.at(-1);
    const span=ordered(start,end);
    const sorted=Array.from(ids).sort();
    const missing=span.length*ids.size-rows.length,gaps=[];
    if(missing)for(const day of span){
      for(const id of sorted)if(!unique.has(keyOf(day,id))&&gaps.length<1000)gaps.push({day,id});
      if(gaps.length===1000)break;
    }
    return {rows,header,map,keys,bare,store:[...stores][0],sid:[...sids][0],titles,
      ids:sorted,days:span,start,end,missing,gaps,placeholders};
  }

  function checkHeader(q,opts,res) {
    check(res&&res.release_id===opts.release&&res.stage===opts.stage&&res.store_id===opts.store&&
      res.start_date===q.start&&res.end_date===q.end&&res.marketplace==='US'&&res.currency==='USD'&&
      res.timezone==='America/Los_Angeles'&&res.summary_field==='asin'&&res.stat_scope==='ALL'&&
      res.is_recently_enum===false&&res.source_kind==='response'&&/^[a-f0-9]{64}$/.test(res.evidence_id),
      '店铺、发布版本或参照口径与所选范围不符，核对已停止。');
    check(res.days?.length===q.days.length&&res.days.every((z,n)=>z.day===q.days[n]&&
      Number.isSafeInteger(z.children)&&z.children>0&&Number.isFinite(Date.parse(z.received_at))),
      '参照的逐日回执不完整，未采用局部数据。');
    const shop=m.clean(res.store_id).toUpperCase();
    if(q.store&&q.store!==shop&&q.store!==m.clean(res.store_name).toUpperCase()){
      const name=m.normal(q.titles[q.map.store]);
      check(!['storeid','店铺id','店铺编号'].includes(name),'表内店铺编号与系统不符。');
      check(opts.allowDisplayName===true,'表内店铺显示名与系统编号不同，请先核实对应关系。');
    }
    if(q.sid)check(res.sid!=null&&q.sid===String(res.sid),'当前参照未能核实表中店铺 SID，请改用店铺名称。');
  }
  async function read(q,opts) {
    check(q.start>=opts.first&&q.end<=opts.last,'所选版本仅支持 '+opts.first+' 至 '+opts.last+' 的完整闭日。请切换版本，不自动裁剪文件。');
    const call=async options=>{
      check(opts.active(),'本次核对已过期。');
      const data=await opts.request(options);
      check(opts.active(),'店铺或版本已变动。');
      checkHeader(q,opts,data);
      return data;
    };
    const head=await call({start_date:q.start,end_date:q.end});
    check(Array.isArray(head.catalog)&&new Set(head.catalog).size===head.catalog.length&&
      head.catalog.every(id=>typeof id==='string'&&/^[A-Z0-9]{10}$/.test(id)), '系统商品目录重复或无效。');
    const ids=new Set(q.ids);
    const indices=head.catalog.flatMap((id,n)=>ids.has(id)?[n]:[]);
    const rows=new Map(),limit=Math.min(head.max_positions||100,100,Math.floor(10000/q.days.length));
    check(Number.isSafeInteger(limit)&&limit>0,'参照分批规模异常。');
    const total=Math.ceil(indices.length/limit);
    for(let n=0;n<total;n++){
      opts.progress?.(n+1,total);
      const selection=indices.slice(n*limit,(n+1)*limit);
      const res=await call({start_date:q.start,end_date:q.end,evidence_id:head.evidence_id,positions:selection.join(',')});
      check(res.evidence_id===head.evidence_id&&JSON.stringify(res.days)===JSON.stringify(head.days)&&
        JSON.stringify(res.positions)===JSON.stringify(selection)&&Array.isArray(res.items),
        '分页参照不一致，未拼接不同批次。');
      const wanted=new Set(selection.map(i=>head.catalog[i]));
      for(const row of res.items){
        const key=keyOf(row.day,row.child_asin);
        check(wanted.has(row.child_asin)&&q.days.includes(row.day)&&!rows.has(key)&&row.values&&row.display&&
          row.source_page>0&&row.source_row>0&&row.seller_skus&&row.sku_evidence,'参照包含错误日期、重复子体或缺失来源。');
        rows.set(key,row);
      }
    }
    return {head,rows};
  }

  function compare(q,source,units={}){
    check(q.bare.every(k=>['ratio','points'].includes(units[k])),'须确认未带百分号的 ACOS 和 TACOS 单位。');
    const report={checked:0,missing:[],count:0,diff:0,same:0,precision:0,unknown:0,
      rows:[],skuRows:0,skuOnlyFile:new Set(),skuOnlyDb:new Set(),parents:0,zeros:0,
      deleted:new Set(),nonZeroDeleted:new Set(),unlinked:new Set(),header:source.head};
    const observed=new Map(source.head.days.map(r=>[r.day,r.received_at]));
    for(const x of q.rows){
      const pg=source.rows.get(x.key);
      const row={id:x.id,line:x.line,day:x.day,msku:null,page:pg?.source_page,ordinal:pg?.source_row,
        at:observed.get(x.day),issues:[],verified:0,delta:0,unknown:0,values:{},system:{},covered:!!pg};
      report.rows.push(row);
      if(!pg){
        report.missing.push(x.key);
        row.issues.push({type:'missing',key:'record',why:'系统在这一天没有对应的子体原包。'});
        continue;
      }
      report.checked++;
      const findings=row.issues;
      if('parent_asin' in q.map&&x.parent!==pg.parent_asin){
        report.parents++;findings.push({key:'parent_asin',type:'parent',actual:x.parent,expected:pg.parent_asin});
      }
      if(x.skuText!=null){
        const wire=x.skuText.split(/[,，]/).map(normalizeSKU).filter(Boolean);
        const listed=new Set(wire);
        const linked=new Set(pg.seller_skus.map(normalizeSKU));
        const missing=[...linked].filter(k=>!listed.has(k));
        const extra=[...listed].filter(k=>!linked.has(k));
        const root=sku=>x.id+'\x1f'+sku;
        const evidence=new Map();
        for(const v of pg.sku_evidence){
          const key=normalizeSKU(v.sku);
          const links=evidence.get(key)||[];
          links.push(v); evidence.set(key,links);
          if(v.deleted===true&&v.volume!=null&&convert(v.volume,'volume')>0n)report.nonZeroDeleted.add(root(key));
        }
        for(const k of missing){
          report.skuOnlyDb.add(root(k));
          const entries=evidence.get(k)||[];
          if(entries.length&&entries.every(o=>o.deleted===true))report.deleted.add(root(k));
          if(entries.some(o=>o.deleted==null))report.unlinked.add(root(k));
        }
        for(const k of extra)report.skuOnlyFile.add(root(k));
        row.msku={file:[...listed],system:[...linked],missing,extra};
        if(missing.length||extra.length||wire.length!==listed.size||!listed.size){
          report.skuRows++;
          const explain=missing.map(k=>{
            const records=evidence.get(k)||[];
            return k+'（'+(records.length?records.map(v=>(v.deleted===true?'带删除标记':v.deleted===false?'未标删除':'状态未知')+'，销量 '+(v.volume??'未知')).join(' / '):'缺明细')+'）';
          });
          const lines=[...(explain.length?['仅系统 '+explain.join('、')]:[]),...(extra.length?['仅文件 '+extra.join('、')]:[]),
                       ...(wire.length!==listed.size?['文件存在重复编号']:[]),...(!listed.size?['文件未列出 MSKU']:[])];
          findings.push({type:'sku',key:'sku',actual:wire.join(' / '),expected:[...linked].join(' / '),why:lines.join('。')});
        }
      }
      for(const k of q.keys){
        report.count++;
        let v;
        try{v=convert(x.cells[q.map[k]],k,units[k]);}
        catch(e){findings.push({type:'invalid',key:k,actual:String(x.cells[q.map[k]]??'').slice(0,100),why:e.message});report.diff++;row.delta++;continue}
        check(Object.hasOwn(pg.values,k)&&(!(k in ratios)||Object.hasOwn(pg.display,k)),'系统参照缺少字段定义。');
        const raw=convert(pg.values[k],k,'ratio'),display=(k in ratios)?convert(pg.display[k],k,'points'):raw;
        row.values[k]=v;row.system[k]=raw;
        const a=places(v,k),b=places(display,k);
        if(v==null&&raw==null){
          report.unknown++;row.unknown++;
          findings.push({type:'unknown',key:k,actual:null,expected:null,why:'双方未提供，未按零计算。'});
        }else if(a!==b){
          report.diff++;row.delta++;
          findings.push({type:'value',key:k,actual:format(a,k),expected:format(b,k),
            delta:raw==null||v==null?null:sampleValue(v-raw,k),why:pg.zero_denominators.includes(k)?'零分母，保留源直返。':''});
        }else {
          row.verified++;report.same++;
          if(v!==raw){
            report.precision++;
            findings.push({type:'precision',key:k,actual:x.cells[q.map[k]],expected:pg.values[k],why:'展示精度一致，原值另列。'});
          }
        }
      }
      const v=row.values;
      if(v.spend>0n&&v.amount===0n&&v.ad_sales_amount===0n)report.zeros++;
    }
    // Unobserved combinations are not zero. Never turn a subset of a gapped
    // file into a period total merely because all supplied rows match.
    report.complete=report.checked===q.rows.length&&!q.missing;
    report.allFields=fields.every(k=>q.keys.includes(k));
    report.exact=report.complete&&report.allFields&&!report.diff&&!report.precision&&!report.unknown;
    return report;
  }

  function rollup(rows,side,complete=true){
    const seen=rows.filter(r=>r.covered);
    if(!complete||rows.length!==seen.length||!seen.length)return null;
    const out={},amounts={};
    for(const k of totals){
      let sum=0n;
      for(const r of seen){
        if(r[side][k]==null){sum=null;break}
        sum+=r[side][k];
      }
      amounts[k]=sum;out[k]=sampleValue(sum,k);
    }
    for(const [k,[a,b,factor]] of Object.entries(ratios)){
      const top=amounts[a],base=amounts[b];
      out[k]=top==null||base==null||base<=0n?null:format(m.quotient(top*factor,base),k);
    }
    return out;
  }
  window.PilotSourcePeriod=Object.freeze({prepare,read,compare,rollup,fields,names,sampleValue});
})();
