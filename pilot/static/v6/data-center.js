/* Read-only store evidence, consistent with the existing V5 sidebar and filter bar. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const html = v => String(v ?? '—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const set = (id,msg) => {if ($(id)) $(id).textContent=msg;};
  const count = n => n == null ? '—' : Number(n).toLocaleString('en-US');
  const time = t => t ? html(t.slice(0,19).replace('T',' ')) : '未提供';
  const money = n => n == null ? '—' : html(n);
  const cell = x => `<td>${x}</td>`;
  const row = (...cells) => `<tr>${cells.map(cell).join('')}</tr>`;
  const tag = (text, tone='') => `<span class="ry-tag ${tone}">${html(text)}</span>`;
  const button = (key,label,value='',cls='') => `<button type="button" class="ry-btn ${cls}" data-ry="${key}" data-value="${html(value)}">${html(label)}</button>`;
  const table = (headers,rows,empty='这个范围内没有记录') => `<div class="ry-scroll"><table class="ry-grid"><thead><tr>${headers.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')||`<tr><td colspan="${headers.length}" class="ry-empty">${html(empty)}</td></tr>`}</tbody></table></div>`;
  const note = t => `<p class="ry-note">${t}</p>`;
  const fieldNames={clicks:'点击量',impressions:'曝光量',ad_order_quantity:'广告订单数',ads_sales_volume_quantity:'广告销量',nature_order_items:'自然订单数',ad_direct_sales_amount:'广告直接销售额',amount:'销售额',order_items:'订单数',volume:'销量',spend:'广告花费',ad_sales_amount:'广告销售额',parent_asin:'父 ASIN',seller_skus:'卖家 SKU',presence:'是否返回',ads_sp_cost:'SP 花费',ads_sd_cost:'SD 花费',shared_ads_sb_cost:'SB 分摊',shared_ads_sbv_cost:'SBV 分摊',acos:'ACOS 原值',tacos:'TACOS 原值',roas:'ROAS 原值'};
  const outcome={matched:'核对一致',different:'存在差异',insufficient:'依据不足'};
  const checkName={period_v1:'产品表现 · 逐日与区间',daily_recheck_v1:'产品表现 · 两次取数',sp_campaign_reports_v1:'SP 广告报表'};
  const statuses={observed:'有明细',empty:'仅空回执',unverified:'待实测',partial:'未收齐',checked:'已核批次',quarantine:'已隔离',running:'正在采集',pending:'排队中',retry:'等待重试',failed:'采集失败',captured:'待核对'};
  const causes={unchanged:'无变动',observation:'盘中观察',upstream_change_unconfirmed:'源值变化，原因待核'};
  const pairs={placement_minus_search:'广告位 − 搜索词',placement_minus_product:'广告位 − 推广商品',product_minus_search:'推广商品 − 搜索词'};
  const types={changed:'共同活动 · 已知差异',cost:'有花费差额',traffic_only:'仅点击或花费有差异',attribution_only:'仅订单、销量或销售额有差异',both:'两类指标都有差异',unknown:'指标未返回',not_returned_left:'仅右侧返回',not_returned_right:'仅左侧返回'};
  const menu={checks:'对账记录',merchant:'领星导出对账',scopes:'商品范围对比',rechecks:'复核日历',history:'版本与修订',zeros:'零分母原值',annual:'年度覆盖',coverage:'广告接口覆盖'};
  const entry=window.location?.search?new URLSearchParams(window.location.search).get('panel'):null;
  const standalone=entry==='timing';
  const state={tab:standalone?'merchant':entry==='annual'?'annual':'checks',page:1,before:null,stack:[],keyword:'',filter:'',remark:'',busy:false,
    merchantPanel:standalone?entry:'performance'};
  let ctx, snapshot, intent=0, seq=0, renderId=0, detailId=0, selected, dialog;
  const base = () => ({store_id:ctx.store_id,release_id:ctx.release_id});
  async function api(path, params=base(), method='GET', signal) {
    const url = new URL('/api/v2/'+path,location.origin);
    for(const [key,v] of Object.entries(params)) if(v != null && v !== '') url.searchParams.set(key,v);
    const r=await fetch(url,{method,cache:'no-store',signal});
    if(r.status===401) { location.assign('/login?next='+encodeURIComponent(location.pathname)); throw Error('请重新登录'); }
    let data;
    try { data=await r.json(); } catch {throw Error('服务暂时不可用，请稍后重试');}
    if(!r.ok) throw Error(typeof data.detail==='string'?data.detail:'数据暂不可用');
    const meta=path==='ads/groups'?data.meta:data;
    if(params.release_id && meta?.release_id!==params.release_id) throw Error('版本已变化，请重新读取');
    return data;
  }
  function pager(data,key='page') {
    const pages=Math.max(1,Math.ceil(data.total/data.page_size));
    return `<footer class="ry-pages">共 ${count(data.total)} 条　${data.page} / ${pages}
      ${data.page>1?button(key,'上一页',data.page-1):''} ${data.page<pages?button(key,'下一页',data.page+1):''}</footer>`;
  }
  function choose(key,items,value,label) {
    return `<select aria-label="${label}" data-ry-select="${key}">${Object.entries(items).map(([k,v])=>`<option value="${k}" ${k===value?'selected':''}>${html(v)}</option>`).join('')}</select>`;
  }
  function search(key,value,placeholder) {
    return `<form class="ry-tools" data-ry-search="${key}"><input aria-label="${placeholder}" placeholder="${placeholder}" value="${html(value)}" maxlength="50"><button class="ry-btn">查询</button>${value?button(key+'-clear','清除','','link'):''}</form>`;
  }
  function reportError(err){
    return `<div class="ry-empty" role="alert">${html(err.message)}　${button('retry','重试')}</div>`;
  }
  function tile(title,metric,caption){
    return `<div class="ry-box ry-tile"><p>${title}</p><strong>${metric}</strong><small>${caption}</small></div>`;
  }
  const windows={1:'最近已结日',7:'近 7 个已结日',30:'近 30 个已结日'};
  const windowStatus={matched:'核对一致',different:'有差异',pending:'待核对',invalid:'需复核',outside:'未覆盖',
    single:'单次回包',carried:'沿用盘中快照'};
  function windowLabel(r){
    if(r.status==='different')return count(r.difference_count)+' 项差异';
    if(r.status!=='single'&&r.status!=='carried')return windowStatus[r.status];
    if(r.days===1)return windowStatus[r.status]+' · 未独立核对';
    const carried=r.carried_days;
    return '含 '+r.single_receipt_days+' 天单批'+(carried?'（其中 '+carried+' 天沿用快照）':'')+' · 未独立核对';
  }
  function productWindows(data) {
    // Use the immutable release's last closed PT date, never the live date or a local UI range.
    const source=Array.isArray(data.window_checks)?data.window_checks:[];
    const last=data.last_closed, end=Date.parse(last+'T00:00:00Z');
    const published=Date.parse(data.published_at);
    return [1,7,30].map(days=>{
      const first=Number.isFinite(end)?new Date(end-(days-1)*86400000).toISOString().slice(0,10):null;
      const rows=source.filter(x=>x?.days===days);
      const unknown=status=>({days,first,last,status,check_id:null});
      if(!last||first&&first<data.start_date)return unknown('outside');
      if(!rows.length)return unknown('pending');
      const r=rows[0];
      if(!first||rows.length!==1||!Object.hasOwn(windowStatus,r.status))return unknown('invalid');
      if(r.status==='outside'||r.status==='invalid')return unknown(r.status);
      if(r.status==='pending'){
        if(r.first!==first||r.last!==last||r.check_id!=null)return unknown('invalid');
        // Old API versions supplied only the intersection with today's three-day
        // range. An explicit count is always authoritative, including zero.
        const dates=data.rolling_window?.recent_single_receipts;
        const single=r.single_receipt_days===undefined ? new Set(
          (Array.isArray(dates)?dates:[]).filter(d=>first<=d&&d<=last)).size : r.single_receipt_days;
        const carried=r.carried_days===undefined?0:r.carried_days;
        if(!Number.isSafeInteger(single)||!Number.isSafeInteger(carried)||carried<0||single<carried||single>days)
          return unknown('invalid');
        if(!single)return unknown('pending');
        return {...unknown(carried===single?'carried':'single'),single_receipt_days:single,carried_days:carried};
      }
      if(!['matched','different'].includes(r.status)||r.first!==first||r.last!==last||
          typeof r.check_id!=='string'||!/^[0-9a-f]{64}$/.test(r.check_id)||
          source.some(x=>x!==r&&x?.check_id===r.check_id)||!Number.isFinite(published)||
          !Number.isFinite(Date.parse(r.checked_at))||Date.parse(r.checked_at)>published||
          !Number.isSafeInteger(r.difference_count)||r.difference_count<0||
          (r.status==='matched')!==(r.difference_count===0))return unknown('invalid');
      return r;
    });
  }
  function windowStrip(data) {
    const cells=productWindows(data).map(r=>{
      const label=windows[r.days];
      const tone=r.status==='matched'?'ok':['different','invalid'].includes(r.status)?'warn':'';
      const status=windowLabel(r);
      const dates=r.first?html(r.first)+(r.days===1?'':' 至 '+html(r.last)):'尚无已结日';
      const link=r.check_id?'<button type="button" class="ry-btn link" data-ry="window-check" data-value="'+html(r.check_id)+
        '" title="美西核对时间 '+time(r.checked_at)+'" aria-label="查看'+label+'核对详情">详情 ›</button>':'';
      return '<div class="ry-window" data-ry-window="'+r.days+'" data-status="'+r.status+'">'+
        '<div><strong>'+label+'</strong>'+tag(status,tone)+'</div><div><span>'+dates+'</span>'+link+'</div></div>';
    });
    return '<section class="ry-windows" aria-label="本版产品表现"><div class="ry-window-head">'+
      '<h3>本版产品表现</h3>'+tag('#'+data.release_id,'blue')+
      '<span>按本版发布时的回包判断 · 美西时间</span></div>'+
      '<div class="ry-window-cells">'+cells.join('')+'</div>'+
      '<p>单批只校验入库一致性，不计为独立对账。历史独立核对中，单日含领星直返三率，7 天与 30 天仅核对可加总字段。</p></section>';
  }
  function receiptLabel(d) {
    const visible=window.PilotV5?.releaseContext?.();
    const day=sameContext(visible,d)&&visible.server_today>d.server_today?visible.server_today:d.server_today;
    return d.intraday && d.end_date===day?'今日回包':d.end_date+' 回包';
  }
  function rollingStrip(d){
    const roll=d.rolling_window;
    if(!roll)return '';
    const first=roll.first,last=roll.last,service=roll.service_day||d.published_at?.slice(0,10);
    const fixed=roll.fixed_through&&d.last_closed&&roll.fixed_through>=d.start_date&&roll.fixed_through<=d.last_closed?
      html(roll.fixed_through)+' 及以前只读已存版本':'本版暂无固化历史';
    const rows=(roll.observations||[]).map(r=>{
      const label=r.day===d.end_date&&d.intraday?'盘中':r.day>=d.start_date&&r.day<=d.last_closed?'已结束':'';
      return '<li><span>'+html(r.day)+(label?' · '+label:'')+'</span><b>'+
        (r.received_at?time(r.received_at):r.day<d.start_date||r.day>d.end_date?'本版未覆盖':'回包时间未核实')+'</b></li>';
    }).join('');
    const n=roll.single_receipt_days,c=roll.carried_days;
    const valid=Number.isSafeInteger(n)&&n>=0&&(c===undefined || Number.isSafeInteger(c)&&c>=0&&c<=n);
    const single=valid&&n?'本版已结束的业务日中，'+count(n)+' 天采用单批'+
      (c?'，其中 '+count(c)+' 天沿用盘中快照':'')+'。单批已校验入库一致性，未做独立对账。':'';
    return '<details class="ry-receipt ry-rolling"><summary>商品表现 · 美西最近 3 天计划按小时更新　'+fixed+'　查看每日接收时间</summary>'+
      '<p>本版发布日 '+html(service)+' · 对应滚动期 '+html(first)+' 至 '+html(last)+' · 各日接收时间（美西）</p>'+
      '<ol>'+rows+'</ol><p>'+single+'手动刷新仅更新今天。</p></details>';
  }
  const unknownProgress='最新商品进度暂未核实，当前展示所选版本。';
  function productProgress(live){
    if(!live)return unknownProgress;
    // An old checkpoint can stay checked while new work is on hold.
    // Use the unpinned release and the same response's Pacific query clock.
    const task=live.latest_task;
    const label=task?'今日最近商品任务 · '+(statuses[task.status]||'状态待核'):'暂无今日商品任务记录';
    const current=live.intraday===true&&live.end_date===live.server_today;
    const stamp=current&&measuredAt(live.received_at);
    const dayMatches=stamp&&stamp.startsWith(live.server_today);
    const age=dayMatches&&live.server_time?Math.floor((Date.parse(live.server_time)-Date.parse(live.received_at))/60000):null;
    let received='今日商品待接收';
    if(current){
      received=!dayMatches||age<0?'商品接收时间待核':'商品接收 '+stamp.slice(5);
      if(age!=null&&age>=0){
        const elapsed=age<1?'不足 1 分钟':[age>=60&&Math.floor(age/60)+' 小时',age%60&&age%60+' 分钟'].filter(Boolean).join(' ');
        received+=' · '+tag('距查询 '+elapsed,age>=60?'warn':'');
      }
    }
    const tip=ctx.role==='admin'&&(age>=60||task?.reason==='storage')?'　可查看「容量」':'';
    return '最新版本 #'+live.release_id+'　'+received+'　'+html(label)+
      (live.last_closed?'　已结束至 '+html(live.last_closed):'　尚无已结束业务日')+tip;
  }
  function chrome() {
    const d=snapshot, preview=d.stage==='preview';
    const gap=d.audit_history.filter(r=>r.outcome!=='matched').reduce((n,r)=>n+r.checks,0);
    const current=d.live?.release_id>d.release_id;
    $('tab-sync').innerHTML=`<div class="ry-center">
      <section class="ry-stats">
        ${tile('本版商品 · '+html(receiptLabel(d))+'（美西）',time(d.received_at),'源更新时间　'+time(d.source_updated_at))}
        ${tile('历史闭日 · 原始回执覆盖',d.closed_coverage?.days?count(d.closed_coverage.native)+' / '+count(d.closed_coverage.days)+' 天':'尚无闭日',d.closed_coverage?.days?'双回执一致 '+count(d.closed_coverage.matched)+' 天 · 截至 '+html(d.last_closed):'盘中数据单列')}
        ${tile('经营版本　'+tag(preview?'测试预览':'已核版本',preview?'warn':'ok'),'#'+d.release_id+'　'+(d.intraday?'含盘中':'历史日结'),html(d.store_id)+' · USD')}
        ${tile('历史差异与缺项记录',count(gap)+' 项',gap?'含其他批次及广告核对':'只统计已执行的核对')}
      </section>
      <div class="ry-box">
        <div class="ry-bar">
          <div><h2>数仓同步与对账中心</h2>${note(`产品表现截至 ${html(d.end_date)}，最后一日 ${count(d.rows)} 条源记录。广告与经营独立对账。`)}</div>
          <div class="ry-tools">${current?button('latest','查看最新 #'+d.live.release_id,d.live.release_id):''}
          ${ctx.role==='admin'?button('capacity','容量'):''}${button('hours','SP 小时复盘')}${button('retry','更新状态')}${ctx.role==='admin'?button('refresh',state.busy?'等待回执…':'重新采集今日商品','','dark'):''}</div>
        </div>
        <p class="ry-receipt" id="ry-progress">${productProgress(d.live)}</p>
        ${rollingStrip(d)}
        <p id="ry-receipt" class="ry-receipt" role="status">${html(state.remark)}</p>
        <div class="ry-tabs">${Object.entries(menu).map(([k,t])=>button('tab',t,k,k===state.tab?'active':'')).join('')}</div>
        ${state.tab==='checks'?windowStrip(d):''}
        <div id="ry-table" aria-live="polite"></div>
      </div></div>`;
    const refresh=$('tab-sync').querySelector('[data-ry="refresh"]');
    if(refresh)refresh.disabled=state.busy;
    return paint();
  }
  function flags(data) {
    set('sidebarLingxingStatus',data?'领星 OpenAPI · '+(data.stage==='preview'?'预览':'已核版本'):'领星 · 读取失败');
    set('sidebarXiyouStatus','西柚 · 本次未取数');
    const received=data?.received_at?time(data.received_at):null;
    const receipt=received?'本版商品 · '+receiptLabel(data)+' '+received.slice(5)+' 美西':'本版商品接收时间未知';
    set('sidebarLastSync',receipt);
    set('headerLastSync',receipt);
    const badge=$('navAuditBadge');
    if(!badge)return;
    const checks=data?productWindows(data):[];
    const status=data?['different','invalid','pending','outside','single','carried','matched'].find(k=>checks.some(x=>x.status===k)):'unknown';
    badge.textContent=({matched:'3/3',different:'有差异',invalid:'需复核',pending:'待核',outside:'未覆盖',
      single:'单批',carried:'快照',unknown:'未知'})[status];
    badge.title=data?'本版产品表现 · '+checks.map(x=>windows[x.days]+' '+windowLabel(x)).join('，'):'本版产品表现暂不可用';
    badge.setAttribute('data-status',status);
    badge.setAttribute('aria-label',badge.title);
  }
  function stageRender(d) {
    const tint=o=>o==='different'?'warn':o==='matched'?'ok':'';
    return table(['美西业务日','核对项目','核对结果','差异范围','核对时间 · 美西','明细'],d.items.map(r=>{
      const ad=r.kind==='sp_campaign_reports_v1',g=r.gap;
      const delta=ad?(g?`广告位 − 搜索词　$${money(g.cost)} · ${count(r.cost_campaigns)} 个活动有花费差`:'证据不齐'):
        `${count(r.summary.rows)} 行 · ${count(r.summary.difference_count)} 个字段差异`;
      const historical=r.same_inputs===false;
      const status=r.outcome==='insufficient'?tag('依据不足','warn'):
        historical?tag('其他批次 · '+(outcome[r.outcome]||'待核')):tag(outcome[r.outcome],tint(r.outcome));
      return row(html(r.first)+(r.first===r.last?'':' 至 '+html(r.last)),html(checkTitle(r))+(ad?' '+sourceBadge(r.summary):''),status,delta,time(r.checked_at),button('check','核对详情',r.id,'link'));
    }))+pager(d);
  }
  const reasons={intraday:'盘中',close:'日结',rolling14:'近 14 天复核',rolling60:'第 15–60 天复核',manual:'指定日期采集',replay:'回放入库'};
  function history(d){
    return table(['版本 / 发布时间 · 美西','日期覆盖','本次更新','接收时间 · 美西','源更新时间','字段变化','操作'],d.items.map(r=>{
      const a=r.changed_dates||[], days=a.length>1?a.length+' 个业务日':a[0];
      const change=!r.previous_id?'首版':r.changed_fields?button('changes',count(r.changed_fields)+' 项',r.release_id,'link'):
        r.compared_days===0?'新增覆盖':r.compared_days===a.length?'复核无变化':'含新增日期';
      return row(`<b>#${r.release_id}</b> ${ctx.release_id===r.release_id?tag('当前','blue'):''}`+note(time(r.published_at)),
        html(r.start_date)+' 至 '+html(r.end_date)+note(r.intraday?'含盘中':'历史日结'),
        tag(reasons[r.reason]||'数据更新')+note(html(days)),time(r.received_at),time(r.source_updated_at),change,
        r.release_id===ctx.release_id?'正在查看':button('switch','回看此版',r.release_id,'link'));
    }))+ `<footer class="ry-pages">${state.stack.length?button('prev','较新版本'):''}${d.next?button('next','更早版本',d.next):''}</footer>`;
  }
  const dayState={fresh:'发布日双核',earlier:'此前双核',single:'滚动单批',carried:'沿用盘中快照',
    unconfirmed:'无有效独立核对',conflict:'回执有差异',extracted:'仅有提取件',unclosed:'尚未日结',
    outside:'版本未覆盖',unavailable:'原包未通过校验'};
  const tone=d=>({fresh:'fresh',earlier:'past',single:'single',carried:'carried',outside:'empty',unclosed:'empty'}[d.status]||'warn');
  const dayNotes={
    single:'本版采用一次完整回包，已校验入库一致性，未做独立对账。',
    carried:'美西跨日后沿用该营业日最后一次成功发布的盘中快照，已校验入库一致性，未做独立对账。',
    conflict:'独立回执与该日原包存在差异。',unavailable:'原包未通过完整性校验，不能确认当日覆盖。',
    unconfirmed:'本版没有可验证的同批独立核对结果。',extracted:'仅有提取件，未计入完整原包覆盖。',
    outside:'本版未覆盖这一天。',unclosed:'本版尚未结束这一业务日。'
  };
  function dayDetail(d) {
    const good=['fresh','earlier'].includes(d.status);
    const single=d.status==='single'||d.status==='carried';
    const change=d.changed_fields;
    const fields=d.fields===18?'18 项 · 含点击和广告订单':d.fields===12?'12 项 · 金额、订单及三率':null;
    const pair=good?'<div class="ry-times"><span>本版接收</span><b>'+time(d.received_at)+'</b><span>独立接收</span><b>'+
        time(d.other_received_at)+'</b><span>核对完成</span><b>'+time(d.checked_at)+'</b></div>'+
        note(count(d.children)+' 个子体　'+html(fields)):'';
    const origin=d.status==='single'?'三日滚动更新':d.status==='carried'?'原盘中快照':reasons[d.reason]||'数据更新';
    const summary=!d.source_release?'':'<div class="ry-source-line">来源 #'+html(d.source_release)+' · '+html(origin)+
        (change==null?'':change===0?'　与上版比对的字段无变化':'　较上版 '+count(change)+' 项字段变化')+'</div>';
    const proof=good?pair:(d.received_at?note('美西接收 '+time(d.received_at)):'')+
      note(dayNotes[d.status]||'该日回执状态无法确认。');
    const jump=d.source_release!==ctx.release_id&&d.source_release?button('switch','回看 #'+d.source_release,d.source_release):'';
    return '<div class="ry-bar"><h3>'+html(d.day)+'</h3>'+tag(dayState[d.status],good?d.status==='fresh'?'ok':'blue':single?'blue':'warn')+'</div>'+
      proof+summary+
      '<div class="ry-tools">'+(change?button('changes','看三率和字段变化',d.source_release,'dark'):'')+jump+
        (good?button('pair-day','复算 18 项',d.day,'link'):'')+'</div><div id="ry-pair" role="status"></div>';
  }
  function evidenceLine(info){
    const total=info.compared_fields;
    const verdict=info.differences.length?tag(count(info.changed_children)+' 个子体有差异','warn'):tag(total+' 项一致','ok');
    const cells=info.differences.map(d=>{
      const amount=d.delta==null?'':(Number(d.delta)>0?'+':'')+html(d.delta);
      return '<li><span>'+html(fieldNames[d.field]||d.field)+' · '+count(d.children)+' 个子体</span><b>'+
        (d.missing?count(d.missing)+' 项缺值':amount)+'</b></li>';
    }).join('');
    const names={previous:'修订前',selected:'本版',reference:'独立回执',paired:'其他对照'};
    const history=(info.receipts||[]).map(r=>'<li><div>'+tag(names[r.source],r.source==='selected'?'blue':'')+
      '<span>'+time(r.received_at)+'</span></div><div><span>曝光 '+count(r.impressions)+' · 点击 '+count(r.clicks)+'</span>'+
      '<span>广告销售 $'+money(r.ad_sales_amount)+'</span></div></li>').join('');
    const series=history?'<details class="ry-source-times"><summary>查看 '+info.receipts.length+
      ' 次取数</summary><ol>'+history+'</ol>'+note('本版、修订前一版及最近四次相关核对中的原包，按美西接收时间排序。')+'</details>':'';
    return '<section class="ry-proof-pair"><div class="ry-band"><strong>复算 '+total+' 项</strong>'+verdict+'</div>'+
      (cells?'<ul>'+cells+'</ul>':'')+
      note((info.checked_fields<total&&info.same_original?'原核对的 '+info.checked_fields+' 项一致。':'')+
      (cells?'差额为独立回执减本版。':'')+'复算不改写历史。')+series+'</section>';
  }
  async function recheckPair(button){
    const n=renderId,day=state.calendarDay,pin=base();
    const current=()=>n===renderId&&day===state.calendarDay&&button.isConnected&&state.tab==='rechecks';
    const target=$('ry-pair');
    button.disabled=true;
    target.textContent='正在复算同日两份回执…';
    try{
      const data=await api('sync/rechecks/'+day,pin);
      if(!current())return;
      if(data.day!==day)throw Error('业务日不一致');
      target.innerHTML=evidenceLine(data);
      button.hidden=true;
      if(matchMedia('(max-width:740px)').matches)target.scrollIntoView({block:'nearest'});
    }catch(e){
      if(current()){button.disabled=false;target.textContent='未完成复算，稍后重试。';}
    }
  }
  function calendar(d){
    if(!d.items.length)return note('本版暂无可查看的业务日。');
    const active=(state.calendarVersion===d.release_id&&d.items.find(x=>x.day===state.calendarDay))||
      d.items.find(x=>x.age===1)||d.items[0];
    state.calendarVersion=d.release_id;
    state.calendarDay=active.day;
    const group=(title,days)=>{
      if(!days.length)return '';
      const summary=[['双核一致','fresh','earlier'],['滚动单批','single'],['沿用快照','carried'],['有差异','conflict'],
        ['依据不足','unconfirmed','extracted','unavailable'],['未覆盖或未结束','outside','unclosed']].map(([label,...keys])=>{
          const n=days.filter(x=>keys.includes(x.status)).length;
          return n?label+' '+n+' 天':'';
        }).filter(Boolean).join(' · ');
      const cells=days.map(x=>{
        const label=x.day+'，'+dayState[x.status]+(x.changed_fields?'，'+x.changed_fields+' 项字段变化':'');
        return '<button type="button" class="ry-day '+tone(x)+'" data-ry="calendar-day" data-value="'+html(x.day)+
          '" title="'+html(label)+'" aria-label="'+html(label)+'" aria-pressed="'+(x.day===active.day)+'">'+
          html(x.day.slice(5).replace('-','/'))+(x.changed_fields?'<i></i>':'')+'</button>';
      }).join('');
      return '<section><div class="ry-band"><strong>'+title+'</strong><span>'+summary+'</span></div>'+
        '<div class="ry-calendar">'+cells+'</div></section>';
    };
    const legend=[['fresh','发布日双核'],['past','此前双核'],['single','滚动单批'],['carried','沿用盘中快照'],
      ['warn','有差异或依据不足'],['empty','未覆盖或未结束'],['revision','有变化']]
      .filter(([key])=>d.items.some(x=>key==='revision'?x.changed_fields:tone(x)===key)).map(
       ([key,label])=>'<span class="'+key+'">'+label+'</span>').join('');
    return '<div class="ry-bar"><div><h3>产品表现 · 每日来源与核对</h3>'+
      note('本版 #'+d.release_id+' 发布于 '+time(d.as_of)+' 美西。仅查已保存记录，不发起历史采集。')+
      '</div><div class="ry-legend">'+legend+'</div></div>'+
      '<div class="ry-rechecks"><div>'+group('本版发布日前两天',d.items.slice(0,2))+
      group('更早的业务日',d.items.slice(2))+'</div>'+
      '<aside id="ry-day-detail" aria-live="polite">'+dayDetail(active)+'</aside></div>'+
      '<p class="ry-receipt">选择日期查看本版采用的原包。双核表示两份独立回执核对一致。单批和沿用快照均不计作双核。广告报表单独核对。</p>';
  }
  function zero(d){
    return `<div class="ry-bar"><div class="ry-tools"><label>业务日　<input data-ry-select="date" type="date" min="${snapshot.start_date}" max="${snapshot.end_date}" value="${d.day}"></label>${tag(count(d.total)+' 个子体')}</div>
      ${note('有花费，销售额与广告销售额均为零。下表保留领星原值，汇总分母为零时显示 —。')}</div>`+
      table(['子 ASIN','父 ASIN','广告花费','销售额','广告销售额','ACOS','TACOS','ROAS','原始页 / 行'],d.items.map(r=>
        row(`<b>${html(r.asin)}</b>`,html(r.parent),money(r.spend),money(r.amount),money(r.ad_sales_amount),
            ...['acos','tacos','roas'].map(k=>r.display[k]==null?'—':html(r.display[k])+(k==='roas'?'':'%')),
            r.source_page+' / '+r.source_row)))+pager(d);
  }
  function scopes(d) {
    const labels={all:'全店有效子体',operating_parents:'原运营子体',current_parents:'原试点父体下的全部子体'};
    const price=n=>n==null?'—':'$'+Number(n).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
    const ratio=(a,k)=>a?.[k]==null?'—':html(a[k])+(k==='roas'?'':'%');
    const body=d.items.map(x=>{
      const v=x.total?.values,r=x.total?.display;
      return row('<b>'+labels[x.name]+'</b>',count(x.member_count),price(v?.amount),price(v?.spend),price(v?.ad_sales_amount),
        ratio(r,'acos'),ratio(r,'tacos'),ratio(r,'roas'),x.missing.length?tag(x.missing.length+' 个子体缺日','warn'):tag('逐日齐全','ok'));
    });
    const sets=d.items.filter(x=>x.members);
    const detail=sets.map(x=>`<details class="ry-receipt"><summary>${labels[x.name]} · ${count(x.member_count)} 个 ASIN</summary><div>${x.members.map(c=>tag(c,x.missing.includes(c)?'warn':'')).join(' ')}</div></details>`).join('');
    return `<div class="ry-bar"><div><h2>同版本对比销售与广告范围</h2>${note(html(d.start_date)+' 至 '+html(d.end_date)+' · 美西 · USD · 版本 '+d.release_id+' · 独立于品类筛选')}</div>
      <div class="ry-tools">${button('scope-range','顶部日期','',''+(state.singleScope?'':'active'))}${button('scope-day','查看单日','',state.singleScope?'active':'')}
      ${state.singleScope?`<input data-ry-select="date" aria-label="美西业务日" type="date" value="${html(state.day)}" min="${snapshot.start_date}" max="${snapshot.end_date}">`:''}</div></div>`+
      table(['商品范围','子体数','销售额','广告花费','广告销售额','ACOS','TACOS','ROAS','日期覆盖'],body)+
      `<p class="ry-receipt">每行单独计算。TACOS 的分母为本行销售额。各范围有重叠，不能相加。缺少子体日记录时暂不展示合计。</p>`+
      (sets.length?detail+`<p class="ry-receipt">仅复用当时的商品名单，金额均来自所选版本。名单取自存量批次 ${html(d.membership_batch.slice(0,12))}，美西核验时间 ${time(d.membership_verified_at)}。</p>`:
        '<p class="ry-receipt">此版本尚无核验过的试点名单。</p>');
  }
  function rosterView(data) {
    const section = (label,info) => {
      if (!info) return note(label+' · 暂无完整的 SP 活动清册或封存依据。');
      return info.rosters.map((roster,j)=>{
        const variants=[['keyword','否定关键词'],['target','否定商品']];
        return `<section class="ry-impact ry-roster"><div class="ry-bar"><h3>${label}${info.rosters.length>1?' · 清册 '+(j+1):''}</h3>
            ${tag(time(info.cutoff),'blue')}</div>
            ${note('活动清册接收 '+time(roster.roster_at)+' · '+html(roster.roster_sha256.slice(0,10)))}
            ${variants.map(([k,name])=>{
              const r=roster.variants[k];
              return `<div class="ry-progress"><div class="ry-bar"><strong>${name}</strong>
                <span>${count(r.confirmed_campaigns)} / ${count(r.expected_campaigns)} 个活动已核</span></div>
                <progress aria-label="${name}已核活动数" max="${html(r.expected_campaigns)}" value="${html(r.confirmed_campaigns)}"></progress>
                ${note('有记录 '+count(r.nonempty)+'　空回执 '+count(r.empty)+'　待核 '+count(r.missing_or_invalid)+'　明细 '+count(r.rows)+' 条')}
                ${r.conflicts||r.outside_roster?note('冲突 '+count(r.conflicts)+'　清册外 '+count(r.outside_roster)):''}
                ${r.first_seen?note('分批接收 '+time(r.first_seen)+' 至 '+time(r.last_seen)):''}</div>`;
            }).join('')}</section>`;
      }).join('');
    };
    const status = data.configured ? 'OpenAPI 广告调度已登记 '+count(data.registered_profiles)+' 个广告档案。' : 'OpenAPI 广告调度登记未就绪。';
    return note(html(status)+' 此项仅反映本地登记，不代表领星接口拒绝访问。独立 MCP 采集另行核对。')+section('版本 #'+count(data.release_id),data.published)+
      section('最新台账',data.ledger);
  }
  const receiptLabels={observed:'原包有明细',empty:'仅空回执',extracted:'仅提取件',partial:'未收齐',quarantine:'隔离或未通过',unverified:'待核实'};
  const fieldLabels={valued:'有值',null:'仅 null',empty:'仅空内容',unseen:'未见字段',pending:'待核实'};
  const formats={integer:'整数',number:'数值',boolean:'布尔',string:'文本',array:'数组',object:'对象',null:'null'};
  function fieldBadge(x) {
    const p=x.field_evidence;
    if(!x.field_count)return tag('待取得字段表');
    if(!p?.reviewed_rows)return '字典 '+count(x.field_count)+' 项'+note(x.observed?'字段待复核':'无明细可核');
    return '<strong>'+count(p.counts.valued)+' / '+count(x.field_count)+'</strong> 有值'+
      note(count(p.reviewed_rows)+' 条已核'+(p.state==='partial'?' · 部分批次':'')+(p.counts.type_review?' · 类型待核':''));
  }
  function coverage(d) {
    const terms=state.keyword.toLowerCase().trim().replace(/^#/,'');
    const list=d.items.filter(x=>(!state.filter||state.filter===x.status)&&(!terms||[x.id,x.name,x.group].join(' ').toLowerCase().includes(terms)));
    const totals=Object.entries(receiptLabels).map(([k,v])=>[k,v,d.items.filter(i=>i.status===k).length]);
    const summary=totals.filter(x=>x[2]).map(([k,v,n])=>button('source-filter',v+' '+count(n),k,state.filter===k?'active':'')).join('');
    const all=d.items.reduce((t,x)=>t+(x.field_evidence?.reviewed_rows||0),0);
    const ready=d.authorization?.configured;
    const progress=d.progress?.length?`<details class="ry-bulk"><summary>SP 否定投放采集进度　<span>当前台账 · ${time(d.progress_at)} 美西</span></summary>
       ${table(['范围','类型','状态','批次','保存页数','已收记录','源端声明'],d.progress.map(p=>row(p.per_campaign?'分活动':'全店',p.kind==='keyword'?'否定关键词':'否定商品',tag(statuses[p.state],['partial','quarantine'].includes(p.state)?'warn':''),count(p.batches),count(p.pages),count(p.rows),count(p.expected))))}
       ${note('这里是当前采集进度。全店、分活动和重试可能重叠。封存回执的字段见 #53，单独核验。')}</details>`:'';
    return `<div class="ry-bar ry-ledger-head"><div><h3>${count(d.items.length)} 项领星广告接口　${tag('版本 #'+d.release_id,'blue')} ${tag(ready?'OpenAPI 广告调度已登记 '+count(d.authorization.registered_profiles)+' 个档案':'OpenAPI 广告调度登记未就绪',ready?'':'warn')}</h3>
      ${note('本版截至 '+time(d.as_of)+' 美西 · 字典核验 '+count(d.contract_verified_count)+' / 66 · 普通原包已核 '+count(all)+' 行。记录数不等于去重对象数。')}
      ${note('调度登记为当前本地配置。独立 MCP 采集另行核对。')}</div>
      <div class="ry-tools">${button('roster','核对 SP 活动覆盖')}${search('coverage',state.keyword,'搜索接口、分类或编号')}</div></div>
      <div class="ry-source-filters">${button('source-filter','全部','',state.filter?'':'active')}${summary}<small>显示 ${list.length} 项</small></div>
      ${d.contract_complete?'':note('部分字典校验失败，受影响批次不计为可用证据。')}${progress}
      <div class="ry-ledger-list">${table(['接口 / 类别','本版回执','有值字段 / 字典','原包日期跨度','明细 / 空包 / 待核批次','核验'], list.map(r=>{
        const attention=r.partial+r.quarantined+r.invalid+r.extracted;
        const span=r.first?html(r.first)+(r.first===r.last?'':note('至 '+html(r.last))):'—';
        return row('<b>#'+r.id+'　'+html(r.name)+'</b>'+note(html(r.group)),tag(receiptLabels[r.status],r.status==='observed'?'blue':r.status==='empty'?'':'warn')+
          (r.catalog_only?note('仅目录'):!r.contract_verified?note('字典待核'):''),
          fieldBadge(r)+(r.shard_evidence?.reviewed_rows?note('另核封存 '+count(r.shard_evidence.reviewed_rows)+' 行'):''),
          span,[r.observed,r.empty,attention].map(count).join(' / '),button('interface','查看字段',r.id,'link'));
      }),'没有匹配的接口')}</div>`;
  }
  function filterLedger() {
    // A receipt filter cannot change the store, publication, or live ledger.
    const target=$('ry-table');
    if(!target||state.tab!=='coverage'||state.data?.release_id!==ctx.release_id||!state.data.contract)return paint();
    const open=target.querySelector('.ry-bulk')?.open;
    target.innerHTML=coverage(state.data);
    if(open&&target.querySelector('.ry-bulk'))target.querySelector('.ry-bulk').open=true;
  }
  function fieldResult(s){
    const x=s.record, p=s.channel==='sealed'?x.shard_evidence:x.field_evidence;
    const facts=new Map((p?.fields||[]).map(f=>[f.path,f]));
    const filter=s.fieldFilter||'', key=(s.fieldKeyword||'').trim().toLowerCase();
    const match=(x.fields||[]).filter(f=>{
      const z=facts.get(f.path);
      return (!filter||(filter==='type_review'?z?.type_review:(z?.status||'pending')===filter))&&
        (!key||[f.path,fieldNames[f.path]||'',f.storage_column].join(' ').toLowerCase().includes(key));
    });
    const rows=match.map(f=>{
      const z=facts.get(f.path), measured=p?.reviewed_rows&&z, status=z?.status||'pending';
      const actual=t=>t?.length?t.map(k=>formats[k]||html(k)).join(' / '):'—';
      const storage=s.channel==='sealed'?'否定投放封存索引':f.storage_column==='v6.ods_record.nested_json'?'解码 JSON':'原文 JSON';
      const label=fieldNames[f.path]||'';
      const path='<b>'+html(f.path)+'</b>'+note((label?html(label)+' · ':'')+storage+(f.window_days?' · '+count(f.window_days)+' 天归因':''));
      return row(path,tag(fieldLabels[status],status==='valued'?'blue':status==='pending'?'':'warn')+
        (z?.type_review?note('类型待核'):''),
        measured?count(z.value_rows)+note('数值零 '+count(z.zero_rows)):'—',
        measured?[z.null_rows,z.empty_rows,z.absent].map(count).join(' / '):'—',
        actual(z?.types)+note('字典 '+actual(f.types)));
    });
    return '<div class="ry-source-filters">'+button('field-filter','全部 '+count(x.field_count),'',filter?'':'active')+
      Object.entries({...fieldLabels,type_review:'类型待核'}).map(([k,v])=>{
        const n=p?.counts?.[k]??(k==='pending'?x.field_count:0);
        return n?button('field-filter',v+' '+count(n),k,filter===k?'active':''):'';
      }).join('')+'</div><div class="ry-field-observations">'+
      table(['源字段 / 保存位置','实见状态','有值行','null / 空内容 / 缺键','出现类型'],rows,
        x.field_count?'没有匹配的字段':'该接口只有目录，尚未取得独立字段表。')+'</div>';
  }
  function fieldsView(s) {
    const x=s.record, p=s.channel==='sealed'?x.shard_evidence:x.field_evidence;
    const shard=x.shard_evidence, countLabel=(p?.reviewed_rows?'已复核 '+count(p.reviewed_rows)+' / '+count(p.expected_rows)+' 行 · '+count(p.reviewed_batches)+' / '+count(p.batches)+' 批':
      p?.expected_rows?'有合格原包，尚未完成逐字段复核':'当前范围未取得可核验的非空原包');
    const evidence=tag(receiptLabels[x.status],x.status==='observed'?'blue':'warn')+'　'+
      '提取件 '+count(x.extracted)+' · 未收齐 '+count(x.partial)+' · 隔离 '+count(x.quarantined)+' · 校验未过 '+count(x.invalid);
    return '<div class="ry-field-view"><p>'+evidence+'</p>'+
      (shard?'<div class="ry-tools">'+button('field-origin','普通原包','ods',s.channel==='sealed'?'':'active')+
        button('field-origin','分批封存','sealed',s.channel==='sealed'?'active':'')+'</div>':'')+
      '<div class="ry-proof-note"><strong>'+countLabel+'</strong>'+
      note(s.channel==='sealed'?'仅本版已封存的分批回执。可能有活动重叠，不与普通原包相加。':'仅统计本版发布前接收并核实的普通原包，字典字段不等于实际返回。')+
      (p?.reviewed_at?note('复算于 '+time(p.reviewed_at)+' 美西。'+(p.extra_paths?'另有 '+p.extra_paths+' 条字典外路径，仅保留在受限原包中。':'')):'')+'</div>'+
      (x.observed||s.channel==='sealed'?'':note(html(x.next)))+
      '<div class="ry-bar"><h3>字段明细</h3>'+search('field',s.fieldKeyword||'','搜索字段名或保存位置')+'</div>'+
      note('同一行的数组元素只计一次。优先计有值，其次为空文本、空数组或空对象，再计 null。数值零已包含在有值行内。')+
      '<div id="ry-field-result" aria-live="polite">'+fieldResult(s)+'</div>'+
      '<details class="ry-source-times"><summary>字典验收要求与后续核验</summary>'+note(html(x.acceptance))+note(html(x.next))+
      note('原文保存位置为 v6.ods_record.raw_payload，解码列为 nested_json。分批封存保留原始压缩回执与经校验的独立索引。')+'</details></div>';
  }
  function renderFields(s){
    const record=s.record;
    details('#'+record.id+'　'+record.name,html(record.group)+' · 版本 #'+count(s.fieldVersion)+' · '+html(s.contract),fieldsView(s));
  }
  const annualNames={product:'商品表现',sp:'SP 推广商品',brand:'品牌活动',terms:'搜索词'};
  const annualStates={
    ready:['已核入库','无需补采','ok'],empty:['明确空表','保留空表，无需补采','blue'],
    intraday:['仅盘中','核对闭日回包','blue'],partial:['部分指标','核对缺失指标','warn'],
    pending:['指标待回','等待指标返回后复核','blue'],invalid:['核验异常','先核验原包与入库记录','warn'],
    missing:['未取得','确认来源可用后评估补采','warn'],outside:['本版范围外','核对商品版本范围',''],
    held_empty:['空回包待核','空页已归档，尚未形成正式日报','warn',['terms']],
    held_incomplete:['待核/字段不全','必要汇总字段未返回，原件保留，金额留空','warn',['sp','brand']],
    held_conflict:['待核/字段不全','活动与广告组汇总冲突，保留两份原件','warn',['sp','brand']],
    held_review:['补采待核','核对已留存的补采依据','warn',['sp','brand','terms']],
    unavailable:['待确认','核实来源与接入状态',''],extracted:['仅提取件','追溯原始回包','warn']
  };
  const completeDay=d=>d.state==='ready'||d.state==='empty';
  const annualSize=365,annualPageSize=25;
  let annualRead,annual;
  function stopAnnual(){
    annual?.source?.controller.abort();
    annualRead?.abort();
    annualRead=annual=null;
  }
  function annualRoute(open){
    if(!window.history?.replaceState||!window.location?.href)return;
    const target=new URL(window.location.href);
    if(open){
      target.searchParams.set('view','sync');
      target.searchParams.set('panel','annual');
    }else if(target.searchParams.get('panel')==='annual')target.searchParams.delete('panel');
    else return;
    window.history.replaceState(window.history.state,'',target);
  }
  function annualModel(d,pin){
    const require=ok=>{if(!ok)throw Error('invalid_annual_receipt');};
    const dayAt=i=>new Date(Date.parse(pin.last)-i*86400000).toISOString().slice(0,10);
    require(sameContext(d,pin)&&Number.isSafeInteger(d.release_id)&&d.release_id>0&&
      d.timezone==='America/Los_Angeles'&&d.expected===annualSize&&d.last===pin.last&&
      d.last===dayAt(0)&&d.first===dayAt(annualSize-1)&&measuredAt(d.checked_at)&&
      d.checked_at.slice(0,10)>d.last&&Array.isArray(d.feeds)&&d.feeds.length===4);
    const stamps=new Map();
    const feeds=Object.keys(annualNames).map(key=>{
      const feed=d.feeds.find(x=>x.key===key);
      require(Array.isArray(feed?.days)&&feed.days.length===annualSize);
      let ready=0,empty=0,missing=0;
      const ranges=[];
      const days=feed.days.map((r,index)=>{
        require(r.day===dayAt(index)&&typeof r.state==='string'&&Object.hasOwn(annualStates,r.state));
        const heldFor=annualStates[r.state][3];
        if(heldFor)require(heldFor.includes(key));
        if(heldFor||['missing','invalid','outside','unavailable'].includes(r.state)){
          require(r.rows===null&&r.received_at===null);
        }else{
          const t=r.received_at;
          if(!stamps.has(t))stamps.set(t,measuredAt(t));
          require(stamps.get(t)&&Date.parse(t)<=Date.parse(d.checked_at)&&t.slice(0,10)>=r.day&&integer(r.rows));
          if(completeDay(r))require(t.slice(0,10)>r.day&&(r.state==='empty'?r.rows===0:r.rows>0));
          if(r.state==='intraday')require(t.slice(0,10)===r.day);
        }
        if(r.state==='ready')ready++;
        if(r.state==='empty')empty++;
        if(r.state==='missing')missing++;
        const range=ranges.at(-1);
        if(range?.state===r.state){range.first=r.day;range.count++;}
        else ranges.push({key,state:r.state,first:r.day,last:r.day,count:1});
        return {key,day:r.day,state:r.state,rows:r.rows,received_at:r.received_at};
      });
      return {key,ready,empty,missing,gaps:annualSize-ready-empty,days,ranges};
    });
    return {pin,feeds,first:d.first,last:d.last,checked:d.checked_at,feed:'all',filter:'gaps',mode:'ranges',page:1};
  }
  function annualSummary(a){
    const rows=a.feeds.map(f=>{
      const complete=f.ready+f.empty;
      const meter='<div class="ry-year-count"><progress max="365" value="'+complete+'" aria-label="'+annualNames[f.key]+
        '闭日后已收天数"></progress><strong>'+complete+' / 365</strong></div>';
      return row('<b>'+annualNames[f.key]+'</b>',meter,count(f.empty),count(f.missing),count(f.gaps-f.missing),
        f.gaps?button('annual-show','查看 '+f.gaps+' 天',f.key,'link'):tag('已收齐','ok'));
    });
    return '<section class="ry-annual"><div class="ry-bar"><div><h3>全店年度覆盖　'+html(a.first)+' 至 '+html(a.last)+
      '　'+tag('365 个美西业务日','blue')+'</h3>'+
      note('商品表现按版本 #'+a.pin.release_id+'，原始行数含占位。广告按检查时的独立日报，不随商品版本冻结。')+
      '</div><div class="ry-tools">'+button('annual-sources','分来源核验')+
      button('annual-export','导出全年逐日 CSV','','dark')+'</div></div>'+
      '<div class="ry-year-summary">'+table(['报表','闭日后已收','其中空表','未取得','其他待核','缺口与待核'],rows)+'</div>'+
      '<div class="ry-year-foot"><span>闭日后已收含空表，不代表每个子体或小时都有数据。全年范围不随顶部日期或品类变化。</span><span>检查于 '+
      time(a.checked)+' 美西</span></div><div id="ry-annual-sources"></div><div id="ry-annual-list">'+annualList(a)+'</div></section>';
  }
  function annualList(a){
    const daily=a.mode==='days',choices={gaps:'缺口与待核',all:'全部日期'};
    for(const [key,[name]] of Object.entries(annualStates))choices[key]=name;
    const items=a.feeds.filter(f=>a.feed==='all'||a.feed===f.key).flatMap(f=>f[a.mode])
      .filter(r=>a.filter==='all'||(a.filter==='gaps'?!completeDay(r):r.state===a.filter));
    items.sort((x,y)=>(y.day||y.last).localeCompare(x.day||x.last));
    const pages=Math.max(1,Math.ceil(items.length/annualPageSize));
    a.page=Math.min(a.page,pages);
    const rows=items.slice((a.page-1)*annualPageSize,a.page*annualPageSize).map(r=>{
      const [label,tip,tone]=annualStates[r.state];
      const group=[annualNames[r.key],tag(label,tone)];
      if(daily)return row(r.day,...group,count(r.rows),r.received_at?time(r.received_at):'—',tip);
      return row(r.first===r.last?r.first:r.first+' 至 '+r.last,...group,r.count+' 天',tip);
    });
    const tools=choose('annual-feed',{all:'全部报表',...annualNames},a.feed,'选择报表')+
      choose('annual-filter',choices,a.filter,'年度回执状态')+
      ['ranges','days'].map(k=>button('annual-mode',k==='ranges'?'连续区间':'逐日明细',k,k===a.mode?'active':'')).join('');
    const headers=daily?['美西日期','报表','状态','原始行数','美西接收时间','补采建议']:['美西日期','报表','状态','连续天数','补采建议'];
    const pager=pages>1?'<div class="ry-pages">'+(a.page>1?button('annual-page','上一页',a.page-1):'')+a.page+' / '+pages+
      (a.page<pages?button('annual-page','下一页',a.page+1):'')+'</div>':'';
    return '<div class="ry-bar"><div class="ry-tools">'+tools+'</div><span>共 '+count(items.length)+(daily?' 条':' 段')+
      '</span></div>'+table(headers,rows,a.filter==='gaps'?'所选报表没有缺口或待核日期。':'没有符合筛选的日期。')+pager;
  }
  const sourceSections={reports:'广告日报',settings:'配置与否定',timing:'分时与库存'};
  const sourceCounts={reports:28,settings:14,timing:2};
  const sourceStates={captured:'有回执',empty:'明确空表',partial:'部分回执',intraday_only:'仅盘中',
    extracted_only:'仅提取件',missing:'未取得',conflict:'核验冲突',unprojected:'未完成入库核验',
    outside:'本版范围外',unavailable:'不能核实'};
  const sourceLabel=(feed,key)=>key==='partial'&&feed.key==='inventory'?'部分观测':sourceStates[key];
  function sourceModel(data,section,a){
    const require=ok=>{if(!ok)throw Error('invalid_annual_evidence');};
    require(sameContext(data,a.pin)&&data.section===section&&data.timezone==='America/Los_Angeles'&&
      data.first===a.first&&data.last===a.last&&data.day_count===annualSize&&
      measuredAt(data.checked_at)&&measuredAt(data.product_published_at)&&
      data.product_published_at===snapshot.published_at&&data.product_published_at.slice(0,10)>a.last&&
      Date.parse(data.checked_at)>=Date.parse(data.product_published_at)&&
      Array.isArray(data.feeds)&&data.feeds.length===sourceCounts[section]);
    const midnight=d=>Date.parse(d+'T00:00:00'+(measuredAt(d+'T00:00:00-07:00')?'-07:00':'-08:00'));
    const seen=new Set();
    const feeds=data.feeds.map(f=>{
      const key=f?.key;
      require(typeof key==='string'&&!seen.has(key)&&Array.isArray(f.days)&&f.days.length===annualSize&&
        typeof f.label==='string'&&f.label.trim()&&f.label.length<=160&&!/[\u0000-\u001f\u007f<>]/.test(f.label));
      seen.add(key);
      if(section==='timing'){
        require(['timing','inventory'].includes(key)&&f.channel==='ALL'&&f.endpoint_id===null);
      }else{
        require(['SP','SB','SD'].includes(f.channel)&&integer(f.endpoint_id)&&f.endpoint_id>=1&&f.endpoint_id<=66&&
          f.label.startsWith(f.channel+' ')&&new RegExp('^'+f.channel.toLowerCase()+'_'+f.endpoint_id+
          '(?:_keyword|_target)?$').test(key));
      }
      const counts=Object.fromEntries(Object.keys(sourceStates).map(k=>[k,0]));
      const ranges=[];
      const days=f.days.map((r,i)=>{
        require(r&&r.day===a.feeds[0].days[i].day&&typeof r.state==='string'&&Object.hasOwn(sourceStates,r.state));
        const value={day:r.day,state:r.state};
        if(key==='timing'){
          const next=new Date(Date.parse(r.day)+86400000).toISOString().slice(0,10);
          const expected=(midnight(next)-midnight(r.day))/3600000;
          const {expected_hours:n,verified_hours:v,missing_hours:m}=r;
          require(n===expected&&[23,24,25].includes(n));
          if(['outside','unavailable'].includes(r.state))require(v===null&&m===null);
          else require(integer(v)&&integer(m)&&v+m===n&&r.state===(v===0?'missing':m===0?'captured':'partial'));
          Object.assign(value,{expected:n,verified:v,missing:m});
        }else require(['expected_hours','verified_hours','missing_hours'].every(k=>!Object.hasOwn(r,k)));
        counts[r.state]++;
        const prev=ranges.at(-1);
        if(prev?.state===r.state){
          prev.first=r.day;prev.count++;
          if(key==='timing'){
            prev.expected+=value.expected;
            if(prev.verified!==null){prev.verified+=value.verified;prev.missing+=value.missing;}
          }
        }else ranges.push({...value,first:r.day,last:r.day,count:1});
        return value;
      });
      return {key,label:key==='inventory'?'FBA 库存':f.label,channel:f.channel,endpoint:f.endpoint_id,counts,days,ranges};
    });
    return {section,feeds,checked:data.checked_at,published:data.product_published_at,
      feed:feeds[0].key,filter:'all',mode:'ranges',page:1};
  }
  function sourceView(model){
    const feed=model.feeds.find(f=>f.key===model.feed);
    const hourly=feed.key==='timing',daily=model.mode==='days';
    const sources=Object.fromEntries(model.feeds.map(f=>[f.key,(f.endpoint?'#'+f.endpoint+' · ':'')+f.label]));
    const filters={all:'全部状态'};
    const stats=[];
    for(const [key,n] of Object.entries(feed.counts)){
      const text=sourceLabel(feed,key)+' '+n+' 天';
      filters[key]=text;
      if(n)stats.push(tag(text,key==='captured'?'blue':key==='empty'?'':'warn'));
    }
    const chosen=feed[model.mode].filter(r=>model.filter==='all'||r.state===model.filter);
    const pages=Math.max(1,Math.ceil(chosen.length/annualPageSize));
    model.page=Math.min(model.page,pages);
    const rows=chosen.slice((model.page-1)*annualPageSize,model.page*annualPageSize).map(r=>row(
      daily?r.day:r.first===r.last?r.first:r.first+' 至 '+r.last,sourceLabel(feed,r.state),
      ...(daily?[]:[r.count+' 天']),...(hourly?[count(r.expected),count(r.verified),count(r.missing)]:[])));
    const header=['美西日期','来源状态',...(daily?[]:['连续天数']),...(hourly?['应有小时','已核小时','缺失小时']:[])];
    const paging=pages<=1?'':'<div class="ry-pages">'+
      (model.page>1?button('annual-source-page','上一页',model.page-1):'')+model.page+' / '+pages+
      (model.page<pages?button('annual-source-page','下一页',model.page+1):'')+'</div>';
    const basis=hourly?'分时按核验时间 '+time(model.checked)+' 美西检查。每小时仅计一次，事后补录的操作日志不计入配置快照。':
      feed.key==='inventory'?'FBA 库存仅反映已取得的库存观测。无法核实时保留未知，不能推断为零库存。':
      'OpenAPI 截至经营版本发布时间 '+time(model.published)+' 美西。配置及清单按接收日记录，日报和操作日志只反映相应来源。';
    return '<div class="ry-tools">'+choose('annual-source-feed',sources,model.feed,'选择核验来源')+
      choose('annual-source-state',filters,model.filter,'来源状态')+
      ['ranges','days'].map(k=>button('annual-source-mode',k==='ranges'?'连续区间':'逐日明细',k,k===model.mode?'active':'')).join('')+
      button('annual-source-export','导出本类全部来源逐日 CSV')+'</div>'+
      note(basis+' 有回执不能证明已覆盖所有活动，空表或缺回执不能推断为零投放。与年度正式日批分开统计。')+
      '<div class="ry-tools">'+stats.join(' ')+'</div>'+table(header,rows,'没有符合筛选的日期。')+paging;
  }
  function sourceCSV(a,m){
    const section=sourceSections[m.section];
    const lines=[['美西日期','类别','来源','渠道','接口编号','来源状态','应有小时','已核小时','缺失小时',
      '版本发布时间（美西）','核验时间（美西）']];
    for(let i=0;i<annualSize;i++)for(const feed of m.feeds){
      const r=feed.days[i];
      lines.push([r.day,section,feed.label,feed.channel,feed.endpoint,sourceLabel(feed,r.state),
        r.expected,r.verified,r.missing,m.published.replace('T',' '),m.checked.replace('T',' ')]);
    }
    saveAnnualCSV(lines,'分来源核验-'+section+'-'+a.first+'至'+a.last+'-版本'+a.pin.release_id+'.csv');
  }
  function sourceTools(section){
    return '<div class="ry-bar"><h3>分来源核验</h3><div class="ry-tools">'+
      choose('annual-source-section',sourceSections,section,'选择核验类别')+button('annual-source-close','收起')+'</div></div>';
  }
  async function fetchSources(a,section){
    if(!Object.hasOwn(sourceSections,section))return;
    a.source?.controller.abort();
    const host=$('ry-annual-sources');
    const request=a.source={controller:new AbortController(),section};
    const {signal}=request.controller;
    const active=()=>a===annual&&a.source===request&&!signal.aborted&&host.isConnected&&annualActive(a.pin);
    const tools=sourceTools(section);
    host.innerHTML=tools+'<div role="status" class="ry-empty">正在核验'+sourceSections[section]+'…</div>';
    try{
      const data=await api('audit/annual-evidence',{...base(),section},'GET',signal);
      if(!active())return;
      const model=sourceModel(data,section,a);
      host.innerHTML=tools+sourceView(model);
      request.model=model;
    }catch{
      if(active())host.innerHTML=tools+'<div role="alert" class="ry-empty">本类来源暂时无法核实。'+
        button('annual-source-retry','重新读取')+'</div>';
    }
  }
  function sourceAction(a,k,v){
    if(k==='annual-sources')return fetchSources(a,'reports');
    const current=a.source;
    if(!current)return;
    if(k==='annual-source-retry')return fetchSources(a,current.section);
    if(k==='annual-source-section')return fetchSources(a,v);
    const host=$('ry-annual-sources');
    if(k==='annual-source-close'){
      current.controller.abort();a.source=null;host.innerHTML='';return;
    }
    const m=current.model;
    if(!m)return;
    if(k==='annual-source-export')return sourceCSV(a,m);
    if(k==='annual-source-page'&&integer(+v)&&+v>0)m.page=+v;
    else{
      if(k==='annual-source-feed'&&m.feeds.some(f=>f.key===v)){m.feed=v;m.filter='all';}
      else if(k==='annual-source-state'&&(v==='all'||Object.hasOwn(sourceStates,v)))m.filter=v;
      else if(k==='annual-source-mode'&&['days','ranges'].includes(v))m.mode=v;
      else return;
      m.page=1;
    }
    host.innerHTML=sourceTools(m.section)+sourceView(m);
  }
  function annualCSV(a){
    // Emit only validated evidence and fixed labels, never arbitrary source text.
    const lines=[['日期','报表','状态','行数','接收时间（美西）','补采建议']];
    for(let i=0;i<annualSize;i++)for(const feed of a.feeds){
      const r=feed.days[i],[label,tip]=annualStates[r.state];
      lines.push([r.day,annualNames[feed.key],label,r.rows,r.received_at?.replace('T',' '),tip]);
    }
    saveAnnualCSV(lines,'年度覆盖-'+a.first+'至'+a.last+'-版本'+a.pin.release_id+'.csv');
  }
  function saveAnnualCSV(lines,name){
    const csvCell=value=>{
      const s=String(value??'');
      return '"'+(/^\s*[=+\-@]/.test(s)?"'":'')+s.replaceAll('"','""')+'"';
    };
    const csv='\uFEFF'+lines.map(line=>line.map(csvCell).join(',')).join('\r\n')+'\r\n';
    const url=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
    const link=document.createElement('a');
    link.download=name;
    link.href=url;
    try{link.click();}finally{setTimeout(()=>URL.revokeObjectURL(url),1000);}
  }
  function annualActive(pin){
    const current=window.PilotV5?.releaseContext?.()||ctx;
    return state.tab==='annual'&&ctx.view==='sync'&&current.view==='sync'&&sameContext(current,pin)&&
      sameContext(ctx,pin)&&sameContext(snapshot,pin)&&pin.last===snapshot.last_closed;
  }
  function annualAction(key,v){
    const a=annual;
    if(state.tab!=='annual')return;
    if(key==='annual-retry')return paint();
    if(!a||!annualActive(a.pin))return;
    if(key.startsWith('annual-source'))return sourceAction(a,key,v);
    if(key==='annual-export')return annualCSV(a);
    if(key==='annual-page'&&Number.isSafeInteger(+v)&&+v>0)a.page=+v;
    else{
      if(key==='annual-show'&&Object.hasOwn(annualNames,v))Object.assign(a,{feed:v,filter:'gaps',mode:'ranges'});
      else if(key==='annual-mode'&&['days','ranges'].includes(v))a.mode=v;
      else if(key==='annual-feed'&&(v==='all'||Object.hasOwn(annualNames,v)))a.feed=v;
      else if(key==='annual-filter'&&(['gaps','all'].includes(v)||Object.hasOwn(annualStates,v)))a.filter=v;
      else return;
      a.page=1;
    }
    const list=$('ry-annual-list');
    list.innerHTML=annualList(a);
    if(key==='annual-show'||key==='annual-page')list.scrollIntoView?.({block:'start'});
    if(key!=='annual-show')list.querySelector(key==='annual-mode'?'[data-ry="annual-mode"].active':
      key==='annual-page'?'[data-ry="annual-page"]':'[data-ry-select="'+key+'"]')?.focus({preventScroll:true});
  }
  async function loadAnnual(target,token){
    const pin={...base(),stage:ctx.stage,last:snapshot.last_closed};
    if(!annualActive(pin))return;
    if(!pin.last){target.textContent='本版没有已结束的美西业务日，暂无法核对年度覆盖。';return;}
    const controller=annualRead=new AbortController();
    const active=()=>token===renderId&&target.isConnected&&annualActive(pin)&&!controller.signal.aborted;
    target.innerHTML='<div role="status" class="ry-empty">正在核对 365 天的商品与广告回执…</div>';
    try{
      const result=await api('audit/annual-coverage',base(),'GET',controller.signal);
      if(!active())return;
      const model=annualModel(result,pin);
      target.innerHTML=annualSummary(model);
      annual=model;
    }catch{
      if(active())target.innerHTML='<div role="alert" class="ry-empty">年度回执未能核实，请重新读取。　'+
        button('annual-retry','重新读取')+'</div>';
    }finally{
      if(annualRead===controller)annualRead=null;
    }
  }
  async function paint(){
    stopAnnual();
    const target=$('ry-table'), token=++renderId;
    if(!target)return;
    if(state.tab==='annual')return loadAnnual(target,token);
    target.innerHTML=`<div class="ry-empty">正在读取记录…</div>`;
    const key=state.tab,params={...base(),page:state.page};
    try {
      let result,content;
      if(key==='merchant'){
        if(!snapshot.last_closed){target.textContent='该版本尚无闭日数据。';return;}
        const pin={...base(),stage:ctx.stage};
        const current=()=>token===renderId&&sameContext(pin,ctx)&&ctx.view==='sync'&&state.tab===key;
        window.PilotSourceHub.mount(target,{first:snapshot.start_date,last:snapshot.last_closed,
          separateViews:typeof window.PilotV5?.openReview==='function',
          initial:state.merchantPanel,selected:panel=>{if(current())state.merchantPanel=panel;},
          preferred:ctx.end_date,release:pin.release_id,stage:pin.stage,store:pin.store_id,current,role:ctx.role,
          refreshAds:()=>api('ads/capture-refresh',{store_id:pin.store_id,release_id:pin.release_id},'POST'),
          request:(path,params={})=>api(path,{...params,store_id:pin.store_id,release_id:pin.release_id}),
          load:day=>api('audit/merchant-reference',{store_id:pin.store_id,release_id:pin.release_id,day})});
        return;
      }
      if(key==='history'){
        result=await api('releases',{store_id:ctx.store_id,before:state.before});
        content=history(result);
      }else if(key==='rechecks'){
        result=await api('sync/rechecks',base());
        content=calendar(result);
      }else if(key==='checks'){
        result=await api('audit/checks',params);
        content=stageRender(result);
      }else if(key==='scopes'){
        result=await api('audit/scopes',{...base(),start_date:state.singleScope?state.day:ctx.start_date,
          end_date:state.singleScope?state.day:ctx.end_date});
        content=scopes(result);
      }else if(key==='zeros'){
        result=await api('audit/zero-sales',{...params,day:state.day});
        content=zero(result);
      }else {
        result=await api('audit/interfaces',base());
        content=coverage(result);
      }
      if(token!==renderId||!target.isConnected)return;
      state.data=result;
      target.innerHTML=content;
    }catch(err){if(token===renderId)target.innerHTML=reportError(err);}
  }
  function details(title,subtitle,body) {
    const first=!dialog.open;
    dialog.innerHTML=`<header class="ry-bar"><div><h2 id="ry-dtitle">${html(title)}</h2>${note(subtitle)}</div>${button('close','关闭　×')}</header><div class="ry-detail">${body}</div>`;
    if(first)dialog.showModal();
  }
  function stamp(v) {
    if(typeof v==='boolean')return v?'已返回':'未返回';
    return Array.isArray(v)?html(v.join('、')):html(v);
  }
  function dayImpacts(data) {
    if (data.impact_scope !== 'store_day' || !data.impacts?.length) return '';
    const columns = [['amount','总销售额'],['spend','广告花费'],['ad_sales_amount','广告销售额'],
                     ['acos','ACOS'],['tacos','TACOS'],['roas','ROAS']];
    const numeric = (value, key, delta=false) => {
      if (value == null) return '—';
      const m = /^(-?)(\d+)\.(\d{2})$/.exec(String(value));
      if (!m) return '—';
      if (delta && value === '0.00') return '0.00';
      const digits=m[2].replace(/\B(?=(\d{3})+(?!\d))/g,',')+'.'+m[3];
      const prefix=m[1]?'−':delta?'+':'';
      if (key==='roas') return prefix+digits;
      if (key==='acos'||key==='tacos') return prefix+digits+(delta?' 个百分点':'%');
      return prefix+'$'+digits;
    };
    return data.impacts.map(day=>{
      const rows=columns.map(([key,label])=>{
        const m=day.metrics[key];
        const changed=m.delta==null ? m.old!==m.new : m.delta!=='0.00';
        return row(label,html(numeric(m.old,key)),changed?'<strong>'+html(numeric(m.new,key))+'</strong>':html(numeric(m.new,key)),
           '<span class="'+(changed?'ry-impact-diff':'ry-impact-flat')+'">'+html(numeric(m.delta,key,true))+'</span>');
      });
      return `<section class="ry-impact"><div class="ry-bar"><h3>${html(day.day)} · 全店 · 美西</h3>
        ${tag(causes[day.cause]||'原因待核','blue')}</div>
        <p class="ry-note ry-receipts"><span>前次接收 ${time(day.previous_received)}</span><span>本次接收 ${time(day.current_received)}</span></p>
        ${table(['指标','版本 #'+count(day.previous_id),'版本 #'+count(data.release_id),'变化'],rows)}
        ${note('变化量按未舍入的同日全店金额计算，再保留两位。下方共 '+count(day.changed_fields)+' 项子体字段变化。')}</section>`;
    }).join('');
  }
  const adKeys=['clicks','cost','orders','units','sales'];
  const adLabels=['点击','花费','订单','销量','广告销售额'];
  const adNames={placement:'广告位',product:'推广商品',search:'搜索词合计',keyword:'关键词搜索词',target:'商品投放搜索词'};
  function checkTitle(item){
    if(item.kind!=='sp_campaign_reports_v1')return checkName[item.kind]||item.kind;
    const n=item.summary?.window_days;
    return 'SP 广告报表 · '+(Number.isInteger(n)&&n>0?n+' 天归因':'归因窗待核');
  }
  function sourceBadge(z){
    const n=Object.values(z?.sources||{}).filter(x=>x?.source==='response').length;
    if(z?.extracted?.length)return tag('含提取件','warn');
    return n===4?tag('四路原包','blue'):tag('来源待核','warn');
  }
  function adFigure(f,v){
    const m=/^(-?)(\d+)(\.\d+)?$/.exec(String(v??''));
    if(!m)return '—';
    return m[1]+m[2].replace(/\B(?=(\d{3})+(?!\d))/g,',')+(m[3]||'');
  }
  function adMatrix(labels,values){
    const wide=table(['项目',...adLabels],labels.map((label,i)=>row(label,...adKeys.map(k=>adFigure(k,values[i]?.[k])))));
    const narrow=table(['指标',...labels],adKeys.map((k,i)=>row(adLabels[i],...values.map(v=>adFigure(k,v?.[k])))));
    return '<div class="ry-sp-matrix"><div class="ry-sp-wide">'+wide+'</div><div class="ry-sp-narrow">'+narrow+'</div></div>';
  }
  function adProof(z){
    const sources=z?.sources||{},t=z?.totals||{};
    const parts=['placement','product','keyword','target'];
    const extracted=parts.filter(k=>sources[k]?.source==='extracted').map(k=>adNames[k]);
    const issues=parts.filter(k=>!['complete','empty'].includes(sources[k]?.status)).map(k=>adNames[k]);
    const info=extracted.length?note(extracted.join('、')+'仅有提取明细，无法核验完整原始响应。'):'';
    const missing=issues.length?note('回执缺失或未收齐 · '+issues.join('、')+'。未返回的数值保留为 —。'):'';
    const base=['placement','product','search'];
    const details=parts.map(k=>{
      const s=sources[k]||{};
      const state=({complete:'已收齐',empty:'明确空回执',missing:'未收到',incomplete:'未收齐'})[s.status]||'待核';
      const source=s.source==='response'?'原始响应':s.source==='extracted'?'提取件':'来源待核';
      return '<li><div><b>'+adNames[k]+'</b> '+tag(source,s.source==='response'?'blue':'warn')+'</div><span>美西接收 '+time(s.received_pt)+'</span><span>'+state+' · '+count(s.received)+' / '+count(s.expected)+' 行 · '+count(s.pages)+' 页</span></li>';
    }).join('');
    return '<section class="ry-sp-proof"><div class="ry-bar"><h3>报表合计 · USD</h3>'+sourceBadge(z)+'</div>'+info+missing+
      adMatrix(base.map(k=>adNames[k]),base.map(k=>t[k]))+
      '<details><summary>查看四份回执和搜索词组成</summary><ul>'+details+'</ul>'+
      note('以下两路已计入搜索词合计，请勿重复累加。空回执与未返回分开记录。')+
      adMatrix(['关键词','商品投放'],[t.keyword,t.target])+'</details></section>';
  }
  function adDifferences(d,incomplete){
    const q=d.summary||{},r=q.reported_delta,m=q.movement_counts;
    if(d.detail_status==='unavailable'||!m||d.ad_evidence?.coverage!=='complete'){
      return '<div class="ry-gap-breakdown"><b>依据不足，未做完整差额比较</b>'+note('请先检查四份回执的接收行数和来源。缺项不能按零处理。')+'</div>';
    }
    const kind=d.subject.startsWith('not_returned_')?'单侧数值':'差额';
    const options=Object.fromEntries(Object.entries(types).map(([k,v])=>[k,m[k]==null?v:v+' · '+count(m[k])+' 个']));
    const messages={no_match:'没有匹配该活动 ID 和当前类别的记录',no_common:'两份报表没有共同活动，可切换到仅一侧返回的活动',empty:'此类别没有记录，请切换差异类型',page_empty:'此页没有记录，请返回上一页'};
    const empty=messages[d.detail_status]||'本次筛选没有匹配的活动';
    const grid=d.subject==='unknown'?table(['广告活动 ID','未返回指标'],d.items.map(x=>row(html(x.campaign_id),stamp(x.fields))),empty):
      table(['广告活动 ID',...adLabels.map(x=>x+kind)],d.items.map(x=>{
        const vals=x.delta||x.reported||{};
        return row(html(x.campaign_id),...adKeys.map((k,i)=>'<span data-label="'+adLabels[i]+'">'+adFigure(k,vals[k])+'</span>'));
      }),empty);
    const counts=[['traffic_only','仅点击或花费'],['attribution_only','仅订单、销量或销售额'],['both','两类都有']];
    const items=counts.map(([k,label])=>'<span>'+label+' <b>'+count(m[k])+' 个</b></span>').join('');
    const warnings=(q.unknown_campaigns?note('有 '+count(q.unknown_campaigns)+' 个共同活动缺失部分指标，以上分类仅统计已知变化。'):'')+
      (q.cost_gap_explained_by_common_campaigns&&(q.not_returned_left||q.not_returned_right)?note('单侧返回的活动在已返回侧花费均为零。花费差额来自共同活动。'):'')+
      (incomplete||d.ad_evidence?.incomplete_metrics?note('部分指标未返回，只比较已有依据的数值。'):'');
    return '<section class="ry-sp-delta"><div class="ry-bar"><h3>报表差额 · 左减右</h3>'+choose('pair',pairs,d.pair,'对比报表')+'</div>'+
      (r?adMatrix(['报表总差额','共同活动差额'],[r,q.common_delta]):'')+
      '<div class="ry-gap-breakdown"><b>共同活动 '+count(q.common_campaigns)+' 个中有 '+count(q.changed_campaigns)+' 个存在差异，'+count(m.cost)+' 个有花费差额</b>'+
      '<div class="ry-sp-counts">'+items+'</div>'+warnings+'</div>'+
      note('左侧未返回 '+count(q.not_returned_left)+' 个，右侧未返回 '+count(q.not_returned_right)+' 个。未返回侧不补零，差额不分摊到搜索词。')+'</section>'+
      '<section class="ry-sp-filter"><div class="ry-bar"><h3>广告活动明细</h3><small>筛选只影响下表</small></div><div class="ry-tools">'+
      choose('subject',options,d.subject,'差异类型')+search('detail',selected.search,'搜索广告活动 ID')+
      (selected.search||d.subject!=='changed'?button('reset-difference','重置筛选','','link'):'')+'</div></section>'+
      grid+pager(d,'dpage');
  }
  function compare(d){
    const ad=d.kind==='sp_campaign_reports_v1';
    const incomplete=selected.mode!=='changes'&&selected.item?.outcome==='insufficient';
    const scope=incomplete?note('回执不完整，无法核对所选版本的全部日期。'):
      d.same_inputs===false?note('本次核对使用了其他批次，仅供历史回查。请按所选版本的批次核对当前数值。'):
      d.same_inputs===true?note('本次核对包含所选版本同日期的商品批次。'):'';
    const period=d.kind==='period_v1' && selected.mode!=='changes';
    const span=period?(d.first||selected.item?.first)+' 至 '+(d.last||selected.item?.last):'';
    const headings=period?['逐日合计','区间请求']:selected.mode==='changes'?['原值','新值']:['左侧','右侧'];
    if(!ad)return scope+table([period?'美西核对区间':'美西日期','子 ASIN','字段',...headings],d.items.map(x=>
      row(html(period?span:x.day||selected.item?.last),html(x.asin),html(fieldNames[x.field]||x.field),stamp(x.left),stamp(x.right))),
      incomplete?'依据不足，未完成差异比较':selected.search?'没有符合筛选条件的差异记录':'未发现字段差异')+pager(d,'dpage');
    return adDifferences(d,incomplete);
  }
  async function drill(){
    const s=selected, token=++detailId;
    const params={...base(),page:s.page,pair:s.pair,subject:s.subject,
      ...(s.mode==='changes'?{child_asin:s.search}:{search:s.search})};
    const item=s.item,ad=item?.kind==='sp_campaign_reports_v1';
    const title=s.mode==='roster'?'SP 否定投放 · 活动覆盖':
      s.mode==='changes'?'版本 #'+s.id+' · 字段变化':s.mode==='interface'?'广告接口 #'+s.id:checkTitle(item);
    const redraw=ad&&dialog.open?dialog.querySelector('.ry-sp-proof'):null;
    const expanded=redraw?.querySelector('details')?.open;
    const oldTop=redraw?dialog.scrollTop:0;
    if(!redraw)details(title,'正在核对当前版本…','');
    try {
      if(s.mode==='roster'){
        const result=await api('audit/campaign-coverage',base());
        if(token!==detailId)return;
        return details(title,'美西时间 · 发布版与最新台账包含重叠记录。以下分批回执不能相加，也无法代表同一秒的全店状态。',rosterView(result));
      }
      if(s.mode==='interface'){
        const result=await api('audit/interfaces',{...base(),endpoint_id:s.id});
        if(token!==detailId)return;
        if(!result.items[0]||result.items[0].id!==Number(s.id))throw Error('未取得对应接口的证据');
        Object.assign(s,{record:result.items[0],fieldVersion:result.release_id,contract:result.contract});
        return renderFields(s);
      }
      const url=s.mode==='changes'?'releases/'+s.id+'/changes':'audit/checks/'+s.id;
      if(s.mode==='changes')params.release_id=Number(s.id);
      const data=await api(url,params);
      if(token!==detailId)return;
      if(s.window){
        // This check may be on a different page of the historical ledger.
        const proof=data.product_summary;
        if(!sameContext(ctx,s.pin)||data.id!==s.id||data.kind!==item.kind||data.same_inputs!==true||
            data.first!==item.first||data.last!==item.last||data.page!==s.page||
            !proof||proof.difference_count!==s.window.difference_count||
            (s.window.days>1&&proof.days!==s.window.days)||
            (!s.search&&data.total!==s.window.difference_count)){
          throw Error('明细与本版核对记录不一致，已停止展示。请更新对账状态。');
        }
        item.summary=proof;
      }
      const heads=s.mode==='changes'?'对照上个版本，同一业务日、同一子体。ACOS 和 TACOS 保留小数原值。':
        html(item.first)+' 至 '+html(item.last)+' 美西 · '+html(outcome[item.outcome]);
      let summary='';
      if(s.mode==='changes')summary=dayImpacts(data)||note(html(causes[data.items[0]?.cause]||'本次没有可显示的字段变化。'));
      else if(ad) {
        summary=adProof(data.ad_evidence);
      }else {
        const z=item.summary;
        const single=data.kind==='daily_recheck_v1', bySide=data.daily_comparison;
        const totals=single?[[bySide?.left,'左侧批次'+(data.selected_side==='left'?' · 本版':'')],
          [bySide?.right??z.control_totals,'右侧批次'+(data.selected_side==='right'?' · 本版':'')]]:
          [[z.daily_totals,'逐日合计'],[z.control_totals,'区间请求']];
        const visible=totals.filter(([r])=>r);
        const columns=[['amount','销售额','$',''],['spend','广告花费','$',''],['ad_sales_amount','广告销售额','$',''],
          ['acos','ACOS','','%'],['tacos','TACOS','','%'],['roas','ROAS','','']];
        function asText(r,[key,,prefix,suffix]){
          const m=/^(-?)(\d+)(\.\d+)?$/.exec(String(r[key]??''));
          if(!m)return '—';
          return m[1]+prefix+m[2].replace(/\B(?=(\d{3})+(?!\d))/g,',')+(m[3]||'')+suffix;
        }
        const rows=visible.map(([r,v])=>row(v,...columns.map(c=>asText(r,c))));
        const stacked=columns.map(c=>row(c[1],...visible.map(([r])=>asText(r,c))));
        const effective=Number.isSafeInteger(z.effective_asins)?'其中 '+count(z.effective_asins)+' 个有效子体。':'';
        const rule=single?'逐条核对包含源三率。':effective+'逐日与区间只核对可加总字段。';
        summary=note(`核对 ${count(z.rows)} 行，${count(z.fields?.length)} 个字段。${rule}下表三率由各自总额计算。${z.missing_days?.length?'缺少 '+html(z.missing_days.join('、')):''}`)
          +(visible.length?`<div class="ry-proof-wide">${table(['来源',...columns.map(c=>c[1])],rows)}</div>
            <div class="ry-proof-narrow">${table(['指标',...visible.map(([,v])=>v)],stacked)}</div>`:note('缺少独立核对回执'));
      }
      const query=s.mode==='changes'?'输入完整子 ASIN':ad?'搜索广告活动 ID':'搜索子 ASIN';
      details(title,heads,summary+(ad?'':search('detail',s.search,query))+compare(data));
      if(ad){
        if(expanded)dialog.querySelector('.ry-sp-proof details').open=true;
        dialog.querySelector('.ry-detail > .ry-scroll')?.classList.add('ry-sp-activities');
        dialog.scrollTop=oldTop;
      }
      if(s.mode==='changes')dialog.querySelector('.ry-detail > .ry-scroll')?.classList.add('ry-field-history');
    }catch(err){if(token===detailId)details(title,'无法读取明细',reportError(err));}
  }
  // Capacity is live, not release-bound. Only the sync administrator may
  // request it, and neither upstream error text nor server paths are rendered.
  const MiB=1024**2;
  const capacityLabels={ok:'未触发预警',near:'接近保护线',blocked:'达到保护线',unknown:'需确认'};
  const integer=x=>Number.isSafeInteger(x)&&x>=0;
  const validLimit=x=>integer(x)&&x>0&&Number.isSafeInteger(x*MiB);
  const capacities=new Intl.NumberFormat('en-US',{maximumFractionDigits:2});
  const units=(value,factor)=>{
    if(!integer(value))return '—';
    const label=factor===MiB?' MiB':' GiB';
    return (value&&value<factor?'不足 1':capacities.format(value/factor))+label;
  };
  const receiptClock=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',
    day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
  function measuredAt(value){
    if(typeof value!=='string'||!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?-0[78]:00$/.test(value)||
       !Number.isFinite(Date.parse(value)))return null;
    const stamp=receiptClock.format(Date.parse(value));
    return stamp===value.slice(0,19).replace('T',' ')?stamp+' 美西':null;
  }
  function capacityView(d, store){
    const observed=measuredAt(d?.observed_at),verified=measuredAt(d?.verified_at);
    if(!observed||d.store_id!==store||d.timezone!=='America/Los_Angeles'||!integer(d.database_bytes)||!d.database_bytes)
      throw Error('invalid_capacity_reading');
    const disk=d.disk;
    const used=d.database_bytes;
    const recorded=!!verified&&Date.parse(d.verified_at)<=Date.parse(d.observed_at);
    const hasSnapshot=[d.product_source,d.terms_source].includes('snapshot');
    const stale=hasSnapshot&&(!recorded||Date.parse(d.observed_at)-Date.parse(d.verified_at)>86400000);
    const diskOK=integer(disk?.free_bytes)&&integer(disk?.total_bytes)&&disk.total_bytes>0&&disk.total_bytes>=disk.free_bytes;
    function assess(label,data,source,isDisk=false){
      const limit=isDisk?data?.reserve_mib:data?.limit_mib;
      const verifiedSource=source==='snapshot'&&recorded;
      const runtime=source==='runtime';
      const known=validLimit(limit)&&(runtime||verifiedSource);
      const remaining=data?.remaining_bytes;
      const expected=isDisk?disk?.free_bytes-limit*MiB:limit*MiB-used;
      const status=isDisk?remaining<0:remaining<=0;
      const state=status?'blocked':remaining<=1024*MiB?'near':'ok';
      const valid=known&&(!isDisk||diskOK)&&Number.isSafeInteger(remaining)&&remaining===expected&&state===data?.state;
      return {label,state:valid?state:'unknown',limit:known?limit:null,remaining:valid?remaining:null,
        source:runtime?'运行设置':verifiedSource?(stale?'部署快照 · 阈值需复核':'部署时核实'):'设置待确认',isDisk};
    }
    const rows=[assess('商品表现',d.product,d.product_source),
      assess('搜索词、SP 商品与品牌日报',d.terms,d.terms_source==='snapshot'?'snapshot':'unknown'),
      assess('数据盘',disk,d.product_source,true)];
    const warning=['blocked','near','unknown','ok'].find(k=>rows.some(r=>r.state===k)||(k==='unknown'&&stale));
    const title=stale?'阈值需复核':{blocked:'按登记值已触及保护线',near:'可用余量接近保护线',unknown:'部分容量信息需确认',ok:'三项余量均高于预警线'}[warning];
    const message=rows.filter(r=>r.state!=='ok').map(r=>r.label+' · '+
      (r.state==='blocked'&&r.isDisk?'低于预留量':capacityLabels[r.state])).join('　');
    const metric=(label,value,tip)=>'<div><span>'+html(label)+'</span><strong>'+html(value)+'</strong>'+note(tip)+'</div>';
    const body=rows.map(r=>{
      const missing=r.remaining===null;
      const status=r.state==='blocked'&&r.isDisk?'低于预留量':capacityLabels[r.state];
      const cutoff=r.limit===null?'未取得有效设置':r.isDisk?
        (diskOK?'可用 '+units(disk.free_bytes,MiB)+' − ':'')+'采集器预留 '+count(r.limit)+' MiB':
        '采集暂停线 '+count(r.limit)+' MiB − 已用 '+units(used,MiB);
      const amount=missing?'余量未核实':(r.remaining<0?(r.isDisk?'低于预留 ':'超出 '):'剩余 ')+units(Math.abs(r.remaining),MiB);
      const gauge=missing?'':'<progress aria-label="'+r.label+(r.isDisk?'数据盘已用及预留':'全库占用')+
        '" max="'+(r.isDisk?disk.total_bytes:r.limit*MiB)+'" value="'+
        (r.isDisk?disk.total_bytes-Math.max(0,r.remaining):Math.min(used,r.limit*MiB))+'"></progress>';
      return '<section data-capacity="'+r.state+'"><div class="ry-cap-row"><h3>'+r.label+'</h3>'+tag(status)+
        '<b>'+amount+'</b></div>'+gauge+'<div class="ry-cap-row">'+note(cutoff)+note(r.source)+'</div></section>';
    }).join('');
    return '<div class="ry-capacity" data-capacity-status="'+warning+'">'+
      '<div class="ry-cap-row">'+note('查询时间　'+observed)+button('capacity-refresh','刷新容量')+'</div>'+
      '<div class="ry-cap-summary" role="status"><strong>'+title+'</strong>'+ (message?note((stale?'按登记值估算　':'')+message):'')+'</div>'+
      '<div class="ry-cap-values">'+metric('PostgreSQL 全库占用',units(used,MiB),'商品与广告日报共用同一数据库')+
      metric('数据盘当前可用',diskOK?units(disk.free_bytes,1024**3):'—',diskOK?'总容量 '+units(disk.total_bytes,1024**3):'未取得磁盘读数')+'</div>'+
      (stale?'<p class="ry-cap-caution">'+(recorded?'上次核实已超过 24 小时，保护线按部署快照显示。':'部署设置核实时间不可用。')+'</p>':'')+
      '<div class="ry-cap-limits">'+body+'</div>'+
      note('暂停线由采集程序设置。商品和广告日报的余量不能相加。数据盘可用空间低于预留量时，商品采集也会等待。')+
      note('剩余不超过 1,024 MiB 时预警。容量读数无法确认任务是否暂停，请核对各项回包时间。')+
      (recorded?note('部署设置核实时间　'+verified):'')+'</div>';
  }
  let capacityRequest;
  function canSeeCapacity(current){
    return current?.role==='admin'&&current.view==='sync'&&current.store_id===ctx?.store_id&&ctx?.role==='admin'&&ctx.view==='sync';
  }
  function clearCapacity(){
    if(selected?.mode!=='capacity')return;
    capacityRequest?.abort();
    capacityRequest=null;
    selected=null;
    dialog.innerHTML='';
  }
  async function showCapacity(){
    if(!canSeeCapacity(window.PilotV5?.releaseContext?.())||capacityRequest)return;
    const store=ctx.store_id,token=++detailId;
    const controller=capacityRequest=new AbortController();
    const title='容量与采集保护',subtitle='当前全库读数 · 不随所选日期或经营版本变化';
    selected={mode:'capacity'};
    details(title,subtitle,'<div class="ry-empty" role="status">正在读取当前容量…</div>');
    const valid=()=>dialog.open&&detailId===token&&selected?.mode==='capacity'&&
      controller===capacityRequest&&canSeeCapacity(window.PilotV5?.releaseContext?.());
    try{
      const data=await api('sync/capacity',{store_id:store},'GET',controller.signal);
      if(valid())details(title,subtitle,capacityView(data,store));
    }catch{
      if(valid())details(title,subtitle,'<div class="ry-empty" role="alert">当前容量未能核实，请稍后重试。　'+
        button('capacity-refresh','重新读取')+'</div>');
    }finally{
      if(controller===capacityRequest)capacityRequest=null;
    }
  }
  window.addEventListener?.('pilot-v6-context',e=>{
    if(state.tab==='annual'&&(e.detail?.view!=='sync'||!sameContext(e.detail,ctx)))stopAnnual();
    if(selected?.mode==='capacity'&&!canSeeCapacity(e.detail))close();
    if(sameContext(e.detail,snapshot) && e.detail.server_today>snapshot.server_today){
      // The date strip can advance before the new day's first release.
      // Yesterday's receipt must not keep its "today" label in the header.
      flags({...snapshot,server_today:e.detail.server_today});
      if(snapshot.live&&snapshot.live.server_today<e.detail.server_today){
        snapshot.live=null;
        set('ry-progress',unknownProgress);
      }
    }
  });
  function close(){detailId++;dialog?.close();clearCapacity();}
  function action(event){
    const b=event.target.closest('[data-ry]');
    if(!b)return;
    const v=b.dataset.value, k=b.dataset.ry;
    if(k?.startsWith('annual-'))return annualAction(k,v);
    if(k==='close')return close();
    if(k==='capacity'||k==='capacity-refresh')return showCapacity();
    if(k==='hours')return window.PilotV6Products?.open({...ctx,view:'sync',tab:'hours'});
    if(k==='source-filter'){state.filter=state.filter===v?'':v;return filterLedger();}
    if(selected?.mode==='interface'&&selected.record){
      if(k==='field-origin'){Object.assign(selected,{channel:v,fieldFilter:'',fieldKeyword:''});return renderFields(selected);}
      if(k==='field-filter'){selected.fieldFilter=selected.fieldFilter===v?'':v;$('ry-field-result').innerHTML=fieldResult(selected);return;}
      if(k==='field-clear'){selected.fieldKeyword='';return renderFields(selected);}
    }
    if(k==='scope-range'||k==='scope-day'){state.singleScope=k==='scope-day';return paint();}
    if(k==='retry'){if(dialog.open)return drill();if(!state.busy)state.remark='';return load(ctx);}
    if(k==='pair-day'&&state.tab==='rechecks'&&v===state.calendarDay)return recheckPair(b);
    if(k==='calendar-day'&&state.tab==='rechecks'){
      state.calendarDay=v;
      const day=state.data.items.find(x=>x.day===v);
      if(!day)return;
      document.querySelectorAll('#ry-table [data-ry="calendar-day"]').forEach(el=>el.setAttribute('aria-pressed',String(el===b)));
      $('ry-day-detail').innerHTML=dayDetail(day);
      if(matchMedia('(max-width:740px)').matches)$('ry-day-detail').scrollIntoView({block:'nearest'});
      return;
    }
    if(k==='refresh')return refresh(ctx);
    if(k==='latest'){
      if(!window.PilotV5.followLatest)return switchTo(+v,'latest');
      intent++;
      return window.PilotV5.followLatest();
    }
    if(k==='switch')return switchTo(+v);
    if(k==='tab'){
      if(!Object.hasOwn(menu,v))return;
      if(v==='annual'||state.tab==='annual')annualRoute(v==='annual');
      state.tab=v;state.page=1;state.before=null;state.stack=[];
      return chrome();
    }
    if(k==='window-check'){
      if(state.tab!=='checks'||ctx.view!=='sync'||!sameContext(ctx,snapshot))return;
      const proof=productWindows(snapshot).find(x=>x.check_id&&x.check_id===v);
      if(!proof)return;
      selected={mode:'check',id:v,window:proof,pin:{...base(),stage:ctx.stage},page:1,search:'',
        item:{id:v,kind:proof.days===1?'daily_recheck_v1':'period_v1',
          first:proof.first,last:proof.last,outcome:proof.status}};
      return drill();
    }
    if(k==='check'||k==='changes'||k==='interface'||k==='roster'){
      selected={id:v,mode:k,page:1,search:'',item:state.data.items.find(x=>x.id===v),pair:'placement_minus_search',subject:'changed'};
      if(k==='check'&&!selected.item)return;
      return drill();
    }
    if(k==='dpage'){selected.page=+v;return drill();}
    if(k==='detail-clear'){selected.page=1;selected.search='';return drill();}
    if(k==='reset-difference'){selected.page=1;selected.search='';selected.subject='changed';return drill();}
    if(k==='coverage-clear'){state.keyword='';return filterLedger();}
    if(k==='page')state.page=+v;
    if(k==='next'){state.stack.push(state.before);state.before=+v;}
    if(k==='prev')state.before=state.stack.pop();
    return paint();
  }
  function bind(box){
    box.addEventListener('click',action);
    box.addEventListener('change',e=>{
      const k=e.target.dataset.rySelect,v=e.target.value;
      if(!k)return;
      if(k.startsWith('annual-'))return annualAction(k,v);
      if(k==='subject'||k==='pair'){
        if(k==='pair'){selected.subject='changed';selected.search='';}
        selected[k]=v;selected.page=1;return drill();
      }
      if(k==='filter')state.filter=v;
      if(k==='date'){
        if(!v||!e.target.validity.valid)return;
        state.day=v;
      }
      state.page=1;
      paint();
    });
    box.addEventListener('submit',e=>{
      if(!e.target.dataset.rySearch)return;
      e.preventDefault();
      const value=e.target.querySelector('input').value.trim();
      if(e.target.dataset.rySearch==='field'){selected.fieldKeyword=value;return renderFields(selected);}
      if(e.target.dataset.rySearch==='detail'){selected.search=value;selected.page=1;return drill();}
      state.keyword=value;
      if(e.target.dataset.rySearch==='coverage')return filterLedger();
      paint();
    });
  }
  function notify(msg){
    state.remark=msg;
    set('ry-receipt',msg);
    if(typeof window.showToast==='function')window.showToast(msg);
  }
  function sameContext(a,b){
    return a&&b&&a.store_id===b.store_id&&a.stage===b.stage&&a.release_id===b.release_id;
  }
  function sameIntent(a,b) {
    return sameContext(a,b)&&['view','start_date','end_date','category','parent_asin','role','historyPinned']
      .every(k=>a[k]===b[k]);
  }
  async function switchTo(id,mode='history') {
    const n=++intent, origin={...ctx};
    const finish=window.PilotV5.beginSelection?.();
    const next={store_id:origin.store_id,stage:origin.stage,release_id:id};
    try{
      const info=await api('sync',{store_id:origin.store_id,release_id:id});
      if(n!==intent||finish?.current?.()===false||!sameIntent(origin,window.PilotV5.releaseContext()))return;
      if(!sameContext(info,next))throw Error('版本不可用');
      close();
      state.remark='已切换到版本 #'+id+'，其他视图将使用同一版本。';
      await window.PilotV5.applyRelease({...next,start_date:info.start_date,end_date:info.end_date,last_closed:info.last_closed,
        intraday:info.intraday,server_today:info.server_today,server_time:info.server_time},{mode});
      if(n===intent&&sameContext(next,window.PilotV5.releaseContext()))return load(window.PilotV5.releaseContext(),info);
    }catch(e){if(n===intent&&finish?.current?.()!==false)notify(e.message);}
    finally{finish?.();}
  }
  async function load(context,receipt=null){
    if(window.RuiyiFocus?.enabled===true)return;
    const n=++seq;
    if(annualRead||annual)stopAnnual();
    if(context.view==='sync'&&window.location?.href){
      const panel=new URL(window.location.href).searchParams.get('panel');
      if(panel==='annual')state.tab='annual';
      else if(state.tab==='annual')state.tab='checks';
    }
    const verified=!!receipt && sameContext(receipt,context);
    if(snapshot && !sameContext(snapshot,context)){
      // The date strip already shows the selected version. Never present
      // amounts or actions from the previous version below that strip.
      ++renderId;
      if(!verified&&!state.busy)state.remark='';
      if(context.view==='sync'){
        $('tab-sync').innerHTML='<div class="ry-center ry-box" role="status" aria-busy="true">正在核对版本 #'+
          html(context.release_id)+' 的记录…</div>';
      }
      if(verified)flags(receipt);
      else{
        set('sidebarLastSync','本版接收时间待核');
        set('headerLastSync','本版接收时间待核');
      }
    }
    if(selected?.mode==='capacity'&&!canSeeCapacity(context))close();
    if(selected?.window&&!sameContext(context,selected.pin)){
      close();
      selected=null;
    }
    ctx={...context};
    if(!dialog){
      // Older shells have no independent review sections. Their existing
      // deep links must still land directly on the requested evidence.
      if(!window.PilotV5?.openReview && ['execution','terms'].includes(entry)){
        state.tab='merchant';
        state.merchantPanel=entry;
      }
      dialog=document.createElement('dialog');
      dialog.className='ry-drawer ry-center';
      dialog.setAttribute('aria-labelledby','ry-dtitle');
      document.body.append(dialog);
      bind(dialog);
      dialog.addEventListener('close',()=>{if(!dialog.open){detailId++;clearCapacity();}});
      bind($('tab-sync'));
    }
    try{
      const [data,live]=await Promise.all([verified?receipt:api('sync',base()),
        ctx.view==='sync'?api('sync',{store_id:ctx.store_id}).catch(()=>null):null]);
      if(n!==seq)return;
      if(!sameContext(ctx,data))throw Error('所选版本不可用');
      ctx=window.PilotV5.syncCalendar?.(data)||ctx;
      if(n!==seq)return;
      const current=live&&live.store_id===data.store_id&&live.stage===data.stage&&
        Number.isSafeInteger(live.release_id)&&live.release_id>=data.release_id&&
        (!live.timezone||live.timezone==='America/Los_Angeles')&&live.server_today>=data.server_today&&
        (!ctx.server_today||live.server_today>=ctx.server_today)&&
        (!live.server_time||measuredAt(live.server_time)&&live.server_time.slice(0,10)===live.server_today);
      snapshot={...data,live:current?live:null};
      flags(data);
      if(!state.day||state.day<data.start_date||state.day>data.end_date)
        state.day=ctx.end_date>=data.start_date&&ctx.end_date<=data.end_date?ctx.end_date:data.end_date;
      if(ctx.view==='sync')return chrome();
    }catch(e){
      if(n!==seq)return;
      flags(null);
      if(ctx.view==='sync')$('tab-sync').innerHTML=`<div class="ry-center ry-box">${reportError(e)}</div>`;
    }
  }
  async function refresh(context){
    if(window.RuiyiFocus?.enabled===true)return;
    if(state.busy||context.role!=='admin')return;
    const n=intent, origin={...context};
    const current=()=>n===intent&&sameIntent(origin,window.PilotV5.releaseContext());
    state.busy=true;
    const trigger=$('tab-sync').querySelector('[data-ry="refresh"]');
    if(trigger)trigger.disabled=true;
    notify('正在请求产品表现，已核对版本继续可用。');
    try{
      const args={store_id:context.store_id};
      let r=await api('sync/refresh',args,'POST');
      const reused=r.status==='checked';
      for(let i=0;i<40&&!['checked','failed'].includes(r.status);i++){
        if(!current())return notify('已切换查看范围，可在同步中心查看商品任务状态。');
        set('ry-receipt',(statuses[r.status]||'等待采集')+' · 第 '+r.attempt+' 次尝试 · 上次接收 '+time(r.last_success));
        await new Promise(done=>setTimeout(done,2500));
        r=await api('sync/tasks/'+r.task,args);
      }
      if(r.status!=='checked')return notify(r.status==='failed'?'本次采集失败，保留原版本和接收时间。':'采集任务尚未结束，稍后可更新状态。');
      if(!Number.isSafeInteger(r.release)||r.release<1||!r.new_batch||r.new_batch!==r.visible_batch)
        return notify('采集记录已留存，未替换当前版本。');
      const changed='查看范围已切换，新版本可在版本记录中查看。';
      if(!current())return notify(changed);
      if(origin.historyPinned)return notify('商品任务已核，仍在回看当前版本。点击「查看最新」切换。');
      const info=await api('sync',{store_id:context.store_id,release_id:r.release});
      if(!current())return notify(changed);
      if(!sameContext(info,{...origin,release_id:r.release})||info.stage!==r.stage)throw Error('采集范围不一致');
      if(info.intraday!==true||!info.server_today||info.end_date!==info.server_today||
         info.server_today<window.PilotV5.releaseContext().server_today)
        return notify('已跨日或今日批次尚未发布，保留原版本。');
      state.remark=(reused?'复用已完成任务':'采集已核对')+' · 版本 #'+r.release+' · 美西接收 '+time(info.received_at);
      await window.PilotV5.applyRelease({release_id:r.release,stage:r.stage,store_id:context.store_id,
        start_date:info.start_date,end_date:info.end_date,last_closed:info.last_closed,intraday:info.intraday,
        server_today:info.server_today,server_time:info.server_time},{mode:'latest'});
      if(n!==intent||!sameContext(info,window.PilotV5.releaseContext()))return;
      await load(window.PilotV5.releaseContext(),info);
      if(n===intent&&typeof window.showToast==='function')window.showToast(state.remark);
    }catch(e){if(current())notify(e.message+'。保留原版本和接收时间。');}
    finally{
      state.busy=false;
      const b=$('tab-sync').querySelector('[data-ry="refresh"]');
      if(b){b.disabled=false;b.textContent='重新采集今日商品';}
    }
  }
  // Review pages are independent of the background sync/calendar request. Bind all
  // reads, including delayed responses and drill-downs, to the exact rendered scope.
  let reviewSession, transfer, parked, historyReturn=false;
  // A single in-memory return point keeps the original receipt, paging and
  // scroll offsets together. No search term or ad identifiers go into URLs.
  window.addEventListener?.('popstate',event=>{
    historyReturn=!!event.state?.reviewNavigation;
    setTimeout(()=>{historyReturn=false;},0);
  },true);
  const reviewNames={'ad-timeline':'广告时间轴','term-insights':'搜索词洞察'};
  function leaveReview(){
    reviewSession?.controller.abort();
    reviewSession=null;
    if(!transfer&&!historyReturn)parked=null;
  }
  function reviewKey(context){
    return JSON.stringify([context.store_id,context.stage,context.release_id,context.start_date,
      context.end_date,context.role,context.canOperate,context.server_today]);
  }
  function pickProduct(container,context,focus){
    const terms=context.view==='term-insights';
    const parents=[...new Set(focus.parents)].filter(id=>/^[A-Z0-9]{10}$/.test(id));
    const shell=document.createElement('div');
    shell.className='ry-center ry-box ry-business';
    shell.setAttribute('data-focus-picker',context.view);
    const title=terms?'选择商品查看搜索词':'选择商品查看广告时间轴';
    const hint=terms?'按商品核对原词、来源广告组和每日表现。':
      '进入相关广告后展开活动，选择广告组查看操作时间轴、预算与出价。';
    shell.innerHTML='<header class="ry-business-head"><h2>'+title+'</h2><span class="ry-business-caption">'+
      html(focus.label||'四父体试点')+' · 美西 '+html(context.start_date)+' 至 '+html(context.end_date)+'</span></header>'+
      '<div class="ry-business-body"><p>'+hint+'</p><div class="ry-bar"></div></div>';
    const choices=shell.querySelector('.ry-bar');
    const add=(label,asin)=>{
      const button=document.createElement('button');
      button.type='button';
      button.className=asin?'ry-btn':'ry-btn ry-cta';
      button.setAttribute('data-focus-product',asin||'matrix');
      button.textContent=label;
      button.onclick=()=>{
        if(!shell.isConnected||!window.PilotV5?.openProducts)return;
        if(!asin)return window.PilotV5.openProducts();
        return window.PilotV5.openProducts(asin,terms?'terms':'campaigns',false,{level:'parent'});
      };
      choices.append(button);
    };
    for(const id of parents)add('父体 '+id,id);
    add('到商品矩阵选子体');
    container.replaceChildren(shell);
  }
  async function review(container,context) {
    if(!container||!Object.hasOwn(reviewNames,context?.view))return;
    if(window.RuiyiFocus?.enabled===true){
      leaveReview();
      return pickProduct(container,context,window.RuiyiFocus);
    }
    const pin={...context}, k=reviewKey(pin), timeline=pin.view==='ad-timeline';
    if(reviewSession?.key===k && reviewSession.container===container && reviewSession.panel.isConnected &&
       reviewSession.executionOnly===!!pin.executionOnly)
      return;
    leaveReview();
    const inbound=transfer?.view===pin.view && transfer.key===k ? transfer : null;
    transfer=null;
    if((inbound?.resume||historyReturn)&&parked?.key===k&&parked.container===container&&
       parked.panel.isConnected&&parked.executionOnly===!!pin.executionOnly){
      const saved=parked;
      parked=null;
      reviewSession=saved;
      saved.controller=new AbortController();
      container.querySelector('[data-review-return]')?.remove();
      for(const [node,x,y] of saved.offsets){node.scrollLeft=x;node.scrollTop=y;}
      if(saved.focus?.isConnected)saved.focus.focus({preventScroll:true});
      saved.offsets=null;saved.focus=null;
      return;
    }
    if(!inbound)parked=null;
    const target=inbound?.scope;
    const shell=document.createElement('div');
    shell.className='ry-center ry-box ry-business';
    shell.innerHTML='<header class="ry-business-head"><h2>'+reviewNames[pin.view]+
      '</h2><span class="ry-business-caption"></span><div class="ry-business-tools"></div></header><div class="ry-business-body"></div>';
    container.replaceChildren(shell);
    const panel=shell.querySelector('.ry-business-body');
    const toolbar=shell.querySelector('.ry-business-tools');
    const caption=shell.querySelector('.ry-business-caption');
    const session={controller:new AbortController(),key:k,container,panel,view:pin.view,executionOnly:!!pin.executionOnly};
    reviewSession=session;
    const current=()=>reviewSession===session&&!session.controller.signal.aborted&&panel.isConnected;
    if(inbound&&parked?.key===k){
      const back=document.createElement('button');
      back.setAttribute('data-review-return','');back.type='button';back.className='ry-btn link';
      back.textContent=timeline?'← 返回原词':'← 返回时间轴';
      back.onclick=()=>{
        if(!current()||parked?.key!==k)return;
        transfer={key:k,view:parked.view,resume:true};
        try{window.PilotV5.openReview(parked.view,parked.executionOnly?'execution':undefined);}
        finally{transfer=null;}
      };
      shell.querySelector('.ry-business-head').prepend(back);
    }
    const query={store_id:pin.store_id,release_id:pin.release_id};
    const validDate=s=>typeof s==='string'&&/^\d{4}-\d\d-\d\d$/.test(s)&&Number.isFinite(Date.parse(s))&&
      new Date(s).toISOString().slice(0,10)===s;
    const go=(view,row,period)=>{
      if(!current()||typeof window.PilotV5?.openReview!=='function')return;
      const scope={ad_type:row.ad_type,campaign_id:row.campaign_id,group_id:row.group_id||row.ad_group_id,
        group:row.group_name||row.name,profile_id:row.profile_id};
      if(!['SP','SB','SD'].includes(scope.ad_type)||![scope.group_id,scope.campaign_id].every(
        id=>typeof id==='string'&&/^[1-9]\d{0,30}$/.test(id)))return;
      if(period){
        const {start,end,day}=period;
        if(!validDate(start)||!validDate(end)||start>end||start<pin.start_date||end>pin.end_date||
            day!=null&&(!validDate(day)||day<start||day>end))return;
        Object.assign(scope,{start,end,day});
      }
      const main=container.closest('main');
      session.offsets=[main,...panel.querySelectorAll('.rev-group-list,.rev-stream,.trp-scroll,.trp-cells')]
        .filter(Boolean).map(node=>[node,node.scrollLeft,node.scrollTop]);
      session.focus=document.activeElement;
      parked=session;
      transfer={key:k,view,scope};
      try{window.PilotV5.openReview(view);}finally{transfer=null;}
    };
    const options={
      current,store:pin.store_id,stage:pin.stage,release:pin.release_id,role:pin.role,
      start:pin.start_date,end:pin.end_date,today:pin.server_today,scope:target,toolbar,caption,
      executionOnly:pin.executionOnly===true,
      request:async (path,params={})=>{
        if(!current())throw Error('范围已切换');
        const signal=session.controller.signal;
        const result=await api(path,{...params,...query},'GET',signal);
        if(!current()||signal.aborted||!sameContext(pin,path==='ads/groups'?result.meta:result))throw Error('数据范围不一致');
        return result;
      },
      openTimeline:(row,period)=>go('ad-timeline',row,period),
      openTerms:(row,period)=>go('term-insights',row,period),
      openToday:()=>{if(current())document.querySelector('#lxDatePresets button[data-preset="today"]')?.click();},
      refreshAds:()=>current()&&pin.role==='admin' ? api('ads/capture-refresh',query,'POST') : undefined
    };
    if(!validDate(pin.start_date)||!validDate(pin.end_date)||pin.start_date>pin.end_date||
       !pin.store_id||!pin.stage||!Number.isSafeInteger(pin.release_id)||pin.release_id<=0){
      panel.textContent='当前版本或日期范围无效，请重新选择。';
      return;
    }
    try{
      if(timeline)await window.PilotExecution.review(panel,options);
      else await window.PilotTermReport.review(panel,options);
    } catch {
      if(!current())return;
      const retry=document.createElement('button');
      retry.className='ry-btn';retry.type='button';retry.textContent='重新读取';
      retry.onclick=()=>{if(current()){leaveReview();review(container,pin);}};
      panel.replaceChildren('当前广告记录无法核对，请重试。 ',retry);
    }
  }
  window.PilotV6Sync=Object.freeze({load,refresh,review,leaveReview});
})();
