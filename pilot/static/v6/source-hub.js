/* PG evidence in the existing PC reconciliation workbench. No file upload or mutations. */
(() => {
  'use strict';
  const tabs={performance:'已入库产品对账',operations:'导出操作日志',execution:'操作时间轴',timing:'分时模板',terms:'搜索词日报',single:'原单日工具'};
  const present=v=>v!=null&&v!=='';
  const show=v=>present(v)?String(v):'—';
  const count=n=>Number.isSafeInteger(n)?n.toLocaleString('en-US'):'—';
  const stamp=s=>s?String(s).replace('T',' ').slice(0,19):'未提供';
  const shown=(v,k)=>{
    if(!present(v))return '—';
    const number=String(v).replace(/\B(?=(?:\d{3})+(?:\.|$))/g,',');
    if(k==='acos'||k==='tacos')return number+'%';
    if(k==='roas')return number;
    return ['amount','ad_sales_amount','spend'].includes(k)?'$'+number:number;
  };
  function el(tag,cls,...children){
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    for(const x of children.flat())if(x!==null&&x!==undefined&&x!==false)node.append(typeof x==='number'?String(x):x);
    return node;
  }
  const div=(cls,...xs)=>el('div',cls,...xs);
  const line=(...xs)=>div('lsh-line',...xs);
  const sub=(...xs)=>div('lsh-sub',...xs);
  const b=(...xs)=>el('strong','',...xs);
  const space=()=>div('lsh-space');
  const tag=(label,tone='')=>el('span','ry-tag '+tone,label);
  const note=(msg,warn)=>div('lsh-note'+(warn?' lsh-warning':''),msg);
  const key=(node,name)=>{node.setAttribute('data-hub',name);return node;};
  const check=(ok,message='证据内容与当前版本不一致，已停止显示。')=>{if(!ok)throw Error(message);};
  function button(id,text,run,cls=''){
    const n=key(el('button','ry-btn '+cls,text),id);
    n.type='button';n.onclick=run;return n;
  }
  function input(id,title,type='search'){
    const n=key(el('input'),id);
    n.type=type;n.placeholder=title;n.setAttribute('aria-label',title);
    n.maxLength=160;return n;
  }
  function choice(id,title,values,selected=''){
    const n=key(el('select'),id);
    n.setAttribute('aria-label',title);
    for(const [v,label] of values){
      const o=el('option','',label);o.value=v;n.append(o);
    }
    n.value=selected;return n;
  }
  function grid(labels,rows,cls=''){
    const head=el('thead','',el('tr','',labels.map(x=>el('th','',x))));
    const body=el('tbody','',rows.map(row=>el('tr','',row.map(v=>el('td','',v??'—')))));
    return div('ry-scroll lsh-scroll '+cls,el('table','ry-grid',head,body));
  }
  const tile=(title,value,tip)=>div('lsh-tile',sub(title),b(value),sub(tip));
  const details=(title,...xs)=>el('details','lsh-details',el('summary','',title),...xs);
  const group=(...xs)=>div('lsh-tiles',...xs);

  function localList(title,records,columns,cells,searchable,hint,filters=[]){
    const find=input('search',hint), region=key(div('lsh-records'),'records');
    const tools=line(b(title),space(),...filters.map(f=>f.node),find);
    let page=1;
    const size=25;
    function render(){
      const term=find.value.trim().toLowerCase();
      const matches=records.filter(r=>filters.every(f=>!f.node.value||f.match(r,f.node.value))&&
        (!term||searchable(r).some(value=>String(value??'').toLowerCase().includes(term))));
      const pages=Math.max(1,Math.ceil(matches.length/size));
      const prev=button('prev','上一页',()=>{if(page>1){page--;render();}});
      const next=button('next','下一页',()=>{if(page<pages){page++;render();}});
      prev.disabled=page<=1;next.disabled=page>=pages;
      const clear=button('reset','清除筛选',()=>{
        find.value='';for(const f of filters)f.node.value='';page=1;render();
      },'link');
      const pager=line(sub('共 ',count(matches.length),' 条 · 筛选只影响下表'),clear,space(),prev,
        key(el('span','',page+' / '+pages),'page'),next);
      const visible=matches.slice((page-1)*size,page*size);
      region.replaceChildren(pager,visible.length?grid(columns,visible.map(cells)) : note('当前筛选没有匹配记录。'));
    }
    find.oninput=()=>{page=1;render();};
    for(const f of filters)f.node.onchange=()=>{page=1;render();};
    render();return div('lsh-list',tools,region);
  }

  function sourceTitle(data){
    return div('lsh-title',
      line(b(data.first_day+' 至 '+data.last_day),tag('独立导出','blue'),
        data.imported_after_release&&tag('发布后导入','warn'),space(),
        sub('文件 ',data.file_sha256.slice(0,12),'…　',count(data.row_count),' 行')),
      sub('原表按自身日期读取。美西导入 ',stamp(data.imported_at),'，经营版本 #',data.release_id,
          ' 发布于 ',stamp(data.published_at),'。导入时间不代表源数据的更新时间。',
          data.source_count>1?' 此类共 '+count(data.source_count)+' 份，当前为最近导入的一份。':''));
  }
  function sourceCheck(data,kind){
    check(data.independent_external===true&&data.kind===kind);
    if(data.status==='not_installed')return note('此库尚未安装外部原表读取功能。',true);
    if(data.status==='unavailable')return note('该店铺还没有可用的'+(kind==='operations'?'广告操作日志':'产品表现原表')+'。',true);
    const book=data.book;
    check(data.status==='ready'&&book&&Array.isArray(book.rows)&&book.rows.length===data.row_count+1&&
      book.rowNumbers?.length===book.rows.length&&book.rowNumbers[0]===1&&book.rowNumbers.every((n,i)=>
        Number.isSafeInteger(n)&&n>=1&&(!i||n>book.rowNumbers[i-1]))&&
      data.row_count>0&&data.first_day<=data.last_day&&/^[\da-f]{64}$/.test(data.file_sha256));
    return null;
  }

  function perfTable(q,report){
    const p=window.PilotSourcePeriod;
    const metricKeys=['amount','spend','ad_sales_amount','acos','tacos','roas'];
    const records=report?report.rows:q.rows;
    const day=input('day','筛选业务日','date');day.min=q.start;day.max=q.end;
    const status=choice('filter','产品核对状态',[
      ['','全部状态'],['diff','指标差异'],['sku','MSKU 差异'],['parent','父体差异'],
      ['unknown','未提供或未匹配'],['precision','仅精度不同'],['zero','双零销售且有花费']]);
    const byType=(r,k)=>k==='diff'?r.delta>0:k==='sku'?r.issues.some(i=>i.type==='sku'):
      k==='parent'?r.issues.some(i=>i.type==='parent'):k==='unknown'?!r.covered||r.unknown>0:
      k==='precision'?r.issues.some(i=>i.type==='precision'):r.values?.spend>0n&&r.values.amount===0n&&r.values.ad_sales_amount===0n;
    const cells=r=>{
      const state=!report?'仅原表':!r.covered?'未匹配':r.delta?'指标有差异':r.unknown?'存在缺值':
        r.issues.length?'有待核项':r.verified+' / '+q.keys.length+' 一致';
      const badge=tag(state,!report||!r.covered||r.issues?.length?'warn':'blue');
      const preview=k=>!report?show(r.cells[q.map[k]]):!r.covered?'—':shown(p.sampleValue(r.values[k],k),k);
      const issues=(r.issues||[]).map(i=>div('lsh-issue',b(p.names[i.key]||i.key),
        sub(i.type==='precision'?'展示相同，原值精度不同。':'',
            i.type==='missing'?'':'文件 '+show(i.actual)+' / 系统 '+show(i.expected),
            i.why?' '+i.why:'')));
      const trace=!report?sub('仅查看导出值。'):r.covered?sub('美西接收 ',stamp(r.at),' · 原包第 ',r.page,' 页 ',r.ordinal,' 行'):null;
      return [r.line,r.day,div('',b(r.id),sub('导出第 ',r.line,' 行')),...metricKeys.map(preview),
              details(badge,trace,issues)];
    };
    const filters=[{node:day,match:(r,v)=>r.day===v}];
    if(report)filters.unshift({node:status,match:byType});
    return localList('子体逐日记录',records,['源行','业务日','子 ASIN','总销售额','广告花费','广告销售额','ACOS','TACOS','ROAS','展开核对'],
      cells,r=>[r.id,r.day,r.line,...(r.msku?.file||[]),...(r.msku?.system||[])],'查子 ASIN、日期或行号',filters);
  }

  function comparison(q,report){
    const p=window.PilotSourcePeriod;
    const cols=['amount','spend','ad_sales_amount','acos','tacos','roas'];
    const rolls=[];
    for(const [side,label] of [['values','导出明细'],['system','系统参照']]){
      const numbers=p.rollup(report.rows,side,report.complete);
      if(numbers)rolls.push([label,...cols.map(k=>shown(numbers[k],k))]);
    }
    const exact=report.exact&&!report.skuRows&&!report.parents;
    const summary=group(
      tile('文件范围',count(q.ids.length)+' 个子体',count(q.days.length)+' 天 · '+count(q.rows.length)+' 行'),
      tile('指标展示值一致',count(report.same)+' / '+count(report.count),'差异 '+count(report.diff)+' · 缺值 '+count(report.unknown)+' · 精度不同 '+count(report.precision)),
      tile('MSKU 有差异',count(report.skuRows)+' 行','仅系统 '+count(report.skuOnlyDb.size)+' 个关联 · 仅文件 '+count(report.skuOnlyFile.size)+' 个关联'),
      tile('双零销售且有花费',count(report.zeros)+' 行','仅比已匹配行 · 父体不同 '+count(report.parents)+' 行'));
    const gaps=q.missing?details('文件缺少 '+count(q.missing)+' 个子体日组合',
      sub('最多列出前 1,000 项，未出现的行不补零。'),grid(['日期','子 ASIN'],q.gaps.map(x=>[x.day,x.id]))):null;
    return div('lsh-section',summary,
      line(tag(!report.complete?'范围未核齐':exact?'已提供指标与归属一致':report.exact?'数值一致，归属待核':'有待核项',exact?'blue':'warn'),
        sub('仅比较文件中的商品，已匹配 ',count(report.checked),' / ',count(q.rows.length),' 行 · ',q.keys.length,' 项指标。',
            '不与全店数据相加。')),
      !report.allFields&&note('文件没有提供全部 22 项指标。',true),
      report.skuRows>0&&note('MSKU 单独核对，一条子体日不按 SKU 拆分金额。仅系统关联中带删除标记 '+
        count(report.deleted.size)+' 个，删除状态缺失 '+count(report.unlinked.size)+' 个。'),
      gaps,
      rolls.length?grid(['范围','总销售额','广告花费','广告销售额','ACOS','TACOS','ROAS'],rolls,'lsh-sums'):
        note('存在未覆盖的子体日。保留逐行结果，暂不计算期间合计。',true),
      sub('金额单位 USD。单行比率按来源直返，汇总以同一范围的原始金额相除。未返回的值显示为 —。'),
      perfTable(q,report));
  }

  const paired=(r,kind)=>r.fields.some(f=>f.kind===kind&&f.state==='change');
  function operations(data){
    const {items,stats:s,timeLabel}=window.PilotSourceOps.parse(data.book);
    check(s.rows===data.row_count&&s.first.slice(0,10)===data.first_day&&s.last.slice(0,10)===data.last_day);
    const sources=choice('source','操作来源',[['','全部来源'],...Object.keys(s.bySource).map(name=>[name,name||'来源未填'])]);
    const day=input('day','操作日期','date');day.min=data.first_day;day.max=data.last_day;
    const options=[
      ['scheduled','分时预算',r=>r.scheduled&&r.fields.some(f=>f.kind==='budget'&&f.state!=='initial')],
      ['budget','分时预算有变化',r=>r.scheduled&&paired(r,'budget')],
      ['unchanged','分时预算未变',r=>r.scheduled&&r.fields.some(f=>f.kind==='budget'&&f.state==='same')&&!paired(r,'budget')],
      ['bid','竞价变化',r=>paired(r,'bid')],['default','默认竞价切换',r=>r.fields.some(f=>f.fromDefault||f.toDefault)],
      ['placement','广告位变化',r=>paired(r,'placement')],['state','启停或归档',r=>paired(r,'status')],
      ['negative','否定词新增',r=>r.negative?.kind==='keyword'&&r.negative.action==='add'],
      ['archive','归档或移除否定词',r=>r.negative?.kind==='keyword'&&['archive','remove'].includes(r.negative.action)],
      ['initial','有创建初值',r=>r.fields.some(f=>f.state==='initial')],
      ['partial','含单侧字段',r=>r.fields.some(f=>['before_only','after_only','unknown'].includes(f.state))],
      ['excluded','重复、失败或未知',r=>!r.counted]
    ];
    const filter=choice('filter','变更类型',[['','全部操作'],...options.map(([k,name])=>[k,name])]);
    const state={change:'变更',same:'未变',initial:'初值',before_only:'仅原值',after_only:'仅新值',unknown:'待核'};
    const brief=f=>f.key+' · '+(state[f.state]||'未识别');
    const cell=(r)=>{
      const negative=r.negative;
      const main=r.fields.find(f=>f.state==='change')||r.fields[0];
      const label=negative?'否定记录 · '+(negative.match||'匹配方式待核'):main?brief(main):'原始记录';
      const info=details(label,
        negative&&sub('原词或对象　',show(negative.text),' · 匹配方式 ',show(negative.match)),
        r.fields.map(f=>div('lsh-issue',b(brief(f),' / ',f.occurrence),
          sub(show(f.before),' → ',show(f.after),f.fromDefault||f.toDefault?'（默认竞价切换，金额差未知）':''))),
        div('lsh-issue',sub('操作前　',show(r.before)),sub('操作后　',show(r.after))));
      return [r.line,r.at,div('',b(r.source||'未标明'),sub(r.type||'—')),
        div('lsh-wrap',b(show(r.campaign)),sub('组 ',show(r.group))),
        div('lsh-wrap',r.object,sub(show(r.detail))),
        div('lsh-wrap',info,main&&!negative&&sub(show(main.before),' → ',show(main.after))),
        tag(r.duplicate?'重复行':r.success===true?'执行成功':r.success===false?'执行失败':'结果待核',r.counted?'blue':'warn')];
    };
    return div('lsh-section',group(
      tile('原始记录',count(s.rows)+' 条','成功 '+count(s.success)+' · 失败 '+count(s.failed)+' · 未知 '+count(s.unknown)),
      tile('分时预算执行',count(s.scheduledBudget)+' 次','变动 '+count(s.scheduledChanged)+' · 未变 '+count(s.scheduledSame)+' · 待核 '+count(s.scheduledUnknown)),
      tile('竞价设置变化',count(s.bidChanges)+' 项','金额可比 '+count(s.numericBidChanges)+' · 默认切换 '+count(s.defaultBidChanges)),
      tile('新增否定词',count(s.negativeAdds)+' 条','词组 '+count(s.negativePhrase)+' · 精准 '+count(s.negativeExact)+' · 归档 '+count(s.negativeArchives))),
      note('保留原表“'+timeLabel+'”标签，未推断时区偏移或规则生效时长。动作仅统计成功且去重后的记录，同一行可含多个字段。'),
      line(sub('广告位变更 ',count(s.placementChanges),' 项 · 暂停 ',count(s.paused),' 项 · 重新启用 ',count(s.enabled),
        ' 项 · 分时来源竞价变更 ',count(s.scheduledBidChanges),' 项 · 完全重复 ',count(s.duplicates),' 行')),
      localList('操作记录',items,['源行',timeLabel,'来源 / 动作','活动 / 广告组','对象 / 详情','展开前后值','结果'],cell,
        r=>[r.line,r.campaign,r.group,r.object,r.detail,r.negative?.text,r.negative?.match,r.before,r.after,r.portfolio],
        '查活动、广告组、否定词或行号',[
          {node:sources,match:(r,k)=>r.source===k},
          {node:filter,match:(r,k)=>(k==='excluded'||r.counted)&&options.find(x=>x[0]===k)[2](r)},
          {node:day,match:(r,k)=>r.day===k}
        ]));
  }

  function timing(data){
    const reason={missing_source_schema:'当前库未提供活动策略快照。',timing_not_collected:'没有可用的分时策略采集回执。',
      invalid_timing_receipt:'分时策略回执未通过完整性核验，暂不采用。'};
    if(data.status==='unavailable')return note(reason[data.reason]||'当前范围没有可用的分时模板证据。',true);
    check(['ready','partial','empty','no_record'].includes(data.status)&&Array.isArray(data.items)&&
      data.items.length===data.template_count&&data.campaign_count>=0&&data.report_start<=data.report_end&&data.observed_at);
    const cards=group(
      tile('筛选范围活动',count(data.campaign_count),'本次回执共 '+count(data.reported_campaigns)+' 个活动'),
      tile('关联模板',count(data.template_count),'按模板身份去重，不按名称合并'),
      tile('缺少模板明细',count(data.campaigns_without_template),'不能推断这些活动没有策略'),
      tile('各广告类型活动数','SP '+count(data.ad_type_counts?.SP)+'　SB '+count(data.ad_type_counts?.SB),
        'SD '+count(data.ad_type_counts?.SD)));
    const cells=x=>{
      const values=x.base_values||[];
      const base=x.base_value!=null?x.base_value:values.length?'已见 '+count(values.length)+' 种值':'未提供';
      const conflicts=x.conflicting_fields||[];
      const more=details('查看基准与代码',
        values.map(v=>sub('基准值 ',show(v.value),' · ',count(v.campaign_count),' 个活动')),
        sub('基准值未确认 ',count(x.unknown_base_campaigns),' 个活动'),
        sub('状态 ',show(x.status),' · 有效标记 ',show(x.is_valid),' · 类型 ',show(x.template_type)),
        sub('基准类型 ',show(x.base_value_type),' · 范围类型 ',show(x.range_type),' · 基准策略 ',show(x.base_strategy)),
        conflicts.length>0&&sub('值不一致的字段　',conflicts.join('、')));
      return [div('lsh-wrap',b(x.name||'名称未提供'),conflicts.length>0&&tag('字段冲突','warn')),
        x.ad_types.join(' / '),count(x.campaign_count),show(x.timezone),
        div('',show(x.start_date),sub('至 ',show(x.end_date))),div('',base,sub('未确认 ',count(x.unknown_base_campaigns))),more];
    };
    const body=data.items.length?localList('模板关联',data.items,
      ['模板名称','广告类型','活动数','模板时区','生效起止（源值）','基准值','原始枚举'],cells,
      x=>[x.name,x.timezone,...x.ad_types],'查模板名称、时区或广告类型'):
      note(data.status==='empty'?'该次回执为空。':data.status==='no_record'?'所选范围未返回匹配活动。':'已见活动，尚未取得关联模板明细。',true);
    return div('lsh-section',
      line(b('独立配置快照'),tag(data.after_release?'发布后采集':'采集时点',data.after_release?'warn':'blue'),
        sub('报表日期 ',data.report_start,' 至 ',data.report_end,' · 美西接收 ',stamp(data.observed_at))),
      cards,note('活动关联仅代表快照时点。每个活动可关联多个模板，不能跨模板相加。模板代码保留源值，未提供的排期、调幅、上限、下限和回调保持未知。'),
      data.status==='partial'&&note('部分活动缺少模板详情，下表仅列已核实的关联。',true),body);
  }

  function mount(target,opts){
    let ticket=0,mode=Object.hasOwn(tabs,opts.initial)?opts.initial:'performance',adType='ALL',campaign='';
    if(opts.separateViews&&(mode==='terms'||mode==='execution'))mode='performance';
    let historyStart='',historyEnd='';
    const bar=div('lsh-nav'),body=key(div('lsh-body'),'body'),buttons={};
    const hub=div('lsh',bar,body);
    body.setAttribute('aria-live','polite');
    target.replaceChildren(hub);
    for(const [k,label] of Object.entries(tabs)){
      if(opts.separateViews&&(k==='terms'||k==='execution'))continue;
      const btn=button(k,label,()=>open(k));
      buttons[k]=btn;
      bar.append(btn);
    }
    bar.append(space(),sub('版本 #',opts.release,' · 美国站'));
    function fresh(n){
      return n===ticket&&hub.isConnected&&target.isConnected&&(!opts.current||opts.current());
    }
    async function request(n,path,args){
      check(fresh(n));
      const data=await opts.request(path,args);
      check(fresh(n)&&data&&data.store_id===opts.store&&data.release_id===opts.release&&data.stage===opts.stage);
      return data;
    }
    async function open(k){
      if(!fresh(ticket))return;
      const n=++ticket;
      mode=k;
      opts.selected?.(mode);
      for(const [id,btn] of Object.entries(buttons)){
        btn.setAttribute('aria-pressed',String(id===mode));
        btn.className='ry-btn'+(id===mode?' active':'');
      }
      const active=()=>fresh(n);
      const panel=div('lsh-section');
      if((k==='timing'||k==='execution') && window.PilotAdPulse){
        const pulse=div('lsh-ad-pulse');
        body.replaceChildren(pulse,panel);
        // Slow or unavailable health data must never hide verified historical evidence.
        window.PilotAdPulse.mount(pulse,{...opts,current:active,
          reloadData:()=>active()?open(k):undefined}).catch(()=>{});
      }else body.replaceChildren(panel);
      body.setAttribute('aria-busy','true');
      try{
        if(k==='terms'){
          await window.PilotTermReport.mount(panel,{...opts,current:active});
          return;
        }
        if(k==='execution'){
          const from=input('log-from','美西开始日期','date'),to=input('log-to','美西结束日期','date');
          from.value=historyStart;to.value=historyEnd;
          const hint=key(sub(''),'log-error');
          const apply=()=>{
            if(!active())return;
            const a=from.value,b=to.value;
            const valid=x=>/^\d{4}-\d\d-\d\d$/.test(x)&&Number.isFinite(Date.parse(x))&&
                new Date(x).toISOString().slice(0,10)===x;
            if(!valid(a)||!valid(b)||a>b||Date.parse(b)-Date.parse(a)>365*86400000){
              hint.textContent='请选择起止日期，最多查询 366 天。';
              return;
            }
            historyStart=a;historyEnd=b;
            return open(k);
          };
          const all=()=>{if(active()){historyStart='';historyEnd='';return open(k);}};
          const box=div('lsh-section');
          panel.append(line(b('美西操作日期'),from,sub('至'),to,
            button('log-query','查询',apply),button('log-reset','全部日期',all,'link'),hint),box);
          const scope=historyStart?{start_date:historyStart,end_date:historyEnd}:{};
          await window.PilotExecution.mount(box,{...opts,current:active,
            request:async (path,args)=>{
              const data=await request(n,path,{...args,...scope});
              check((data.start_date||'')===historyStart && (data.end_date||'')===historyEnd);
              return data;
            }},scope);
          return;
        }
        if(k==='single'){
          window.PilotSourceReview.mount(panel,{...opts,current:active});
          return;
        }
        if(k==='timing'){
          const selector=choice('ad-type','广告类型',[['ALL','全部广告类型'],['SP','SP'],['SB','SB'],['SD','SD']],adType);
          const id=input('campaign','按活动 ID 筛选');
          id.value=campaign;
          const controls=el('form','lsh-line',b('分时模板'),space(),selector,id,el('button','ry-btn','查询'),
            button('timing-reset','重置',()=>{adType='ALL';campaign='';open(k);},'link'));
          const feedback=div('lsh-sub','正在读取独立模板快照…');
          panel.append(controls,feedback);
          const problem=div('lsh-sub');
          controls.append(problem);
          const apply=()=>{
            if(!active())return;
            const value=id.value.trim();
            if(value&&!/^[1-9][0-9]{0,30}$/.test(value)){
              problem.textContent='活动 ID 需为不带前导零的正整数。';
              return;
            }
            campaign=value;adType=selector.value;open(k);
          };
          controls.onsubmit=event=>{event.preventDefault();apply();};
          selector.onchange=apply;
          const data=await request(n,'ads/timing-evidence',{ad_type:adType,...(campaign?{campaign_id:campaign}:{})});
          if(!active())return;
          check(data.basis==='independent_snapshot'&&data.historical_metrics===false&&data.ad_type===adType&&
            (data.campaign_id??'')===campaign);
          feedback.replaceChildren(timing(data));
          return;
        }
        panel.append(sub('正在读取已入库的领星原表…'));
        const data=await request(n,'audit/merchant-archive',{kind:k});
        if(!active())return;
        const unavailable=sourceCheck(data,k);
        if(unavailable){
          panel.replaceChildren(unavailable,button('retry','重新读取',()=>open(k)));
          return;
        }
        panel.replaceChildren(sourceTitle(data));
        if(k==='operations'){
          panel.append(operations(data));
          return;
        }
        const p=window.PilotSourcePeriod,query=p.prepare(data.book);
        check(query.start===data.first_day&&query.end===data.last_day&&query.rows.length+query.placeholders===data.row_count);
        if(query.start<opts.first||query.end>opts.last){
          panel.append(note('原表区间超出本版已闭日范围（'+opts.first+' 至 '+opts.last+'）。仅展示原表，请切换到覆盖完整区间的版本再核对。',true),perfTable(query,null));
          return;
        }
        const progress=sub('正在核实本版每日批次及子体目录…');
        panel.append(progress);
        try {
          const result=await p.read(query,{...opts,active,request:params=>request(n,'audit/merchant-period',params),
            progress:(i,total)=>{if(active())progress.textContent='正在核对参照明细，第 '+i+' / '+total+' 批…';}});
          if(!active())return;
          const report=p.compare(query,result);
          panel.replaceChildren(sourceTitle(data),comparison(query,report));
        }catch(e){
          if(!active())return;
          panel.replaceChildren(sourceTitle(data),note((e.message||'系统参照暂不可用。')+' 当前只显示外部原表，未计算差异。',true),
            line(button('retry','重新核对',()=>open(k))),perfTable(query,null));
        }
      }catch(e){
        if(active()){
          const msg=note(e.message||'读取失败，请重新核对当前版本。',true);
          msg.setAttribute('role','alert');
          panel.replaceChildren(msg,line(button('retry','重新读取',()=>open(k))));
        }
      }finally{
        if(active())body.removeAttribute('aria-busy');
      }
    }
    return open(mode);
  }
  window.PilotSourceHub=Object.freeze({mount});
})();
