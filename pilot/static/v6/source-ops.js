/* PC-only parser for Lingxing operation exports. No file I/O, lookup, storage or network. */
(() => {
  'use strict';
  const headers = {
    operator:'操作员', portfolio:'广告组合', campaign:'广告活动', group:'广告组',
    object:'操作对象', detail:'对象详情', source:'功能来源', type:'类型',
    before:'操作前的数据', after:'操作后的数据', outcome:'是否成功', remark:'备注'
  };
  const optional=new Set(['operator','portfolio','remark']);
  const titles=new Map(Object.entries(headers).map(([k,title])=>[title,k]));
  const fieldKinds=new Map([
    ['每日预算','budget'],['预算','budget'],['竞价','bid'],['默认竞价','bid'],
    ['搜索结果顶部（首页）','placement'],['搜索结果的其余位置','placement'],
    ['商品页面','placement'],['状态','status'],['竞价策略','strategy']
  ]);
  const known=new Set([...fieldKinds.keys(),'名称','广告组合','关键词','匹配方式','MSKU',
    '开始日期','结束日期','在亚马逊站外投放广告','亚马逊企业购','否定关键词','否定词','匹配类型']);
  const wordKeys=['关键词','否定关键词','否定词'];
  const label=s=>s.normalize('NFKC').replace(/\s+/g,'').toUpperCase();
  const canonicalFields=new Map([...known].map(k=>[label(k),k]));
  const missing=v=>v==null||/^(?:null|--|-|—|–)?$/i.test(v.trim());
  function findHeader(rows){
    for(let i=0;i<Math.min(40,rows.length);i++){
      const cells=rows[i].map(label);
      if(!cells.includes('操作对象')||!cells.includes('功能来源'))continue;
      const map={};
      for(const [n,t] of cells.entries()){
        const key=/^操作时间(?:\([^()]+\))?$/.test(t)?'at':titles.get(t);
        if(!key)continue;
        if(key in map)throw Error('操作日志有重复的表头，请检查列名。');
        map[key]=n;
      }
      const absent=['at',...Object.keys(headers)].filter(k=>!optional.has(k)&&!(k in map));
      if(absent.length)throw Error('操作日志缺少列　'+absent.map(k=>headers[k]||'操作时间').join('、'));
      return {map,index:i};
    }
    throw Error('未识别领星操作日志表头，请选择包含操作对象和功能来源的工作表。');
  }

  // Do not attach a timezone to a US-labelled wall time or collapse a repeated hour.
  function businessDay(raw,line){
    const m=/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d\d):(\d\d)(?:\.\d{1,6})?$/.exec(raw);
    if(m){
      const [y,mo,d,h,mi,s]=m.slice(1).map(Number);
      const date=new Date(Date.UTC(y,mo-1,d));
      if(date.getUTCFullYear()===y&&date.getUTCMonth()===mo-1&&date.getUTCDate()===d&&h<24&&mi<60&&s<60)
        return date.toISOString().slice(0,10);
    }
    throw Error('第 '+line+' 行操作时间缺失或格式不正确，请保留到秒。');
  }

  function decimal(raw,kind){
    let value=raw.normalize('NFKC').trim();
    if(!value||value.length>160)return null;
    const pct=value.endsWith('%');
    if(pct){
      if(kind!=='placement')return null;
      value=value.slice(0,-1).trim();
    }else if(kind!=='placement')value=value.replace(/^(?:USD|US\$|\$)\s*/i,'');
    const m=/^\+?((?:\d{1,3}(?:,\d{3})+|\d+)?)(?:\.(\d+))?$/.exec(value);
    if(!m||(!m[1]&&!m[2]))return null;
    const whole=m[1].replace(/,/g,'').replace(/^0+/,'')||'0';
    return whole+'.'+(m[2]||'').replace(/0+$/,'')+(pct?'%':'');
  }

  // Separate field names, not every comma in a keyword, title or formatted amount.
  // Keep unknown labels with explicit separators. Always retain the original cells.
  function splitFields(raw){
    const result=new Map();
    if(missing(raw))return result;
    let key=null,parts=[];
    function flush(){
      if(key!=null){
        if(!result.has(key))result.set(key,[]);
        const value=parts.join('');
        result.get(key).push(wordKeys.includes(key)?value.replace(/^ /,''):value.trim());
      }
    }
    let sep='';
    for(const block of raw.split(/([,，\n])/)){
      if(block===','||block==='，'||block==='\n'){sep+=block;continue;}
      const m=/^\s*([^:：]+)([:：])([\s\S]*)$/.exec(block);
      if(!block)continue;
      const standard=m&&canonicalFields.get(label(m[1]));
      if(m&&m[1].trim()&&(key===null||standard||/\s$/.test(m[1])||m[2]==='：')){
        flush();key=standard||m[1].trim();parts=[m[3]];
      }else if(key!=null)parts.push(sep,block);
      sep='';
    }
    flush();
    return result;
  }

  function compare(key,before,after,initial){
    const kind=fieldKinds.get(key)||'other';
    const amount=['budget','bid','placement'].includes(kind);
    const a=amount&&!missing(before)?decimal(before,kind):null;
    const b=amount&&!missing(after)?decimal(after,kind):null;
    const fromDefault=kind==='bid'&&before==='广告组默认竞价'&&b!=null;
    const toDefault=kind==='bid'&&after==='广告组默认竞价'&&a!=null;
    const numeric=a!=null&&b!=null&&a.endsWith('%')===b.endsWith('%');
    let state;
    if(initial&&after!=null)state='initial';
    else if(before==null)state='after_only';
    else if(after==null)state='before_only';
    else if(!wordKeys.includes(key)&&(missing(before)||missing(after)))
      state=missing(before)&&missing(after)?'unknown':missing(before)?'after_only':'before_only';
    else if(numeric)state=a===b?'same':'change';
    else if(fromDefault||toDefault)state='change';
    else if(kind==='bid'&&before===after&&before==='广告组默认竞价')state='same';
    else if(amount)state='unknown';
    else state=before===after?'same':'change';
    return {key,before,after,kind,state,fromDefault,toDefault,numeric};
  }
  function pair(before,after,initial){
    const fields=[];
    for(const key of new Set([...before.keys(),...after.keys()])){
      const lhs=before.get(key)||[],rhs=after.get(key)||[];
      for(let i=0;i<Math.max(lhs.length,rhs.length);i++)
        fields.push({...compare(key,lhs[i]??null,rhs[i]??null,initial),occurrence:i+1});
    }
    return fields;
  }

  function negative(r,before,after){
    if(!/(?:否定|否词)/.test(r.object))return null;
    const action=r.type==='新增'?'add':
      (r.type==='归档'||(after.get('状态')?.includes('归档')&&!before.get('状态')?.includes('归档')))?'archive':
      (['删除','移除'].includes(r.type)||after.get('状态')?.includes('删除'))?'remove':'other';
    const order=action==='add'?[['after',after]]:[['before',before],['after',after]];
    function exact(keys){
      for(const [side,fields] of order){
        const values=keys.flatMap(k=>fields.get(k)||[]).filter(v=>v!=='');
        if(values.length)return new Set(values).size===1?[values[0],side]:[null,'ambiguous'];
      }
      return [null,null];
    }
    const kind=/(?:关键词|否词)/.test(r.object)?'keyword':/(?:商品|投放|定向|ASIN)/i.test(r.object)?'target':'unknown';
    let [text,textSource]=exact(wordKeys);
    if(!textSource&&!missing(r.detail)&&/(?:关键词|否词)/.test(r.object)){
      text=r.detail;textSource='detail';
    }
    const [match,matchSource]=exact(['匹配方式','匹配类型']);
    return {action,kind,text,match:missing(match)?null:match,textSource,matchSource};
  }
  const successOf=outcome=>/^(?:SUCCESS|成功)$/i.test(outcome)?true:
    /^(?:FAIL(?:ED|URE)?|失败)$/i.test(outcome)?false:null;
  function levelOf(r){
    if(r.object.includes('广告组合'))return 'portfolio';
    if(r.object.includes('广告活动'))return 'campaign';
    if(r.object.includes('广告组')||r.group)return 'group';
    return 'unknown';
  }
  function statistics(items){
    const days=new Set(),campaigns=new Set(),groups=new Set(),words=new Set();
    const stats={rows:items.length,success:0,failed:0,unknown:0,duplicates:0,counted:0,
      days:0,first:null,last:null,scheduledBudget:0,scheduledChanged:0,scheduledSame:0,scheduledUnknown:0,
      budgetChanges:0,bidChanges:0,numericBidChanges:0,defaultBidChanges:0,scheduledBidChanges:0,
      placementChanges:0,placementOneSided:0,paused:0,enabled:0,negativeAdds:0,negativePhrase:0,
      negativeExact:0,negativeArchives:0,negativeRemovals:0,negativeTargetAdds:0,
      negativeTargetArchives:0,negativeTargetRemovals:0,bySource:Object.create(null)};
    let firstKey,lastKey;
    for(const r of items){
      days.add(r.day);
      if(r.campaign)campaigns.add(r.campaign);
      if(r.group&&r.campaign)groups.add(JSON.stringify([r.campaign,r.group]));
      const order=r.day+' '+r.at.split(/[ T]/)[1].replace(/^(\d):/,'0$1:');
      if(!stats.first||order<firstKey){firstKey=order;stats.first=r.at;}
      if(!stats.last||order>lastKey){lastKey=order;stats.last=r.at;}
      stats[r.success===null?'unknown':r.success?'success':'failed']++;
      stats.bySource[r.source]=(stats.bySource[r.source]||0)+1;
      if(r.duplicate)stats.duplicates++;
      if(!r.counted)continue;
      stats.counted++;
      if(r.scheduled){
        const budgets=r.fields.filter(f=>f.kind==='budget'&&f.state!=='initial');
        if(budgets.length){
          stats.scheduledBudget++;
          if(budgets.some(f=>f.state==='change'))stats.scheduledChanged++;
          else if(budgets.every(f=>f.state==='same'))stats.scheduledSame++;
          else stats.scheduledUnknown++;
        }
      }
      for(const f of r.fields){
        if(f.kind==='placement'&&['before_only','after_only'].includes(f.state))stats.placementOneSided++;
        if(f.state!=='change')continue;
        if(f.kind==='budget')stats.budgetChanges++;
        if(f.kind==='placement')stats.placementChanges++;
        if(f.kind==='bid'){
          stats.bidChanges++;
          if(f.numeric)stats.numericBidChanges++;
          if(f.fromDefault||f.toDefault)stats.defaultBidChanges++;
          if(r.scheduled)stats.scheduledBidChanges++;
        }
        if(f.kind==='status'&&f.before==='启用'&&f.after==='暂停')stats.paused++;
        if(f.kind==='status'&&f.before==='暂停'&&f.after==='启用')stats.enabled++;
      }
      if(r.negative?.kind==='target'){
        if(r.negative.action==='add')stats.negativeTargetAdds++;
        if(r.negative.action==='archive')stats.negativeTargetArchives++;
        if(r.negative.action==='remove')stats.negativeTargetRemovals++;
      }
      if(r.negative?.kind!=='keyword')continue;
      if(r.negative.action==='add'){
        stats.negativeAdds++;
        if(r.negative.text)words.add(r.negative.text);
        if(r.negative.match==='否定精准')stats.negativeExact++;
        if(r.negative.match==='否定词组')stats.negativePhrase++;
      }
      if(r.negative.action==='archive')stats.negativeArchives++;
      if(r.negative.action==='remove')stats.negativeRemovals++;
    }
    return {...stats,days:days.size,campaigns:campaigns.size,groups:groups.size,negativeWords:words.size};
  }

  function parse(book){
    const rows=book?.rows,lines=book?.rowNumbers;
    if(!Array.isArray(rows)||!rows.length||!Array.isArray(lines)||lines.length!==rows.length||
       rows.some((row,i)=>!Array.isArray(row)||row.some(v=>typeof v!=='string')||
         !Number.isSafeInteger(lines[i])||lines[i]<=0||i>0&&lines[i]<=lines[i-1]))
      throw Error('操作日志的原始行号或单元格不完整。');
    const {map,index}=findHeader(rows),items=[],seen=new Map();
    for(let i=index+1;i<rows.length;i++){
      const row=rows[i],line=lines[i];
      if(!row.some(x=>x.trim()))continue;
      const cell=k=>row[map[k]]??'';
      const at=cell('at').trim();
      const r={line,at,day:businessDay(at,line)};
      for(const k of Object.keys(headers))r[k]=cell(k);
      for(const k of ['source','type','outcome','object'])r[k]=r[k].trim();
      r.channel=/^(SP|SBV|SB|SD)(?=\s|广告|关键词|商品|自动|否定|$)/i.exec(r.object)?.[1].toUpperCase()||null;
      r.level=levelOf(r);
      r.success=successOf(r.outcome);
      const fingerprint=JSON.stringify(row);
      r.duplicateOf=seen.get(fingerprint)??null;
      r.duplicate=r.duplicateOf!==null;
      if(!r.duplicate)seen.set(fingerprint,line);
      r.counted=r.success===true&&!r.duplicate;
      const before=splitFields(r.before),after=splitFields(r.after);
      r.fields=pair(before,after,r.type==='新增');
      r.negative=negative(r,before,after);
      r.scheduled=r.source==='分时策略';
      items.push(r);
    }
    if(!items.length)throw Error('操作日志没有数据行。');
    return {items,stats:statistics(items),timeLabel:rows[index][map.at],headerLine:lines[index]};
  }
  window.PilotSourceOps=Object.freeze({parse});
})();
