/* The V5 prototype owns the layout and controls. This adapter binds the pilot APIs. */
const PilotV5 = (() => {
  const $ = id => document.getElementById(id);
  const num = value => (typeof value === 'number' || (typeof value === 'string' && value.trim() !== ''))
    && Number.isFinite(Number(value)) ? Number(value) : null;
  const esc = value => String(value ?? '—').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[char]));
  const percent = value => fmtFixed(value, 1, '%');
  const quotient = (a, b) => a != null && b > 0 ? a / b : null;
  const api = '/api/v1';
  const pgMode = document.documentElement.dataset.v6Pg !== undefined;
  const focusScope=pgMode&&typeof window!=='undefined'&&window.RuiyiFocus?.enabled===true?window.RuiyiFocus:null;
  const directed=pgMode&&typeof window!=='undefined'&&window.RuiyiFocus?.release_kind==='focus';
  const focusBase=1000000000;
  const shortRelease=id=>'F-'+(id-focusBase);
  const displayVersion=id=>directed&&Number.isSafeInteger(id)&&id>focusBase&&id<2*focusBase
    ? shortRelease(id) : '#'+id;
  const focusLabel=focusScope?.label||'四父体试点';
  const parentLabel=focusScope?'试点父体汇总':'全部父体汇总';
  const inScope=(asin,level)=>!focusScope||typeof asin==='string'&&
    (level!=='child'&&focusScope.parents?.includes(asin)||level!=='parent'&&focusScope.children?.includes(asin));
  const validFamily=(parent,child)=>!focusScope||inScope(child,'child')&&
    (!parent||inScope(parent,'parent')&&Array.isArray(focusScope.pairs?.[parent])&&focusScope.pairs[parent].includes(child));
  // The server restricts the query before aggregation and pagination. Refuse a
  // crossed response rather than showing an unrestricted total above filtered rows.
  function verifyFocus(data){
    if(!focusScope)return;
    const fail=()=>{throw Error('商品超出试点范围，已停止展示。');};
    if(data?.focus_active===false||data?.focus_parent_count!=null&&data.focus_parent_count!==focusScope.parents.length||
       data?.focus_child_count!=null&&data.focus_child_count!==focusScope.children.length)fail();
    function visit(value){
      if(!value||typeof value!=='object')return;
      if(Array.isArray(value)){value.forEach(visit);return;}
      if(value.child_asin&&value.child_asin!=='ALL'&&value.parent_asin&&value.parent_asin!=='ALL'&&
         !validFamily(value.parent_asin,value.child_asin))fail();
      if(value.parent_asin&&value.parent_asin!=='ALL'&&Array.isArray(value.children)&&
         value.children.some(c=>c?.child_asin&&!validFamily(value.parent_asin,c.child_asin)))fail();
      for(const level of ['parent','child']){
        const one=value[level+'_asin'],many=value[level+'_asins'];
        if(one&&one!=='ALL'&&!inScope(one,level))fail();
        if(many!=null&&(!Array.isArray(many)||many.some(v=>v!==null&&!inScope(v,level))))fail();
      }
      for(const item of Object.values(value))visit(item);
    }
    visit(data);
  }
  const termsPath = `${api}/ads/search-terms`;
  const categoryNames = {shower: '淋浴花洒类', faucet: '面盆水龙头类', tub: '浴缸龙头类', unclassified: '待分类'};
  const canOperate = () => role === 'admin' || role === 'operator';
  const categoryCodes = {'花洒': 'shower', '水龙头': 'faucet', '浴缸龙头': 'tub'};
  const stages = {NEW: '新品期', GROWTH: '成长期', MATURE: '成熟期', CLEARANCE: '清仓期'};
  const variantRoles = {DRIVER: '引流变体', HARVESTER: '收割变体', NEW_TEST: '新品测试', NORMAL: '常规变体'};
  const metricApi = key => ({adSales:'ad_sales',volume:'orders'})[key] ?? key;
  const ongoing = new Map();
  let {pilotStart, pilotToday, pilotClosed} = document.documentElement.dataset;
  let store;
  let role;
  let matrix;
  let matrixWindow;
  let firstRead=null,fastDocument=false;
  let savedRules;
  let detail;
  let dailyRows = [];
  let dailySnapshot;
  let dailyLedger;
  let termItems = [];
  let termPage = 1;
  let termSignature;
  let campaignPage = 1;
  let campaignSignature;
  const reviewViews = {
    'ad-timeline':['广告时间轴','M3 12a9 9 0 1 0 3-6.7L3 8m0-5v5h5m4-1v5l3 2'],
    'term-insights':['搜索词洞察','M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6']
  };
  const isReview = view => pgMode && Object.hasOwn(reviewViews, view);
  let navigation, executionLanding=false;

  function url(path, params = {}) {
    const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value != null));
    return query.size ? `${path}?${query}` : path;
  }

  async function request(path, params, {signal, method = 'GET', body, headers = {}} = {}) {
    const operating = pgMode && /^\/api\/v1\/(overview|daily)\//.test(path);
    if (operating && !params?.release_id) throw new Error('当前店铺暂无可读取的发布版本');
    const target=url(path,params);
    let early;
    if(firstRead && method==='GET' && !body && !Object.keys(headers).length &&
       (path===api+'/ads/parent-matrix'||path===api+'/overview/summary-cards')){
      const read=firstRead;
      firstRead=null;
      early=await read.consume(target,signal);
      if(signal?.aborted)throw new DOMException('取消读取','AbortError');
    }
    const response = early || await fetch(target, {
      signal, method, cache: 'no-store', headers: body ? {'Content-Type': 'application/json', ...headers} : headers,
      body: body ? JSON.stringify(body) : undefined
    });
    if (response.status === 401) {
      location.assign(`/login?next=${encodeURIComponent(location.pathname + location.search)}`);
      throw new Error('请重新登录');
    }
    const payload = await response.json();
    if (!response.ok) {
      if(focusScope&&(response.status===403||response.status===404))
        throw Error('当前记录不在试点范围内或暂不可读，请返回商品矩阵重新选择。');
      const message = typeof payload.detail === 'string' ? payload.detail : payload.message;
      const reasons = {listing_inactive:'停售子体不支持刷新排名',keywords_pending:'请先绑定核心词',range_unavailable:'所选日期暂无闭合数据',profile_storage_pending:'档案存储尚未配置',version_conflict:'该款档案已有新版本，请核对最新记录后再保存。'};
      throw new Error(message || reasons[payload.status] || (response.status === 412 ? '数据版本已更新，请刷新后重试' : '接口请求暂未完成'));
    }
    if (operating && payload.status === 'ready' && (payload.release_id !== params.release_id ||
        payload.store_id !== params.store_id || payload.stage !== store.stage ||
        payload.release_id !== store.release_id || payload.timezone !== 'America/Los_Angeles')) {
      throw new Error('数据版本或店铺不一致，请重新加载');
    }
    if(directed&&payload.status==='ready'&&(operating||path===api+'/ads/parent-matrix')&&
       (payload.focus_active!==true||payload.scope_id!==focusScope.scope_id))
      throw Error('当前回执与四父体定向版本不一致，请重新读取。');
    if(focusScope&&(operating||path===api+'/ads/parent-matrix'||path.startsWith(api+'/asins/')))verifyFocus(payload);
    return payload;
  }

  function readView(name, params, fetchView, display, onError, silent=false) {
    const signature = JSON.stringify(params);
    const active = ongoing.get(name);
    if (active?.signature === signature && !active.controller.signal.aborted) return active.pending;
    active?.controller.abort();
    const controller = new AbortController();
    const attempt = {signature, controller};
    ongoing.set(name, attempt);
    attempt.pending = Promise.resolve().then(() => fetchView(controller.signal)).then(data => {
      if (!controller.signal.aborted && ongoing.get(name) === attempt) display(data);
    }).catch(error => {
      if (!controller.signal.aborted && ongoing.get(name) === attempt) {
        onError?.(error);
        if(!silent)showToast(error.message || '读取数据失败');
      }
    }).finally(() => {
      if (ongoing.get(name) === attempt) ongoing.delete(name);
    });
    return attempt.pending;
  }

  function storeParams() {
    return {store_id: store.store_id};
  }

  function releaseContext() {
    return {store_id: store?.store_id, release_id: store?.release_id, stage: store?.stage, role, canOperate:canOperate(),
      ...(directed&&store?Object.fromEntries(releaseFields.map(k=>[k,store[k]])):{}),
      ...selectedDates(), category:isReview(state.activeTab) ? 'ALL' : state.globalCategory || 'ALL', view:state.activeTab,
      ...(pgMode ? {server_today:pilotToday,last_closed:pilotClosed || null,historyPinned} : {}),
      operating_window:store?.operating_window && {...store.operating_window},
      parent_asin: state.activeTab === 'daily' ? state.dailyParent : 'ALL'};
  }

  function publishContext() {
    // A directory reopens on this event. Close it before broadcasting an
    // unsupported range so it cannot issue a query for the wrong version.
    if (pgMode && $('vp-directory') && !hasCoverage()) window.PilotV6Products?.close?.();
    if (pgMode && state.editingTarget?.storeId && !sameDetailWindow(state.editingTarget)) {
      $('drawerAssignmentHistory')?.remove();
      dismissDetail();
    }
    if (pgMode) window.dispatchEvent(new CustomEvent('pilot-v6-context', {detail:releaseContext()}));
  }

  const validDay = day => typeof day === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(day) &&
    Number.isFinite(Date.parse(day)) && new Date(day).toISOString().slice(0,10) === day;
  const releaseFields=['scope_id','release_kind','legacy_release_id','published_at','product_received_at','effective_day',
    'product_provider'];
  function validFocusRelease(item,range,today,clock){
    if(!directed)return true;
    const bound=item?.business_scope;
    const sameMembers=(a,b,n)=>Array.isArray(a)&&Array.isArray(b)&&a.length===n&&b.length===n&&
      new Set(a).size===n&&a.every(id=>typeof id==='string'&&/^[A-Z0-9]{10}$/.test(id)&&b.includes(id));
    const stamp=value=>typeof value==='string'&&validDay(value.slice(0,10))&&
      /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)&&Number.isFinite(Date.parse(value));
    return focusScope&&bound?.enabled===true&&bound.release_kind==='focus'&&item.release_kind==='focus'&&
      /^[a-f0-9]{64}$/.test(focusScope.scope_id)&&bound.scope_id===focusScope.scope_id&&item.scope_id===bound.scope_id&&
      sameMembers(focusScope.parents,bound.parents,4)&&sameMembers(focusScope.children,bound.children,28)&&
      !focusScope.parents.some(id=>focusScope.children.includes(id))&&
      item.store_id?.toLowerCase()==='gotonovo-us'&&item.stage===document.documentElement.dataset.v6Stage&&
      Number.isSafeInteger(item.release_id)&&item.release_id>focusBase&&item.release_id<2000000000&&
      Number.isSafeInteger(item.legacy_release_id)&&item.legacy_release_id>0&&item.legacy_release_id<=focusBase&&
      validDay(today)&&stamp(clock)&&V5Shell.pacificDay(clock)===today&&validDay(range?.start_date)&&
      validDay(range.end_date)&&range.start_date<=range.end_date&&range.end_date<=today&&
      (item.product_provider==null||['openapi','mcp'].includes(item.product_provider))&&
      validDay(item.effective_day)&&item.effective_day>range.start_date&&item.effective_day<=range.end_date&&stamp(item.product_received_at)&&
      stamp(item.published_at)&&Date.parse(item.product_received_at)<=Date.parse(item.published_at)&&
      Date.parse(item.published_at)<=Date.parse(clock)&&V5Shell.pacificDay(item.product_received_at)===range.end_date&&
      V5Shell.pacificDay(item.published_at)===range.end_date&&
      (item.release_id!==store?.release_id||releaseFields.every(k=>item[k]===store[k])&&
        range.start_date===store.operating_window.start_date&&range.end_date===store.operating_window.end_date);
  }
  function validFocusStore(data,item) {
    return !directed||data?.status==='ready'&&data.multi_store_enabled===false&&data.stores?.length===1&&
      data.stores[0]===item&&item?.marketplace==='US'&&item.currency==='USD'&&data.timezone==='America/Los_Angeles'&&
      data.stage===item.stage&&data.release_id===item.release_id&&
      validFocusRelease(item,item.operating_window,data.today,data.server_time);
  }
  let clockEpoch = -Infinity;
  // Keep the selected page independent from the last verified head. A stored
  // MCP cooldown says nothing about the current OpenAPI product collection.
  let latestProduct=null;
  function productFreshness(){
    if(historyPinned)return {message:'',delayed:false};
    const newer=latestProduct&&latestProduct.release_id>store.release_id;
    const current=newer?latestProduct:store;
    const delayed=clockEpoch-Date.parse(current.product_received_at)>=7200000;
    const offered=newer?'当前页为较早版本。新版 '+shortRelease(current.release_id)+
      ' 的商品接收于美西 '+pacificTime(current.product_received_at)+'。':'';
    return {message:offered+(delayed?'最新商品数据接收滞后，距接收已满两小时。':''),delayed};
  }
  let historyPinned=directed&&document.documentElement.dataset.v6Pinned==='1', selection=0, heldPeriod=null, latestTimer, latestButton;
  let lastCheck='', lastCheckAt=-Infinity, sameDayPoll;
  const retryDelays=[15000,30000,60000,120000,240000];

  function protectedView(manual=false){
    return !!state.editingTarget?.storeId || (!manual && (state.activeTab==='rules'||$('vp-directory')?.isConnected)) ||
      !!document.querySelector?.('#mxCoreEditor, dialog[open], #customDatePopover:not(.hidden)')?.isConnected;
  }

  function latestNotice(message=''){
    if(!latestButton)return;
    latestButton.hidden=!directed&&!message&&!historyPinned;
    latestButton.textContent=message ? message+' · 查看最新' : '查看最新';
  }

  // When the wall date moves, an open form and a deliberately pinned
  // release must retain the visible absolute dates, never yesterday as 今日.
  function holdPeriod(rebase=false) {
    if(state.datePreset==='custom')return;
    const preset=state.datePreset;
    const dates=rebase && V5Shell.windows(pilotStart,store.operating_window.end_date,pilotClosed)[preset];
    if(dates){
      [state.dateStart,state.dateEnd]=dates;
      state.days=(Date.parse(dates[1])-Date.parse(dates[0]))/86400000+1;
    }
    heldPeriod={preset,...selectedDates()};
    state.datePreset='custom';
    document.querySelectorAll('#lxDatePresets button').forEach(b=>b.classList.toggle('active',b.dataset.preset==='custom'));
    if(dates)updateDateDisplayUI();
  }

  function stopHead(){
    clearTimeout(latestTimer);
    latestTimer=undefined;
    ongoing.get('calendar')?.controller.abort();
  }

  function beginSelection(){
    const token=++releaseRequest;
    selection=token;
    stopHead();
    const done=()=>{
      if(selection!==token)return;
      selection=0;
      if(!historyPinned && store.operating_window?.end_date<pilotToday)waitForHead(0,'今日待接收');
    };
    done.current=()=>selection===token;
    return done;
  }
  function observeCalendar(day, stamp) {
    if (!validDay(day) || day < pilotToday || (stamp && V5Shell.pacificDay(stamp)!==day)) return false;
    const epoch = Date.parse(stamp);
    if (Number.isFinite(epoch) && epoch > clockEpoch && /(?:Z|[+-]\d{2}:\d{2})$/.test(stamp)) {
      clockEpoch = epoch;
      V5Shell.syncClock(stamp, {onDay:clockDay, onResume:recheckClock});
      if(directed&&store&&day===pilotToday)paintFocusReceipt();
    }
    if (day === pilotToday) return false;
    pilotToday = day;
    return true;
  }

  function lastProductSource(){
    // The provider on a publication describes its last Pacific day only.
    const provider=store.product_provider==='openapi'?'OpenAPI':store.product_provider==='mcp'?'MCP':'';
    const day=store.operating_window.end_date;
    return {provider,description:'美西 '+day+' 商品来源'+(provider?'为领星 '+provider:'未标注')+
      '。其他日期和广告报表按各自回执核对。'};
  }

  function paintFocusReceipt(){
    // Measure elapsed hours from the verified server clock, never from a
    // browser-local date or an as-yet unselected publication.
    const elapsed=clockEpoch-Date.parse(store.product_received_at);
    const age=!historyPinned&&elapsed>3600000?' · 距接收 '+Math.floor(elapsed/3600000)+' 小时':'';
    const {provider,description}=lastProductSource();
    text('headerLastSync','本版商品接收 '+pacificTime(store.product_received_at).slice(5)+' 美西'+
      (provider?' · '+provider:'')+age);
    const {message,delayed}=productFreshness();
    const label=$('headerLastSync');
    label.title=description+message;
    label.classList.toggle('mx-stale',delayed);
    const detail=$('pilotProviderNotice');
    if(detail?.isConnected){detail.textContent=message;detail.hidden=!message;}
  }

  function paintCalendar(keepSelection) {
    Object.assign(document.documentElement.dataset, {pilotStart,pilotToday,pilotClosed,v6Release:String(store.release_id)});
    text('pilotDataWindow', `${historyPinned?'回看 · ':''}${releaseLabel(store)} · 美西今天 ${pilotToday} · 近 3 天滚动`);
    const threshold=offsetDate(pilotToday,-3);
    const fixed=pilotClosed && pilotClosed<threshold ? pilotClosed : threshold;
    const interval=pilotClosed && fixed>=pilotStart ? `${fixed} 及以前读已存版本。` : '';
    $('pilotDataWindow').title = `商品表现按美西自然日更新。${interval}当前版本已结束的业务日截至 ${pilotClosed || '待同步'}。`;
    if(directed){
      const published=pacificTime(store.published_at),received=pacificTime(store.product_received_at);
      const details='定向版 #'+store.release_id+' · 美西发布 '+published+' · 历史承接版 #'+store.legacy_release_id;
      text('pilotDataWindow',(historyPinned?'回看 · ':'')+releaseLabel(store)+' · 生效 '+store.effective_day+' · 广告独立');
      const receipt='本版商品接收 '+received+'。'+lastProductSource().description;
      $('pilotDataWindow').title=details+'。'+receipt;
      paintFocusReceipt();
      text('headerBasisTitle','四父体定向 · '+shortRelease(store.release_id)+' · 美西时间');
      text('headerBasisInfo',details+'。'+store.effective_day+' 起使用定向商品原件，此前按试点范围读取历史原件。');
      text('headerBasisExtra',receipt);
      text('sidebarVersion','四父体定向 · '+focusScope.children.length+' 个子体');
      text('sidebarLastSync','美西今天 '+pilotToday);
    }
    setupDates(keepSelection);
    if(historyPinned)latestNotice();
  }

  function updateWindow(versionChanged) {
    const previous = selectedDates();
    paintCalendar(true);
    if (!versionChanged && previous.start_date === state.dateStart && previous.end_date === state.dateEnd) {
      return publishContext();
    }
    for (const name of ['overview', 'category', 'actions', 'daily', 'point', 'matrix', 'terms', 'campaigns'])
      ongoing.get(name)?.controller.abort();
    matrix = matrixWindow = null;
    overviewSnapshot = dailySnapshot = dailyLedger = null;
    overviewKey = null;
    $('pilotMetricBasis')?.close();
    // The sync center owns its own request sequence. Never load it recursively
    // while handling a pinned /sync response or applying a version switch.
    if (state.activeTab === 'sync') return publishContext();
    return loadActive();
  }

  function syncCalendar(data) {
    if (!pgMode || !store || data?.store_id !== store.store_id || data.stage !== store.stage ||
        data.release_id !== store.release_id || (data.timezone && data.timezone !== 'America/Los_Angeles') ||
        !observeCalendar(data.server_today, data.server_time)) return null;
    if(historyPinned || protectedView()){
      holdPeriod();
      paintCalendar(true);
      if(!historyPinned)latestNotice('保留当前日期');
    }else updateWindow(false);
    return releaseContext();
  }

  function clockDay(day) {
    if (!store) return;
    const changed = syncCalendar({...storeParams(),stage:store.stage,release_id:store.release_id,server_today:day});
    if(changed){
      if(!historyPinned)recheckClock();
      if(state.activeTab==='sync')loadSync();
    }
  }

  function waitForHead(step,message) {
    if(historyPinned)return;
    latestNotice(message);
    if(selection || document.hidden || step>=retryDelays.length)return;
    clearTimeout(latestTimer);
    latestTimer=setTimeout(()=>probeHead(false,step+1),retryDelays[step]);
  }

  // Date, scope and navigation are user intent too. A delayed probe cannot
  // replace a manual version choice, another date or a product editor.
  function intentKey(){
    return JSON.stringify([releaseRequest,store.store_id,store.stage,store.release_id,pilotToday,
      state.activeTab,state.datePreset,state.dateStart,state.dateEnd,state.globalCategory,state.dailyParent,
      ...(directed?[state.dailyGranularity,state.dailyCompare,state.adsSubTab,state.search,state.stage,
        state.alertFilter,state.sortBy,matrixView,matrixFilters,matrix?.page]:[])]);
  }

  // Same-day revisions are opt-in. At rollover a new day can arrive well
  // after the short retry burst. Reuse this one timer to check the pointer
  // while keeping the user's scope, editor and explicitly pinned history.
  function pollPublished(){
    if(!directed||!store||historyPinned||selection||document.hidden||protectedView()||
        latestTimer!==undefined||ongoing.has('calendar'))return;
    const last=store.operating_window?.end_date;
    if(!validDay(last)||last>pilotToday)return;
    return probeHead(false,last===pilotToday?0:retryDelays.length);
  }

  function probeHead(manual,step=0){
    if(!pgMode || !store || selection || document.hidden)return;
    const locked=historyPinned&&!manual;
    const sameDay=()=>directed&&store.operating_window?.end_date===pilotToday;
    const checking=ongoing.get('calendar');
    if(!manual&&sameDay()&&checking&&!checking.controller.signal.aborted)return checking.pending;
    const uncertain=()=>sameDay()||historyPinned?latestNotice('版本待核，保留本版'):waitForHead(step,'最新版本待核');
    const origin=intentKey();
    if(!manual && !step && origin===lastCheck && performance.now()-lastCheckAt<1200)return;
    const current=()=>!selection&&!document.hidden&&origin===intentKey();
    const params=locked?{...storeParams(),release_id:store.release_id}:storeParams();
    clearTimeout(latestTimer);
    latestTimer=undefined;
    return readView('calendar',{origin,manual},signal=>{
      const bounded=typeof AbortSignal!=='undefined' && AbortSignal.any && AbortSignal.timeout
        ? AbortSignal.any([signal,AbortSignal.timeout(15000)]) : signal;
      return request(`${api}/stores`,params,{signal:bounded});
    },receipt=>{
      if(!current()){
        if(!locked && store.operating_window?.end_date<pilotToday)waitForHead(step,'今日待接收');
        return;
      }
      const data=receipt.data, item=data?.stores?.find(s=>s.store_id===store.store_id);
      const last=item?.operating_window?.end_date;
      if (!item || !validFocusStore(data,item) || item.stage!==store.stage || data.stage!==store.stage ||
          data.timezone!=='America/Los_Angeles' || !validDay(data.today) || data.today<pilotToday ||
          V5Shell.pacificDay(data.server_time)!==data.today ||
          !Number.isSafeInteger(item.release_id) || data.release_id!==item.release_id ||
          (locked ? item.release_id!==store.release_id : item.release_id<store.release_id) ||
          !validDay(last)||last>data.today||!validDay(item.operating_window.start_date)||
          directed&&(data.closed_through!==offsetDate(last,-1)||
            !locked&&Date.parse(item.product_received_at)<Date.parse(store.product_received_at))||
          item.release_id===store.release_id && last!==store.operating_window?.end_date ||
          item.operating_window.start_date>last){
        if(!locked)uncertain();
        return;
      }
      const changed=()=>syncCalendar({...storeParams(),release_id:store.release_id,stage:store.stage,
        timezone:data.timezone,server_today:data.today,server_time:data.server_time});
      if(locked){changed();return;}
      if(directed){
        if(latestProduct&&(item.release_id<latestProduct.release_id||
           Date.parse(item.product_received_at)<Date.parse(latestProduct.product_received_at)||
           item.release_id===latestProduct.release_id&&item.product_received_at!==latestProduct.product_received_at)){
          uncertain();
          return;
        }
        latestProduct={release_id:item.release_id,product_received_at:item.product_received_at};
        // Release and server clock can arrive within the same displayed second.
        paintFocusReceipt();
      }
      if(directed&&!manual&&data.today===last&&last===store.operating_window?.end_date){
        changed();
        lastCheck=origin;
        lastCheckAt=performance.now();
        latestNotice(item.release_id===store.release_id?'':'新版 '+shortRelease(item.release_id)+' 可用');
        return;
      }
      if(protectedView(manual&&!directed)){
        changed();
        if(sameDay())latestNotice('保留当前页面');
        else waitForHead(step,'保留当前编辑');
        return;
      }
      const pendingToday=last!==data.today || data.closed_through!==offsetDate(data.today,-1);
      // A valid previous-day head may be newer than a pinned report. The
      // operator may select it while waiting for the first release of today.
      if(pendingToday&&!(directed&&manual&&(historyPinned||item.release_id!==store.release_id))){
        changed();
        waitForHead(step,'今日待接收');
        return;
      }
      if(item.release_id===store.release_id&&!manual&&!heldPeriod){
        changed();
        lastCheck=origin;
        lastCheckAt=performance.now();
        latestNotice();
        return;
      }
      if(directed&&manual&&!historyPinned&&!heldPeriod&&item.release_id===store.release_id){
        changed();
        latestNotice();
        showToast('本版已是当前最新发布版');
        return;
      }
      const next={...item,...item.operating_window,last_closed:data.closed_through,
        server_today:data.today,server_time:data.server_time};
      applyRelease(next,{mode:'latest'}).then(()=>{
        if(!historyPinned&&store.release_id===item.release_id){
          loadSync();
          if(pendingToday&&store.operating_window.end_date<pilotToday)waitForHead(step,'今日待接收');
        }
      }).catch(()=>latestNotice(directed?'版本待核，保留本版':'最新版本待核'));
    },()=>{
      if(current()&&!locked)uncertain();
    },true);
  }
  function recheckClock(){return probeHead(false);}
  function followLatest(){
    if(!pgMode || !store || directed&&selection)return;
    if(protectedView(!directed))return showToast('请先完成当前编辑或关闭详情，再查看最新版本。');
    selection=0;
    ++releaseRequest;
    stopHead();
    return probeHead(true);
  }

  let releaseRequest = 0;
  async function applyRelease(next,{mode}={}) {
    if (!pgMode || !store || !Number.isSafeInteger(next?.release_id) || next.release_id < 1 ||
        (next.store_id && next.store_id !== store.store_id) || (next.stage && store.stage && next.stage !== store.stage)) {
      return showToast('发布版本与当前店铺不匹配');
    }
    const ticket = ++releaseRequest;
    if(directed&&(next.release_id<=focusBase||next.release_id>=2000000000))throw Error('请选择四父体定向版本。');
    if (!directed&&next.release_id === store.release_id && !mode)
      return syncCalendar({...next,store_id:store.store_id,stage:store.stage});
    let identity=next;
    let {start_date, end_date, last_closed, server_today, server_time} = next;
    if (!start_date || !end_date) {
      let receipt;
      try {
        receipt = await request(`${api}/stores`, {...storeParams(),release_id:next.release_id});
      } catch (error) {
        if (ticket !== releaseRequest) return;
        throw error;
      }
      if (ticket !== releaseRequest) return;
      const item = receipt.data?.stores?.find(s => s.store_id === store.store_id);
      if (item?.release_id !== next.release_id || item?.stage !== store.stage || !validFocusStore(receipt.data,item))
        throw Error('无法核实发布版本');
      identity=item;
      ({start_date, end_date} = item.operating_window);
      last_closed = receipt.data.closed_through;
      server_today = receipt.data.today;
      server_time = receipt.data.server_time;
    }
    if (![start_date,end_date].every(validDay) || start_date > end_date ||
        (last_closed && (!validDay(last_closed) || last_closed < start_date || last_closed > end_date)) ||
        (server_today != null && !validDay(server_today)) || (end_date > pilotToday && (!server_today || end_date > server_today)))
      throw Error('版本日期范围无效');
    if(!validFocusRelease(identity,{start_date,end_date},server_today,server_time))
      throw Error('无法核实四父体定向版本。');
    if(directed&&next.release_id===store.release_id&&!mode)
      return syncCalendar({...storeParams(),stage:store.stage,release_id:store.release_id,server_today,server_time});
    stopHead();
    observeCalendar(server_today,server_time);
    const operating_window = {start_date,end_date};
    store = {...store, ...operating_window, operating_window, workbench_window:{...operating_window},
      ...(directed?Object.fromEntries([...releaseFields,'business_scope'].map(k=>[k,identity[k]])):{}),
      release_id:next.release_id, stage:next.stage ?? store.stage};
    pilotStart = start_date;
    pilotClosed = last_closed === undefined ? (next.intraday || end_date === pilotToday ? offsetDate(end_date,-1) : end_date)
                                           : last_closed || '';
    if (pilotClosed < pilotStart) pilotClosed = '';
    if(mode==='history'){
      historyPinned=true;
      if(heldPeriod && state.datePreset==='custom' && heldPeriod.start_date===state.dateStart &&
          heldPeriod.end_date===state.dateEnd)state.datePreset=heldPeriod.preset;
      holdPeriod(true);
    }else if(mode==='latest'){
      historyPinned=false;
      latestNotice();
      if((!directed||end_date===pilotToday)&&heldPeriod && state.datePreset==='custom' && heldPeriod.start_date===state.dateStart &&
          heldPeriod.end_date===state.dateEnd){
        setupDates(true);
        applyDatePreset(heldPeriod.preset,false);
      }
      if(!directed||end_date===pilotToday)heldPeriod=null;
    }
    if(directed && mode && typeof history!=='undefined' && typeof location!=='undefined' && location.href){
      const address=new URL(location.href);
      if(historyPinned)address.searchParams.set('release_id',String(store.release_id));
      else address.searchParams.delete('release_id');
      if(address.href!==location.href)history.replaceState(history.state,'',address);
    }
    return updateWindow(true);
  }

  function scopeParams() {
    return {...storeParams(), ...(pgMode ? {release_id:store.release_id} : {}),
      category: state.globalCategory, metric_mode: 'orders'};
  }

  function selectedDates() {
    return {start_date: state.dateStart, end_date: state.dateEnd};
  }

  function hasCoverage() {
    return state.dateStart >= pilotStart && state.dateStart <= state.dateEnd && state.dateEnd <= pilotToday &&
      (!pgMode || state.dateEnd <= (store?.operating_window?.end_date ?? pilotToday));
  }

  function text(id, value) {
    $(id).textContent = value;
  }

  function notice(id, message) {
    $(id).innerHTML = `<div class="py-8 text-center text-slate-500 text-xs">${esc(message)}</div>`;
  }

  function emptyTable(id, columns, message) {
    $(id).innerHTML = `<tr><td colspan="${columns}" class="py-8 text-center text-slate-500">${esc(message)}</td></tr>`;
  }

  function badgeDelta(value, invert = false) {
    if (value == null) return '<span class="text-[10.5px] text-slate-400">—</span>';
    const positive = invert ? value <= 0 : value >= 0;
    const tone = positive ? 'text-emerald-700 bg-emerald-50' : 'text-rose-700 bg-rose-50';
    return `<span class="text-[10.5px] font-semibold px-1.5 py-0.5 rounded ${tone} tabular-nums">${signed(value)}</span>`;
  }

  function signed(value) {
    return value == null ? '—' : `${value >= 0 ? '+' : ''}${percent(value)}`;
  }

  let chartLoading;
  function prepareChart() {
    if (typeof Chart === 'function' || chartLoading) return;
    chartLoading = document.createElement('script');
    chartLoading.src = '/v5-assets/chart-4.4.1.js';
    chartLoading.onload = () => {
      if (overviewSnapshot && state.activeTab === 'overview') loadOverview();
    };
    chartLoading.onerror = () => {
      chartLoading.remove(); chartLoading = null;
      showToast('趋势图加载失败，重新打开总览可重试');
    };
    document.head.append(chartLoading);
  }

  // V1 returns a full-period value and a separate subtotal over observed days.
  // Never fill a card or a denominator with that subtotal.
  const ratioInputs = {
    acos: ['spend', 'adSales', 100],
    roas: ['adSales', 'spend', 1],
    tacos: ['spend', 'pilotSales', 100]
  };
  const operandLabels = {spend: '试点广告花费', adSales: '试点广告归因销售额', pilotSales: '试点销售额'};
  const salesKeys = new Set(['volume', 'units', 'sales']);

  const releasedInputs = {acos:['spend','adSales',100], tacos:['spend','sales',100], roas:['adSales','spend',1]};
  const sourceName = source => ({lingxing:'领星直返', ratio_of_sums:'合计后相除',
    zero_denominator:'分母为零', negative_denominator:'分母为负', not_returned:'未返回'})[source] || '来源待核实';
  const metricField = {volume:'order_items',units:'volume',sales:'amount',spend:'spend',adSales:'ad_sales_amount'};
  const readingNote = reason => ({zero_denominator:'分母为零',negative_denominator:'分母为负',
    incomplete_period:'覆盖不完整',missing_inputs:'缺少计算依据',not_returned:'领星未返回',
    provider_sentinel:'原始比率无效'})[reason] || '暂无计算依据';
  const releaseLabel = data => directed&&data.release_id>focusBase ? '四父体定向 '+shortRelease(data.release_id) :
    `${data.stage === 'preview' ? '预览' : data.stage === 'verified' ? '已发布' : '待核实'} · 版本 ${data.release_id ?? '—'}`;
  const unavailable = status => ({awaiting_realtime:'今日尚无可用的盘中回执', range_unavailable:'所选日期超出本版覆盖范围',
    scope_empty:'当前筛选没有匹配的商品', awaiting_rule_evidence:'当前版本暂无规则巡检回执',
    release_unavailable:'当前店铺暂无可用发布版本'})[status] || '当前范围暂无可用回执';

  function trendChange(card,key) {
    if(!card || !Object.hasOwn(card,'display_change'))return signed(num(card?.change_pct));
    const points=key==='acos'||key==='tacos', value=num(card.display_change);
    if(value==null||card.display_change_unit!==(points?'pp':'%'))return '—';
    return points?(value>=0?'+':'')+value.toFixed(2)+' 个百分点':signed(value);
  }

  function releasedBasis(data, daily, period = daily ? data.items?.[0] : data) {
    const cards = new Map((data.cards ?? []).map(card => [card.metric, card]));
    const days = num(daily ? period?.days : data.window_days);
    const intraday = Boolean(daily ? period?.provisional : data.is_intraday);
    const aligned = data.sales_scope === 'lingxing_asin' && data.ad_scope === data.sales_scope;
    const values = {}, coverage = {}, notes = {}, deltas = {};
    const evidence = period?.ratio_evidence ?? {};
    const receipts = (data.receipts || []).filter(r => r?.day >= period?.start_date && r?.day <= period?.end_date);
    for (const {key} of LX_METRICS) {
      const metric = metricApi(key), card = cards.get(metric);
      const covered = num(daily ? period?.covered_days?.[metric] : card?.observed_days);
      const value = num(daily ? period?.[metric] : card?.value);
      coverage[key] = covered;
      if (data.status !== 'ready') notes[key] = data.status === 'scope_empty' ? '无匹配商品' : '暂无回执';
      else if (!aligned) notes[key] = '范围待核实';
      else if (!days || covered == null || covered < 0 || covered > days) notes[key] = '缺少覆盖依据';
      else if (covered < days) notes[key] = `覆盖 ${covered}/${days} 天`;
      else if (value == null) notes[key] = evidence[key]?.reason ? readingNote(evidence[key].reason) : '未返回';
      values[key] = notes[key] ? null : value;
      deltas[key] = trendChange(card,key);
    }
    for (const [key,[top,bottom,multiplier]] of Object.entries(releasedInputs)) {
      if (values[key] == null) continue;
      const ev = evidence[key];
      if (!ev || !['lingxing','ratio_of_sums'].includes(ev.source) || ev.reason || num(ev.raw) == null)
        notes[key] = ev?.reason ? readingNote(ev.reason) : '缺少比率依据';
      else if (values[top] == null || values[bottom] == null || (ev.source !== 'lingxing' && values[bottom] <= 0))
        notes[key] = values[bottom] === 0 ? '分母为零' : '缺少计算依据';
      else if (num(ev.numerator) !== values[top] || num(ev.denominator) !== values[bottom] ||
          num(ev.display) !== values[key] || Math.abs(num(ev.raw)*multiplier - values[key]) > 0.005001 ||
          ev.source === 'ratio_of_sums' && Math.abs(values[top]*multiplier/values[bottom] - values[key]) > 0.005001)
        notes[key] = '比率待核对';
      if (notes[key]) values[key] = null;
    }
    for (const key of Object.keys(values)) {
      if (values[key] == null) continue;
      if (evidence[key]?.source === 'lingxing') notes[key] = intraday ? '盘中 · 领星直返' : '领星直返';
      else if (intraday) notes[key] = days === 1 ? '盘中暂定' : '含盘中数据';
    }
    const scope = data.child_asin || (data.parent_asin !== 'ALL' && data.parent_asin) ||
      (data.category === 'ALL' ? (focusScope?focusLabel:'全店') : categoryNames[data.category] ?? '所选范围');
    const warning = data.status !== 'ready' ? unavailable(data.status) : !aligned ? '销售与广告范围待核实'
      : values.sales == null || values.spend == null ? '数据覆盖不完整'
      : Object.values(notes).includes('比率待核对') ? '比率与取数依据不一致' : '';
    return {data, daily, period, days, intraday, values, coverage, notes, deltas, scope, warning, evidence, receipts};
  }

  function productStamp(receipt) {
    return receipt?.review?.selected_at??receipt?.captured_at;
  }
  function reviewNote(r) {
    const v=r?.review;
    if(!v||!v.scope_children||!v.reviewed_at||pacificTime(v.reviewed_at)==='—')return '';
    const stage=({'-1':'手动复核',0:'专项复核',3:'D+3 固化',8:'D+8 复核',15:'D+15 复核',30:'D+30 复核',60:'D+60 末次复核'})[v.checkpoint];
    if(!stage||!Number.isInteger(v.changed_children)||!Number.isInteger(v.scope_children)||
        v.changed_children<0||v.changed_children>v.scope_children||v.scope_children>r.child_count)return '';
    const change=v.changed_children?v.changed_children+' 款修订':'无变化';
    const prefix=v.scope_children===r.child_count?'':v.scope_children+' 款中 ';
    return stage+' · '+prefix+change;
  }
  function reviewFields(r) {
    const labels={amount:'销售额',spend:'广告花费',ad_sales_amount:'广告销售额',volume:'销量',
      order_items:'订单量',impressions:'曝光',clicks:'点击',acos:'ACOS',tacos:'TACOS',roas:'ROAS',
      ad_order_quantity:'广告订单',shared_ads_sb_cost:'SB 分摊花费',ads_sp_cost:'SP 花费',
      shared_ads_sbv_cost:'SBV 分摊花费',ads_sd_cost:'SD 花费',seller_skus:'MSKU'};
    const fields=r.review?.changed_metrics;
    if(!Array.isArray(fields)||!fields.length)return '';
    const names=Object.keys(labels).filter(k=>fields.includes(k)).slice(0,2).map(k=>labels[k]);
    const more=fields.length>names.length;
    return names.join('、')+(more?(names.length?'等 ':'共 ')+fields.length+' 项':'');
  }
  function amountReview(r) {
    const v=r?.review;
    if(!reviewNote(r)||!v.changed_children||!Number.isInteger(v.changed_amount_children)||
       v.changed_amount_children<0||v.changed_amount_children>v.changed_children)return '';
    return v.changed_amount_children?'主要金额变动 '+v.changed_amount_children+' 款':'主要金额未变';
  }

  // The header identifies the release. Only receipts belonging to this
  // selection can establish when the amounts on the cards were received.
  function selectionReceiptTime({period,days,receipts}) {
    if(!validDay(period?.start_date)||!validDay(period?.end_date)||!Number.isInteger(days)||
        days<1||days!==receipts.length||offsetDate(period.start_date,days-1)!==period.end_date)return null;
    let earliest=Infinity,latest=-Infinity;
    const seen=new Set();
    for(const r of receipts){
      if(!validDay(r.day)||r.day<period.start_date||r.day>period.end_date||seen.has(r.day)||
          !(num(r.child_count)>0)||pacificTime(r.captured_at)==='—')return null;
      seen.add(r.day);
      const start=r.review?.oldest_at??productStamp(r),end=productStamp(r);
      if(pacificTime(start)==='—'||pacificTime(end)==='—')return null;
      const t=Date.parse(end);
      if(Date.parse(start)>t||t>Date.parse(r.captured_at))return null;
      earliest=Math.min(earliest,Date.parse(start));
      latest=Math.max(latest,t);
    }
    const start=pacificTime(new Date(earliest).toISOString()),end=pacificTime(new Date(latest).toISOString());
    const sameDay=start.slice(0,10)===end.slice(0,10);
    const label=sameDay?start.slice(0,10):start.slice(0,10)+' 至 '+end.slice(0,10);
    if(earliest===latest)return {label,full:start};
    // A Pacific clock can run backwards between two receipts on a fall Sunday.
    if(start>=end){
      const zone=new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',timeZoneName:'shortOffset'});
      const suffix=t=>zone.formatToParts(t).find(p=>p.type==='timeZoneName').value;
      return {label,full:start+' '+suffix(earliest)+' 至 '+end.slice(11)+' '+suffix(latest)};
    }
    return {label,full:start+' 至 '+(sameDay?end.slice(11):end)};
  }

  // The receipt identifies an observation. Only the release ledger can
  // certify an automatic check. Use dates here exclusively for navigation.
  function reviewAnchor(first,last,published,receipts) {
    const stamp=pacificTime(published),day=stamp.slice(0,10);
    if(!validDay(first)||!validDay(last)||!validDay(day)||first>last||last>day||
       !Array.isArray(receipts)||receipts.length<1)return null;
    const points=[3,8,15,30,60];
    let chosen=null;
    for(const row of receipts){
      if(!validDay(row.day)||row.day<first||row.day>last)return null;
      for(const checkpoint of points){
        const run=offsetDate(row.day,checkpoint);
        if(run<day)continue;
        if(run===day&&row.review?.checkpoint===checkpoint&&reviewNote(row)&&
           pacificTime(row.review.reviewed_at).slice(0,10)===run&&
           Date.parse(row.review.reviewed_at)<=Date.parse(published))continue;
        if(!chosen||run<chosen.run||run===chosen.run&&row.day<chosen.date){
          chosen={date:row.day,run,checkpoint};
        }
        break;
      }
    }
    if(!chosen)return {date:last,label:'已过自动复核期',note:'选择业务日，查看本版内可核实的复核回执。'};
    const {date,run,checkpoint}=chosen;
    const due=run===day&&stamp.slice(11,19)>='18:35:00';
    const what=checkpoint===3?'固化':'复核';
    return {date,label:due?'本版日有到期节点':checkpoint===3?'待固化':'仍在复核期',
      note:date+' 的 D+'+checkpoint+' '+what+'计划为美西 '+run+' 18:35。实际结果请查看复核日历。'};
  }

  function paintReleasedBasis(id, basis) {
    const {data, daily, period, receipts, warning, intraday, days, scope} = basis;
    const host = $(id);
    const strip = document.createElement('div');
    strip.className = 'pilot-basis-strip' + (warning ? ' pilot-basis-warning' : '');
    const detail = document.createElement('details'), summary = document.createElement('summary');
    const rolling = receipts.some(r=>r.is_rolling);
    const times = selectionReceiptTime(basis);
    const plan=directed&&times&&data.status==='ready'&&data.release_id===store?.release_id&&
      reviewAnchor(period.start_date,period.end_date,store.published_at,receipts);
    const phase = intraday ? days === 1 ? '盘中观察 · 未日结' : '含盘中观察'
      : rolling ? days===1 ? '已结束 · 仍可回补' : '含可回补日期' :
        receipts.some(r=>r.is_carried) ? '含盘中留存记录' : plan ? '已入库 · '+plan.label : '历史数据';
    const count = days === 1 ? receipts[0]?.child_count : daily ? null : data.child_count;
    const revised=receipts.filter(r=>reviewNote(r)&&r.review.changed_children>0);
    const monetary=revised.filter(r=>r.review.changed_amount_children>0).length;
    const revisedAmounts=revised.length&&revised.every(amountReview)?
      (monetary?'，最近核对有 '+monetary+' 天主要金额变动':'，最近核对主要金额未变'):'';
    const record=days===1?[reviewNote(receipts[0]),amountReview(receipts[0])].filter(Boolean).join(' · '):
      revised.length?'含 '+revised.length+' 个修订日'+revisedAmounts:'';
    const caption = data.status === 'ready' ? [phase, daily && periodText(period),
      `${scope}${count == null ? '' : ' / ' + fmtQuantity(count) + ' 个 ASIN'}`,
      times ? '区间采集于 '+times.label+' 美西' : '区间采集时间不完整',record,releaseLabel(data)] : [];
    summary.textContent = [...caption, warning].filter(Boolean).join('　·　');
    const note = document.createElement('p');
    note.textContent = data.status === 'ready'
      ? `领星产品表现 · ${periodText(period)} 美西。销售与广告按相同范围统计，三率按合计金额计算，同粒度有直返时保留领星原值。TACOS 分母 ${basisAmount(basis.values.sales)}。`+
        (times?' 本区间采集时间为美西 '+times.full+'。':'')+
        (directed?' 页顶显示本版最新商品批次。美西第 3 天固化，第 8、15、30、60 天复核。点「指标口径」查看逐日记录。':'')
      : `当前版本覆盖 ${data.sales_start_date ?? '—'} 至 ${data.sales_end_date ?? '—'} 美西。请调整筛选或检查同步记录。`;
    if(plan)note.append(' '+plan.note);
    detail.append(summary, note);
    const info = document.createElement('button');
    info.type = 'button';
    info.textContent = '指标口径';
    info.setAttribute('aria-haspopup','dialog');
    info.onclick = () => openReleasedBasis('acos', basis);
    const audit = document.createElement('button');
    audit.type = 'button';
    audit.textContent = '对账与修订 →';
    audit.onclick = () => switchTab('sync');
    strip.append(detail, info);
    if(plan&&window.PilotReviewCalendar){
      const button=document.createElement('button');
      button.type='button';button.textContent='复核日历';
      button.dataset.reviewDate=plan.date;button.title=plan.note;
      button.setAttribute('aria-haspopup','dialog');
      button.onclick=()=>window.PilotReviewCalendar.open(plan.date,data.release_id,button);
      strip.append(button);
    }
    if(!focusScope)strip.append(audit);
    host.replaceChildren(strip);
  }

  let stopCostCheck, todayCost;
  function costScope(basis){
    if(focusScope)return;
    const {data,period,days,daily,receipts}=basis;
    if(daily||days!==1||!window.PilotAdCostCheck?.mount||!store||
        state.activeTab!=='overview'||data.status!=='ready'||data.stage!=='preview'||
        !validDay(period.start_date)||period.start_date!==period.end_date||
        data.store_id!==store.store_id||data.release_id!==store.release_id||data.stage!==store.stage||
        data.category!=='ALL'||data.parent_asin!=='ALL'||data.child_asin||
        data.sales_scope!=='lingxing_asin'||data.ad_scope!==data.sales_scope||
        !period.ad_costs||receipts.length!==1||receipts[0].day!==period.start_date)return;
    return {store_id:data.store_id,release_id:data.release_id,day:period.start_date};
  }
  function clearTodayCost(){
    todayCost?.dispose();
    todayCost=null;
  }
  function showTodayCost(basis){
    const scope=costScope(basis);
    const {data,receipts,period}=basis;
    if(!scope||!basis.intraday||receipts[0].is_intraday!==true||scope.day!==pilotToday||
        scope.day!==state.dateStart||scope.day!==state.dateEnd||state.globalCategory!=='ALL'||
        data.timezone!=='America/Los_Angeles'||data.currency!=='USD'||overviewStale){
      clearTodayCost();
      return;
    }
    const panel=$('overviewSalesBasis');
    // A metric selection may repaint the same summary. Reattach its existing
    // comparison so the drawer and overview use one independent observation.
    if(todayCost?.data===data){
      panel.append(todayCost.host);
      return;
    }
    clearTodayCost();
    const host=document.createElement('div');
    host.id='overviewStoreCostCheck';
    panel.append(host);
    const controller=new AbortController();
    let read,unmount;
    const current=()=>todayCost?.data===data&&overviewSnapshot===data&&host.isConnected&&
      !controller.signal.aborted&&store?.store_id===scope.store_id&&store.release_id===scope.release_id&&
      store.stage===data.stage&&state.activeTab==='overview'&&state.globalCategory==='ALL'&&
      state.dateStart===scope.day&&state.dateEnd===scope.day&&pilotToday===scope.day;
    todayCost={data,host,current,
      request(){
        if(!current())return Promise.reject(new DOMException('已切换核对范围','AbortError'));
        return read??=request('/api/v2/ads/store-cost-check',scope,{signal:controller.signal});
      },
      failed(){read=null;},
      dispose(){controller.abort();unmount?.();host.remove();}
    };
    unmount=window.PilotAdCostCheck.mount(host,{...scope,today:true,stage:data.stage,
      product_received_at:receipts[0].captured_at,ad_costs:period.ad_costs,current,
      request:todayCost.request,failed:todayCost.failed});
  }
  function mountStoreCostCheck(dialog,basis){
    const scope=costScope(basis);
    if(!scope)return;
    const {data,period,receipts}=basis;
    const host=document.createElement('div');
    host.id='storeCostCheck';
    const anchor=dialog.querySelector('.released-costs');
    if(!anchor)return;
    anchor.after(host);
    const start=state.dateStart,end=state.dateEnd;
    const controller=new AbortController();
    let dispose;
    function stop(){
      controller.abort();
      dispose?.();
      dialog.removeEventListener('close',closed);
      if(stopCostCheck===stop)stopCostCheck=null;
    }
    const closed=()=>{if(!dialog.open)stop();};
    stopCostCheck=stop;
    dialog.addEventListener('close',closed);
    const current=()=>dialog.open&&host.isConnected&&!controller.signal.aborted&&
      store?.store_id===scope.store_id&&store.release_id===scope.release_id&&store.stage===data.stage&&
      state.activeTab==='overview'&&state.globalCategory==='ALL'&&state.dateStart===start&&state.dateEnd===end;
    const shared=todayCost?.data===data?todayCost:null;
    dispose=window.PilotAdCostCheck.mount(host,{...scope,stage:data.stage,failed:shared?.failed,
      product_received_at:receipts[0].captured_at,ad_costs:period.ad_costs,current,
      request(signal){
        if(!current())return Promise.reject(new DOMException('已关闭核对','AbortError'));
        if(shared)return shared.request();
        const link=signal&&AbortSignal.any?AbortSignal.any([signal,controller.signal]):signal||controller.signal;
        return request('/api/v2/ads/store-cost-check',scope,{signal:link});
      }});
  }

  function openReleasedBasis(key, basis) {
    // A later card, basis strip or daily cell owns the dialog, even when
    // a previous-period lookup has finished decoding but not yet painted.
    ongoing.get('point')?.controller.abort();
    stopCostCheck?.();
    const {data, period, values, scope, days, receipts, evidence, notes, coverage, warning, intraday} = basis;
    const metric = LX_METRICS.find(item => item.key === key);
    if (!metric) return;
    text('pilotBasisTitle', `指标口径 · ${metric.label}`);
    const info = [data.store_id, scope, !basis.daily && data.child_count != null && `${fmtQuantity(data.child_count)} 个 ASIN`,
      periodText(period), data.currency].filter(Boolean).join('　·　');
    const rows = ['volume','units','sales','spend','adSales','acos','tacos','roas'].map(k => {
      const item = LX_METRICS.find(m => m.key === k), ev = evidence[k];
      const rule = releasedInputs[k];
      const input = ev?.direct_zero_denominator ? `领星 ${k} · 分母为零，保留原值`
        : rule ? `${basisAmount(num(ev?.numerator))} ÷ ${basisAmount(num(ev?.denominator))}${rule[2] === 100 ? ' × 100%' : ''}`
        : `领星 ${metricField[k]}`;
      const detail = rule ? `${sourceName(ev?.source)}${ev?.source === 'lingxing' ? ' · 原值 ' + (ev.raw ?? '—') : ''}` : '';
      const covered = coverage[k] == null || !days ? '' : `${coverage[k]}/${days} 天`;
      const explanation = [detail, covered, values[k] == null && notes[k]].filter(Boolean).join(' · ');
      return `<tr class="${k === key ? 'is-focus' : ''}"><td>${esc(item.label)}</td>
        <td>${esc(input)}<small>${esc(explanation)}</small></td><td>${esc(fmtMetricVal(k,values[k]))}</td></tr>`;
    }).join('');
    const costs = period?.ad_costs;
    const breakdown = [['SP','ads_sp_cost'],['SD','ads_sd_cost'],['SB 分摊','shared_ads_sb_cost'],['SBV 分摊','shared_ads_sbv_cost']]
      .map(([name,k]) => `<span>${name}　<strong>${basisAmount(num(costs?.[k]))}</strong></span>`).join('');
    const times=selectionReceiptTime(basis);
    const canOpenDay=directed&&typeof window!=='undefined'&&!!window.PilotReviewCalendar&&data.release_id===store?.release_id;
    const stamps = [...receipts].reverse().map(r => `<tr>
      <td>${esc(r.day)}<small>${fmtQuantity(r.child_count)} 个 ASIN</small>
        ${canOpenDay&&validDay(r.day)?'<button type="button" class="rs-day-link" data-review-date="'+r.day+'">查看复核</button>':''}</td>
      <td>${esc(pacificTime(productStamp(r)))}${r.review?.mixed_source?'<small>最早 '+esc(pacificTime(r.review.oldest_at))+'</small>':''}
        <small>${reviewNote(r)?(r.review.reviewed_at===productStamp(r)?'采集时已核对':'核对 '+esc(pacificTime(r.review.reviewed_at))):'源端 '+esc(pacificTime(r.source_updated_at))}</small></td>
      <td>${esc(reviewNote(r)||receiptStatus(r))}${reviewNote(r)&&r.review.changed_children?'<small class="ov-review-fields">'+esc(reviewFields(r))+'</small>':''}
        ${amountReview(r)?'<small>'+esc(amountReview(r))+'</small>':''}
        <small title="${esc(r.batch_id)}">${esc(r.batch_id?.slice(0,8))}</small></td></tr>`).join('');
    $('pilotBasisBody').innerHTML = `
      <div class="released-scope">${esc(info)}<small>${esc(releaseLabel(data))}　·　美西时间</small></div>
      ${warning ? `<p class="pilot-basis-warning">${esc(warning)}</p>` : ''}
      ${intraday ? '<p class="released-note">区间含盘中记录，金额与归因仍可能修订。</p>' : ''}
      ${ratioChangeProof(key,basis)}
      <p>同粒度比率保留领星直返值，包括零分母时的原值。跨行按合计金额计算，汇总分母为零时显示 —。</p>
      <table><thead><tr><th>指标</th><th>来源 / 计算</th><th>本期值</th></tr></thead><tbody>${rows}</tbody></table>
      <h3>广告费用拆分</h3><div class="released-costs">${breakdown}</div>
      <h3>原始取数记录 · 美西时间</h3>
      <p>${times?'本区间采集于 '+esc(times.full)+'。':''}${receipts.some(r => r.source_updated_at) ? '源端时间缺失时显示 —。' : '领星未返回源端更新时间。'}采集时间表示收到回执的时刻。${receipts.some(amountReview)?'主要金额指销售额、广告花费与广告销售额。':''}</p>
      ${stamps ? `<table><thead><tr><th>业务日</th><th>采集与核对时间</th><th>状态 / 批次</th></tr></thead><tbody>${stamps}</tbody></table>` : '<p>暂无逐日采集记录。</p>'}
      <dl>${directed?'<dt>定向商品版本</dt><dd>'+esc(releaseLabel(data))+' · #'+esc(data.release_id)+' · 生效 '+esc(store.effective_day)+'</dd>':''}
      <dt>版本发布</dt><dd>${esc(pacificTime(data.meta?.published_at))}</dd>
      <dt>来源接口</dt><dd>${esc(period?.source_endpoint ?? data.source_endpoint)}</dd>
      ${period?.reference_batch ? `<dt>区间参考批次</dt><dd>${esc(period.reference_batch)}</dd>` : ''}</dl>
      ${focusScope?'':'<button type="button" class="released-audit">对账与修订 →</button>'}`;
    const dialog = $('pilotMetricBasis');
    if(canOpenDay)for(const button of dialog.querySelectorAll('button[data-review-date]')){
      button.onclick=()=>window.PilotReviewCalendar.open(button.dataset.reviewDate,data.release_id,button);
    }
    if(!focusScope)dialog.querySelector('.released-audit').onclick = () => { dialog.close(); switchTab('sync'); };
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
    if(typeof window!=='undefined')mountStoreCostCheck(dialog,basis);
  }

  function openPoint(trend,key,day) {
    if (!validDay(day) || !key || overviewSnapshot!==trend || state.activeTab!=='overview') return;
    if(day===trend.start_date && day===trend.end_date){
      return openReleasedBasis(key,releasedBasis(trend));
    }
    const params={...scopeParams(),start_date:day,end_date:day,paired:true,include_parent_index:false};
    return readView('point',{...params,metric:key},signal=>request(`${api}/overview/summary-cards`,params,{signal}),data=>{
      if(overviewSnapshot!==trend||state.activeTab!=='overview')return;
      if(data.status!=='ready')return showToast(unavailable(data.status));
      if(data.start_date!==day||data.end_date!==day)throw Error('指标日期不匹配，请重新读取');
      openReleasedBasis(key,releasedBasis(data));
    });
  }

  function releasedChart(trend) {
    const compare = state.chartCompareMode === 'time';
    const keys = compare ? [state.primaryTimeMetric, state.primaryTimeMetric] : [...state.selectedMetrics];
    const byDay=new Map([...(trend.previous_receipts??[]),...(trend.receipts??[])].map(r=>[r.day,r]));
    const prior = p=>compare && p.datasetIndex===1;
    const dateAt = point => (compare && point.datasetIndex === 1 ? trend.previous_labels : trend.labels)?.[point.dataIndex];
    const tooltip = {
      title: points => points.length ? `${[...new Set(points.map(dateAt))].join(' / ')} · 美西` : '',
      afterTitle: points => points.some(p=>byDay.get(dateAt(p))?.is_intraday) ? '盘中观察，尚未日结' : '',
      label: point => {
        const key = keys[point.datasetIndex], meta = LX_METRICS.find(m => m.key === key);
        const prefix = compare ? (prior(point)?'上期 ':'本期 ')+dateAt(point)+' · ' : '';
        return `${prefix}${meta?.label}  ${fmtMetricVal(key, num(point.raw))}`;
      },
      footer: points => {
        if (!points.length) return '';
        const lines = [`领星产品表现 · ${releaseLabel(trend)}`];
        const seen=new Set();
        for(const point of points){
          const day=dateAt(point);
          if(!day||seen.has(day))continue;
          seen.add(day);
          const r=byDay.get(day), prefix=prior(point)?'上期':'本期';
          lines.push(r?`${prefix}采集 ${pacificTime(productStamp(r))} 美西${r.is_rolling?' · 可回补':''}`:`${prefix}暂无回执`);
          if(reviewNote(r))lines.push(reviewNote(r));
          const ratios=Object.keys(releasedInputs).filter(key=>keys.includes(key))
            .map(key=>`${key.toUpperCase()} ${sourceName(r?.sources?.[key])}`);
          if(r && ratios.length)lines.push(ratios.join(' · '));
        }
        lines.push('点击数据点查看当日口径');
        return lines;
      }
    };
    return {pgTooltip:tooltip, onPoint(point) {
      const key = keys[point.datasetIndex], day = dateAt(point);
      return openPoint(trend,key,day);
    }};
  }

  const basisAmount = value => value == null ? '—' : value.toLocaleString('en-US',
    {style:'currency', currency:'USD', minimumFractionDigits:2, maximumFractionDigits:4});

  function metricBasis(data, daily = false) {
    if (pgMode) return releasedBasis(data, daily);
    const period = daily ? data.items?.[0] : data;
    const days = num(daily ? period?.days : data.window_days);
    const intraday = data.status === 'intraday_provisional' || data.status === 'awaiting_realtime';
    const full = data.sales_scope === 'lingxing_parents';
    const pilot = data.sales_scope === 'published_pilot';
    const cards = new Map((data.cards ?? []).map(card => [card.metric, card]));
    const values = {}, coverage = {}, notes = {}, deltas = {};
    for (const {key} of LX_METRICS) {
      const metric = metricApi(key), card = cards.get(metric);
      const observed = num(daily ? period?.covered_days?.[metric] : card?.observed_days);
      const value = num(daily ? period?.[metric] : card?.value);
      coverage[key] = observed;
      if (intraday && !salesKeys.has(key)) notes[key] = '暂无当日广告';
      else if (!intraday && data.child_count === 0) notes[key] = '未匹配商品';
      else if (!(days > 0) || observed == null || observed > days || observed < 0) notes[key] = '暂无覆盖依据';
      else if (observed < days) notes[key] = `覆盖 ${observed}/${days} 天`;
      else if (value == null) notes[key] = '缺少数据';
      values[key] = notes[key] ? null : value;
      deltas[key] = signed(num(card?.change_pct));
      if (intraday && values[key] != null) notes[key] = '盘中暂估';
    }
    values.pilotSales = pilot ? values.sales : num(daily ? period?.pilot_sales : data.pilot_sales_totals?.sales);
    for (const [key, [top, bottom, multiplier]] of Object.entries(ratioInputs)) {
      if (intraday || !days || coverage[key] !== days) continue;
      if (values[top] == null || values[bottom] == null) notes[key] = '缺少计算依据';
      else if (values[bottom] === 0) notes[key] = '分母为零';
      else if (values[bottom] < 0) notes[key] = '分母为负';
      // V1 returns ratios rounded to 2 places. A conflict must not be silently recomputed.
      else if (values[key] != null && Math.abs(values[top] * multiplier / values[bottom] - values[key]) > 0.005001)
        notes[key] = '比率待核对';
      if (notes[key]) values[key] = null;
    }

    const parents = data.parent_comparison ?? [];
    const children = num(intraday ? data.today_observation?.child_count : data.child_count);
    const salesScope = full ? '领星完整父体' : pilot ? '试点子体'
      : intraday && data.today_observation?.basis === 'listing_parent_sales' ? '领星父体快照' : '范围待核实';
    const adScope = intraday ? '暂无当日广告' : `${fmtQuantity(children)} 个试点子体`;
    let warning = '';
    if (intraday) warning = '盘中销售暂估，广告与三率暂无数据';
    else if (!full && !pilot) warning = '取数范围待核实';
    else if (full && (!data.listing_as_of || !parents.length || parents.length !== data.parent_count
      || parents.some(row => !Array.isArray(row.listing_only) || !Array.isArray(row.pilot_only))))
      warning = '缺少父体范围依据，暂不可比';
    else if (full && parents.some(row => row.listing_only.length || row.pilot_only.length))
      warning = '销售与广告范围不同，不可直接比较';
    else if (values.sales == null || values.pilotSales == null || values.spend == null)
      warning = '覆盖不完整，暂不可比';
    else if (full && (values.sales !== values.pilotSales || parents.some(row =>
      ['total_sales','total_orders','total_units'].some(key => num(row.listing?.[key]) !== num(row.pilot?.[key])))))
      warning = '父体与试点合计有差异，暂不可比';
    return {data, daily, period, days, intraday, full, parents, salesScope, adScope, values, notes, coverage, deltas, warning};
  }

  const singleRange=()=>pgMode && validDay(state.dateStart) && state.dateStart===state.dateEnd;
  function dayLayout(on) {
    const canvas=$('trendChart'),frame=canvas?.parentElement;
    if(!frame)return null;
    frame.classList.toggle('ov-day-frame',on);
    $('chartActiveLegend')?.parentElement?.classList.toggle('ov-day-hide',on);
    const hint=$('trendHint'), title=hint?.previousElementSibling?.firstChild;
    if(title?.nodeType===3)title.nodeValue=on?'单日表现 ':'业绩走势 ';
    if(hint)hint.textContent=on?
      '选择指标卡切换对比项，点击数值查看对应日期的口径。':
      '点击卡片叠加曲线，最多选 4 项。点 i 查看口径，点曲线查看当日数据。';
    let panel=$('pilotDayComparison');
    if(!on){panel?.remove();return null;}
    if(!panel){
      panel=document.createElement('section');
      panel.id='pilotDayComparison';
      panel.className='ov-day';
      panel.setAttribute('aria-label','单日经营指标对比 · 美西时间');
      frame.append(panel);
    }
    return panel;
  }

  function receiptStatus(r){
    return r?.is_intraday?'盘中':r?.is_carried?'沿用盘中回包':r?.is_rolling?'可回补':
      r?.is_single_receipt?'历史 · 单批':'历史';
  }

  function earlierDay(data,day) {
    const matches=(data.previous_receipts||[]).filter(r=>r.day===day);
    if(data.previous_status!=='ready'||data.previous_covered_days!==1||
       data.previous_start_date!==day||data.previous_end_date!==day||
       data.previous_labels?.length!==1||data.previous_labels[0]!==day||matches.length!==1||
       matches[0].is_intraday||!V5Shell.pacificDay(matches[0].captured_at)||V5Shell.pacificDay(matches[0].captured_at)<day)return null;
    const cards=(data.cards||[]).map(c=>({...c,value:c.previous,observed_days:c.previous_covered_days,
      change_pct:null,change_points:null,change_amount:null,display_change:null}));
    return releasedBasis({...data,cards,start_date:day,end_date:day,is_intraday:false,
      ratio_evidence:data.previous_ratio_evidence??{},receipts:matches});
  }

  function ratioChangeProof(key,basis){
    const {data,days,daily,intraday,evidence,values}=basis;
    const rule=releasedInputs[key];
    if(!rule||daily||intraday||values[key]==null||!validDay(data.start_date))return '';
    const card=data.cards?.find(c=>c.metric===metricApi(key));
    const changesByPoint=rule[2]===100;
    const prior=num(card?.previous), before=data.previous_ratio_evidence?.[key];
    if(num(card?.display_change)==null||prior==null||data.previous_status!=='ready'||
       data.previous_covered_days!==days||card.previous_covered_days!==days||
       ![evidence[key],before].every(e=>num(e?.denominator)>0&&num(e?.raw)!=null&&!e.reason)||
       num(before.display)!==prior||!validDay(data.previous_start_date)||!validDay(data.previous_end_date)||
       data.previous_start_date!==offsetDate(data.start_date,-days)||
       data.previous_end_date!==offsetDate(data.start_date,-1))return '';
    const result=trendChange(card,key);
    if(result==='—'||(!changesByPoint&&prior<=0))return '';
    const a=fmtMetricVal(key,values[key]),b=fmtMetricVal(key,prior);
    const equation=changesByPoint?a+' − '+b:'('+a+' − '+b+') ÷ '+b+' × 100%';
    const interval=periodText({start_date:data.previous_start_date,end_date:data.previous_end_date});
    return `<section class="ov-ratio-proof"><b>${esc(key.toUpperCase())} 环比 · ${changesByPoint?'百分点变化':'相对变化'}</b>
      <div>${esc(equation)}<strong>${esc(result)}</strong></div>
      <small>上期为美西 ${esc(interval)}，按两期卡片显示值计算。</small>
    </section>`;
  }

  function renderSingle(basis) {
    const root=dayLayout(true);
    if(!root)return;
    const {data,intraday}=basis, day=state.dateStart, prior=offsetDate(day,-1);
    const selected=state.chartCompareMode==='time'?[state.primaryTimeMetric]:state.selectedMetrics;
    const todayReceipt=basis.receipts.find(r=>r.day===day);
    if(data.status!=='ready'||data.start_date!==day||data.end_date!==day||
       data.labels?.length!==1||data.labels[0]!==day||!todayReceipt||!basis.days||basis.days!==1){
      root.innerHTML='<p class="ov-day-empty" role="status">'+
        esc(data.status==='ready'?'单日回执与所选日期不一致，暂不展示对比。':unavailable(data.status))+'</p>';
      return;
    }
    const previous=earlierDay(data,prior);
    const oldReceipt=previous?.receipts[0];
    const cards=new Map(data.cards.map(c=>[c.metric,c]));
    const missing=data.previous_status==='outside_release'?'前一日超出该版本范围':
      data.previous_status==='scope_empty'?'前一日没有匹配商品':'前一日未取得完整回执';
    const pct=['acos','tacos'];
    const focused=state.chartCompareMode==='time';
    const button=(metric,value,date,receipt,ev,reason)=>{
      const label=value==null?'—':fmtMetricVal(metric.key,value);
      if(value==null||!receipt)return `<span class="ov-day-missing" title="${esc(reason||'无可用数值')}">—</span>`;
      const note=ev?.direct_zero_denominator?'原值 · 分母为零':'';
      const title=`${date} · ${metric.label} ${label} · 美西接收 ${pacificTime(productStamp(receipt))} · 查看口径`;
      return `<button type="button" class="ov-day-value" data-day="${esc(date)}" data-metric="${esc(metric.key)}"
        title="${esc(title)}" aria-label="${esc(title)}">${esc(label)}${note?'<small>'+note+'</small>':''}</button>`;
    };
    function change(key,card,allowed){
      const points=pct.includes(key);
      const ratio=releasedInputs[key];
      const diff=allowed?num(ratio?card?.display_change:card?.change_amount):null;
      if(diff==null)return '<span class="ov-day-missing">—</span>';
      if(diff===0)return '<span class="ov-day-same">持平</span>';
      const label=ratio?Math.abs(diff).toFixed(2)+(points?' 个百分点':'%'):fmtMetricVal(key,Math.abs(diff));
      const good=['spend','acos','tacos'].includes(key)?diff<0:diff>0;
      const changeText=(diff<0?'−':'+')+esc(label);
      const style='ov-day-change '+(good?'is-good':'is-bad');
      if(releasedInputs[key])return `<button type="button" class="${style}" data-change-proof="${key}"
        title="按卡片显示值计算，点击查看依据" aria-label="查看${key.toUpperCase()}变化依据，${changeText}">${changeText}</button>`;
      return `<span class="${style}">${changeText}</span>`;
    }
    const cue=intraday?'今日为盘中数据，前一日为全天参考，暂不计算涨跌。':
      !previous?missing+'，暂不计算涨跌。':'ACOS 和 TACOS 比较百分点，ROAS 比较相对变化。点击变化值查看计算依据。';
    const bars=(a,b,ok)=>{
      const max=Math.max(a||0,b||0);
      if(!ok||a<0||b<0||!max)return '';
      return `<span class="ov-day-bars" aria-hidden="true"><i style="width:${100*a/max}%"></i><i style="width:${100*b/max}%"></i></span>`;
    };
    const rows=selected.map(key=>{
      const meta=LX_METRICS.find(m=>m.key===key), card=cards.get(metricApi(key));
      if(!meta||['reserve','profit'].includes(key))return '';
      const a=basis.values[key],b=previous?.values[key]??null;
      const valid=a!=null&&b!=null&&!basis.evidence[key]?.direct_zero_denominator&&
        !previous?.evidence[key]?.direct_zero_denominator&&!intraday;
      const comparable=valid&&(!releasedInputs[key]||
        (num(basis.evidence[key]?.denominator)>0&&num(previous?.evidence[key]?.denominator)>0));
      const chart=bars(a,b,comparable);
      const value=button(meta,a,day,todayReceipt,basis.evidence[key],basis.notes[key]);
      const base=button(meta,b,prior,oldReceipt,previous?.evidence[key],previous?.notes[key]||missing);
      return `<div class="ov-day-row" data-day-row="${key}" style="--ink:${meta.color}">
        <div class="ov-day-name"><i></i>${esc(meta.label)}</div>
        ${intraday||!previous?'':chart||'<span class="ov-day-axis-empty" aria-hidden="true"></span>'}
        <div class="ov-day-now">${value}</div><div class="ov-day-before">${base}</div>
        ${intraday||!previous?'':'<div class="ov-day-delta">'+change(key,card,comparable)+'</div>'}
      </div>`;
    }).join('');
    const reference=intraday||!previous;
    const received=pacificTime(productStamp(todayReceipt));
    root.dataset.view=reference?'reference':'comparison';
    const dateTitle=(label,date,kind)=>`<div class="ov-day-date ${kind}"><span>${label}</span> ${esc(date)}</div>`;
    root.innerHTML=`<div class="ov-day-head"><span>美西业务日</span>
      ${reference?'':'<div class="ov-day-key"><i></i>所选日<i></i>前一日</div>'}
      ${dateTitle(intraday?'盘中':'所选日',day,'now')}${dateTitle('前一日',prior,'before')}
      ${reference?'':'<span class="ov-day-delta">较前一日增减</span>'}
      </div>${rows}
      <div class="ov-day-foot"><span>${esc(cue)}</span><span>美西接收 ${esc(received)}</span></div>`;
    if(focused){
      const key=selected[0],rule=releasedInputs[key];
      const detail=(source,r,date)=>{
        if(!r||!source)return '';
        const e=source.evidence[key];
        const inputs=rule&&e&&num(e.numerator)!=null&&num(e.denominator)!=null?
          `<div>${esc(basisAmount(num(e.numerator)))} ÷ ${esc(basisAmount(num(e.denominator)))}${rule[2]===100?' × 100%':''}　·　${esc(sourceName(e.source))}</div>`:'';
        return `<div><strong>${esc(date)}</strong>　${esc(reviewNote(r)||receiptStatus(r))}　·　${esc(fmtQuantity(r.child_count))} 个 ASIN　·　接收 ${esc(pacificTime(productStamp(r)))}${inputs}</div>`;
      };
      const details=document.createElement('div');
      details.className='ov-day-sources';
      details.innerHTML=detail(basis,todayReceipt,day)+detail(previous,oldReceipt,prior);
      root.append(details);
    }
    for(const target of root.querySelectorAll('[data-day][data-metric]')){
      target.addEventListener('click',()=>openPoint(data,target.dataset.metric,target.dataset.day));
    }
    for(const target of root.querySelectorAll('[data-change-proof]')){
      target.addEventListener('click',()=>openPoint(data,target.dataset.changeProof,day));
    }
  }

  function drawChart(basis) {
    const {data: trend, values, deltas, notes} = basis;
    const labelsForCards={...notes};
    if(pgMode && !basis.intraday){
      for(const key of Object.keys(notes)){
        if(notes[key]==='领星直返' && deltas[key]!=='—')delete labelsForCards[key];
      }
    }
    renderLxMetricCards(values, deltas, labelsForCards);
    if (pgMode) {
      const keys = LX_METRICS.filter(m => !['reserve','profit'].includes(m.key));
      $('lxMetricCardsGrid').querySelectorAll('.lx-metric-card').forEach((card, index) => {
        const metric = keys[index];
        if (!metric) return;
        card.tabIndex = 0;
        card.setAttribute('aria-label', `${metric.label}，${card.classList.contains('selected') ? '已选中' : '未选中'}，按回车切换指标`);
        if(!labelsForCards[metric.key] && /^[+-]?0(?:\.0+)?(?:%| 个百分点)$/.test(deltas[metric.key])){
          const movement=card.lastElementChild?.querySelector('.font-semibold');
          if(movement){movement.className='font-semibold text-slate-500';movement.textContent='持平';}
        }
        card.onkeydown = event => {
          if (event.target !== card || !['Enter',' '].includes(event.key)) return;
          event.preventDefault();
          toggleMetricCard(metric.key);
          $('lxMetricCardsGrid').querySelectorAll('.lx-metric-card')[index]?.focus();
        };
      });
    }
    if(singleRange())return renderSingle(basis);
    if(pgMode)dayLayout(false);
    const labels = (trend.labels ?? []).map(label => /^\d{4}-\d{2}-\d{2}$/.test(label)
      ? `${Number(label.slice(5, 7))}/${Number(label.slice(8, 10))}` : label);
    const entries = LX_METRICS.map(({key}) => [key, trend.series?.[metricApi(key)] ?? {}]);
    if (typeof Chart === 'function') {
      const released = pgMode ? releasedChart(trend) : {};
      renderTrendChart(values, {...released, labels, hasProvisionalTail: Boolean(trend.has_provisional_tail),
        provisionalStartIndex: trend.provisional_start_index,
        currentSeries: Object.fromEntries(entries.map(([key, series]) => [key, (series.current ?? labels.map(() => null)).map(num)])),
        prevSeries: Object.fromEntries(entries.map(([key, series]) => [key, (series.previous ?? labels.map(() => null)).map(num)]))});
    }
  }

  function addThumbnail(anchor, source, asin) {
    if (!anchor || !source) return;
    const image = document.createElement('img');
    image.className = 'w-9 h-9 shrink-0 rounded border border-slate-200 bg-white object-contain';
    image.alt = `${asin} 商品首图`;
    image.loading = 'lazy';
    image.decoding = 'async';
    image.referrerPolicy = 'no-referrer';
    image.addEventListener('error', () => image.remove(), {once: true});
    image.src = source;
    anchor.before(image);
  }

  function actionCard(item, daily = false) {
    const e = item.evidence ?? {};
    const hasAsin = Boolean(item.child_asin);
    const inventory = item.type.startsWith('LOW_STOCK');
    const label = ({LOW_STOCK_CRIT: '断货高危', LOW_STOCK_WARN: '库存预警', OVER_ACOS: 'ACOS 关注',
      SPEND_JUMP: '花费异动', NATURAL_SHARE_CHANGE: '自然单异动', PENDING_SEARCH_TERMS: '待查词校验'})[item.type] ?? '库存关注';
    const tone = item.type === 'LOW_STOCK_CRIT' ? 'rose' : inventory ? 'amber' : 'orange';
    const palette = {
      rose: ['bg-rose-50/60 border-rose-200', 'bg-rose-100 text-rose-700'],
      amber: ['bg-amber-50/60 border-amber-200', 'bg-amber-100 text-amber-800'],
      orange: ['bg-orange-50/40 border-orange-200', 'bg-orange-100 text-orange-800']
    }[tone];
    const summary = inventory || e.fba_available != null
      ? `FBA 可售 ${fmtQuantity(e.fba_available)} 件 · 在途 ${fmtQuantity(e.fba_inbound)} 件 · DOS ${fmtQuantity(e.dos_days)} 天 · 库存快照 ${e.snapshot_date ?? '—'}`
      : item.type === 'PENDING_SEARCH_TERMS' ? `${fmtQuantity(e.pending_count)} 条待复核 · ${fmtQuantity(e.aba_pending_count)} 条待 ABA 核验`
      : e.acos_pct != null ? `ACOS ${percent(e.acos_pct)} · 目标 ${percent(e.target_acos)}`
      : e.spend != null ? `广告花费 ${fmtMoney(e.spend)}` : `自然订单占比 ${percent(e.natural_order_share_pct)}`;
    const row = document.createElement('div');
    row.className = daily ? 'p-4 flex items-center justify-between flex-wrap gap-3 hover:bg-slate-50 transition'
      : `p-3.5 rounded-xl border ${palette[0]} flex items-center justify-between flex-wrap gap-3`;
    row.innerHTML = `<div class="flex items-start gap-2.5"><span class="px-2 py-0.5 rounded text-[11px] font-bold ${palette[1]} shrink-0">${label}</span><div>
      <div class="font-semibold text-slate-900">${esc(item.child_asin ?? item.parent_asin ?? '搜索词复核')}</div>
      <div class="text-xs text-slate-600 mt-0.5">${esc(summary)}</div></div></div>
      <div class="flex items-center gap-2 shrink-0">
      ${hasAsin && !focusScope ? '<button data-diagnose class="px-2.5 py-1 rounded-lg bg-slate-900 text-white text-[11px] font-medium hover:bg-slate-800">✦ 双核诊断</button>' : ''}
      <button data-open class="px-2.5 py-1 rounded-lg bg-white border border-slate-300 text-slate-700 text-[11px] font-semibold hover:border-blue-500">${hasAsin ? '去处理 →' : '去查词清洗 →'}</button></div>`;
    if (hasAsin) addThumbnail(row.firstElementChild.lastElementChild, item.thumbnail_url, item.child_asin);
    row.querySelector('[data-diagnose]')?.addEventListener('click', () => {
      toggleMcp(true);
      ask(inventory ? '核对 FBA 可售与自然订单' : '核对父体广告归因', {
        child_asin: item.child_asin, parent_asin: item.parent_asin,
        intent: inventory ? 'check_fba_dos_and_organic' : 'get_parent_attribution'
      });
    });
    row.querySelector('[data-open]').addEventListener('click', () => {
      if (!hasAsin) {
        if (pgMode) return openReview('term-insights');
        populateProducts('termProduct', 'pilot');
        $('termPending').checked = true;
        return switchTab('adsdata', 'searchterms');
      }
      state.search = item.child_asin;
      $('asinSearchInput').value = item.child_asin;
      state.expanded.add(item.parent_asin);
      switchTab('adsdata', 'matrix');
    });
    return row;
  }

  function renderActions(target, data, daily = false) {
    if (pgMode && data.status !== 'ready') {
      if (!daily) {
        text('navBadgeAds', '—');
        text('subTabStBadge', '—');
        if (data.status === 'awaiting_rule_evidence') {
          if(focusScope)return notice(target,'当前试点版本还没有可核对的巡检结果。');
          const block = document.createElement('div');
          block.className = 'released-review';
          block.innerHTML = '<strong>当前版本还没有巡检结果</strong>' +
            '<p>风险项和待办数量尚未核实，请先检查数据覆盖和同步记录。</p>' +
            '<button type="button">查看同步与对账记录 →</button>';
          block.querySelector('button').onclick = () => switchTab('sync');
          return $(target).replaceChildren(block);
        }
      }
      return notice(target, unavailable(data.status));
    }
    if (!daily) {
      const pending = data.items?.find(item => item.type === 'PENDING_SEARCH_TERMS')?.evidence?.pending_count;
      const fullCoverage = data.coverage?.search_terms?.status === 'ready';
      const label = fmtQuantity(pending ?? (fullCoverage ? 0 : null));
      text('navBadgeAds', label);
      text('subTabStBadge', label);
    }
    if (data.items?.length) $(target).replaceChildren(...data.items.map(item => actionCard(item, daily)));
    else notice(target, data.status === 'ready' ? (daily ? '暂无异动' : '暂无待办') : '暂无数据');
  }

  function renderCategory(data) {
    if (pgMode) {
      text('categoryContributionTitle', '卫浴细分品类经营贡献');
      text('categoryContributionDescription', '销售和广告取相同范围，按当前父体分类汇总');
      if (data.status !== 'ready') return notice('categoryContributionBody', unavailable(data.status));
      const leaders = data.parent_leaders || [];
      if (!data.categories?.length && data.unclassified && leaders.length) {
        text('categoryContributionTitle', '父体与单品销售贡献');
        text('categoryContributionDescription', `${fmtQuantity(data.unclassified.child_count)} 个子体待分类 · 按销售额列出前 ${leaders.length} 项`);
        $('categoryContributionBody').innerHTML = leaders.map((row,index) => {
          const label = row.parent_asin || row.child_asin || '未识别商品';
          const title = row.title && row.title !== label ? row.title : '';
          const pct = num(row.sales_share_pct);
          const width = Math.min(100,Math.max(0,pct ?? 0));
          return `<div class="released-leader">
            <div><strong>${index+1}　${esc(label)}</strong><span title="${esc(title)}">${esc(title)}</span><b>${fmtMoney(num(row.sales))}</b></div>
            <div class="released-bar"><i style="width:${width}%"></i></div>
            <div><span>销售占比 ${percent(pct)}</span><small>花费 ${fmtMoney(num(row.spend))} · TACOS ${percent(num(row.tacos))}</small></div>
          </div>`;
        }).join('');
        return;
      }
    }
    const groups = [...(data.categories ?? []), ...(data.unclassified ? [data.unclassified] : [])];
    const items = groups.filter(item => item.child_count &&
      (state.globalCategory === 'ALL' || item.category === state.globalCategory) &&
      ['sales', 'spend', 'tacos', 'settlement_gross_profit'].some(key => (item[key] ?? item.observed?.[key]) != null));
    const colors = {shower: 'bg-teal-600', faucet: 'bg-blue-600', tub: 'bg-indigo-500'};
    $('categoryContributionBody').innerHTML = items.map(item => {
      const sales = num(item.sales);
      const spend = num(item.spend);
      const tacos = num(item.tacos);
      const share = num(item.sales_share_pct);
      const width = Math.max(0, Math.min(100, share ?? 0));
      const periodNote = key => {
        const days = item.observed_days?.[key];
        return days != null && days < data.window_days ? ` (${days}/${data.window_days} 天)` : '';
      };
      return `<div class="space-y-1.5 pb-3 border-b border-slate-100 last:border-0 last:pb-0">
        <div class="flex items-center justify-between text-xs"><span class="font-bold text-slate-800">${esc(categoryNames[item.category] ?? '未分类子体')}</span>
        ${data.settlement_available ? `<span class="tabular-nums font-bold text-emerald-600">贡献利润 ${fmtMoney(num(item.settlement_gross_profit))}</span>` : ''}</div>
        <div class="w-full h-2 rounded-full bg-slate-100 overflow-hidden"><div class="h-full rounded-full ${colors[item.category] ?? 'bg-teal-500'}" style="width:${width}%"></div></div>
        <div class="flex items-center justify-between text-[11px] text-slate-500 tabular-nums"><span>销售额 ${fmtMoney(sales)}${periodNote('sales') || (share == null ? '' : ` (占 ${percent(width)})`)}</span>
        <span>花费 ${fmtMoney(spend)}${periodNote('spend')} · TACOS ${percent(tacos)}${periodNote('tacos')}</span></div></div>`;
    }).join('');
    if (!items.length) notice('categoryContributionBody', '暂无数据');
  }

  function periodText(period) {
    if (!period?.start_date || !period.end_date) return '—';
    return period.start_date === period.end_date ? period.start_date : `${period.start_date} 至 ${period.end_date}`;
  }

  function paintSalesBasis(id, basis) {
    if (pgMode) return paintReleasedBasis(id, basis);
    const {data, values, intraday, salesScope, adScope, parents, warning, daily} = basis;
    const host = $(id);
    const strip = document.createElement('div');
    strip.className = 'pilot-basis-strip' + (warning ? ' pilot-basis-warning' : '');
    const detail = document.createElement(parents.length ? 'details' : 'div');
    const summary = document.createElement(parents.length ? 'summary' : 'p');
    const description = intraday ? `${salesScope} · ${fmtQuantity(data.today_observation?.child_count)} 个子体` :
      `销售、订单、件数按${salesScope}汇总　·　广告按 ${adScope}汇总　·　TACOS 分母 ${basisAmount(values.pilotSales)}（试点销售额）`;
    summary.textContent = [warning, description].filter(Boolean).join('　｜　');
    detail.append(summary);
    if (parents.length) {
      const stamp = document.createElement('p');
      stamp.textContent = `${periodText(basis.period)} 美西　·　Listing 采集 ${pacificTime(data.listing_as_of)} 美西`;
      detail.append(stamp);
      for (const row of parents) {
        const line = document.createElement('p');
        const totals = item => `${basisAmount(num(item?.total_sales))} · ${fmtQuantity(item?.total_orders)} 单 / ${fmtQuantity(item?.total_units)} 件`;
        line.textContent = `${row.parent_asin}　领星 ${totals(row.listing)}　｜　试点 ${totals(row.pilot)}`;
        if (data.listing_as_of && row.listing_only?.length) line.textContent += `　仅父体包含 ${row.listing_only.join('、')}`;
        if (data.listing_as_of && row.pilot_only?.length) line.textContent += `　仅试点包含 ${row.pilot_only.join('、')}`;
        detail.append(line);
      }
    }
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = '指标口径';
    button.setAttribute('aria-haspopup', 'dialog');
    button.onclick = () => openMetricBasis(intraday ? 'sales' : 'tacos', basis);
    strip.append(detail, button);
    host.replaceChildren(strip);
    if (!daily && (data.today_observation || data.realtime_pending)) {
      const live = data.today_observation, note = document.createElement('p');
      note.className = 'py-1 text-xs text-amber-800';
      note.textContent = live ? `美西 ${live.report_date} 暂估 · 采集 ${pacificTime(live.collected_at)} 美西 · 销售额 ${formatSales(num(live.sales?.total_sales))} · ${fmtQuantity(live.sales?.total_orders)} 单 / ${fmtQuantity(live.sales?.total_units)} 件${intraday ? '' : ' · 今日未计入区间汇总'}`
        : '今日尚无领星销售快照' + (intraday ? '' : ' · 区间汇总仅含已结束日');
      host.append(note);
    }
  }

  function openMetricBasis(key, basis = overviewSnapshot && metricBasis(overviewSnapshot)) {
    if (!basis) return showToast('当前没有可核对的取数记录');
    if (pgMode) return openReleasedBasis(key, basis);
    const {data, daily, period, days, coverage, values, notes, intraday, salesScope, adScope, warning} = basis;
    const metric = LX_METRICS.find(item => item.key === key);
    if (!metric) return;
    const dialog = $('pilotMetricBasis');
    text('pilotBasisTitle', `指标口径 · ${metric.label}`);
    const covered = k => coverage[k] == null || !days ? '—' : `${coverage[k]}/${days} 天`;
    const field = (label, value) => `<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`;
    const result = k => fmtMetricVal(k, values[k]) + (notes[k] ? `（${notes[k]}）` : '');
    const scope = data.category === 'ALL' ? '全部品类' : categoryNames[data.category] ?? data.category;
    const syncTime = intraday ? data.today_observation?.collected_at : data.last_sync_pst;
    const formulas = Object.entries(ratioInputs).map(([k, [top, bottom, multiplier]]) => {
      const suffix = multiplier === 100 ? ' × 100%' : '';
      return `<section class="pilot-formula${k === key ? ' is-focus' : ''}">
        <h4>${k.toUpperCase()}　${esc(result(k))}</h4>
        <p>${operandLabels[top]} ÷ ${operandLabels[bottom]}${suffix}</p>
        <p>${basisAmount(values[top])} ÷ ${basisAmount(values[bottom])}${suffix}　·　输入覆盖 ${covered(k)}</p>
      </section>`;
    }).join('');
    const provisional = daily ? period?.provisional : data.has_provisional_tail;
    $('pilotBasisBody').innerHTML = `
      ${warning ? `<p class="pilot-basis-warning">${esc(warning)}</p>` : ''}
      <dl>
        ${field('业务日 · 美西', periodText(period))}
        ${field('店铺与品类', [data.store_id, scope, daily && data.parent_asin !== 'ALL' && data.parent_asin, data.currency].filter(Boolean).join(' · ') || '—')}
        ${field(metric.label, result(key))}
        ${field('指标输入覆盖', covered(key))}
        ${field('销售、订单、件数', `${salesScope} · ${basisAmount(values.sales)}`)}
        ${field('广告与三率', adScope)}
        ${!intraday ? field('TACOS 分母', `试点销售额 · ${basisAmount(values.pilotSales)}`) : ''}
      </dl>
      <h3>${intraday ? '盘中快照仅含销售、订单与件数' : '按区间合计计算，零分母或缺数据时显示 —'}</h3>
      ${intraday ? '' : formulas}
      <dl>
        ${field(intraday ? '盘中采集 · 美西' : '报表同步 · 美西', pacificTime(syncTime))}
        ${basis.full ? field('Listing 采集 · 美西', pacificTime(data.listing_as_of)) : ''}
        ${!daily && !intraday ? field('环比区间 · 美西', periodText({start_date:data.previous_start_date, end_date:data.previous_end_date})) : ''}
      </dl>
      ${provisional ? '<p>区间含归因暂定日，广告销售和比率可能修订。</p>' : ''}
      ${num(data.brand_allocation_pending_days) > 0 ? `<p>品牌广告有 ${num(data.brand_allocation_pending_days)} 天待分摊。</p>` : ''}
      <p>以上为旧版报表取数依据。采集时刻仅代表本地记录，领星源端更新时间与本次对账结果未返回。</p>`;
    dialog.showModal();
    dialog.scrollTop = 0;
  }

  let overviewSnapshot;
  let overviewKey, overviewAt = 0, overviewStale = false;
  const overviewPanels = new Set();
  function loadOverview(refresh = false) {
    if (!store || !hasCoverage()) return;
    if(!singleRange())prepareChart();
    const params = {...scopeParams(), ...selectedDates(), paired: true};
    const key = JSON.stringify(params);
    const paint = summary => {
      const basis = metricBasis(summary);
      drawChart(basis);
      paintSalesBasis('overviewSalesBasis', basis);
      if(pgMode)showTodayCost(basis);
      if (overviewStale) {
        const message = document.createElement('p');
        message.className = 'pilot-basis-warning';
        message.textContent = '更新失败，保留上次读取的同范围数据。';
        message.setAttribute('role', 'alert');
        $('overviewSalesBasis').prepend(message);
      }
    };
    if (overviewKey === key && overviewSnapshot && !refresh) return paint(overviewSnapshot);
    overviewPanels.clear();
    if (overviewKey !== key) {
      clearTodayCost();
      overviewSnapshot = null;
      overviewStale = false;
      $('lxMetricCardsGrid').replaceChildren();
      $('overviewSalesBasis').replaceChildren();
      if (pgMode) $('releasedNoTrend').hidden = true;
      if (trendChartInstance) { trendChartInstance.destroy(); trendChartInstance = null; }
      $('chartActiveLegend').replaceChildren();
      if(pgMode){
        const single=singleRange();
        const panel=dayLayout(single);
        if(panel)panel.replaceChildren();
        $('provisionalLegendPill')?.classList.add('hidden');
        if(!single)text('chartModeHint','');
      }
    }
    overviewKey = key;
    notice('actionCenterList', '正在读取经营待办…');
    notice('categoryContributionBody', '正在读取品类贡献…');
    const get = (path, query, signal) => request(`${api}/overview/${path}`,
      fastDocument && (path==='summary-cards'||path==='category-contribution')
        ? {...query,include_parent_index:false} : query, {signal});
    const primary = readView('overview', params, signal => get('summary-cards', params, signal), summary => {
      overviewStale = false;
      overviewSnapshot = summary;
      overviewAt = Date.now();
      paint(summary);
    }, () => {
      if (overviewSnapshot) {
        overviewStale = true;
        return paint(overviewSnapshot);
      }
      drawChart(metricBasis({}));
      text('overviewSalesBasis', '指标数据暂不可用，请稍后重试。');
    });
    readView('category', params, signal => get('category-contribution', params, signal), data => { renderCategory(data); overviewPanels.add('category'); },
      () => notice('categoryContributionBody', '品类数据暂未读到'));
    readView('actions', params, signal => get('action-center', params, signal), data => { renderActions('actionCenterList', data); overviewPanels.add('actions'); },
      () => notice('actionCenterList', '经营待办暂未读到'));
    return primary;
  }

  function matrixPeriod() {
    if (!hasCoverage() || (matrixWindow === state.dateStart + state.dateEnd && matrix?.status !== 'ready')) return '暂无数据';
    return `${state.dateStart} - ${state.dateEnd}` + (matrix?.inventory_snapshot_missing ? ' · 所选日期没有历史库存快照' : matrix?.inventory_date ? ` · 库存快照 ${matrix.inventory_date}` : '');
  }

  function advertised(row) {
    const ad = row.advertising ?? {};
    return {totalSales: num(ad.total_sales), spend: num(ad.spend), adSales: num(ad.ad_sales), orders: num(ad.ad_orders),
        units: num(ad.ad_units), clicks: num(ad.ad_clicks), ctr: num(ad.ctr_pct), cpc: num(ad.cpc), cvr: num(ad.cvr_pct),
        roas:num(ad.roas), ratioSources:ad.ratio_sources || {},
      directAcos: num(ad.direct_acos_pct), directSales: num(ad.direct_ad_sales), parentAcos: num(ad.acos_pct), tacos: num(ad.tacos_pct),
      fbaAvail: num(row.fba_available), fbaInbound: num(row.fba_inbound), breakEvenAcos: null, retReserve: null,
      postAdProfit: matrix?.settlement_available ? num(row.settlement_gross_profit) : null, postAdMargin: null};
  }

  function parents(ignoreGlobalCategory) {
    if (!ignoreGlobalCategory && (!hasCoverage() || matrixWindow !== state.dateStart + state.dateEnd)) return [];
    return (matrix?.parents ?? []).map(parent => {
      const category = categoryCodes[parent.category] ?? (Object.hasOwn(categoryNames,parent.category) ? parent.category : 'unclassified');
      const stage = parent.children?.[0]?.lifecycle_stage;
      const children = (parent.children ?? []).map(child => ({...advertised(child), asin: child.child_asin,
        thumbnail: child.thumbnail_url,
        variant: pgMode ? esc(matrixSkus(child.seller_skus)?.preview || child.title || '子体') :
          child.inventory_detail?.listing_active === false ? '已停售' : '在售子体',
        role: pgMode && !child.profile_revision ? '待设置' : (variantRoles[child.variant_role] ?? '常规变体'), color: '#94a3b8', dos: num(child.dos_days),
        dosLabel: child.dos_state === 'no_sales' ? '无销量' : matrix.inventory_snapshot_missing ? '无历史快照'
          : child.fba_available == null ? '缺可售库存'
          : child.inventory_detail?.missing_sales_dates?.length ? '缺近30天销量' : '暂无 DOS'}));
      const targets = new Set(parent.children.map(child => num(child.effective_target_acos)).filter(value => value != null));
      return {...advertised(parent), id: parent.parent_asin || parent.group_key,
        parentAsin: parent.parent_asin || '', category,
        thumbnail: parent.thumbnail_url, name: esc(pgMode ? parent.title || categoryNames[category] :
          categoryNames[category] ?? parent.category ?? parent.parent_asin),
        stockMissing: matrix.inventory_snapshot_missing, stage, stageLabel: stages[stage] ?? '—',
        targetAcos: targets.size === 1 ? Array.from(targets)[0] : null, children, minDos: num(parent.dos_days),
        alerts: [parent.dos_alert === 'critical' || parent.dos_alert === 'warning' ? 'LOW_STOCK' : null,
          parent.over_target_acos ? 'OVER_ACOS' : null, parent.below_profit_floor ? 'LOW_MARGIN' : null].filter(Boolean)};
    }).filter(parent => ignoreGlobalCategory || state.globalCategory === 'ALL' || parent.category === state.globalCategory);
  }

  // Only the PostgreSQL workspace uses these controls. The older prototype
  // keeps its own column keys and its original parent/child renderer.
  const pcColumns = [
    ['sales','销售额',true], ['volumeAlt','总订单 / 总销量',false], ['spend','广告花费',true],
    ['adSales','广告销售额',true], ['clicks','点击 / CTR',true], ['cpc','CPC',true],
    ['vol','广告订单 / 件数',true], ['cvr','广告 CVR',false], ['','ACOS',true],
    ['tacos','TACOS',true], ['roas','ROAS',true], ['dos','FBA 可售 / DOS',false]
  ];
  const matrixRanges = {sales:'销售额',spend:'广告花费',acos:'ACOS (%)',tacos:'TACOS (%)',roas:'ROAS'};
  const matrixLabels = {ad_orders_max:'广告订单 ≤ ',has_spend:'有广告花费',unassigned:'仅未归属'};
  for (const [key,label] of Object.entries(matrixRanges)) {
    matrixLabels[key+'_min']=label+' ≥ ';
    matrixLabels[key+'_max']=label+' ≤ ';
  }
  let matrixView='parent', matrixFilters={}, matrixPending=false, matrixRowsPage=null;
  const familyReads = new Map();
  const familyKey = p => p.parent_asin || p.group_key;
  const rowCount = p => num(p.child_count) ?? p.children.length;
  const labelsForSort = {sales_desc:'销售额降序',spend_desc:'广告花费降序',acos_desc:'ACOS 降序',
    roas_desc:'ROAS 降序',tacos_desc:'TACOS 降序',count_desc:'子体数降序'};
  const pcButton = (label,click,cls='') => {
    const b=document.createElement('button');
    b.type='button';b.className='mx-btn '+cls;b.textContent=label;b.onclick=click;return b;
  };
  function renderMatrixFilters(){
    const flat=matrixView==='child';
    for (const b of $('mxViews').children) b.setAttribute('aria-pressed',String(b.dataset.level===matrixView));
    const sort=$('sortSelect');
    sort.querySelector('[value=count_desc]').disabled=flat;
    if (flat && state.sortBy==='count_desc') state.sortBy='sales_desc';
    sort.value=state.sortBy;
    $('editCategories').hidden=!!focusScope || flat || !canOperate();
    $('mxQuick').value=state.alertFilter==='OVER_ACOS'?'target':matrixFilters.has_spend ?
      matrixFilters.ad_orders_max==='0'?'empty':'spend':'all';
    const chips=$('mxChips');
    chips.replaceChildren();
    const chip=(label,drop)=>chips.append(pcButton(label+' ×',()=>{drop();filterMatrix();},'mx-chip'));
    if (state.search.trim()) chip(state.search.trim(),()=>{state.search=$('asinSearchInput').value='';});
    if (state.alertFilter!=='ALL') chip(({OVER_ACOS:'超目标 ACOS',LOW_STOCK:'低库存',LOW_MARGIN:'低利润'})[state.alertFilter] || '预警条件',()=>{state.alertFilter='ALL';});
    for(const [k,v] of Object.entries(matrixFilters)) chip(matrixLabels[k]+(v===true?'':v),()=>{delete matrixFilters[k];});
    chips.hidden=chips.childElementCount===0;
  }
  function setupMatrixFilters(panel){
    const dlg=document.createElement('dialog');
    dlg.id='mxFilterDialog';dlg.setAttribute('aria-labelledby','mxFilterTitle');
    dlg.innerHTML=`<form><header><h2 id="mxFilterTitle">商品筛选</h2>
      <button type="button" aria-label="关闭">×</button></header>
      <div class="mx-form"><p id="mxFilterBasis"></p>
      ${Object.entries(matrixRanges).map(([key,label])=>`<div><b>${label}</b>
        <input type="number" name="${key}_min" min="0" step="any" placeholder="最低" aria-label="${label}下限"> 至
        <input type="number" name="${key}_max" min="0" step="any" placeholder="最高" aria-label="${label}上限"></div>`).join('')}
      <label>广告订单上限 <input type="number" name="ad_orders_max" min="0" step="1" placeholder="不限"></label>
      <label><input type="checkbox" name="has_spend"> 仅看有广告花费</label>
      ${focusScope?'':'<label><input type="checkbox" name="unassigned"> 仅看未归属商品</label>'}
      <small role="status"></small></div>
      <footer><button type="button" class="mx-btn">清空条件</button><button type="submit" class="mx-btn mx-primary">应用筛选</button></footer>
      </form>`;
    document.body.append(dlg);
    const form=dlg.firstElementChild,feedback=form.querySelector('small');
    form.querySelector('header button').onclick=()=>dlg.close();
    form.querySelector('footer button').onclick=()=>{form.reset();feedback.textContent='';};
    form.onsubmit=e=>{
      e.preventDefault();
      const next={};
      for(const [k,v] of new FormData(form)){
        if(!v)continue;
        if(v==='on') {next[k]=true;continue;}
        if(!Number.isFinite(+v) || +v<0 || (k==='ad_orders_max'&&!Number.isSafeInteger(+v))){
          feedback.textContent='请检查数字范围。';return;
        }
        next[k]=String(+v);
      }
      for(const [k,label] of Object.entries(matrixRanges)){
        if(+next[k+'_min']>+next[k+'_max']){feedback.textContent=label+'下限不能大于上限。';return;}
      }
      matrixFilters=next;dlg.close();filterMatrix();
    };
    $('mxMore').onclick=()=>{
      text('mxFilterBasis',`${matrixView==='child'?'按子体自身数据':'按整款合计'}筛选，包含上下限。缺失值不按零参与筛选。`);
      for(const el of form.querySelectorAll('input')){
        if(el.type==='checkbox') el.checked=!!matrixFilters[el.name];
        else el.value=matrixFilters[el.name] ?? '';
      }
      feedback.textContent='';dlg.showModal();
    };
    $('mxQuick').onchange=e=>{
      delete matrixFilters.has_spend;
      if (matrixFilters.ad_orders_max==='0') delete matrixFilters.ad_orders_max;
      const quick=e.target.value;
      state.alertFilter=quick==='target'?'OVER_ACOS':'ALL';
      if(quick==='spend'||quick==='empty') matrixFilters.has_spend=true;
      if(quick==='empty') matrixFilters.ad_orders_max='0';
      filterMatrix();
    };
    $('mxReset').onclick=()=>{
      matrixFilters={};state.alertFilter='ALL';state.stage='ALL';state.sortBy='sales_desc';
      state.search=$('asinSearchInput').value='';filterMatrix();
    };
    $('mxViews').onclick=e=>{
      const next=e.target.dataset.level;
      if(!next || next===matrixView) return;
      matrixView=next;filterMatrix();
    };
    const input=$('asinSearchInput');
    input.maxLength=80;input.placeholder='商品名、父子 ASIN 或 MSKU';input.setAttribute('aria-label',input.placeholder);
    input.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();filterMatrix();}});
    const sort=$('sortSelect');
    sort.replaceChildren(...Object.entries(labelsForSort).map(([k,l])=>new Option(l,k)));
    sort.setAttribute('aria-label','排序');state.sortBy='sales_desc';sort.value=state.sortBy;
    panel.querySelector('button[onclick="exportParentCsv()"]').textContent='导出筛选结果';
  }
  function setupMatrixPanel(panel){
    // Keep legacy IDs used by URL handling and status updates, but expose only
    // one catalogue. The product-specific tools live on their respective rows.
    $('adsSubTabBar').parentElement.classList.add('hidden');
    $('adsSubTabBar').parentElement.hidden=true;
    const heading=panel.querySelector('h2').parentElement;
    heading.className='mx-heading';
    heading.innerHTML=`<h2>父子体归因矩阵</h2><div id="mxViews">
      <button type="button" data-level="parent" aria-pressed="true">父体分组</button>
      <button type="button" data-level="child" aria-pressed="false">子体平铺</button></div>
      <span id="mxCount"></span>`;
    const search=$('asinSearchInput').parentElement,sort=$('sortSelect');
    const bar=search.parentElement.parentElement;
    $('stageFilter').hidden=true;$('alertFilterBar').hidden=true;
    const quick=document.createElement('select');
    quick.id='mxQuick';quick.className=sort.className;quick.setAttribute('aria-label','表现筛选');
    quick.innerHTML='<option value="all">全部表现</option><option value="spend">有广告花费</option><option value="empty">有花费无广告订单</option><option value="target">超目标 ACOS</option>';
    const more=pcButton('更多筛选',null,'mx-secondary');more.id='mxMore';
    const reset=pcButton('重置',null,'mx-reset');reset.id='mxReset';
    const chips=document.createElement('div');chips.id='mxChips';chips.hidden=true;
    const live=document.createElement('div');live.id='mxState';live.setAttribute('role','status');
    bar.className='mx-filterbar';
    bar.replaceChildren(search,quick,sort,more,reset,$('stageFilter'),$('alertFilterBar'));
    bar.after(chips,live);
    const table=$('parentMatrixBody').closest('table');
    table.classList.add('mx-table');
    table.querySelector('thead tr').innerHTML=`<th class="sticky-col">商品 / ASIN 与款式</th>
      ${pcColumns.map(([k,label])=>`<th ${k?'data-col="'+k+'"':''}>${label}</th>`).join('')}
      <th class="matrix-actions-cell">操作</th>`;
    // Persist only opt-in columns. The merged ACOS cannot be hidden by an
    // older setting for either of the two former display columns.
    MATRIX_COLS.splice(0,MATRIX_COLS.length,...pcColumns.filter(([k])=>k).map(([key,label,defaultOn])=>({key,label,defaultOn})));
    state.visibleCols=new Set(MATRIX_COLS.filter(c=>c.defaultOn).map(c=>c.key));
    $('customColPopover').querySelector('span').textContent='自定义展示列';
    $('customColBtn').querySelector('span')?.remove();
    renderCustomColChecklist();applyColVisibility();
    setupMatrixFilters(panel);
  }
  function matrixMatches(){
    return matrix?.status==='ready' && matrix.release_id===store.release_id &&
      matrixWindow===state.dateStart+state.dateEnd && matrixQuery===JSON.stringify(matrixArgs());
  }
  function matrixBusy(message, retry) {
    matrixPending=!!message;
    const panel=$('subtab-matrix');
    const body=$('parentMatrixBody');
    if (!panel || !$('mxState')) return;
    panel.setAttribute('aria-busy',String(matrixPending&&!retry));
    panel.querySelector('button[onclick="exportParentCsv()"]').disabled=matrixPending;
    const pager=$('parentMatrixBodyPager');
    if (pager) pager.inert=matrixPending;
    body.inert=matrixPending;
    body.classList.toggle('mx-stale',matrixPending);
    $('mxState').replaceChildren();
    if (!message) return;
    if(matrix && matrix.release_id!==store.release_id || !matrix)body.replaceChildren();
    const old=body.childElementCount && matrix?.status==='ready' ?
      ` · 旧结果 ${matrix.sales_start_date} 至 ${matrix.sales_end_date}，暂不可操作` : '';
    $('mxState').append(message+old);
    if(retry)$('mxState').append(pcButton('重试',retry,'mx-secondary'));
  }
  function cancelFamilyReads(){
    for(const name of familyReads.values())ongoing.get(name)?.controller.abort();
    familyReads.clear();
  }
  function verifyMatrixPage(data,page){
    if(data.release_id!==store.release_id || data.release_stage!==store.stage ||
      data.store_id!==store.store_id || data.page!==page || data.sales_start_date!==state.dateStart ||
      data.sales_end_date!==state.dateEnd || (data.view && data.view!==matrixView))
      throw Error('矩阵版本、日期或页码已变更，请重新读取');
  }
  function readFamily(p){
    if(!matrixMatches() || familyReads.has(p) || p.children.length || !matrix.summary_only)return;
    const owner=matrix,key=p.group_key,name='matrix:'+key;
    const params={...matrixArgs(),family_key:key,page:1,page_size:1};
    familyReads.set(p,name);
    const current=()=>matrix===owner && matrixMatches() && familyReads.get(p)===name;
    const update=()=>{
      familyReads.delete(p);
      if(state.expanded.has(familyKey(p)))renderPgMatrix();
    };
    readView(name,params,signal=>request(`${api}/ads/parent-matrix`,params,{signal}),data=>{
      if(!current())return;
      verifyMatrixPage(data,1);
      const family=data.parents?.[0];
      if(data.status!=='ready'||data.parents.length!==1||family?.group_key!==key||
        !family.children?.length||family.children.length!==rowCount(p) ||
        family.category!==p.category || family.category_revision!==p.category_revision)throw Error('商品归属已变动，请刷新矩阵');
      p.children=family.children;
      assignmentRows.delete(owner);
      update();
    },()=>{if(current()){p.readFailed=true;update();}});
  }
  function breakdown(ad,asin){
    const panel=document.createElement('dialog');
    panel.className='mx-breakdown';
    panel.setAttribute('aria-label','广告花费明细');
    const rows=[['SP','ads_sp_cost'],['SD','ads_sd_cost'],['SB 分摊','shared_ads_sb_cost'],['SBV 分摊','shared_ads_sbv_cost']];
    panel.innerHTML=`<header><h2>广告花费 · ${esc(asin)}</h2></header><div>
      <small>${esc(state.dateStart)} 至 ${esc(state.dateEnd)} · 美西 · 版本 ${esc(displayVersion(store.release_id))}</small>
      <dl>${[['总花费','spend'],...rows].map(([label,k])=>`<dt>${label}</dt><dd>${fmtMoney(num(ad[k]))}</dd>`).join('')}</dl>
      <p>按领星产品表现展示各渠道金额。单个活动的已采集小计可能只覆盖部分日期。</p></div>`;
    panel.querySelector('header').append(pcButton('关闭',()=>panel.close()));
    panel.onclose=()=>panel.remove();
    document.body.append(panel);panel.showModal();
  }
  function ratioDisplay(ad,key) {
    const value=num(ad[key==='roas'?'roas':key+'_pct']);
    const source=ad.ratio_sources?.[key];
    const direct=source==='lingxing';
    if(value==null || (!direct && source!=='ratio_of_sums'))return '<span class="mx-muted">—</span>';
    const zero=direct && num(ad[{acos:'ad_sales',tacos:'total_sales',roas:'spend'}[key]])===0;
    const hint=direct?'领星直返'+(zero?' · 分母为零，保留领星原值':''):'按同范围合计金额计算';
    return `<span class="mx-ratio" title="${hint}">${value.toFixed(2)}${key==='roas'?'':'%'}${zero?' ⓘ':''}</span>`;
  }
  function matrixCpc(ad) {
    // The compatible API's cpc field is already rounded to four places.
    // Use the exact spend and clicks so a second rounding cannot add a cent.
    if (pgMode && window.PilotV6Products?.productCpc)
      return window.PilotV6Products.productCpc({values:{spend:ad.spend,clicks:ad.ad_clicks}});
    return fmtMoney(num(ad.cpc));
  }
  function matrixRow(p,c) {
    const flat=matrixView==='child';
    const item=c||p,ad=item.advertising||{};
    const parent=p.parent_asin || '';
    const asin=c?.child_asin||parent||p.group_key.replace(/^unassigned:/,'');
    const skus=matrixSkus(item.seller_skus);
    const q=matrixSearch.toLowerCase();
    const hit=!!q && (skus?.hits || asin.toLowerCase().includes(q) || item.title?.toLowerCase().includes(q));
    const title=item.title || skus?.preview || asin;
    const family=familyKey(p);
    const opened=!c && state.expanded.has(family);
    const origin=c && flat ? c.parent_asins?.length>1 ? '多段父体归属' : parent ? '父 '+parent : '待归属' : '';
    const category=categoryNames[p.category] || (p.category==='mixed'?'跨品类':'待分类');
    const meta=[asin,c?skus?.all[0]:`${rowCount(p)} 款`,c?origin:parent?category:'待归属',
      c?.profile_revision && c.variant_role!=='NORMAL' ? variantRoles[c.variant_role] : ''].filter(Boolean).join(' · ');
    const tr=document.createElement('tr');
    tr.className=(c?(flat?'mx-flat':'mx-child'):'mx-parent')+(opened?' mx-open':'')+(hit?' mx-hit':'');
    tr.dataset.asin=asin;
    const count=value=>fmtQuantity(num(value));
    const cells={
      sales:fmtMoney(num(ad.total_sales)),volumeAlt:count(ad.order_items)+' / '+count(ad.volume),
      spend:`<button class="mx-spend" type="button" title="查看分渠道花费">${fmtMoney(num(ad.spend))}</button>`,
      adSales:fmtMoney(num(ad.ad_sales)),clicks:count(ad.ad_clicks)+`<small>${fmtFixed(num(ad.ctr_pct),2,'%')}</small>`,
      cpc:matrixCpc(ad),vol:count(ad.ad_orders)+' / '+count(ad.ad_units),cvr:fmtFixed(num(ad.cvr_pct),2,'%'),
      '':ratioDisplay(ad,'acos'),tacos:ratioDisplay(ad,'tacos'),roas:ratioDisplay(ad,'roas'),
      dos:count(item.fba_available)+' / '+count(item.dos_days)
    };
    tr.innerHTML=`<td class="sticky-col"><div class="mx-product">
      ${c?'':`<button type="button" class="matrix-disclosure" id="matrix-toggle-${esc(family)}" aria-expanded="${opened}" aria-label="${opened?'收起':'展开'} ${esc(asin)}"><svg width="14" height="14" aria-hidden="true" viewBox="0 0 20 20"><path d="m7 4 6 6-6 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg></button>`}
      <div data-${c?'child':'parent'}-identity>
        <button type="button" class="mx-title" title="${esc(title)}">${esc(title)}</button>
        <small class="mx-meta" title="${esc(meta)}">${esc(meta)}</small></div></div></td>
      ${pcColumns.map(([key])=>`<td ${key?`data-col="${key}"`:''}>${cells[key]}</td>`).join('')}
      <td class="matrix-actions-cell"><div class="matrix-row-actions" role="group"></div></td>`;
    const identity=tr.querySelector(c?'[data-child-identity]':'[data-parent-identity]');
    addThumbnail(identity,item.thumbnail_url,asin);
    if(c && skus?.all.length===1 && !skus.hits)identity.classList.add('mx-single-sku');
    tr.querySelector('.mx-spend').onclick=()=>breakdown(ad,asin);
    if(c){
      tr.querySelector('.mx-title').onclick=()=>openDetail(flat?'':family,asin);
      rowLinks(tr,parent,asin,c);
    }else{
      const toggle=()=>{
        if(opened)state.expanded.delete(family);else state.expanded.add(family);
        renderPgMatrix();
        $('matrix-toggle-'+family)?.focus({preventScroll:true});
      };
      tr.onclick=e=>{if(!e.target.closest('button,details,.matrix-row-actions'))toggle();};
      tr.querySelector('.mx-title').onclick=toggle;
      tr.querySelector('.matrix-disclosure').onclick=toggle;
      // An orphan has no parent advertising identity, even while collapsed.
      rowLinks(tr,parent,parent?undefined:asin,parent?p:null);
    }
    return tr;
  }
  // A historical view keeps its own rolling window, including during a
  // Pacific midnight rollover. The viewer's local day is irrelevant.
  function productWindowNote(place,first,last){
    const today=store?.operating_window?.end_date;
    if(!directed||!focusScope||!validDay(today)||!validDay(first)||!validDay(last)||first>last)return null;
    const inside=day=>first<=day&&day<=last;
    const recent=[offsetDate(today,-2),offsetDate(today,-1)].filter(inside);
    const parts=[];
    if(inside(today))parts.push(today+' 盘中暂定');
    if(recent.length)parts.push(recent.join('、')+' 仍可回补');
    if(!parts.length)return null;
    const note=document.createElement('span');
    note.dataset.provisional=place;
    note.textContent=(historyPinned?'本版美西日 · ':'美西 · ')+parts.join(' · ');
    return note;
  }
  function renderPgMatrix() {
    if(matrixPending || !matrixMatches())return;
    const body=$('parentMatrixBody'),flat=matrixView==='child';
    const rows=document.createDocumentFragment();
    text('mxCount',`${fmtQuantity(matrix.total)} 个${flat?'子体':'商品分组'}`);
    const provisional=productWindowNote('matrix',state.dateStart,state.dateEnd);
    if(provisional)$('mxCount').append(provisional);
    text('adsWindowBadge',matrixPeriod());
    for(const p of matrix.parents){
      if(!flat)rows.append(matrixRow(p));
      if(!flat && !state.expanded.has(familyKey(p)))continue;
      if(!p.children.length){
        const tr=document.createElement('tr');
        const cell=tr.insertCell();
        cell.colSpan=pcColumns.length+2;
        cell.className='mx-inline-status';
        if(p.readFailed){
          cell.append('子体明细读取失败。',pcButton('重试',()=>{p.readFailed=false;renderPgMatrix();},'mx-secondary'));
        }else if(matrix.summary_only){
          cell.textContent='正在读取本组子体…';readFamily(p);
        }else cell.textContent='当前范围暂无子体明细';
        rows.append(tr);
      }else{
        for(const c of p.children)rows.append(matrixRow(p,c));
      }
    }
    body.replaceChildren(rows);
    if(!matrix.parents.length)emptyTable('parentMatrixBody',pcColumns.length+2,'没有符合条件的商品，请调整筛选。');
    applyColVisibility();
    matrixRowsPage=matrix;
  }

  let matrixQuery = '', matrixTimer, matrixSearch = '';
  // Use the query attached to the displayed page, never a pending input value.
  function matrixSkus(values) {
    return window.PilotV6Products?.skuInfo?.(values, matrixSearch);
  }
  function matrixArgs() {
    return {...storeParams(), ...selectedDates(), release_id:store.release_id, category:state.globalCategory||'ALL',
      search:state.search.trim(), stage:state.stage, alert_filter:state.alertFilter, sort_by:state.sortBy,
      view:matrixView,...matrixFilters};
  }
  function filterMatrix(delay=0) {
    if (!pgMode) return renderParentMatrix();
    renderMatrixFilters();
    clearTimeout(matrixTimer);
    ongoing.get('matrix')?.controller.abort();
    cancelFamilyReads();
    if (state.activeTab==='adsdata' && !$('vp-directory')) matrixBusy('更新筛选中…');
    matrixTimer=setTimeout(()=>{ if(state.activeTab==='adsdata' && !$('vp-directory')) loadMatrix(true,1); },delay);
  }
  function loadMatrix(force = false, page) {
    if (!hasCoverage()) return;
    const range = state.dateStart + state.dateEnd;
    const isMatrix = () => state.activeTab === 'adsdata' && state.adsSubTab === 'matrix';
    if (pgMode) {
      clearTimeout(matrixTimer);
      renderMatrixFilters();
    }
    const args=pgMode?matrixArgs():{};
    const query=JSON.stringify(args);
    if(pgMode && !page) page=query===matrixQuery ? matrix?.page||1 : 1;
    if (matrixWindow === range && !force && (!pgMode || (!matrixPending && matrixQuery===query && matrix?.page===page))) {
      if(pgMode) {
        ongoing.get('matrix')?.controller.abort();
        matrixBusy('');
        if(matrixRowsPage!==matrix || matrix.parents.some(p=>state.expanded.has(familyKey(p))&&!p.children.length))renderPgMatrix();
      }else if (isMatrix()) renderParentMatrix();
      return;
    }
    const params = pgMode ? {...args,page,page_size:25} : {...storeParams(), ...selectedDates()};
    if(pgMode){
      if(matrixView==='parent'&&args.stage==='ALL'&&args.alert_filter==='ALL'){
        params.summary_only=true;
        // A changed date, filter or page auto-expands the first family. Ask
        // for it in the same snapshot. The server still caps inline children
        // at 50 and the normal expansion request handles larger families.
        if(fastDocument && (query!==matrixQuery || matrix?.page!==page ||
            state.expanded.has(matrix?.parents?.[0]?.group_key)))params.first_family=true;
      }
      cancelFamilyReads();
      matrixBusy('正在更新商品与指标…');
    }else if (isMatrix()) emptyTable('parentMatrixBody', 15, '正在读取父子体数据');
    return readView('matrix', params, signal => request(`${api}/ads/parent-matrix`, params, {signal}), data => {
      if(pgMode){
        if(query!==JSON.stringify(matrixArgs()))return;
        if(data.status!=='ready')throw Error('所选日期没有可核对的商品数据');
        verifyMatrixPage(data,page);
        if(params.first_family && data.summary_only){
          const first=data.parents?.[0];
          const children=first?.children;
          if(children?.length && (children.length!==rowCount(first)||
              new Set(children.map(c=>c.child_asin)).size!==children.length||
              children.some(c=>!/^[A-Z0-9]{10}$/.test(c.child_asin))))
            throw Error('首组子体与商品汇总不符，请重新读取');
        }
      }
      const changed=matrixQuery!==query || matrix?.page!==page;
      matrixQuery=query;
      matrixSearch=pgMode ? args.search : '';
      matrix = data;
      document.documentElement.toggleAttribute('data-settlement-off', !data.settlement_available);
      matrixWindow = range;
      if (pgMode) {
        if(changed)state.expanded=new Set(matrixView==='parent'&&data.parents[0]?[familyKey(data.parents[0])]:[]);
        matrixBusy('');
        pageBar('parentMatrixBody',data,n=>loadMatrix(true,n));
        $('parentMatrixBodyPager').hidden=false;
        renderPgMatrix();
        return;
      }
      if (!state.expanded.size || state.expanded.has('P01')) state.expanded = new Set(matrix.parents?.[0] ? [matrix.parents[0].parent_asin || matrix.parents[0].group_key] : []);
      const select = $('dailyParentFilter');
      select.replaceChildren(new Option(parentLabel, 'ALL'), ...parents(true).map(parent =>
        new Option(`${categoryNames[parent.category] ?? '父体'} (${parent.parentAsin})`, parent.parentAsin)));
      select.value = state.dailyParent;
      populateProducts('termProduct');
      populateProducts('campaignProduct');
      if (isMatrix()) {
        renderParentMatrix();
        if (matrix.status !== 'ready') emptyTable('parentMatrixBody', 15, '暂无数据');
      }
    }, () => {
      if(pgMode)matrixBusy('商品数据加载失败。',()=>loadMatrix(true,page));
      else if (isMatrix()) emptyTable('parentMatrixBody', 15, '父子体数据暂不可用');
    });
  }

  function openProducts(asin='',tab='terms',core=false,scope={}) {
    if (pgMode) {
      if(focusScope&&asin&&(!inScope(asin,scope.level)||scope.boundParent&&!validFamily(scope.boundParent,asin))){
        switchTab('adsdata','matrix');
        return showToast('仅开放试点商品，请从商品矩阵选择。');
      }
      // The primary navigation and old directory links always resolve to the
      // matrix. Advertising, terms and monitoring require a product scope.
      if (!/^[a-z0-9]{10}$/i.test(asin)) return switchTab('adsdata','matrix');
      if (core && scope.level==='child') return openDetail(scope.boundParent || '',asin,{edit:true});
      if (!window.PilotV6Products?.open) return showToast('商品详情暂未就绪');
      if (!hasCoverage()) {
        if (['overview','daily','adsdata'].includes(state.activeTab)) loadActive();
        return showToast('当前版本未覆盖所选日期，请调整统计区间或切换版本');
      }
      return window.PilotV6Products.open({...releaseContext(), asin, tab, core, ...scope});
    }
    const dest = new URL('/workbench/products',location.origin);
    dest.search = new URLSearchParams({...selectedDates(),category:state.globalCategory||'ALL',preset:state.datePreset,...(core?{core:'1'}:{})});
    if(asin) dest.hash='product/'+encodeURIComponent(asin)+'/'+tab;
    location.assign(dest);
  }

  function firstCoreWord(item) {
    if(!pgMode || !canOperate() || !item?.child_asin || item.profile_editable===false)return false;
    if(Object.hasOwn(item,'rank_keyword_count'))return item.rank_keyword_count===0;
    return Array.isArray(item.rank_keywords)?item.rank_keywords.length===0:item.keywords_configured===false;
  }

  // The matrix only needs a count. Keep its current filters, focus and scroll
  // position when an edit was verified against the child detail.
  function syncCoreCount(data) {
    const profile=data.profile;
    if(!matrixMatches() || !Array.isArray(profile?.rank_keywords))return;
    const n=profile.rank_keywords.length;
    for(const parent of matrix.parents) for(const child of parent.children) {
      if(child.child_asin!==profile.child_asin || child.profile_revision>profile.profile_revision)continue;
      child.rank_keyword_count=n;
      child.profile_editable=data.profile_editable;
      for(const button of document.querySelectorAll('[data-mx-core="'+child.child_asin+'"]'))
        button.textContent=firstCoreWord(child)?'添加核心词':'核心词';
    }
  }

  function productReviewButton(parent,child,check) {
    if(!directed||!focusScope||role!=='admin'||!window.PilotManualReview||
       !inScope(child||parent,child?'child':'parent'))return null;
    const button=document.createElement('button');
    button.type='button';
    button.className='mx-review-item';
    button.textContent=child?'复核此款':'复核此商品';
    button.title=child?'单独复核当前子体':'复核此父体下的全部子体';
    button.setAttribute('aria-haspopup','dialog');
    button.onclick=event=>{
      event.stopPropagation();
      if(!check())return showToast('商品范围已更新，请重新选择。');
      if(!window.PilotManualReview.open({...selectedDates(),release_id:store.release_id,
        parent_asin:child?null:parent,child_asin:child||null}))
        showToast('请查看最新商品版本后再复核。');
    };
    return button;
  }

  function rowLinks(tr, parent, child, item=null) {
    const source=matrix;
    if(pgMode&&item){
      const review=productReviewButton(parent,child,()=>!matrixPending&&source===matrix&&matrixMatches());
      if(review)tr.querySelector('.mx-meta')?.append(review);
    }
    if (pgMode && child && tr.querySelector('[data-child-identity]')) addAssignmentLink(tr, parent, child);
    else if (pgMode && matrix?.parents) {
      // A collapsed family must still show the SKU that matched its search.
      // The disclosure id distinguishes an orphan from a parent with the same ASIN.
      const id = tr.querySelector('.matrix-disclosure')?.id;
      const family = matrix.parents.find(p => id === 'matrix-toggle-' + (p.parent_asin || p.group_key));
      const info = family && matrixSkus(family.seller_skus?.length ? family.seller_skus : family.children.flatMap(c => c.seller_skus || []));
      if (info?.all.length) tr.querySelector('[data-parent-identity]')?.append(
        window.PilotV6Products.skuHistory(info, !family.parent_asin, matrix.sales_start_date, matrix.sales_end_date));
    }
    const actions = tr.querySelector('.matrix-row-actions') ?? tr.lastElementChild;
    actions.setAttribute('aria-label', `${child ?? parent} 的操作`);
    const destinations = pgMode ? [['terms','搜索词'],['core','核心词'],['campaigns','相关广告']] :
      [['terms','搜索词'],['campaigns','广告']];
    for (const [view, label] of destinations) {
      const link = document.createElement('button');
      link.type = 'button';
      const childCore=pgMode && view==='core' && child && item?.child_asin===child;
      if(childCore)link.setAttribute('data-mx-core',child);
      link.textContent = childCore && firstCoreWord(item)?'添加核心词':label;
      link.onclick = event => {
        event.stopPropagation();
        const scope = {level:child?'child':'parent',matrixSearch};
        if(pgMode && item){
          if(matrixPending || matrix!==source || !matrixMatches())
            return showToast('商品范围已更改，请等待矩阵更新。');
          scope.matrixItem=item;
          scope.matrixPin={start:matrix.sales_start_date,end:matrix.sales_end_date,
            release:matrix.release_id,store:matrix.store_id,stage:matrix.release_stage,category:state.globalCategory||'ALL'};
        }
        if (pgMode && child && matrixView==='parent') {
          if (parent) scope.boundParent=parent;
          else scope.unassigned=true;
        } else if (pgMode && child && matrixFilters.unassigned) {
          // Preserve the explicit membership filter when a new date or
          // release discards the matrix row and reloads this child.
          scope.unassigned=true;
        }
        if(childCore && firstCoreWord(item)){
          const owner=scope.unassigned?'unassigned:'+child:scope.boundParent||'';
          return openDetail(owner,child,{edit:true,addFirst:true});
        }
        openProducts(child || parent,view,false,scope);
      };
      actions.append(link);
    }
  }

  function populateProducts(id, wanted) {
    const select = $(id);
    const families = parents(true).filter(p => state.globalCategory === 'ALL' || p.category === state.globalCategory);
    const termView = id === 'termProduct';
    const initial = new URLSearchParams(location.search);
    const preselected = initial.get('child_asin') ? 'c:' + initial.get('child_asin') : initial.get('parent_asin') ? 'p:' + initial.get('parent_asin') : '';
    const previous = wanted ?? (select.value || preselected);
    select.replaceChildren(new Option('全部试点商品', 'pilot'));
    for (const p of families) {
      const group = document.createElement('optgroup');
      group.label = `${p.parentAsin} · ${categoryNames[p.category] ?? '待分类'}`;
      group.append(new Option(`${p.parentAsin} · 全部变体`, `p:${p.parentAsin}`));
      for (const c of p.children) group.append(new Option(`${c.asin} · ${c.variant}`, `c:${c.asin}`));
      select.append(group);
    }
    if (termView) {
      select.add(new Option('跨父共享 / 待归属', 'shared'));
      select.add(new Option('已识别的试点外商品', 'outside'));
    }
    const valid = [...select.options].some(o => o.value === previous);
    select.value = valid ? previous : termView && families.length ? `p:${families[0].parentAsin}` : 'pilot';
  }

  function productParams(id) {
    const value = $(id).value;
    if (value.startsWith('c:')) return {child_asin:value.slice(2)};
    if (value.startsWith('p:')) return {parent_asin:value.slice(2)};
    return {scope_view:value || 'pilot'};
  }

  const categorySelection = new Set();
  function paintCategoryEditor() {
    const query = $('categoryParentSearch').value.trim().toUpperCase();
    const visible = parents(true).filter(p => p.parentAsin && p.parentAsin.includes(query));
    $('categoryParents').replaceChildren(...visible.map(p => {
      const label = document.createElement('label');
      label.className = 'flex items-center gap-2 py-2 text-xs text-slate-700';
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.checked = categorySelection.has(p.parentAsin);
      input.onchange = () => {
        if (input.checked) categorySelection.add(p.parentAsin);
        else categorySelection.delete(p.parentAsin);
        paintCategoryEditor();
      };
      label.append(input, `${p.parentAsin} · ${categoryNames[p.category] ?? '待分类'}`);
      return label;
    }));
    $('categorySelectAll').checked = visible.length > 0 && visible.every(p => categorySelection.has(p.parentAsin));
    $('categorySelectAll').onchange = e => {
      for (const p of visible) {
        if (e.target.checked) categorySelection.add(p.parentAsin);
        else categorySelection.delete(p.parentAsin);
      }
      paintCategoryEditor();
    };
    $('categoryApply').disabled = !categorySelection.size || !canOperate();
    text('categoryFeedback', (pgMode?'在矩阵当前页中选择 · ':'')+(visible.length ? `已选择 ${categorySelection.size} 个父体` : '没有匹配的父 ASIN'));
  }

  async function applyCategories() {
    if(focusScope)return;
    if (!canOperate() || !categorySelection.size) return;
    const button = $('categoryApply');
    button.disabled = true;
    const ids = [...categorySelection];
    const category = $('categoryChoice').value || null;
    try {
      await request(`${api}/ads/parent-categories`, {...storeParams(),...(pgMode?{release_id:store.release_id}:{})},
        {method:'PATCH', body:{parent_asins:ids,category}});
      matrixWindow = null;
      await loadMatrix(true);
      if(pgMode){
        const receipt=await request(`${api}/stores`,{...storeParams(),release_id:store.release_id});
        store.categories=receipt.data.stores[0].categories;
        setCategoryScope(store.categories);
      } else if (matrix?.status === 'ready') setCategoryScope([...new Set(parents(true).map(p=>p.category))]);
      overviewKey = null;
      $('categoryDialog').close();
      showToast(`已更新 ${ids.length} 个父体的分类`);
      if (state.activeTab !== 'adsdata' || state.adsSubTab !== 'matrix') await loadActive();
    } catch (error) {
      text('categoryFeedback', error.message);
    } finally { button.disabled = false; }
  }

  function setupProductFilters() {
    $('categoryChoice').replaceChildren(...Object.entries(categoryNames).map(([v,n]) => new Option(n,v)),
      new Option('恢复店铺默认分类', ''));
    $('editCategories').onclick = () => {
      if (!canOperate()) return showToast('当前账号只读，调整分类需要运营或管理员权限');
      categorySelection.clear();
      $('categoryParentSearch').value = '';
      paintCategoryEditor();
      $('categoryDialog').showModal();
    };
    $('categoryParentSearch').oninput = paintCategoryEditor;
    $('categoryApply').onclick = applyCategories;
    $('termProduct').onchange = () => loadTerms(1);
    $('termPending').onchange = () => loadTerms(1);
    for (const id of ['campaignProduct','campaignView','campaignState','campaignPortfolio','campaignTargeting']) {
      $(id).onchange = () => {
        if (id === 'campaignView') {
          const brand = $(id).value === 'brand';
          state.campType = brand ? 'SB' : 'ALL';
          $('campaignPortfolio').value = '';
          $('campaignTargeting').value = '';
          $('campTypeFilter').value = state.campType;
          if (brand) {
            $('campaignProduct').value = 'pilot';
            $('campaignSku').value = '';
            $('campaignPortfolio').value = '';
            $('campaignTargeting').value = '';
          }
        }
        loadCampaigns(1);
      };
    }
    let delayed;
    for (const id of ['campaignSearch','campaignSku']) $(id).oninput = () => {
      clearTimeout(delayed);
      delayed = setTimeout(() => loadCampaigns(1), 220);
    };
  }

  function dailyParams() {
    return {...scopeParams(), parent_asin: state.dailyParent};
  }

  // Daily controls can reload the ledger directly without changing tabs.
  // Preserve product, drawer and review URLs owned by other entry points.
  function dailyAddress(query) {
    if (!directed || !focusScope || !inScopeDailyParent(state.dailyParent)) return;
    for (const key of ['start_date','end_date','preset','parent_asin','category']) query.delete(key);
    if (state.datePreset === 'custom' || historyPinned) {
      query.set('start_date',state.dateStart);
      query.set('end_date',state.dateEnd);
    } else query.set('preset',state.datePreset);
    if (state.dailyParent !== 'ALL') query.set('parent_asin',state.dailyParent);
    if (state.globalCategory && state.globalCategory !== 'ALL') query.set('category',state.globalCategory);
  }
  function inScopeDailyParent(asin) {
    return asin==='ALL' || inScope(asin,'parent');
  }
  function syncDailyAddress() {
    if (!directed || !focusScope || state.activeTab!=='daily' || typeof history==='undefined' ||
        typeof location==='undefined' || !location.href) return;
    const address=new URL(location.href),q=address.searchParams;
    const fields=['view','start_date','end_date','preset','category','parent_asin','release_id'];
    if (address.pathname!=='/workbench' || address.hash || q.get('view')!=='daily' ||
        [...q.keys()].some(k=>!fields.includes(k)||q.getAll(k).length!==1) ||
        q.get('release_id')!==(historyPinned?String(store.release_id):null)) return;
    dailyAddress(q);
    if(address.href!==location.href)history.replaceState(history.state,'',address);
  }

  function dailyMatches(ledger) {
    if (!ledger?.items?.length || ledger.status!=='ready' || state.activeTab!=='daily') return false;
    const params={...dailyParams(),...selectedDates(),granularity:state.dailyGranularity};
    return ledger.stage===store.stage && ledger.timezone==='America/Los_Angeles' && ledger.currency==='USD' &&
      ledger.paired===true && !ledger.child_asin && ledger.selected_period?.compare_base===state.dailyCompare &&
      (!directed || ledger.scope_id===focusScope.scope_id && inScopeDailyParent(params.parent_asin)) &&
      Object.entries(params).every(([key,value])=>ledger[key]===value) &&
      ledger.items[0].end_date===params.end_date && ledger.items.at(-1).start_date===params.start_date;
  }

  function detailAvailable() {
    if (state.dailyGranularity!=='day' || !dailySnapshot?.export_revision ||
        !dailyRows.some(row=>row.label===dailySnapshot.end_date)) return false;
    if (!pgMode) return true;
    const day=state.dateEnd, item=dailyLedger?.items?.[0];
    return dailyMatches(dailyLedger) && dailySnapshot===dailyLedger.selected_period &&
      dailySnapshot.start_date===day && dailySnapshot.end_date===day && item.start_date===day &&
      dailySnapshot.provisional===false && item.provisional===false && item.observed_days===1 &&
      /^[a-f0-9]{64}$/.test(dailySnapshot.export_revision);
  }

  function dailyCard(card, title, baseline) {
    const format = value => ({sales: formatSales, spend: fmtMoney, cvr: percent, natural_order_share: percent,
      cpc: value => fmtFixed(value, 2, '', '$')})[card.metric]?.(num(value)) ?? fmtQuantity(value);
    return {title, val: format(card.value), sub: `${baseline} ${format(card.baseline)}`,
      badge: badgeDelta(num(card.change_pct), ['spend', 'cpc'].includes(card.metric))};
  }

  function loadDaily() {
    if (!store || !hasCoverage()) return;
    syncDailyAddress();
    const scope = dailyParams();
    const granularity = state.dailyGranularity;
    dailySnapshot = null;
    dailyLedger = null;
    dailyRows = [];
    $('dailyDetailExport').hidden = true;
    if (pgMode) {
      text('dailyAnomalyCount', '—');
      notice('dailyAnomaliesList', '正在读取异动回执…');
    }
    text('dailyDateBadge', '正在读取所选日期…');
    $('dailyKpiGrid').replaceChildren();
    $('dailySalesBasis').replaceChildren();
    emptyTable('dailyLogBody', 13, '正在读取日报…');
    const params = {...scope, ...selectedDates(), paired: true, granularity, compare_base: state.dailyCompare,
      limit: granularity === 'day' ? state.days : granularity === 'week' ? Math.min(54,Math.ceil(state.days / 7)+1) : Math.min(13,Math.ceil(state.days / 28)+1)};
    if (pgMode) delete params.limit;
    return readView('daily', params, signal => Promise.all([
      request(`${api}/daily/period-logs`, params, {signal}),
      request(`${api}/daily/anomalies`, {...scope, report_date: params.end_date}, {signal})
    ]), ([ledger, alerts]) => {
      dailyLedger = ledger;
      dailySnapshot = ledger.selected_period;
      paintSalesBasis('dailySalesBasis', metricBasis(ledger, true));
      const filter = $('dailyParentFilter');
      filter.replaceChildren(new Option(parentLabel,'ALL'), ...(ledger.parents ?? []).map(p => new Option(`${categoryNames[p.category] ?? '父体'} (${p.parent_asin})`, p.parent_asin)));
      if (pgMode && state.dailyParent !== 'ALL' && ![...filter.options].some(o => o.value === state.dailyParent)) {
        filter.add(new Option(`${state.dailyParent} · 当前范围未匹配`, state.dailyParent));
      }
      filter.value = state.dailyParent;
      const isDay = granularity === 'day';
      const baseline = params.compare_base === 'avg7' ? (isDay ? '较前7日均' : '较前7日均折算') :
        isDay ? '较前日' : `较前 ${dailySnapshot?.baseline_days ?? '—'} 天`;
      const dateLabel = dailySnapshot && (dailySnapshot.start_date === dailySnapshot.end_date
        ? dailySnapshot.end_date : `${dailySnapshot.start_date} 至 ${dailySnapshot.end_date}`);
      document.querySelector('#dailyCompareSwitch [data-base="t2"]').textContent = isDay ? '对比前日' : '对比前一等长区间';
      const titles = {sales: '总销售额', orders: '总订单', units: '总件数', spend: '广告花费',
        natural_order_share: '自然订单占比', cpc: '平均点击成本 (CPC)', cvr: '广告转化率 (CVR)'};
      renderDailyCards((dailySnapshot?.metrics ?? []).map(card => dailyCard(card, titles[card.metric] ?? card.metric, baseline)));
      text('dailyDateBadge', dateLabel ? `统计区间 ${dateLabel} 美西` : '暂无数据');
      text('dailyAnomalyTitle', `${params.end_date} 重点异动巡检`);
      text('dailyAnomalyCount', pgMode && alerts.status !== 'ready' ? '待核实' : `检测到 ${alerts.items?.length ?? 0} 条异动`);
      renderActions('dailyAnomaliesList', alerts, true);
      text('dailyTableTitle', {day: '按日经营明细流水', week: '按周经营汇总趋势', month: '按月经营汇总趋势'}[granularity]);
      text('dailyPeriodColHead', {day: '日期 (美西)', week: '统计周期 (周)', month: '统计月份'}[granularity]);
      const cvrHeading=pgMode&&$('dailyPeriodColHead')?.parentElement?.cells?.[9];
      if(cvrHeading){
        cvrHeading.textContent='广告 CVR';
        cvrHeading.title='广告订单量 ÷ 广告点击量。导出文件中对应 CVR% 列。';
      }
      dailyRows = (ledger.items ?? []).map((row, index) => ({
        label: esc(row.start_date === row.end_date ? row.start_date : `${row.start_date} - ${row.end_date}`),
        subLabel: row.provisional ? (pgMode ? '盘中暂定' : '归因暂定') : '', isLatest: index === 0 && row.observed_days > 0,
        sales: num(row.sales), totalOrders: num(row.orders), units: num(row.units),
        orgShare: num(row.natural_order_share), spend: num(row.spend), clicks: num(row.ad_clicks), cpc: num(row.cpc),
        adOrders: num(row.ad_orders), adUnits: num(row.ad_units), cvr: num(row.cvr), acos: num(row.acos), roas: num(row.roas), tacos: num(row.tacos),
        profit: ledger.profit_basis?.display_enabled ? num(row.settlement_profit) : null
      }));
      renderDailyRows(dailyRows);
      const detail=$('dailyDetailExport');
      detail.hidden = !detailAvailable();
      if(!detail.hidden && pgMode){
        detail.textContent=dailySnapshot.end_date+' 子体明细 CSV';
        detail.title='仅导出美西 '+dailySnapshot.end_date+' 的子体明细。所选区间的汇总请用“导出当前报表 CSV”。';
      }
      if (pgMode && dailyRows.length) {
        Array.from($('dailyLogBody').rows).forEach((row, index) => {
          const item = ledger.items[index];
          if (Array.isArray(item.rolling_dates) && item.rolling_dates.length) {
            const badge = document.createElement('span');
            badge.className = 'ml-1.5 px-1.5 py-0.5 rounded bg-amber-50 text-amber-700 text-[11px]';
            badge.dataset.rollingDates = item.rolling_dates.join(',');
            badge.textContent = isDay ? '可回补' : item.rolling_dates.length+' 天可回补';
            badge.title = '美西 '+item.rolling_dates.join('、')+' 已结束，仍在近三天滚动更新范围内。';
            row.cells[0].append(badge);
          }
          for (const [key, cell] of [['acos',10], ['roas',11], ['tacos',12]]) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'released-ratio';
            button.textContent = row.cells[cell].textContent;
            if (item.sources?.[key] === 'lingxing') {
              const direct = document.createElement('small');
              direct.textContent = ' · 直返';
              button.append(direct);
            }
            button.title = `${sourceName(item.sources?.[key])} · 查看${key.toUpperCase()}口径`;
            button.setAttribute('aria-label', `${periodText(item)} ${key.toUpperCase()} ${button.textContent}，查看口径`);
            button.setAttribute('aria-haspopup','dialog');
            button.onclick = () => openReleasedBasis(key, releasedBasis(ledger, true, item));
            row.cells[cell].replaceChildren(button);
          }
        });
      }
      if (!dailyRows.length) emptyTable('dailyLogBody', 13, pgMode ? unavailable(ledger.status) : '该区间暂无已发布的日报记录');
    }, () => {
      dailySnapshot = null;
      dailyLedger = null;
      text('dailyDateBadge', '—');
      $('dailyDetailExport').hidden = true;
      $('dailySalesBasis').replaceChildren();
      dailyRows = [];
      renderDailyCards([]);
      emptyTable('dailyLogBody', 13, '日报暂不可用');
      notice('dailyAnomaliesList', '异动数据暂不可用');
    });
  }

  async function copyBrief() {
    if (!hasCoverage()) return showToast('所选日期暂无数据');
    try {
      if (pgMode) {
        if (!dailyLedger?.items?.length || !dailySnapshot || dailyLedger.release_id !== store.release_id)
          return showToast('当前范围暂无可复制的日报');
        const basis = releasedBasis(dailyLedger, true);
        const lines = [`${store.store_id} · ${basis.scope} · ${periodText(basis.period)} 美西`,
          `领星产品表现 · ${releaseLabel(dailyLedger)}${basis.intraday ? ' · 盘中暂定' : ''}`];
        for (const {key,label} of LX_METRICS.filter(m => !['reserve','profit'].includes(m.key)))
          lines.push(`${label}　${fmtMetricVal(key, basis.values[key])}`);
        if (basis.warning) lines.push(basis.warning);
        await navigator.clipboard.writeText(lines.join('\n'));
        return showToast('已复制当前日报摘要');
      }
      const data = await request(`${api}/daily/morning-brief`, {...dailyParams(), paired:true, report_date: state.dateEnd});
      if (!data.brief_text) return showToast('当前父体或日期范围暂无可复制简报');
      await navigator.clipboard.writeText(data.brief_text);
      showToast('已复制真实运营早会简报');
    } catch (error) { showToast(error.message); }
  }

  const termLabels = {
    WASTE: ['高点击无单 · 待复核', 'bg-rose-50 text-rose-700 border border-rose-200'],
    PROTECTED: ['核心大词 · 控价观察', 'bg-indigo-50 text-indigo-700 border border-indigo-200 font-semibold'],
    ACCIDENTAL: ['偶然出单', 'bg-amber-50 text-amber-800 border border-amber-200'],
    SCALE: ['高转化扩词', 'bg-emerald-50 text-emerald-700 border border-emerald-200'],
    NORMAL: ['正常观察中', 'bg-slate-100 text-slate-600']
  };

  function termParams() {
    return {...storeParams(), ...selectedDates(), ...productParams('termProduct'), category: state.globalCategory, match_type: state.stMatch,
      rule_cat: state.stCat, search: state.stSearch.trim(), pending_only: $('termPending').checked};
  }

  function termRow(item) {
    const cat = item.rule_category in termLabels ? item.rule_category : 'NORMAL';
    const [label, cls] = termLabels[cat];
    const rate = quotient(num(item.ad_orders), num(item.clicks));
    const related = (item.related_parents ?? []).map(esc).join(' / ');
    const labels = {CHILD_EXACT:esc(item.target_asin), PARENT_SHARED:esc(item.parent_asin) + ` · 同父共享（${item.related_children?.length ?? 0} 个变体）`,
      CROSS_PARENT_SHARED:'跨父共享', UNATTRIBUTED:'待归属'};
    const owner = labels[item.attribution_scope] ?? (item.target_asin ? esc(item.target_asin) : '待归属');
    const lineage = item.parent_asin && item.attribution_scope === 'CHILD_EXACT' ? '父 ' + esc(item.parent_asin) : related;
    const legacy = item.previous_mark ? ' · 有历史组级标记，待按商品复核' : '';
    const context = (lineage ? lineage + ' · ' : '') + '活动 ' + esc(item.campaign_id) + ' / 组 ' + esc(item.ad_group_id) + legacy;
    return {
      id:item.term_id, term:esc(item.keyword), parent:owner + '<small class="block text-slate-500">' + context + '</small>', match:esc(item.match_type),
      clicks: num(item.clicks), spend: num(item.spend), orders: num(item.ad_orders), units: num(item.ad_units),
      cvr: rate == null ? null : rate * 100, acos: num(item.acos_percentage), xiyouEnriched: item.xiyou_enriched,
      abaRank: num(item.aba_rank), searchVol: num(item.weekly_search_volume), orgRank: '—', spRank: '—',
      status: item.ops_status === 'UNMARKED' ? 'PENDING' : item.ops_status,
      meta: {cat, label: item.reason === 'negative_root' ? '无关词 · 待复核' : label + (item.b2b_bulk_flag ? ' · B2B批采' : ''), cls}
    };
  }

  function pageBar(bodyId, data, go) {
    const id = `${bodyId}Pager`;
    const page = data.page ?? 1;
    const total = data.total ?? 0;
    const pages = Math.max(1, Math.ceil(total / (data.page_size || 25)));
    let element = $(id);
    if (!element) {
      element = document.createElement('div');
      element.id = id;
      element.className = 'px-4 py-2.5 border-t border-slate-200 flex items-center justify-between text-xs text-slate-500';
      $(bodyId).closest('table').parentElement.after(element);
    }
    element.innerHTML = `<span>共 ${fmtQuantity(total)} 条 · 第 ${page} / ${pages} 页</span><div class="flex gap-2">
      <button data-page="prev" class="px-2.5 py-1 rounded border border-slate-300 disabled:opacity-40">上一页</button>
      <button data-page="next" class="px-2.5 py-1 rounded border border-slate-300 disabled:opacity-40">下一页</button></div>`;
    const prev = element.querySelector('[data-page="prev"]');
    const next = element.querySelector('[data-page="next"]');
    prev.disabled = page <= 1;
    next.disabled = page >= pages;
    prev.onclick = () => go(page - 1);
    next.onclick = () => go(page + 1);
  }

  async function loadTerms(page) {
    if(focusScope)return openReview('term-insights');
    if (!store || !hasCoverage()) return;
    if (matrixWindow !== state.dateStart + state.dateEnd) await loadMatrix();
    if (!hasCoverage() || state.adsSubTab !== 'searchterms') return;
    populateProducts('termProduct');
    const params = termParams();
    const signature = JSON.stringify(params);
    termPage = page ?? (termSignature === signature ? termPage : 1);
    termSignature = signature;
    const query = {...params, page: termPage};
    if (params.start_date > params.end_date) {
      termItems = [];
      renderSearchTerms([]);
      emptyTable('stTableBody', 11, '搜索词报表按已结束的美西业务日发布');
      pageBar('stTableBody', {}, loadTerms);
      return;
    }
    return readView('terms', query, signal => request(termsPath, query, {signal}), data => {
      termItems = data.items ?? [];
      const scopeNote = $('termScopeNote');
      scopeNote.replaceChildren();
      if (data.shared_group_count && params.child_asin) {
        const parent = parents(true).find(p => p.children.some(c => c.asin === params.child_asin));
        const link = document.createElement('button');
        link.className = 'py-2 hover:underline';
        link.textContent = `该变体参与了 ${data.shared_group_count} 个同父共享广告组，查看父体搜索词 →`;
        link.onclick = () => { if (parent) { populateProducts('termProduct', 'p:' + parent.parentAsin); loadTerms(1); } };
        scopeNote.append(link);
      }
      $('stCheckAll').checked = false;
      renderSearchTerms(termItems.map(termRow));
      if (!termItems.length) emptyTable('stTableBody', 11, '该区间或筛选条件暂无搜索词');
      pageBar('stTableBody', data, loadTerms);
    }, () => {
      termItems = [];
      emptyTable('stTableBody', 11, '搜索词暂不可用');
    });
  }

  const selectedTerms = () => [...document.querySelectorAll('.st-chk:checked')].map(input => input.value);

  async function enrichTerms(ids) {
    if(focusScope)return;
    if (!hasCoverage()) return;
    if (role === 'viewer') return showToast('查词刷新需要运营权限');
    const selected = ids ?? selectedTerms();
    const items = termItems.filter(item => selected.length ? selected.includes(item.term_id) : !item.xiyou_enriched);
    if (!items.length) return showToast('当前页没有待补全的搜索词');
    if (items.length > 20) return showToast('一次最多查 20 个词，请先勾选');
    const signature = termSignature;
    const page = termPage;
    try {
      const body = {...storeParams(), ...selectedDates(), items: items.map(({term_id, keyword, target_asin}) => ({term_id, keyword, target_asin}))};
      const result = await request(`${termsPath}/enrich-xiyou`, {}, {method: 'POST', body});
      if (signature === termSignature && page === termPage) {
        const matches = new Map(result.items.map(item => [item.term_id, item]));
        termItems = termItems.map(item => matches.get(item.term_id) ?? item);
        renderSearchTerms(termItems.map(termRow));
      }
      showToast(`西柚查词完成 · 缓存 ${result.cache_hits} · 实际调用 ${result.live_calls}`);
    } catch (error) { showToast(error.message); }
  }

  async function markTerms(ops_status) {
    if(focusScope)return;
    if (role === 'viewer') return showToast('标记搜索词需要运营权限');
    const term_ids = selectedTerms();
    if (!term_ids.length) return showToast('请先勾选至少一条搜索词');
    try {
      const data = await request(`${termsPath}/mark-status`, {}, {method: 'POST', body: {...storeParams(), ...selectedDates(), term_ids, ops_status}});
      await loadTerms();
      showToast(`已更新 ${data.updated} 条搜索词标记`);
    } catch (error) { showToast(error.message); }
  }

  function exportTerms() {
    if(focusScope)return;
    if (!hasCoverage()) return showToast('所选日期暂无数据');
    const params = termParams();
    if (params.start_date > params.end_date) return showToast('请选择已结束的美西业务日');
    location.assign(url(`${termsPath}/export`, {...params, view: 'marked'}));
  }

  const adOpen = new Set();
  let openedInitialBranch = false;

  function campaignFilterOptions(id, values, label) {
    const select = $(id), previous = select.value;
    select.replaceChildren(new Option(values.length ? label : `${label} · 暂无来源数据`, ''),
      ...values.map(value => new Option(value, value)));
    if (values.includes(previous)) select.value = previous;
    select.disabled = !values.length;
  }

  function adTableRow(item, name, hint, level, expanded, kind, sharedBudget) {
    const tr = document.createElement('tr');
    tr.className = level === 0 ? 'bg-slate-50 font-semibold' : 'hover:bg-slate-50';
    const first = tr.insertCell();
    first.className = 'py-2.5 pr-3 text-slate-900';
    first.style.paddingLeft = `${16 + level * 16}px`;
    const title = document.createElement(expanded == null ? 'span' : 'button');
    if (expanded != null) {
      title.type = 'button';
      title.setAttribute('aria-expanded', String(expanded));
    }
    title.textContent = `${expanded == null ? '' : expanded ? '▾  ' : '▸  '}${name}`;
    first.append(title);
    const sub = document.createElement('small');
    sub.className = 'block text-slate-500 font-normal';
    sub.textContent = hint;
    first.append(sub);
    const settings = item.settings;
    const stateName = {ENABLED:'投放中', PAUSED:'已暂停', ARCHIVED:'已归档'};
    const budget = item.yesterday_budget ?? settings?.daily_budget;
    const cols = [kind || '—', fmtMoney(num(budget)), orderUnits(num(item.ad_orders), num(item.ad_units)),
      fmtMoney(num(item.spend)), fmtMoney(num(item.ad_sales)), percent(num(item.acos_pct)), fmtFixed(num(item.roas),2,pgMode?'':' 倍'),
      settings ? stateName[String(settings.state).toUpperCase()] ?? settings.state ?? '待同步' : kind ? '待同步' : '—'];
    cols.forEach((v,i) => {
      const td = tr.insertCell();
      td.className = 'py-2.5 px-3 ' + (i === 0 ? 'text-left' : i === 7 ? 'text-center' : 'text-right');
      td.textContent = v;
      if (i === 1 && budget != null) {
        const note = document.createElement('small');
        note.className = 'block text-slate-500 font-normal';
        const observed = item.yesterday_budget != null ? '当日观测' : '设置快照';
        note.textContent = `${observed} · ${sharedBudget ?? '活动级'}`;
        td.append(note);
      }
    });
    return [tr,title];
  }

  function paintProductAds(items) {
    const body = $('campaignTableBody');
    body.replaceChildren();
    if (!items.length) return emptyTable('campaignTableBody',9,'当前商品与筛选条件下暂无推广商品广告记录');
    if (!openedInitialBranch) {
      adOpen.add(items[0].parent_asin);
      openedInitialBranch = true;
    }
    function add(item, name, hint, level, key, kind, budget) {
      const open = key ? adOpen.has(key) : null;
      const [row,button] = adTableRow(item,name,hint,level,open,kind,budget);
      if (key) button.onclick = () => {
        if (open) adOpen.delete(key); else adOpen.add(key);
        paintProductAds(items);
      };
      body.append(row);
      return open;
    }
    for (const parent of items) {
      if (!add(parent,parent.parent_asin,`${categoryNames[parent.category] ?? '待分类'} · ${parent.children.length} 个有广告记录的子体`,0,parent.parent_asin)) continue;
      for (const child of parent.children) {
        const ck = `${parent.parent_asin}/${child.child_asin}`;
        if (!add(child,child.child_asin,(child.skus ?? []).join(' / '),1,ck)) continue;
        for (const campaign of child.campaigns) {
          const key = `${ck}/${campaign.ad_type}/${campaign.profile_id}/${campaign.campaign_id}`;
          const budget = campaign.product_count > 1 ? `${campaign.product_count} 个商品共享` : '活动级';
          const id = `活动 ${campaign.campaign_id}` + (campaign.product_count > 1 ? ` · ${campaign.product_count} 个商品共享` : '') +
            (campaign.profile_id ? '' : ' · 活动设置待核验');
          if (!add(campaign,campaign.settings?.name ?? campaign.campaign_id,id,2,key,campaign.ad_type,budget)) continue;
          for (const group of campaign.groups) add(group,`广告组 ${group.ad_group_id}`,'',3);
        }
      }
    }
  }

  async function loadCampaigns(page) {
    if(focusScope)return openReview('ad-timeline');
    if (!store || state.adsSubTab !== 'campaigns') return;
    if (hasCoverage() && matrixWindow !== state.dateStart + state.dateEnd) await loadMatrix();
    if (state.adsSubTab !== 'campaigns') return;
    populateProducts('campaignProduct');
    const brand = $('campaignView').value === 'brand';
    const types = brand ? [['SB','SB 整体活动'],['SBV','已识别视频创意']] : [['ALL','全部商品广告'],['SP','SP 商品推广'],['SD','SD 展示推广']];
    const type = $('campTypeFilter');
    type.replaceChildren(...types.map(([v,label]) => new Option(label,v)));
    state.campType = types.some(([v]) => v === state.campType) ? state.campType : types[0][0];
    type.value = state.campType;
    $('campaignProduct').disabled = brand;
    $('campaignSku').disabled = brand;
    const range = selectedDates();
    const published = store.workbench_window ?? store;
    if (state.dateStart === pilotStart && state.dateEnd === pilotToday && published.start_date > range.start_date)
      range.start_date = published.start_date;
    const available = hasCoverage() && range.start_date >= published.start_date && range.end_date <= published.end_date;
    const header = $('campaignTableBody').closest('table').tHead.rows[0].cells;
    header[0].textContent = brand ? '品牌广告活动' : '父体 / 子体 / 广告活动 / 广告组';
    header[3].textContent = '广告订单 / 件数';
    text('adsWindowBadge', `${range.start_date} - ${range.end_date}`);
    const hidePager = () => { if ($('campaignTableBodyPager')) $('campaignTableBodyPager').hidden = true; };
    if (!available || (brand && state.globalCategory !== 'ALL')) {
      ongoing.get('campaigns')?.controller.abort();
      ongoing.delete('campaigns');
      hidePager();
      text('campaignNote', `活动数据覆盖 ${published.start_date} 至 ${published.end_date} 美西`);
      return emptyTable('campaignTableBody',9,available ? '品牌广告仅有店铺级证据，选择全部品类后查看' : '所选日期暂无数据');
    }
    const params = {...storeParams(), ...range, ad_type:state.campType, state:$('campaignState').value,
      search:$('campaignSearch').value.trim(), portfolio:$('campaignPortfolio').value, targeting:$('campaignTargeting').value};
    if (!brand) {
      const {parent_asin,child_asin} = productParams('campaignProduct');
      Object.assign(params,{category:state.globalCategory,parent_asin,child_asin,product:$('campaignSku').value.trim()});
    } else Object.assign(params,{reference_date:range.end_date,metric_mode:'orders'});
    const signature = JSON.stringify([brand,params]);
    campaignPage = page ?? (campaignSignature === signature ? campaignPage : 1);
    campaignSignature = signature;
    if (brand) params.page = campaignPage;
    const path = brand ? 'campaigns' : 'product-campaigns';
    return readView('campaigns',{path,...params},signal => request(`${api}/ads/${path}`,params,{signal}),data => {
      const items = data.items ?? [];
      campaignFilterOptions('campaignPortfolio',data.portfolios ?? [],'全部组合');
      campaignFilterOptions('campaignTargeting',data.targetings ?? [],'全部投放方式');
      if (!brand) {
        hidePager();
        text('campaignNote', `推广商品归属已覆盖 ${data.evidence_days ?? 0}/${data.days ?? 0} 天。花费按推广子体汇总，日预算只在活动行显示。`);
        paintProductAds(items);
        return;
      }
      text('campaignNote', `品牌广告按全店展示。所选条件有 ${data.observed_campaign_days ?? 0} 条活动日报。缺少创意类型的记录期末有 ${data.end_date_unclassified_creative_rows ?? 0} 条，区间累计 ${data.unclassified_creative_rows ?? 0} 条。`);
      const body = $('campaignTableBody');
      body.replaceChildren();
      for (const item of items) {
        const observed = {...item};
        for (const key of ['spend','ad_sales','ad_orders','ad_units']) observed[key] ??= item.observed?.[key];
        const seen = item.covered_days?.spend ?? 0;
        const hint = `活动 ${item.campaign_id} · 已观测 ${seen}/${data.days} 天`;
        body.append(adTableRow(observed,item.settings?.name ?? item.campaign_id,hint,1,null,item.ad_type,'品牌活动级')[0]);
      }
      if (!items.length) emptyTable('campaignTableBody',9,'当前筛选条件下暂无品牌活动');
      pageBar('campaignTableBody',data,loadCampaigns);
      $('campaignTableBodyPager').hidden = false;
    },() => {
      hidePager();
      text('campaignNote','本次读取失败，可重新选择筛选条件或刷新页面');
      emptyTable('campaignTableBody',9,'广告活动暂不可用');
    });
  }

  function csv(filename, columns, rows) {
    if (!rows.length) return showToast('当前范围没有可导出的数据');
    const cell = value => {
      if (typeof value === 'number' || value == null) return String(value ?? '');
      const raw = String(value);
      const text = /^[\s]*[=+@-]/.test(raw) ? `'${raw}` : raw;
      return `"${text.replaceAll('"', '""')}"`;
    };
    const output = [columns, ...rows].map(row => row.map(cell).join(',')).join('\r\n');
    const download = document.createElement('a');
    const link = URL.createObjectURL(new Blob(['\ufeff', output], {type: 'text/csv;charset=utf-8'}));
    download.href = link;
    download.download = filename;
    download.click();
    setTimeout(() => URL.revokeObjectURL(link), 1000);
  }

  function exportMatrix() {
    if(pgMode){
      if(!hasCoverage() || matrixPending || !matrixMatches())
        return showToast('请等待当前筛选条件加载完毕');
      if(!matrix.total) return showToast('当前筛选条件下没有可导出的数据');
      return location.assign(url(`${api}/ads/parent-matrix`,{...matrixArgs(),export:'csv'}));
    }
    const rows = parents(false).filter(parent => state.stage === 'ALL' || parent.stage === state.stage)
      .filter(parent => state.alertFilter === 'ALL' || parent.alerts.includes(state.alertFilter))
      .flatMap(parent => parent.children.filter(child => [parent.parentAsin, child.asin, parent.name].some(value =>
        value.toLowerCase().includes(state.search.trim().toLowerCase()))).map(child =>
        [parent.parentAsin, child.asin, child.variant, (matrix?.inventory_snapshot_missing ? '' : matrix?.inventory_date), child.fbaAvail, child.fbaInbound,
          child.dos, child.spend, child.adSales, child.orders, child.units, child.directAcos, child.tacos, parent.parentAcos]));
    csv('FBA库存与广告父子体.csv', ['父ASIN', '子ASIN', '在售状态', '库存快照', 'FBA可售', 'FBA在途', 'DOS', '广告花费',
      '归因广告销售额', '广告订单', '广告销量', '子体直接ACOS%', '子体TACOS%', '父体ACOS%'], rows);
  }

  function exportDaily(details = false) {
    if (!hasCoverage()) return showToast('所选日期暂无数据');
    if (pgMode && !dailyMatches(dailyLedger)) return showToast('请等待当前范围的日报加载完成');
    if (details) {
      if (!detailAvailable()) return showToast('当前日报没有可导出的单日子体明细');
      return location.assign(url(`${api}/daily/export`, {...dailyParams(), report_date: dailySnapshot.end_date,
        revision: dailySnapshot.export_revision}));
    }
    const granularity=state.dailyGranularity;
    location.assign(url(`${api}/daily/period-logs`,{...dailyParams(),...selectedDates(),paired:true,
      granularity,limit:pgMode ? null : granularity==='day' ? state.days : granularity==='week' ? 54 : 13,export:'csv'}));
  }

  function profileControls(data) {
    const writable = Boolean(data?.profile_editable && canOperate());
    for (const id of ['editRole','editTargetAcos','editReturnRate']) $(id).disabled = !writable;
    const save = document.querySelector('[onclick="saveAsinOverride()"]');
    save.disabled = !writable;
    if (pgMode) save.hidden = !canOperate();
    const reason = !canOperate() ? '当前账号只读，保存变体角色需要运营或管理员权限。'
      : !data?.profile_editable ? '单品档案暂不可写。' : '';
    text('profileFeedback', reason);
    save.title = reason;
  }

  function rankReason(ranks) {
    if (!canOperate()) return '当前账号只读，刷新坑位需要运营或管理员权限。';
    if (ranks.listing_inactive) return '该变体已停售。';
    if (!ranks.items?.length) return pgMode ? '' : '该变体尚未绑定核心词。';
    if (!ranks.refresh_available) return '当前区间或西柚连接暂不支持刷新。';
    return '';
  }

  function showRanks(data) {
    const ranks = data.xiyou_top5_ranks ?? {};
    const displayRank = (observation, latest) => {
      const found=observation?.rank != null ? observation : latest;
      return found?.rank == null ? '—' : `${fmtQuantity(found.rank)}<small class="block text-slate-500">${esc(found.rank_date)}</small>`;
    };
    renderDrawerKeywordRanks({topKeywords: (ranks.items ?? []).map(item => ({
      kw: esc(item.keyword), aba: num(item.aba?.aba_rank), searchVol: num(item.aba?.weekly_search_volume), orgRank: displayRank(item.organic,item.latest?.organic),
      spRank: displayRank(item.advertising,item.latest?.advertising), delta: num(item.organic?.rank_delta_7d)
    }))}, ranks.items?.some(item=>Object.keys(item.latest ?? {}).length) ? '西柚 MCP · 显示所选日或最近已存坑位' : '等待已确认核心词和可用的西柚快照');
    if (!ranks.items?.length) emptyTable('drawerKeywordRankBody', 4, '暂无已配置核心词');
    const reason = rankReason(ranks);
    $('btnRefreshRank').disabled = Boolean(reason);
    $('btnRefreshRank').title = reason;
    if (pgMode) {
      $('btnRefreshRank').hidden = !canOperate();
      const table = $('drawerKeywordRankBody').closest?.('table');
      const words=data.profile?.rank_keywords || [];
      const manage=$('manageCoreKeywords');
      if(manage)manage.textContent=!manage.disabled && !words.length?'添加核心词':'维护此款核心词';
      if (table) table.hidden = !ranks.items?.length && !words.length;
      if (!ranks.items?.length) {
        text('drawerRankSyncMeta', words.length ? '已配置 '+words.length+' 个核心词，暂无排名快照。' : '未配置核心词。');
        if(words.length)$('drawerKeywordRankBody').innerHTML=words.map(word=>
          `<tr><td class="mx-word">${esc(word)}</td><td colspan="3" class="mx-no-rank">暂无排名快照</td></tr>`).join('');
      }
      $('btnRefreshRank').hidden=!canOperate() || !ranks.refresh_available;
    }
    text('rankFeedback', pgMode && !canOperate() ? '' : reason);
  }

  // A fresh profile revision and the exact owner/child relationship must
  // accompany every edit. The period's sales and keyword snapshots are separate.
  function mayEditWords(data,target) {
    const item=data?.profile;
    if(!pgMode || !target || !canOperate() || data?.profile_editable!==true ||
       !Number.isSafeInteger(item?.profile_revision) || item.profile_revision<0 ||
       !Array.isArray(item.rank_keywords) || !sameDetailWindow(target) || item.child_asin!==target.childAsin) return false;
    const report=assignmentPeriods(data,item,data.advertising);
    const owner=target.parentId==='unassigned:'+item.child_asin ? null : target.parentId;
    return !!report && (!target.parentId || report.periods.some(span=>!span.missing && span.parent===owner));
  }

  function editKeywords(keyword='') {
    const target=state.editingTarget, current=detail;
    if(!mayEditWords(current,target)) {
      text('rankFeedback',canOperate()?'当前商品归属或档案已变更，请重新打开。':'当前账号仅可查看核心词。');
      return;
    }
    const manage=$('manageCoreKeywords');
    const panel=document.createElement('form');
    panel.id='mxCoreEditor';
    panel.setAttribute('aria-label','维护此款核心词');
    panel.innerHTML=`<div class="mx-core-head"><b>维护此款核心词</b><span></span></div>
      <p>只跟踪该子体的排名，每款最多 5 个词。保存不会改动广告投放。</p>
      <div class="mx-core-entry"><input type="text" aria-label="添加核心词" autocomplete="off"
        placeholder="输入关键词，按 Enter 添加"><button class="mx-btn mx-secondary" type="submit">添加</button></div>
      <small role="alert"></small><ul aria-label="监控词"></ul>
      <div class="mx-core-footer"><span></span><button type="button" class="mx-btn" data-action="cancel">取消</button>
        <button type="button" class="mx-btn mx-primary" data-action="save">保存核心词</button></div>`;
    const field=panel.querySelector('input'), feedback=panel.querySelector('[role=alert]');
    const save=panel.querySelector('[data-action=save]'), cancel=panel.querySelector('[data-action=cancel]');
    const profileSave=document.querySelector('[onclick="saveAsinOverride()"]');
    const initial=current.profile.rank_keywords;
    const draft=initial.slice();
    const active=()=>target===state.editingTarget && panel.isConnected && sameDetailWindow(target);
    const changed=()=>JSON.stringify(initial)!==JSON.stringify(draft);
    let pending=false;
    function render() {
      const list=panel.querySelector('ul');
      list.replaceChildren();
      draft.forEach((word,i)=>{
        const row=document.createElement('li'), label=document.createElement('span');
        label.textContent=word;
        const remove=pcButton('移除',()=>{
          draft.splice(i,1);
          feedback.textContent='';
          render();
          field.focus();
        },'mx-delete');
        remove.setAttribute('aria-label','移除 '+word);
        row.append(label,remove);list.append(row);
      });
      panel.querySelector('.mx-core-footer span').textContent=`监控词 ${draft.length} / 5`;
      save.disabled=!changed() && !field.value.trim();
    }
    function add() {
      if(pending)return false;
      const word=field.value.trim().toLowerCase();
      const problem=!word?'请输入关键词。':/[\x00-\x1f\x7f]/.test(word)||[...word].length>160?
        '请移除控制字符，长度限制为 160 字。':draft.includes(word)?'已添加相同关键词。':
        draft.length>=5?'已满 5 个，请先移除一个。':'';
      feedback.textContent=problem;
      field.focus();
      if(problem)return false;
      draft.push(word);field.value='';render();
      return true;
    }
    function close(reason) {
      if(!active())return;
      if(target.addFirst || target.onClose)return dismissDetail(reason);
      panel.remove();manage.hidden=false;
      profileSave.disabled=!current.profile_editable || !canOperate();
      manage.focus({preventScroll:true});
    }
    panel.onsubmit=e=>{e.preventDefault();add();};
    field.oninput=()=>{feedback.textContent='';save.disabled=!changed() && !field.value.trim();};
    cancel.onclick=()=>close('cancel');
    save.onclick=async()=>{
      if(!active() || pending || save.disabled)return;
      if(field.value.trim() && !add())return;
      if(!changed())return;
      if(!mayEditWords(current,target) || current!==detail){
        feedback.textContent='档案已变动，暂不能保存。输入已保留，请核对后重试。';return;
      }
      pending=true;
      for(const control of panel.elements)control.disabled=true;
      save.textContent='保存中…';
      feedback.textContent='';
      const path=`${api}/asins/${target.childAsin}`;
      const params={...storeParams(),...target.dates};
      let submitted=false;
      try{
        const result=await request(path+'/profile',params,{
          method:'PATCH',body:{rank_keywords:draft},headers:{'If-Match':`"${current.profile.profile_revision}"`}
        });
        submitted=true;
        // Closing the editor during submission must not leave the product
        // tab stale. Only read back within the original store/date/version.
        if(!sameDetailWindow(target))return;
        const updated=await request(path+'/detail',params);
        checkDetail(updated,target);
        if(result.status!=='saved'||updated.status!=='ready'||!mayEditWords(updated,target)||
           result.profile?.profile_revision!==updated.profile.profile_revision||
           JSON.stringify(draft)!==JSON.stringify(updated.profile.rank_keywords)) {
          throw Error('保存后内容未核对一致，请重新打开。');
        }
        syncCoreCount(updated);
        if(active()){
          detail=updated;
          const message=`核心词已保存并核对 · ${draft.length} 个`;
          if(target.addFirst || target.onClose)showToast(message);
          else {
            showRanks(updated);
            text('rankFeedback',message);
          }
          close('saved');
        }
        window.dispatchEvent(new CustomEvent('pilot-core-saved',{detail:{asin:target.childAsin}}));
      }catch(error){
        if(!active())return;
        pending=false;
        for(const control of panel.elements)control.disabled=false;
        save.textContent='保存核心词';
        feedback.textContent=(submitted?'已提交，回读未确认。':'')+error.message+' 输入已保留。';
        if(submitted)save.disabled=true;
      }
    };
    $('mxCoreEditor')?.remove();
    manage.after(panel);
    profileSave.disabled=true;
    manage.hidden=true;
    panel.querySelector('.mx-core-head span').textContent=target.childAsin;
    render();
    if(keyword){field.value=keyword;add();}
    field.focus();
    panel.scrollIntoView({block:'nearest'});
  }

  // Date labels already represent Pacific business days. Use calendar-day
  // arithmetic so a change to/from daylight saving time never adds a gap.
  function assignmentPeriods(data, item, advertising) {
    if (data.assignment_basis !== 'release_business_day' || !Array.isArray(item?.assignment_history) ||
        !item.assignment_history.length) return null;
    const day = 86400000;
    const label = n => new Date(n * day).toISOString().slice(0, 10);
    const ordinal = value => {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return NaN;
      const n = Date.parse(value + 'T00:00:00Z') / day;
      return Number.isInteger(n) && label(n) === value ? n : NaN;
    };
    const start = ordinal(data.sales_start_date), end = ordinal(data.sales_end_date);
    if (!(start <= end)) return null;
    const periods = [], owners = new Set();
    let cursor = start, observed = 0;
    const gap = until => {
      if (cursor < until) periods.push({start:label(cursor), end:label(until - 1), days:until - cursor, missing:true});
    };
    for (const span of item.assignment_history) {
      const from = ordinal(span?.start_date), to = ordinal(span?.end_date);
      if (!(cursor <= from && from <= to && to <= end) ||
          !(span.parent_asin === null || typeof span.parent_asin === 'string' && /^[A-Z0-9]{10}$/.test(span.parent_asin))) return null;
      gap(from);
      periods.push({start:span.start_date, end:span.end_date, parent:span.parent_asin, days:to-from+1,
        category:Object.hasOwn(categoryNames,span.category) ? categoryNames[span.category] : '品类待核'});
      owners.add(span.parent_asin);
      observed += to-from+1;
      cursor = to+1;
    }
    gap(end+1);
    const expected = end-start+1;
    if (advertising?.expected_days != null && advertising.expected_days !== expected ||
        advertising?.observed_days != null && advertising.observed_days !== observed ||
        !Array.isArray(item.parent_asins) || item.parent_asins.length !== owners.size ||
        new Set(item.parent_asins).size !== owners.size ||
        item.parent_asins.some(parent => !owners.has(parent))) return null;
    return {periods, observed, expected, missing:expected-observed, mixed:owners.size>1, unassigned:owners.has(null)};
  }

  // A matrix page can contain just one of a child's parents. Report the
  // selected row's days here and use the full child receipt for the timeline.
  const assignmentRows = new WeakMap();
  function addAssignmentLink(tr, parent, asin) {
    const anchor = tr.querySelector('[data-child-identity]');
    if (!anchor || !matrix) return;
    if (!assignmentRows.has(matrix)) {
      const byChild = new Map();
      for (const family of matrix.parents) for (const item of family.children) {
        if (!byChild.has(item.child_asin)) byChild.set(item.child_asin, new Map());
        byChild.get(item.child_asin).set(family.parent_asin || '', item);
      }
      assignmentRows.set(matrix, byChild);
    }
    const siblings = assignmentRows.get(matrix).get(asin);
    const item = siblings?.get(parent || '');
    const info = matrixSkus(item?.seller_skus);
    if (info?.all.length) anchor.append(window.PilotV6Products.skuHistory(info, true,
      matrix.sales_start_date, matrix.sales_end_date));
    const report = assignmentPeriods(matrix, item, item?.advertising);
    const flat = matrixView==='child';
    const proven = report && (flat || report.periods.every(span => span.missing || span.parent === (parent || null)));
    if (proven && parent && !report.missing && siblings.size === 1) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'ry-assignment-link';
    button.setAttribute('aria-controls','asinDrawer');
    const scope = !proven ? '归属待核' : (siblings.size > 1 || report.mixed ? '归属有变' : parent ? '本组' : '父体待核') +
      ' ' + report.observed + '/' + report.expected + ' 天';
    button.textContent = scope + ' ›';
    button.setAttribute('aria-label', asin + ' · ' + scope + '，查看父体归属记录');
    if (proven) {
      const spans = report.periods.filter(s => !s.missing);
      button.title = '本行计入 ' + spans.slice(0,3).map(s => s.start === s.end ? s.start :
        s.start + ' 至 ' + s.end).join('、') + (spans.length > 3 ? ' 等 ' + spans.length + ' 段' : '') + '，点击查看完整归属';
    }
    button.onclick = event => {
      event.stopPropagation();
      openDetail(flat ? '' : parent || 'unassigned:' + asin, asin);
    };
    anchor.append(button);
  }

  function showAssignments(data, target) {
    $('drawerAssignmentHistory')?.remove();
    const panel = document.createElement('section');
    panel.id = 'drawerAssignmentHistory';
    panel.setAttribute('aria-label', '父体归属记录');
    const add = (node, tag, label, cls) => {
      const part = document.createElement(tag);
      if (cls) part.className = cls;
      if (label) part.textContent = label;
      node.append(part);
      return part;
    };
    const title = add(panel,'div',null,'ry-owner-title');
    add(title, 'strong', '父体归属');
    $('waterfallList').parentElement.before(panel);
    const report = assignmentPeriods(data, data.profile, data.advertising);
    if (!report) {
      add(title,'span','待核实','ry-owner-warn');
      add(panel,'p','缺少完整的逐日归属依据，暂无法确认本行计入的日期。下方金额按子体汇总。');
      return;
    }
    const {periods, observed, expected, missing, mixed, unassigned} = report;
    const selected = target.parentId === 'unassigned:' + target.childAsin ? null : target.parentId;
    const pinned = Boolean(target.parentId);
    const here = span => pinned && !span.missing && span.parent === selected;
    const included = periods.filter(here).reduce((sum, span) => sum + span.days, 0);
    if (mixed) add(title,'span','归属有变','ry-owner-tag');
    if (unassigned) add(title,'span','含未归属日期','ry-owner-warn');
    if (missing) add(title,'span','缺 ' + missing + ' 天记录','ry-owner-warn');
    if (!mixed && !unassigned && !missing) add(title,'span','全期一致','ry-owner-tag');
    const basis = pinned ? (included ? '本行计入 ' + included + '/' + expected + ' 天。' : '未核实本行归属。') : '';
    add(panel,'p',basis + '下方金额按该子体有记录的 ' + observed + ' 天汇总。');
    const list = add(panel,'ol');
    if (periods.length > 4) { list.tabIndex = 0; list.setAttribute('aria-label','按美西业务日排列的归属时间段'); }
    for (const span of periods) {
      const line = add(list,'li',null,span.missing ? 'ry-owner-gap' : '');
      const dates = span.start === span.end ? span.start : span.start + ' 至 ' + span.end;
      add(line,'time',dates);
      const info = add(line,'div');
      if (span.missing) {
        add(info,'strong','未返回子体记录');
        continue;
      }
      add(info,'strong',span.parent || '父体待核');
      if (mixed && pinned) add(info,'span',here(span) ? '本行' : '未计入本行', here(span) ? 'ry-owner-tag' : 'ry-owner-other');
      add(info,'small',span.category);
    }
    add(panel,'small','按美西业务日归属，品类取当前父体配置。');
  }

  function sameDetailWindow(target) {
    return target.storeId === store?.store_id && target.stage === store?.stage &&
      target.dates.release_id === store?.release_id && target.dates.start_date === state.dateStart &&
      target.dates.end_date === state.dateEnd && target.category===state.globalCategory &&
      target.view===state.activeTab && target.role===role;
  }

  function dismissDetail(reason='close') {
    const target=state.editingTarget;
    if(!target?.storeId)return;
    $('drawerReviewTrail')?.dispose?.();
    $('drawerTraffic')?.dispose?.();
    state.editingTarget=detail=null;
    $('mxCoreEditor')?.remove();
    closeAsinDrawer();
    if(!sameDetailWindow(target))return;
    if(target.trigger?.isConnected)target.trigger.focus({preventScroll:true});
    target.onClose?.(reason);
  }

  function checkDetail(data, target) {
    if(focusScope&&(!validFamily(target.parentId,target.childAsin)||
      data.profile?.parent_asins?.some(id=>!validFamily(id,target.childAsin))||
      data.profile?.assignment_history?.some(span=>span?.parent_asin&&!validFamily(span.parent_asin,target.childAsin))))
      throw Error('商品归属不匹配，请从商品矩阵重新选择。');
    if (pgMode && (!sameDetailWindow(target) || data.store_id !== target.storeId ||
        data.release_id !== target.dates.release_id || data.release_stage !== target.stage ||
        data.sales_start_date !== target.dates.start_date || data.sales_end_date !== target.dates.end_date ||
        data.profile?.child_asin !== target.childAsin)) throw Error('单品范围或版本已变化，请重新打开');
  }

  function ratioStrip(ads) {
    const strip = document.createElement('dl');
    strip.className = 'ry-detail-ratios';
    strip.setAttribute('aria-label', '子体广告指标及来源');
    for (const [key,field,label,unit] of [['acos','acos_pct','ACOS','%'],['tacos','tacos_pct','TACOS','%'],['roas','roas','ROAS','']]) {
      const source = ads.ratio_sources?.[key];
      const value = num(ads[field]);
      const known = value != null && ['lingxing','ratio_of_sums'].includes(source);
      const origin = known ? (source === 'lingxing' ? '领星直返' : '金额汇总') :
          source === 'zero_denominator' ? '分母为零' : source === 'negative_denominator' ? '分母为负' : '缺少依据';
      const cell = document.createElement('div'), title = document.createElement('dt');
      const number = document.createElement('dd'), caption = document.createElement('small');
      title.textContent = label;
      // PG returns the two-place, half-up display value. Never derive a ratio from the UI amounts.
      number.textContent = known ? value.toFixed(2) + unit : '—';
      const denominator = num(ads[{acos:'ad_sales',tacos:'total_sales',roas:'spend'}[key]]);
      caption.textContent = origin + (known && denominator===0 && source==='lingxing' ? ' · 分母为零' : '');
      number.append(caption);
      cell.append(title,number);
      strip.append(cell);
    }
    return strip;
  }

  function paintDetail(data) {
    $('drawerReviewTrail')?.dispose?.();
    $('drawerTraffic')?.dispose?.();
    const item = data.profile;
    const ads = data.advertising ?? {};
    const waterfall = data.profit_waterfall ?? {};
    text('drawerAsinTitle', item.child_asin);
    if (pgMode) {
      text('drawerAsinSub', `${data.sales_start_date} 至 ${data.sales_end_date} · 美西 · 版本 ${displayVersion(data.release_id)}`);
      showAssignments(data, state.editingTarget);
    } else text('drawerAsinSub', `Parent: ${item.parent_asin} ｜ ${data.sales_start_date} - ${data.sales_end_date}`);
    const moneyRows = [['总销售额 (Total Sales)', ads.total_sales], ['广告总花费 (Ad Spend)', ads.spend],
      ['广告归因销售额', ads.ad_sales]];
    if (data.settlement_available) moneyRows.push(['采购成本',waterfall.purchase_cost], ['头程成本',waterfall.first_mile_cost],
      ['亚马逊佣金',waterfall.platform_fee], ['FBA 履约费',waterfall.fba_delivery_fee], ['领星结算毛利润',item.settlement_gross_profit]);
    $('waterfallList').innerHTML = moneyRows.map(([label, amount]) => `<div class="flex justify-between items-center text-slate-700"><span>${label}</span><span class="font-semibold">${fmtMoney(num(amount))}</span></div>`).join('');
    if (pgMode) {
      const provisional=productWindowNote('detail',data.sales_start_date,data.sales_end_date);
      if(provisional)$('waterfallList').prepend(provisional);
      $('waterfallList').append(ratioStrip(ads));
      for(const [name,left,right] of [['总订单 / 总销量','order_items','volume'],['广告订单 / 件数','ad_orders','ad_units']]){
        const row=document.createElement('div'),count=document.createElement('b');
        row.className='flex justify-between items-center text-slate-700';
        count.textContent=fmtQuantity(num(ads[left]))+' 单 / '+fmtQuantity(num(ads[right]))+' 件';
        row.append(name,count);$('waterfallList').append(row);
      }
      const clickRow=document.createElement('div'),clickValue=document.createElement('b');
      clickRow.className='flex justify-between items-center text-slate-700';
      clickValue.textContent=matrixCpc(ads);
      clickRow.append('实际 CPC',clickValue);
      $('waterfallList').append(clickRow);
    }
    if (!data.settlement_available && !pgMode) {
      const note = document.createElement('p');
      note.className = 'pt-2 text-[11px] text-slate-500';
      note.textContent = '本期未接结算 · 后续可接领星 MSKU 利润报表';
      $('waterfallList').append(note);
    }
    let manage=$('manageCoreKeywords');
    if(!manage){
      manage=document.createElement('button');manage.id='manageCoreKeywords';manage.className='text-xs font-semibold text-teal-700 hover:underline';manage.textContent='维护此款核心词';
      $('editRole').parentElement?.closest('section, .bg-slate-50, .bg-white')?.append(manage);
      if(!manage.isConnected) $('waterfallList').after(manage);
    }
    if (pgMode) {
      manage.hidden=!canOperate();
      $('drawerManualReview')?.remove();
      const currentTarget=state.editingTarget;
      if(directed&&focusScope){
        const params={pin:releaseContext(),child:item.child_asin,
          active:()=>state.editingTarget===currentTarget&&sameDetailWindow(currentTarget)&&
            !$('asinDrawerOverlay').classList.contains('hidden')};
        if(params.pin.role==='admin'&&window.PilotManualReview&&validDay(params.pin.server_today)&&
            validDay(params.pin.last_closed)&&validDay(params.pin.operating_window?.start_date)){
          const first=offsetDate(params.pin.server_today,-365),min=params.pin.operating_window.start_date;
          const bounds=params.reviewBounds={first:first>min?first:min,last:params.pin.last_closed,pinned:historyPinned};
          params.onReviewDay=day=>{
            if(!params.active()||!validDay(day)||day<bounds.first||day>bounds.last||
                day<params.pin.start_date||day>params.pin.end_date||historyPinned||role!=='admin'||
                pilotToday!==params.pin.server_today||store.release_id!==params.pin.release_id||
                !window.PilotManualReview?.open({release_id:params.pin.release_id,exact_day:true,
                  child_asin:item.child_asin,parent_asin:null,start_date:day,end_date:day})){
              showToast('复核日期或商品版本已变更，请查看最新版本。');
            }
          };
        }
        const traffic=window.PilotProductTraffic?.create(params);
        if(traffic){traffic.id='drawerTraffic';$('waterfallList').append(traffic);}
        const trail=window.PilotProductTrail?.create(params);
        if(trail){trail.id='drawerReviewTrail';$('waterfallList').append(trail);}
      }
      const review=productReviewButton(null,item.child_asin,
        ()=>currentTarget===state.editingTarget&&sameDetailWindow(currentTarget));
      if(review){
        review.id='drawerManualReview';
        review.className='mx-btn mx-secondary';
        review.textContent='复核此商品';
        review.title='按顶部统计区间选择复核日期';
        $('waterfallList').append(review);
      }
      manage.disabled=!mayEditWords(data,state.editingTarget);
      manage.className='mx-btn mx-secondary';
      manage.onclick=()=>editKeywords();
      $('btnRefreshRank').parentElement?.parentElement?.append(manage);
    } else manage.onclick=()=>openProducts(item.child_asin,'terms',true);
    profileControls(data);
    $('editTargetAcos').value = item.target_acos ?? '';
    $('editTargetAcos').placeholder = item.effective_target_acos ?? '';
    $('editReturnRate').value = item.return_reserve_rate ?? '';
    $('editRole').value = variantRoles[item.variant_role] ?? '常规变体';
    text('drawerInvInfo', pgMode && item.fba_available == null && item.fba_inbound == null && item.dos_days == null
      ? '无库存快照' : `可售 ${fmtQuantity(item.fba_available)} ｜ 在途 ${fmtQuantity(item.fba_inbound)} ｜ DOS ${fmtQuantity(item.dos_days)} 天`);
    showRanks(data);
  }

  async function openDetail(parentId, childAsin, options={}) {
    const onClose=pgMode && typeof options.onClose==='function'?options.onClose:null;
    const reject=message=>{showToast(message);onClose?.('rejected');};
    if(!validFamily(parentId,childAsin))
      return reject('该商品不在当前试点范围内，请从商品矩阵选择。');
    if (!hasCoverage()) return reject('所选日期暂无数据');
    if(pgMode && !/^[a-z0-9]{10}$/i.test(childAsin))return reject('请先选择需要查看的子体');
    const target = {parentId, childAsin, dates: {...selectedDates(),...(pgMode?{release_id:store.release_id}:{})},
      ...(pgMode ? {storeId:store.store_id, stage:store.stage, trigger:document.activeElement,
        category:state.globalCategory,view:state.activeTab,role,onClose,addFirst:options.addFirst===true} : {})};
    $('drawerReviewTrail')?.dispose?.();
    $('drawerTraffic')?.dispose?.();
    state.editingTarget = target;
    detail = null;
    if (pgMode) {
      $('mxCoreEditor')?.remove();
      $('drawerAssignmentHistory')?.remove();
      $('waterfallList').parentElement.parentElement.scrollTop = 0;
      for (const key of ['editTargetAcos','editReturnRate','editRole']) {
        $(key).value = '';
        $(key).placeholder = '';
      }
      if ($('manageCoreKeywords')) $('manageCoreKeywords').hidden = true;
      $('btnRefreshRank').hidden = !canOperate();
      text('drawerRankSyncMeta','正在读取排名记录');
    }
    text('drawerAsinTitle', childAsin);
    text('drawerAsinSub', '正在读取单品档案');
    text('rankFeedback', '');
    profileControls(null);
    notice('waterfallList', '正在读取');
    text('drawerInvInfo', '—');
    emptyTable('drawerKeywordRankBody', 4, '正在读取关键词快照');
    $('btnRefreshRank').disabled = true;
    $('asinDrawerOverlay').classList.remove('hidden');
    $('asinDrawer').classList.remove('translate-x-full');
    try {
      const data = await request(`${api}/asins/${childAsin}/detail`, {...storeParams(), ...target.dates});
      if (state.editingTarget !== target) return;
      if (data.status !== 'ready') throw new Error('单品档案暂不可用');
      checkDetail(data, target);
      detail = data;
      paintDetail(data);
      if(pgMode)syncCoreCount(data);
      if(pgMode && options.edit)editKeywords(options.keyword);
    } catch (error) {
      if (state.editingTarget === target) text('drawerAsinSub', error.message);
    }
  }

  async function refreshRanks() {
    const target = state.editingTarget;
    if (!target || !detail) return;
    const blocked = rankReason(detail.xiyou_top5_ranks ?? {});
    if (blocked) return showToast(blocked);
    const button = $('btnRefreshRank');
    if (button.disabled) return;
    button.disabled = true;
    text('rankFeedback', '正在查询西柚坑位…');
    const outcomes = {QUOTA_EXCEEDED:'西柚当日额度已用完', UPSTREAM_UNAVAILABLE:'西柚暂时不可用',
      CACHE_BACKEND_UNAVAILABLE:'排名缓存暂不可用', PENDING_CONFIGURATION:'西柚尚未配置',
      HISTORY_UNAVAILABLE:'排名历史暂不可写', PARTIAL:'部分核心词有排名', NO_DATA:'西柚没有返回该日排名'};
    try {
      const data = await request(`${api}/asins/${target.childAsin}/refresh-ranks`, {...storeParams(), ...target.dates}, {method:'POST'});
      if (target !== state.editingTarget) return;
      detail = {...detail, xiyou_top5_ranks:data.xiyou_top5_ranks};
      showRanks(detail);
      const message = data.status === 'OK' ? (data.cache_hit ? '已使用缓存' : '已更新排名') : outcomes[data.status] ?? '刷新未完成';
      text('rankFeedback', `${message} · 美西 ${data.closed_day} · ${data.refreshed_keywords ?? 0}/${data.requested_keywords ?? 0} 个核心词`);
    } catch (error) {
      if (target === state.editingTarget) text('rankFeedback', `刷新失败 · ${error.message}`);
    } finally {
      if (target === state.editingTarget) button.disabled = Boolean(rankReason(detail.xiyou_top5_ranks ?? {}));
    }
  }

  // The profile API formats percentage overrides as decimal strings with
  // two places. A cleared override (null) is distinct from an explicit 0%.
  function profilePercent(field,limit) {
    const raw=field.value;
    if(field.validity?.badInput)return undefined;
    if(!raw)return null;
    if(!/^(?:\d+(?:\.\d{1,2}0*)?|\.\d{1,2}0*)$/.test(raw)||Number(raw)>limit)return undefined;
    const [whole,part='']=raw.split('.');
    return (whole.replace(/^0+/,'')||'0')+'.'+part.padEnd(2,'0').slice(0,2);
  }

  async function saveProfile() {
    const target = state.editingTarget;
    if (!target || !detail) return;
    if (!canOperate()) return showToast('保存单品档案需要运营或管理员权限');
    const button = document.querySelector('[onclick="saveAsinOverride()"]');
    if (button.disabled || pgMode && $('mxCoreEditor')) return;
    const active=()=>target===state.editingTarget&&(!pgMode||sameDetailWindow(target));
    const revision=detail.profile.profile_revision;
    const fields=[$('editRole'),$('editTargetAcos'),$('editReturnRate')];
    const variant_role=Object.keys(variantRoles).find(key=>variantRoles[key]===fields[0].value);
    const body={variant_role,target_acos:fields[1].value||null,return_reserve_rate:fields[2].value||null};
    const targetRate=pgMode&&profilePercent(fields[1],9999.99),reserveRate=pgMode&&profilePercent(fields[2],100);
    if(pgMode){
      if(!active()||detail.profile_editable!==true||detail.profile.child_asin!==target.childAsin||
          !Number.isSafeInteger(revision)||revision<0||!Number.isSafeInteger(revision+1))
        return showToast('档案版本已变化，请重新打开');
      if(!variant_role||targetRate===undefined||reserveRate===undefined)
        return text('profileFeedback','请选择角色，目标 ACOS 须在 0 至 9999.99 之间，预提退货率须在 0 至 100 之间。最多两位小数，可留空。');
    }
    const matches=profile=>profile&&profile.profile_revision===revision+1&&profile.variant_role===variant_role&&
      profile.target_acos===targetRate&&profile.return_reserve_rate===reserveRate&&
      (!Object.hasOwn(profile,'child_asin')||profile.child_asin===target.childAsin);
    let submitted=false;
    button.disabled = true;
    if(pgMode){
      $('manageCoreKeywords').disabled=true;
      for(const field of fields)field.disabled=true;
    }
    text('profileFeedback', '正在保存…');
    try {
      const headers=pgMode?{'If-Match':`"${revision}"`}:{};
      const params={...storeParams(),...target.dates};
      const saved=await request(`${api}/asins/${target.childAsin}/profile`,params,{method:'PATCH',body,headers});
      submitted=true;
      if(pgMode&&!sameDetailWindow(target))return;
      // Older PATCH responses carry only profile and revision. Bind the
      // expanded receipt whenever present and always pin the detail read.
      if(pgMode&&(saved?.status!=='saved'||!matches(saved.profile)||
          Object.hasOwn(saved,'store_id')&&saved.store_id!==target.storeId||
          Object.hasOwn(saved,'release_id')&&saved.release_id!==target.dates.release_id))
        throw Error('保存回执与当前单品或提交内容不一致。');
      const updated=await request(`${api}/asins/${target.childAsin}/detail`,params);
      checkDetail(updated,target);
      if(pgMode?(updated.status!=='ready'||!matches(updated.profile)):updated.profile?.variant_role!==variant_role)
        throw Error('单品参数或档案版本已变化，请重新打开核对。');
      if (active()) {
        detail = updated;
        paintDetail(updated);
        text('profileFeedback', '已保存 · ' + variantRoles[updated.profile.variant_role]);
        showToast('单品参数已保存');
      }
    } catch (error) {
      if(!active())return;
      const message=pgMode&&submitted?'提交后未能确认保存结果，请重新打开单品核对。':error.message;
      text('profileFeedback',(pgMode?'输入已保留。':'保存失败 · ')+message);
      showToast(message);
      return;
    } finally {
      if(active()){
        button.disabled=!detail?.profile_editable||!canOperate();
        if(pgMode){
          for(const field of fields)field.disabled=button.disabled;
          $('manageCoreKeywords').disabled=!mayEditWords(detail,target);
        }
      }
    }
    // Refresh separately so an older matrix response cannot re-enable a
    // later edit or change the confirmation for this completed write.
    return loadMatrix(true);
  }

  const ruleFields = [
    ['ruleRetShower', 'category_return_rates', 'shower', 'retShower'],
    ['ruleRetFaucet', 'category_return_rates', 'faucet', 'retFaucet'],
    ['ruleRetTub', 'category_return_rates', 'tub', 'retTub'],
    ['ruleClickWaste', 'search_term_rules', 'click_waste', 'clickWaste'],
    ['ruleAbaProtect', 'search_term_rules', 'aba_protect', 'abaProtect'],
    ['ruleAccidental', 'search_term_rules', 'accidental_orders_lt', 'accidentalOrdersLt'],
    ['ruleScaleAcos', 'search_term_rules', 'scale_acos_max', 'scaleAcosMax'],
    ['ruleDosWarn', 'inventory_dos_alerts', 'warn_days', 'dosWarn'],
    ['ruleDosCrit', 'inventory_dos_alerts', 'crit_days', 'dosCrit'],
    ['ruleMinMargin', 'profit_targets', 'min_margin', 'minMargin'],
    ['ruleTargetAcosMature', 'profit_targets', 'mature_target_acos', 'targetAcosMature']
  ];

  let modelStatusRequest = 0;
  let updateModelKey;

  function paintModelStatus(runtime) {
    if (pgMode) {
      const active = runtime?.active_model === '经营数据复核 · 只读' ? runtime.active_model : '经营问数 · 只读';
      text('activeModelBadge', '领星产品表现');
      text('mcpProviderHeader', active);
      text('mcpProviderHint', '按当前筛选查询');
      return;
    }
    const names = {deepseek: 'DeepSeek', openai: 'OpenAI', rules: '只读规则'};
    const active=runtime.active_model || names[runtime.model_provider];
    text('activeModelBadge', '当前模型：'+active);
    text('mcpProviderHeader', '当前模型：'+active);
    text('mcpProviderHint', runtime.provider_note);
  }

  async function loadModelStatus() {
    if(focusScope)return;
    const version = ++modelStatusRequest;
    try {
      const result = await request(`${api}/ai/mcp-chat/capabilities`, store ? {...storeParams(),
        ...(pgMode ? {release_id:store.release_id} : {})} : {});
      if (version === modelStatusRequest) paintModelStatus(result.data);
    } catch {
      if (version !== modelStatusRequest) return;
      text('mcpProviderHeader', pgMode ? '问数状态暂不可读' : '模型状态暂不可读');
      text('activeModelBadge', pgMode ? '问数状态暂不可读' : '模型状态暂不可读');
      text('mcpProviderHint', '可重新打开问数查看状态');
    }
  }

  function setCategoryScope(codes) {
    const available = codes.filter(code => Object.hasOwn(categoryNames, code));
    if (pgMode && !available.includes('unclassified')) available.push('unclassified');
    const select = $('globalCategoryFilter');
    select.replaceChildren(new Option('全部卫浴品类','ALL'), ...available.map(code => new Option(categoryNames[code], code)));
    if (!available.includes(state.globalCategory)) state.globalCategory = 'ALL';
    select.value = state.globalCategory;
  }

  function paintRules(data) {
    if (data.status !== 'ready') throw Error('店铺规则暂未读到，请重试');
    savedRules = data;
    setCategoryScope(data.active_categories);
    const hasSettlement = data.settlement_available;
    text('ruleCategoryTitle', hasSettlement ? '卫浴品类预提退货率 (%)' : '当前店铺商品品类');
    text('ruleCategoryNote', hasSettlement ? '按当前父体品类设置退货预提率。' : '按父商品归类，款式继承父体品类。');
    $('ruleReserveRates').hidden = !hasSettlement;
    $('ruleCategoryList').replaceChildren(...data.active_categories.map(code => {
      const label = document.createElement('span');
      label.className = 'rounded border border-slate-200 bg-white px-2 py-1 text-xs';
      label.textContent = categoryNames[code] ?? '待分类';
      return label;
    }));
    if (!data.active_categories.length) text('ruleCategoryList', '暂无已归类商品');
    const runtime = data.ai_runtime;
    $('ruleModelTest').disabled = role !== 'admin';
    $('ruleAIProvider').value = data.rules.ai_model_config.provider;
    $('ruleAIProvider').disabled = role !== 'admin' || !data.editable;
    paintRuleModelNote(runtime);
    updateModelKey?.(data, role === 'admin');
    if (!pgMode) {
      ++modelStatusRequest;
      paintModelStatus(runtime);
    }
    for (const [id, group, key, name] of ruleFields) {
      const value = data.rules?.[group]?.[key];
      $(id).value = value ?? '';
      const inactive = group === 'category_return_rates' && !data.active_categories.includes(key);
      if (group === 'category_return_rates') {
        const row = $(id).parentElement.parentElement;
        row.hidden = inactive;
        row.querySelector('label').textContent = categoryNames[key];
      }
      $(id).disabled = inactive || role !== 'admin' || !data.editable || (!data.settlement_available &&
        (group === 'category_return_rates' || key === 'min_margin'));
      if (value != null) rules[name] = Number(value);
    }
  }

  function paintRuleModelNote(runtime) {
    text('ruleAIProviderNote', [runtime.provider_overridden ? '服务端已覆盖店铺首选' : '', runtime.provider_note, runtime.model].filter(Boolean).join(' · '));
  }

  async function testModel() {
    if(focusScope)return;
    const button=$('ruleModelTest');
    button.disabled=true;
    text('ruleModelTestResult','正在测试…');
    try {
      const result=await request(`${api}/rules/model-test`,storeParams(),{method:'POST'});
      text('ruleModelTestResult',V5Shell.modelTestText(result));paintModelStatus(result);
    } catch(error){text('ruleModelTestResult',error.message);}
    finally {button.disabled=role!=='admin';}
  }

  async function loadRules() {
    if(focusScope)return;
    if (pgMode) {
      const scope = storeParams();
      return readView('rules', scope, signal => request(`${api}/rules`, scope, {signal}), paintRules);
    }
    const data = await request(`${api}/rules`, storeParams());
    paintRules(data);
  }

  async function saveRules() {
    if(focusScope)return;
    if (role !== 'admin' || !savedRules?.editable) return showToast('保存规则需要管理员权限');
    const body = structuredClone(savedRules.rules);
    body.ai_model_config.provider = $('ruleAIProvider').value;
    for (const [id, group, key] of ruleFields) {
      if (!$(id).disabled) body[group][key] = num($(id).value || null);
    }
    try {
      const data = await request(`${api}/rules`, storeParams(), {
        method: 'PUT', headers: {'If-Match': `"${savedRules.revision}"`}, body
      });
      paintRules(data);
      overviewKey = null;
      showToast('已保存运营规则');
    } catch (error) { showToast(error.message); }
  }

  let columnPreference, columnRead;
  let columnWrite = Promise.resolve();
  const columnPath = `${api}/user/preferences/columns`;
  const editableColumns = new Set(pgMode ? pcColumns.map(([k])=>k).filter(Boolean) :
    MATRIX_COLS.filter(column => column.key !== 'beAcos').map(column => column.key));

  function readColumns(apply = true) {
    // A quick return can race a still-pending preferences read. Share the
    // revision with queued writes, but never repaint over a user's newer edit.
    if (!columnRead) {
      columnRead = fetchColumns(apply ? columnWrite : null).finally(() => { columnRead = null; });
    }
    return columnRead;
  }

  async function fetchColumns(initialWrite) {
    const {data} = await request(columnPath, storeParams());
    columnPreference = data;
    if (data.revision && initialWrite === columnWrite) {
      state.visibleCols = new Set(data.columns.filter(key => editableColumns.has(key)));
      // Old presets only knew the separate parent/child ACOS columns.
      // Preserve their optional columns, plus amounts that were always visible.
      if(pgMode && data.columns.some(k=>k==='parentAcos'||k==='directAcos') &&
          !data.columns.some(k=>k==='roas'||k==='adSales')){
        for(const key of ['sales','spend','adSales','roas'])state.visibleCols.add(key);
      }
      renderCustomColChecklist();
      applyColVisibility();
    }
  }

  function saveColumns(columns) {
    const choice = [...columns].filter(key => editableColumns.has(key));
    columnWrite = columnWrite.then(async () => {
      if (!columnPreference) await readColumns(false);
      const otherFields = columnPreference.columns.filter(key => !editableColumns.has(key) &&
        (!pgMode || key!=='directAcos' && key!=='parentAcos'));
      const result = await request(columnPath, storeParams(), {
        method: 'PUT', headers: {'If-Match': `"${columnPreference.revision}"`}, body: [...otherFields, ...choice]
      });
      columnPreference = result.data;
    }).catch(error => {
      columnPreference = null;
      showToast(error.message);
    });
    return columnWrite;
  }

  const captureFormat = new Intl.DateTimeFormat('sv-SE', {
    timeZone: 'America/Los_Angeles', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
  });

  function pacificTime(value) {
    if (typeof value !== 'string' || !/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value)) return '—';
    const time = Date.parse(value);
    return Number.isFinite(time) ? captureFormat.format(time) : '—';
  }

  function auditEvidence(data) {
    const audit = data.annual ?? data.audit?.latest;
    const checks = audit?.checks ?? [];
    if (!checks.length) return {badge: '—', detail: '暂无对账回执'};
    if (data.annual) {
      const difference = num(audit.discrepancies) > 0
        || checks.some(c => num(c.matched) != null && num(c.matched) < num(c.compared));
      const counted = checks.filter(c => num(c.compared) > 0 && num(c.matched) != null);
      const summary = counted.map(c => `${c.name} ${c.matched}/${c.compared}`).join(' · ');
      return {badge: difference ? '有差异' : counted.length ? '仅销售' : '待核',
        detail: `年度销售对账 · ${summary || '缺少样本'}，差异 ${fmtQuantity(audit.discrepancies)} 项。未含广告与三率核验。`};
    }
    const difference = audit.status === 'difference' || checks.some(c => c.status === 'difference' || Math.abs(num(c.signed_delta)) > 0);
    const count = checks.filter(c => num(c.local) != null && num(c.reference) != null).length;
    return {badge: difference ? '有差异' : count ? '抽样' : '待核',
      detail: `${periodText(audit)} 抽样对账，已比较 ${count}/${checks.length} 项${difference ? '，存在差异' : ''}。`};
  }

  function paintSync(data) {
    const warehouse = data.warehouse ?? {};
    const xiyou = data.xiyou ?? {};
    const completed = data.lingxing?.tasks?.find(task => task.status === 'complete');
    const connection = data.lingxing?.connection;
    text('sidebarLingxingStatus', connection?.status === 'ok' ? '领星 · 有连通回执' :
      data.annual || completed ? '领星 · 历史回执' : '领星 · 待核实');
    text('sidebarXiyouStatus', xiyou.status === 'ready' ? '西柚缓存已就绪' : '西柚缓存待就绪');
    V5Shell.syncClock(data.server_time);
    const last = pacificTime(data.annual?.latest_sync ?? completed?.finished_at);
    text('headerLastSync', `最近采集 ${last === '—' ? last : last.slice(5)} 美西`);
    text('sidebarLastSync', `最近采集 ${last} 美西`);
    const evidence = auditEvidence(data);
    text('navAuditBadge', evidence.badge);
    $('navAuditBadge').title = evidence.detail;
    const a = data.annual;
    text('syncScheduleText', a ? `年度报表 ${periodText(a)}，共 ${fmtQuantity(a.loaded_days)} 天。发布 ${pacificTime(a.published_at)} 美西，盘中观察 ${pacificTime(a.observation_at)} 美西。`
      : `最近完成采集 ${last} 美西。各任务范围与状态见下方记录。`);
    text('syncSnapshotText', `库存快照 ${fmtQuantity(warehouse.snapshot_days)} 天，最近业务日 ${warehouse.last_snapshot_date ?? '—'}。${evidence.detail}`);
    text('syncStoreText', `当前激活店铺 ${store.store_id} · 美国站单店试点`);
    text('syncXyTotal', fmtQuantity(xiyou.total_queries));
    text('syncXyLive', fmtQuantity(xiyou.live_calls));
    text('syncXyCache', fmtQuantity(xiyou.cache_hits));
    text('syncXyHitRate', percent(num(xiyou.cache_hit_rate_percent)));
    text('syncXyQuota', `${fmtQuantity(xiyou.remaining_daily_quota)} / ${fmtQuantity(xiyou.daily_quota)}`);
    const tasks = data.lingxing?.tasks ?? [];
    const kindNames = {annual_index:'年度报表发布', daily_backfill: '领星回刷记录', closed_day_probe: '已结束业务日采集', first_week: '首周报表核验'};
    const labels = {complete: '已完成', partial: '部分完成', failed: '失败', running: '执行中', pending_configuration: '待配置'};
    $('syncLogBody').innerHTML = tasks.map(task => `<tr>
      <td class="py-3 px-4 font-semibold text-slate-800">${esc(kindNames[task.kind] ?? task.kind)}</td>
      <td class="py-3 px-3">领星报表与快照</td><td class="py-3 px-3">${esc(task.start_date)} - ${esc(task.end_date)}</td>
      <td class="py-3 px-3">${pacificTime(task.kind === 'annual_index' ? a?.published_at : task.finished_at)}</td><td class="py-3 px-3">${fmtQuantity(task.completed_days)} 天</td>
      <td class="py-3 px-3">${esc(task.failure_stage ?? '—')}</td><td class="py-3 px-3 text-center"><span class="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 font-semibold">${esc(labels[task.status] ?? task.status)}</span></td></tr>`).join('');
    if (!tasks.length) emptyTable('syncLogBody', 7, '暂无同步任务回执');
  }

  function loadSync() {
    if(focusScope)return;
    if (pgMode) {
      if (!window.PilotV6Sync?.load) {
        text('syncScheduleText', '同步中心暂未就绪');
        return;
      }
      return Promise.resolve().then(() => window.PilotV6Sync.load(releaseContext()))
        .catch(() => showToast('同步状态暂不可用'));
    }
    return readView('sync', {}, signal => request(`${api}/sync/status`, {}, {signal}), paintSync,
      () => {
        for (const id of ['sidebarLingxingStatus', 'sidebarXiyouStatus', 'sidebarLastSync', 'headerLastSync',
          'navAuditBadge', 'syncSnapshotText', 'syncXyTotal', 'syncXyLive', 'syncXyCache', 'syncXyHitRate', 'syncXyQuota']) text(id, '—');
        $('navAuditBadge').title = '同步状态暂不可用';
        text('syncScheduleText', '同步状态暂不可用');
        emptyTable('syncLogBody', 7, '同步状态暂不可用');
      });
  }

  function offsetDate(day, days) {
    const date = new Date(`${day}T00:00:00Z`);
    date.setUTCDate(date.getUTCDate() + days);
    return date.toISOString().slice(0, 10);
  }

  async function backfill() {
    if(focusScope)return;
    if (role !== 'admin') return showToast('触发回刷需要管理员权限');
    if (pgMode) {
      if (!window.PilotV6Sync?.refresh) return showToast('采集入口暂未就绪');
      return Promise.resolve().then(() => window.PilotV6Sync.refresh(releaseContext()))
        .catch(() => showToast('提交采集任务失败，请查阅同步中心'));
    }
    const start_date = offsetDate(pilotToday, -13);
    const request_id = crypto.randomUUID().replaceAll('-', '');
    const button = $('btnManualSync');
    button.disabled = true;
    try {
      await request(`${api}/sync/backfill`, {}, {method: 'POST', body: {start_date, end_date: pilotToday, request_id}});
      showToast('已提交近 14 天回刷，进度见同步监控');
      await loadSync();
    } catch (error) { showToast(error.message); }
    finally { button.disabled = false; }
  }

  function chatBubble(message, classes) {
    const bubble = document.createElement('div');
    bubble.className = classes;
    bubble.textContent = message;
    const box = $('mcpChatBody');
    box.append(bubble);
    box.scrollTop = box.scrollHeight;
    return bubble;
  }

  function evidenceLink(raw, context) {
    if (typeof raw !== 'string' || !raw.startsWith('/api/') || /[\r\n\\]/.test(raw)) return null;
    let address;
    try { address = new URL(raw, location.origin); } catch { return null; }
    if (address.origin !== location.origin || address.username || address.password || address.hash ||
        !/^\/api\/(?:v2\/metrics|v1\/overview\/(?:summary-cards|trend|today|category-contribution|parent-contribution))$/.test(address.pathname))
      return null;
    for (const key of ['store_id','release_id']) {
      const values = address.searchParams.getAll(key);
      if (values.length > 1 || values.length && values[0] !== String(context[key])) return null;
      address.searchParams.set(key, context[key]);
    }
    return address.href;
  }

  async function ask(question, chosen = {}) {
    if(focusScope)return;
    const query = question.trim();
    if (!query || !store) return;
    const modelVersion = pgMode ? modelStatusRequest : ++modelStatusRequest;
    chatBubble(query, 'bg-slate-800 text-white rounded-xl p-3 ml-8');
    const answer = chatBubble(pgMode ? '正在核对当前版本…' : '正在读取已发布数据…', 'bg-white border border-slate-200 rounded-xl p-3 text-slate-700 leading-relaxed whitespace-pre-wrap');
    const scopedAsins = query.toUpperCase().match(/\b[A-Z0-9]{10}\b/g) ?? [];
    const families = matrix?.parents ?? [];
    const parent = families.find(family => scopedAsins.includes(family.parent_asin));
    const child = families.flatMap(family => family.children).find(item => scopedAsins.includes(item.child_asin));
    const range = selectedDates();
    if (!hasCoverage()) {
      answer.textContent = '所选日期暂无数据';
      return;
    }
    const context = {date_start: range.start_date, date_end: range.end_date, category: state.globalCategory || 'ALL',
      parent_asin: parent?.parent_asin, child_asin: child?.child_asin, ...chosen};
    try {
      const shortcut=/^[1-4]$/.test(query) ? document.querySelectorAll('.mcp-quick')[Number(query)-1]?.dataset.q : null;
      if(shortcut) {
        const asin=shortcut.match(/\b[A-Z0-9]{10}\b/)?.[0];
        if(asin && shortcut.includes('父体')) context.parent_asin=asin;
        else if(asin) context.child_asin=asin;
      }
      const pinned = releaseContext();
      if (pgMode) {
        context.category = pinned.category;
        // Explicit child questions must retain the daily report's selected family.
        if (pinned.parent_asin && pinned.parent_asin !== 'ALL') context.parent_asin = pinned.parent_asin;
        else if (context.child_asin && !chosen.parent_asin) delete context.parent_asin;
        delete context.intent;
      }
      const result = await request(`${api}/ai/mcp-chat`, {}, {method: 'POST', body: {...storeParams(),
        ...(pgMode ? {release_id:pinned.release_id} : {}), query:shortcut || query, context}});
      const data = result.data;
      if (pgMode) {
        if (!data || (data.release_id != null && data.release_id !== pinned.release_id) ||
            (data.store_id != null && data.store_id !== pinned.store_id)) throw Error('回答与当前店铺或发布版本不一致');
        answer.textContent = data.answer_markdown || '当前范围缺少可复核的数据。';
        const foot = document.createElement('div');
        foot.style.cssText = 'margin-top:10px;padding-top:8px;border-top:1px solid #e2e8f0;color:#64748b;font-size:11px';
        const basis = data.scope;
        foot.textContent = basis?.start_date && basis?.end_date
          ? `${releaseLabel(pinned)} · ${periodText(basis)} 美西` : releaseLabel(pinned);
        const href = evidenceLink(data.evidence_url, pinned);
        if (href) {
          const link = document.createElement('a');
          link.href = href;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = '查看取数依据 ↗';
          link.style.cssText = 'display:block;margin-top:6px;color:#0f766e;font-size:12px;font-weight:600';
          foot.append(link);
        }
        answer.append(foot);
        $('mcpChatBody').scrollTop = $('mcpChatBody').scrollHeight;
        return;
      }
      if (modelVersion === modelStatusRequest) paintModelStatus(data);
      const traces = (data.traces ?? []).map(item => `${item.source === 'lingxing' ? '领星' : '西柚'} · ${item.tool} · ${item.status}`);
      answer.textContent = [data.answer_markdown, data.used_model ? (data.routing?.startsWith("model_") ? "本次意图分析：" : "本次使用：") + data.used_model : "", data.provider_note, traces.length ? `取数依据\n${traces.join('\n')}` : ''].filter(Boolean).join('\n\n');
    } catch (error) { answer.textContent = error.message; }
  }

  function openReview(view, panel) {
    if (!isReview(view) || !store) return;
    if(view==='ad-timeline')executionLanding=panel==='execution';
    switchTab(view);
  }

  function setupReviewNavigation() {
    const nav = $('sidebar')?.querySelector?.('nav');
    const matrixButton = nav?.querySelector('[data-tab="adsdata"]');
    if (!matrixButton) return;
    latestButton=pcButton('查看最新',followLatest,'mx-secondary');
    latestButton.id='pilotFollowLatest';
    latestButton.hidden=!directed;
    latestButton.setAttribute('aria-live','polite');
    latestButton.title='读取本店最新已发布版本，不会提交采集任务。';
    $('pilotDataWindow').after(latestButton);
    const icon = path => `<svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"><path d="${path}"/></svg>`;
    const section = matrixButton.nextElementSibling;
    nav.firstElementChild.textContent = '经营视图';
    section.textContent = '数据管理';
    if(focusScope)section.hidden=true;
    const label=section.cloneNode(false);
    label.textContent='广告复盘';
    section.before(label);
    matrixButton.firstElementChild.innerHTML = icon('m3 7 9-4 9 4-9 4Zm0 5 9 4 9-4M3 17l9 4 9-4')+'商品矩阵';
    // The former badge counted pending review terms, not the number of products.
    $('navBadgeAds').hidden=true;
    for (const [view,[title,path]] of Object.entries(reviewViews)) {
      const button=matrixButton.cloneNode(false);
      button.type='button';
      button.dataset.tab=view;
      button.innerHTML=`<span class="flex items-center gap-2.5">${icon(path)}${title}</span>`;
      button.setAttribute('aria-controls','tab-'+view);
      button.onclick=()=>openReview(view);
      section.before(button);
      const panel=document.createElement('section');
      panel.id='tab-'+view;
      panel.className='tab-panel hidden';
      panel.setAttribute('aria-label',title);
      $('tab-sync').before(panel);
    }
    const heading=$('dateDaysSpan').parentElement.parentElement.lastElementChild;
    heading.textContent='美西业务日';
    const category=$('globalCategoryFilter');
    const scope=document.createElement('span');
    scope.className='ry-review-scope';
    scope.textContent=focusScope?'选择试点商品':'全店广告';
    scope.title=focusScope?'选择商品后查看对应的广告记录。':'此页按全店广告查看，返回商品矩阵时恢复原品类。';
    scope.hidden=true;
    category.parentElement.after(scope);
    for(const link of document.querySelectorAll('#tab-daily button[onclick*="searchterms"]')){
      link.textContent='查看搜索词洞察';
      link.onclick=()=>openReview('term-insights');
    }
    const main=$('tab-adsdata').closest('main');
    let productScroll=0;
    // Read the position before the shell hides the previous section. After
    // display:none on a long table the browser can already have clamped it.
    main.addEventListener('scroll',()=>{
      if(state.activeTab==='adsdata' && !$('vp-directory'))productScroll=main.scrollTop;
    },{passive:true});
    let previous, restoring=false;
    function address(view) {
      const address=new URL(location.href);
      address.hash='';
      const query=new URLSearchParams();
      query.set('view',view==='adsdata'?'asin-matrix':view);
      if(directed&&historyPinned)query.set('release_id',String(store.release_id));
      if(view==='ad-timeline' && executionLanding)query.set('panel','execution');
      if(view==='sync' && address.searchParams.get('panel')==='annual')query.set('panel','annual');
      if(state.datePreset==='custom'){
        query.set('start_date',state.dateStart);
        query.set('end_date',state.dateEnd);
      }else query.set('preset',state.datePreset);
      if(!isReview(view) && state.globalCategory && state.globalCategory!=='ALL')query.set('category',state.globalCategory);
      if(view==='adsdata' && state.search.trim())query.set('search',state.search.trim());
      if(view==='daily')dailyAddress(query);
      address.search=query.toString();
      return address;
    }
    // Keep the two shop-wide views linkable without leaking a previously
    // selected product or treating the matrix category as a shop-wide filter.
    window.addEventListener('popstate', e=>{
      if(!store || !e.state?.reviewNavigation)return;
      if(directed&&new URLSearchParams(location.search).get('release_id')!==
        (historyPinned?String(store.release_id):null))return location.reload();
      restoring=true;
      try{selectInitialView(historyPinned);}finally{restoring=false;}
    });
    navigation = view => {
      const review=isReview(view);
      if(previous!==view){
        const fromReview=isReview(previous);
        if(fromReview)window.PilotV6Sync?.leaveReview?.();
        // Cancel only the reads of the view being left. Store identity, the
        // Pacific clock and acknowledged writes belong to the entire session.
        if(previous==='adsdata'){
          clearTimeout(matrixTimer);
          ongoing.get('matrix')?.controller.abort();
          cancelFamilyReads();
        }else if(previous==='overview'){
          for (const name of ['overview','category','actions'])ongoing.get(name)?.controller.abort();
        }else if(previous==='daily'||previous==='rules'){
          ongoing.get(previous)?.controller.abort();
        }
        if(review){
          main.scrollTop=0;
        }else if(fromReview){
          main.scrollTop=view==='adsdata' && matrixMatches()?productScroll:0;
        }
        for(const b of nav.querySelectorAll('.nav-btn')){
          if(b.dataset.tab===view)b.setAttribute('aria-current','page');
          else b.removeAttribute('aria-current');
        }
        category.disabled=review;
        category.parentElement.hidden=review;
        scope.hidden=!review;
        if(!restoring && previous){
          const mark={reviewNavigation:true};
          history.replaceState(mark,'',address(previous));
          history.pushState(mark,'',address(view));
        }
        previous=view;
      }
      if(review && !restoring && address(view).href!==location.href)
        history.replaceState({reviewNavigation:true},'',address(view));
    };
  }

  function awaitingFirstRelease(){
    const host=$('pilotEmptyRange'),last=store.operating_window.end_date;
    const title=document.createElement('strong'),hint=document.createElement('p'),actions=document.createElement('div');
    const stamp=pacificTime(store.product_received_at);
    title.textContent=last===offsetDate(pilotToday,-1)?`美西 ${pilotToday} 的首批商品数据待接收`:
      `美西 ${pilotToday} 的商品数据尚未发布`;
    hint.textContent=`${displayVersion(store.release_id)} 最近一次接收于美西 ${stamp}。页面会自动检查新版本。`;
    const notice=document.createElement('p');
    notice.id='pilotProviderNotice';
    notice.textContent=productFreshness().message;
    notice.hidden=!notice.textContent;
    const prior=pcButton('查看 '+last.slice(5).replace('-','/')+' 盘中数据',()=>{
      if(!prior.isConnected||host.classList.contains('hidden')||historyPinned||selection||
         store.operating_window.end_date!==last||last>=pilotToday||last<pilotStart)return;
      if(protectedView())return showToast('请先关闭当前详情或编辑窗口。');
      if(offsetDate(pilotToday,-1)===last)return applyDatePreset('yesterday');
      $('customStartInput').value=$('customEndInput').value=last;
      applyCustomDateRange();
    },'mx-secondary');
    prior.id='pilotRecentDay';
    const check=pcButton('检查新版本',async()=>{
      if(!check.isConnected||host.classList.contains('hidden')||check.disabled)return;
      check.disabled=true;
      check.textContent='正在检查…';
      try{await followLatest();}
      finally{check.disabled=false;check.textContent='检查新版本';}
    },'mx-primary');
    check.id='pilotCheckDay';
    check.title='只读取测试服已发布的版本，不会重复采集。';
    actions.append(check,prior);
    const card=document.createElement('div');
    card.className='mx-rollover';card.append(title,hint,notice,actions);host.replaceChildren(card);
  }

  function loadActive() {
    if (!store) return;
    if(focusScope&&['sync','rules'].includes(state.activeTab))return switchTab('adsdata','matrix');
    if(todayCost&&!todayCost.current())clearTodayCost();
    navigation?.(state.activeTab);
    publishContext();
    ongoing.get('point')?.controller.abort();
    const reportTabs = ['overview', 'daily', 'adsdata'];
    // Report panels remain mounted below the directory. Keep the underlying
    // scope current so "返回原页" cannot reveal stale cards after rollover.
    if (pgMode && $('vp-directory') && !reportTabs.includes(state.activeTab)) return;
    const outOfRange = !hasCoverage();
    const showEmpty = outOfRange && reportTabs.includes(state.activeTab);
    if (pgMode && showEmpty) {
      const waiting=!historyPinned && state.dateEnd===pilotToday && state.dateStart>=pilotStart &&
        store.operating_window?.end_date===offsetDate(pilotToday,-1);
      if(directed&&!historyPinned&&state.dateEnd===pilotToday&&state.dateStart>=pilotStart&&
          store.operating_window?.end_date<pilotToday)awaitingFirstRelease();
      else text('pilotEmptyRange',waiting?
        `美西 ${pilotToday} 的首批商品数据待接收。页面会短时重试，也可点击「查看最新」。`:
        (state.datePreset==='annual'?'近一年需连续 365 个已结美西日。':'')+
        `当前版本未覆盖所选日期。可用范围 ${pilotStart} 至 ${store.operating_window?.end_date ?? pilotToday}（美西），请调整区间或切换版本。`);
    }
    $('pilotEmptyRange').classList.toggle('hidden', !showEmpty);
    document.documentElement.toggleAttribute('data-pilot-empty-range', showEmpty);
    if(isReview(state.activeTab)){
      const panel=$('tab-'+state.activeTab);
      if(!window.PilotV6Sync?.review){
        panel.textContent='广告复盘暂未就绪，请刷新后重试。';
        return;
      }
      const context=releaseContext();
      if(state.activeTab==='ad-timeline' && executionLanding)context.executionOnly=true;
      return window.PilotV6Sync.review(panel,context);
    }
    if (outOfRange) {
      for (const name of ['overview', 'category', 'actions', 'daily', 'matrix', 'terms', 'campaigns']) ongoing.get(name)?.controller.abort();
      if (state.editingTarget) closeAsinDrawer();
      if (showEmpty) return;
    }
    if (state.activeTab === 'overview') return loadOverview(Date.now() - overviewAt >= 30000 || overviewPanels.size < 2);
    if (state.activeTab === 'daily') return loadDaily();
    if (state.activeTab === 'rules') return loadRules().catch(error => showToast(error.message));
    if (state.activeTab === 'sync') return loadSync();
    text('adsWindowBadge', `${state.dateStart} - ${state.dateEnd}`);
    if (state.adsSubTab === 'searchterms') return loadTerms();
    if (state.adsSubTab === 'campaigns') return loadCampaigns();
    if (!columnPreference) readColumns().catch(error => showToast(error.message));
    if (!pgMode && !savedRules) loadRules().then(() => { if (matrix && state.adsSubTab === 'matrix') renderParentMatrix(); }).catch(error => showToast(error.message));
    return loadMatrix();
  }

  function prepareShell() {
    for (const id of ['actionCenterList', 'categoryContributionBody', 'dailyAnomaliesList', 'syncLogBody', 'dailyKpiGrid']) {
      $(id).replaceChildren();
    }
    for (const id of ['sidebarLingxingStatus', 'sidebarXiyouStatus', 'sidebarLastSync', 'headerLastSync', 'dailyDateBadge',
      'dailyAnomalyCount', 'syncXyTotal', 'syncXyLive', 'syncXyCache', 'syncXyHitRate', 'syncXyQuota', 'navAuditBadge',
      'navBadgeAds', 'subTabStBadge']) text(id, '—');
    text('syncScheduleText', '等待同步状态');
    text('syncSnapshotText', '等待库存快照状态');
    text('syncStoreText', pgMode ? '等待读取店铺' : '等待读取试点店铺');
    text('actionCenterDescription', pgMode ? '仅展示当前版本有巡检依据的待办' : '按已发布的 FBA 库存、广告与搜索词数据巡检');
    const input=document.querySelector('#mcpInput, #mcpQueryInput, input[placeholder*="自然语言"]');
    if(input) input.placeholder=pgMode ? '问所选期间的销售、广告花费或三率' : '问销售、广告、库存或关键词';
    text('categoryContributionDescription', pgMode ? '销售和广告取相同范围，按当前父体分类汇总' : '广告花费与 TACOS 按试点子体计算，销售额范围见上方指标口径');
    if (pgMode) prepareReleasedShell();
    text('campaignBudgetHeading', '区间末日预算消耗');
    text('pilotDataWindow', pgMode ? `美西今天 ${pilotToday} · 近 3 天滚动` : `美西今天 ${pilotToday} · 已结数据截至 ${pilotClosed || '待同步'}`);
    $('pilotDataWindow').classList.remove('hidden');
    setCategoryScope([]);
    document.documentElement.setAttribute('data-settlement-off','');
    setupProductFilters();
    if (pgMode) {
      observeCalendar(pilotToday,document.documentElement.dataset.serverTime);
      document.addEventListener('visibilitychange',recheckClock);
      window.addEventListener('pageshow',event => { if (event.persisted) recheckClock(); });
    } else V5Shell.syncClock(document.documentElement.dataset.serverTime);
    $('dailyParentFilter').replaceChildren(new Option(parentLabel, 'ALL'));
    $('parentMatrixBody').replaceChildren();
    $('stTableBody').replaceChildren();
    $('campaignTableBody').replaceChildren();
    const signOut = document.createElement('button');
    signOut.type = 'button';
    signOut.className = 'text-slate-400 hover:text-white text-[11px] font-medium';
    signOut.textContent = '退出登录';
    signOut.onclick = async () => {
      try {
        await request(`${api}/auth/logout`, {}, {method: 'POST'});
        location.replace('/login');
      } catch (error) { showToast(error.message); }
    };
    $('sidebarLastSync').after(signOut);
    $('storeSelector').options[0].textContent = pgMode ? '读取店铺…' : '读取试点店铺…';
    $('editRole').add(new Option('常规变体', '常规变体'));
    $('mcpChatBody').firstElementChild.textContent = pgMode
      ? '按当前店铺、版本、日期与品类查询领星产品表现。可查看销售额、订单、广告花费和三率的计算依据。'
      : '可查询已发布的领星库存、广告与搜索词，以及西柚的 ABA 和关键词排名。';
  }

  function prepareReleasedShell() {
    setupReviewNavigation();
    // The original overlay owns visual closing. Clear the request identity
    // too, so a delayed read cannot reopen a draft for a previously closed ASIN.
    const dismiss=()=>dismissDetail();
    $('asinDrawerOverlay').addEventListener?.('click',dismiss);
    $('asinDrawer').querySelector?.('[onclick="closeAsinDrawer()"]')?.addEventListener('click',dismiss);
    $('asinDrawer').addEventListener?.('keydown',event=>{
      if(event.key!=='Escape' || event.isComposing)return;
      event.preventDefault();event.stopPropagation();
      if($('mxCoreEditor'))$('mxCoreEditor').querySelector('[data-action=cancel]').click();
      else dismiss();
    });
    document.title = '锐一 AI · 广告运营工作台';
    text('sidebarVersion', '领星产品表现 · V6');
    text('sidebarCacheNote', '');
    text('openMcpBtn', '✦ 经营问数');
    text('activeModelBadge', focusScope?'':'正在读取问数状态…');
    text('mcpTitle', '✦ 经营问数');
    text('mcpProviderHeader', focusScope?'':'正在读取问数状态…');
    text('mcpSourceNote', '领星产品表现 · 美西业务日');
    text('mcpQuickLabel', '常用问题');
    text('mcpProviderHint', '按当前筛选查询');
    const tips = {volume:'销售订单数 · order_items', units:'销售件数 · volume', sales:'销售额 · amount',
      spend:'广告花费 · spend', adSales:'广告销售额 · ad_sales_amount', acos:'广告花费 ÷ 广告销售额 × 100%',
      tacos:'广告花费 ÷ 同范围销售额 × 100%', roas:'广告销售额 ÷ 广告花费'};
    for (const m of LX_METRICS) {
      if (tips[m.key]) m.tip = tips[m.key];
      if (m.key === 'tacos') m.label = 'TACOS';
    }
    if ($('subtab-matrix')?.querySelector) {
      setupMatrixPanel($('subtab-matrix'));
      window.renderParentMatrix=renderPgMatrix;
    }
    text('dailyDetailExport', '子体明细 CSV');
    text('dailyTacosLabel', 'TACOS');
    text('dailyScopeHelp', '按美西业务日统计，点击表格中的 ACOS、ROAS 或 TACOS 查看当期依据。');
    text('dailyAnomalyHelp', '仅展示当前版本有回执的异动。');
    text('headerBasisTitle', '取数口径 · 美西时间');
    text('headerBasisInfo', '领星产品表现按子 ASIN 和美西业务日统计。点击指标卡的 i，可核对来源、金额、公式和采集时刻。');
    text('headerBasisExtra', '采集时间记录本地收到回执的时刻。领星源端更新时间缺失时显示 —。');
    text('provisionalText', '盘中数据尚未日结');
    text('dailyBriefLabel', '复制当前日报摘要');
    text('trendHint', '点击卡片叠加曲线，最多选 4 项。点 i 查看口径，点曲线查看当日数据。');
    $('pilotMetricBasis').addEventListener('click', event => {
      if (event.target === $('pilotMetricBasis') && event.clientX < event.target.getBoundingClientRect().left)
        event.target.close();
    });
    if (!window.PilotV6Sync?.refresh) $('btnManualSync').hidden = true;
    if(focusScope){
      document.documentElement.setAttribute('data-ruiyi-focus','');
      document.title='锐一 AI · '+focusLabel;
      text('sidebarVersion',focusLabel+' · 领星产品表现');
      text('sidebarLingxingStatus','试点商品');
      text('sidebarXiyouStatus','按子体查看排名');
      text('sidebarLastSync','仅展示试点范围');
      text('headerLastSync',focusLabel+' · '+focusScope.children.length+' 个子体');
      $('headerLastSync').setAttribute('data-focus-label','');
      text('headerBasisInfo','当前查询、经营指标与导出限于试点商品，按美西业务日核对父子体归属。');
      text('headerBasisExtra','试点父体　'+focusScope.parents.join('、'));
      for(const node of document.querySelectorAll(
        '.nav-btn[data-tab="rules"],.nav-btn[data-tab="sync"],#openMcpBtn,#activeModelBadge,#btnManualSync,#editCategories,'+
        '[onclick*="askMcp"],[onclick*="toggleMcp"],[onclick*="rules"],[onclick*="sync"]')){
        node.hidden=true;
        // The original tab switcher replaces nav classes, including hidden.
        node.style.setProperty('display','none','important');
      }
    }
  }

  function selectInitialView(freezePreset=false) {
    const query = new URLSearchParams(location.search);
    const views = {overview: ['overview'], daily: ['daily'], 'asin-matrix': ['adsdata', 'matrix'], searchterms: ['adsdata', 'searchterms'],
      'search-terms': ['adsdata', 'searchterms'], campaigns: ['adsdata', 'campaigns'], rules: ['rules'], sync: ['sync'], ask: ['overview']};
    const view = query.get('view');
    const active = Object.hasOwn(views, view) ? views[view] : views.overview;
    if (view==='daily' && directed && focusScope) {
      const parents=query.getAll('parent_asin'), owner=parents.length?parents[0]:'ALL';
      if(parents.length>1 || !inScopeDailyParent(owner)){
        switchTab('adsdata','matrix');
        return showToast('日报父体无效，请从试点商品矩阵重新选择。');
      }
      state.dailyParent=owner;
      if(!query.has('category'))state.globalCategory=$('globalCategoryFilter').value='ALL';
    }
    const category = query.get('category');
    if (Array.from($('globalCategoryFilter').options).some(option => option.value === category)) {
      state.globalCategory = category;
      $('globalCategoryFilter').value = category;
    }
    // Shop-wide review links intentionally omit the product search. Restoring
    // such a history entry must not reset the underlying matrix search.
    if (!isReview(view) && (view==='asin-matrix' || query.has('search') || !pgMode)) {
      state.search = query.get('search') ?? '';
      $('asinSearchInput').value = state.search;
    }
    if (query.get('pending_only') === 'true') {
      populateProducts('termProduct','pilot');
      $('termPending').checked = true;
    }
    const start = query.get('start_date');
    const end = query.get('end_date');
    const windows = V5Shell.windows(pilotStart,pilotToday,pilotClosed);
    if (pgMode && Object.hasOwn(windows,query.get('preset'))) {
      applyDatePreset(query.get('preset'),false);
    } else if (validDay(start) && validDay(end) && start <= end) {
      // An explicit evidence interval stays absolute, even when it happens to
      // match today's preset when the link is first opened.
      state.datePreset = pgMode ? 'custom' : V5Shell.preset(windows,start,end,query.get('preset'));
      state.dateStart = start;
      state.dateEnd = end;
      state.days = Math.round((new Date(end) - new Date(start)) / 86400000) + 1;
      document.querySelectorAll('#lxDatePresets button').forEach(button => button.classList.toggle('active', button.dataset.preset === state.datePreset));
      updateDateDisplayUI();
    }
    // Anchor a pinned preset before the first navigation creates a data request.
    // Explicit start/end dates were already classified as custom above.
    if(freezePreset)holdPeriod(true);
    if(pgMode) {
      const legacyPanel = view==='sync' && query.get('panel');
      if(focusScope&&['sync','rules','ask'].includes(view)&&!['execution','terms'].includes(legacyPanel))
        return switchTab('adsdata','matrix');
      if(focusScope&&isReview(view)&&(query.has('child_asin')||query.has('parent_asin'))){
        const child=query.get('child_asin'),parent=query.get('parent_asin');
        switchTab('adsdata','matrix');
        return openProducts(child||parent,view==='term-insights'?'terms':'campaigns',false,
          child?{level:'child',boundParent:parent||undefined}:{level:'parent'});
      }
      if(view==='ad-timeline'||legacyPanel==='execution')return openReview('ad-timeline',query.get('panel'));
      if(focusScope&&view==='campaigns'&&!query.has('child_asin')&&!query.has('parent_asin'))return openReview('ad-timeline');
      if(view==='term-insights'||legacyPanel==='terms'||
        (['searchterms','search-terms'].includes(view)&&!query.has('child_asin')&&!query.has('parent_asin')))
        return openReview('term-insights');
    }
    if (pgMode && view==='products') {
      const old = location.hash.match(/^#product\/([A-Z0-9]{10})\/(terms|campaigns|core)$/i);
      const child=query.get('child_asin'), parent=query.get('parent_asin');
      if (old || child || parent) switchTab('adsdata','matrix');
      openProducts(child || parent || old?.[1]?.toUpperCase() || '',old?.[2] || 'campaigns',query.get('core')==='1',
        child ? {level:'child',boundParent:parent || undefined} : parent ? {level:'parent'} : {}); return;
    }
    if (['searchterms','search-terms','campaigns'].includes(view)) {
      const product = query.get('child_asin') || query.get('parent_asin') || '';
      if(pgMode && product) switchTab('adsdata','matrix');
      openProducts(product,view==='campaigns'?'campaigns':'terms',query.get('core')==='1',
        query.get('child_asin') ? {level:'child',boundParent:query.get('parent_asin') || undefined} :
          query.get('parent_asin') ? {level:'parent'} : {}); return;
    }
    switchTab(...active);
    if (!focusScope&&(query.get('view') === 'ask' || query.get('panel') === '1')) toggleMcp(true);
    const childAsin = query.get('detail');
    if (/^[A-Z0-9]{10}$/.test(childAsin ?? '')) openDetail(null, childAsin);
  }

  function setupDates(keepSelection = false) {
    const windows = V5Shell.windows(pilotStart, pilotToday, pilotClosed);
    for (const [key, [start, end]] of Object.entries(windows)) {
      DATE_PRESETS[key] = {...DATE_PRESETS[key], start, end, days: Math.round((new Date(end) - new Date(start)) / 86400000) + 1,
        scale: 1, realtime: false};
    }
    if (keepSelection) {
      if (!Object.hasOwn(windows,state.datePreset)) return;
      const [start,end] = windows[state.datePreset];
      if (start === state.dateStart && end === state.dateEnd) return;
      const editing = $('customDatePopover')?.classList.contains('hidden') === false;
      const draft = editing && [$('customStartInput').value,$('customEndInput').value];
      applyDatePreset(state.datePreset,false);
      if (editing) [$('customStartInput').value,$('customEndInput').value] = draft;
      return;
    }
    if (!pgMode || windows['30d'][0] >= pilotStart) return applyDatePreset('30d', false);
    if (windows['7d'][0] >= pilotStart) return applyDatePreset('7d', false);
    if (!pilotClosed) return applyDatePreset('today', false);
    state.datePreset = 'custom';
    state.dateStart = pilotStart;
    state.dateEnd = pilotClosed;
    state.days = (Date.parse(state.dateEnd) - Date.parse(state.dateStart)) / 86400000 + 1;
    state.realtime = false;
    document.querySelectorAll('#lxDatePresets button').forEach(b => b.classList.toggle('active', b.dataset.preset === 'custom'));
    updateDateDisplayUI();
  }

  async function start() {
    prepareShell();
    setupDates();
    document.documentElement.setAttribute('data-pilot-shell-ready', '');
    try {
      const pin = pgMode ? {release_id: document.documentElement.dataset.v6Release} : {};
      if(directed){
        const ids=new URLSearchParams(location.search).getAll('release_id');
        if(historyPinned ? ids.length!==1||ids[0]!==pin.release_id : ids.length)
          throw Error('链接与商品版本不匹配，请重新打开。');
      }
      const boot=pgMode ? window.PilotInitialRead?.() : null;
      fastDocument=Boolean(boot);
      firstRead=boot;
      const [scope,identity]=boot?[{data:boot.scope},{data:{user:boot.user}}]:
        await Promise.all([request(`${api}/stores`,pin),request(`${api}/auth/me`)]);
      if(!validFocusStore(scope.data,scope.data?.stores?.[0]))throw Error('无法核实四父体定向版本，请刷新页面。');
      store = scope.data.stores[0];
      if (!store) throw new Error(pgMode ? '暂无可用店铺' : '暂无已发布的试点店铺');
      if (pgMode) {
        store = {...store, release_id:store.release_id ?? scope.data.release_id, stage:store.stage ?? scope.data.stage};
        if (!Number.isSafeInteger(store.release_id) || store.release_id < 1 ||
            (pin.release_id && String(store.release_id) !== pin.release_id) || !['verified','preview'].includes(store.stage))
          throw new Error('发布版本信息不完整，请重新加载');
        observeCalendar(scope.data.today,scope.data.server_time);
        paintCalendar(false);
      }
      setCategoryScope(store.categories || []);
      role = identity.data.user?.role;
      if (pgMode) {
        $('editCategories').hidden=!!focusScope||!canOperate();
        document.documentElement.dataset.pilotRole = role || 'viewer';
        if (role !== 'admin') {
          document.querySelectorAll('#tab-rules .grid input,#tab-rules .grid select').forEach(el=>el.disabled=true);
          const label=document.querySelector('.nav-btn[data-tab="rules"] > span:last-child');
          if (label && label.textContent.trim()==='可调参') label.textContent='只读';
        }
      }
      text('pilotIdentity', `${identity.data.user?.user_id ?? '未登录'} · ${{viewer:'只读',operator:'运营',admin:'管理员'}[role] ?? '本地预览'}`);
      const activeOption = $('storeSelector').options[0];
      activeOption.value = store.store_id;
      activeOption.textContent = `🇺🇸 ${store.store_id} · 美国站`;
      $('btnManualSync').disabled = !!focusScope||role !== 'admin';
      for (const input of ['editTargetAcos', 'editReturnRate', 'editRole']) $(input).disabled = role === 'viewer';
      const ruleSave = document.querySelector('[onclick="saveRules()"]');
      if (ruleSave) ruleSave.disabled = role !== 'admin';
      const profileSave = document.querySelector('[onclick="saveAsinOverride()"]');
      if (profileSave) {
        profileSave.disabled = role === 'viewer';
        profileSave.textContent = '保存单品参数';
      }
      if(!focusScope){
        updateModelKey=V5Shell.modelKeyControls($('ruleModelKey'),runtime=>{
          modelStatusRequest++;
          paintModelStatus(runtime);paintRuleModelNote(runtime);
          $('modelKeyInput').placeholder='已配置 · 输入新密钥可替换';
        });
        $('ruleModelTest').onclick=testModel;
      }
      selectInitialView(historyPinned);
      document.documentElement.setAttribute('data-pilot-ready', '');
      if(directed&&sameDayPoll===undefined)sameDayPoll=setInterval(pollPublished,300000);
      if(pgMode && scope.data.today && store.operating_window?.end_date<pilotToday)
        waitForHead(0,'今日待接收');
      if(focusScope)return;
      const secondary=()=>{
        loadModelStatus();
        if (state.activeTab !== 'sync') loadSync();
      };
      const initial=fastDocument && ongoing.get(state.activeTab==='adsdata'?'matrix':'overview');
      if(initial && ['adsdata','overview'].includes(state.activeTab)){
        // Keep background probes out of the first row's download. Still
        // run promptly on a slow/erroring view or rapid navigation.
        let timer;
        const start=()=>{
          if(timer===null)return;
          clearTimeout(timer);
          timer=null;
          secondary();
        };
        timer=setTimeout(start,2200);
        initial.pending.then(()=>requestAnimationFrame(start),start);
      }else secondary();
      const first = matrix?.parents?.[0];
      const child = first?.children?.find(item => item.inventory_detail?.listing_active !== false);
      const examples = pgMode ? ['所选区间的销售额、订单和件数是多少？', '查看广告花费与广告销售额',
        '核对 ACOS、TACOS 和 ROAS 的分子与分母', '广告花费占总销售额的比例是多少？'] :
        ['查询所选区间的店铺销售额、广告花费和 ACOS',
        first ? `核对父体 ${first.parent_asin} 的广告归因` : '查询店铺汇总',
        child ? `核对 ${child.child_asin} 的 FBA DOS 与自然订单` : '查询店铺广告归因销售额',
        child ? `查询 ${child.child_asin} 已绑定核心词的排名` : '查询店铺销售额'];
      document.querySelectorAll('.mcp-quick').forEach((button, index) => {
        button.dataset.q = examples[index];
        button.textContent = `${index + 1}. ${examples[index]}`;
      });
    } catch (error) {
      const note=$('pilotBootStatus');
      note.textContent=error.message+' ';
      const retry=document.createElement('button'); retry.className='underline'; retry.textContent='重新加载';
      retry.onclick=()=>location.reload(); note.append(retry);
    }
  }

  return {start, openProducts, openReview, verifyFocus, filterMatrix, hasCoverage, addThumbnail, rowLinks, loadActive, loadOverview, openMetricBasis, loadDaily, copyBrief, parents, matrixPeriod, saveColumns,
    loadTerms, enrichTerms, markTerms, exportTerms, loadCampaigns, exportMatrix, exportDaily, releaseContext, applyRelease, syncCalendar,
    beginSelection, followLatest,
    openDetail, refreshRanks, saveProfile, saveRules, backfill, ask, loadModelStatus};
})();

if (typeof window !== 'undefined') window.PilotV5 = PilotV5;
PilotV5.start();
