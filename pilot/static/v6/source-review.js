/* PC only. File objects and their contents never enter a request or persistent browser storage. */
(() => {
  'use strict';
  const model=window.PilotSourceMatch;
  const h=(tag,cls,...kids)=>{
    const e=document.createElement(tag);
    if(cls)e.className=cls;
    e.append(...kids.flat().filter(x=>x!==null&&x!==undefined&&x!==false));
    return e;
  };
  const div=(cls,...xs)=>h('div',cls,...xs);
  const text=(...xs)=>h('span','',...xs);
  const sub=(...xs)=>h('div','lxr-sub',...xs);
  const bold=(...xs)=>h('strong','',...xs);
  const pick=(role,e)=>{e.dataset.src=role;return e};
  const count=x=>Number(x).toLocaleString('en-US');
  const button=(key,label,fn,cls='')=>{
    const b=pick(key,h('button','ry-btn '+cls,label));b.type='button';b.onclick=fn;return b;
  };
  const tag=(label,tone='')=>h('span','ry-tag '+tone,label);
  const choice=(key,label,values,initial,change)=>{
    const el=pick(key,h('select'));
    el.setAttribute('aria-label',label);
    for(const [value,title] of values)el.add(new Option(title,String(value)));
    el.value=String(initial??'');
    el.onchange=()=>change(el.value);
    return el;
  };
  const note=(...xs)=>div('lxr-note',...xs);
  const table=(headers,rows)=>div('ry-scroll',h('table','ry-grid',h('thead','',h('tr','',headers.map(t=>h('th','',t)))),
    h('tbody','',rows.map(r=>h('tr','',r.map(v=>h('td','',v??'—')))))));
  const stamp=iso=>iso?iso.slice(0,19).replace('T',' '):'未提供';
  const unit=k=>['acos','tacos'].includes(k)?'%':'';
  function show(k,v,delta=false) {
    if(v==null)return '—';
    const m=/^(-?)(\d+)(?:\.(\d+))?$/.exec(String(v));
    if(!m||!model.metrics.includes(k))return String(v);
    const sign=m[1]?'−':delta&&/[1-9]/.test(String(v))?'+':'';
    return sign+(['amount','spend','ad_sales_amount'].includes(k)?'$':'')+m[2].replace(/\B(?=(\d{3})+(?!\d))/g,',')+
      (m[3]?'.'+m[3]:'')+(delta&&unit(k)==='%'?' 个百分点':unit(k));
  }
  const safeCsv=x=>{
    let s=String(x??'');
    if(/^[\s\u0000-\u001f]*[=+@-]/.test(s)&&!(/^-?\d+(\.\d+)?$/.test(s)))s="'"+s;
    return '"'+s.replaceAll('"','""')+'"';
  };
  function download(lines,name){
    const content=lines.map(line=>line.map(safeCsv).join(',')).join('\r\n')+'\r\n';
    const url=URL.createObjectURL(new Blob(['\ufeff',content],{type:'text/csv;charset=utf-8'}));
    const a=document.createElement('a');a.href=url;a.download=name;a.click();
    setTimeout(()=>URL.revokeObjectURL(url),10000);
  }
  const asInput=(id,type,label)=>{
    const v=pick(id,h('input'));v.type=type;v.setAttribute('aria-label',label);return v;
  };
  const fieldName=k=>model.labels[k]||k;
  function mount(target,opts){
    const day=asInput('day','date','美西业务日');
    day.min=opts.first;day.max=opts.last;
    day.value=opts.preferred>=day.min&&opts.preferred<=day.max?opts.preferred:opts.last;
    const file=asInput('file','file','领星原始文件');
    file.accept='.csv,.tsv,.xlsx';file.hidden=true;
    const control=div('lxr-line'),stage=div('lxr-stage');
    const notice=pick('notice',div('lxr-feedback'));notice.setAttribute('role','status');
    const result=pick('result',div('lxr-result'));
    const header=div('lxr-line',div('',h('h3','','领星导出对账'),sub('固定版本 #'+opts.release+' · 美国站 · USD · 全店 · 仅已日结的子 ASIN')),
      div('lxr-spacer'),text('美西业务日'),day);
    target.replaceChildren(div('lxr',header,file,control,stage,notice,result));
    let token=0,ref=null,book=null,activeFile=null,map={},head=0,units={},confirmed=false,exported='',trial=false;
    const valid=t=>token===t&&target.isConnected&&(!opts.current||opts.current());
    const feedback=(s,bad=false)=>{notice.className='lxr-feedback'+(bad?' lxr-error':'');notice.textContent=s;};
    function reset(keepRef=true){
      token++;book=null;activeFile=null;map={};units={};confirmed=false;exported='';trial=false;
      if(!keepRef)ref=null;
      file.value='';stage.replaceChildren();result.replaceChildren();feedback('');controls();
    }
    const prompt=()=>file.click();
    function controls(){
      const n=activeFile?activeFile.name:null;
      control.replaceChildren(...[
        ref?div('lxr-line',tag('系统参照已锁定','blue'),bold(count(ref.children)+' 个子体'),
          sub('接收于 '+stamp(ref.received_at)+' 美西 · 源更新时间 '+stamp(ref.source_updated_at))):
          sub('依据所选日的领星产品表现原包，比对全店子体和汇总金额。'),
        div('lxr-spacer'),n&&div('lxr-filename',n),trial&&tag('演练数据','warn'),
        (n||trial)&&button('clear','清除文件',()=>reset(true)),
        button('open',n||trial?'更换文件':'选择领星导出',prompt,'dark')].filter(Boolean));
      if(!book&&!activeFile&&!trial) {
        const area=pick('drop',div('lxr-drop',div('lxr-doc','↓'),bold('把领星「产品表现」原始文件拖到这里'),
          sub('XLSX、CSV 或 TSV · 仅在当前 PC 内存中读取，不上传或保存文件。'),
          sub('至少需包含子 ASIN、总销售额、广告花费、广告销售额。可再核对三率、订单、销量和点击。'),
          button('browse','浏览本机文件',prompt)));
        area.ondragover=e=>{e.preventDefault();area.classList.add('dragging')};
        area.ondragleave=()=>area.classList.remove('dragging');
        area.ondrop=e=>{
          e.preventDefault();area.classList.remove('dragging');
          const files=e.dataTransfer?.files;
          if(files?.length!==1)return feedback('每次请选择一份原始表格。',true);
          begin(files[0]);
        };
        stage.replaceChildren(area);
        if(opts.samples)stage.append(div('lxr-line',tag('试用样例'),sub('样例来自系统快照或故障演练，仅供体验。'),
          ...opts.samples.map(x=>button('sample-'+x.id,x.label,()=>begin(null,x)))));
      }
    }
    async function begin(input,sample=null,sheet=null) {
      const t=++token,when=day.value;
      result.replaceChildren();stage.replaceChildren();book=null;
      confirmed=false;exported='';units={};activeFile=input;trial=!!sample;
      controls();
      if(!when||!day.validity.valid){reset(false);return feedback('所选日期必须是本版已日结的美西业务日。',true);}
      try {
        feedback('正在读取本机表格和所选版本的原包依据…');
        const [basis,b]=await Promise.all([ref?.day===when?ref:opts.load(when),
          sample?sample.read():window.PilotSourceFile.read(input,sheet?{sheet}:{})]);
        if(!valid(t)||when!==day.value)return;
        if(basis.day!==when||basis.release_id!==opts.release||basis.store_id!==opts.store||basis.stage!==opts.stage)
          throw Error('日期、店铺或版本发生变化，请重新选择文件。');
        if(!b.rows.length)throw Error('未找到有效行。');
        ref=basis;book=b;head=model.detect(b.rows);map=model.candidates(b.rows[head]);
        feedback('');controls();mapping();
      }catch(e){if(valid(t)){reset(true);feedback(e.message||'未能读取表格。',true);}}
    }
    function mapping(){
      result.replaceChildren();feedback('');
      const sheet=choice('sheet','工作表',book.sheets.map(x=>[x,x]),book.sheet,v=>begin(activeFile,null,v));
      sheet.disabled=book.sheets.length===1;
      const first=choice('header','表头行',book.rows.slice(0,40).map((r,i)=>[i,
        '第 '+book.rowNumbers[i]+' 行 · '+r.filter(Boolean).slice(0,3).join(' / ').slice(0,53)]),head,v=>{
        head=Number(v);map=model.candidates(book.rows[head]);units={};confirmed=false;mapping();
      });
      const columns=book.rows[head].flatMap((v,i)=>String(v).trim()?[[i,(i+1)+' · '+String(v).slice(0,55)]]:[]);
      const grid=div('lxr-map'),extra=div('lxr-map');
      const warn=div('lxr-line');
      const timestamp=asInput('exported','datetime-local','领星导出时刻（美西）');
      timestamp.step='1';timestamp.value=exported;
      timestamp.onchange=()=>{exported=timestamp.value;result.replaceChildren();};
      const ok=asInput('scope','checkbox','确认日期、店铺和业务范围');
      ok.checked=confirmed;ok.onchange=()=>{confirmed=ok.checked;result.replaceChildren();};
      const launch=button('run','开始逐行核对',run,'dark');
      const sampleValue=key=>{
        const v=book.rows[head+1]?.[map[key]];
        return sub(map[key]==null?'未指定':'首行　'+String(v??'').slice(0,42));
      };
      for(const key of Object.keys(model.columns)){
        const target=model.core.includes(key)||key==='child_asin'?grid:extra;
        const hint=sampleValue(key);
        const select=choice('col-'+key,fieldName(key),[['','未指定'],...columns],map[key],v=>{
          if(v==='')delete map[key];else map[key]=Number(v);
          delete units[key];hint.textContent=sampleValue(key).textContent;
          result.replaceChildren();ok.checked=confirmed=false;check();
        });
        target.append(div('lxr-cell',text(fieldName(key)+(model.required.includes(key)?' *':'')),select,hint));
      }
      function check(){
        warn.replaceChildren();launch.disabled=false;
        try {
          const bare=model.inspect(book,head,map);
          for(const k of bare){
            warn.append(text(fieldName(k)+' 无百分号的数字'),
              choice('unit-'+k,k.toUpperCase()+' 单位',[['','请选择'],['points','百分数 25 = 25%'],['ratio','小数 0.25 = 25%']],units[k],v=>{
                units[k]=v;result.replaceChildren();feedback('');
              }));
          }
          if(bare.length)warn.append(sub('带 % 的单元格始终按百分数读取。'));
          const unknown=['day','currency','store'].filter(k=>map[k]==null&&!(k==='day'&&map.start!=null&&map.end!=null));
          if(unknown.length)warn.append(sub('文件缺少 '+unknown.map(fieldName).join('、')+'，请按实际导出筛选核实。'));
        }catch(e){warn.append(tag('需要调整','warn'),text(e.message));launch.disabled=true;}
      }
      const more=h('details','lxr-more',h('summary','','数量、父体和业务范围　·　已识别的列须参与核验'),extra);
      const group=h('details','lxr-options',h('summary','',bold('字段对应与范围'),
          sub('共 '+count(book.rows.length-head-1)+' 个非空数据行 · '+book.format.toUpperCase())),
        div('lxr-line',text('工作表'),sheet,text('表头'),first),grid,more,warn,
        div('lxr-line',text('导出时间（美西，可留空）'),timestamp,sub('不使用文件修改时间。')),
        div('lxr-line',h('label','lxr-check',ok,text('已确认美国站所选店铺、USD、'+day.value+' 全店子 ASIN，未筛品类或广告类型。')),
          div('lxr-spacer'),launch));
      group.open=true;stage.replaceChildren(group);check();
    }
    async function run(){
      result.replaceChildren();
      const t=++token;
      try{
        if(!confirmed&&!trial)throw Error('请先核实文件对应的店铺、币种、日期和全部子 ASIN 范围。');
        const config={map:{...map},units:{...units},header:head};
        const base=opts.resolve?await opts.resolve(ref,book,config,trial):ref;
        if(!valid(t))return;
        const z=model.match(base,book,config);
        if(!valid(t))return;
        feedback('');
        stage.querySelector('.lxr-options').open=false;
        paint(z,base,config);
      }catch(e){if(valid(t))feedback(e.message||'文件无法核对。',true);}
    }
    function paint(z,base,config){
      const t=z.identity?z.blocked?'逐项存在差异':z.displayMatch?'核心指标展示值一致':'部分指标可比较':'子体范围没有对齐';
      const stampText=trial?'演练 · '+t:t;
      const meta=[
        '美西 '+base.day+' · 版本 #'+base.release_id+' · USD · 全店',
        '系统接收 '+stamp(base.received_at),
        '导出时间 '+(exported?stamp(exported):'未提供'),
        '子体按直返值比较，汇总由金额计算。此页不执行上线签收。'
      ];
      const rules=div('lxr-line',tag(stampText,z.blocked?'warn':'blue'),
        z.unconfirmed.length?tag('店铺标识需人工核实','warn'):null,
        z.absent.length?sub('未核列　'+z.absent.map(fieldName).join('、')):null,div('lxr-spacer'));
      const findings=z.findings;
      const exportDetail=button('save','导出核对明细',()=>{
        const cols=['性质','版本','美西业务日','系统接收','文件导出时间（美西）','币种','范围','参照摘要','未核指标','文件 ASIN 行数','已比较子体','差异项','类型','文件行','子 ASIN','字段','文件值','系统值','差额','说明','原包页','原包行'];
        const common=[trial?'演练数据':'本机文件核对',base.release_id,base.day,base.received_at,exported||'未提供','USD',
          trial?'系统演练，不作签收':'人工确认全店，文件标识'+(z.unconfirmed.length?'待核':'按可用列核对'),
          base.source_digest||base.evidence_id,z.absent.map(fieldName).join(' / '),z.rows,z.compared,z.blocked];
        const lines=[cols,...z.total.map(r=>[...common,'全店汇总','','全店',fieldName(r.key),
          r.actual,r.expected,r.delta,r.ready?'按金额汇总，ACOS 和 TACOS 差额用百分点表示，ROAS 差额用数值表示':'未核齐，不计算文件合计','','']),
          ...findings.map(r=>[...common,model.naming[r.type],r.line,r.asin,fieldName(r.key),r.actual,r.expected,r.difference,r.why,r.page,r.sourceRow])];
        download(lines,'ruiyi-'+(trial?'demo-':'')+base.day+'-v'+base.release_id+'-comparison.csv');
      });
      rules.append(exportDetail);
      const tile=(name,n,caption)=>div('lxr-tile',sub(name),bold(count(n)),sub(caption));
      const cards=div('lxr-tiles',tile('文件子体行',z.rows,'系统 '+count(base.children)+' 个 · 占位行 '+z.placeholder+' 条'),
        tile('逐行已比较',z.compared,'含零分母子体 '+count(z.zeroRows)+' 个'),
        tile('待核差异项',z.blocked,'涉及已知子体 '+count(z.different)+' 个'),
        tile('仅精度不同',z.countsByType.precision||0,'展示值相同的字段，单独保留原值'));
      const totals=table(['全店指标','文件明细汇总','系统版本 #'+base.release_id,'文件减系统','文件合计行'],
        z.total.filter(r=>model.core.includes(r.key)||config.map[r.key]!=null).map(r=>[
          bold(fieldName(r.key)),r.ready?show(r.key,r.actual):tag('未核齐'),show(r.key,r.expected),
          h('span',r.delta!=null&&!/^-?0(?:\.0+)?$/.test(r.delta)?'lxr-diff':'',show(r.key,r.delta,true)),show(r.key,r.supplied)]));
      const tools=div('lxr-line'),grid=pick('details',div('lxr-grid'));
      const per=30;
      let mode=z.blocked?'issues':'all',key='',query='',page=1;
      const redraw=()=>{
        const list=findings.filter(x=>(mode==='all'||(mode==='issues'?x.type!=='precision':x.type===mode))&&
          (!key||x.key===key)&&(!query||String(x.asin).includes(query)));
        const pages=Math.max(1,Math.ceil(list.length/per));
        if(page>pages)page=pages;
        const view=list.slice((page-1)*per,page*per);
        const prev=button('prev','上一页',()=>{page--;redraw();});prev.disabled=page<=1;
        const next=button('next','下一页',()=>{page++;redraw();});next.disabled=page>=pages;
        grid.replaceChildren(div('lxr-line',sub('共 '+count(list.length)+' 项'),div('lxr-spacer'),
          prev,text(page+' / '+pages),next));
        if(!view.length){grid.append(note('当前筛选没有记录。'));return;}
        const rows=view.map(x=>[tag(model.naming[x.type],x.type==='precision'?'':'warn'),
          div('',bold(x.asin),sub(x.line?'文件第 '+x.line+' 行':'文件未匹配')),fieldName(x.key),
          x.type==='precision'?x.actual:show(x.key,x.actual),x.type==='precision'?x.expected:show(x.key,x.expected),
          h('span','lxr-diff',show(x.key,x.difference,true)),div('lxr-why',x.why||'',x.page&&sub('系统原包第 '+x.page+' 页 / '+x.sourceRow+' 行'))]);
        grid.append(table(['差异类型','子 ASIN','字段','文件值','系统值','差额','依据'],rows));
      };
      const find=asInput('find','search','查找子 ASIN');find.placeholder='查找子 ASIN';find.maxLength=40;
      find.oninput=()=>{query=find.value.trim().toUpperCase();page=1;redraw();};
      tools.append(bold('逐项核对'),div('lxr-spacer'),
        choice('type','差异类型',[['issues','待核差异'],['all','全部明细'],...Object.entries(z.countsByType).map(([k,n])=>[k,model.naming[k]+' '+n])],mode,v=>{mode=v;page=1;redraw();}),
        choice('metric','指标筛选',[['','全部字段'],...Array.from(new Set(findings.map(x=>x.key))).map(k=>[k,fieldName(k)])],'',v=>{key=v;page=1;redraw();}),find);
      result.replaceChildren(rules,sub(meta.join('　')),cards,
        !z.identity?note('当前存在范围错配、缺行、多行或重复记录。仅比较能唯一匹配的子体，不汇总局部金额。'):
          note('先合计同日金额，再计算三率。变化量以未舍入数值计算，最后保留两位。ACOS 和 TACOS 的差额按百分点展示。'),
        totals,tools,grid);
      redraw();
      result.scrollIntoView({block:'nearest'});
    }
    day.onchange=()=>reset(false);
    file.onchange=()=>{const input=file.files?.[0];if(input)begin(input);};
    controls();
  }
  window.PilotSourceReview=Object.freeze({mount,ui:{h,div,bold,tag,sub,button,note,table,download,choice,asInput,stamp,count,show,pick}});
})();
