/* Integer decimal arithmetic and an exact one-to-one child-ASIN match. No I/O. */
(() => {
  'use strict';
  const columns = {
    child_asin: ['子 ASIN','子asin','asin','child_asin','子体asin','商品asin'],
    amount: ['总销售额','销售额','销售金额','amount','total_sales','total sales','sales amount'],
    spend: ['广告花费','广告费用','广告支出','广告费','spend','ad spend','advertising cost'],
    ad_sales_amount: ['广告销售额','广告销售金额','广告归因销售额','ad_sales_amount','ad sales','advertising sales'],
    acos: ['ACOS','广告销售成本','广告销售成本比'],
    tacos: ['TACOS','广告花费占总销售额','广告花费占总销售额比例'],
    roas: ['ROAS','广告投入产出比','广告投资回报率'],
    order_items: ['订单数','订单量','订单','order_items','orders'],
    volume: ['销量','销售件数','件数','volume','units','units sold'],
    clicks: ['广告点击量','广告点击','广告点击次数','点击','clicks','ad clicks'],
    parent_asin: ['父 ASIN','父体asin','parent_asin','parent asin'],
    day: ['业务日期','日期','业务日','统计日期','report_date','date','day'],
    start: ['开始日期','起始日期','开始美西日','start_date'],
    end: ['结束日期','截止日期','截止美西日','end_date'],
    currency: ['币种','货币','币别','currency','currency_code'],
    marketplace: ['站点','国家','市场','marketplace','country','国家代码'],
    store: ['店铺','店铺名称','店铺名','store','store_id','店铺id','店铺编号'],
    sid: ['SID','店铺sid'],
  };
  const required=['child_asin','amount','spend','ad_sales_amount'];
  const money=required.slice(1);
  const ratio=['acos','tacos','roas'];
  const counts=['order_items','volume','clicks'];
  const metrics=[...money,...ratio,...counts];
  const core=[...money,...ratio];
  const labels=Object.fromEntries(Object.entries(columns).map(([k,a])=>[k,a[0]]));
  const clean=v=>String(v??'').normalize('NFKC').trim();
  const normal=v=>clean(v).toLowerCase().replace(/\s*[(（](?:usd|美元|%|美金|\$|倍)[)）]\s*$/i,'')
    .replace(/[\s_%$#\-:]/g,'');
  const patterns=Object.fromEntries(Object.entries(columns).map(([k,a])=>[k,new Set(a.map(normal))]));
  const SCALE=10n**64n;
  const times=k=>counts.includes(k)?1n:100n;
  const abs=n=>n<0n?-n:n;
  function quotient(a,b) {
    if (b<=0n) return null;
    return (a<0n?-1n:1n)*((2n*abs(a)+b)/(2n*b));
  }
  function round(v,k) {return v==null?null:quotient(v*times(k),SCALE);}
  function format(v,k) {
    if (v==null) return null;
    if (counts.includes(k)) return String(v);
    const n=abs(v);
    return (v<0n?'-':'')+String(n/100n)+'.'+String(n%100n).padStart(2,'0');
  }
  function parse(text,key,unit='ask') {
    let v=clean(text);
    if (!v||/^(?:—|--|-|null|n\/a|#n\/a)$/i.test(v))return null;
    if(v.length>120)throw Error('数值过长');
    const percent=['acos','tacos'].includes(key);
    const negative=/^\([^()]+\)$/.test(v);
    if(negative)v=v.slice(1,-1).trim();
    if (money.includes(key))v=v.replace(/^([+-]?)(?:US\$|USD|\$)\s*/i,'$1').replace(/\s*USD$/i,'');
    if (key==='roas')v=v.replace(/\s*(?:倍|x|×)$/i,'');
    const marked=percent&&v.endsWith('%');
    if(marked)v=v.slice(0,-1).trim();
    const m=/^([+-]?)((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)?)(?:\.(\d+))?(?:[eE]([+-]?\d{1,2}))?$/.exec(v);
    if(!m||(!m[2]&&!m[3])||negative&&m[1])throw Error('数值格式不支持');
    const digits=m[2].replaceAll(',','')+(m[3]||'');
    const precision=(m[3]?.length||0)-Number(m[4]||0);
    if(precision>64||digits.length>88||precision< -40)throw Error('精度或数量级异常');
    let value=BigInt(digits)*10n**BigInt(64-precision);
    if(negative||m[1]==='-')value=-value;
    if(counts.includes(key)&&value%SCALE!==0n)throw Error('数量须为整数');
    if(percent&&!marked&&value!==0n){
      if(unit==='ratio')value*=100n;
      else if(unit!=='points')throw Error('须确认无百分号数值的单位');
    }
    return value;
  }
  function day(v) {
    const m=/^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:[T ]00:00(?::00)?)?$/.exec(clean(v));
    if(!m)return null;
    const iso=m[1]+'-'+m[2].padStart(2,'0')+'-'+m[3].padStart(2,'0');
    const stamp=Date.parse(iso);
    return Number.isFinite(stamp)&&new Date(stamp).toISOString().slice(0,10)===iso?iso:null;
  }
  function candidates(headers) {
    const map={};
    for(const [k,possible] of Object.entries(patterns)){
      const ids=headers.flatMap((v,i)=>possible.has(normal(v))?[i]:[]);
      if(ids.length===1)map[k]=ids[0];
    }
    return map;
  }
  function detect(rows) {
    let selected=0,best=-1;
    for(let j=0;j<Math.min(40,rows.length);j++){
      const map=candidates(rows[j]);
      const score=Object.keys(map).length+required.filter(k=>k in map).length*3;
      if(score>best){selected=j;best=score;}
    }
    return selected;
  }
  function checkMapping(headers,map) {
    const used=new Set(),missing=required.filter(k=>map[k]==null);
    if(missing.length)throw Error('请指定以下列　'+missing.map(k=>labels[k]).join('、'));
    for(const [key,i] of Object.entries(map)){
      if(!(key in columns)||!Number.isInteger(i)||i<0||i>=headers.length||!clean(headers[i]))throw Error('映射到空白或无效列');
      if(used.has(i))throw Error('同一列不能用于多个字段');
      const title=clean(headers[i]);
      if((money.includes(key)||counts.includes(key)||key==='roas')&&/%|占比|百分比/.test(title))
        throw Error(labels[key]+'不能使用百分数或占比列。');
      if(money.includes(key)&&/(?:EUR|GBP|CAD|JPY|CNY|RMB|MXN|AUD|HKD|BRL|AED|INR|NZD|SGD|人民币|欧元|英镑|日元|加元|澳元|港币|[¥€£₹])/i.test(title))
        throw Error('金额列币种与 USD 不符。');
      used.add(i);
    }
    const heading=headers.map(normal);
    if((heading.includes('发布版本')&&heading.includes('阶段'))||heading.includes('归属键')||
       heading.includes('acos来源')&&heading.includes('roas来源'))throw Error('检测到本系统生成的表格，请改用领星后台的原始导出。');
    for(const key of Object.keys(columns)){
      const indices=headers.flatMap((v,i)=>patterns[key].has(normal(v))?[i]:[]);
      if(indices.length>1)throw Error(labels[key]+'有多列，无法确认整表范围。');
      if(indices.length&&map[key]!==indices[0])throw Error('请保留已识别的'+labels[key]+'列。');
    }
    if(('start'in map)!==('end'in map))throw Error('起止日期须成对提供');
    return true;
  }
  function inspect(book,header,map) {
    checkMapping(book.rows[header],map);
    const bare=[];
    for(const key of ['acos','tacos']){
      if(!(key in map))continue;
      const found=book.rows.slice(header+1).some(row=>{
        const cell=clean(row[map[key]]);
        if(!cell||cell.endsWith('%'))return false;
        try{return !!parse(cell,key,'points');}catch{return false;}
      });
      if(found)bare.push(key);
    }
    return bare;
  }
  const naming = {value:'数值不同',precision:'展示相同，原值精度不同',missing:'文件缺少子体',extra:'仅文件有',
    duplicate:'子体重复',invalid:'格式待核',blank:'数值缺失',scope:'范围不符',zero:'零分母直返差异',
    parent:'父体归属不同',summary:'合计不符',placeholder:'占位异常'};
  function match(ref,book,config) {
    const {map,header,units={}}=config;
    const detected=inspect(book,header,map);
    if(detected.some(k=>!['ratio','points'].includes(units[k])))throw Error('请选择无百分号的 ACOS 或 TACOS 单位。');
    if(!ref?.items?.length||ref.children!==ref.items.length||ref.stage==null||ref.currency!=='USD'||
       ref.timezone!=='America/Los_Angeles'||ref.source_kind!=='response'||!ref.evidence_id||
       ref.summary_field!=='asin'||ref.stat_scope!=='ALL'||ref.marketplace!=='US'||ref.is_recently_enum!==false||
       !Number.isSafeInteger(ref.release_id)||ref.release_id<=0||!ref.day||!ref.last_closed||
       !day(ref.day)||!day(ref.last_closed)||day(ref.day)>day(ref.last_closed)||
       ref.first_day&&(!day(ref.first_day)||day(ref.day)<day(ref.first_day))||!ref.store_id||!['preview','verified'].includes(ref.stage))
      throw Error('所选版本缺少美国站全店原包依据。');
    const reference=new Map(ref.items.map(item=>[item.child_asin,item]));
    if(reference.size!==ref.children||reference.has('-'))throw Error('系统子体不唯一，无法对账。');
    const mapped=metrics.filter(k=>k in map);
    const absent=metrics.filter(k=>!(k in map));
    const findings=[],source=new Map(),failed=new Set(),different=new Set(),fine=new Set(),repeated=new Set();
    let placeholder=0,aggregate=null,physical=0,compared=0;
    const unconfirmed=new Set();
    const scopes={store:new Set(),sid:new Set()};
    const add=(type,r,key,actual,expected,difference=null,why='')=>{
      const asin=r?.asin||'—';
      findings.push({type,asin,line:r?.line??null,key,actual,expected,difference,why,page:r?.pg?.source_page,sourceRow:r?.pg?.source_row});
      if(type==='precision')fine.add(asin);
      else if(r?.pg)different.add(asin);
    };
    const read=(r,k)=>{
      const raw=r.cells[map[k]];
      try{return parse(raw,k,units[k]);}
      catch(e){add('invalid',r,k,String(raw??'').slice(0,100),null,null,e.message);failed.add(k);return undefined;}
    };
    function inScope(r,summary) {
      let ok=true;
      const reject=(k,actual,expected)=>{ok=false;add('scope',r,k,actual,expected);};
      for(const k of ['day','start','end','marketplace','currency','store','sid']){
        if(!(k in map))continue;
        const raw=clean(r.cells[map[k]]),s=raw.toUpperCase();
        if(summary&&!s)continue;
        if(k==='currency'&&!['USD','美元','美金','US$'].includes(s))reject(k,raw,'USD');
        if(k==='marketplace'&&!['US','美国','美国站','USA','AMAZON.COM','UNITED STATES'].includes(s))reject(k,raw,'US');
        if(['day','start','end'].includes(k)&&day(raw)!==ref.day)reject(k,raw,ref.day);
        if(k==='store'||k==='sid'){
          const names=k==='store'?[ref.store_id,ref.store_name]:[ref.sid];
          if(!s){reject(k,raw,'必须有值');continue;}
          scopes[k].add(s);
          if(scopes[k].size>1)reject(k,raw,'仅一个店铺');
          else if(!names.some(x=>x!=null&&clean(x).toUpperCase()===s)){
            const identifier=normal(book.rows[header][map[k]]);
            if(k==='sid'&&ref.sid!=null||k==='store'&&['storeid','店铺id','店铺编号'].includes(identifier))reject(k,raw,'当前店铺');
            else unconfirmed.add(k);
          }
        }
      }
      return ok;
    }
    for(let i=header+1;i<book.rows.length;i++){
      const cells=book.rows[i];
      if(!cells.some(v=>clean(v)!==''))continue;
      const asin=clean(cells[map.child_asin]).toUpperCase();
      const line=book.rowNumbers[i],r={asin,line,cells,pg:reference.get(asin)};
      if(/^(合计|总计|汇总|TOTAL|GRAND TOTAL)$/.test(asin)){
        if(aggregate)throw Error('存在多条汇总行，无法确定全店范围。');
        aggregate=r;
        inScope(r,true);
        continue;
      }
      if(asin==='-'){
        placeholder++;
        inScope(r,true);
        if(placeholder>1||[...money,...counts.filter(k=>k in map)].some(k=>read(r,k)!==0n))
          add('placeholder',r,'child_asin',asin,'单条无贡献占位');
        continue;
      }
      physical++;
      if(!/^[A-Z0-9]{10}$/.test(asin)){
        add('invalid',r,'child_asin',asin.slice(0,80),'10 位子 ASIN');continue;
      }
      if(!inScope(r,false))continue;
      if(source.has(asin)){
        repeated.add(asin);add('duplicate',r,'child_asin',line,source.get(asin).line,null,'同一子体多行，暂不汇总。');
      }else source.set(asin,r);
    }
    if(!physical)throw Error('没有可供比对的子体明细。');
    const sums=Object.fromEntries([...money,...counts].map(k=>[k,0n]));
    let zeroRows=0;
    for(const [asin,r] of source) {
      if(repeated.has(asin))continue;
      const pg=r.pg;
      if(!pg){add('extra',r,'child_asin',asin,null);continue;}
      compared++;
      if(pg.zero_denominators?.length)zeroRows++;
      if('parent_asin' in map){
        const label=clean(r.cells[map.parent_asin]).toUpperCase();
        const v=label==='-'||label==='—'||label===''?null:label;
        if(v!==pg.parent_asin)add('parent',r,'parent_asin',v,pg.parent_asin);
      }
      for(const k of mapped){
        const v=read(r,k);
        if(v===undefined)continue;
        const ix=ratio.includes(k);
        const expected=parse(pg.values[k],k,'ratio');
        const amount=ix?parse(pg.display[k],k,'points'):expected;
        if(!ix&&v!=null)sums[k]+=v;
        if(!ix&&v==null)failed.add(k);
        const actualMinor=round(v,k),expectedMinor=round(amount,k);
        if(actualMinor!==expectedMinor){
          const sameBase=pg.zero_denominators?.includes(k);
          add(sameBase?'zero':v==null||expectedMinor==null?'blank':'value',r,k,
            format(actualMinor,k),format(expectedMinor,k),v==null||expected==null?null:format(round(v-expected,k),k),
            sameBase?'子体保留源比率，分母为零时不推算。':'');
        }else if(v!==expected&&expected!=null&&v!=null){
          add('precision',r,k,String(r.cells[map[k]]).slice(0,120),String(pg.values[k]),null,
            ix?'系统原值按领星比例保存。':'以展示精度核对，原值另列。');
        }
      }
    }
    for(const [asin,pg] of reference)if(!source.has(asin))add('missing',{asin,pg},'child_asin',null,asin);
    const identity=compared===ref.children&&source.size===ref.children&&physical===ref.children&&
      !findings.some(x=>['scope','duplicate','missing','extra','placeholder'].includes(x.type));
    const total=[];
    for(const k of metrics) {
      const pair={acos:['spend','ad_sales_amount'],tacos:['spend','amount'],roas:['ad_sales_amount','spend']}[k];
      let valid=identity;
      let value=null;
      if(pair){
        valid=valid&&pair.every(key=>!failed.has(key));
        if(valid&&sums[pair[1]]>0n)value=quotient(sums[pair[0]]*(k==='roas'?100n:10000n),sums[pair[1]]);
      }else{
        valid=valid&&k in map&&!failed.has(k);
        if(valid)value=round(sums[k],k);
      }
      const expected=round(parse(pair?ref.total.display[k]:ref.total.values[k],k,'points'),k);
      const raw=aggregate&&k in map?read(aggregate,k):null;
      const summary=round(raw,k);
      let diff=null;
      if(valid&&value!=null&&expected!=null){
        if(pair){
          const a=parse(ref.total.values[pair[0]],pair[0]),b=parse(ref.total.values[pair[1]],pair[1]);
          if(a!=null&&b!=null&&b>0n){
            diff=quotient((sums[pair[0]]*b-a*sums[pair[1]])*(k==='roas'?100n:10000n),sums[pair[1]]*b);
          }
        }else{
          const amount=parse(ref.total.values[k],k);
          if(amount!=null)diff=round(sums[k]-amount,k);
        }
      }
      if(valid&&value!==expected)add('summary',{asin:'全店'},k,format(value,k),format(expected,k),format(diff,k),'由导出子体逐行汇总后比对');
      if(valid&&raw!=null&&summary!==value)add('summary',aggregate,k,format(summary,k),format(value,k),null,'表中合计行与明细汇总不同');
      total.push({key:k,ready:valid,actual:format(value,k),expected:format(expected,k),delta:format(diff,k),supplied:format(summary,k)});
    }
    const countsByType={};
    for(const f of findings)countsByType[f.type]=(countsByType[f.type]||0)+1;
    findings.sort((x,y)=>Number(x.type==='precision')-Number(y.type==='precision'));
    const blocked=findings.length-(countsByType.precision||0);
    return {identity,rows:physical,compared,unique:source.size,zeroRows,placeholder,
      different:different.size,matched:compared-[...different].filter(x=>source.has(x)&&!repeated.has(x)).length,
      unconfirmed:[...unconfirmed],absent, mapped, countsByType,findings,blocked,total,
      precisionRows:fine.size,displayMatch:identity&&!blocked&&core.every(k=>k in map)};
  }
  window.PilotSourceMatch=Object.freeze({columns,labels,metrics,required,core,naming,normal,candidates,detect,
    inspect,match,parse,round,format,day,clean,quotient,SCALE});
})();
