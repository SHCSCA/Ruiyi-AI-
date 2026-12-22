/* Authenticated actions used by the live product directory. */
const ProductOperations = (() => {
  const config = JSON.parse(document.getElementById('reviewData').textContent);
  const dates = {start_date:config.start, end_date:config.end};
  const end = config.closed && config.closed < config.end ? config.closed : config.end;
  const scope = new URLSearchParams({store_id:'GOTONOVO-US'});
  const rankScope = new URLSearchParams({...Object.fromEntries(scope), start_date:end, end_date:end});
  const reason = { listing_inactive:'该款已停售', keywords_pending:'请先添加并保存核心词',
    range_unavailable:'所选日尚无闭合报表', PENDING_CONFIGURATION:'西柚连接尚未配置',
    history_unavailable:'坑位历史暂不可读', HISTORY_UNAVAILABLE:'坑位历史暂不可读',
    QUOTA_EXCEEDED:'已达到西柚查询额度', UPSTREAM_UNAVAILABLE:'西柚暂不可用，请稍后重试',
    CACHE_BACKEND_UNAVAILABLE:'西柚缓存暂不可用，请稍后重试', profile_storage_pending:'单品档案存储尚未就绪' };
  async function request(path, method='GET', body, signal) {
    const res = await fetch(path, {method, signal, credentials:'same-origin', cache:'no-store',
      headers:body?{'Content-Type':'application/json'}:{}, body:body?JSON.stringify(body):undefined});
    if(res.status===401 || res.redirected) throw Error('登录已过期，请重新登录');
    if(res.status===403) throw Error('当前账号没有此操作权限');
    const result = await res.json();
    if(!res.ok) throw Error(typeof result.detail==='string'?result.detail:reason[result.status]||'操作未完成，请重试');
    return result;
  }
  async function productData(path, signal) {
    const result = await request('/api/v1/products/' + path + '?' + new URLSearchParams(dates), 'GET', undefined, signal);
    if (result.revision !== config.revision) throw Error('商品数据已更新，请刷新页面');
    return result;
  }
  function action(path, term, extra={}) {
    return request('/api/v1/products/'+path,'POST',{...dates,term,...extra});
  }
  const asinUrl = (id,operation,query) => '/api/v1/asins/'+encodeURIComponent(id)+'/'+operation+'?'+query;
  function save(id, words) {return request(asinUrl(id,'profile',scope),'PATCH',{rank_keywords:words});}
  async function ranks(id, refresh=false) {
    if(config.start>end) throw Error('请选一个已结束的美西业务日查询坑位');
    const response = await request(asinUrl(id,refresh?'refresh-ranks':'detail',rankScope),refresh?'POST':'GET');
    if(!['ready','OK','PARTIAL','NO_DATA','EMPTY'].includes(response.status)) throw Error(reason[response.status]||'西柚未返回可用结果，可重试');
    return response;
  }
  function changeCategory(category) {
    const url=new URL(location.href);
    url.searchParams.set('category',category || 'ALL');
    url.hash='';
    location.assign(url);
  }
  function mountShell() {
    const query=new URLSearchParams(location.search), category=query.get('category') || 'ALL';
    const windows=V5Shell.windows(config.earliest,config.today,config.closed);
    const selected=V5Shell.preset(windows,config.start,config.end,query.get('preset'));
    const line=document.querySelector('.dateLine');
    line.classList.add('liveDates');
    const group=document.createElement('div');
    group.className='lx-seg-group';group.id='lxDatePresets';
    const form=document.createElement('form');form.className='dateSelection';form.hidden=true;
    form.innerHTML='<label>起始 <input name="start_date" type="date" required></label><label>截止 <input name="end_date" type="date" required></label><button class="rowbtn">应用</button>';
    form.elements.start_date.value=config.start;form.elements.end_date.value=config.end;
    for(const input of form.querySelectorAll('input')) input.max=config.today;
    function apply(key,start,end) {
      const url=new URL(location.href);
      for(const [k,v] of Object.entries({preset:key,start_date:start,end_date:end,category})) url.searchParams.set(k,v);
      location.assign(url);
    }
    function custom(){form.hidden=!form.hidden;if(!form.hidden)form.elements.start_date.focus();}
    for(const [key,label] of Object.entries(V5Shell.labels)){
      const b=document.createElement('button');b.type='button';b.dataset.preset=key;b.textContent=label;
      b.className='lx-seg-btn'+(key===selected?' active':'');b.setAttribute('aria-pressed',String(key===selected));
      b.onclick=()=>key==='custom'?custom():apply(key,...windows[key]);group.append(b);
    }
    form.onsubmit=event=>{event.preventDefault();const start=form.elements.start_date.value,end=form.elements.end_date.value;
      if(start>end || (Date.parse(end)-Date.parse(start))/86400000>=365){form.elements.end_date.setCustomValidity('请选择先后有序且最多 365 天的区间');form.reportValidity();return;}
      apply('custom',start,end);};
    form.oninput=()=>form.elements.end_date.setCustomValidity('');
    const range=line.querySelector('.calendarChip');const picker=document.createElement('button');
    picker.className='calendarChip';picker.type='button';picker.onclick=custom;range.replaceWith(picker);picker.append(...range.childNodes);
    line.prepend(group);document.getElementById('today').hidden=true;
    const tag=document.createElement('span');tag.className='closedTag';tag.textContent='美西今天 '+config.today+' · 已结数据截至 '+(config.closed||'—');
    const note=document.createElement('span');note.className='spanNote';note.textContent='当前跨度：'+((Date.parse(config.end)-Date.parse(config.start))/86400000+1)+' 天';
    line.append(tag,note,form);
    for(const a of document.querySelectorAll('a[href*="/workbench?"]')){
      const url=new URL(a.getAttribute('href'),location.origin);
      for(const [k,v] of Object.entries({...dates,preset:selected,category}))url.searchParams.set(k,v);
      a.href=url.pathname+url.search;
    }
    const ask=document.querySelector('.askLink'),identity=document.createElement('span');
    identity.className='identity';ask.before(identity);
    const model=document.createElement('span');model.className='modelBadge';model.textContent='模型读取中…';identity.after(model);
    request('/api/v1/ai/mcp-chat/capabilities').then(({data})=>{model.textContent='当前模型：'+data.active_model;model.title=data.provider_note;})
      .catch(()=>{model.textContent='模型状态暂不可读';});
    const foot=document.querySelector('.sideFoot');
    foot.innerHTML='<div><span id="productLingxing">领星 · 待核实</span><span>美西时区</span></div><div><span class="cacheLight" id="productXiyou">西柚 · 待核实</span><span>24h 缓存</span></div><span id="sidebarPacificClock"></span><span id="sidebarLastSync">上次数据采集 —</span><button type="button">退出登录</button>';
    V5Shell.syncClock(config.server_time);
    foot.querySelector('button').onclick=async()=>{await request('/api/v1/auth/logout','POST');location.assign('/login');};
    function badge(target){const b=document.createElement('small');b.className='navBadge';b.textContent='—';target.append(b);return b;}
    const pending=badge(document.querySelector('.sideLink[data-directory]')),audit=badge(document.querySelector('.sideLink[href*="view=sync"]'));
    audit.classList.add('gray');
    const status=document.getElementById('modeText');status.textContent='上次采集 —';
    request('/api/v1/auth/me').then(({data})=>{const user=data.user;identity.textContent=user ? user.user_id+' · '+({admin:'管理员',operator:'运营',viewer:'只读'}[user.role]||user.role) : '本地预览';}).catch(e=>{identity.textContent=e.message;});
    request('/api/v1/sync/status').then(data=>{
      const latest=data.annual?.latest_sync || data.lingxing?.tasks?.find(task=>task.status==='complete')?.finished_at;
      status.textContent='上次采集 '+V5Shell.time(latest)+' 美西';
      V5Shell.syncClock(data.server_time);
      document.getElementById('sidebarLastSync').textContent='上次数据采集 '+V5Shell.time(latest)+' 美西';
      document.getElementById('productLingxing').textContent=data.lingxing?.connection?.status==='ok'
        ? '领星 · 有连通回执' : latest ? '领星 · 历史回执' : '领星 · 待核实';
      document.getElementById('productXiyou').textContent=data.xiyou?.status==='ready'?'西柚缓存已就绪':'西柚缓存待就绪';
      const report=data.annual ?? data.audit?.latest, checks=report?.checks ?? [];
      if (checks.length) {
        const difference=report.status==='difference' || report.discrepancies>0 ||
          checks.some(c=>c.status==='difference' || Math.abs(Number(c.signed_delta))>0 || (c.matched!=null && c.matched<c.compared));
        const evidence=checks.some(c=>data.annual ? c.compared>0 && c.matched!=null : c.reference!=null && c.local!=null);
        audit.textContent=difference?'有差异':!evidence?'待核':data.annual?'仅销售':'抽样';
        audit.title=data.annual?'年度回执仅核对销售，广告与三率未核对':'仅反映所列指标的抽样对账记录';
      }
    }).catch(()=>{status.textContent='同步状态暂不可用';});
    const loadPending = () => request('/api/v1/overview/action-center?'+new URLSearchParams({...dates,category,store_id:'GOTONOVO-US'})).then(data=>{
      const n=data.items?.find(i=>i.type==='PENDING_SEARCH_TERMS')?.evidence.pending_count ?? (data.coverage?.search_terms?.status==='ready'?0:null);
      if(n!=null)pending.textContent=n.toLocaleString('en-US');
    }).catch(()=>{pending.title='当前区间暂无待办统计';});
    if (window.requestIdleCallback) window.requestIdleCallback(loadPending,{timeout:1500});
    else window.setTimeout(loadPending,0);
  }
  return {mountShell, changeCategory, save, ranks, counts:()=>productData('counts'),
    activity:(asin, signal)=>productData(encodeURIComponent(asin)+'/activity', signal),heat:id=>action('term-heat',id),review:(id,reviewed)=>action('term-review',id,{reviewed})};
})();
