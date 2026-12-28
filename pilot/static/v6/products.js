/* Published product directory and advertising evidence, mounted in the V5 workbench. */
(() => {
  'use strict';
  const el = (tag, cls, ...children) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    node.append(...children.flat().filter(x => x !== null && x !== undefined && x !== false));
    return node;
  };
  const div = (cls, ...xs) => el('div', cls, ...xs);
  const row = (...xs) => div('vp-row', ...xs);
  const space = () => div('vp-spacer');
  const sub = (...xs) => div('vp-sub', ...xs);
  const strong = (...xs) => el('strong', '', ...xs);
  const note = (...xs) => div('vp-note', ...xs);
  const chip = (value, cls = '') => el('span', 'vp-chip ' + cls, value);
  const action = (label, fn, cls = '') => {
    const b = el('button', cls, label);
    b.type = 'button';
    b.addEventListener('click', fn);
    return b;
  };
  const mark = (key, node) => {
    node.setAttribute('data-vp', key);
    return node;
  };
  const link = (label, fn) => action(label, fn, 'vp-link');
  const tab = (label, active, fn) => {
    const b = action(label, fn, active ? 'vp-on' : '');
    b.setAttribute('aria-pressed', String(active));
    return b;
  };
  const selector = (label, choices, value, onChange) => {
    const node = el('select', '');
    node.setAttribute('aria-label', label);
    for (const [key, name] of choices) node.add(new Option(name, key));
    node.value = value;
    node.onchange = () => onChange(node.value);
    return node;
  };
  const search = (label, value, run) => {
    const input = el('input');
    input.type = 'search';
    input.maxLength = 160;
    input.value = value || '';
    input.placeholder = label;
    input.setAttribute('aria-label', label);
    const b = el('button', '', '搜索');
    b.type = 'submit';
    const form = el('form', 'vp-search', input, b);
    form.onsubmit = e => { e.preventDefault(); run(input.value.trim()); };
    input.onsearch = () => { if (!input.value && value) run(''); };
    return form;
  };
  const empty = text => div('vp-empty', text);
  const fmt = new Intl.NumberFormat('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const whole = new Intl.NumberFormat('en-US');
  const present = x => x !== '' && x != null && Number.isFinite(Number(x));
  const num = x => present(x) ? whole.format(x) : '—';
  const money = x => present(x) ? '$' + fmt.format(x) : '—';
  // V6 returns decimal strings. Divide and round once in integer cents without a binary float.
  function productCpc(p) {
    const values = p.values || {};
    if (Object.hasOwn(p.display || {}, 'cpc')) return money(p.display.cpc);
    if (Object.hasOwn(values, 'cpc')) return money(values.cpc);
    const amount = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(values.spend));
    const clicks = /^(\d+)(?:\.0+)?$/.exec(String(values.clicks));
    if (!amount || !clicks || !BigInt(clicks[1])) return '—';
    const fraction = amount[3] || '';
    const denominator = BigInt(clicks[1]) * 10n ** BigInt(fraction.length);
    const cents = (200n * BigInt(amount[2] + fraction) + denominator) / (2n * denominator);
    return (cents ? amount[1] : '') + '$' + whole.format(cents / 100n) + '.' + String(cents % 100n).padStart(2, '0');
  }
  const channels = p => mark('channel-costs', div('vp-costs',
    sub('SP ', money(p.values?.ads_sp_cost), ' · SD ', money(p.values?.ads_sd_cost)),
    sub('SB 分摊 ', money(p.values?.shared_ads_sb_cost), ' · SBV 分摊 ', money(p.values?.shared_ads_sbv_cost))));
  const rate = (m, key) => present(m?.display?.[key])
    ? fmt.format(m.display[key]) + (key === 'roas' ? '' : '%') : '—';
  const md = d => d ? String(d).slice(5, 10).replace('-', '/') : '—';
  const time = t => t ? String(t).replace('T', ' ').slice(0, 19) : '时间未知';
  const stateName = s => ({enabled: '已启用', paused: '已暂停', archived: '已归档',
    active: '启用', disabled: '停用'}[String(s).toLowerCase()] || s || '状态待核');
  const categories = {shower: '淋浴花洒', faucet: '面盆水龙头', tub: '浴缸龙头', unclassified: '待分类', mixed: '跨品类'};
  const statuses = {intraday_only: '仅有盘中回执', ready: '已取得回执', no_record: '无匹配记录', partial: '部分回执', missing: '缺少回执',
    unavailable: '暂无回执', empty: '空回执', unsupported: '暂不支持', conflict: '批次冲突', unverified: '待核验',
    incomplete: '分页不完整', captured: '已采集', unprojected: '尚未核完明细', quarantine: '待复核'};
  const status = x => statuses[x] || x || '待核验';
  const size = 25;

  function table(headers, rows, message = '此范围暂无匹配记录') {
    if (!rows.length) return empty(message);
    const head = el('tr', '', headers.map(x => el('th', '', x)));
    const body = el('tbody', '', rows.map(cells => Array.isArray(cells)
      ? el('tr', '', cells.map(x => el('td', '', x ?? '—'))) : cells));
    return div('vp-scroll', el('table', '', el('thead', '', head), body));
  }

  function pager(data, turn, emptyLabel) {
    const n = Math.max(1, Math.ceil(data.total / data.page_size));
    const previous = mark('prev', action('上一页', () => turn(data.page - 1)));
    const next = mark('next', action('下一页', () => turn(data.page + 1)));
    previous.disabled = data.page <= 1;
    next.disabled = data.page >= n;
    const count=!data.total&&emptyLabel?emptyLabel:'共 ' + num(data.total) + ' 条';
    return div('vp-pager', count, space(), previous, data.page + ' / ' + n, next);
  }

  let ctx, main, host, focusOrigin, savedScroll, modal, rootState;
  const loading = new Map();
  const frames = [];
  const range = () => ctx.start_date + ' 至 ' + ctx.end_date + ' · 美西';
  const lane = () => ctx.stage === 'preview' ? '预览版' : '发布版';
  const isAsin = s => /^[A-Z0-9]{10}$/.test(s || '');
  const trial=()=>window.RuiyiFocus?.enabled===true;
  function trialLevel(asin) {
    const {parents,children}=window.RuiyiFocus;
    if(!isAsin(asin)||!Array.isArray(parents)||!Array.isArray(children))return null;
    const isParent=parents.includes(asin),isChild=children.includes(asin);
    return isParent===isChild?null:isParent?'parent':'child';
  }
  const allowed=(asin,level)=>{
    const actual=trialLevel(asin);
    return actual!==null&&(level==null||level===''||level===actual);
  };
  const denied=()=>Object.assign(Error('此记录未能核实为试点商品独占范围，请返回并选择其他广告组。'),
    {name:'FocusDenied'});
  function checkTrial(path,args) {
    if(!trial())return;
    if(path==='ads/focus-group-hours'||path==='ads/focus-group-observations'){
      const {iso,id}=window.PilotTermReport.figures;
      const {parent_asin:p,child_asin:c,category}=args;
      if(window.RuiyiFocus.release_kind!=='focus'||args.ad_type!=='SP'||
          !iso(args.start_date)||args.end_date!==args.start_date||
          args.start_date<ctx.start_date||args.end_date>ctx.end_date||
          ![args.profile_id,args.campaign_id,args.ad_group_id].every(id)||
          (!c&&!p)||p&&!allowed(p,'parent')||c&&!allowed(c,'child')||
          p&&c&&window.RuiyiFocus.pairs&&!window.RuiyiFocus.pairs[p]?.includes(c)||
          !['ALL','unclassified','shower','faucet','tub'].includes(category))throw denied();
      return;
    }
    if(path==='products/channels'||path==='products/coverage'){
      if(window.RuiyiFocus.release_kind!=='focus'||(!args.parent_asin&&!args.child_asin)||
          args.parent_asin&&!allowed(args.parent_asin,'parent')||args.child_asin&&!allowed(args.child_asin,'child'))throw denied();
      return;
    }
    if(['ads/focus-settings','ads/focus-target-days','ads/campaign-budget-days'].includes(path)&&
      (window.RuiyiFocus.release_kind!=='focus'||!args.campaign_id))throw denied();
    if(path==='ads/focus-target-days'&&(!args.ad_group_id||!args.target_id||
      !['keyword','target'].includes(args.kind)||!args.settings_evidence_id))throw denied();
    if(['products','ads/product-performance-evidence','ads/product-terms','ads/campaigns','ads/groups',
      'ads/focus-settings','ads/focus-target-days','ads/campaign-budget-days'].includes(path)){
      if(!args.child_asin&&!args.parent_asin||args.child_asin&&!allowed(args.child_asin,'child')||
          args.parent_asin&&!allowed(args.parent_asin,'parent')||path!=='products'&&args.ad_type!=='SP')throw denied();
      return;
    }
    const exact=v=>typeof v==='string'&&/^[1-9]\d{0,30}$/.test(v);
    const mcp=path==='ads/execution-evidence'||path==='ads/mcp-terms';
    if(path==='ads/negative-days'&&window.RuiyiFocus.release_kind!=='focus')throw denied();
    if(!mcp&&!['ads/timeline','ads/group','ads/terms','ads/term-days','ads/negatives','ads/negative-days'].includes(path)||
       args.ad_type!=='SP'||!exact(args.campaign_id)||!exact(mcp?args.group_id:args.ad_group_id))throw denied();
  }
  const parent = () => isAsin(ctx.parent_asin) ? ctx.parent_asin : undefined;

  function prune() {
    for (const [slot, ctl] of loading) if (!slot.isConnected) {
      ctl.abort();
      loading.delete(slot);
    }
  }

  const spProductReport='/pb/openapi/newad/spProductAdReports';
  const liveProduct=r=>r.endpoint===spProductReport&&r.scope_id&&r.batch_id&&
    ['captured','empty'].includes(r.state)&&r.reason==='intraday_as_of_release';

  // Product and group spend use different grains. Reject both a broader and
  // a narrower response, even if its release and date happen to match.
  function verifyAdPage(path, params, data, previous) {
    const m=data.meta, group=path==='ads/groups';
    const page=params.page??1, length=params.page_size??50;
    const summary=!group && !!params.summary_only && !params.search?.trim() &&
      !!(params.child_asin||params.parent_asin);
    const same=(a,b,k)=>(a[k]??null)===(b[k]??null);
    if(!m || m.level!==(group?'groups':'campaigns') || m.timezone!=='America/Los_Angeles' ||
        m.currency!=='USD' || !m.published_at || m.window!==(params.window??7) ||
        m.ad_type!==(params.ad_type||'ALL') || m.category!==(params.category||'ALL') ||
        m.unassigned!==!!params.unassigned || m.metric_scope!==(params.metric_scope||'complete') ||
        m.coverage_status!==(params.coverage_status||'ALL') || m.summary_only!==summary ||
        ['child_asin','parent_asin','campaign_id','ad_group_id','profile_id'].some(k=>!same(m,params,k))) {
      throw Error('商品归属或品类与所选范围不一致，或广告归因窗已变更，已停止展示');
    }
    const coverage=data.coverage;
    if (!Number.isSafeInteger(data.total) || data.total<0 || data.page!==page || data.page_size!==length ||
        !Array.isArray(data.items) || data.items.length!==Math.max(0,Math.min(length,data.total-(page-1)*length)) ||
        !Array.isArray(coverage?.profiles) || !Array.isArray(coverage.settings) || !Array.isArray(coverage.reports) ||
        Object.hasOwn(m,'membership_digest') && !/^[a-f0-9]{64}$/.test(m.membership_digest))
      throw Error('广告列表分页或回执不完整，请重新筛选');
    const live=new Map();
    for(const r of coverage.reports)if(liveProduct(r)){
      if(live.has(r.profile_id)||r.day!==m.published_at.slice(0,10)||r.day<m.start_date||r.day>m.end_date)
        throw Error('盘中推广商品回执的日期与当前版本不符，请重新查询');
      live.set(r.profile_id,r);
    }
    const ids=new Set();
    for(const ad of data.items) {
      const key=[ad.profile_id,ad.ad_type,ad.campaign_id,ad.ad_group_id].join('/');
      if(ids.has(key) || !ad.profile_id || !ad.campaign_id || group!==!!ad.ad_group_id ||
          !['SP','SB','SD'].includes(ad.ad_type) || m.ad_type!=='ALL' && ad.ad_type!==m.ad_type ||
          ['profile_id','campaign_id','ad_group_id'].some(k=>m[k] && !same(m,ad,k)) ||
          m.coverage_status!=='ALL' && ad.coverage_status!==m.coverage_status ||
          m.child_asin && (ad.child_asins?.length!==1 || ad.child_asins[0]!==m.child_asin) ||
          m.parent_asin && (ad.parent_asins?.length!==1 || ad.parent_asins[0]!==m.parent_asin) ||
          m.unassigned && ad.parent_asins?.length)
        throw Error('广告记录与当前商品或广告组不一致，请重新筛选');
      const report=ad.ad_type==='SP'&&live.get(ad.profile_id),c=ad.product_coverage;
      if(report||c?.intraday_days||c?.intraday_empty_days){
        if(!report||c?.intraday_days!==1||c.intraday_empty_days!==Number(report.state==='empty')||
           !Number.isSafeInteger(c.available_days)||c.available_days<1||c.available_days>c.requested_days||
           !Number.isSafeInteger(c.empty_days)||c.empty_days<c.intraday_empty_days||c.empty_days>c.available_days||
           c.requested_days!==(Date.parse(m.end_date)-Date.parse(m.start_date))/86400000+1||
           ad.metrics!=null||ad.coverage_status!==(ad.observed_metrics?'PARTIAL':'NO_MATCH'))
          throw Error('盘中金额与推广商品回执不符，请重新查询');
      }
      ids.add(key);
    }
    // Older deployments have only the release cutoff and the receipt manifest.
    // A digest appearing or disappearing partway through is also a scope change.
    if(previous && (data.total!==previous.total || m.published_at!==previous.meta.published_at ||
        budgetColumn(data)!==budgetColumn(previous) ||
        m.membership_digest!==previous.meta.membership_digest ||
        JSON.stringify(coverage)!==JSON.stringify(previous.coverage)))
      throw Error('分页期间商品归属或广告回执已变化，请重新筛选');
  }

  async function get(path, args, signal, previous) {
    checkTrial(path,args);
    const pin = ctx;
    if (!pin.store_id || !Number.isSafeInteger(pin.release_id) || !pin.start_date || !pin.end_date) {
      throw new Error('请先选择已发布的店铺和日期');
    }
    const query = new URLSearchParams();
    const params = {start_date: pin.start_date, end_date: pin.end_date, ...args,
      store_id: pin.store_id, release_id: pin.release_id};
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== null && value !== '') query.set(key, String(value));
    }
    const res = await fetch('/api/v2/' + path + '?' + query, {signal, cache: 'no-store', credentials: 'same-origin'});
    if(trial()&&[403,404].includes(res.status))throw denied();
    if (!res.ok) throw new Error(({401: '会话已过期，请重新登录', 403: '没有此店铺的读取权限',
      409: '当前版本不含所选日期或回执已变化，请重新选择日期', 422: '请检查日期、账号和筛选条件'})[res.status]
      || '广告或商品数据暂时无法读取');
    const data = await res.json();
    if(trial())window.PilotV5?.verifyFocus?.(data);
    const meta = data.meta || data;
    if (meta.release_id !== pin.release_id || (meta.store_id || meta.store) !== pin.store_id ||
        meta.stage !== pin.stage || (meta.start_date || meta.start) !== params.start_date ||
        (meta.end_date || meta.end) !== params.end_date || args.evidence_id && data.evidence_id !== args.evidence_id) {
      throw new Error('版本或日期已变化，已停止展示旧数据');
    }
    if (path === 'ads/campaigns' || path === 'ads/groups')verifyAdPage(path,params,data,previous);
    return data;
  }

  async function fill(slot, read, render) {
    loading.get(slot)?.abort();
    const ctl = new AbortController();
    const valid = () => loading.get(slot) === ctl && slot.isConnected && !ctl.signal.aborted;
    slot.setAttribute('aria-busy', 'true');
    const status=div('vp-progress','正在读取…');
    status.setAttribute('role','status');
    slot.replaceChildren(status);
    prune();
    loading.set(slot, ctl);
    try {
      const data = await read(ctl.signal);
      if (valid()) render(data);
    } catch (e) {
      if (!valid()) return;
      const message = e instanceof TypeError || e instanceof SyntaxError ? '读取失败，请稍后重试' : e.message;
      const alert = empty(message);
      alert.setAttribute('role', 'alert');
      alert.append(action('重试', () => fill(slot, read, render)));
      slot.replaceChildren(alert);
    } finally {
      if (loading.get(slot) === ctl) {
        slot.removeAttribute('aria-busy');
        loading.delete(slot);
      }
    }
  }

  function closeDrawer() {
    if (modal) {
      modal.close();
      modal.remove();
      modal = null;
      frames.length = 0;
      prune();
    }
  }

  function close() {
    closeDrawer();
    if (!host) return;
    host.remove();
    host = null;
    main.classList.remove('vp-active');
    document.documentElement.classList.remove('vp-open');
    main.scrollTop = savedScroll;
    focusOrigin?.focus({preventScroll: true});
    rootState = null;
    prune();
  }

  function matrix() {
    close();
    if (typeof window.switchTab === 'function') window.switchTab('adsdata', 'matrix');
    else document.querySelector('[data-subtab="matrix"]')?.click();
  }

  function picture(item) {
    const box = div('vp-photo', '无图');
    if (typeof item.small_image_url === 'string' && item.small_image_url.startsWith('https://')) {
      const image = el('img');
      image.alt = '';
      image.loading = 'lazy';
      image.referrerPolicy = 'no-referrer';
      image.onerror = () => box.replaceChildren('无图');
      image.src = item.small_image_url;
      box.replaceChildren(image);
    }
    return box;
  }

  const title = p => p.title || p.child_asin || p.parent_asin || '商品信息待补';
  const identity = p => p.child_asin || p.parent_asin;
  const productScope = item => ({parent_asin: item.parent_asin || undefined,
    child_asin: item.child_asin || undefined});
  // These are exact historical links. Case folding is used only for discovery.
  function skuInfo(values, search) {
    const needle = typeof search === 'string' ? search.trim().toLowerCase() : '';
    const exact = [], partial = [], rest = [];
    for (const sku of new Set(Array.isArray(values) ? values : [])) {
      if (typeof sku !== 'string' || !sku.trim()) continue;
      const key = sku.toLowerCase();
      if (needle && key === needle) exact.push(sku);
      else if (needle && key.includes(needle)) partial.push(sku);
      else rest.push(sku);
    }
    const all = [...exact, ...partial, ...rest];
    return {all, hits:exact.length + partial.length, preview:all.slice(0,2).join(' / ')};
  }

  function skuHistory(info, child, first, last) {
    const {all, hits} = info;
    if (!all.length) return null;
    const scope = child ? '子体' : '整款';
    const caption = hits ? 'MSKU 命中 ' + hits + ' / ' + all.length + ' · ' + scope + '金额'
                         : '本期 MSKU · ' + all.length + ' 个';
    const summary = el('summary', '', caption);
    const panel = mark('sku-history', el('details', 'vp-msku' + (hits ? ' vp-msku-hit' : ''), summary));
    // In the matrix a click elsewhere on the parent row expands its children.
    panel.addEventListener('click', event => event.stopPropagation());
    panel.ontoggle = () => {
      if (!panel.open || panel.childNodes.length > 1) return;
      const list = el('ul', '', all.map((sku,i) => el('li', '', i < hits && el('span', '', '命中'), el('code', '', sku))));
      if (all.length > 5) list.tabIndex = 0;
      list.setAttribute('aria-label', '本期关联的全部 MSKU');
      const when = first && first === last ? first + ' 美西日的关联记录，不表示在售状态。' :
        '所选日期内的关联并集，含历史记录。不能据此确认每日归属或在售状态。';
      panel.append(list, el('p', '', when + '金额按' + scope + '统计，未按单个 MSKU 拆分。'));
    };
    return panel;
  }

  const productName = (p, info = skuInfo(p.seller_skus, rootState?.search)) =>
    row(picture(p), div('vp-name', strong(title(p)), sub(identity(p), info.preview ? ' · ' + info.preview : '')));
  function productCell(p) {
    const info = skuInfo(p.seller_skus, rootState?.search);
    return div('vp-product-label',productName(p, info),
      (info.all.length>1||info.hits) ? skuHistory(info,Boolean(p.child_asin),ctx.start_date,ctx.end_date):null);
  }
  const listing = (args, signal) => get('products', {category: ctx.category || 'ALL', parent_asin: parent(),
    page_size: size, ...args}, signal);

  // Product performance is independent of the advertising report's attribution
  // window. Use the returned display values, never recompute from rounded money.
  const productFields = {spend: '广告花费', ad_sales_amount: '广告销售额', amount: '商品销售额'};
  const productRatios = {acos: ['spend', 'ad_sales_amount'], tacos: ['spend', 'amount'], roas: ['ad_sales_amount', 'spend']};
  const numeric = v => (typeof v === 'number' || typeof v === 'string' && v.trim() !== '') && present(v);
  const productMoney = v => !numeric(v) ? '—' : /\.\d{2}\d*[1-9]/.test(String(v)) ? '$' + v : money(v);

  function productRates(p, detail = false) {
    const values = p.values || {};
    const rows = Object.entries(productRatios).map(([key, [top, bottom]]) => {
      const source = p.sources?.[key], denominator = values[bottom];
      const direct = source === 'lingxing' && numeric(p.display?.[key]);
      const zero = numeric(denominator) && Number(denominator) === 0;
      const computed = source === 'ratio_of_sums' && numeric(p.display?.[key]) &&
        numeric(values[top]) && numeric(denominator) && Number(denominator) > 0;
      const label = direct ? '领星直返' : computed ? '合计后相除' :
        source === 'zero_denominator' ? '分母为零' : source === 'negative_denominator' ? '分母为负' :
        source === 'not_returned' || !numeric(p.display?.[key]) ? '未返回' : '来源待核';
      return {key, top, bottom, direct, zero, label, value: direct || computed ? rate(p, key) : '—'};
    });
    const exceptions = rows.filter(r => r.direct && r.zero);
    const covered = Number.isInteger(p.observed_days) && Number.isInteger(p.expected_days) &&
      p.expected_days > 0 && p.observed_days >= 0 && p.observed_days <= p.expected_days;
    const partial = covered && p.observed_days < p.expected_days;
    const coverage = covered ? p.observed_days + '/' + p.expected_days + ' 天有记录' : '记录天数待核';
    const same = rows.every(r => r.label === rows[0].label);
    const both = exceptions.some(r => r.key === 'acos') && exceptions.some(r => r.key === 'tacos');
    const label = both ? '零销售 · 领星直返' : exceptions.length ? '零分母 · 领星直返' :
      partial ? '小计 · ' + coverage : same ? rows[0].label :
      rows.some(r => r.value === '—') ? '部分指标缺值' : '分项来源';
    const warning = partial || exceptions.length || rows.some(r => r.value === '—');
    const button = mark('product-ratio-source', action((detail ? '商品三率 · ' : '') + label, () => {
      if (!button.isConnected || modal) return;
      if(p.matrixRow && rows.some(r=>r.direct)) return sourceRatios(button,p,rows,coverage,partial);
      showProductRates(p, rows, coverage, partial);
    }, 'vp-rate-source' + (warning ? ' vp-rate-caution' : '')));
    button.setAttribute('aria-label', identity(p) + ' 商品三率 · ' + label + '，查看来源与分母');
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('data-asin', identity(p));
    button.title = '查看商品三率的来源、金额和分母';
    return {button, ...Object.fromEntries(rows.map(r => [r.key, r.value]))};
  }

  function showProductRates(p, rows, coverage, partial) {
    const values = p.values || {};
    const close = mark('product-ratio-close', action('×', closeDrawer, 'vp-close'));
    close.setAttribute('aria-label', '关闭商品三率依据');
    const fields = rows.map(({key, value, top, bottom, direct, zero, label}) => {
      const raw = direct && numeric(values[key]) ? ' · 原值 ' + values[key] : '';
      const formula = productFields[top] + ' ÷ ' + productFields[bottom] + (key === 'roas' ? '' : ' × 100%');
      const explain = direct && zero ? '分母为零，保留领星原值' : direct ?
        '领星同粒度返回' : value !== '—' ? formula : '缺少有效计算依据';
      return mark('product-ratio-' + key, div('vp-rate-line',
        row(strong(key.toUpperCase()), chip(label, zero || value === '—' ? 'vp-warn' : ''), space(), strong(value)),
        sub(explain, raw, ' · 分母为', productFields[bottom], ' ', productMoney(values[bottom]))));
    });
    const ref = p.basis === 'lingxing_period' && rows.some(r => r.direct) && p.reference_batch;
    modal = mark('product-ratio-basis', el('dialog', 'vp vp-rate-dialog',
      div('vp-pad', row(strong('商品三率依据'), space(), sub(lane(), ' #', ctx.release_id), close),
        sub(ctx.store_id, ' · ', identity(p), ' · ', range(), ' · ', coverage),
        partial && note('仅汇总有记录的日期。其余日期未补零。'),
        metricBoxes(Object.entries(productFields).map(([field, name]) => [name, productMoney(values[field])])),
        div('vp-rate-lines', fields),
        sub('领星产品表现 · USD。百分比按原值乘 100 展示，ROAS 直接显示数值。商品口径不随广告归因窗切换。'),
        ref ? sub('区间参考批次 ', ref) : null)));
    modal.setAttribute('aria-label', '商品三率依据 · ' + identity(p));
    modal.oncancel = e => { e.preventDefault(); closeDrawer(); };
    modal.onclick = e => { if (e.target === modal) closeDrawer(); };
    document.body.append(modal);
    modal.showModal();
  }

  // A clicked matrix row already binds the full store, stage and date window.
  // Never reuse that hint for a new window, a deep link, or another category.
  function fromMatrix(asin,anchor) {
    const {matrixItem:item,matrixPin:pin,level}=ctx;
    const ad=item?.advertising;
    if (!pin||!ad?.ratio_sources||!['parent','child'].includes(level)||
        pin.release!==ctx.release_id||pin.stage!==ctx.stage||pin.store!==ctx.store_id||
        pin.start!==ctx.start_date||pin.end!==ctx.end_date||pin.category!==(ctx.category||'ALL')||
        identity(item)!==asin||(level==='child')!==!!item.child_asin ||
        !['total_sales','spend','ad_sales','acos_pct','tacos_pct','roas','observed_days','expected_days']
          .every(k=>Object.hasOwn(ad,k))) return;
    const parents=item.child_asin?item.parent_asins:[item.parent_asin];
    if(!Array.isArray(parents)||!parents.length||parents.some(id=>id!==null&&!isAsin(id))||
        anchor&&(parents.length!==1||parents[0]!==anchor)||
        ctx.unassigned&&(parents.length!==1||parents[0]!==null)) return;
    return {
      child_asin:item.child_asin, parent_asin:parents.length===1?parents[0]:null,
      assignment:parents.length>1?'mixed':parents[0]?'assigned':'unassigned',
      child_count:item.child_count,title:item.title,seller_skus:item.seller_skus,small_image_url:item.thumbnail_url,
      values:{amount:ad.total_sales,spend:ad.spend,ad_sales_amount:ad.ad_sales,clicks:ad.ad_clicks,
        ads_sp_cost:ad.ads_sp_cost,ads_sd_cost:ad.ads_sd_cost,shared_ads_sb_cost:ad.shared_ads_sb_cost,
        shared_ads_sbv_cost:ad.shared_ads_sbv_cost},
      display:{acos:ad.acos_pct,tacos:ad.tacos_pct,roas:ad.roas},sources:ad.ratio_sources,basis:ad.ratio_basis,
      reference_batch:ad.reference_batch,observed_days:ad.observed_days,expected_days:ad.expected_days,matrixRow:true
    };
  }

  // For an exact attribution rule, fetch its original ratios only on explicit
  // drill down. The matrix endpoint returns display ratios and sources.
  async function sourceRatios(button,p,rows,coverage,partial) {
    const pin=ctx;
    button.disabled=true;
    const pending=button.textContent;
    button.textContent='读取原值…';
    try {
      const data=await listing({level:p.child_asin?'child':'parent',...productScope(p),
        unassigned:p.assignment==='unassigned'||undefined,page_size:1});
      if(!button.isConnected||ctx!==pin||modal)return;
      const item=data.items[0];
      if(data.total!==1||identity(item)!==identity(p)||item.assignment!==p.assignment||
         (item.parent_asin??null)!==(p.parent_asin??null)||item.observed_days!==p.observed_days||
         item.expected_days!==p.expected_days||rows.some(r=>item.sources?.[r.key]!==p.sources[r.key]||
         rate(item,r.key)!==rate(p,r.key)))throw Error('changed');
      showProductRates(item,rows,coverage,partial);
    }catch{
      if(button.isConnected && ctx===pin)window.showToast?.('无法核对同一范围的原值，请重新打开商品。');
    }finally{
      button.disabled=false;
      button.textContent=pending;
    }
  }

  function resolveAsin(asin, tabName) {
    const slot=div('vp-card');
    host.replaceChildren(div('vp-card vp-header',strong(asin),space(),action('返回矩阵',close)),slot);
    const anchor=ctx.boundParent || parent();
    if (anchor && !isAsin(anchor) || anchor && ctx.unassigned ||
        parent() && ctx.boundParent && parent()!==ctx.boundParent) {
      slot.replaceChildren(empty('当前父体范围不一致，请返回矩阵重新选择。'));
      return;
    }
    const selected=fromMatrix(asin,anchor);
    if (selected) return product(selected,tabName);
    // Old #product links omit the level. The verified pilot lists are disjoint.
    const level=trial()?trialLevel(asin):ctx.level;
    fill(slot,async signal=>{
      const calls=[];
      if (level!=='parent') calls.push(listing({level:'child',parent_asin:anchor,
        unassigned:ctx.unassigned||undefined,child_asin:asin,page_size:1},signal));
      if (level!=='child' && !ctx.unassigned && (!anchor || anchor===asin))
        calls.push(listing({level:'parent',parent_asin:asin,page_size:1},signal));
      const results=await Promise.all(calls);
      return results.map(d=>{
        const p=d.items[0];
        if (!p) return null;
        if (d.items.length!==1 || d.total!==1 || identity(p)!==asin ||
            level && (level==='child')!==!!p.child_asin ||
            anchor && p.parent_asin!==anchor || ctx.unassigned && p.assignment!=='unassigned') {
          throw Error('返回的归属与目标商品不同，请返回矩阵重新选择。');
        }
        return p;
      }).filter(Boolean);
    },items=>{
      if (items.length===1) return product(items[0],tabName);
      if (!items.length) return slot.replaceChildren(empty('当前版本和日期未找到该商品。请检查日期和品类。'));
      slot.replaceChildren(div('vp-pad',strong('同一编号有两种归属，请选择查看范围'),
        items.map(p=>action(row(p.child_asin?'子体':'父体',productName(p)),()=>product(p,tabName)))));
    });
  }

  const windows = (w, set) => div('vp-tabs vp-blue', [1, 7, 14, 30].map(n =>
    mark('window-' + n, tab(n + ' 天', n === w, () => set(n)))));
  const moneyPair = m => div('', rate(m, 'acos'), sub('ROAS ', rate(m, 'roas')));
  const metricBoxes = entries => div('vp-stats', entries.map(([k, v]) => div('', sub(k), strong(v))));
  const binding = g => ({ad_type: g.ad_type, profile_id: g.profile_id,
    campaign_id: g.campaign_id, ad_group_id: g.ad_group_id || undefined});
  const observationName = snap => ({before:'区间前快照',within:'区间内快照',after:'区间后快照'}[snap?.relative_to_period]||'快照');
  const observed = snap => snap ? observationName(snap)+' ' + md(snap.observed_at) : '缺少快照';
  const chipType = (ad,campaign) => div('', chip(ad.ad_type),
    mark(ad.ad_group_id?'group-status':'campaign-status',
      sub(ad.ad_group_id?'组状态 ':'活动状态 ',stateName(ad.state),' · ',observed(ad.snapshot))),
    ad.ad_group_id&&sub('所属活动 ',stateName(campaign?.state),' · ',observed(campaign)));
  const budget = snap => {
    const b = snap?.budget;
    if (!b) return '未取得活动预算快照';
    if (!present(b.amount)) return md(snap.observed_at) + ' '+observationName(snap)+' · 预算金额未返回';
    const kind = b.daily_amount != null ? '日预算' : String(b.type).toLowerCase() === 'lifetime'
      ? '总预算' : '预算' + (b.type ? '（' + b.type + '）' : '');
    return md(snap.observed_at) + ' '+observationName(snap)+' · ' + kind + ' ' + money(b.amount);
  };

  const heldCampaign=r=>r?.state==='unprojected'&&r.reason==='ambiguous_pacific_time'&&
    r.variant==='campaigns'&&r.endpoint==='/pb/openapi/newad/apiLogStandard';

  function evidence(data) {
    const settings = (data.coverage?.settings || []).filter(r=>!trial()||[48,49,50].includes(r.endpoint_id));
    const records = [...settings, ...(data.coverage?.reports || data.evidence || [])];
    if (!trial() && settings.length && data.items) {
      const seen = new Set(settings.map(r => [r.profile_id, r.campaign_id, r.variant].join('/')));
      for (const item of data.items) for (const r of item.negative_evidence || []) {
        const key = [r.profile_id, r.campaign_id, r.variant].join('/');
        if (r.campaign_id && !seen.has(key)) { records.push(r); seen.add(key); }
      }
    }
    const missing = records.filter(r => !['captured', 'empty'].includes(r.state)).length;
    const summary = el('summary', '', '查看取数依据', missing ? ' · ' + missing + ' 项缺口' : '');
    const details = el('details', 'vp-evidence', summary);
    details.ontoggle = () => {
      if (!details.open || details.childElementCount > 1) return;
      details.append(sub('截止 ', time(data.meta?.published_at || data.published_at), ' 美西，空回执与未采集分开记录。'),
        table(['日期', '接口 / 范围', '状态', '采集时间', '批次'], records.map(r => [
          r.day || '快照', div('', r.endpoint_id ? '#' + r.endpoint_id : r.endpoint?.split('/').pop(),
            sub(r.variant || r.profile_id), r.endpoint_id === 53 &&
              sub('账号 ', r.profile_id, r.campaign_id ? ' · 活动 ' + r.campaign_id : ' · 全店快照')),
          div('',heldCampaign(r)?'美西回拨 · 时区待核':status(r.state),r.reason==='intraday_as_of_release' && sub('盘中'),
            r.reason==='post_close_recapture_required' && sub('闭日待补采')),
          div('',time(r.observed_at || r.received_at), r.first_received_at && r.first_received_at!==r.received_at &&
            sub('最早一页 ',time(r.first_received_at))),
          el('code', 'vp-id', r.batch_id || '—')]), '未找到相应批次'));
    };
    return details;
  }

  function channelButton(p,scope,valid){
    if(!trial()||window.RuiyiFocus.release_kind!=='focus'||!window.PilotChannels?.mount)return null;
    const launch=mark('channels',action('渠道明细',()=>{
      if(!valid())return;
      closeDrawer();
      const pin=ctx,controller=new AbortController();
      const content=div('vp-body');
      const dismiss=action('关闭 ×',closeDrawer,'vp-soft');
      dismiss.setAttribute('aria-label','关闭商品渠道明细');
      const header=div('vp-drawer-head',div('',strong('商品渠道明细'),
        sub(p.child_asin?'子体 ':'父体 ',identity(p),'　',range(),' · USD · F-',pin.release_id-1000000000)),dismiss);
      const pane=modal=mark('channel-drawer',el('dialog','vp vp-drawer vp-channel',header,content));
      pane.setAttribute('aria-label','商品渠道明细 · '+identity(p));
      pane.oncancel=e=>{e.preventDefault();if(modal===pane)closeDrawer();};
      pane.onclick=e=>{if(modal===pane&&e.target===pane&&e.clientX<pane.getBoundingClientRect().left)closeDrawer();};
      document.body.append(pane);
      pane.showModal();
      loading.set(content,controller);
      const selected={...productScope(p),category:scope.category||'ALL'};
      window.PilotChannels.mount(content,{
        pin,scope:selected,values:p.values,expectedChildren:p.child_asin?1:p.child_count,
        current:()=>valid()&&pane===modal&&pane.open&&!controller.signal.aborted,
        request:()=>get('products/channels',selected,controller.signal),
        coverage:()=>get('products/coverage',selected,controller.signal)
      });
    },'vp-channel-open'));
    launch.title='按日查看四渠道广告金额，核对 SP 推广商品与搜索词回执覆盖';
    launch.setAttribute('aria-haspopup','dialog');
    return launch;
  }

  function brandLauncher(p,scope,valid){
    if(trial()||!window.PilotBrandAllocation?.mount)return null;
    return ()=>{
      if(!valid())return;
      closeDrawer();
      const pin=ctx,controller=new AbortController();
      const content=div('vp-body');
      const close=action('关闭 ×',closeDrawer,'vp-soft');
      close.setAttribute('aria-label','关闭品牌分摊依据');
      const header=div('vp-drawer-head',
        div('',strong('品牌分摊依据'),sub(p.child_asin?'子体 ':'父体 ',identity(p),
          p.child_asin&&p.parent_asin?' · 父体 '+p.parent_asin:'','　',range(),' · USD · ',lane(),' #',pin.release_id)),close);
      const pane=modal=mark('brand-drawer',el('dialog','vp vp-drawer vp-brand',header,content));
      pane.setAttribute('aria-label','品牌分摊依据 · '+identity(p));
      pane.oncancel=e=>{e.preventDefault();if(modal===pane)closeDrawer();};
      pane.onclick=e=>{if(modal===pane&&e.target===pane&&e.clientX<pane.getBoundingClientRect().left)closeDrawer();};
      document.body.append(pane);
      pane.showModal();
      loading.set(content,controller);
      const selected={...scope,category:scope.category||'ALL',unassigned:!!scope.unassigned};
      window.PilotBrandAllocation.mount(content,{
        pin,selected,values:p.values||{},figures:window.PilotTermReport?.figures,conversion,
        ui:{el,div,row,sub,strong,space,action,link,chip,selector,table,pager,note,stateName,time,num},
        current:()=>valid()&&pane===modal&&pane.open&&!controller.signal.aborted,
        request:params=>get('ads/brand-allocation',{...params,...selected},controller.signal),
        async timing(campaign_id){
          const args=new URLSearchParams({store_id:pin.store_id,release_id:pin.release_id,ad_type:'SB',campaign_id});
          const response=await fetch('/api/v2/ads/timing-evidence?'+args,
            {signal:controller.signal,credentials:'same-origin',cache:'no-store'});
          if(!response.ok)throw Error('模板读取失败');
          return response.json();
        }
      });
    };
  }

  function brandButton(open){
    if(!open)return null;
    const launch=mark('brand-allocation',action('品牌分摊依据',open,'vp-teal vp-brand-open'));
    launch.setAttribute('aria-haspopup','dialog');
    launch.title='查看本商品 SB、SBV 逐日分摊和关联活动，整场金额不计入商品分摊';
    return launch;
  }

  // Scope every view to one product. Keep loaded tabs mounted to retain
  // pagination, disclosures, and list scroll throughout this visit.
  function product(p, tabName='campaigns') {
    const pin=ctx, owner=host;
    const scope={...productScope(p),unassigned:p.assignment==='unassigned'||undefined,
      category:ctx.category && ctx.category!=='ALL'?ctx.category:undefined};
    const valid=()=>ctx===pin && owner===host && owner.isConnected;
    const openBrand=brandLauncher(p,scope,valid);
    const rates=productRates(p,true);
    const summary=el('details','vp-performance',el('summary','', '商品表现与渠道'),
      metricBoxes([['商品销售额',money(p.values?.amount)],['广告花费',money(p.values?.spend)],
        ['广告销售额',money(p.values?.ad_sales_amount)],['商品 CPC',mark('cpc',strong(productCpc(p)))],
        ['ACOS',rates.acos],['TACOS',rates.tacos],['ROAS',rates.roas]]),
      row(channels(p),space(),rates.button));
    const tabs=div('vp-sections');
    tabs.setAttribute('aria-label','当前产品');
    const views={campaigns:'广告活动',terms:'搜索词分析',core:'核心词管理'};
    const panels={},links={},positions={};
    const head=div('vp-card vp-product-top',
      row(productCell(p,false),space(),chip(p.child_asin?'子体':'父体 · '+num(p.child_count)+' 款'),
        summary,channelButton(p,scope,valid),brandButton(openBrand),
        p.child_asin && action('单品详情',()=>window.PilotV5.openDetail(p.parent_asin||'',p.child_asin)),
        mark('back-to-list',action(['term-insights','ad-timeline'].includes(pin.view)?'← 返回选品':'← 返回矩阵',close,'vp-soft'))),
      p.assignment==='unassigned' && note('仅统计该子体在商品报表中没有父体归属的日期。'),
      p.assignment==='mixed' && note('本期父体归属有变化，按每日归属和所选品类匹配商品。'),
      tabs);
    owner.replaceChildren(head);
    let current;
    const editor=(id,keyword='',origin,editable=true)=>{
      if (!valid() || !isAsin(id) || p.child_asin && id!==p.child_asin || trial()&&!allowed(id,'child')) return;
      const options={edit:editable&&pin.canOperate===true,keyword};
      if(origin){
        const {pane,frame,slot,trigger}=origin;
        const same=()=>valid()&&pin.canOperate===true&&current==='campaigns'&&modal===pane&&
          pane.isConnected&&frames.at(-1)===frame&&pane.contains(slot);
        if(!same()||!pane.open)return;
        // Native modal dialogs make the single-ASIN editor inert. Close the
        // dialog temporarily, retaining the original term DOM, requests and
        // navigation stack. A range change disposes it via closeDrawer().
        const scroll=[main,...pane.querySelectorAll('.vp-body,.trp-scroll,.trp-cells')]
          .map(node=>[node,node.scrollTop,node.scrollLeft]);
        let resumed=false;
        options.onClose=()=>{
          if(resumed)return;
          resumed=true;
          if(modal!==pane||pane.open)return;
          if(!same()||trial()&&!allowed(id,'child'))return closeDrawer();
          pane.showModal();
          if(pane.contains(trigger))trigger.focus({preventScroll:true});
          for(const [node,top,left] of scroll){node.scrollTop=top;node.scrollLeft=left;}
        };
        pane.close();
      }else closeDrawer();
      return window.PilotV5.openDetail(scope.parent_asin||'',id,options);
    };
    function join(term,visible,slot) {
      const ids=term.child_asins;
      if (!term.query || term.query==='原词含受限信息' || trial()&&term.query.includes('[受限商品]') ||
          term.query.length>160 || /[\x00-\x1f\x7f]/.test(term.query)) return;
      if (!valid() || !visible() || !ids?.length || pin.canOperate!==true) return;
      const origin=modal?.open&&modal.classList.contains('vp-drawer')&&modal.contains(slot)?
        {pane:modal,frame:frames.at(-1),slot,trigger:document.activeElement}:null;
      if (!term.shared && p.child_asin && ids.length===1) return editor(ids[0],term.query,origin);
      // A shared group needs an explicit choice. Put that picker above the
      // source drawer rather than replacing it when no ASIN has been chosen.
      const dismiss=()=>{
        if(!picker.isConnected)return;
        if(modal===picker)return closeDrawer();
        picker.close();
        picker.remove();
      };
      const choose=id=>{
        if(!picker.isConnected||!visible()||!ids.includes(id))return;
        dismiss();
        return editor(id,term.query,origin);
      };
      const picker=el('dialog','vp vp-rate-dialog',div('vp-pad',
        row(strong('选择监控的子体'),space(),action('取消',dismiss)),
        div('vp-term',term.query),note(term.shared?'这条原词来自共享广告组，只为所选子体添加监控。':'选择本款下与原词有关的子体。'),
        ids.map(id=>mark('pick-child',action(id,()=>choose(id),'vp-soft')))));
      picker.setAttribute('aria-label','选择监控的子体');
      picker.oncancel=e=>{e.preventDefault();dismiss();};
      if(origin)picker.onkeydown=e=>{if(e.key==='Escape')e.stopPropagation();};
      else modal=picker;
      (origin?.pane||document.body).append(picker);
      picker.showModal();
    }
    function display(key) {
      if (!valid() || !Object.hasOwn(views,key) || current===key) return;
      if (current) positions[current]=main.scrollTop;
      const fresh=!panels[key];
      if (fresh) {
        panels[key]=mark(key==='campaigns'?'campaign-list':key==='core'?'core-list':'product-term-panel',div('vp-card'));
        owner.append(panels[key]);
      }
      current=pin.tab=key;
      for (const id of Object.keys(views)) {
        links[id].setAttribute('aria-pressed',String(id===key));
        if (panels[id]) panels[id].hidden=id!==key;
      }
      main.scrollTop=positions[key]||0;
      if (!fresh) return;
      const slot=panels[key];
      if (key==='campaigns') return campaignList(slot,scope,p.values?.ads_sp_cost,mountTerms);
      if (key==='core') return coreList(slot,p,editor);
      return mountTerms(slot);
    }
    function mountTerms(slot,origin){
      const controller=new AbortController();
      loading.set(slot,controller);
      const selected={...scope,category:scope.category||'ALL',unassigned:!!scope.unassigned};
      const visible=()=>valid()&&!controller.signal.aborted&&slot.isConnected&&
        (origin?current==='campaigns'&&origin.active():current==='terms');
      const start=origin?.day||pin.start_date,end=origin?.day||pin.end_date;
      const fixed=origin?{campaign_id:origin.item.campaign_id,group_id:origin.item.ad_group_id}:{};
      const authorized=(term,day)=>!origin||term.campaign_id===fixed.campaign_id&&term.group_id===fixed.group_id&&
        (!day||origin.item.review.term_dates.includes(day));
      const groupDay=window.PilotExecution?.mount?((target,term,day,published,proof)=>{
        const {id,iso,time}=window.PilotTermReport.figures;
        if(!visible()||!target.isConnected||!term||!iso(day)||day<start||day>end||
            term.ad_type!=='SP'||!id(term.campaign_id)||!id(term.group_id)||!time(published)||
            !Array.isArray(term.child_asins)||!term.child_asins.length||!authorized(term)||
            p.child_asin&&term.child_asins.some(asin=>asin!==p.child_asin))return;
        if(proof===undefined?!authorized(term,day)||!term.linked_dates?.includes(day):
            !window.PilotTermGroupDay?.permits(proof,term,day,published,selected,origin))return;
        groupExecution(target,{ad_type:'SP',campaign_id:term.campaign_id,ad_group_id:term.group_id},
          day,day,published,false,origin||window.RuiyiFocus?.release_kind==='focus'?selected:null);
        return ()=>{loading.get(target)?.abort();loading.delete(target);};
      }):null;
      return window.PilotTermReport.mount(slot,{
        store:pin.store_id,release:pin.release_id,stage:pin.stage,product:selected,
        join:pin.canOperate===true?term=>authorized(term)&&join(term,visible,slot):null,exportTerms,groupDay,
        current:()=>valid()&&!controller.signal.aborted,
        request:async(path,q,daySignal)=>{
          if(origin&&(path!=='ads/product-terms'||!authorized(q)||q.ad_type!=='SP'||
             q.start_date<start||q.end_date>end||!slot.isConnected))throw denied();
          const signal=daySignal?AbortSignal.any([controller.signal,daySignal]):controller.signal;
          const data=await get(path,{...q,...selected},signal);
          if(origin){
            if(!authorized(data)||data.published_at!==origin.published||!Array.isArray(data.days))throw denied();
            // A different receipt must not broaden the authorized dates.
            const matches=(dates,include)=>data.days.filter(include).map(r=>r.day).join('|')===
              dates.filter(day=>day>=q.start_date&&day<=q.end_date).join('|');
            const review=origin.item.review;
            if(!matches(review.term_dates,r=>r.product_matched&&r.status!=='missing')||
               !matches(review.empty_term_dates||[],r=>r.term_empty_groups===1))throw Error('group scope changed');
          }
          return data;
        }
      },{start_date:start,end_date:end,ad_type:'SP',...fixed,
         ...(origin?.cutoff?{targeted_as_of:origin.cutoff}:{})});
    }
    for (const [key,label] of Object.entries(views)) {
      links[key]=mark('product-'+key,tab(label,false,()=>display(key)));
      tabs.append(links[key]);
    }
    rootState.saved=asin=>{
      if (valid() && panels.core && p.child_asin===asin) coreList(panels.core,p,editor);
    };
    display(tabName);
  }

  function coreList(slot,p,editor) {
    const editable=ctx.canOperate===true;
    const manage=(asin,empty=false,writable=editable)=>mark('edit-core',
      action(writable?(empty?'添加核心词':'维护此款核心词'):'查看核心词',()=>editor(asin,'',null,writable),'vp-teal'));
    if (!p.child_asin) {
      const show=(page=1,term='')=>fill(slot,signal=>listing({level:'child',parent_asin:p.parent_asin,
        page,search:term},signal),data=>{
        if (data.level!=='child'||data.items.some(c=>!isAsin(c.child_asin)||c.parent_asin!==p.parent_asin))
          throw Error('子体归属校验失败，已停止显示。');
        slot.replaceChildren(div('vp-pad',row(strong('选择子体'),sub('共 ',num(data.total),' 款'),space(),
          search('搜索子 ASIN、名称或 MSKU',term,q=>show(1,q))),
          sub('每款单独维护监控词。查看或编辑仅作用于所选子体。')),
          table(['商品 / 子 ASIN','销售额','广告花费','操作'],data.items.map(c=>[
            productCell(c),money(c.values?.amount),money(c.values?.spend),manage(c.child_asin)])),
          pager(data,n=>show(n,term)));
      });
      return show();
    }
    const {store_id,release_id,start_date,end_date,stage}=ctx;
    const query=new URLSearchParams({store_id,release_id,start_date,end_date});
    fill(slot,async signal=>{
      const res=await fetch('/api/v1/asins/'+p.child_asin+'/detail?'+query,{signal,cache:'no-store',credentials:'same-origin'});
      if(!res.ok) throw Error('无法读取核心词，请检查登录和商品范围。');
      const d=await res.json();
      if(trial())window.PilotV5?.verifyFocus?.(d);
      if (d.status!=='ready'||d.profile?.child_asin!==p.child_asin||d.store_id!==store_id||
          d.release_id!==release_id||d.release_stage!==stage||d.sales_start_date!==start_date||
          d.sales_end_date!==end_date||!Array.isArray(d.profile.rank_keywords)) throw Error('核心词与当前商品或版本不一致。');
      return d;
    },d=>{
      const words=d.profile.rank_keywords;
      const writable=editable&&d.profile_editable!==false;
      slot.replaceChildren(div('vp-pad',row(strong('监控词'),chip(words.length+' / 5'),space(),manage(p.child_asin,!words.length,writable)),
        words.length?row(words.map(w=>chip(w))):sub('该子体还没有核心词。'),
        words.length?sub(d.xiyou_top5_ranks?.status==='ready'?'在单品详情中查看排名':'暂无排名快照'):null,
        sub(writable?'监控词属于这个子 ASIN，不改变真实投放。':'当前仅可查看。')));
    });
  }

  const adFields={
    ad_type:['广告类型',['ALL','全部广告类型'],['SP','SP'],['SB','SB 含视频'],['SD','SD']],
    state:['状态',['ALL','全部状态'],['ENABLED','已启用'],['PAUSED','已暂停'],['ARCHIVED','已归档'],['UNKNOWN','未返回状态']],
    targeting:['投放方式',['ALL','全部投放方式'],['AUTO','自动'],['MANUAL','手动'],['UNKNOWN','未返回投放方式']],
    budget_type:['预算类型',['ALL','全部预算类型'],['DAILY','日预算'],['LIFETIME','总预算'],['UNKNOWN','未返回预算类型']],
    coverage_status:['推广商品回执',['ALL','全部回执状态'],['COMPLETE','完整区间'],['PARTIAL','有小计'],['NO_MATCH','无匹配'],['UNAVAILABLE','不可用']],
    spend_state:['花费状态',['ALL','全部花费状态'],['POSITIVE','有花费'],['ZERO','花费为零'],['UNKNOWN','缺完整区间花费']]
  };
  const unknownSpend=observed=>observed?'无可用花费':'缺完整区间花费';
  const adText={campaign_name:'活动名',group_name:'广告组名',portfolio_name:'组合名'};
  const adRanges={budget:'预算快照（USD）',spend:'广告花费（USD）',acos:'ACOS（%）',orders:'广告订单'};
  function advancedFilters(params,apply) {
    const form=el('form','vp-filter-grid'),controls={};
    const field=(key,type,label,placeholder)=>{
      const control=el('input');
      controls[key]=control;
      control.type=type;
      control.setAttribute('aria-label',label);
      control.placeholder=placeholder||label;
      control.value=params[key]??'';
      if(type==='text') control.maxLength=160;
      else {control.min=0;control.step=key.startsWith('orders_')?'1':'any';}
      return control;
    };
    const error=sub();
    error.setAttribute('role','alert');
    const observed=mark('observed-metrics',el('input'));
    observed.type='checkbox';observed.checked=params.metric_scope==='observed';
    for (const [k,label] of Object.entries(adText)) {
      if(!trial()||k!=='portfolio_name')form.append(el('label','',label,field(k,'text',label)));
    }
    for (const k of ['budget_type','coverage_status','spend_state']) {
      if(trial()&&k==='budget_type')continue;
      const [label,...items]=adFields[k];
      controls[k]=selector(label,items,params[k]||'ALL',()=>{});
      form.append(el('label','',label,controls[k]));
    }
    const spendState=mark('spend-state',controls.spend_state);
    const spendBasis=mark('spend-basis',sub());
    observed.onchange=()=>{
      const label=unknownSpend(observed.checked);
      const option=Array.from(spendState.options||[]).find(o=>o.value==='UNKNOWN');
      if(option)option.textContent=label;
      spendBasis.textContent=observed.checked?'包含盘中小计。“无可用花费”表示连已取得的小计也没有花费值。':
        '“缺完整区间花费”包括盘中小计和缺少部分日期回执的记录。';
    };
    observed.onchange();
    for (const [k,label] of Object.entries(adRanges)) {
      if(trial()&&k==='budget')continue;
      form.append(div('',label,div('vp-range',field(k+'_min','number',label+'下限','下限'),'至',
        field(k+'_max','number',label+'上限','上限'))));
    }
    const submit=mark('apply-ads',el('button','vp-primary','应用筛选'));
    submit.type='submit';
    form.onsubmit=e=>{
      e.preventDefault();
      const values={metric_scope:observed.checked?'observed':'complete'};
      for (const [k,input] of Object.entries(controls)) values[k]=input.value.trim();
      for (const [k,label] of Object.entries(adRanges)) {
        const min=values[k+'_min'],max=values[k+'_max'];
        if (min&&max&&Number(min)>Number(max)) {error.textContent=label+'下限不能高于上限。';return;}
      }
      closeDrawer();apply(values);
    };
    form.append(div('vp-filter-end',el('label','vp-check',observed,'表现筛选包含已观察小计'),
      spendBasis,sub(trial()?'仅筛选试点商品关联活动。':'预算取自活动快照。','缺失不等于零，按组名筛选保留活动合计。'),
      error,row(space(),action('取消',closeDrawer),submit)));
    modal=el('dialog','vp vp-rate-dialog vp-filters',div('vp-pad',
      row(strong('广告活动高级筛选'),space(),action('关闭',closeDrawer)),form));
    modal.setAttribute('aria-label','广告活动高级筛选');
    modal.oncancel=e=>{e.preventDefault();closeDrawer();};
    document.body.append(modal);modal.showModal();
  }
  function csvCell(original) {
    let value=String(original??'');
    if (/^\s*[=+@\-\t\r]/.test(value)||/^\d{14,}$/.test(value)) value="'"+value;
    return '"'+value.replace(/"/g,'""')+'"';
  }
  // A download covers every matching row, not just the currently visible page.
  // Stay on the same evidence and discard the result if scope or pagination moves.
  async function download(button,filename,header,first,fetchPage,identify,format) {
    if (button.disabled||!first.total) return;
    const pin=ctx;
    const ctl=new AbortController();
    loading.set(button,ctl);
    const active=()=>ctx===pin&&button.isConnected&&!ctl.signal.aborted;
    const label=button.textContent;
    button.disabled=true;
    const ids=new Set(),lines=[header.map(csvCell).join(',')];
    const n=Math.ceil(first.total/first.page_size);
    try {
      for(let page=1;page<=n;page++){
        if(!active()) return;
        button.textContent='导出 '+page+'/'+n;
        const chunk=page===first.page?first:await fetchPage(page,ctl.signal);
        if(!active())return;
        if(chunk.page!==page||chunk.total!==first.total||chunk.page_size!==first.page_size||
          chunk.items.length!==Math.min(first.page_size,first.total-(page-1)*first.page_size))
          throw Error('changed');
        for(const item of chunk.items) {
          const id=identify(item);
          if(!id||ids.has(id)) throw Error('duplicate');
          ids.add(id);
          lines.push(format(item).map(csvCell).join(','));
        }
      }
      if(ids.size!==first.total)throw Error('count');
      const url=URL.createObjectURL(new Blob(['\uFEFF',lines.join('\r\n')],{type:'text/csv;charset=utf-8'}));
      const a=el('a');a.href=url;
      a.download=filename+'-'+pin.asin+'-'+pin.store_id+'-'+pin.release_id+'.csv';
      a.click();
      setTimeout(()=>URL.revokeObjectURL(url),2000);
    } catch {
      if (active()) {
        button.textContent='导出中断，请重试';
        button.title='范围或数据有变动，未生成不完整的文件。请重新查询。';
      }
    } finally {
      loading.delete(button);
      button.disabled=false;
      if (button.textContent.startsWith('导出 '))button.textContent=label;
    }
  }
  function exportTerms(button,first,load) {
    const x=first.product;
    const {decimalText}=window.PilotTermReport.figures;
    const emptyDates=first.group_id?first.days.filter(r=>r.term_empty_groups===1).map(r=>r.day):[];
    const sources=new Map(first.days.map(r=>[r.day,(r.product_source==='mcp'?'MCP':
      r.product_source==='openapi'?'OpenAPI':r.product_source==='group'?'定向组名册':'来源未返回')+
      (r.term_source==='group'?' · 定向组原词':r.term_provider==='openapi'?' · OpenAPI 原词':
        r.term_provider==='mcp'?' · MCP 原词':'')]));
    return download(button,'搜索原词',
      ['开始美西日','截止美西日','父 ASIN','子 ASIN','活动 ID','广告组 ID','搜索原词','匹配类型','关联日',
       '共享组','推广子体数','曝光','点击','花费 USD','CPC','订单','件数','广告销售额 USD','ACOS %','ROAS','口径','商品关联依据',
       '期间状态','查询天数','有词回执天数','已核商品关联且有词回执天数','定向回执截止（UTC）','证据标识',
       ...(emptyDates.length?['本组定向原词空回执日期（无明细，不计为零）']:[])],
      first,load,item=>item.term_id,item=>{
        const m=item.metrics;
        return [first.start_date,first.end_date,x.parent_asin,x.child_asin,item.campaign_id,item.group_id,
          item.query,item.match_types.join(' / '),item.linked_dates.join(' / '),item.shared?'是':'否',item.product_count,
          m.impressions,m.clicks,m.cost,decimalText(m,'cpc'),m.orders,m.units,m.sales,
          decimalText(m,'acos'),decimalText(m,'roas'),'SP 原词日报 · 关联日整组表现 · 领星默认归因',
          item.linked_dates.map(day=>day+' '+sources.get(day)).join(' / '),
          first.status==='partial'?'仅已取小计':'已核范围',first.expected_days,first.covered_days,
          x.available_days,first.targeted_as_of,first.evidence_id,...(emptyDates.length?[emptyDates.join(' / ')]:[])];
      });
  }
  function liveScope(ad) {
    const c=ad.product_coverage;
    if(!c?.intraday_days)return '';
    const empty=c.intraday_empty_days>0, missing=c.requested_days-c.available_days;
    const label=ad.observed_metrics?(empty?'小计 · 盘中空回执':'盘中小计'):
      empty?'盘中空回执':'盘中无匹配';
    return label+(missing?' · 缺 '+missing+' 天回执':'');
  }
  // Only the campaign-level, independently verified observation can supply
  // these values. A product link or the directory snapshot is insufficient.
  function budgetColumn(data){
    const m=data.meta;
    return trial()&&window.RuiyiFocus.release_kind==='focus'&&m.stage==='preview'&&
      m.level==='campaigns'&&m.ad_type==='SP'&&data.items.some(ad=>Object.hasOwn(ad,'budget_context'));
  }
  // Budget fields are decimal strings. A change below one cent must not
  // collapse to "$1.00 → $1.00" or lose precision in a binary float.
  function budgetPrice(amount){
    if(amount==null)return '—';
    const [dollars,fraction='']=amount.split('.');
    return '$'+whole.format(BigInt(dollars))+'.'+fraction.replace(/0+$/,'').padEnd(2,'0');
  }
  function campaignBudget(data,ad){
    const m=data.meta,b=ad.budget_context,f=window.PilotTermReport?.figures;
    const amount=x=>typeof x==='string'&&/^\d{1,30}(?:\.\d{1,30})?$/.test(x);
    const observed=at=>f.pacificStamp(at)&&at.length===25&&at.slice(0,10)===b.day&&
      Date.parse(at)<=Date.parse(m.published_at);
    // The shell may expose whole seconds while the directory still has the
    // original microseconds. Keep the Pacific offset across the repeated hour.
    const sameSecond=at=>at.slice(0,19)===m.published_at.slice(0,19)&&at.slice(-6)===m.published_at.slice(-6);
    if(!b||!f?.pacificStamp||m.store_id!=='GOTONOVO-US'||b.release_id!==m.release_id||
      !f.pacificStamp(m.published_at)||ctx.published_at&&(!f.pacificStamp(ctx.published_at)||!sameSecond(ctx.published_at))||
      b.source!=='lingxing-openapi'||b.currency!==m.currency||b.timezone!==m.timezone||
      ad.ad_type!=='SP'||ad.ad_group_id||!f.id(b.profile_id)||b.profile_id!==ad.profile_id||
      data.coverage.profiles.length!==1||data.coverage.profiles[0]!==b.profile_id||
      !f.id(b.campaign_id)||b.campaign_id!==ad.campaign_id||!f.iso(b.day)||
      b.day<m.start_date||b.day>m.end_date||!observed(b.observed_at)||!amount(b.daily_budget))return null;
    const t=b.template;
    const template=t&&t.source==='lingxing-mcp'&&observed(t.observed_at)&&amount(t.base_budget)&&
      ['hour','refresh','snapshot'].includes(t.phase)&&
      [null,'CAMPAIGN_OUT_OF_BUDGET','CAMPAIGN_STATUS_ENABLED','CAMPAIGN_PAUSED'].includes(t.serving_status)?t:null;
    const status=template?.serving_status;
    return {daily:b.daily_budget,at:b.observed_at,template,
      status:!status?'':status==='CAMPAIGN_PAUSED'?'观测时已暂停':status==='CAMPAIGN_OUT_OF_BUDGET'?'观测时预算用尽':'观测时可投放'};
  }
  function budgetCell(item){
    if(!item)return mark('campaign-budget',sub('—'));
    const t=item.template;
    const fields=(label,amount,at,source)=>{
      const price=budgetPrice(amount);
      const when=el('time','',at?md(at)+' '+at.slice(11,19):'');
      if(at){
        when.dateTime=at;
        when.title=source+' · 美西 '+time(at)+' '+at.slice(-6);
      }
      return [el('span','',label),el('b','',price),when];
    };
    return mark('campaign-budget',div('vp-budget-observation',
      fields('日预算',item.daily,item.at,'OpenAPI'),
      fields('分时基准',t?.base_budget,t?.observed_at,'MCP'),
      item.status&&chip(item.status,t.serving_status==='CAMPAIGN_STATUS_ENABLED'?'vp-green':'vp-warn')));
  }
  function budgetDays(ad,scope,data,windowDays,logDay){
    const pin=ctx,m=data.meta;
    let requested=logDay>=m.start_date&&logDay<=m.end_date?logDay:null;
    const area=mark('budget-days',div('vp-budget-days'));
    const cell=el('td','',area);cell.colSpan=9;
    const panel=el('tr','vp-more vp-budget-panel',cell);
    panel.hidden=true;
    const control=mark('budget-history',link('预算与操作',()=>{
      panel.hidden=!panel.hidden;
      control.setAttribute('aria-expanded',String(!panel.hidden));
      control.textContent=panel.hidden?'预算与操作':'收起预算与操作';
      if(panel.hidden){
        loading.get(area)?.abort();area.replaceChildren();prune();
      }else{
        const target=requested;
        requested=null;
        read(target?1+Math.floor((Date.parse(m.end_date)-Date.parse(target))/604800000):1,target);
      }
    }));
    control.setAttribute('aria-expanded','false');
    const require=x=>{if(!x)throw Error('未能核实此活动的预算或操作记录，请重新读取。');};
    const figures=window.PilotTermReport?.figures;
    const statuses={missing:'缺操作回执',empty:'接口返回空表',unverified:'回执待核实',needs_close:'已收盘中记录，待闭日回执',
      ambiguous:'时间顺序待核',restricted:'未核实当日商品关联',received:'未见预算调整'};
    const origins={schedule:'分时调整',manual:'手动修改',other:'其他来源'};
    const numeric=v=>typeof v==='string'&&/^\d{1,30}(?:\.\d{1,30})?$/.test(v);
    const normal=v=>v.replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'').replace(/^0+(?=\d)/,'');
    const reasons={day_not_ready:'当日数据尚未就绪',today_excluded:'暂不支持当日查询',
      date_range:'日期范围错误',date_argument:'日期参数错误',permission:'权限不足',
      authentication:'认证失败',rate_limit:'请求频率受限',quota:'额度受限',parameter:'参数错误',
      unclassified:'原因待核实',conflicting:'返回原因不一致'};
    const validTime=at=>figures.pacificStamp(at)&&at.length===25;
    function clock(at,showDate){
      const offset=at.slice(-6);
      // On a repeated Pacific hour the other offset names a real, distinct instant.
      const fold=figures.pacificStamp(at.slice(0,19)+(offset==='-07:00'?'-08:00':'-07:00'));
      const t=el('time','',(showDate?md(at)+' ':'')+at.slice(11,19)+(fold?' '+offset:''));
      t.dateTime=at;
      t.title='美西 '+time(at)+' '+offset;
      return t;
    }
    function rejection(log,day,cutoff){
      const retained=['received','empty'].includes(log.status);
      const r=retained?log.latest_failed_refresh:log.rejection;
      if((!retained&&!['missing','needs_close','unverified'].includes(log.status))||!r||r.code!==102||
        typeof r.reason!=='string'||!Object.hasOwn(reasons,r.reason)||!Number.isSafeInteger(r.page)||r.page<1||
        r.page>1000000||!validTime(r.at)||Date.parse(r.at)>Date.parse(cutoff)||
        retained&&Date.parse(r.at)<=Date.parse(log.received_at))return null;
      const age=(Date.parse(r.at.slice(0,10))-Date.parse(day))/86400000;
      if(day===cutoff.slice(0,10)?age!==0:age!==1&&age!==2)return null;
      const note=sub(retained?'刷新被拒，保留上次回执 · ':null,'领星返回 102 · ',reasons[r.reason],
        ' · 美西 ',clock(r.at,true),' · 第 ',String(r.page),' 页');
      note.title='时间为本库登记时刻';
      if(retained)note.classList.add('vp-op-wait');
      return note;
    }
    // Read one day only on request. An observation shows a setting, never the
    // time a strategy executed. UTC slots distinguish the two Pacific 01s.
    const precise=at=>figures.pacificStamp(at)&&/\.\d{6}-0[78]:00$/.test(at);
    const micros=at=>BigInt(Date.parse(at.slice(0,19)+at.slice(-6)))*1000n+BigInt(at.slice(20,26));
    function traceBox(day,d,q,record){
      if(record.log.status==='restricted'||!Array.isArray(d.observation_days)||!d.observation_days.includes(day))return;
      const toggle=mark('budget-snapshots',link('日内预算',()=>{
        const expand=trace.hidden;
        trace.hidden=!expand;
        toggle.textContent=expand?'收起快照':'日内预算';
        toggle.setAttribute('aria-expanded',String(expand));
        if(!expand){loading.get(trace)?.abort();trace.replaceChildren();return;}
        if(!live())return;
        const request={...q,observation_day:day,observation_cutoff:d.observation_cutoff};
        fill(trace,signal=>get('ads/campaign-budget-days',request,signal),value=>{
          if(!live())return;
          const cutoff=d.observation_cutoff;
          require(precise(cutoff)&&cutoff.slice(0,19)+cutoff.slice(-6)===d.published_at&&
            (!precise(m.published_at)||m.published_at===cutoff)&&
            ['store_id','stage','release_id','published_at','observation_cutoff','ad_type','currency','timezone',
              'profile_id','campaign_id','category','parent_asin','child_asin','window','page',
              'start_date','end_date','total_days','page_size'].every(k=>(value[k]??null)===(d[k]??null))&&
            value.observation_day===day&&value.source==='lingxing-openapi'&&value.basis==='campaign_snapshot');
          const proof=value.observation;
          require(proof&&Array.isArray(proof.observations));
          if(!proof.observations.length){
            require(proof.status==='unavailable'&&proof.evidence_id===null);
            trace.replaceChildren(sub('该日未取得可核实的活动预算快照，无法判断预算是否调整。'));
            return;
          }
          const start=v=>Date.parse(['-07:00','-08:00'].map(z=>v+'T00:00:00'+z).find(figures.pacificStamp));
          const first=start(day),next=start(new Date(Date.parse(day)+86400000).toISOString().slice(0,10));
          const span=(next-first)/3600000;
          const expected=Math.min(span,Math.floor((Date.parse(cutoff)-first)/3600000)+1);
          const slots=new Map(),observations=proof.observations;
          require([23,24,25].includes(span)&&expected>=1&&observations.length<=expected&&
            proof.status===(observations.length===expected?'ready':'partial')&&
            typeof proof.evidence_id==='string'&&/^[a-f0-9]{64}$/.test(proof.evidence_id));
          let last=-1;
          for(const item of observations){
            const at=item.observed_at,roster=item.roster_at;
            require([at,roster].every(t=>precise(t)&&t.slice(0,10)===day&&micros(t)<=micros(cutoff))&&
              numeric(item.daily_budget));
            const slot=Math.floor((Date.parse(at)-first)/3600000);
            require(slot>last&&slot<expected&&slot===Math.floor((Date.parse(roster)-first)/3600000));
            slots.set(slot,item);last=slot;
          }
          const cells=div('vp-observation-grid');
          const formatter=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles',hour:'2-digit',
            minute:'2-digit',hourCycle:'h23'});
          let prior=null;
          let hasChanges=false;
          for(let i=0;i<expected;i++){
            const item=slots.get(i);
            if(!item){
              const instant=first+i*3600000;
              const local=formatter.format(instant);
              const other=span===25&&local==='01:00';
              const hour=local+(other?' '+(formatter.format(instant-3600000)===local?'-08:00':'-07:00'):'');
              cells.append(div('vp-no-point',sub(hour),strong('未取得')));
              prior=null;
              continue;
            }
            const changed=prior!==null&&normal(prior)!==normal(item.daily_budget);
            const point=mark('budget-point',div(changed?'vp-point-changed':'',
              clock(item.observed_at,false),strong(budgetPrice(item.daily_budget))));
            point.title='活动快照 '+item.observed_at+' · 商品清单 '+item.roster_at;
            if(changed)hasChanges=true;
            cells.append(point);
            prior=item.daily_budget;
          }
          const save=mark('budget-snapshot-export',action('导出当日快照',()=>{
            if(!live()||!save.isConnected)return;
            const page={page:1,page_size:observations.length,total:observations.length,items:observations};
            download(save,'SP活动日内预算-'+day,['美西业务日','活动 ID','父 ASIN','子 ASIN','活动快照（美西）',
              '商品清单接收（美西）','观测日预算 USD','版本','版本截止（美西）','来源','统计范围','回执标识'],
              page,null,v=>v.observed_at,v=>[day,ad.campaign_id,q.parent_asin,q.child_asin,v.observed_at,
                v.roster_at,v.daily_budget,d.release_id,cutoff,'领星 OpenAPI','活动预算快照，不累计',proof.evidence_id]);
          },'vp-soft'));
          trace.replaceChildren(row(strong(day+' · 活动日预算快照'),chip(observations.length+' / '+expected+' 小时有记录',
            proof.status==='ready'?'vp-green':'vp-warn'),sub('领星 OpenAPI · 美西'+(record.intraday?' · 盘中':'')),space(),save),
            cells,sub((hasChanges?'高亮表示与相邻前一小时的观测金额不同。':'')+
              '时间为快照接收时刻，无法据此确定调整时间或原因。日预算不按小时累加。'));
        });
      }));
      const trace=mark('budget-trace',div('vp-budget-trace'));
      const live=()=>ctx===pin&&area.isConnected&&toggle.isConnected&&!trace.hidden&&!panel.hidden&&trace.isConnected;
      toggle.setAttribute('aria-expanded','false');
      toggle.setAttribute('aria-label',day+' 日内预算快照');
      trace.hidden=true;
      return {toggle,trace};
    }
    function performanceBox(day,d,q,record){
      if(record.log.status==='restricted'||!precise(d.observation_cutoff))return;
      const slot=mark('budget-performance-panel',div('vp-budget-trace vp-performance'));
      const toggle=mark('budget-performance',link('核对表现',()=>{
        slot.hidden=!slot.hidden;
        toggle.textContent=slot.hidden?'核对表现':'收起表现';
        toggle.setAttribute('aria-expanded',String(!slot.hidden));
        if(slot.hidden){
          loading.get(slot)?.abort();slot.removeAttribute('aria-busy');
          slot.replaceChildren();prune();return;
        }
        if(!active())return;
        const req={...q,performance_day:day,observation_cutoff:d.observation_cutoff};
        fill(slot,signal=>get('ads/campaign-budget-days',req,signal),value=>{
          if(!active())return;
          const cutoff=d.observation_cutoff;
          require(cutoff.slice(0,19)+cutoff.slice(-6)===d.published_at&&
            (!precise(m.published_at)||m.published_at===cutoff)&&value.performance_day===day&&
            value.source==='lingxing-openapi'&&value.basis==='whole_campaign'&&figures.hash(value.evidence_id)&&
            ['store_id','stage','release_id','published_at','observation_cutoff','ad_type','currency','timezone',
             'profile_id','campaign_id','category','parent_asin','child_asin','window','page',
             'start_date','end_date','total_days','page_size'].every(k=>(value[k]??null)===(d[k]??null)));
          const report=value.campaign_daily,groups=value.groups;
          require(Array.isArray(groups)&&groups.length>0&&new Set(groups.map(g=>g.ad_group_id)).size===groups.length&&
            groups.every(g=>figures.id(g.ad_group_id)&&g.ad_group_id!==q.profile_id&&typeof g.shared==='boolean'));
          const gaps={missing:'缺活动日报回执',unavailable:'活动日报待核实',empty:'活动日报为空表',no_record:'日报无本活动记录'};
          const present=report?.status==='ready'||report?.status==='intraday';
          const received=present||['empty','no_record'].includes(report?.status);
          const v=report?.values;
          require(report&&(present||Object.hasOwn(gaps,report.status))&&
            (received?report.source==='openapi'&&validTime(report.received_at)&&
              Date.parse(report.received_at)<=Date.parse(d.published_at)&&
              (record.intraday?report.received_at.startsWith(day):report.received_at.slice(0,10)>day):
              report.source===null&&report.received_at===null)&&
            (present?report.rows===1&&record.intraday===(report.status==='intraday')&&v&&
              ['impressions','clicks','orders','units'].every(k=>v[k]===null||Number.isSafeInteger(v[k])&&v[k]>=0)&&
              ['cost','sales'].every(k=>v[k]===null||numeric(v[k])):
              v===null&&report.rows===(received?0:null)));
          const head=row(strong(day+' · 活动日报'),chip('整个活动 · '+q.window+' 天归因'),
            record.intraday&&chip('盘中','vp-warn'),space(),received&&sub('美西接收 ',clock(report.received_at,true)));
          const metrics=present?div('vp-ref-values',
            ...[['曝光',num(v.impressions)],['点击',num(v.clicks)],['花费',money(v.cost)],['订单',num(v.orders)],
              ['件数',num(v.units)],['广告销售额',money(v.sales)]].map(([k,x])=>div('',sub(k),strong(x)))):
            sub(gaps[report.status]+'。仍可核查下方广告组的小时回执。');
          const chart=div('vp-gh'),single=groups.length===1;
          const label=g=>g.ad_group_id+(g.shared?' · 多商品共用':'');
          const pick=mark('budget-performance-group',selector('选择当日关联广告组',
            [...(single?[]:[['','选择广告组']]),...groups.map(g=>[g.ad_group_id,label(g)])],
            single?groups[0].ad_group_id:'',loadHours));
          const info=row(strong('广告组'),pick,sub('当日与所选商品关联 '+groups.length+' 个组。整组数据不分摊给商品。'));
          // Product-ad rows are a selection, not an expected campaign total.
          // Only call out the direction a narrower subset cannot explain.
          const selected=record.metrics;
          const scale=x=>{const [n,f='']=String(x).split('.');return BigInt(n+f.padEnd(30,'0'));};
          const fields=present&&selected?[['点击',selected.clicks,v.clicks],['花费',selected.spend,v.cost]]
            .filter(([,a,b])=>a!=null&&b!=null&&scale(a)>scale(b)).map(([label])=>label):[];
          slot.replaceChildren(head,metrics);
          if(fields.length)slot.append(mark('budget-source-gap',note('所选商品的'+fields.join('、')+
            '高于活动日报。两份报表的原值均已保留，请核对接收时间。')));
          if(Object.hasOwn(value,'placement_daily'))slot.append(placementPanel(value,[{...value.placement_daily,day}],active,report));
          const config=div('vp-config-host');
          slot.append(info,config,chart);
          function loadHours(id){
            if(!active()||!chart.isConnected)return;
            info.querySelector('[data-vp=config-history]')?.remove();
            config.replaceChildren();prune();
            const g=groups.find(x=>x.ad_group_id===id);
            if(!g){
              loading.get(chart)?.abort();chart.removeAttribute('aria-busy');
              chart.replaceChildren(sub('选择广告组，查看领星返回的小时明细。'));return;
            }
            const args={ad_type:'SP',profile_id:q.profile_id,campaign_id:q.campaign_id,ad_group_id:id,
              start_date:day,end_date:day,parent_asin:q.parent_asin,child_asin:q.child_asin,category:q.category};
            const current=()=>active()&&chart.isConnected&&pick.value===id;
            const settings=configurationControl(args,d.published_at,current);
            info.append(settings.trigger);config.append(settings.panel);
            fill(chart,signal=>get('ads/focus-group-hours',args,signal),hour=>{
              if(!current())return;
              checkGroupHours(hour,args,d.published_at,true);
              const layout=groupHoursView(hour);
              if(hour.observed_hours){
                const save=mark('budget-hours-export',action('导出本组小时',()=>{
                  if(!current()||!save.isConnected)return;
                  const source={page:1,page_size:24,total:24,items:hour.items};
                  download(save,'SP广告组小时-'+day+'-'+id,['美西业务日','活动 ID','广告组 ID','父 ASIN','子 ASIN',
                    '小时标签','记录状态','时钟说明','曝光','点击','花费 USD','订单','件数','广告销售额 USD',
                    '小时接收（美西）','来源','统计范围','归因窗','版本','版本截止（美西）','活动核对标识','小时回执标识'],
                    source,null,x=>String(x.hour),x=>{
                      const v=x.metrics?.values;
                      return [day,q.campaign_id,id,q.parent_asin,q.child_asin,hourLabel(x.hour),v?'有记录':'缺记录',
                        x.clock_issue==='ambiguous_fall_hour'?'回拨小时，偏移待核':x.clock_issue?'跳时小时，偏移待核':'',
                        v?.impressions,v?.clicks,v?.cost,v?.orders,v?.units,v?.sales,hour.received_at,
                        '领星 OpenAPI','整组','未声明',d.release_id,cutoff,"'"+value.evidence_id,"'"+hour.evidence_id];
                    });
                },'vp-soft'));
                layout.firstElementChild.append(save);
              }
              chart.replaceChildren(layout);
            });
          }
          loadHours(pick.value);
        });
      }));
      const active=()=>ctx===pin&&area.isConnected&&!panel.hidden&&!slot.hidden&&slot.isConnected;
      toggle.setAttribute('aria-expanded','false');
      toggle.setAttribute('aria-label',day+' 核对活动日报与广告组小时表现');
      slot.hidden=true;
      return {toggle,slot};
    }
    function read(page,target){
      const q={...binding(ad),parent_asin:scope.parent_asin,child_asin:scope.child_asin,
        category:scope.category||'ALL',window:windowDays,page};
      fill(area,signal=>get('ads/campaign-budget-days',q,signal),d=>{
        const total=1+(Date.parse(m.end_date)-Date.parse(m.start_date))/86400000;
        const offset=(page-1)*7;
        require(ctx===pin&&d.stage==='preview'&&d.store_id==='GOTONOVO-US'&&
          d.timezone==='America/Los_Angeles'&&d.currency==='USD'&&d.ad_type==='SP'&&
          ['campaign_id','profile_id','category','parent_asin','child_asin','page','window'].every(k=>(d[k]??null)===(q[k]??null))&&
          figures?.pacificStamp(d.published_at)&&d.published_at.slice(0,19)===m.published_at.slice(0,19)&&
          d.published_at.slice(-6)===m.published_at.slice(-6)&&d.total_days===total&&d.page_size===7&&
          total>=1&&total<=365&&Array.isArray(d.days)&&d.days.length===Math.min(7,total-offset));
        const older=mark('budget-next',action('更早',()=>read(page+1),'vp-soft'));
        const newer=mark('budget-prev',action('较近',()=>read(page-1),'vp-soft'));
        newer.disabled=page===1;older.disabled=offset+7>=total;
        const pages=total>7?row(older,sub(page+' / '+Math.ceil(total/7)),newer):null;
        const ledger=d.days.map((r,i)=>{
          const day=new Date(Date.parse(m.end_date)-86400000*(offset+i)).toISOString().slice(0,10);
          const l=r.log,p=r.metrics;
          require(r.day===day&&r.intraday===(day===d.published_at.slice(0,10))&&
            l&&Object.hasOwn(statuses,l.status)&&Array.isArray(l.events));
          const received=['received','empty'].includes(l.status);
          require((received?validTime(l.received_at)&&
            (r.intraday?l.received_at.slice(0,10)===day:l.received_at.slice(0,10)>day)&&
            Date.parse(l.received_at)<=Date.parse(d.published_at):l.received_at===null)&&
            (!r.intraday||l.status!=='needs_close')&&
            (!l.events.length||l.status==='received')&&(l.status!=='restricted'||p===null));
          let prior=-Infinity;
          const events=l.events.map(e=>{
            const stamp=Date.parse(e.at);
            require(validTime(e.at)&&e.at.slice(0,10)===day&&stamp>prior&&
              stamp<=Date.parse(l.received_at)&&Object.hasOwn(origins,e.origin)&&
              numeric(e.before)&&numeric(e.after)&&e.changed===(normal(e.before)!==normal(e.after)));
            prior=stamp;
            return {stamp,node:div('vp-operation',clock(e.at,false),chip(origins[e.origin],
              e.origin==='manual'?'vp-warn':e.origin==='schedule'?'vp-green':''),
              strong(budgetPrice(e.before)+' → '+budgetPrice(e.after)),!e.changed&&sub('金额未变'))};
          });
          if(Object.hasOwn(l,'state_events')){
            require(l.status==='received'&&Array.isArray(l.state_events)&&l.state_events.length>0);
            const names={enabled:'已启用',paused:'已暂停'};
            prior=-Infinity;
            for(const e of l.state_events){
              const stamp=Date.parse(e.at);
              require(Object.keys(e).length===4&&validTime(e.at)&&e.at.startsWith(day)&&stamp>=prior&&stamp<=Date.parse(l.received_at)&&
                typeof e.origin==='string'&&Object.hasOwn(origins,e.origin)&&
                [e.before,e.after].every(x=>typeof x==='string'&&Object.hasOwn(names,x))&&e.before!==e.after);
              prior=stamp;
              events.push({stamp,node:div('vp-operation vp-op-state',clock(e.at,false),chip(origins[e.origin]),
                strong('活动 '+names[e.before]+' → '+names[e.after]))});
            }
            events.sort((a,b)=>a.stamp-b.stamp);
          }
          const tied=events.some((e,j)=>j>0&&e.stamp===events[j-1].stamp);
          const label=sub(statuses[l.status]);label.classList.toggle('vp-op-wait',!received&&l.status!=='restricted');
          if(p!==null){
            require(['impressions','clicks','orders'].every(k=>p[k]===null||/^\d{1,30}(\.0{1,30})?$/.test(String(p[k])))&&
              ['spend','ad_sales','acos'].every(k=>p[k]===null||numeric(p[k]))&&
              (p.received_at==null||figures.pacificStamp(p.received_at)&&
                Date.parse(p.received_at)<=Date.parse(d.observation_cutoff||d.published_at)&&
                (r.intraday?p.received_at.startsWith(day):p.received_at.slice(0,10)>day)));
          }
          const detail=traceBox(day,d,q,r);
          const performance=performanceBox(day,d,q,r);
          const line=div('vp-op-line',div('',strong(md(day)),r.intraday&&sub('盘中'),detail?.toggle,performance?.toggle),
            div('vp-op-changes',events.length?events.map(e=>e.node):label,tied&&sub('同秒记录先后顺序未核实。'),
              received&&sub('日志接收 · 美西 ',clock(l.received_at,true)),rejection(l,day,d.published_at)),
            p?div('vp-op-product',sub('所选商品 · '+windowDays+' 天归因',p.received_at&&' · 美西接收 ',
              p.received_at&&clock(p.received_at,true)),div('vp-op-metrics',sub('曝光 / 点击'),strong(num(p.impressions)+' / '+num(p.clicks)),
              sub('花费 / 归因销售额'),strong(money(p.spend)+' / '+money(p.ad_sales)),sub('订单 / ACOS'),
              strong(num(p.orders)+' / '+(p.acos==null?'—':fmt.format(p.acos)+'%')))):sub('当日商品表现未取得'),
            detail?.trace,performance?.slot);
          line.dataset.day=day;
          if(day===target)line.setAttribute('aria-current','date');
          return line;
        });
        area.replaceChildren(row(strong('活动预算与操作'),sub('美西 · 记录时间来自领星操作日志'),space(),
          sub('所选商品表现 · '+windowDays+' 天归因'),pages),...ledger,
          sub('分时基准按模板观测值展示。操作时间来自实际记录，完整排期待核。预算不按商品拆分。'));
        if(target&&!panel.hidden){
          const line=ledger.find(x=>x.dataset.day===target),button=line?.querySelector('[data-vp=budget-performance]');
          if(button)button.click();
          if(line){line.tabIndex=-1;line.focus({preventScroll:true});line.scrollIntoView({block:'center'});}
        }
      });
    }
    return {control,panel};
  }
  function exportAds(button,first,params) {
    const x=first.meta,showBudget=budgetColumn(first);
    const columns=showBudget?['OpenAPI 日预算 USD（不累加）','日预算观测时间（美西）',
      'MCP 分时基准 USD（不累加）','分时观测时间（美西）','分时观测状态']:trial()?[]:['预算类型','预算快照 USD'];
    return download(button,'广告活动',
      ['开始美西日','截止美西日','父 ASIN','子 ASIN','类型','活动 ID','活动名','快照状态',...columns,
       '快照时间（美西）','SP 归因窗（天）','统计范围','覆盖天数','花费 USD','广告销售额 USD','订单','件数','ACOS %','ROAS'],
      first,(page,signal)=>get('ads/campaigns',{...params,page,summary_only:true},signal,first),
      ad=>[ad.profile_id,ad.ad_type,ad.campaign_id].join('/'),ad=>{
        const m=ad.metrics||ad.observed_metrics, snap=ad.snapshot;
        const b=showBudget&&campaignBudget(first,ad);
        const fields=showBudget?[b?.daily,b?.at,b?.template?.base_budget,b?.template?.observed_at,b?.status]:
          trial()?[]:[snap?.budget?.type,snap?.budget?.amount];
        return [x.start_date,x.end_date,x.parent_asin,x.child_asin,ad.ad_type,ad.campaign_id,ad.name,
          stateName(ad.state),...fields,snap?.observed_at,ad.ad_type==='SP'?x.window:null,
          liveScope(ad)||(ad.metrics?'完整回执':ad.observed_metrics?'已观察小计':ad.coverage_status==='NO_MATCH'?'无匹配':'不可用'),
          ad.product_coverage?.available_days,m?.spend,m?.ad_sales,m?.orders,m?.units,m?.display?.acos,m?.display?.roas];
      });
  }

  function saveScheme(saved,scheme,params,canSave) {
    const name=el('input');
    name.value='方案 '+(saved.length+1);
    name.maxLength=40;
    name.setAttribute('aria-label','方案名称');
    const confirm=el('button','vp-primary','保存方案');confirm.type='submit';
    const error=sub();error.setAttribute('role','alert');
    const form=el('form','vp-pad',strong('保存本次筛选方案'),sub('仅在此商品内有效，返回矩阵后清空。'),
      name,error,row(space(),action('取消',closeDrawer),confirm));
    form.onsubmit=e=>{
      e.preventDefault();
      if(!form.isConnected||!canSave()){error.textContent='筛选条件已变化，请重新查询。';return;}
      const value=name.value.trim();
      if(!value||saved.some(x=>x.name===value)) {error.textContent='请使用尚未保存的方案名称。';return;}
      saved.push({name:value,options:{...params,page:1}});
      scheme.add(new Option(value,String(saved.length-1)));
      scheme.value=String(saved.length-1);
      closeDrawer();
    };
    modal=el('dialog','vp vp-rate-dialog',form);
    modal.setAttribute('aria-label','保存筛选方案');
    modal.oncancel=e=>{e.preventDefault();closeDrawer();};
    document.body.append(modal);modal.showModal();name.focus();
  }

  // SP default-attribution product reports have a separate evidence chain.
  // Neither the OpenAPI window nor its group totals belong to this request.
  const promoSource='ads/product-performance-evidence';
  const promoLabels={missing:'缺回执',empty:'空报表',no_record:'无匹配',intraday:'盘中',ready:'有记录',pending:'待指标'};
  const pendingDays=x=>Object.hasOwn(x,'pending_days')?x.pending_days:0;
  const pendingRows=x=>Object.hasOwn(x,'pending_rows')?x.pending_rows:0;
  const partialDays=x=>Object.hasOwn(x,'partial_days')?x.partial_days:0;
  const partialReport=x=>Object.hasOwn(x,'partial_report')?x.partial_report:false;
  const promoFields=['impressions','clicks','cost','sales','orders','units'];
  const promoCheck=ok=>{if(!ok)throw Error('推广商品日报的范围或回执发生变化，请重新读取日报。');};
  const costKeys=['scope','status','product_cost','report_cost','difference','product_received_at',
    'children','compared_children','different_children'];
  const subsetKeys=['product_cost','report_cost','difference'];
  const costStatuses={matched:'一致',different:'有差异',incomplete:'未完全可比',
    no_match:'无匹配',pending:'待指标',missing:'缺日报'};
  const decimalAmount=x=>typeof x==='string'&&/^-?\d{1,200}(?:\.\d{1,100})?$/.test(x);
  const zeroAmount=x=>/^-?0+(?:\.0+)?$/.test(x);
  // SP and brand reports both retain these rows in the spend totals. They
  // cannot supply orders or a sales-based rate, even in a multi-day sum.
  const conversion={
    rows:x=>Object.hasOwn(x,'conversion_pending_rows')?x.conversion_pending_rows:0,
    days:x=>Object.hasOwn(x,'conversion_pending_days')?x.conversion_pending_days:0,
    valid(m,n,count,historical=false){
      if(!Number.isSafeInteger(count)||count<0||count>n)return false;
      if(!count)return true;
      if(!m||!['orders','units','sales','acos','roas'].every(k=>m[k]===null))return false;
      if(count===n)return (m.impressions===0||historical&&m.impressions===null)&&m.clicks===0&&zeroAmount(m.cost)&&m.cpc===null;
      return (m.clicks>0&&m.cost!==null)===(m.cpc!==null);
    }
  };
  const wholeProduct=d=>d.level==='campaigns'&&!d.campaign_id&&!d.ad_group_id;
  const targeted=r=>Object.hasOwn(r,'targeted_children');
  const historicalConversion=r=>targeted(r)&&conversion.rows(r)>0;
  const liveConversion=r=>partialReport(r)&&conversion.rows(r)>0;
  const partialTarget=r=>targeted(r)&&r.targeted_children<r.spend_check.children;
  const sameTarget=(a,b)=>targeted(a)===targeted(b)&&a.targeted_children===b.targeted_children;
  function exactTotal(total,values) {
    // Compare decimal strings at their finest shared scale. A difference
    // smaller than one cent is still evidence of a mismatch.
    const parts=[total,...values].map(v=>String(v).split('.'));
    const places=Math.max(...parts.map(([,f])=>f?.length||0));
    const [target,...terms]=parts.map(([a,b=''])=>BigInt(a+b.padEnd(places,'0')));
    return terms.reduce((n,v)=>n+v,0n)===target;
  }
  function verifySpend(d,r) {
    if(!Object.hasOwn(r,'spend_check')){
      promoCheck(!Object.hasOwn(r,'sibling_check'));
      return;
    }
    const c=r.spend_check;
    const {natural,time}=window.PilotTermReport.figures;
    promoCheck(c&&c.scope==='product'&&Object.hasOwn(costStatuses,c.status)&&
      costKeys.every(k=>Object.hasOwn(c,k))&&Object.keys(c).length===costKeys.length&&
      [c.product_cost,c.report_cost,c.difference].every(v=>v===null||decimalAmount(v))&&
      [c.children,c.compared_children,c.different_children].every(natural)&&
      c.different_children<=c.compared_children&&c.compared_children<=c.children&&
      (!d.child_asin||c.children<=1));
    // This separate subtotal is only for the children represented by both
    // sources on the same day. It never fills a missing whole-product value.
    if(Object.hasOwn(r,'sibling_check')){
      const s=r.sibling_check;
      promoCheck(c.status==='incomplete'&&c.compared_children>0&&c.compared_children<c.children&&
        s&&Object.keys(s).length===subsetKeys.length&&subsetKeys.every(k=>Object.hasOwn(s,k)&&decimalAmount(s[k]))&&
        exactTotal(s.product_cost,[s.report_cost,s.difference])&&
        (zeroAmount(s.difference)?c.different_children!==1:c.different_children>0));
    }
    if(c.children){
      promoCheck(time(c.product_received_at)&&c.product_received_at.slice(0,10)>=r.day&&
        Date.parse(c.product_received_at)<=Date.parse(d.published_at));
    }else promoCheck(c.product_received_at===null&&c.product_cost===null&&c.report_cost===null);
    const absent=r.status==='missing'||r.status==='pending';
    // The same product proof travels down group drilldowns. A group with
    // no observations does not imply the entire product had no report.
    if(absent||wholeProduct(d)&&r.source_rows===0)promoCheck(c.report_cost===null&&c.compared_children===0);
    if(wholeProduct(d)&&r.source_rows!=null){
      promoCheck(c.compared_children<=r.source_rows&&(!r.source_rows||c.children>0));
      if(!absent)promoCheck((c.status==='no_match')===(r.source_rows===0));
    }
    const complete=c.children>0&&c.compared_children===c.children;
    if(complete){
      promoCheck(!absent&&c.product_cost!==null&&c.report_cost!==null&&c.difference!==null&&
        exactTotal(c.product_cost,[c.report_cost,c.difference]));
      // Differences on two or more ASINs may cancel at the parent total.
      promoCheck(c.status==='matched'?zeroAmount(c.difference)&&c.different_children===0:
        c.status==='different'&&c.different_children>0&&(!zeroAmount(c.difference)||c.different_children>=2));
    }else{
      promoCheck(c.difference===null&&(c.product_cost===null||c.report_cost===null));
      if(absent)promoCheck(c.status===r.status);
      else if(!c.children)promoCheck(c.status==='no_match');
      else promoCheck(c.status==='incomplete'||c.status==='no_match'&&c.compared_children===0&&c.report_cost===null);
    }
  }
  function sameSpend(a,b){
    const has=Object.hasOwn(a,'spend_check');
    const subset=Object.hasOwn(a,'sibling_check');
    return has===Object.hasOwn(b,'spend_check')&&
      (!has||costKeys.every(k=>a.spend_check[k]===b.spend_check[k]))&&
      subset===Object.hasOwn(b,'sibling_check')&&
      (!subset||subsetKeys.every(k=>a.sibling_check[k]===b.sibling_check[k]));
  }
  function promoTotals(rows,metrics){
    if(!rows.length)return metrics===null;
    return promoFields.every(k=>{
      const values=rows.map(r=>r.metrics[k]);
      if(values.includes(null))return metrics[k]===null;
      if(metrics[k]===null)return false;
      return exactTotal(metrics[k],values);
    });
  }
  const spFilterKeys=['keyword','config_state','period_status','amount_basis','order_by',
    'min_cost','max_cost','min_orders','max_orders','min_acos','max_acos'];
  function reportBase(params){
    const next={...params,page:1};
    for(const k of [...spFilterKeys,'selection_id','detail_id'])delete next[k];
    return next;
  }
  function verifyReportSelection(d,q,seen,pending,delayed,selected){
    const {natural,hash}=window.PilotTermReport.figures;
    const expected=spFilterKeys.filter(k=>q[k]!=null);
    const stats=d.selection_totals;
    if(!d.selection_id){
      promoCheck(!q.targeted_as_of&&!q.selection_id&&!expected.length&&!d.filters&&!stats);
      return;
    }
    promoCheck(hash(d.selection_id)&&(!q.selection_id||q.selection_id===d.selection_id)&&
      natural(d.unfiltered_total)&&d.unfiltered_total>=d.total&&d.filters&&
      Object.keys(d.filters).length===expected.length&&expected.every(k=>d.filters[k]===q[k])&&
      (expected.length||d.total===d.unfiltered_total)&&stats);
    if(q.targeted_as_of!=null){
      promoCheck(typeof d.targeted_as_of==='string'&&/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00$/.test(d.targeted_as_of)&&
        Number.isFinite(Date.parse(d.targeted_as_of))&&(q.targeted_as_of==='latest'||q.targeted_as_of===d.targeted_as_of));
    }else promoCheck(d.targeted_as_of==null);
    promoCheck(natural(stats.source_rows)&&stats.source_rows<=seen&&natural(stats.pending_rows)&&
      stats.pending_rows<=pending&&natural(stats.conversion_pending_rows)&&stats.conversion_pending_rows<=delayed&&
      stats.pending_rows+stats.conversion_pending_rows<=stats.source_rows&&
      natural(stats.priced_items)&&stats.priced_items<=d.total&&
      stats.priced_items<=stats.source_rows-stats.pending_rows&&
      (stats.priced_items?decimalAmount(stats.cost):stats.cost===null));
    const all=!selected&&d.page===1&&!d.has_more;
    for(const x of d.items){
      const status=x.configuration_only?'config':pendingDays(x)||conversion.days(x)?'pending':
        d.closed_days===d.expected_days&&x.observed_days===d.expected_days&&
        promoFields.every(k=>x.metrics?.[k]!=null)?'complete':'partial';
      promoCheck(x.period_status===status&&(!q.period_status||status===q.period_status));
    }
    for(const k of ['source_rows','pending_rows','conversion_pending_rows']){
      const count=d.items.reduce((n,r)=>n+(r[k]??0),0);
      promoCheck(all?stats[k]===count:stats[k]>=count);
    }
    const costs=d.items.filter(r=>r.metrics).map(r=>r.metrics.cost);
    promoCheck(costs.length<=stats.priced_items);
    if(all)promoCheck(costs.length===stats.priced_items&&(!costs.length||exactTotal(stats.cost,costs)));
  }
  async function exportReport(q,d,current){
    if(!current()||!d.selection_id||!d.total)throw Error('selection');
    const params=new URLSearchParams();
    const args={...q,page:1,export:'csv',store_id:d.store_id,release_id:d.release_id,
      start_date:d.start_date,end_date:d.end_date};
    for(const [k,v] of Object.entries(args))if(v!=null&&v!=='')params.set(k,String(v));
    const r=await fetch('/api/v2/'+promoSource+'?'+params,{credentials:'same-origin',cache:'no-store'});
    if(!current()||!r.ok||!r.headers.get('content-type')?.startsWith('text/csv')||
       r.headers.get('X-Evidence-Id')!==d.evidence_id||r.headers.get('X-Selection-Id')!==d.selection_id||
       r.headers.get('X-Result-Count')!==String(d.total))throw Error('selection');
    const blob=await r.blob();
    if(!current()||!blob.size)throw Error('selection');
    const a=el('a'),url=URL.createObjectURL(blob);
    a.href=url;
    a.download=['SP日报',d.child_asin||d.parent_asin,d.level==='groups'?'广告组':'广告活动',d.start_date,d.end_date].join('-')+'.csv';
    a.click();setTimeout(()=>URL.revokeObjectURL(url),1500);
  }
  function verifyReview(item,days,selected){
    const r=item.review;
    const fields=['linked_dates','term_dates','shared_dates'];
    promoCheck(r&&['verified','unavailable'].includes(r.status)&&
      ['verified','unavailable'].includes(r.term_status));
    for(const key of fields){
      const values=r[key];
      promoCheck(Array.isArray(values)&&values.length<=item.observed_days&&values.every((day,i)=>{
        const rec=days.get(day);
        return rec?.source_rows>0&&rec.status!=='pending'&&(!i||day>values[i-1])&&
          (key==='linked_dates'||r.linked_dates.includes(day));
      }));
    }
    promoCheck((r.status==='verified'||!r.linked_dates.length)&&
      (r.term_status==='verified'||!r.term_dates.length)&&
      (!item.configuration_only||!r.linked_dates.length));
    if(Object.hasOwn(r,'empty_term_dates'))promoCheck(Array.isArray(r.empty_term_dates)&&
      r.empty_term_dates.length>0&&r.empty_term_dates.every((day,i,a)=>r.term_dates.includes(day)&&(!i||day>a[i-1])));
    if(selected){
      const prior=selected.review;
      promoCheck(prior&&r.status===prior.status&&r.term_status===prior.term_status&&
        (r.empty_term_dates||[]).join('|')===(prior.empty_term_dates||[]).join('|')&&
        fields.every(k=>r[k].join('|')===prior[k].join('|'))&&
        Array.isArray(item.days)&&r.linked_dates.every(day=>{
          const m=item.days.find(row=>row.day===day)?.metrics;
          return m&&(m.impressions>0||m.clicks>0||Number(m.cost)>0);
        }));
    }
  }
  // Recovery outcomes are latest observations, independent of the pinned
  // period and of permission to open a group. Never use one as evidence.
  const recoveryLabels={
    unverified_roster:['独占待核','整组归属未核实，保留本品投放数据'],
    unverified_empty:['空查询待核','曾返回空结果，缺原件待复核'],
    missing_measure:['缺推广指标','缺推广指标，尚不能核实整组记录']
  };
  function recoveryHint(d,item,detail=false){
    const info=item.recovery,r=item.review;
    const checked=info?.checked_at,days=info?.days;
    if(!trial()||window.RuiyiFocus.release_kind!=='focus'||d.level!=='groups'||!item.ad_group_id||
      r?.status!=='verified'||r.term_status!=='verified'||item.configuration_only||
      !Number.isSafeInteger(item.metrics?.clicks)||!Array.isArray(days)||Object.keys(info).length!==2||
      !days.length||days.length>item.observed_days-pendingDays(item)||days.length>item.metrics.clicks||
      typeof checked!=='string'||checked.length!==25||!window.PilotTermReport.figures.pacificStamp?.(checked)||
      Date.parse(checked)<Date.parse(d.published_at))return;
    const evidence=new Map((detail?item.days:d.days).map(v=>[v.day,v]));
    const reasons=new Map(),counts=new Map();
    for(const [i,rec] of days.entries()){
      if(typeof rec?.day!=='string'||typeof rec.status!=='string'||!Object.hasOwn(recoveryLabels,rec.status)||
        Object.keys(rec).length!==2)return;
      const {day,status}=rec,proof=evidence.get(day);
      if((i&&day<=days[i-1].day)||Date.parse(d.published_at.slice(0,10))-Date.parse(day)<3*86400000||
        r.term_dates.includes(day)||status==='unverified_roster'&&r.linked_dates.includes(day)||
        proof?.status!=='ready'||!proof.source_rows||detail&&!(proof.metrics?.clicks>0))return;
      reasons.set(day,status);
      counts.set(status,(counts.get(status)||0)+1);
    }
    const stamp='最新核对时间 '+checked.replace('T',' ')+' 美西，非采集时间。不计入正式回执。';
    function badge(day){
      if(day&&!reasons.has(day))return null;
      const kinds=day?[reasons.get(day)]:[...counts.keys()];
      const label=kinds.map(k=>recoveryLabels[k][0]+(day?'':' '+counts.get(k)+' 天')).join(' · ');
      const node=mark(day?'promo-day-recovery':'promo-recovery',chip(label,'vp-warn'));
      node.title=kinds.map(k=>recoveryLabels[k][1]).join('。')+'。'+stamp;
      return node;
    }
    return {badge,reasons};
  }
  function verifyPromo(d,q,previous,selected,productSpend,parentPage){
    const {measured,time,iso,id,hash,natural,fields}=window.PilotTermReport.figures;
    const same=(a,b,ks)=>ks.every(k=>(a[k]??null)===(b[k]??null));
    const days=(Date.parse(ctx.end_date)-Date.parse(ctx.start_date))/86400000+1;
    promoCheck(d.store_id===ctx.store_id && d.stage===ctx.stage && d.release_id===ctx.release_id &&
      d.start_date===ctx.start_date && d.end_date===ctx.end_date && d.timezone==='America/Los_Angeles' &&
      d.currency==='USD' && providerMatches(d,'report_provider') && d.attribution==='provider_default' && d.ad_type==='SP' &&
      d.independent_snapshot===true &&
      !('window' in d&&d.window!=null) && d.level===q.level && !d.meta &&
      same(d,q,['child_asin','parent_asin','category','unassigned','campaign_id','ad_group_id','detail_id']) &&
      time(d.published_at) && hash(d.evidence_id) && (!q.evidence_id||q.evidence_id===d.evidence_id) &&
      ['ready','partial','empty','unavailable'].includes(d.status) &&
      d.expected_days===days && days>=1 && days<=365 && Array.isArray(d.days)&&d.days.length===days &&
      d.page===q.page && d.page_size===q.page_size && natural(d.total) && Array.isArray(d.items) &&
      d.has_more===(d.page*d.page_size<d.total) &&
      d.items.length===(selected?1:Math.max(0,Math.min(d.page_size,d.total-(d.page-1)*d.page_size))));
    const dates=new Map();
    let covered=0,matched=0,live=0,seen=0,latest=0,after=false;
    let pending=0,matchedPending=0,rawPending=0;
    let partial=0,conversionDays=0,conversionRows=0,partialTargets=0;
    for(const r of d.days){
      promoCheck(r&&iso(r.day)&&r.day>=d.start_date&&r.day<=d.end_date&&!dates.has(r.day)&&Object.hasOwn(promoLabels,r.status));
      const missing=conversion.rows(r);
      promoCheck(typeof partialReport(r)==='boolean'&&natural(missing)&&missing<=(r.source_rows??0)&&
        (partialReport(r)?r.status==='intraday':missing===0||targeted(r)&&r.status==='ready'));
      if(partialReport(r))partial++;
      if(missing)conversionDays++;
      conversionRows+=missing;
      if(r.status==='missing')promoCheck(r.source_rows===null&&r.received_at===null&&r.after_release===null);
      else{
        promoCheck(time(r.received_at)&&natural(r.source_rows)&&typeof r.after_release==='boolean');
        const delta=Date.parse(r.received_at)-Date.parse(d.published_at);
        if(r.report_provider==='openapi')promoCheck(!r.after_release&&delta<=0&&!partialReport(r)&&!targeted(r)&&r.status!=='pending');
        promoCheck(delta===0||r.after_release===(delta>0));
        if(r.status==='pending'){
          promoCheck(r.received_at.slice(0,10)>=r.day);
          pending++;
          if(r.source_rows)matchedPending++;
          rawPending+=r.source_rows;
        }else if(r.status==='intraday'){
          promoCheck(r.received_at.slice(0,10)===r.day);
          live++;
        }else promoCheck(r.received_at.slice(0,10)>r.day && (r.status==='ready')===(r.source_rows>0));
        after||=r.after_release;
        latest=Math.max(latest,Date.parse(r.received_at));
        covered++;if(r.source_rows)matched++;
        seen+=r.source_rows;
      }
      verifySpend(d,r);
      if(targeted(r)){
        promoCheck(['ready','empty','no_record'].includes(r.status)&&natural(r.targeted_children)&&
          r.targeted_children>0&&r.targeted_children<=r.spend_check?.children&&
          r.spend_check.compared_children<=r.targeted_children);
        if(partialTarget(r))partialTargets++;
      }
      dates.set(r.day,r);
    }
    const closed=covered-live-pending-partialTargets;
    promoCheck(covered===d.covered_days&&matched===d.matched_days&&live===d.intraday_days&&
      pending===pendingDays(d)&&partial===partialDays(d)&&closed===d.closed_days&&(covered>0)===(d.status!=='unavailable')&&
      d.status===(!covered?'unavailable':closed<days?'partial':matched?'ready':'empty')&&
      (covered?time(d.observed_at)&&Date.parse(d.observed_at)===latest&&d.after_release===after:
        d.observed_at===null&&d.after_release===null));
    if(productSpend!=null&&d.days.every(r=>r.spend_check&&(!r.spend_check.children||r.spend_check.product_cost!==null))){
      const included=d.days.filter(r=>r.spend_check.children>0);
      if(included.length)promoCheck(decimalAmount(String(productSpend))&&
        exactTotal(productSpend,included.map(r=>r.spend_check.product_cost)));
    }
    if(previous){
      promoCheck(same(d,previous,['published_at','evidence_id','covered_days','closed_days','intraday_days','observed_at','after_release'])&&
        pendingDays(previous)===pending&&partialDays(previous)===partial&&previous.days.every(r=>{
          const next=dates.get(r.day);
          return sameTarget(r,next)&&sameSpend(r,next)&&same(r,next,['received_at','after_release','report_provider'])&&partialReport(r)===partialReport(next)&&
            conversion.rows(next)<=conversion.rows(r)&&(r.status==='pending')===(next.status==='pending');
        }));
      if(previous.level===d.level)promoCheck(same(d,previous,['matched_days','status','unfiltered_total'])&&
        ((!q.selection_id&&d.selection_id!==previous.selection_id)||same(d,previous,['total','selection_id']))&&
        previous.days.every(r=>same(r,dates.get(r.day),['source_rows','status'])&&conversion.rows(r)===conversion.rows(dates.get(r.day))));
    }
    const ids=new Set(), scopes=new Set();
    const hasHistory=d.days.some(historicalConversion);
    const measures=(x,n)=>conversion.valid(x.metrics,n,conversion.rows(x),x.day?targeted(x):hasHistory)&&(n>0?measured(x.metrics)&&
      (n===1?(x.metrics.basis==='source'?(x.day?dates.get(x.day)?.report_provider!=='openapi':d.source!=='lingxing-openapi'):
        x.metrics.basis==='ratio_of_sums'&&(x.day?dates.get(x.day)?.report_provider==='openapi':d.source!=='lingxing-mcp')):
        x.metrics.basis==='ratio_of_sums'):x.metrics===null);
    for(const x of d.items) {
      const identity=x.campaign_id+'/'+(x.ad_group_id||'');
      const held=pendingDays(x),deferred=pendingRows(x);
      const missing=conversion.rows(x),delayed=conversion.days(x);
      const pricedRows=x.source_rows-deferred,pricedDays=x.observed_days-held;
      promoCheck(hash(x.id)&&!ids.has(x.id)&&!scopes.has(identity)&&id(x.campaign_id)&&
        (q.level==='groups'?id(x.ad_group_id):x.ad_group_id===null) &&
        (!q.campaign_id||q.campaign_id===x.campaign_id)&&(!q.ad_group_id||q.ad_group_id===x.ad_group_id)&&
        natural(x.source_rows)&&x.source_rows<=seen&&natural(x.observed_days)&&x.observed_days<=matched&&
        x.source_rows>=x.observed_days&&!!x.source_rows===!!x.observed_days&&
        natural(held)&&held<=matchedPending&&natural(deferred)&&deferred<=rawPending&&
        deferred>=held&&!!deferred===!!held&&natural(pricedDays)&&pricedDays<=matched-matchedPending&&
        pricedRows>=pricedDays&&pricedRows<=seen-rawPending&&!!pricedRows===!!pricedDays&&
        natural(delayed)&&delayed<=conversionDays&&delayed<=pricedDays&&missing<=conversionRows&&
        missing>=delayed&&!!missing===!!delayed&&pricedRows-missing>=pricedDays-delayed&&
        pricedRows-missing<=seen-rawPending-conversionRows&&
        x.configuration_only===(x.source_rows===0)&&measures(x,pricedRows)&&
        [x.group_name,x.campaign_name,x.state].every(s=>s==null||typeof s==='string')&&
        (x.configuration_day==null||iso(x.configuration_day)&&x.configuration_day>=d.start_date&&x.configuration_day<=d.end_date));
      ids.add(x.id);scopes.add(identity);
      if(q.review_days)verifyReview(x,dates,selected);
      else promoCheck(!Object.hasOwn(x,'review'));
      if(!selected)continue;
      promoCheck(same(x,selected,['id','campaign_id','ad_group_id','configuration_only','configuration_day',
        'source_rows','observed_days','campaign_name','group_name','state'])&&
        held===pendingDays(selected)&&deferred===pendingRows(selected)&&
        missing===conversion.rows(selected)&&delayed===conversion.days(selected)&&
        (x.metrics?same(x.metrics,selected.metrics,[...fields,'basis']):selected.metrics===null)&&
        Array.isArray(x.days)&&x.days.length===days);
      const checked=new Set(),detail=[];
      for(const item of x.days){
        const r=dates.get(item.day);
        promoCheck(r&&!checked.has(item.day)&&!Object.hasOwn(item,'spend_check')&&!Object.hasOwn(item,'sibling_check')&&
          sameTarget(r,item)&&same(r,item,['received_at','after_release'])&&
          (r.status==='missing'?item.source_rows===null:natural(item.source_rows)&&item.source_rows<=r.source_rows)&&
          partialReport(item)===partialReport(r)&&conversion.rows(item)<=conversion.rows(r)&&
          item.source_rows-conversion.rows(item)<=r.source_rows-conversion.rows(r)&&
          item.status===(r.status==='ready'&&!item.source_rows?'no_record':r.status)&&
          measures(item,item.status==='pending'?0:item.source_rows));
        checked.add(item.day);
        if(item.source_rows)detail.push(item);
      }
      const returned=detail.filter(r=>r.status!=='pending');
      promoCheck(detail.length===x.observed_days&&detail.reduce((n,r)=>n+r.source_rows,0)===x.source_rows&&
        returned.filter(r=>conversion.rows(r)>0).length===delayed&&returned.reduce((n,r)=>n+conversion.rows(r),0)===missing&&
        returned.length===pricedDays&&returned.reduce((n,r)=>n+r.source_rows,0)===pricedRows&&
        promoTotals(returned,x.metrics));
    }
    const listed=d.items.reduce((n,x)=>n+conversion.rows(x),0);
    promoCheck(listed<=conversionRows);
    verifyReportSelection(d,q,seen,rawPending,conversionRows,selected);
    if(!selected&&d.page===1&&!d.has_more&&(d.unfiltered_total==null||d.unfiltered_total===d.total)){
      promoCheck(listed===conversionRows);
      promoCheck(d.items.reduce((count,r)=>count+r.source_rows,0)===seen&&
        d.items.reduce((count,r)=>count+pendingRows(r),0)===rawPending);
      if(d.level==='groups'){
        const parent=(parentPage||previous)?.items.find(r=>r.campaign_id===q.campaign_id);
        promoCheck(parent&&parent.observed_days===matched&&parent.source_rows===seen&&
          pendingRows(parent)===rawPending&&pendingDays(parent)===matchedPending&&
          conversion.rows(parent)===conversionRows&&conversion.days(parent)===conversionDays&&
          promoTotals(d.items.filter(r=>r.metrics),parent.metrics));
      }else if(wholeProduct(d)){
        // A fully priced day total must agree with the unfiltered activity
        // list. A missing or partially priced day cannot prove a zero.
        const priced=d.days.filter(r=>r.source_rows>0&&r.status!=='pending');
        if(priced.length&&priced.every(r=>r.spend_check?.report_cost!=null)){
          const costs=d.items.filter(a=>a.metrics).map(a=>a.metrics.cost);
          promoCheck(costs.length&&costs.every(decimalAmount)&&exactTotal(0,[
            ...costs,...priced.map(r=>r.spend_check.report_cost).map(v=>v.startsWith('-')?v.slice(1):'-'+v)]));
        }
      }
    }
  }

  function promoValues(m,detail=false,waiting=false){
    if(!m)return Array(5).fill('—');
    const {figure,show}=window.PilotTermReport.figures;
    const metric=k=>{
      if(detail)return waiting&&m[k]===null?'—':figure(m,k);
      const text=show(m,k);
      if(text!=='—')return text;
      const mark=el('span','vp-promo-empty','—');
      mark.title='未返回或分母无效，可查看逐日表现中的来源说明';
      return mark;
    };
    const pair=(a,b)=>div('vp-promo-pair',strong(metric(a)),sub(metric(b)));
    return [pair('impressions','clicks'),pair('cost','cpc'),pair('orders','units'),strong(show(m,'sales')),pair('acos','roas')];
  }
  const promoHeaders=['曝光 / 点击','花费 / CPC','订单 / 件数','广告销售额','ACOS / ROAS'];
  function providerMatches(data,key){
    if(!Array.isArray(data.days))return false;
    if(data.source==='lingxing-mcp')return data.days.every(r=>r&&!Object.hasOwn(r,key));
    if(!['lingxing-openapi','lingxing-mixed'].includes(data.source))return false;
    const present=new Set();
    for(const row of data.days){
      if(!row)return false;
      if(row.status==='missing'){if(row[key]!==null)return false;continue;}
      if(!['openapi','mcp'].includes(row[key]))return false;
      present.add(row[key]);
    }
    return present.has('openapi')&&present.has('mcp')===(data.source==='lingxing-mixed');
  }
  function promoDay(r,source=r){
    if(source?.report_provider==='openapi')return 'OpenAPI · '+(r.status==='intraday'?
      (r.source_rows?'盘中有记录':'盘中无匹配'):promoLabels[r.status]);
    if(r.status==='pending')return r.source_rows?'已匹配 · 指标待返回':'待指标 · 未匹配到该商品';
    const count=r.source_rows>1?' '+num(conversion.rows(r))+' 行':'';
    if(liveConversion(r))return '盘中 · 转化待返回'+count;
    if(r.status==='intraday')return r.source_rows?'盘中有记录':'盘中无匹配';
    if(!targeted(source))return promoLabels[r.status];
    const gap=partialTarget(source);
    const state=historicalConversion(r)?'历史转化未返回'+count:promoLabels[r.status];
    return [state,' · ',mark(gap?'spend-target-gap':'spend-target-day',
      chip('子体定向 '+source.targeted_children+'/'+source.spend_check.children,gap?'vp-warn':''))];
  }
  function spendAmount(value){
    if(value==null)return '—';
    const [units,fraction='']=value.replace(/^-/,'').split('.');
    const digits=fraction.replace(/0+$/,'').padEnd(2,'0');
    const sign=value.startsWith('-')&&!zeroAmount(value)?'−':'';
    const node=el('span','vp-spend-value',sign+'$'+whole.format(BigInt(units))+'.'+digits);
    node.title='原值 '+value+' USD';
    return node;
  }
  // Aggregate once per verified product day, never from the current campaign
  // page. Keep at least cents and retain any sub-cent differences in the source.
  function spendSum(rows,key,source='spend_check') {
    const values=rows.map(r=>r[source]?.[key]).filter(v=>v!=null);
    if(!values.length)return null;
    const parts=values.map(v=>v.split('.'));
    const scale=Math.max(2,...parts.map(([,f=''])=>f.length));
    const total=parts.reduce((sum,[i,f=''])=>sum+BigInt(i+f.padEnd(scale,'0')),0n);
    const digits=(total<0n?-total:total).toString().padStart(scale+1,'0');
    return (total<0n?'-':'')+digits.slice(0,-scale)+'.'+digits.slice(-scale);
  }
  const comparableDay=r=>['matched','different'].includes(r.spend_check?.status);
  const partialDifference=r=>r.spend_check?.status==='incomplete'&&r.spend_check.different_children>0;
  function spendSummary(days){
    const comparable=days.filter(comparableDay);
    const changed=comparable.filter(r=>r.spend_check.status==='different').length;
    const subsets=days.filter(r=>r.sibling_check);
    const affected=subsets.reduce((n,r)=>n+BigInt(r.spend_check.compared_children),0n);
    const total=(name,label,key)=>{
      const known=days.filter(r=>r.spend_check?.[key]!=null);
      return mark(name,div('',sub(label+' · 有金额 '+num(known.length)+' / '+num(days.length)+' 天'),
        strong(spendAmount(spendSum(known,key))),
        key==='report_cost'&&subsets.length?mark('spend-subset',sub('另有 ',whole.format(affected),
          ' 个可比子体日 · 日报小计 ',spendAmount(spendSum(subsets,key,'sibling_check')),'（不叠加）')):
          sub(known.length?'有值日小计':'未取得金额')));
    };
    return mark('spend-summary',div('vp-spend-summary',
      total('spend-product','商品表现 SP','product_cost'),
      total('spend-report','独立推广日报 SP','report_cost'),
      mark('spend-comparable',div('',sub('同日可比 '+num(comparable.length)+' 天',
        comparable.length?' · 其中 '+num(changed)+' 天有差异':''),
        row('商品 ',strong(spendAmount(spendSum(comparable,'product_cost'))),
          '日报 ',strong(spendAmount(spendSum(comparable,'report_cost')))),
        sub(!comparable.length?'暂无双方金额齐全的日期':changed?
          '按日、按子体核对，差异不互相抵消。':'仅比较同日金额，未纳入缺值日期。')))));
  }
  function spendProof(r){
    const check=r.spend_check;
    const cells=[div('',strong(r.day),sub(promoDay(r))),num(r.source_rows)];
    if(!check)return [...cells,'—',div('','—',sub(r.received_at?time(r.received_at):'—')),'—',sub('未提供对照')];
    const changed=check.status==='different';
    const offset=changed&&zeroAmount(check.difference);
    const caption=offset?'子体差额相抵':costStatuses[check.status];
    const subset=r.sibling_check;
    const amount=k=>subset?mark('subset-'+k,sub('可比 ',num(check.compared_children),'/',num(check.children),
      ' 子体小计 ',spendAmount(subset[k]))):null;
    const cancelled=subset&&check.different_children>0&&zeroAmount(subset.difference);
    const label=check.different_children?sub(num(check.different_children),' 个子体需核实'):null;
    const result=mark('spend-'+check.status,div('vp-spend-result',
      chip(caption,changed||check.different_children?'vp-warn':check.status==='matched'?'vp-green':''),
      check.children&&check.compared_children<check.children?
        sub('可比 ',num(check.compared_children),' / ',num(check.children),' 个子体'):null,
      cancelled&&sub('可比子体差额相抵'),label));
    const product=div('vp-spend-reading',spendAmount(check.product_cost),
      sub(check.product_received_at?time(check.product_received_at):'—'),amount('product_cost'));
    const report=div('vp-spend-reading',spendAmount(check.report_cost),
      sub(r.received_at?time(r.received_at):'—',r.after_release?' · 发布后':''),amount('report_cost'));
    return [...cells,product,report,div(changed?'vp-spend-delta':'',spendAmount(check.difference),amount('difference')),result];
  }
  function promoReceipts(d,days){
    const hasProof=wholeProduct(d)&&days.some(r=>r.spend_check);
    const changed=hasProof?days.filter(r=>r.spend_check?.status==='different'):[];
    const offsets=changed.filter(r=>zeroAmount(r.spend_check.difference));
    const count=changed.reduce((n,r)=>n+r.spend_check.different_children,0);
    const extra=offsets.length?(changed.length===1?' · '+num(count)+' 个子体需核实':' · '+num(count)+' 个子体日需核实'):'';
    const alert=changed.length?mark('spend-alert',el('span','vp-spend-alert',
      'SP 花费有差异 · '+num(changed.length)+' 天'+extra)):null;
    // A missing sibling prevents a parent delta but cannot erase a confirmed
    // child difference. Keep these child-days separate from comparable days.
    const partialCount=hasProof?days.reduce((n,r)=>n+(r.spend_check?.status==='incomplete'
      ?r.spend_check.different_children:0),0):0;
    const partialAlert=partialCount?mark('spend-partial-alert',el('span','vp-spend-alert',
      'SP 部分可比日期 · 已确认 '+num(partialCount)+' 个子体日有差异')):null;
    const disclosure=el('details','vp-promo-evidence',el('summary','',alert,partialAlert,'查看逐日回执'));
    disclosure.ontoggle=()=>{
      if(!disclosure.open||disclosure.childElementCount>1)return;
      const rows=[...days].sort((a,b)=>b.day.localeCompare(a.day));
      if(!hasProof){
        disclosure.append(table(['美西日期','本范围匹配','来源行数','日报接收时间（美西）'],rows.map(r=>[
          r.day,promoDay(r),num(r.source_rows),r.received_at?time(r.received_at)+(r.after_release?' · 发布后':''):'—'])));
        return;
      }
      const pageSize=31,listing=div(''),counter=mark('spend-page',sub());
      const choices=[['all','全部日期'],['comparable','可比日期'],['different','可比日有差异'],
        ['matched','可比日一致'],['incomplete','未完全可比'],
        ...(rows.some(targeted)?[['targeted','子体定向']]:[]),
        ...(rows.some(partialTarget)?[['targeted-partial','部分子体定向']]:[]),
        ...(partialCount?[['partial-different','部分子体有差异']]:[]),
        ['no_match','未匹配商品'],['pending','指标待返回'],['missing','缺独立日报'],
        ...(rows.some(r=>!r.spend_check)?[['unknown','未提供核对']]:[])];
      const filter=mark('spend-filter',selector('SP 逐日核对状态',choices,'all',()=>show(1)));
      let page=1;
      const prev=mark('spend-prev',action('上一页',()=>show(page-1),'vp-soft'));
      const next=mark('spend-next',action('下一页',()=>show(page+1),'vp-soft'));
      disclosure.append(mark('spend-proof',div('vp-spend-proof',
        row(filter,counter,space(),prev,next),
        sub('按当前商品逐日核对全部 SP 花费，单位 USD。金额下方为各自的美西接收时间。两份回包可能不同步，差异原因待核实。'),
        listing)));
      function show(wanted){
        const kind=filter.value;
        const visible=rows.filter(r=>kind==='all'||kind==='comparable'&&comparableDay(r)||
          kind==='targeted'&&targeted(r)||kind==='targeted-partial'&&partialTarget(r)||
          kind==='partial-different'&&partialDifference(r)||(r.spend_check?.status||'unknown')===kind);
        const pages=Math.max(1,Math.ceil(visible.length/pageSize));
        page=Math.min(pages,Math.max(1,wanted));
        counter.textContent=num(visible.length)+' 天'+(pages>1?' · '+page+' / '+pages+' 页':'');
        prev.hidden=next.hidden=pages===1;
        prev.disabled=page===1;next.disabled=page===pages;
        const grid=table(['美西日期 / 匹配','来源行数','商品表现 SP 花费','推广日报 SP 花费','差额（商品 − 日报）','子体核对'],
          visible.slice((page-1)*pageSize,page*pageSize).map(spendProof),'没有符合该状态的日期。');
        listing.replaceChildren(grid);
      }
      show(1);
    };
    return disclosure;
  }
  function promoInfo(d,detail) {
    const days=detail?detail.days:d.days;
    const missed=d.expected_days-d.covered_days;
    const targets=d.days.filter(targeted).length,partialTargets=d.days.filter(partialTarget).length;
    const counts=detail?detail.observed_days:d.matched_days;
    const pending=pendingDays(d);
    const history=days.filter(historicalConversion).length,live=days.some(liveConversion);
    const held=detail?pendingDays(detail):d.days.filter(r=>r.status==='pending'&&r.source_rows>0).length;
    const basis=detail?.metrics?.basis==='source'?'领星原行':'按金额汇总';
    return div('vp-promo-info',row(
      chip('独立来源已取日报 '+d.covered_days+' / '+d.expected_days+' 天',missed||pending||d.intraday_days||partialTargets?'vp-warn':'vp-green'),
      counts>held&&sub('本范围匹配指标 ',num(counts-held),' 天'),
      targets>0&&mark('spend-targeted',chip('子体定向 '+targets+' 天'+(partialTargets?' · 其中部分覆盖 '+partialTargets+' 天':''),partialTargets?'vp-warn':'')),
      pending>0&&chip('待指标 '+num(pending)+' 天','vp-warn'),
      d.intraday_days>0&&chip('盘中 '+num(d.intraday_days)+' 天'+(live?' · 转化待返回':''),'vp-warn'),
      history>0&&mark('promo-history-incomplete',chip('历史转化未返回 '+num(history)+' 天','vp-warn')),
      missed>0&&sub('缺 ',num(missed),' 天回执，未补零'),
      !detail&&d.after_release&&chip('含版本发布后采集','vp-warn'),
      detail?.metrics&&sub(basis),space(),!detail&&promoReceipts(d,days)),
      sub(pending?'已收到推广商品清单，未返回的指标显示为横线。':'',
        history||live?'已返回花费计入小计，转化不全时销售额、订单和件数显示为横线。':
          counts>held&&(missed||pending||d.intraday_days||partialTargets)?'小计仅含已返回的指标。':'',
        targets?'子体定向不能证明广告组独占。':'',
        '按领星默认归因统计该商品，金额与活动列表分开计算。'));
  }
  function promoDailyRows(slot,d,item,executionButton,termsButton,dateFilter) {
    const rows=[...item.days].sort((a,b)=>b.day.localeCompare(a.day));
    const sources=new Map(d.days.map(r=>[r.day,r]));
    const list=div(''),pageSize=31;
    const proof=item.review;
    const recovery=recoveryHint(d,item,true);
    const filters=selector('日报日期筛选',[['all','全部日期'],
      ...(proof?.linked_dates.length?[['authorized','可查组操作 · '+proof.linked_dates.length+' 天']]:[]),
      ...(proof?.term_dates.length?[['words','有搜索词回执 · '+proof.term_dates.length+' 天']]:[]),
      ...(proof?.empty_term_dates?.length?[['empty-words','定向组空回执 · '+proof.empty_term_dates.length+' 天']]:[]),
      ...(recovery?[['recovery','补采待核 · '+recovery.reasons.size+' 天']]:[]),
      ['seen','有指标'],['pending','待指标'],
      ...(rows.some(liveConversion)?[['conversion','盘中转化待返回']]:[]),
      ...(rows.some(historicalConversion)?[['history-conversion','历史转化未返回']]:[]),['missing','缺回执'],
      ['absent','已取但无匹配'],['live','仅盘中']],dateFilter||'all',()=>show(1));
    function show(page) {
      const visible=rows.filter(r=>filters.value==='all'||filters.value==='authorized'&&proof?.linked_dates.includes(r.day)||
        filters.value==='words'&&proof?.term_dates.includes(r.day)||filters.value==='seen'&&r.metrics!==null||
        filters.value==='empty-words'&&proof?.empty_term_dates?.includes(r.day)||
        filters.value==='recovery'&&recovery?.reasons.has(r.day)||
        filters.value==='pending'&&r.status==='pending'||filters.value==='conversion'&&liveConversion(r)||
        filters.value==='history-conversion'&&historicalConversion(r)||
        filters.value==='missing'&&r.status==='missing'||filters.value==='absent'&&r.source_rows===0||
        filters.value==='live'&&r.status==='intraday');
      const entries=visible.slice((page-1)*pageSize,page*pageSize).map(r=>[
        div('',strong(r.day),sub(promoDay(r,sources.get(r.day))),r.metrics&&sub(r.metrics.basis==='source'?'领星原行':num(r.source_rows)+' 行合计'),
          proof?div('vp-review-links',executionButton(item,r),termsButton(item,r),recovery?.badge(r.day)):executionButton(item,r)),
        ...promoValues(r.metrics,true,conversion.rows(r)>0),r.received_at?div('',time(r.received_at),
          r.after_release&&sub('版本发布后采集')):'—']);
      list.replaceChildren(table(['美西业务日',...promoHeaders,'回执时间（美西）'],entries,'没有符合筛选的日期。'),
        pager({page,total:visible.length,page_size:pageSize},show));
    }
    slot.replaceChildren(div('vp-pad',row(strong(item.ad_group_id?'广告组逐日表现':'活动逐日表现'),
      sub(item.group_name||item.campaign_name||'名称未提供',item.ad_group_id?' · 组 ID '+item.ad_group_id:'',
        ' · 活动 ID ',item.campaign_id),space(),filters),
      promoInfo(d,item)),list);
    show(1);
  }

  // Both entry points read the same independent group feed. The product
  // receipt identifies a group, never a product share of its operations.
  const directoryLedgers=new WeakMap();
  function groupExecution(slot,ad,start,end,published,fromReport=false,product=null,directoryState=null) {
    const pin=ctx,scope={ad_type:ad.ad_type,campaign_id:ad.campaign_id,group_id:ad.ad_group_id,
      start_date:start,end_date:end};
    const controller=new AbortController();
    loading.set(slot,controller);
    const active=()=>ctx===pin && slot.isConnected && !controller.signal.aborted;
    return window.PilotExecution.mount(slot,{
      store:pin.store_id,release:pin.release_id,stage:pin.stage,current:active,fromReport,
      ...(directoryState?{directoryCalendar:true}:{}),
      request:async path=>{
        if(directoryState)directoryLedgers.delete(directoryState);
        const binding=product?{parent_asin:product.parent_asin,child_asin:product.child_asin,
          category:product.category||'ALL'}:{};
        const data=await get(path,{...scope,profile_id:ad.profile_id,...binding},controller.signal);
        if(!active() || Object.keys(scope).some(k=>data[k]!==scope[k]) ||
          product&&Object.keys(binding).some(k=>(data.product_scope?.[k]??null)!==(binding[k]??null))||
          published && (data.published_at!==published || data.source!=='lingxing-mcp') ||
          !Array.isArray(data.items) || data.items.some(x=>x.ad_type!==scope.ad_type||x.campaign_id!==scope.campaign_id||
            !(x.group_id===scope.group_id||x.group_id===null&&x.object_type==='campaign')))
          throw Error('广告操作范围已经变化');
        if(directoryState)directoryLedgers.set(directoryState,data);
        return data;
      }
    },scope);
  }

  function promotionReport(panel,scope,productSpend,closeReport,campaign,automatic=false,mountTerms) {
    const pin=ctx,stack=[];
    const sessions=new Map();
    const enhanced=trial()&&window.RuiyiFocus.release_kind==='focus'&&!!window.PilotSpFilters?.create;
    const apiScope={...scope,category:scope.category||'ALL',unassigned:!!scope.unassigned,ad_type:'SP'};
    const active=()=>pin===ctx&&panel.isConnected;
    const back=mark('promo-back',action('← 返回活动列表',()=>{
      if(!active())return;
      if(stack.length<2)return closeReport();
      const last=stack.pop();
      last.panel.remove();prune();
      reveal(stack.at(-1));
    },'vp-soft'));
    const heading=strong('推广商品日报'),basis=chip('领星默认归因','vp-green'),dates=sub(range(),' · USD');
    const refresh=mark('promo-refresh',link('重新读取',reset));
    const head=row(back,heading,chip('SP'),basis,space(),dates,refresh);
    const autoNotice=automatic&&mark('promo-auto',sub('本期 OpenAPI 活动目录未匹配，已打开该商品的 SP 推广商品日报。'));
    function reveal(state) {
      back.textContent=state.backLabel;
      heading.textContent=state.words?'本组搜索词':state.execution?(trial()?'操作时间轴':'本组预算与出价'):'推广商品日报';
      basis.hidden=refresh.hidden=!!(state.execution||state.words);
      if(autoNotice)autoNotice.hidden=stack.length>1;
      dates.textContent=(state.day?state.day+' · 美西':range())+' · USD';
      state.panel.hidden=false;
      main.scrollTop=state.position;
      state.focus?.focus?.({preventScroll:true});
    }
    function reset(){
      if(!active())return;
      stack.length=0;
      panel.replaceChildren(div('vp-pad vp-promo-head',head,autoNotice));prune();
      enter({level:'campaigns',page:1,page_size:20,...(campaign?binding(campaign):{}),
        ...(enhanced?{targeted_as_of:'latest'}:{})});
    }
    function push(backLabel,execution=false,day,words=false) {
      const parent=stack.at(-1);
      if(parent){
        parent.position=main.scrollTop;
        parent.focus=document.activeElement;
        parent.panel.hidden=true;
      }
      const state={panel:div('vp-promo-page'),position:0,backLabel,execution,day,words};
      stack.push(state);
      panel.append(state.panel);
      reveal(state);
      return state;
    }
    function enter(q,previous,selected,dateFilter) {
      if(!active())return;
      const state=push(!stack.length?'← 返回活动列表':selected&&q.level==='groups'?'← 返回日报广告组':'← 返回日报活动');
      // A directory shortcut opens groups in this same frame. Keep its
      // campaign total even when the next request is a filtered group page.
      let parentPage=previous?.level==='campaigns'?previous:null;
      function read(params,prior) {
        if(!active()||stack.at(-1)!==state)return;
        const query={...apiScope,...params,...(enhanced&&params.level==='groups'?{review_days:1}:{})};
        return fill(state.panel,signal=>get(promoSource,query,signal),d=>{
          if(!window.PilotTermReport?.figures)throw Error('日报组件版本不一致，请刷新页面。');
          verifyPromo(d,query,prior,selected,productSpend,parentPage);
          // Build links only after the product, release, dates, evidence and
          // group identity have passed verification. A configuration is not a receipt.
          function termsButton(item,receipt,fromLog=false){
            const r=item.review,day=receipt?.day;
            if(!r?.term_dates.length||!mountTerms||!window.PilotTermReport?.mount||
               day&&!r.term_dates.includes(day))return null;
            const days=day?[day]:r.term_dates;
            const count=days.length;
            const limited=!day&&count<d.expected_days;
            const shared=r.shared_dates.some(date=>days.includes(date));
            const empty=(r.empty_term_dates||[]).filter(date=>days.includes(date)).length;
            const label=day?(empty?'定向组空回执':'当日搜索词'):'搜索词'+(limited?' · '+num(count)+' 天':'')+
              (empty?' · 含空回执 '+num(empty)+' 天':'');
            const open=mark(day?'promo-day-terms':'promo-terms',action(
              label,()=>{
              if(!active()||!open.isConnected||stack.at(-1)?.panel.contains(open)!==true)return;
              const link=push(fromLog?'← 返回操作时间轴':day?'← 返回广告组逐日表现':'← 返回日报广告组',
                              false,day,true);
              const slot=mark('promo-group-terms',div('vp-linked-terms'));
              const intro=div('vp-review-intro',row(strong(item.group_name||'广告组 '+item.ad_group_id),
                shared&&chip('共享组表现','vp-warn'),space(),sub('已核关联且有词回执 ',num(count),' / ',
                  day?'1':num(d.expected_days),' 天')),
                sub(shared?'共享日期按整组统计，不能分给某个子体。':'按商品与本组有投放关联的日期统计。',
                  limited?'仅展示范围内已核实日期，缺少凭证的日期不补零。':''));
              link.panel.replaceChildren(intro,slot);
              return mountTerms(slot,{item,day,published:d.published_at,cutoff:d.targeted_as_of,
                active:()=>stack.at(-1)===link&&active()});
            },day?'vp-link':'vp-teal'));
            open.title=empty?'已核实的定向组查询没有返回原词明细，不能据此判断无点击或无花费。':
              '查看该商品在已核实关联日的组内用户搜索原词';
            return open;
          }
          function executionButton(item,receipt) {
            if(!window.PilotExecution?.mount||d.level!=='groups'||item.configuration_only||
                !item.source_rows||receipt&&!receipt.source_rows)return null;
            const proof=item.review;
            if(proof){
              if(receipt&&!proof.linked_dates.includes(receipt.day))return null;
              if(!receipt&&!proof.linked_dates.length){
                return mark('promo-target-note',sub(proof.status==='unavailable'?'本组归属暂未核实':
                  item.pending_days===item.observed_days?'指标待回，暂无已核实的投放日':
                  item.metrics?.clicks>0?'本品有点击，未核实整组归属':
                  d.days.filter(r=>r.source_rows).every(targeted)?'仅有商品定向明细，未核实整组归属':'暂无可核实的商品投放日'));
              }
              if(!receipt&&proof.linked_dates.length<d.expected_days){
                return mark('promo-review-dates',action('选日期看操作 · '+num(proof.linked_dates.length)+' 天',()=>{
                  if(!active()||stack.at(-1)!==state)return;
                  return enter({...next,detail_id:item.id},d,item,'authorized');
                },'vp-soft'));
              }
            }else if(receipt?targeted(receipt):d.days.some(targeted)){
              return mark('promo-target-note',sub(receipt||d.expected_days===1?
                '定向记录不能证明整组归属':'含定向日，请在逐日表现中选择有整组依据的日期。'));
            }
            const day=receipt?.day;
            const button=mark(day?'promo-day-execution':'promo-execution',action(trial()?'操作时间轴':'本组预算与出价',()=>{
              if(!active()||stack.at(-1)!==state||!button.isConnected)return;
              const detail=push(day?'← 返回广告组逐日表现':'← 返回日报广告组',true,day);
              const slot=mark('promo-execution-view',div('vp-pad'));
              const held=day?receipt.status==='pending':pendingDays(item)>0;
              const single=receipt||(d.expected_days===1?d.days[0]:null);
              const owner=scope.child_asin||scope.parent_asin;
              const chooseDate=()=>{
                if(!active()||stack.at(-1)!==detail)return;
                stack.pop();detail.panel.remove();prune();reveal(state);
                return enter({...query,evidence_id:d.evidence_id,detail_id:item.id},d,item);
              };
              const intro=trial()?div('vp-pad',
                row(strong(item.group_name||'广告组 '+item.ad_group_id),
                  sub('活动 ID ',item.campaign_id,' · 组 ID ',item.ad_group_id),space(),termsButton(item,receipt,true),
                  !single&&mark('promo-choose-date',link('从逐日表现选日期 →',chooseDate))),
                single?mark('promo-execution-spend',row(
                  sub(scope.child_asin?'子体 ':'父体 ',owner,' · ',single.day,' 在本组的 SP 花费'),
                  strong(spendAmount((receipt||item).metrics?.cost??null)),
                  sub(held?'指标待返回 · 仅核实关联':'推广商品日报 · 领星默认归因',
                    single.status==='intraday'?' · 盘中':'',' · 美西接收 ',time(single.received_at)))) :
                  sub('商品 ',owner,' · ',item.observed_days,' / ',d.expected_days,' 天有推广记录。按具体日期可查看该日花费和活动快照。'),
                sub('以下按操作对象核对，活动预算和出价不计作商品花费。')) :
                div('vp-pad',strong(item.group_name||'广告组 '+item.ad_group_id),
                  sub('活动 ID ',item.campaign_id,' · 组 ID ',item.ad_group_id),
                  note(day?'当日有该商品的推广记录。':'该商品在所选区间有 '+item.observed_days+' / '+d.expected_days+' 天的推广记录。',
                    held?'待指标记录仅用于确认关联。':'',
                    '以下为整组及所属活动的独立操作，不能据此认定是该商品的调价或花费。'));
              detail.panel.replaceChildren(intro,slot);
              return groupExecution(slot,{ad_type:d.ad_type,profile_id:query.profile_id,
                campaign_id:item.campaign_id,ad_group_id:item.ad_group_id},day||d.start_date,day||d.end_date,
                d.published_at,trial(),proof?scope:null);
            },day?'vp-link':'vp-soft'));
            return button;
          }
          if(selected)return promoDailyRows(state.panel,d,d.items[0],executionButton,termsButton,dateFilter);
          const groups=d.level==='groups',incomplete=d.closed_days!==d.expected_days;
          const next={...query,evidence_id:d.evidence_id,
            ...(enhanced?{targeted_as_of:d.targeted_as_of,selection_id:d.selection_id}:{})};
          // The OpenAPI list cannot attest a default-attribution campaign total.
          // Pin just this campaign in the independent report before opening its groups.
          if(campaign&&!groups){
            promoCheck(d.total<=1);
            if(d.total===1){
              parentPage=d;
              return read({...reportBase(next),level:'groups'},d);
            }
          }
          // The list has counts but no per-item dates until the detail call.
          // Avoid ascribing a missing conversion to either source on a mixed range.
          const delayedLabel=d.days.some(historicalConversion)?
            (d.days.some(liveConversion)?'转化不完整':'历史转化未返回'):'转化待返回';
          const rows=d.items.map(item=>{
            const recovery=recoveryHint(d,item);
            const drill=()=>enter({...next,detail_id:item.id},d,item);
            const name=groups?item.group_name:item.campaign_name;
            const id=groups?item.ad_group_id:item.campaign_id;
            const config=item.configuration_day?sub(md(item.configuration_day),' 快照 · ',stateName(item.state)):null;
            const held=pendingDays(item),waiting=conversion.days(item);
            const days=held?sub(item.metrics?num(item.observed_days-held)+' 天有指标 · '+held+' 天待返回':
              '已关联 '+num(pendingRows(item))+' 条推广记录'):item.metrics?sub(num(item.observed_days),' 天 · ',num(item.source_rows),' 行'):sub('无匹配明细');
            const showGroups=()=>enter({...reportBase(next),level:'groups',campaign_id:item.campaign_id},d);
            return [div('vp-name',action(strong(name||id),groups?drill:showGroups,'vp-title'),
              sub('ID ',id),config,item.review?.shared_dates.length>0&&
                mark('promo-shared',chip('共享组 · '+num(item.review.shared_dates.length)+' 天','vp-warn'))),
              div('',chip(item.configuration_only?'仅配置':held?(item.metrics?'已取小计 · 待指标':'待指标'):waiting?delayedLabel:
                incomplete||item.period_status==='partial'?'已取小计':'区间合计',
                item.configuration_only||held||waiting?'vp-warn':incomplete||item.period_status==='partial'?'':'vp-green'),days),
              ...promoValues(item.metrics),
              div('vp-ad-actions',mark('promo-days',action('逐日表现',drill,'vp-soft')),
                executionButton(item),termsButton(item),recovery?.badge(),
                item.review?.linked_dates.some(day=>!recovery?.reasons.has(day))&&!item.review.term_dates.length&&
                  sub(item.review.term_status==='unavailable'?'搜索词回执待核实':'关联日尚无正式搜索词回执'),
                !groups&&mark('promo-groups',action('广告组',showGroups,'vp-teal')),
                enhanced&&item.source_rows>0&&(!groups||item.review?.linked_dates?.length>0)&&canReadSettings(scope)&&
                  mark('promo-settings',action('投放设置',()=>showSettings({...item,ad_type:'SP'},scope,d.published_at),'vp-soft')))];
          });
          const filtered=d.total<d.unfiltered_total;
          const blank=filtered?'没有符合当前条件的记录，请调整或清空筛选。':
            !d.covered_days?'所选区间未取得推广商品日报，不能据此判断没有投放。':
            campaign?'该活动与所选商品在已取得的日报中没有匹配记录。':'该商品在已取得的日报中没有匹配记录。';
          const scopeCount=filtered?num(d.total)+' / '+num(d.unfiltered_total)+(groups?' 个广告组':' 个活动'):
            d.total?num(d.total)+(groups?' 个广告组':' 个活动'):
            d.closed_days<d.expected_days?'独立日报覆盖不完整':'本商品无匹配记录';
          const caption=groups||campaign?row(strong(groups?'广告组':'推广活动'),
            sub(campaign?.name?campaign.name+' · ':'','活动 ID ',d.campaign_id),space(),groups&&sub(scopeCount)):
            row(strong('推广活动'),sub(scopeCount),space(),
              sub(d.observed_at?'美西接收至 '+time(d.observed_at):'尚无日报回执'));
          const summary=wholeProduct(d)&&d.days.some(r=>r.spend_check)?spendSummary(d.days):null;
          let toolbar=null;
          if(enhanced&&d.selection_id){
            const key=d.level+'|'+(d.campaign_id||'');
            if(!sessions.has(key))sessions.set(key,{});
            const live=()=>active()&&stack.at(-1)===state&&toolbar?.isConnected;
            toolbar=window.PilotSpFilters.create({data:d,session:sessions.get(key),current:live,
              apply:filters=>{if(live())return read({...reportBase(next),...filters},d);},
              download:()=>exportReport(next,d,live)});
          }
          const subtotal=filtered&&d.total?mark('promo-subtotal',row(
            strong('筛选后有值花费'),spendAmount(d.selection_totals.cost),
            sub(num(d.selection_totals.priced_items),' 条有金额 · 上方回执仍按筛选前范围展示'))):null;
          state.panel.replaceChildren(div('vp-pad',caption,summary,promoInfo(d),toolbar,subtotal),
            table([groups?'广告组':'广告活动','匹配范围',...promoHeaders,'操作'],rows,blank),
            ...(d.total?[pager(d,page=>read({...next,page},d))]:[]));
        });
      }
      return read(q,previous);
    }
    reset();
  }

  // Only evidence that can establish the selected product's campaign links
  // belongs here. Log, negative and rule gaps do not mean a missing directory.
  function campaignCoverage(data,filters) {
    const {profiles,settings,reports}=data.coverage;
    const m=data.meta,types={SP:[48,50,49],SB:[54,57,55],SD:[60,62,61]};
    const requested=m.ad_type==='ALL'?Object.keys(types):[m.ad_type];
    const accounts=profiles.filter(id=>id&&(!m.profile_id||id===m.profile_id));
    const usable=r=>r?.batch_id&&['captured','empty'].includes(r.state);
    // The batch completion day can differ from the page that held the ASIN.
    // Old single-page responses have only the one receipt timestamp.
    const inPeriod=days=>Array.isArray(days)&&days.every((day,i)=>typeof day==='string'&&
      /^\d{4}-\d\d-\d\d$/.test(day)&&Number.isFinite(Date.parse(day))&&
      new Date(day).toISOString().slice(0,10)===day&&(!i||day>days[i-1]))&&
      days.some(day=>day>=m.start_date&&day<=m.end_date);
    const supports=(links,id,channel)=>{
      if(!usable(links))return false;
      if(!m.parent_asin&&!m.unassigned&&m.category==='ALL')return true;
      if(links.state!=='captured')return false;
      const days=Object.hasOwn(links,'observed_days')?links.observed_days:
        links.pages===1?[links.observed_at?.slice(0,10)]:[];
      if(inPeriod(days)&&(!Number.isSafeInteger(links.pages)||days.length<=links.pages))return true;
      return data.items.some(ad=>ad.profile_id===id&&ad.ad_type===channel&&
        ad.links?.some(l=>l.source==='snapshot'&&l.snapshot_batch_id===links.batch_id&&
          isAsin(l.child_asin)&&ad.child_asins?.includes(l.child_asin)&&
          (!m.child_asin||l.child_asin===m.child_asin)&&(!m.parent_asin||l.parent_asin===m.parent_asin)&&
          (!m.unassigned||l.parent_asin===null)&&inPeriod(l.observed_days)));
    };
    const gaps=new Set();
    let present=data.total>0;
    if(!accounts.length)gaps.add('广告账号的活动与商品关联回执');
    for(const id of accounts){
      const source=endpoint=>settings.find(r=>r.profile_id===id&&r.endpoint_id===endpoint);
      for(const channel of requested){
        const [campaign,product,group]=types[channel];
        const list=source(campaign),links=source(product);
        if(usable(list))present=true;
        else gaps.add(channel+' 活动清单');
        if(supports(links,id,channel))present=true;
        else gaps.add(channel+' 商品关联快照');
        if(filters.group_name&&!usable(source(group)))gaps.add(channel+' 广告组名称');
      }
      if(filters.portfolio_name&&!usable(source(47)))gaps.add('广告组合名称');
      if(requested.includes('SP')){
        const dates=new Set(reports.filter(r=>r.profile_id===id&&r.endpoint===spProductReport&&
          r.day>=m.start_date&&r.day<=m.end_date&&r.scope_id&&usable(r)).map(r=>r.day));
        if(dates.size)present=true;
        if(dates.size!==(Date.parse(m.end_date)-Date.parse(m.start_date))/86400000+1)
          gaps.add('SP 推广商品逐日回执');
      }
    }
    const state=gaps.size?(present?'活动覆盖不完整':'未取得活动依据'):'';
    const live=requested.includes('SP')&&reports.some(r=>accounts.includes(r.profile_id)&&liveProduct(r));
    return {
      label:(data.total?(state?'已匹配 '+num(data.total)+' 个活动 · '+state:num(data.total)+' 个活动'):
        state||'当前筛选无匹配活动')+(live?' · 含盘中回执':''),
      empty:state?'所选范围缺少可用的'+[...gaps].join('、')+'。无法据此判断该商品是否投放，商品表现和独立日报另行核对。':
        '当前商品、日期和筛选条件下没有匹配的活动。'
    };
  }

  // Keep the server result pinned while a search is being edited. The
  // original page boundaries still apply when the operator restores it.
  function adPager(data,turn,dirty,emptyLabel){
    const controls=pager(data,page=>{
      if(controls.isConnected&&!dirty())turn(page);
    },emptyLabel);
    const buttons=Array.from(controls.querySelectorAll?.('button')||[],b=>[b,b.disabled]);
    return {controls,sync:()=>{
      const pending=dirty();
      for(const [b,locked] of buttons)b.disabled=locked||pending;
    }};
  }

  function campaignList(slot,scope,productSpend,mountTerms) {
    const saved=[];
    const standard=div('vp-standard'),report=mark('promo-report',div('vp-promo'));
    const pin=ctx,iso=window.PilotTermReport?.figures?.iso;
    let untouched=trial()&&iso?.(pin.start_date)&&iso(pin.end_date)&&pin.start_date<=pin.end_date&&
      Date.parse(pin.end_date)-Date.parse(pin.start_date)<365*86400000&&
      (!pin.operating_window?.start_date||pin.start_date>=pin.operating_window.start_date)&&
      (!pin.operating_window?.end_date||pin.end_date<=pin.operating_window.end_date);
    // Never replace a filter being edited, even if the first response arrives
    // before its submit event. Returning to the directory is also deliberate.
    if(untouched)for(const event of ['input','change','click','submit']){
      standard.addEventListener(event,()=>{untouched=false;},{capture:true,once:true});
    }
    report.hidden=true;
    slot.replaceChildren(standard,report);
    function openReport(origin,campaign,automatic=false){
      if(!slot.isConnected||standard.hidden)return;
      untouched=false;
      const position=main.scrollTop;
      standard.hidden=true;
      report.hidden=false;
      promotionReport(report,scope,productSpend,()=>{
        report.hidden=true;
        report.replaceChildren();prune();
        standard.hidden=false;
        main.scrollTop=position;
        (origin.isConnected?origin:launch).focus({preventScroll:true});
      },campaign,automatic,mountTerms);
    }
    const launch=mark('product-daily',action('SP 推广商品日报 · 领星默认归因',()=>openReport(launch),'vp-teal'));
    function rosterButton(windowDays,campaignId){
      const module=window.PilotTimingRoster;
      if(!module||!trial()||window.RuiyiFocus.release_kind!=='focus'||!pin.published_at)return null;
      const direct=campaignId!==undefined;
      if(direct&&!window.PilotTermReport?.figures?.id(campaignId))return null;
      const valid=()=>ctx===pin&&button.isConnected&&!standard.hidden&&!slot.hidden;
      const button=mark(direct?'campaign-strategy':'timing-roster',action(direct?'查分时策略':'分时策略',()=>{
        if(!valid())return;
        const source={...pin,parent_asin:scope.parent_asin,child_asin:scope.child_asin,
          day:pin.published_at.slice(0,10)};
        module.open({pin:source,origin:button,campaignId,read:async (signal,observedDay)=>{
          const params=new URLSearchParams({store_id:pin.store_id,release_id:pin.release_id});
          if(observedDay)params.set('observed_day',observedDay);
          const r=await fetch('/api/v2/ads/timing-roster?'+params,
            {signal,cache:'no-store',credentials:'same-origin',redirect:'error'});
          if(!r.ok||!valid())throw Object.assign(Error('timing_roster_unavailable'),{status:r.status});
          return r.json();
        },readPrior:async (signal,beforeDay)=>{
          if(!valid())throw Error('expired');
          const params=new URLSearchParams({store_id:pin.store_id,release_id:pin.release_id,before_day:beforeDay});
          const r=await fetch('/api/v2/ads/timing-roster?'+params,
            {signal,cache:'no-store',credentials:'same-origin',redirect:'error'});
          if(!r.ok||!valid())throw Object.assign(Error('previous_roster_unavailable'),{status:r.status});
          return r.json();
        },readLogs:async (signal,query)=>{
          if(!valid()||query.release_id!==pin.release_id||query.store_id!==pin.store_id)throw Error('expired');
          const r=await fetch('/api/v2/ads/timing-budget-log?'+new URLSearchParams(query),
            {signal,cache:'no-store',credentials:'same-origin',redirect:'error'});
          if(!r.ok||!valid())throw Object.assign(Error('timing_log_unavailable'),{status:r.status});
          return r.json();
        },onSelect:(item,logDay)=>{
          if(!valid()||!window.PilotTermReport?.figures?.id(item.campaign_id))return;
          const jump={search:item.campaign_id,window:windowDays};
          if(!window.PilotTermReport.figures.iso(logDay)||logDay<pin.start_date||logDay>pin.end_date)logDay=null;
          const same=scope.child_asin?item.children.includes(scope.child_asin):item.parents.includes(scope.parent_asin);
          if(same){show(jump,undefined,false,item.campaign_id,logDay);return;}
          const target=item.parents[0];
          if(!allowed(target,'parent'))return;
          open({...pin,asin:target,boundParent:target,parent_asin:target,child_asin:null,level:'parent',unassigned:false,
            matrixPin:null,matrixItem:null,tab:'campaigns',core:false,campaignJump:{...jump,logDay}});
        }});
      },direct?'vp-link':'vp-soft'));
      button.title=direct?'按活动编号查本版观测到的分时模板及同模板活动':'查看本版试点商品已绑定的分时模板及对应活动';
      if(direct)button.setAttribute('aria-label','查分时策略 · 活动 '+campaignId);
      return button;
    }
    launch.title='查看同一商品和日期的全部 SP 独立日报，不沿用活动筛选或归因窗';
    const show=(options={},previous,first=false,locate,logDay)=>{
      if(!first)untouched=false;
      const params={page:1,page_size:size,ad_type:'ALL',window:7,...scope,...options};
      if(trial())params.ad_type='SP';
      const query=search(trial()?'活动、广告组或 ID':'活动、组、关键词、否词或 ID',params.search,search=>reload({search}));
      const input=query.firstElementChild;
      const active=()=>ctx===pin&&query.isConnected&&!slot.hidden&&!standard.hidden;
      const reload=patch=>{
        if(active())show({...params,search:input.value.trim(),page:1,...patch});
      };
      const groups=[];
      const pending=()=>input.value.trim()!==(params.search||'');
      const dirty=()=>pending()||groups.some(changed=>changed());
      let verified=false,exp,paging;
      const ready=()=>active()&&verified&&!dirty();
      const select=k=>{
        const [label,...choices]=adFields[k];
        return selector(label,choices,params[k]||'ALL',v=>reload({[k]:v}));
      };
      const tags=[];
      for (const [k,v] of Object.entries(params)) {
        if (!v || v==='ALL' || v==='complete'||trial()&&k==='ad_type') continue;
        let title='';
        if (k==='spend_state'&&v==='UNKNOWN') title=unknownSpend(params.metric_scope==='observed');
        else if (adFields[k]) title=adFields[k].slice(1).find(([id])=>id===v)?.[1];
        else if (adText[k]||k==='search') title=(adText[k]||'搜索')+' · '+v;
        else if(k==='metric_scope') title='包含小计';
        else if(/_(min|max)$/.test(k)) title=adRanges[k.slice(0,-4)]+(k.endsWith('_min')?' ≥ ':' ≤ ')+v;
        if (title) tags.push(action(title+' ×',()=>reload({[k]:undefined}),'vp-filter-chip'));
      }
      const results=div('vp-results'),total=sub('更新中…');
      const scheme=selector('本次常用筛选',[['','常用筛选'],...saved.map((v,i)=>[String(i),v.name])],'',i=>{
        if(active()&&i!==''&&saved[Number(i)])show(saved[Number(i)].options);
      });
      const save=mark('save-ads',action('保存筛选',()=>{
        if(!ready())return sync();
        saveScheme(saved,scheme,params,ready);
      },'vp-soft'));
      const notice=mark('ads-draft',sub());
      notice.setAttribute('role','status');
      function sync(){
        const edited=dirty();
        notice.hidden=!edited;
        notice.textContent=!edited?'':pending()?'活动搜索尚未应用，请先搜索或重置。':
          '广告组搜索尚未应用，请先搜索或恢复原条件。';
        if(edited)scheme.value='';
        save.disabled=!verified||edited;
        if(exp){
          if(edited)loading.get(exp)?.abort();
          exp.disabled=edited||loading.has(exp);
        }
        paging?.sync();
      }
      for(const event of ['input','change'])input.addEventListener(event,sync);
      sync();
      const controls=row(rosterButton(params.window),scheme,save);
      const toolbar=row(query,
        ...(trial()?['state','targeting']:['ad_type','state','targeting']).map(select),
        mark('filter-ads',action('高级筛选',()=>advancedFilters(params,reload),'vp-primary')),link('重置',()=>show()),notice);
      const scopeNote=trial()&&sub('仅列试点商品的 SP 活动。组内记录须单独核实归属，SB、SBV 分摊金额见“商品表现与渠道”。');
      const attribution=div('vp-attr-picker',sub('SP OpenAPI 归因窗'),windows(params.window,window=>reload({window})));
      standard.replaceChildren(div('vp-pad',row(strong(trial()?'SP 活动列表':'活动列表'),total,launch,space(),controls,
        attribution),toolbar,tags.length?row(tags):null,
        scopeNote),results);
      fill(results,signal=>get('ads/campaigns',{...params,summary_only:true},signal,previous),data=>{
        const coverage=campaignCoverage(data,params);
        if(budgetColumn(data))scopeNote.textContent='仅展示归属已核实的预算。日预算与分时基准分别取自 OpenAPI 和 MCP，按观测时点列示，不累加。横线表示暂无可核实数据。';
        total.textContent=coverage.label;
        if(data.total) {
          exp=mark('export-ads',action('导出筛选结果',async()=>{
            if(!ready()||loading.has(exp))return sync();
            try{await exportAds(exp,data,params);}finally{sync();}
          },'vp-teal'));
          controls.append(exp);
        }
        const observed=params.metric_scope==='observed';
        const byPerformance=Object.keys(params).some(k=>/^(spend|orders|acos)_/.test(k)&&params[k]&&!['ALL','UNKNOWN'].includes(params[k]));
        paging=adPager(data,page=>{if(ready())show({...params,page},data);},dirty,'暂无可列出的记录');
        const directory={groups,sync,locate,logDay,strategy:id=>rosterButton(params.window,id)};
        results.replaceChildren(adTable(data,false,scope,params.window,openReport,coverage.empty,mountTerms,directory),
          byPerformance&&!observed&&data.total===0?note('当前只筛选完整区间。若要查看已有部分，在高级筛选中勾选包含小计。'):div(''),
          paging.controls,evidence(data));
        verified=true;
        sync();
        // Search also matches names, groups and substrings. Only a unique,
        // exact activity in this product and release may open its log.
        if(locate&&ready()&&params.search===locate){
          if(directory.history&&data.items.filter(item=>item.campaign_id===locate).length===1){
            directory.history.click();
            directory.history.focus({preventScroll:true});
            directory.history.scrollIntoView({block:'nearest'});
          }else{
            results.prepend(note('当前商品和日期下未定位到该活动的预算记录。请核对日期或商品范围。'));
          }
        }
        if(untouched&&first&&pin===ctx&&!slot.hidden&&!standard.hidden&&!modal&&
            !data.total&&data.page===1&&data.meta.summary_only===true&&data.meta.ad_type==='SP'){
          openReport(launch,undefined,true);
        }
      });
    };
    const jump=pin.campaignJump;
    delete pin.campaignJump;
    if(jump&&window.PilotTermReport?.figures?.id(jump.search)&&[1,7,14,30].includes(jump.window))
      show({search:jump.search,window:jump.window},undefined,false,jump.search,jump.logDay);
    else show({},undefined,true);
  }

  function adTable(data, groups, scope, w, openReport, emptyReason, mountTerms, drafts) {
    const rows = [];
    const showBudget=!groups&&budgetColumn(data);
    for (const ad of data.items) {
      const m = ad.metrics || ad.observed_metrics;
      const coverage = ad.product_coverage;
      const missing = coverage ? coverage.requested_days - coverage.available_days : 0;
      const original = groups ? data.campaigns?.[ad.campaign_ref] : ad.snapshot;
      const name = ad.name || (groups ? ad.ad_group_id : ad.campaign_id);
      const subtitle = groups ? sub('组 ', ad.ad_group_id, ' · ', ad.campaign_name || ad.campaign_id,
        !trial()&&original?.budget?.amount == null ? ' · 预算待核' : '')
        : trial()?sub('活动 ID ',ad.campaign_id):sub(budget(original), ad.daypart?.executed_changes?.DAYPART_BUDGET
          ? ' · 已见分时预算变动 ' + ad.daypart.executed_changes.DAYPART_BUDGET + ' 条日志' : '',
          ad.daypart?.campaign_log_days != null && sub('活动日志覆盖 ',ad.daypart.campaign_log_days,' / ',ad.daypart.requested_days,' 天'));
      const childrenSlot = mark('group-list', div('vp-child'));
      const cell = el('td', '', childrenSlot);
      cell.colSpan = showBudget?9:8;
      const more = el('tr', 'vp-more', cell);
      more.hidden = true;
      let loaded=false,groupSearch='',groupState='ALL',groupInput,groupPaging;
      const groupResults=div('vp-groups');
      const groupDraft=()=>!more.hidden&&groupInput?.isConnected&&groupInput.value.trim()!==groupSearch;
      function groupsPage(page=1,previous) {
        const filters={...scope,...binding(ad),page,page_size:size,window:w,state:groupState,group_name:groupSearch};
        fill(groupResults,signal=>get('ads/groups',filters,signal,previous),results=>{
          groupPaging=adPager(results,next=>groupsPage(next,results),groupDraft);
          groupResults.replaceChildren(adTable(results,true,scope,w,openReport,null,mountTerms),groupPaging.controls);
          groupPaging.sync();
          loaded=true;
        });
      }
      const toggle = () => {
        more.hidden=!more.hidden;
        expand.textContent=more.hidden?'＋':'－';
        expand.setAttribute('aria-label',more.hidden?'展开广告组':'收起广告组');
        expand.setAttribute('aria-expanded',String(!more.hidden));
        showGroups.textContent=more.hidden?'查看广告组':'收起广告组';
        if(more.hidden||loaded||groupResults.isConnected){
          groupPaging?.sync();drafts?.sync();return;
        }
        const prompt=mark('groups-draft',sub('广告组名称尚未搜索，当前仍显示已应用的结果。'));
        prompt.setAttribute('role','status');
        const sync=()=>{prompt.hidden=!groupDraft();groupPaging?.sync();drafts?.sync();};
        const apply=()=>{
          if(!groupInput.isConnected||more.hidden)return;
          groupSearch=groupInput.value.trim();
          sync();
          groupsPage();
        };
        const state=selector('广告组状态',adFields.state.slice(1),groupState,v=>{groupState=v;apply();});
        const query=search('广告组名称',groupSearch,apply);
        groupInput=query.firstElementChild;
        drafts?.groups.push(groupDraft);
        for(const event of ['input','change'])groupInput.addEventListener(event,sync);
        childrenSlot.replaceChildren(div('vp-pad',
          row(strong('关联广告组'),state,query,prompt,space(),sub('活动 ID ',ad.campaign_id,trial()?'':' · '+budget(original))),
          sub('组内筛选不改变活动合计、活动筛选方案和导出范围。点击组名查看操作时间轴。')),groupResults);
        sync();
        groupsPage();
      };
      const scoped=groups&&trial()&&window.RuiyiFocus.release_kind==='focus'&&ad.ad_type==='SP';
      const openTab = mode => drawer({mode:scoped&&mode==='terms'?'mcp-terms':mode,
        productScope:scoped?scope:null,mountTerms,ad, original, groupPage: data, window: w, page: 1,shared:!trial(),
        portfolio: data.portfolios?.[ad.portfolio_ref], coverage: data.coverage});
      const expand = mark('expand-groups', action('＋', toggle, 'vp-square'));
      expand.setAttribute('aria-label', '展开广告组');
      expand.setAttribute('aria-expanded', 'false');
      const label = action(strong(name), groups ? () => openTab('timeline') : toggle, 'vp-title');
      label.setAttribute('data-campaign-id', ad.campaign_id);
      if (groups) label.setAttribute('data-group-id', ad.ad_group_id);
      const showGroups=action('查看广告组',toggle,'vp-soft');
      const actions = groups ? div('vp-ad-actions',
        mark('timeline',action('操作时间轴',()=>openTab('timeline'),'vp-soft')),
        ad.ad_type!=='SD'?mark('terms',action('看搜索词',()=>openTab('terms'),'vp-teal')):sub('SD 缺原词'),
        mark('settings',action('查看投放设置',()=>openTab('settings'),'vp-soft')))
        : div('vp-ad-actions',showGroups,mark('campaign-settings',
            action('投放设置',()=>canReadSettings(scope)?showSettings(ad,scope,data.meta.published_at):
              campaignSettings(ad,data.portfolios?.[ad.portfolio_ref]),'vp-soft')));
      const asins = ad.child_asins || [];
      const brand=ad.ad_type==='SB'&&!m;
      const absentAmount=m&&!present(m.spend)?'花费未返回':
        m&&Object.hasOwn(m,'ad_sales')&&!present(m.ad_sales)?'归因销售额未返回':'';
      const live=liveScope(ad);
      const closedEmpty=(coverage?.empty_days||0)-(coverage?.intraday_empty_days||0);
      const amount = div('vp-ad-spend', money(m?.spend),
        live?sub(chip('OpenAPI · '+live,'vp-warn')):
          missing > 0 && sub(chip('OpenAPI · '+(m ? '小计 · ' : '') + '缺 ' + missing + ' 天回执', 'vp-warn')),
        absentAmount&&sub('OpenAPI · ',absentAmount),
        sub(m ? m.observed_days + ' 天有记录' : brand?'SB / SBV 按商品分摊':ad.ad_type !== 'SP' ? '缺商品级报表' :
          ad.coverage_status==='NO_MATCH'?'OpenAPI · 已取日无匹配':'OpenAPI · 未返回推广明细'),
        closedEmpty>0 && sub(closedEmpty, ' 天空回执'));
      const validId=window.PilotTermReport?.figures?.id;
      if(!groups&&ad.ad_type==='SP'&&(!m||missing>0||absentAmount||ad.observed_metrics||
          ['NO_MATCH','PARTIAL','UNAVAILABLE'].includes(ad.coverage_status))&&validId?.(ad.profile_id)&&validId(ad.campaign_id)){
        const shortcut=mark('campaign-daily',action('本活动日报 →',()=>openReport(shortcut,ad),'vp-link vp-report-link'));
        shortcut.title='按领星默认归因查看同一活动下的商品和广告组，不计入 OpenAPI 小计';
        shortcut.setAttribute('aria-label','查看活动 '+name+' 的推广商品日报');
        amount.append(shortcut);
      }
      const history=showBudget?budgetDays(ad,scope,data,w,
        drafts?.locate===ad.campaign_id?drafts.logDay:null):null;
      const strategy=history&&drafts?.strategy?.(ad.campaign_id);
      if(history&&drafts?.locate===ad.campaign_id)drafts.history=history.control;
      const budgetLinks=strategy?div('vp-budget-links',history.control,strategy):history?.control;
      rows.push([row(!groups && expand, div('vp-name', label, subtitle,budgetLinks)), div('', asins[0] || '—',
        sub(asins.length > 1 ? '等 ' + asins.length + ' 个子体' : '')),
        showBudget?mark('campaign-status',div('vp-campaign-state',row(chip(ad.ad_type),stateName(ad.state)),
          sub(observed(ad.snapshot)))):chipType(ad,original),
        ...(showBudget?[budgetCell(campaignBudget(data,ad))]:[]),amount,money(m?.ad_sales),
        num(m?.orders) + ' / ' + num(m?.units), moneyPair(m), actions]);
      if(history)rows.push(history.panel);
      if (!groups) rows.push(more);
    }
    const list = table([groups ? '广告组 / 所属活动' : trial()?'广告活动':'广告活动 / 预算快照', '关联商品', '类型 / 状态',
      ...(showBudget?['预算观测 · 美西']:[]),
      '广告花费', '归因销售额', '订单 / 件数', 'ACOS / ROAS', '操作'], rows,
      emptyReason||'没有匹配的广告记录。请检查关联、筛选条件或取数依据。');
    if(showBudget)list.classList.add('vp-with-budgets');
    const live=data.items.some(ad=>ad.product_coverage?.intraday_days);
    if (groups || !live&&!data.items.some(ad => ad.ad_type==='SP'&&
      (ad.observed_metrics||ad.product_coverage?.available_days<ad.product_coverage?.requested_days))) return list;
    return div('vp-subtotals', mark('partial-product-reports',
      note('SP OpenAPI · '+w+' 天归因。'+(live?'盘中数据仍会更新，空回执不能推断全天花费为零。':
        '缺口仅指本版 OpenAPI 回执，小计仅按已取得的记录计算。')+'推广商品日报采用领星默认归因，两者不相加。')), list);
  }


  const tabs = [['timeline', '广告操作'], ['execution','预算与出价'], ['daypart', '按日复盘'], ['hours','小时与预算'], ['terms', '搜索词表现'], ['mcp-terms','搜索词日报'], ['group', '逐日与广告位'],
                ['negatives', '否词快照'], ['settings', '投放设置'], ['archive-plan', '接口覆盖']];
  const actionLabels = {DAYPART_BUDGET: '分时预算', BUDGET_CHANGE: '预算调整', DAYPART_BID: '分时调价',
    BID_CHANGE: '出价调整', PLACEMENT_ADJUST: '广告位调幅', STATE_TOGGLE: '启停', NEGATIVE_ADD: '新增否定',
    NEGATIVE_REMOVE: '移除否定', STRATEGY_CHANGE: '竞价策略', OTHER: '其他操作'};
  const matchName = x => ({negativeexact: '精准否定', negativephrase: '词组否定', exact: '精准', phrase: '词组',
    broad: '广泛'}[String(x).toLowerCase().replace(/[_\s-]/g, '')] || x || '类型待核');
  // A plain EXACT or PHRASE can describe the positive target. Do not
  // infer an exclusion mode from the event category or a later snapshot.
  function negativeMatchName(value) {
    const code=typeof value==='string'?value.trim():'';
    if(!code)return '类型待核';
    const normalized=code.toLowerCase().replace(/[_ -]/g,'');
    if(normalized==='negativeexact')return '精准否定';
    if(normalized==='negativephrase')return '词组否定';
    return '原值 '+code+' · 否定方式待核';
  }
  const origins = {DAYPARTING: '分时执行', MANUAL: '手动操作', API_LOG: '平台日志', AUTO_RULE: '自动规则'};

  // A directory snapshot only establishes that this group appeared somewhere
  // in the interval. Prove dated product links before opening a group drawer.
  function groupCalendar(data,ad,product,published){
    const {iso,id,hash,time}=window.PilotTermReport.figures;
    const p=data?.product;
    const first=Date.parse(ctx.start_date),length=(Date.parse(ctx.end_date)-first)/86400000+1;
    promoCheck(data?.ad_type==='SP'&&data.campaign_id===ad.campaign_id&&data.group_id===ad.ad_group_id&&
      id(ad.profile_id)&&id(ad.campaign_id)&&id(ad.ad_group_id)&&data.published_at===published&&
      data.timezone==='America/Los_Angeles'&&data.currency==='USD'&&providerMatches(data,'term_provider')&&
      data.attribution==='provider_default'&&hash(data.evidence_id)&&
      /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00$/.test(data.targeted_as_of)&&
      p?.channel==='SP'&&p.metrics_basis==='group_on_linked_days'&&p.supported===true&&
      (p.child_asin??null)===(product.child_asin??null)&&(p.parent_asin??null)===(product.parent_asin??null)&&
      p.category===(product.category||'ALL')&&p.unassigned===false&&Array.isArray(data.days)&&
      length>=1&&length<=365&&data.days.length===length&&data.expected_days===length);
    const dates=[],words=[],native=[],emptyWords=[];
    for(const [i,r] of data.days.entries()){
      promoCheck(iso(r.day)&&Date.parse(r.day)===first+86400000*i&&typeof r.product_matched==='boolean'&&
        ['ready','intraday','empty','missing'].includes(r.status));
      if(Object.hasOwn(r,'term_empty_groups')){
        promoCheck(r.term_empty_groups===1&&r.term_source==='group'&&r.term_received_groups===1&&
          r.term_expected_groups===1&&r.product_matched&&r.status==='empty'&&r.rows===0&&
          time(r.received_at)&&r.received_at.slice(0,10)>r.day);
        emptyWords.push(r.day);
      }
      if(!r.product_matched)continue;
      promoCheck(r.product_status==='captured'&&['mcp','openapi','group'].includes(r.product_source)&&
        time(r.product_observed_at)&&r.product_observed_at.slice(0,10)>=r.day);
      dates.push(r.day);
      if(r.product_source!=='group')native.push(r.day);
      if(r.status!=='missing')words.push(r.day);
    }
    promoCheck(dates.length===p.matched_days&&words.length===p.available_days);
    // Keep only public day labels. This explanatory calendar never supplies
    // dates to a request or authorizes a group, term or campaign.
    const explanation=dates.length<length?data.days.map(groupDayExplanation).reverse():null;
    return {dates,native,words,emptyWords,explanation,cutoff:data.targeted_as_of,published,total:length};
  }

  function groupDayExplanation(r){
    const {time,natural}=window.PilotTermReport.figures;
    if(!r.product_matched){
      // Never expose search data from an account receipt for an unlinked group.
      const status=r.product_status;
      const complete=!r.product_incomplete&&['openapi','mcp'].includes(r.product_source)&&
        r.product_intraday===false&&r.term_source!=='group'&&time(r.product_observed_at)&&r.product_observed_at.slice(0,10)>r.day;
      const reason=status==='missing'?'缺推广商品关联回执':
        status==='intraday_only'||r.product_intraday===true?'仅有盘中记录，归属待核':
        status==='conflict'?'商品回执冲突':status==='unsupported'?'推广商品报表未接入':
        status==='unprojected'?'商品明细待核':complete&&status==='empty'?'推广商品报表为空':
        complete&&status==='captured'?'未匹配到本商品投放':'归属未核实';
      return [r.day,reason,'—'];
    }
    const link=r.product_source==='group'?'已关联 · 仅定向组':r.product_intraday?'已关联 · 盘中':'已关联';
    const terms=r.status==='missing'?'原词未收':!time(r.received_at)||!natural(r.rows)?'原词待核':
      r.term_empty_groups===1?'定向组空回执':r.status==='empty'&&r.rows===0&&!r.term_source?'已核组无匹配':
      r.status==='intraday'?(r.rows===0?'盘中空回执':'盘中回执'):
      r.status==='ready'&&r.rows>0?(r.term_source==='group'?'定向组回执':'共用回执'):'原词待核';
    return [r.day,link,terms];
  }

  function groupDayNote(proof,period){
    const note=period?'当前只看所选日，顶部区间保持 '+ctx.start_date+' 至 '+ctx.end_date+'。':
      range()+' · 整组金额不分配给单个子体。';
    if(!proof.explanation)return sub(note);
    const detail=mark('group-calendar',el('details','vp-group-calendar',
      el('summary','',el('span','vp-sub',note),el('span','','查看逐日依据'))));
    detail.ontoggle=()=>{
      if(!detail.open||!detail.isConnected||detail.childElementCount>1)return;
      detail.append(table(['美西业务日','商品与本组关联','原词回执'],proof.explanation),
        sub('仅已核关联日可选。未核关联日不判断本组原词，横线不代表零。'));
    };
    return detail;
  }

  function loadGroupCalendar(slot,state){
    const {ad,productScope:product,groupPage}=state,pin=ctx;
    const query={...product,category:product.category||'ALL',ad_type:'SP',
      campaign_id:ad.campaign_id,group_id:ad.ad_group_id,profile_id:ad.profile_id,
      page:1,page_size:1,targeted_as_of:'latest'};
    return fill(slot,async signal=>{
      try{return await get('ads/product-terms',query,signal);}
      catch(e){if(e.name==='FocusDenied')return null;throw e;}
    },data=>{
      if(ctx!==pin||!slot.isConnected)return;
      const proof=data&&groupCalendar(data,ad,product,groupPage.meta.published_at);
      if(!proof?.dates.length){
        slot.replaceChildren(empty('当前范围仅有目录记录，尚无可核实的商品关联日。可查看投放设置或切换广告组。'));
        return;
      }
      const single=proof.dates.length!==proof.total;
      const period=single?(state.mode==='mcp-terms'&&proof.words.length?proof.words:proof.dates).at(-1):null;
      drawer({...state,proof,period});
    });
  }

  function groupDayPicker(state,reload){
    const {proof,period}=state;
    const entries=proof.dates.slice().reverse().map(d=>[d,d+(proof.native.includes(d)?'':' · 仅定向组')+
      (proof.emptyWords.includes(d)?' · 定向组空回执':proof.words.includes(d)?'':' · 原词缺回执')]);
    if(proof.dates.length===proof.total)entries.unshift(['','全部日期']);
    const choose=mark('group-day',selector('已核实的商品关联日',entries,period||'',v=>{
      if(!choose.isConnected||!modal?.open||frames.at(-1)!==state||!entries.some(([d])=>d===v))return;
      reload({period:v||null,day:null,action:null,shared:false,search:'',kind:null,
        fieldChoice:undefined,fieldNote:null,fromNegative:false,negativeDay:null});
    }));
    return mark('group-days',row(sub('美西日'),choose,
      chip('已核关联 '+proof.dates.length+' / '+proof.total+' 天',proof.explanation?'vp-partial-link':'vp-green')));
  }

  // The operation ledger already includes OpenAPI. The field drill-down
  // changes granularity, not the selected group or its authorized dates.
  function fieldView(state){
    const selected=window.PilotNativeOperations?.fieldSelection?.(directoryLedgers.get(state));
    const narrower=selected?.day&&!state.period&&state.proof.dates.includes(selected.day);
    const fieldChoice=narrower?undefined:state.fieldChoice;
    const auto=selected?.native&&!state.fromNegative&&!selected.negative;
    const shared=!!(selected?.campaign&&selected.level!=='group'&&(fieldChoice??auto));
    const notes=[];
    if(selected?.level==='campaign')notes.push(shared?'字段页暂不支持仅看活动，已同时列出组内与所属活动。':'字段明细沿用仅组内范围。');
    if(selected?.negative&&!shared)notes.push('否定操作先查看组内字段。');
    if(selected?.filtered)notes.push('时间轴的类型、来源和搜索筛选不带入字段明细。');
    if(!selected&&!state.fromNegative)notes.push('尚未核实当前时间轴的活动范围，先显示组内字段。');
    return {mode:'timeline',shared,fieldChoice,fieldNote:notes.join(''),
      ...(narrower?{period:selected.day,day:null}:{})};
  }

  function scopedGroupInfo(state,picker,mode,reload){
    const {ad,proof,period}=state;
    const subject=ad.name||ad.ad_group_id;
    const name=picker||strong(subject);
    const campaign=ad.campaign_name&&ad.campaign_name!==subject?sub('活动 ',ad.campaign_name):null;
    const ids=el('details','vp-group-meta',el('summary','','查看 ID'),
      sub('账号 ',ad.profile_id,'　活动 ',ad.campaign_id,'　广告组 ',ad.ad_group_id));
    const meta=div('vp-card vp-pad vp-group-context',
      row(chip('SP'),name,campaign,space(),sub('F-'+(ctx.release_id-1000000000)+' · 整组范围'),ids));
    if(!proof){
      if(state.mode==='settings')meta.append(sub('所选区间 ',range()));
      return meta;
    }
    let change=null;
    if(state.mode==='execution'||state.mode==='timeline'){
      const fields=state.mode==='timeline';
      change=mark(fields?'tab-execution-source':'tab-timeline',
        action(fields?'← 返回操作时间轴':'按字段查看 →',()=>{
          if(!change.isConnected||!modal?.open||frames.at(-1)!==state)return;
          reload(fields?{mode:'execution',shared:false,fieldNote:null}:fieldView(state));
        },fields?'vp-soft':'vp-teal'));
      change.title=fields?'按操作查看时间轴和分时记录':'查看 OpenAPI 日志中的字段、前后值和来源';
    }else if(state.mode==='mcp-terms'||state.mode==='terms'){
      const choices=[['mcp-terms','领星默认归因'],['terms','OpenAPI 归因窗']];
      change=div('vp-tabs vp-source-tabs',choices.map(([k,label],i)=>
        mark('tab-'+k+(i?'':'-source'),tab(label,k===state.mode,()=>{if(state.mode!==k)mode(k);}))));
      change.setAttribute('role','group');
      change.setAttribute('aria-label','搜索词报表来源');
    }
    const win=['terms','group'].includes(state.mode)&&row(sub('归因窗'),windows(state.window,window=>reload({window})));
    const hourly=groupHourControl(state);
    meta.append(row(groupDayPicker(state,reload),hourly?.trigger,hourly?.settings?.trigger,space(),change,win));
    meta.append(groupDayNote(proof,period));
    if(hourly?.panel)meta.append(hourly.panel);
    if(hourly?.settings)meta.append(hourly.settings.panel);
    if(state.mode==='timeline'&&state.action!==placementBefore){
      meta.append(sub('字段明细不列前后值相同的操作。一条操作涉及多个变更字段时，会分行显示。',state.fieldNote||''));
    }
    return meta;
  }

  function drawer(state, push = false) {
    // Opening a pilot group (including a switch to a sibling group) starts
    // with the product-bound ledger. Only an explicit source switch after
    // verifying the dated membership can request the OpenAPI timeline.
    if(state.productScope&&!state.proof&&state.mode==='timeline')state={...state,mode:'execution'};
    if (!modal) {
      modal = el('dialog', 'vp vp-drawer');
      document.body.append(modal);
      // A second native cancel may be non-cancelable without a new click.
      // Handle the key here so repeated presses walk the stack one level at a time.
      modal.onkeydown = e => {
        if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing) return;
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) back();
      };
      modal.oncancel = e => { e.preventDefault(); back(); };
      modal.onclick = e => { if (e.target === modal && e.clientX < modal.getBoundingClientRect().left) back(); };
    }
    if (push && frames.length) {
      const previous = frames.at(-1);
      previous.scroll = modal.querySelector('.vp-body')?.scrollTop;
      previous.returnTerm = state.term?.term_id;
    }
    if (push || !frames.length) frames.push(state);
    else frames[frames.length - 1] = state;
    const exact = state.mode === 'term-days';
    const fromWord = !!state.wordDay;
    const before = frames.at(-2)?.mode;
    const returnLabel = before === 'term-days' ? '← 返回原词' : before === 'daypart' ? '← 返回复盘' :
      before === 'hours' ? '← 返回小时' : before === 'negatives' ? '← 返回否词快照' :
      before === 'terms' ? '← 返回搜索词' : '← 返回商品';
    const ad = state.ad;
    const scoped=!!state.productScope;
    const wordLog=scoped&&fromWord;
    const period=state.period;
    const proof=state.proof;
    const nativeDay=!proof||(period?proof.native.includes(period):proof.native.length===proof.total);
    const primary=scoped&&!exact&&!fromWord;
    const activeTab=primary?({timeline:'execution',terms:'mcp-terms'}[state.mode]||state.mode):state.mode;
    const tabTitle=(k,label)=>!primary?label:({execution:'操作时间轴','mcp-terms':'客户搜索词'}[k]||label);
    const reload = patch => drawer({...state, page: 1, evidence_id: undefined, scroll: 0, ...patch});
    const mode = key => {
      if(primary&&key==='execution'&&activeTab==='execution')return;
      const previous=frames.at(-2);
      // A day chosen inside the operation ledger also narrows the settings
      // view. The global reporting interval remains intact.
      const picked=primary&&key==='settings'&&state.mode==='execution'&&!period&&proof
        ?window.PilotNativeOperations?.fieldSelection?.(directoryLedgers.get(state))?.day:null;
      if(picked&&!proof.dates.includes(picked))return;
      // Following a negative add/removal retains the original snapshot
      // query. Reuse it only for this exact group, proof and day.
      if(primary&&key==='negatives'&&before==='negatives'&&activeTab==='execution'&&
          previous.ad===ad&&previous.proof===proof&&previous.period===period)return back();
      return drawer({...state, mode:key,page:1,evidence_id:undefined,scroll:0,...(picked?{period:picked}:{}),
        ...(primary?{shared:false,fieldNote:null,fromNegative:false,negativeHistory:false,negativeDay:null}:{}),
        day:null,search:'',action:null,kind:null});
    };
    modal.classList.toggle('vp-narrow', exact);
    modal.setAttribute('aria-label', exact ? '搜索词逐日表现' : wordLog?'来源组操作时间轴':'广告组明细');
    const top = div('vp-drawer-head',
      mark('drawer-back', link(returnLabel, back)),
      exact ? strong('搜索词逐日表现') : wordLog?strong('来源组操作时间轴'):div('vp-tabs', tabs.filter(([k]) =>
        (!primary||!['terms','timeline'].includes(k)) &&
        (!trial()||!['daypart','hours','archive-plan'].includes(k)) &&
        (!['daypart','hours'].includes(k) || ad.ad_type === 'SP') && (k!=='mcp-terms'||ad.ad_type!=='SD') &&
        (!fromWord || ['daypart', 'timeline'].includes(k))).map(([k, label]) =>
        mark('tab-' + k, tab(tabTitle(k,label), activeTab === k, () => mode(k))))), mark('close', action('×', closeDrawer, 'vp-close')));
    top.lastElementChild.setAttribute('aria-label', '关闭广告明细');
    const siblings = state.groupPage.items;
    const picker = !fromWord && !exact && siblings.length > 1 ? selector('本页关联广告组',
      siblings.map((g, i) => [String(i), (g.name || '未命名') + ' · ' + g.ad_type + ' · ' + g.ad_group_id]),
      String(siblings.indexOf(ad)), idx => {
        if(scoped&&(!picker.isConnected||!modal?.open||frames.at(-1)!==state))return;
        const next = siblings[Number(idx)];
        if(!next)return;
        drawer({...state, ad: next, original: state.groupPage.campaigns?.[next.campaign_ref],
          portfolio: state.groupPage.portfolios?.[next.portfolio_ref], page: 1, evidence_id: undefined,
          scroll: 0, action: null, kind: null, day: null, search: '',proof:null,period:null,shared:!trial(),
          refreshSettingsCalendar:state.mode==='settings'&&!!(proof||state.refreshSettingsCalendar),
          fieldChoice:undefined,fieldNote:null,fromNegative:false,negativeHistory:false,negativeDay:null});
      }) : null;
    const showWindow = ['terms', 'term-days', 'group'].includes(state.mode);
    const info = primary?scopedGroupInfo(state,picker,mode,reload):div('vp-card vp-pad',
      row(chip(ad.ad_type), strong(ad.campaign_name || ad.campaign_id), space(), !trial()&&sub(budget(state.original))),
      row(picker || strong(ad.name || ad.ad_group_id), sub('账号 ', ad.profile_id, ' · 活动 ', ad.campaign_id, ' · 组 ', ad.ad_group_id)),
      row(sub(fromWord ? state.wordDay + ' · 美西' : period&&state.mode!=='settings'?period+' · 美西':range(), ' · ', lane(), ' ', ctx.release_id, ' · 详情为整组范围'), space(),
        showWindow && (ad.ad_type === 'SB' ? chip('SB 使用报表默认归因', 'vp-warn')
          : row(sub('归因窗'), windows(state.window, window => reload({window}))))));
    const slot = mark('panel-' + state.mode, div('vp-card'));
    const titlebar = exact ? div('vp-query', strong(state.term.query), sub('同组原词逐日表现 · 美西时间')) :
      fromWord ? div('vp-query', strong(state.term.query), sub(state.wordDay, ' 美西 · ',
        wordLog?'来源组操作，按已核实层级展示':state.shared===false?'仅组内日志':'整组及所属活动日志',
        '，不推断操作对该词的影响')) : null;
    const body = div('vp-body', titlebar, info, slot);
    modal.replaceChildren(top, body);
    if (!modal.open) modal.showModal();
    top.firstElementChild.focus({preventScroll: true});
    prune();
    // Keep the word's day separate from the calendar in the previous frame.
    // Never fall back to the full product period or a sibling on a failed read.
    if(wordLog){
      const day=state.wordDay;
      if(state.mode!=='execution'||day!==state.day||period&&period!==day||!proof?.native.includes(day)){
        slot.replaceChildren(empty('该日未核实商品与来源组的关联，请返回原词重新选择。'));
        return;
      }
      return groupExecution(slot,ad,day,day,proof.published,true,state.productScope);
    }
    if(scoped&&(state.mode!=='settings'||proof||state.refreshSettingsCalendar)){
      if(!proof)return loadGroupCalendar(slot,state);
      if((period&&!proof.dates.includes(period))||(!period&&proof.dates.length!==proof.total)){
        slot.replaceChildren(empty('所选日期缺少该商品与广告组的关联凭证。'));
        return;
      }
      if(state.mode==='settings'){
        if((period&&!proof.native.includes(period))||!proof.native.length){
          slot.replaceChildren(empty('所选日期只有定向组凭证，无法核对投放设置。请选择已有推广商品关联回执的日期。'));
          return;
        }
        return settings(slot,state);
      }
      if(state.mode==='mcp-terms'){
        const item={campaign_id:ad.campaign_id,ad_group_id:ad.ad_group_id,
          review:{term_dates:proof.words,empty_term_dates:proof.emptyWords,linked_dates:proof.dates}};
        return state.mountTerms(slot,{item,day:period,published:proof.published,cutoff:proof.cutoff,
          active:()=>slot.isConnected&&modal?.open&&frames.at(-1)===state});
      }
      if(state.mode==='execution'){
        return groupExecution(slot,ad,period||ctx.start_date,period||ctx.end_date,proof.published,true,state.productScope,state);
      }
      if(!nativeDay){
        const reason=!period&&proof.native.length?
          '本区间有 '+(proof.total-proof.native.length)+' 天仅有定向组凭证，无法核对整段 OpenAPI 明细。请在上方选择未标「仅定向组」的日期。':
          '所选日期只有定向组凭证，无法据此核对 OpenAPI 明细。';
        slot.replaceChildren(div('vp-pad',note(reason),
          row(state.mode!=='timeline'&&action('查看操作时间轴',()=>mode('execution'),'vp-soft'),
              action('查看客户搜索词',()=>mode('mcp-terms'),'vp-teal'))));
        return;
      }
    }
    if (state.mode === 'mcp-terms') {
      const pin=ctx, scope={ad_type:ad.ad_type,campaign_id:ad.campaign_id,group_id:ad.ad_group_id,
        start_date:pin.start_date,end_date:pin.end_date};
      const controller=new AbortController();
      loading.set(slot,controller);
      const active=()=>ctx===pin && slot.isConnected && !controller.signal.aborted;
      return window.PilotTermReport.mount(slot,{
        store:pin.store_id,release:pin.release_id,stage:pin.stage,current:active,
        request:(path,args)=>get(path,{...args,profile_id:ad.profile_id,campaign_id:ad.campaign_id,
          group_id:ad.ad_group_id,ad_type:ad.ad_type},controller.signal)
      },scope);
    }
    if (state.mode === 'execution') {
      return groupExecution(slot,ad,ctx.start_date,ctx.end_date);
    }
    if (state.mode === 'settings') return settings(slot, state);
    if (state.mode === 'hours')return hourPanel(slot,state,reload);
    if (ad.ad_type === 'SD' && state.mode === 'terms') {
      slot.replaceChildren(empty('SD 只返回匹配对象，未取得客户搜索原词。'));
      return;
    }
    const args = {...binding(ad), window: state.window, evidence_id: state.evidence_id};
    if(scoped&&period)Object.assign(args,{start_date:period,end_date:period});
    if (!['archive-plan', 'group', 'daypart'].includes(state.mode)) Object.assign(args, {page: state.page, page_size: size});
    if (state.mode === 'term-days') Object.assign(args, {query: state.term.query, detail_date: state.day,
      target_type: state.kind});
    if (state.mode === 'terms') Object.assign(args, {search: state.search, target_type: state.kind});
    if (state.mode === 'timeline') {
      args.include_campaign=state.shared!==false;
      if (state.action===placementBefore) args.placement_before=true;
      else args.action_type=state.action;
      if (ad.ad_type==='SP' && (!state.action || ['NEGATIVE_ADD','NEGATIVE_REMOVE','STATE_TOGGLE','OTHER'].includes(state.action))) {
        args.include_configuration = true;
      }
      if (state.day) Object.assign(args, {start_date: state.day, end_date: state.day});
    }
    if (fromWord) {
      Object.assign(args, {start_date: state.wordDay, end_date: state.wordDay});
    }
    if (state.mode === 'negatives') Object.assign(args, {search: state.search, include_campaign: state.shared !== false});
    const bySnapshotDay=scoped&&state.mode==='negatives'&&state.negativeHistory===true;
    if(bySnapshotDay&&state.negativeDay)args.detail_date=state.negativeDay;
    if(scoped&&period&&(args.start_date!==period||args.end_date!==period)){
      slot.replaceChildren(empty('日期已变化，请重新选择该组的已核实日期。'));
      return;
    }
    fill(slot, async signal => {
      try{return await get(bySnapshotDay?'ads/negative-days':'ads/' + state.mode,args,signal);}
      catch(e){if(scoped&&e.name==='FocusDenied')return null;throw e;}
    }, data => {
      if(scoped&&!data){
        const groupOnly=()=>{
          if(slot.isConnected&&modal?.open&&frames.at(-1)===state)
            reload({shared:false,...(state.mode==='timeline'?{fieldChoice:false,fieldNote:null}:{})});
        };
        slot.replaceChildren(div('vp-pad',note('当前仅核实了商品与广告组的关联，缺少此明细所需的完整范围凭证。'),
          row(state.mode==='negatives'&&state.shared===true&&
                mark('negative-group-only',action('只看组内快照',groupOnly,'vp-soft')),
              state.mode==='timeline'&&state.shared===true&&state.action!==placementBefore&&
                mark('field-group-only',action('只看组内字段',groupOnly,'vp-soft')),
              state.mode!=='timeline'&&action('查看组内操作',()=>mode('execution'),'vp-soft'),
              action('查看客户搜索词',()=>mode('mcp-terms'),'vp-teal'))));
        return;
      }
      if (data.profile_id !== ad.profile_id || data.campaign_id !== ad.campaign_id ||
          data.ad_group_id !== ad.ad_group_id || data.ad_type !== ad.ad_type || data.window !== state.window ||
          exact && (data.query !== state.term.query || data.term_id !== state.term.term_id ||
            scoped&&(data.detail_date??null)!==(state.day??null))) {
        throw new Error('广告组或原词回执不一致，已停止展示');
      }
      if(state.mode==='timeline'){
        if(scoped&&(Object.hasOwn(data,'include_campaign')&&data.include_campaign!==args.include_campaign||
          !args.include_campaign&&data.items?.some(row=>row.level==='campaign'||row.object_type==='CAMPAIGN')))
          throw Error('操作层级与所选范围不一致，已停止展示。');
        verifyPlacementSelection(args,data);
      }
      state.evidence_id = data.evidence_id;
      const turn = page => reload({page, evidence_id: data.evidence_id, showDetail: exact && !!state.day});
      slot.replaceChildren();
      const scopedNegatives=scoped&&state.mode==='negatives';
      const liveTerms=(state.mode==='terms'||exact)&&ad.ad_type==='SP'&&termPeriodNote(data,exact);
      const held=state.mode==='timeline'&&scoped&&args.include_campaign===true&&data.ad_type==='SP'&&
        data.evidence?.some(r=>heldCampaign(r)&&r.day>=data.start_date&&r.day<=data.end_date);
      if(held){
        slot.append(mark('field-withheld',note('美西时钟回拨，本活动部分日志没有时区偏移。已暂缓展示受影响日期的活动字段，组内字段仍按已核实的回执展示。')));
      }else if(liveTerms){
        slot.append(mark('term-intraday',note(liveTerms)));
      }else if (data.status !== 'ready'&&!scopedNegatives) {
        slot.append(note(status(data.status), ' · 仅展示已观察到的明细，未返回的值保留为空。'));
      }
      if(scopedNegatives){
        negatives(slot,state,data,reload);
        if(data.total)slot.append(pager(data,turn));
      } else if (!held&&!(state.mode==='terms'&&data.window_compare_at)&&['unavailable','missing','unverified','conflict','quarantine'].includes(data.status) &&
          !data.items?.length && !data.targets?.length && state.mode !== 'archive-plan') {
        slot.append(empty('所选日期缺少可用报表，无法确认实际数量。请展开取数依据，或改选有回执的日期。'));
      } else if (data.status !== 'unsupported') {
        if (state.mode === 'daypart') dayReview(slot, state, data);
        if (state.mode === 'timeline') timeline(slot, state, data, reload,held);
        if (state.mode === 'terms') terms(slot, state, data, reload);
        if (state.mode === 'negatives') negatives(slot, state, data, reload);
        if (state.mode === 'group') group(slot, data);
        if (state.mode === 'archive-plan') archivePlan(slot, data);
        if (exact) termDays(slot, state, data, reload);
        if (data.page) slot.append(pager(data, turn));
      }
      slot.append(evidence(data));
      body.scrollTop = state.scroll || 0;
      if (exact && state.day && state.showDetail) {
        slot.querySelector('.vp-daily-review, .vp-targets')?.scrollIntoView?.({block: 'start'});
        state.showDetail = false;
      }
      if (state.mode === 'terms' && state.returnTerm) {
        slot.querySelector('.vp-return-term')?.focus({preventScroll: true});
        state.returnTerm = undefined;
      }
      if (state.mode === 'timeline' && state.day) {
        slot.querySelector('.vp-day-strip .vp-on')?.scrollIntoView?.({block: 'nearest', inline: 'center'});
      }
    });
  }

  function back() {
    if (frames.length < 2) return closeDrawer();
    frames.pop();
    drawer(frames.at(-1));
  }

  const strategyNames={manual:'固定竞价',legacyForSales:'动态竞价 · 只降低',autoForSales:'动态竞价 · 提高和降低'};
  const placementNames={placementRestOfSearch:'其余搜索位置',placementTop:'搜索结果首页顶部',
    placementProductPage:'商品页面',siteAmazonBusiness:'企业购',OTHER:'其他',TOP_OF_SEARCH:'搜索结果顶部',
    DETAIL_PAGE:'商品详情页',HOME:'首页'};
  const observedCode=(dict,k)=>Object.hasOwn(dict,k)?dict[k]:k||'未返回';
  function placementRows(snap) {
    return (snap?.placement_adjustments||[]).map(x=>[
      '活动广告位快照 · '+observedCode(placementNames,x.placement),
      present(x.percentage)?(Number(x.percentage)>0?'+':'')+x.percentage+'%':'—',snap]);
  }
  const serving=snap=>typeof snap?.serving_status==='string'&&snap.serving_status.trim()?snap.serving_status:'未返回';
  const canReadSettings=scope=>trial()&&window.RuiyiFocus.release_kind==='focus'&&
    !!(scope?.parent_asin||scope?.child_asin)&&typeof window.PilotFocusSettings?.mount==='function';
  function mountSettings(slot,ad,product,published,period=null){
    const pin=ctx,owner=modal,controller=new AbortController();
    const dates={start_date:period||pin.start_date,end_date:period||pin.end_date};
    const scope={...binding(ad),...dates,parent_asin:product.parent_asin||undefined,child_asin:product.child_asin||undefined,
      category:product.category||'ALL'};
    const current=()=>ctx===pin&&modal===owner&&owner?.open&&slot.isConnected&&!controller.signal.aborted;
    loading.get(slot)?.abort();loading.set(slot,controller);
    return window.PilotFocusSettings.mount(slot,{
      pin:{...pin,...dates,published_at:published},scope,current,
      targetDays:async args=>{
        if(!current())throw denied();
        const query={...scope,kind:args.kind,target_id:args.target_id,
          settings_page:args.settings_page,settings_page_size:args.settings_page_size,
          settings_evidence_id:args.settings_evidence_id};
        const result=await get('ads/focus-target-days',query,controller.signal);
        if(!current()||published&&published!==result.published_at)throw denied();
        return result;
      },
      request:async args=>{
        if(!current())throw denied();
        const query={...scope,page:args.page,page_size:args.page_size,evidence_id:args.evidence_id,
          ...(args.include_timing===1?{include_timing:1}:{})};
        const result=await get('ads/focus-settings',query,controller.signal);
        if(!current()||published&&published!==result.published_at)throw denied();
        return result;
      }
    });
  }
  function showSettings(ad,product,published){
    if(modal||!canReadSettings(product))return;
    const panel=mark('snapshot-content',div('vp-card')),title=ad.ad_group_id?'广告组投放设置':'活动投放设置';
    const exit=mark('snapshot-close',action('关闭',closeDrawer,'vp-soft'));
    modal=el('dialog','vp vp-drawer vp-narrow',
      div('vp-drawer-head',row(strong(title),chip('只读'),sub(ad.group_name||ad.name||ad.campaign_name||ad.ad_group_id||ad.campaign_id)),exit),
      div('vp-body',panel));
    modal.setAttribute('aria-label',title);
    modal.oncancel=e=>{e.preventDefault();closeDrawer();};
    document.body.append(modal);modal.showModal();exit.focus({preventScroll:true});
    return mountSettings(panel,ad,product,published);
  }
  function campaignSettings(ad,portfolio) {
    const snap=ad.snapshot;
    const changes=!trial()&&ad.daypart?.executed_changes?.DAYPART_BUDGET;
    modal=el('dialog','vp vp-rate-dialog',div('vp-pad',
      row(strong('活动投放设置'),chip('只读'),space(),action('关闭',closeDrawer)),
      strong(ad.name||ad.campaign_id),sub(ad.ad_type,' · 活动 ',ad.campaign_id,' · 美西采集 ',time(snap?.observed_at)),
      ...[['活动配置状态',stateName(snap?.state)],['活动投放状态原文',serving(snap)],
        ['投放方式',observedCode({auto:'自动',manual:'手动'},snap?.targeting_type)],
        ...(trial()?[]:[['活动预算快照',budget(snap)],['组合',portfolio?.name||snap?.portfolio_id||'未返回'],
          ['竞价策略',observedCode(strategyNames,snap?.strategy)],...placementRows(snap)])]
          .map(([name,value])=>row(sub(name),space(),strong(value))),
      note(changes?'区间内已记录 '+changes+' 条分时预算变化。':'',
        trial()?'仅显示与试点商品相关的活动状态和投放方式。':
          '预算、状态和调幅只代表采集时点，未取得完整模板时无法推算每个时段的实际设置。')));
    modal.setAttribute('aria-label','活动投放设置');
    modal.oncancel=e=>{e.preventDefault();closeDrawer();};
    document.body.append(modal);modal.showModal();
  }

  function settings(slot, state) {
    const {ad, original, portfolio} = state;
    if(canReadSettings(state.productScope)){
      return mountSettings(slot,ad,state.productScope,state.groupPage.meta.published_at,state.period);
    }
    const group = ad.snapshot;
    const coverage = {...state.coverage};
    if (ad.negative_evidence?.length) {
      coverage.settings = [...(coverage.settings || []).filter(r => r.endpoint_id !== 53),
        ...ad.negative_evidence];
    }
    const settings = [
      ['所属活动', ad.campaign_name || ad.campaign_id, original],
      ['活动配置状态', stateName(original?.state), original],
      ['活动投放状态原文', serving(original), original],
      ...(trial()?[]:[
        ['活动预算快照', budget(original), original],
        ['组合', portfolio?.name || original?.portfolio_id || '未返回组合', portfolio],
        ['组合预算', portfolio?.budget?.currency === 'USD' ? money(portfolio.budget.amount) : '—', portfolio],
        ['活动竞价策略', observedCode(strategyNames,original?.strategy), original]]),
      ['广告组配置状态', stateName(group?.state), group],
      ['广告组投放状态原文', serving(group), group],
      ...(trial()?[]:[['组默认出价', money(group?.default_bid), group],...placementRows(original)])
    ];
    slot.replaceChildren(div('vp-pad', strong('查看投放设置 · 只读快照'),
      note(trial()?'展示试点关联范围内的状态快照，不据此判断实际投放。':
        '组配置已启用不能证明实际投放。预算和广告位属于活动，快照只反映采集时点，不能推算分时生效预算或组内花费。')),
      table(['字段', '采集值', '对象所在页 · 美西接收时间'], settings.map(([k,value,snap])=>{
        const at=snap?.observed_at;
        return [k,value,div('',time(at),at&&sub(observationName(snap),
          snap?.page_no?' · 第 '+snap.page_no+' 页 '+snap.row_no+' 行':'',
          snap?.batch_received_at&&snap.batch_received_at!==at?sub('整批收齐 ',time(snap.batch_received_at)):'') )];
      })),
      ...(trial()?[]:[div('vp-pad', strong('组内投放设置'),
        sub('否定投放只计入组内快照记录，含已归档状态。查看明细时请选择“仅组内”。')),
      table(['配置接口', '采集条数'], Object.entries(ad.settings_counts || {}).map(([id, count]) => [
        ({51:'SP 关键词', 52:'SP 商品定位', '53.keyword':'SP 否定关键词', '53.target':'SP 否定定位',
          56:'SB 投放', 58:'SB 否定关键词', 59:'SB 否定定位', 63:'SD 商品定位', 64:'SD 否定定位'})[id] || id, num(count)]),
        '本次未返回组内投放记录，快照状态见取数依据。')]),
      div('vp-pad', strong('本次筛选命中的商品关系')),
      table(['来源', '子体', '父体', 'MSKU', '状态', '观察日期'], ad.links.map(l => [
        l.source === 'snapshot' ? '配置快照' : '推广报表', l.child_asin, l.parent_asin, l.seller_sku,
        l.source === 'snapshot' ? stateName(l.state) : '—', l.observed_days.join('、')])),
      evidence({coverage, meta: state.groupPage.meta}));
  }


  function archivePlan(slot, data) {
    const next = {none:'已有回执', collect:'待采集', verify_on_active_day:'有投放时复核',
      inspect_receipts:'核查冲突', project_verified_batch:'待核明细'};
    const config = data.configuration || [];
    slot.append(div('vp-pad', strong('接口覆盖与待核项'),
      sub('按所选版本、广告账号与时间段读取。仅展示缺口，不触发采集。'),
      note('分时执行取自 TimingTactics 操作。自动规则日志属于账号级证据，不能反推该组的完整规则和排期。')),
      table(['配置接口', '范围', '采集时间', '状态', '处理建议'], config.map(x => [
        '#' + x.endpoint_id, x.variant || '快照', time(x.received_at), status(x.state), next[x.action]])));
    const counts = data.rules?.daypart_occurrences || [];
    const labels = {campaigns:'广告活动', adGroups:'广告组', productAds:'广告商品',
      keywords:'关键词', targets:'商品定位', negativeKeywords:'否定关键词', negativeTargets:'否定定位'};
    const source = el('details', 'vp-evidence', el('summary', '', '分时执行原始记录 · ', counts.length, ' 项日期与对象'),
      table(['日期', '对象', '原始记录数'], counts.map(r => [r.day, labels[r.variant] || r.variant, num(r.source_records)]),
        '未取得分时执行原始记录，不能推断未设置分时规则。'));
    const body = div('');
    slot.append(source, div('vp-pad', strong('报表与操作缺口')), body);
    const page = n => {
      const rows = data.items.slice((n - 1) * size, n * size);
      body.replaceChildren(table(['日期', '接口', '范围', '状态', '处理建议'],
        rows.map(x => [x.day, '#' + x.endpoint_id, x.variant || x.scope, status(x.status), next[x.action]]),
        '当前请求范围未列出补采项，仍需核对账号和规则覆盖。'),
        pager({total: data.items.length, page: n, page_size: size}, page));
    };
    page(1);
  }

  const hasValue = v => v != null && !/^(?:null)?$/i.test(String(v).trim());
  const pairedChange = e => {
    if (e?.context_note !== 'changed' || ![e.before_value,e.after_value].every(hasValue)) return false;
    const [a,b] = [e.before_value,e.after_value].map(x=>String(x).trim());
    if (e.field_changed==='STATUS') return a.toUpperCase() !== b.toUpperCase();
    if (!['DAYPART_BUDGET','BUDGET_CHANGE','DAYPART_BID','BID_CHANGE','PLACEMENT_ADJUST'].includes(e.action_type)) return a !== b;
    const numeric = v => v.length <= 512 && /^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)%?$/.test(v);
    if (!numeric(a) || !numeric(b) || a.endsWith('%') !== b.endsWith('%')) return false;
    if(e.action_type!=='PLACEMENT_ADJUST'&&[a,b].some(v=>v.endsWith('%')||Number(v)<0))return false;
    const decimal = v => {
      const [i,f=''] = v.replace(/%$/,'').split('.');
      const digits = (i+f).replace(/^\+/,'');
      return [BigInt(digits),BigInt(f.length)];
    };
    const [left,l] = decimal(a), [right,r] = decimal(b);
    return left*10n**r !== right*10n**l;
  };
  const actionClasses = {budget: '活动预算', bid: '出价', placement: '广告位调幅',
    state: '启停与状态', negative: '否定投放', strategy: '竞价策略', other: '其他字段'};
  const operationSources = {campaigns:'活动', adGroups:'广告组', productAds:'推广商品',
    keywords:'关键词',targets:'商品投放',negativeKeywords:'否定关键词',negativeTargets:'否定商品'};
  const ptClock = value => time(value).slice(11);
  const eventField = id => ({BUDGET_AMOUNT:'预算金额',BID_AMOUNT:'出价',DEFAULT_BID_AMOUNT:'默认出价',
    STATUS:'状态',STRATEGY:'竞价策略',PLACEMENT_REST_OF_SEARCH:'其余搜索结果',
    PLACEMENT_TOP:'搜索结果顶部',PLACEMENT_TOP_OF_SEARCH:'搜索结果顶部',
    PLACEMENT_PRODUCT_PAGE:'商品详情页',PLACEMENT_PRODUCT_PAGES:'商品详情页'}[id] || id);
  function sampleLine(x, day, open) {
    const isNegative = x.action_type.startsWith('NEGATIVE');
    const amount = ['DAYPART_BUDGET','BUDGET_CHANGE','DAYPART_BID','BID_CHANGE'].includes(x.action_type);
    const value = v => v == null ? '—' : amount && present(v) ? money(v) : v;
    const id = x.object_name || (x.object_type==='NEGATIVE_KEYWORD' ? '否词原文未返回' : x.object_id || '未返回对象');
    const change = isNegative ? div('vp-review-value', strong(id), '　', chip(negativeMatchName(x.negative_match_type), 'vp-warn')) :
      div('vp-review-value', value(x.before_value), ' → ', strong(value(x.after_value)));
    const evidence = el('details', 'vp-review-sample', el('summary', '',
      div('', strong(ptClock(x.occurred_at)), sub('PT ',String(x.occurred_at).match(/[+-]\d\d:\d\d$/)?.[0] || ''), sub(origins[x.execution_source] || x.execution_source)),
      div('', row(chip(actionLabels[x.action_type] || x.action_type), !isNegative && sub(eventField(x.field_changed))),
        change)),
      div('vp-review-source', sub('变动对象　', id, ' · ', x.object_type, ' · ', x.object_id),
        sub('来源　', x.function_name || '未返回', ' · 第 ', num(x.page_no), ' 页 / 第 ', num(x.row_no),
          ' 行 / 第 ', num(x.field_no), ' 条明细'),
        sub('字段　', x.field_changed || '无字段名'),
        sub('原值　', x.before_value ?? '未返回', '　后值　', x.after_value ?? '未返回'),
        sub('批次　', x.batch_id),
        x.possible_duplicate && chip('疑似重复，保留来源', 'vp-warn'),
        relatedLog(x).detail,
        link('查看当日同类日志', () => open(day,x.action_type))));
    return evidence;
  }

  function dayReview(slot, state, data) {
    const rows = data.items || [];
    if (!rows.length) return slot.append(empty('所选日期没有可核对的操作回执'));
    const list = div('vp-day-strip');
    const focus = div('vp-review-body');
    const open = (day,action = null) => drawer({...state, mode:'timeline', action, day, shared:true,
      page:1, evidence_id:undefined, scroll:0},true);
    const relevant = x => x.campaign?.observed_events || x.group?.observed_events;
    const pick = date => {
      const day = rows.find(x => x.day === date) || rows.filter(relevant).at(-1) || rows.at(-1);
      state.reviewDay = day.day;
      const buttons = rows.map(x => {
        const btn = tab(md(x.day), day.day === x.day, () => pick(x.day));
        btn.setAttribute('aria-label', x.day+' · '+status(x.status));
        btn.append(sub(relevant(x) ? '有操作' : status(x.status)));
        return btn;
      });
      list.replaceChildren(...buttons);
      const current = buttons[rows.indexOf(day)];
      if (list.scrollWidth > list.clientWidth) list.scrollLeft = current.offsetLeft - (list.clientWidth-current.offsetWidth)/2;
      focus.replaceChildren(row(strong(day.day+' · 美西'), chip('已取得 '+day.available+' / '+day.required+' 类日志',
        day.available === day.required ? 'vp-green':'vp-warn'),space(),
        mark('review-events',link('查看当日操作 →',()=>open(day.day)))));
      const budgetPlot=budgetEvents(day.campaign?.budget_series,day.day);
      if(budgetPlot)focus.append(budgetPlot);
      if(!state.wordDay)focus.append(row(mark('review-hours',link('看本日小时表现 →',()=>
        drawer({...state,mode:'hours',hourDay:day.day,evidence_id:undefined,scroll:0,page:1},true)))));
      const blocks = div('vp-review-columns');
      for (const [k,label] of [['campaign','所属活动'],['group','广告组内']]) {
        const stats = day[k];
        const incomplete = stats.available < stats.required;
        const card = div('vp-review-card',row(strong(label),space(),
          chip(stats.status==='unavailable' ? '缺少来源' : incomplete ? '部分来源' : status(stats.status),incomplete?'vp-warn':'vp-green')));
        const count = n => n == null ? '—' : num(n);
        if (stats.observed_events) {
          card.append(div('vp-review-counts', [['原始操作',stats.observed_events],['成对变更',stats.events],
            ['其中分时',stats.daypart_events]].map(([title,n]) => div('',sub(title),strong(count(n))))),
            sub('已见变更 ',count(stats.fields),' 个字段 · 同时刻相似记录 ',count(stats.possible_duplicate_events),' 条'),
            stats.cross_source_pairs>0 && sub('跨来源相似明细 ',count(stats.cross_source_pairs),' 对 · 两条来源均保留'),
            sub('开启 ',count(stats.enabled),'　暂停 ',count(stats.paused),'　归档 ',count(stats.archived),'　新增否定 ', count(stats.negative_adds),
              '　移除否定 ',count(stats.negative_removals)));
        } else card.append(sub(incomplete?'未取得足够日志，不能认定当日没有变动。':'所收日志未返回匹配的操作。'));
        if (incomplete) card.append(sub('待核　', stats.missing_variants.map(v => operationSources[v] || v).join('、')));
        for (const [category,title] of Object.entries(actionClasses)) {
          const s = stats.categories?.[category];
          if (!s) continue;
          const examples = [s.first,s.last,s.action_first,s.action_last].filter(Boolean)
            .sort((a,b)=>Date.parse(a.occurred_at)-Date.parse(b.occurred_at));
          const box = div('vp-review-class',row(strong(title),space(),
            sub(num(s.observed_events),' 条来源记录 · ',num(s.fields),' 项成对字段')));
          if (s.unpaired_fields) box.append(sub(num(s.unpaired_fields),' 项前后值不完整或未确认变动。'));
          for (const item of examples) box.append(sampleLine(item,day.day,open));
          card.append(box);
        }
        blocks.append(card);
      }
      focus.append(blocks, sub('同一来源记录拆开的字段合并计次，疑似重复保留。每类仅显示首末变更与否定动作样本，完整记录见当日操作。'));
    };
    slot.append(div('vp-pad', row(strong('按日复盘'),chip('SP'),space(),sub('美西时间 · 整日统计不受日志分页影响')),
      sub('分时执行按操作日志确认。预算和设置出价仅代表变更时点，不据此推算生效时长、计划规则或实际 CPC。'),
      list,focus));
    pick(state.wordDay || state.reviewDay || state.day);
  }

  function budgetEvents(series, day) {
    if (!series || series.status==='unavailable') return null;
    const points=series.points || [];
    if (!series.total) return sub('该日活动日志没有返回成对的预算金额变更。');
    const title=row(strong(md(day)+' · 所属活动预算'),space(),
      sub('全日 ',num(series.total),' 项变更 · 调整后最高 ',money(series.peak_after)));
    if (series.truncated || series.total!==points.length) {
      return div('vp-budget',title,sub('点数超过图表范围。查看当日完整分页日志核对，图表不展示截断数据。'));
    }
    const seconds=series.seconds;
    const peak=Math.max(1,Number(series.peak_after));
    const plot=div('vp-budget-plot');
    const marks=div('vp-budget-labels');
    const tick=new Intl.DateTimeFormat('en-GB',{timeZone:'America/Los_Angeles',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
    for(let i=0;i<5;i++) {
      marks.append(el('span','',i===4?'24:00':tick.format(Date.parse(series.start_at)+i*seconds*250)));
    }
    const stamp=x=>time(x.occurred_at).slice(11)+(seconds===86400?'':' '+x.occurred_at.slice(-6));
    const caption=x=>stamp(x)+' · '+money(x.before_value)+' → '+money(x.after_value);
    const selected=div('vp-budget-picked');
    const buttons=[];
    function choose(index) {
      const x=points[index];
      selected.replaceChildren(strong(caption(x)),chip(origins[x.execution_source]||'变更记录'),
        x.cross_source_candidate?chip('跨来源相似记录','vp-warn'):sub('第 ',x.page_no,' 页 · 第 ',x.row_no,' 行'));
      buttons.forEach((b,j)=>b.setAttribute('aria-pressed',String(j===index)));
    }
    points.forEach((x,i)=>{
      const b=mark('budget-point',action('',()=>choose(i),'vp-point-button'));
      b.setAttribute('aria-label',caption(x));
      b.style.left=100*Number(x.elapsed_seconds)/seconds+'%';
      b.style.bottom=100*Number(x.after_value)/peak+'%';
      b.title=caption(x);
      buttons.push(b);
      plot.append(b);
    });
    choose(0);
    const all=el('details','vp-budget-list',el('summary','', '展开全日 ',num(points.length),' 个预算点'));
    all.ontoggle=()=>{
      if(!all.open||all.childElementCount>1)return;
      all.append(el('ol','',points.map((p,i)=>el('li','',link(caption(p),()=>choose(i)),
        sub(origins[p.execution_source]||p.function_name||'来源待核',' · 第 ',p.page_no,' 页 ',p.row_no,' 行')))));
    };
    return mark('daily-budget',div('vp-budget',title,plot,marks,selected,all,
      sub('仅标注发生调整的时点。点间不推算预算生效时长。',seconds!==86400?'本美西日实际 '+seconds/3600+' 小时。':'')));
  }

  const placementBefore='PLACEMENT_BEFORE_ONLY';
  const placementCodes=new Set(['PLACEMENT_TOP','PLACEMENT_TOP_OF_SEARCH','PLACEMENT_PRODUCT_PAGE',
    'PLACEMENT_PRODUCT_PAGES','PLACEMENT_REST_OF_SEARCH']);
  function verifyPlacementSelection(q,d){
    const requested=q.placement_before===true;
    const error=()=>{throw Error('广告位原始日志与当前筛选不一致，请重新读取。');};
    if(!requested){
      if(d.placement_before||d.record_kind==='placement_before'||d.items?.some(x=>x.action_type===placementBefore))error();
      return;
    }
    if(d.placement_before!==true||d.record_kind!=='placement_before'||d.ad_type!=='SP'||
        d.include_campaign!==q.include_campaign||!Array.isArray(d.items)||d.page!==q.page||d.page_size!==q.page_size||
        !Number.isSafeInteger(d.total)||d.total<0||d.items.length!==Math.min(d.page_size,Math.max(0,d.total-(d.page-1)*d.page_size))||
        !/^[0-9a-f]{64}$/.test(d.evidence_id)||q.evidence_id&&d.evidence_id!==q.evidence_id)error();
    const used=new Set();
    for(const x of d.items){
      const z=x?.source_context;
      if(!z||x.action_type!==placementBefore||x.context_note!=='before_only'||x.before_value!=null||x.after_value!=null||
          !['response','extracted'].includes(x.source_kind)||!['group','campaign'].includes(x.level)||
          x.level==='campaign'&&!q.include_campaign||
          !/^[a-f0-9]{64}:[1-9]\d*:[1-9]\d*:1$/.test(x.event_id)||!x.event_id.startsWith(x.batch_id+':')||
          used.has(x.event_id)||x.day<d.start_date||x.day>d.end_date||!x.occurred_at?.startsWith(x.day+'T')||
          !Array.isArray(z.before_only)||z.before_only.length>32||typeof z.oversized!=='boolean'||typeof z.truncated!=='boolean')error();
      used.add(x.event_id);
      if(z.oversized){
        if(!z.truncated||z.before_only.length!==0||z.before_only_total!=null)error();
        continue;
      }
      if(!z.before_only.length||!Number.isSafeInteger(z.before_only_total)||z.before_only_total<z.before_only.length||
         (!z.truncated&&z.before_only_total!==z.before_only.length)||z.initial_fields?.length)error();
      let last=0;
      for(const f of z.before_only){
        if(!Number.isSafeInteger(f.source_index)||f.source_index<=last||!Number.isSafeInteger(f.occurrence)||
            f.occurrence<1||typeof f.value_truncated!=='boolean'||typeof f.code_truncated!=='boolean'||
            !(f.code_truncated?f.code===null&&f.value===null&&f.value_truncated&&z.truncated:placementCodes.has(f.code))||
            f.value!==null&&(typeof f.value!=='string'||f.value.length>512))error();
        last=f.source_index;
      }
    }
  }
  function placementEvidence(x){
    const z=x.source_context;
    const source=x.level==='campaign'?'所属活动':'广告组内';
    const fields=z.before_only.map(f=>row(sub(placementCodes.has(f.code)?eventField(f.code):'受限字段',
        f.occurrence>1?' · 第 '+f.occurrence+' 次':''),
      strong(f.value_truncated?'原值未完整展开':hasValue(f.value)?String(f.value):'原值未返回'),
      sub('新值未返回')));
    const body=el('details','',el('summary','',row(chip('广告位原值待核','vp-warn'),sub(source,' · ',
      origins[x.execution_source]||x.execution_source,' · ',x.source_kind==='extracted'?'提取件':'原始回包')),div('vp-change',fields,
      z.oversized?'原始日志过长，字段未展开。':z.truncated?'部分字段未完整展开。':null)),
      sub('对象 ',x.object_id,' · ',time(x.occurred_at),' 美西'),
      sub('批次 ',x.batch_id,'　原始行 ',x.event_id.split(':').slice(1,3).join(' / ')));
    return mark('placement-originals',div('vp-event',div('',strong(time(x.occurred_at).slice(11)),sub(md(x.day))),body));
  }
  function rawLogContext(z){
    if(!z)return null;
    if(z.oversized)return note('原始字段过长，暂不展开。');
    const block=(title,items,total)=>items?.length?div('vp-extra-values',strong(title,' · ',num(total),' 项'),
      items.map(v=>row(sub(eventField(v.code)||v.code||'未注明字段',' / 第 ',v.occurrence,' 次'),
        strong(hasValue(v.value)?String(v.value):'未返回'),v.value_truncated&&chip('已截短','vp-warn'),
        title==='仅变更前返回'&&placementCodes.has(v.code)&&sub('新值未返回')))):null;
    return div('vp-extra-values',block('仅变更前返回',z.before_only,z.before_only_total),
      block('创建时初值',z.initial_fields,z.initial_fields_total),z.truncated&&sub('部分原文未展开。'),
      sub('补充字段不另计变更次数，未返回的新值不视为清零。'));
  }

  const hourLabel=h=>String(h).padStart(2,'0')+':00';
  const placementName=name=>({'Top of Search on-Amazon':'搜索结果顶部','Other on-Amazon':'其余搜索结果',
    'Detail Page on-Amazon':'商品详情页'}[name]||name||'位置未知');
  const hourGap=v=>v==null?'—':Number(v)>0?'+'+num(v):num(v);

  // Hourly figures have group grain and no declared attribution window. Keep
  // these separate from both the campaign template strip and the daily window.
  function groupHourControl(state){
    const {mode,ad,period,proof,productScope:product}=state;
    if(!trial()||window.RuiyiFocus.release_kind!=='focus'||ad.ad_type!=='SP'||
       !['execution','group'].includes(mode)||!proof?.native.length)return null;
    const day=period||(ctx.start_date===ctx.end_date?ctx.start_date:null);
    if(!day)return {trigger:sub('选定单日可查本组小时表现和配置快照')};
    if(!proof.native.includes(day))return null;
    const query={...binding(ad),start_date:day,end_date:day,category:product.category||'ALL',
      parent_asin:product.parent_asin,child_asin:product.child_asin};
    const pin=ctx;
    const panel=mark('focus-hour-panel',div('vp-gh'));
    panel.id='vp-group-hours';
    panel.hidden=true;
    panel.setAttribute('role','region');
    panel.setAttribute('aria-label','本组小时表现 · '+day);
    const trigger=mark('focus-hours',action('本组小时表现',()=>{
      if(!trigger.isConnected||ctx!==pin||!modal?.open||frames.at(-1)!==state)return;
      panel.hidden=!panel.hidden;
      trigger.setAttribute('aria-expanded',String(!panel.hidden));
      trigger.textContent=panel.hidden?'本组小时表现':'收起小时表现';
      if(panel.hidden){
        loading.get(panel)?.abort();
        loading.delete(panel);
        panel.removeAttribute('aria-busy');
        panel.replaceChildren();
        return;
      }
      fill(panel,signal=>get('ads/focus-group-hours',query,signal),data=>{
        if(ctx!==pin||panel.hidden||frames.at(-1)!==state)return;
        checkGroupHours(data,query,proof.published);
        panel.replaceChildren(groupHoursView(data));
      });
    },'vp-soft'));
    trigger.setAttribute('aria-controls',panel.id);
    trigger.setAttribute('aria-expanded','false');
    const settings=configurationControl(query,proof.published,
      ()=>ctx===pin&&modal?.open&&frames.at(-1)===state);
    return {trigger,panel,settings};
  }

  const configKinds={campaign:'活动',group:'广告组',products:'推广商品',keywords:'关键词',targets:'商品定向'};
  const configPlaces={top:'搜索顶部',rest:'其余搜索',product:'商品页面',business:'企业购'};
  const configState={enabled:'已启用',active:'已启用',paused:'已暂停',archived:'已归档',disabled:'已停用'};
  const configServing={CAMPAIGN_OUT_OF_BUDGET:'活动预算已用尽',CAMPAIGN_STATUS_ENABLED:'活动已启用',
    CAMPAIGN_PAUSED:'活动已暂停',CAMPAIGN_ARCHIVED:'活动已归档',AD_GROUP_PAUSED:'广告组已暂停',
    AD_GROUP_STATUS_ENABLED:'广告组已启用',TARGETING_CLAUSE_ARCHIVED:'投放已归档',
    TARGETING_CLAUSE_PAUSED:'投放已暂停',TARGETING_CLAUSE_STATUS_LIVE:'可投放',ELIGIBLE:'符合投放条件',
    AD_STATUS_LIVE:'推广商品可投放',AD_PAUSED:'推广商品已暂停',ENDED:'已结束'};
  const budgetReceiptStates={received:'活动日志已收',empty:'活动日志为空表',missing:'缺活动日志',
    ambiguous:'活动日志时间待核',needs_close:'待闭日回执',unverified:'活动日志待核实'};
  const budgetReceiptKinds={manual:'手动修改',schedule:'分时调整',other:'其他来源'};
  const settingDecimal=v=>v.replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'').replace(/^0+(?=\d)/,'');
  const configStrategy={manual:'固定竞价',MANUAL:'固定竞价',legacyForSales:'动态 · 只降低',
    LEGACY_FOR_SALES:'动态 · 只降低',autoForSales:'动态 · 提高和降低',AUTO_FOR_SALES:'动态 · 提高和降低'};
  const configMatch={broad:'广泛',exact:'精准',phrase:'词组',manual:'手动',auto:'自动'};
  const configLabel=(map,x)=>x==null?'—':Object.hasOwn(map,x)?map[x]:x;

  // Actual elapsed slots retain the offset on both occurrences of a repeated
  // Pacific hour. A day can have 23, 24 or 25 of them, including unobserved ones.
  function checkConfig(d,q,published){
    const f=window.PilotTermReport.figures;
    const check=ok=>{if(!ok)throw Error('配置快照与所选日期、版本或广告组不一致，请重新读取。');};
    const at=v=>f.pacificStamp(v)&&v.length===25;
    const midnight=day=>Date.parse(['-07:00','-08:00'].map(offset=>day+'T00:00:00'+offset).find(at));
    const day=q.start_date,first=midnight(day);
    const end=midnight(new Date(Date.parse(day)+86400000).toISOString().slice(0,10));
    const release=Date.parse(d.published_at);
    check(d.basis==='group_settings'&&d.source==='lingxing-openapi'&&d.currency==='USD'&&
      d.timezone==='America/Los_Angeles'&&f.hash(d.evidence_id)&&
      at(d.published_at)&&f.pacificStamp(published)&&d.published_at.slice(0,19)===published.slice(0,19)&&
      d.published_at.slice(-6)===published.slice(-6)&&first<=release&&
      Object.entries(q).every(([k,v])=>(v??null)===(d[k]??null))&&Array.isArray(d.slots)&&
      d.slots.length===Math.min((end-first)/3600000,Math.floor((release-first)/3600000)+1));
    const numeric=v=>v===null||typeof v==='string'&&/^\d{1,24}(?:\.\d{1,18})?$/.test(v);
    const named=(obj,v)=>v===null||typeof v==='string'&&Object.hasOwn(obj,v);
    const log=d.budget_log;
    if(log!=null){
      const has=log.status==='received'||log.status==='empty';
      check(typeof log.status==='string'&&Object.hasOwn(budgetReceiptStates,log.status)&&Array.isArray(log.events)&&
        (log.status==='received'||!log.events.length)&&
        (has?at(log.received_at)&&Date.parse(log.received_at)<=release&&
          (d.published_at.startsWith(day)?log.received_at.startsWith(day):log.received_at.slice(0,10)>day):
          log.received_at===null));
      let prior=-Infinity;
      for(const e of log.events){
        check(at(e.at)&&e.at.startsWith(day)&&Date.parse(e.at)>prior&&Date.parse(e.at)<=Date.parse(log.received_at)&&
          typeof e.origin==='string'&&Object.hasOwn(budgetReceiptKinds,e.origin)&&
          [e.before,e.after].every(x=>typeof x==='string'&&numeric(x))&&
          e.changed===(settingDecimal(e.before)!==settingDecimal(e.after)));
        prior=Date.parse(e.at);
      }
    }
    for(const [n,s] of d.slots.entries()){
      const start=first+n*3600000;
      check(at(s.start)&&Date.parse(s.start)===start&&s.start.slice(0,10)===day);
      if(s.products===null){check(Object.keys(configKinds).every(k=>s[k]===null));continue;}
      check(Array.isArray(s.products)&&s.products.length);
      for(const kind of Object.keys(configKinds)){
        const rows=s[kind];
        if(rows===null)continue;
        check(Array.isArray(rows)&&(!['campaign','group'].includes(kind)||rows.length<=1));
        const ids=new Set();
        for(const r of rows){
          const time=Date.parse(r.at);
          check(f.id(r.id)&&r.id!==q.profile_id&&!ids.has(r.id)&&at(r.at)&&
            time>=start&&time<start+3600000&&time<=release&&named(configState,r.state)&&
            (r.serving===null||typeof r.serving==='string'&&/^[A-Z][A-Z_]{0,63}$/.test(r.serving)));
          ids.add(r.id);
          if(kind==='campaign')check(r.id===q.campaign_id&&numeric(r.budget)&&named(configStrategy,r.strategy)&&
            r.placements&&Object.keys(r.placements).length===4&&Object.keys(configPlaces).every(k=>numeric(r.placements[k])));
          else if(kind==='group')check(r.id===q.ad_group_id&&numeric(r.bid));
          else if(kind==='products')check(allowed(r.asin,'child'));
          else check(numeric(r.bid)&&named(configMatch,r.match)&&(r.text===null||typeof r.text==='string'&&r.text.length<=500));
        }
      }
      check(q.child_asin?s.products.some(r=>r.asin===q.child_asin):
        s.products.some(r=>window.RuiyiFocus.pairs?.[q.parent_asin]?.includes(r.asin)));
    }
    const full=d.slots.every(s=>s.campaign?.length&&s.group?.length&&s.products?.length&&s.keywords&&s.targets);
    check(d.status===(full?'ready':d.slots.some(s=>s.products)?'partial':'unavailable'));
  }

  function configurationControl(q,published,active){
    const panel=mark('config-panel',div('vp-config'));
    const day=q.start_date;
    panel.hidden=true;
    panel.setAttribute('role','region');
    panel.setAttribute('aria-label',day+' 广告组配置快照');
    const live=()=>active()&&panel.isConnected&&!panel.hidden;
    const trigger=mark('config-history',action('配置快照',()=>{
      if(!trigger.isConnected||!active())return;
      panel.hidden=!panel.hidden;
      trigger.setAttribute('aria-expanded',String(!panel.hidden));
      trigger.textContent=panel.hidden?'配置快照':'收起快照';
      if(panel.hidden){
        loading.get(panel)?.abort();panel.replaceChildren();panel.removeAttribute('aria-busy');prune();return;
      }
      fill(panel,signal=>get('ads/focus-group-observations',q,signal),data=>{
        if(!live())return;
        checkConfig(data,q,published);
        renderConfig(panel,data,live);
      });
    },'vp-soft'));
    trigger.title='按美西业务日核对活动、广告组、推广商品和投放配置';
    trigger.setAttribute('aria-expanded','false');
    return {trigger,panel};
  }

  function renderConfig(root,d,live){
    const seen=d.slots.filter(s=>s.products);
    if(!seen.length){
      root.replaceChildren(sub(d.start_date+' 未取得可核实的同组配置快照，不能推断当日配置或操作。'));return;
    }
    const time=t=>t.slice(11,19)+(t.slice(11,13)==='01'?' '+t.slice(-6):'');
    const fmtSlot=s=>s.start.slice(11,16)+(s.start.slice(11,13)==='01'?' '+s.start.slice(-6):'');
    const identify=(kind,r)=>kind==='products'?r.asin:['keywords','targets'].includes(kind)?
      (r.text||r.id)+' · '+configLabel(configMatch,r.match):configKinds[kind];
    const size=Object.keys(configKinds).length;
    const count=s=>Object.keys(configKinds).filter(k=>s[k]!==null).length;
    const log=d.budget_log;
    const numText=settingDecimal;
    function budgetMatch(before,after){
      if(!before||!after||before.budget==null||after.budget==null||log?.status!=='received')return null;
      // Only one change strictly inside the interval may be marked.
      // Same-second boundaries or multiple changes are not a causal proof.
      const lo=Date.parse(before.at),hi=Date.parse(after.at);
      const candidates=log.events.filter(e=>e.changed&&lo<=Date.parse(e.at)&&Date.parse(e.at)<=hi);
      if(candidates.length!==1)return null;
      const e=candidates[0];
      return lo<Date.parse(e.at)&&Date.parse(e.at)<hi&&numText(before.budget)===numText(e.before)&&
        numText(after.budget)===numText(e.after)?e:null;
    }
    const compare=[],service=[];
    const all=[];
    for(const [i,s] of d.slots.entries()){
      for(const kind of Object.keys(configKinds)){
        const previous=new Map((d.slots[i-1]?.[kind]||[]).map(r=>[r.id,r]));
        const list=s[kind];
        if(!list?.length)all.push({s,kind,row:null,status:list?'无匹配':'未核实'});
        for(const r of list||[]){
          const prior=previous.get(r.id);
          const logEvent=kind==='campaign'?budgetMatch(prior,r):null;
          all.push({s,kind,row:r,status:'有记录',logEvent});
          if(!prior||kind==='products'&&r.asin!==prior.asin)continue;
          const change=(field,a,b,format,decimal=false,feed=compare)=>{
            if(a==null||b==null||(decimal?numText(a)===numText(b):a===b))return;
            const left=format(a),right=format(b);
            if(left!==right)feed.push({s,kind,r,field,start:prior.at,left,right,
              event:field==='日预算'?logEvent:null});
          };
          change('启停',prior.state,r.state,v=>configLabel(configState,v));
          change('投放反馈',prior.serving,r.serving,v=>configLabel(configServing,v),false,service);
          if(kind==='campaign'){
            change('日预算',prior.budget,r.budget,budgetPrice,true);
            change('竞价策略',prior.strategy,r.strategy,v=>configLabel(configStrategy,v));
            for(const [k,name] of Object.entries(configPlaces))
              change(name,prior.placements[k],r.placements[k],v=>v+'%',true);
          }else if(kind!=='products'){
            change(kind==='group'?'默认竞价':'竞价',prior.bid,r.bid,budgetPrice,true);
            change('匹配方式',prior.match,r.match,v=>configLabel(configMatch,v));
          }
        }
      }
    }
    const snapshot=mark('config-snapshot',div('vp-config-now'));
    const changes=mark('config-changes',div('vp-config-deltas'));
    const options=d.slots.map(s=>[s.start,fmtSlot(s)+' · '+(s.products?count(s)+'/'+size+' 类':'未核实')]);
    const picker=mark('config-hour',selector('配置观测轮次（美西）',options,seen.at(-1).start,draw));
    const save=mark('config-export',action('导出当日快照',()=>{
      if(!live()||!save.isConnected)return;
      const page={page:1,page_size:all.length,total:all.length,items:all};
      download(save,'SP配置快照-'+d.start_date+'-'+d.ad_group_id,
        ['店铺','版本','版本发布（美西）','业务日','观测轮次（美西）','原件接收（美西）','活动 ID','广告组 ID',
          '父 ASIN','所选子 ASIN','对象类型','回执','对象 ID','推广 ASIN','投放内容','匹配方式','启停','投放反馈',
            '活动日预算 USD','竞价 USD','竞价策略','搜索顶部 %','其余搜索 %','商品页面 %','企业购 %','证据编号',
            '期间同额预算日志（美西）','操作来源','日志调整前 USD','日志调整后 USD','活动日志接收（美西）'],
        page,null,x=>[x.s.start,x.kind,x.row?.id].join('/'),({s,kind,row:r,status,logEvent:e})=>
          [d.store_id,d.release_id,d.published_at,d.start_date,s.start,r?.at,d.campaign_id,d.ad_group_id,
            d.parent_asin,d.child_asin,configKinds[kind],status,r?.id,r?.asin,r?.text,r?.match,r?.state,r?.serving,
            r?.budget,r?.bid,r?.strategy,...Object.keys(configPlaces).map(k=>r?.placements?.[k]),"'"+d.evidence_id,
            e?.at,e&&budgetReceiptKinds[e.origin],e?.before,e?.after,e&&log.received_at]);
    },'vp-soft'));
    function draw(start){
      if(!live())return;
      const s=d.slots.find(v=>v.start===start);
      snapshot.replaceChildren();
      if(!s?.products){snapshot.append(sub('该轮缺少可核实的商品归属，不展示配置。'));return;}
      for(const [kind,name] of Object.entries(configKinds)){
        const parts=s[kind];
        if(!parts?.length){
          snapshot.append(div('vp-cfg-gap',strong(name),sub(parts?'无本组匹配记录':'该类回执未核实')));continue;
        }
        for(const r of parts){
          const c=kind==='campaign',bid=c?r.budget:r.bid;
          const amounts=c?div('vp-cfg-bid',strong(budgetPrice(bid)),sub('日预算')):kind==='products'?sub('—'):
            div('vp-cfg-bid',strong(budgetPrice(bid)),sub(kind==='group'?'默认竞价':'竞价'));
          const hint=kind==='products'||c||kind==='group'?r.id:name+' · '+r.id;
          const object=div('vp-cfg-obj',strong(identify(kind,r)),sub(hint));
          const line=div('vp-cfg-row',object,amounts,div('',configLabel(configState,r.state),
            sub(configLabel(configServing,r.serving))),el('time','',time(r.at)));
          if(c){
            const places=Object.entries(configPlaces).map(([k,name])=>name+' '+
              (r.placements[k]===null?'—':r.placements[k]+'%'));
            line.append(sub('竞价策略 '+configLabel(configStrategy,r.strategy)+'　·　'+places.join('　')));
          }
          snapshot.append(line);
        }
      }
    }
    function deltas(list){
      return list.map(v=>{
        const btn=link('看本轮',()=>{
          if(!live()||!btn.isConnected)return;
          picker.value=v.s.start;draw(v.s.start);picker.focus({preventScroll:true});
          picker.scrollIntoView({block:'nearest'});
        });
        const times=div('',sub(time(v.start)+' 至 '+time(v.r.at)));
        if(v.event)times.append(mark('config-match',el('span','vp-cfg-linked',
          '日志同额 · '+time(v.event.at)+' '+budgetReceiptKinds[v.event.origin])));
        return div('vp-cfg-delta',div('',strong(identify(v.kind,v.r)+' · '+v.field),sub(v.r.id)),
          times,strong(v.left+' → '+v.right),btn);
      });
    }
    const feedback=service.length?el('details','vp-cfg-service',el('summary','','投放反馈变化 '+service.length+' 项'),
      div('vp-cfg-scroll',deltas(service))):null;
    changes.append(row(strong('相邻快照 · 设置变化 '+compare.length+' 项'),space(),
      sub(log?budgetReceiptStates[log.status]+(log.received_at?' · 美西接收 '+log.received_at.slice(5,10)+' '+time(log.received_at):''):
          '同一对象，两次接收之间')),
      compare.length?div('vp-cfg-scroll',deltas(compare)):sub('可比较的相邻快照未见设置变化。'),...(feedback?[feedback]:[]));
    root.replaceChildren(row(strong(d.start_date+' · 本组配置'),chip(seen.length+' / '+d.slots.length+' 轮已核归属',
      d.status==='ready'?'vp-green':'vp-warn'),space(),save),
      sub(window.PilotEvidenceNotes?.missing(d)||'','领星 OpenAPI · 美西时间。只比较相邻轮次的已知值。日志同额表示期间有一条前后金额一致的预算调整，快照不能证明计划时刻。'),
      changes,row(strong('每小时快照'),picker,space(),sub('右列为接收时间 · 横线表示无可核实的值')),snapshot);
    draw(picker.value);
  }

  const groupHourMetrics={cost:'花费',clicks:'点击',impressions:'曝光',orders:'订单',sales:'广告销售额'};
  function checkGroupHours(d,q,published,withUnits=false){
    const {pacificStamp,hash}=window.PilotTermReport.figures;
    const check=ok=>{if(!ok)throw Error('小时回执与当前版本、日期或广告组不一致，请重新读取。');};
    const day=q.start_date;
    const midnight=date=>{
      const at=['-07:00','-08:00'].map(z=>date+'T00:00:00'+z).find(pacificStamp);
      return Date.parse(at);
    };
    const next=new Date(Date.parse(day)+86400000).toISOString().slice(0,10);
    const hours=(midnight(next)-midnight(day))/3600000;
    const observed=t=>pacificStamp(t)&&t.slice(0,10)>=day&&Date.parse(t)<=Date.parse(d.published_at);
    check(d&&d.source==='lingxing-openapi'&&d.endpoint_id===27&&d.basis==='whole_group'&&
      d.timezone==='America/Los_Angeles'&&d.source_timezone===null&&d.attribution_window===null&&
      d.currency==='USD'&&hash(d.evidence_id)&&[23,24,25].includes(hours)&&d.pt_hours===hours&&
      pacificStamp(d.published_at)&&pacificStamp(published)&&d.published_at.slice(0,19)===published.slice(0,19)&&
      d.published_at.slice(-6)===published.slice(-6)&&d.published_at.slice(0,10)>=day&&
      d.intraday===(day===d.published_at.slice(0,10))&&
      Object.entries(q).every(([k,v])=>(v??null)===(d[k]??null))&&Array.isArray(d.items)&&d.items.length===24);
    const values=Object.keys(groupHourMetrics);
    if(withUnits)values.push('units');
    const amount=(s,signed=false)=>typeof s==='string'&&/^-?\d{1,64}(?:\.\d{1,64})?$/.test(s)&&
      (signed||!s.startsWith('-'));
    const valid=(m,n)=>m&&m.rows===n&&values.every(k=>{
      const v=m.values[k];
      return v===null||amount(v)&&(['cost','sales'].includes(k)||/^\d+(?:\.0+)?$/.test(v));
    })&&['cpc','acos','roas'].every(k=>m.display[k]===null||amount(m.display[k]));
    const rows=[];
    for(const [i,item] of d.items.entries()){
      const issue=hours===25&&i===1?'ambiguous_fall_hour':hours===23&&i===2?'nonexistent_spring_hour':null;
      check(item.hour===i&&item.clock_issue===issue);
      if(item.metrics!==null){
        check(valid(item.metrics,1));
        rows.push(item.metrics.values);
      }
    }
    const complete=rows.length===24&&hours===24&&!d.intraday;
    const absent=['missing','conflict'].includes(d.status);
    check(d.observed_hours===rows.length&&(absent?d.received_at===null:
      observed(d.received_at)&&(d.received_at.slice(0,10)===day)===d.intraday));
    check(rows.length?valid(d.group_observed,rows.length)&&
      d.status===(complete?'ready':d.intraday?'intraday':'partial'):
      d.group_observed===null&&(absent||['empty','no_record'].includes(d.status)));
    check(d.group_daily===null?d.daily_received_at===null:
      valid(d.group_daily,1)&&observed(d.daily_received_at)&&
      (d.daily_received_at.slice(0,10)===day)===d.intraday);
    // Compare exact decimal strings before display rounding. A missing source
    // field cannot contribute a zero to either the subtotal or its difference.
    const units=s=>{const [whole,fraction='']=s.split('.');return BigInt(whole+fraction.padEnd(64,'0'));};
    const sum=d.group_observed?.values;
    if(rows.length)for(const k of values){
      check(rows.some(x=>x[k]===null)?sum[k]===null:
        sum[k]!==null&&rows.reduce((v,x)=>v+units(x[k]),0n)===units(sum[k]));
    }
    if(d.hourly_minus_daily!==null){
      check(complete&&d.group_daily&&['cost','impressions','clicks'].every(k=>{
        const gap=d.hourly_minus_daily[k];
        return amount(gap,true)&&sum[k]!=null&&d.group_daily.values[k]!=null&&
          units(sum[k])-units(d.group_daily.values[k])===units(gap);
      }));
    }else check(!complete||!d.group_daily);
  }

  function groupHoursView(d){
    const gaps={conflict:'小时回执冲突，已暂缓展示。',missing:'未取得该日的广告组小时回执。',
      empty:'本次小时报表为空。',no_record:'已取得小时报表，没有匹配本组的记录。'};
    const partial=d.observed_hours<24||d.pt_hours!==24;
    const source=row(strong('本组小时表现'),sub(d.start_date+' · SP · OpenAPI'),
      d.observed_hours>0&&chip(d.intraday?'盘中小计':partial?'已见小计':'24 个小时有记录',
        d.intraday||partial?'vp-warn':'vp-green'),
      space(),d.received_at&&sub('美西接收 '+time(d.received_at)));
    const root=div('vp-gh-layout',source);
    if(!d.observed_hours){
      root.append(sub(d.intraday?'盘中 · ':'',gaps[d.status],'不能据此判断零花费或停投。'));
      return root;
    }
    const total=d.group_observed.values;
    const format=(k,v)=>v==null?'—':k==='cost'||k==='sales'?money(v):num(v);
    const observed=d.items.filter(x=>x.metrics);
    let selected=observed.reduce((a,b)=>Number(b.metrics.values.cost??-1)>Number(a.metrics.values.cost??-1)?b:a);
    const controls=div('vp-gh-switch'),bars=mark('focus-hour-bars',div('vp-hour-bars'));
    const detail=mark('focus-hour-values',div('vp-gh-selected'));
    let metric='cost';
    const select=item=>{
      selected=item;
      for(const node of bars.children)node.setAttribute('aria-pressed',String(Number(node.value)===item.hour));
      const m=item.metrics,v=m?.values;
      const issue=item.clock_issue==='ambiguous_fall_hour'?'回拨小时，偏移待核':
        item.clock_issue?'跳时小时，偏移待核':null;
      detail.replaceChildren(strong(hourLabel(item.hour)+'–'+hourLabel(item.hour+1)),
        ...(issue?[chip(issue,'vp-warn')]:[]),...(m?
        [...Object.keys(groupHourMetrics).map(k=>div('',sub(groupHourMetrics[k]),strong(format(k,v[k])))),
            div('',sub('CPC'),strong(money(m.display.cpc))),div('',sub('ACOS / ROAS'),strong(rate(m,'acos')+' / '+rate(m,'roas'))),
            ...(['cpc','roas','acos'].filter(k=>['unverified_rate','unverified_scale'].includes(m.sources?.[k]))
              .map(k=>chip(k.toUpperCase()+' 待核实','vp-warn')))]:[sub('该小时未返回记录')]));
    };
    const draw=()=>{
      for(const node of controls.children)node.setAttribute('aria-pressed',String(node.value===metric));
      const max=Math.max(0,...observed.map(x=>Number(x.metrics.values[metric])));
      bars.replaceChildren(...d.items.map(item=>{
        const val=item.metrics?.values[metric];
        const label=hourLabel(item.hour)+' · '+groupHourMetrics[metric]+' '+format(metric,val);
        const button=mark('focus-hour-bar',action('',()=>select(item),'vp-hour-bin'));
        button.setAttribute('aria-label',label);
        button.value=String(item.hour);
        button.title=label;
        const stick=div('vp-hour-stick');
        stick.style.height=(max&&val!=null?Number(val)/max*100:0)+'%';
        if(val==null)stick.classList.add('vp-no-hour');
        else if(Number(val)===0)stick.classList.add('vp-zero-hour');
        const text=val==null?'—':Number(val)===0?'0':'';
        button.append(div('vp-hour-well',text,stick),el('span','',String(item.hour).padStart(2,'0')));
        return button;
      }));
      select(selected);
    };
    for(const [k,label] of Object.entries(groupHourMetrics)){
      const button=mark('focus-hour-'+k,action([sub(label),strong(format(k,total[k]))],()=>{metric=k;draw();}));
      button.value=k;
      controls.append(button);
    }
    draw();
    root.append(row(sub('领星原始小时标签 · '+(partial||d.intraday?'有记录 '+d.observed_hours+' / 24 · ':'')+
      '横线为缺值，0 为真实零值'),
      space(),sub('全组金额 · 来源未标小时偏移和归因窗')),controls,bars,detail);
    if(d.pt_hours!==24)root.append(note('美西当日有 '+d.pt_hours+' 小时。保留原标签，不能唯一对应夏令时切换时段。'));
    const gap=d.hourly_minus_daily;
    if(gap){
      const delta=(Number(gap.cost)>0?'+':Number(gap.cost)<0?'−':'')+money(gap.cost.replace(/^-/,''));
      root.append(row(sub('小时合计 − 广告组日报'),strong('花费 '+delta),
        sub('点击 '+hourGap(gap.clicks)+'　曝光 '+hourGap(gap.impressions)),space(),
        sub('日报花费 '+money(d.group_daily.values.cost)+' · 美西接收 '+time(d.daily_received_at))));
    }else root.append(sub(d.intraday?'盘中数据仍会变化。':'',
      '仅在已结束的普通日、24 个小时与日报指标都可核实时比较流量及花费。'));
    return root;
  }

  function hourDirectory(slot) {
    const load=(day,page=1,token)=>fill(slot,signal=>get('ads/hour-index',
      {day,page,page_size:size,evidence_id:token},signal),data=>{
      const info=div('vp-pad',row(strong('SP 小时回执'),space(),
        data.days.length>0&&selector('已有广告组小时回执的日期',data.days.map(d=>[d,d]),data.day,day=>load(day))),
        sub('仅列出本版已收到小时明细的广告组，按报告日期查阅。默认打开有回执的最近一日。'));
      const open=async g=>{
        const ad={ad_type:'SP',profile_id:g.profile_id,campaign_id:g.campaign_id,ad_group_id:g.ad_group_id};
        const pane=div('vp-hour-lookup');
        info.querySelector('.vp-hour-lookup')?.remove();
        info.append(pane);
        await fill(pane,signal=>get('ads/groups',{...ad,page:1,page_size:1,window:7},signal),groups=>{
          const found=groups.items.find(x=>x.profile_id===ad.profile_id&&x.campaign_id===ad.campaign_id&&x.ad_group_id===ad.ad_group_id);
          pane.remove();
          drawer({mode:'hours',ad:found||{...ad,links:[]},original:groups.campaigns?.[found?.campaign_ref],
            portfolio:groups.portfolios?.[found?.portfolio_ref],coverage:groups.coverage,groupPage:groups,
            window:7,page:1,hourDay:data.day});
        });
      };
      slot.replaceChildren(info,table(['广告组 / 账号','所属活动','观测小时','曝光','点击','已见花费','已见销售额','复盘'],
        data.items.map(g=>[div('',strong(g.ad_group_id),sub(g.profile_id)),g.campaign_id,
          num(g.observed_hours)+' / '+data.pt_hours,num(g.metrics.values.impressions),num(g.metrics.values.clicks),
          money(g.metrics.values.cost),money(g.metrics.values.sales),mark('open-hour-group',link('查看小时 →',()=>open(g)))]),
        '所选日期没有可用的 SP 广告组小时明细。缺回执不代表广告停投。'),
        data.total>size?pager(data,p=>load(data.day,p,data.evidence_id)):sub('共 ',num(data.total),' 个组'),
        data.invalid_batches?note('有 ',data.invalid_batches,' 批小时回执需核查，未纳入列表。'):div(''));
    });
    load();
  }

  function hourContent(data,ops,loadDetail) {
    const scope=data.group_observed?.values, ref=data.group_daily?.values;
    const controls=div('vp-tabs vp-blue');
    const bars=div('vp-hour-bars');
    const detail=mark('hour-focus',div('vp-hour-focus'));
    const info=div('vp-hour-legend');
    const labels={cost:'花费',clicks:'点击',impressions:'曝光',sales:'销售额'};
    let metric='cost',current=data.detail.hour,seq=0;
    const number=(k,value)=>['cost','sales'].includes(k)?money(value):num(value);
    function draw(){
      const format=v=>number(metric,v);
      controls.replaceChildren(...Object.entries(labels).map(([k,n])=>mark('hour-'+k,tab(n,k===metric,()=>{metric=k;draw()}))));
      const max=Math.max(1,...data.items.map(r=>Number(r.group?.values?.[metric]||0)));
      bars.replaceChildren(...data.items.map(r=>{
        const value=r.group?.values?.[metric], label=hourLabel(r.hour)+' · '+labels[metric]+' '+format(value);
        const button=mark('hour-bar',action('',()=>choose(r.hour),'vp-hour-bin'));
        button.setAttribute('aria-label',label);
        button.setAttribute('aria-pressed',String(current===r.hour));
        button.title=label;
        const bar=div('vp-hour-stick');
        bar.style.height=present(value)?Math.max(0,100*Number(value)/max)+'%':'0%';
        if(!present(value))bar.classList.add('vp-no-hour');
        else if(Number(value)===0)bar.classList.add('vp-zero-hour');
        button.append(div('vp-hour-well',bar),el('span','',String(r.hour).padStart(2,'0')));
        return button;
      }));
      const item=data.items[current];
      info.replaceChildren(strong(hourLabel(current)+'–'+hourLabel(current+1)),sub('所选时段 · '+labels[metric]),
        strong(format(item.group?.values?.[metric])),space(),sub('最高 ',format(Math.max(...data.items.map(r=>r.group?.values?.[metric]??-Infinity)))));
    }
    function render(d) {
      const sample=data.items[d.hour],m=sample.group;
      const rowSet=(name,obj)=>[name,...['impressions','clicks','cost','orders','sales'].map(k=>number(k,obj?.values?.[k]))];
      const gap=t=>t?Object.values(t).some(v=>v==null)?'部分指标缺失':Object.values(t).every(v=>Number(v)===0)?'已见值一致':'有差异':'缺少可比回执';
      const placeTable=d.placements.map(x=>rowSet(placementName(x.placement),x.metrics));
      const same=m?.values;
      const matrix=table(['已见记录','曝光','点击','花费','订单','销售额'],[
        rowSet('本组',m),rowSet('本组投放合计',sample.targets),
        rowSet('活动下全部已见组',sample.all_groups),rowSet('活动广告位合计',sample.campaign_placements)]);
      const rows=d.targets.map(x=>[div('vp-name',strong(x.targeting||x.target_id),sub(matchName(x.match_type),' · ',x.asin||'商品待核'),
        sub('投放 ',x.target_id,' · 广告 ',x.ad_id)),placementName(x.placement),num(x.metrics.values.clicks),
        money(x.metrics.values.cost),money(x.metrics.display.cpc),money(x.metrics.values.sales),money(x.metrics.values.same_sales)]);
      const sideBySide=div('vp-hour-compare',row(strong('同小时核对'),
        sub('本组与投放 · '+gap(sample.group_minus_target)),space(),
        sub('活动各组与广告位 · '+gap(sample.all_groups_minus_placement))),matrix,
        sub('广告位属于整个活动，在多个组中查看也只计一次。投放和组是两种口径，不相加。'));
      detail.replaceChildren(row(strong(hourLabel(d.hour)+'–'+hourLabel(d.hour+1)+' · 本组表现'),
        chip(m?'原始小时报表':'该小时未返回',m?'vp-green':'vp-warn'),
        sample.clock_issue&&chip('夏令时边界 · 偏移待核','vp-warn')),
        metricBoxes([['广告花费',money(same?.cost)],['实际 CPC',money(m?.display.cpc)],['广告销售额',money(same?.sales)],
          ['同品销售额',money(same?.same_sales)],['ACOS / ROAS',rate(m,'acos')+' / '+rate(m,'roas')]]),
        sideBySide,el('details','vp-hour-places',el('summary','', '活动广告位明细 · ',d.placements.length,' 条'),
          table(['位置','曝光','点击','花费','订单','销售额'],placeTable,'当前小时没有该活动广告位明细。')),
        row(strong('本组投放明细'),space(),sub('归因天数未返回 · 使用源值')),
        table(['投放 / 商品','广告位','点击','花费','实际 CPC','广告销售额','同品销售额'],rows,'当前小时没有该组投放明细。'),
        d.total>d.page_size?pager(d,n=>choose(d.hour,n)):sub('共 ',num(d.total),' 条记录'));
    }
    async function choose(h,page=1) {
      current=h;
      const token=++seq;
      draw();
      if(data.detail.hour===h&&page===data.detail.page)return render(data.detail);
      detail.replaceChildren(empty('读取所选小时的投放和广告位…'));
      try{
        const result=await loadDetail(h,page);
        if(token!==seq||!detail.isConnected)return;
        if(result.hour!==h||result.page!==page)throw Error('小时不一致');
        render(result);
      }catch(e){
        if(token===seq&&detail.isConnected)detail.replaceChildren(note('未能取得该小时，未沿用其他时段的值。',link('重试',()=>choose(h,page))));
      }
    }
    draw();render(data.detail);
    const gaps=data.hourly_minus_daily;
    const diff=gaps?row(chip('小时合计 − 日报'),strong('曝光 '+hourGap(gaps.impressions)),sub('点击 '+hourGap(gaps.clicks)),
      sub('花费 '+money(gaps.cost)),space(),sub('日报曝光 '+num(ref?.impressions))):
      sub('小时标签未收齐、跨夏令时或日报证据不足，不展示全天差额。');
    const content=div('vp-pad vp-hour-view',
      row(strong(data.report_date+' · 广告组小时表现'),chip('SP'),space(),chip(data.observed_hours+' 个小时有记录',data.full_hour_labels?'vp-green':'vp-warn')),
      sub('按领星报告日与小时原值展示。上游未给出独立时区偏移和归因窗，不按所选天数换算，也不推断调整效果。'),
      data.pt_hours!==24&&note('按美西时钟该日有 ',data.pt_hours,' 小时。来源缺少 UTC 偏移，无法唯一对应夏令时时段。'),
      data.status==='conflict'&&note('部分小时来源存在冲突，相关明细已隔离。'),
      data.missing_hours.length>0&&note('本组未返回 ',num(data.missing_hours.length),' 个小时，缺失处保留空值。'),
      metricBoxes([['已见曝光',num(scope?.impressions)],['已见点击',num(scope?.clicks)],['已见花费',money(scope?.cost)],
        ['实际 CPC',money(data.group_observed?.display?.cpc)],['已见销售额',money(scope?.sales)]]),
      div('vp-hour-gap',diff),row(strong('报告小时'),space(),controls),bars,info,
      budgetEvents(ops?.campaign?.budget_series,data.report_date)||sub('未取得该日的活动预算日志。'),
      detail);
    return content;
  }

  function hourPanel(slot,state,reload) {
    const g=state.ad;
    const chosen=state.wordDay || state.hourDay || state.reviewDay || state.day || ctx.end_date;
    const scope={start_date:chosen,end_date:chosen,profile_id:g.profile_id,campaign_id:g.campaign_id,ad_group_id:g.ad_group_id};
    const dayInput=el('input');
    Object.assign(dayInput,{type:'date',min:ctx.start_date,max:ctx.end_date,value:chosen});
    dayInput.setAttribute('aria-label','小时报告日');
    dayInput.onchange=()=>{if(dayInput.value&&dayInput.validity.valid)reload({hourDay:dayInput.value,reviewDay:dayInput.value});};
    const validate=d=>{
      if(d.profile_id!==g.profile_id||d.campaign_id!==g.campaign_id||d.ad_group_id!==g.ad_group_id||d.ad_type!=='SP') {
        throw Error('小时回执对象不一致');
      }
      return d;
    };
    const target=mark('hours-content',div(''));
    slot.replaceChildren(div('vp-pad',row(strong('小时与预算'),dayInput,space(),
      link('查看当日操作',()=>drawer({...state,mode:'timeline',day:chosen,action:null,shared:true,
        scroll:0,page:1,evidence_id:undefined},true)))),target);
    fill(target,signal=>Promise.all([
      get('ads/hours',{...scope,page_size:size,evidence_id:state.evidence_id},signal),
      get('ads/daypart',{...scope,ad_type:'SP',window:state.window},signal).catch(()=>null)
    ]),([data,ops])=>{
      validate(data);
      if(ops)validate(ops);
      state.evidence_id=data.evidence_id;
      const fetchPage=async(hour,page)=>{
        const fresh=validate(await get('ads/hours',{...scope,page_size:size,evidence_id:data.evidence_id,hour,page}));
        return fresh.detail;
      };
      target.replaceChildren(hourContent(data,ops?.items?.[0],fetchPage),evidence(data));
    });
  }

  function relatedLog(x) {
    const other=x.cross_source_candidate;
    if(!other) return {};
    const label = {exact:'字段一致',state_case:'状态大小写不同',decimal_format:'出价格式不同',
      missing_bid:'两条日志均缺少原出价'}[other.basis] || '相似记录';
    const timeGap=other.seconds ? '相差 '+other.seconds+' 秒' : '同一时刻';
    return {tag:chip('跨来源 · '+timeGap), detail:div('vp-related-log',
      row(strong('另一条相似记录'),sub(label,' · 均保留')),
      sub(time(other.occurred_at),' 美西 · ',other.function_name),
      sub('原始字段　',JSON.stringify([other.before_value,other.after_value])),
      sub('事件 ',other.event_id))};
  }

  function configurationView(x) {
    const ev = x.configuration_evidence;
    if (!ev || x.object_type!=='NEGATIVE_KEYWORD') return {};
    const hit = ev.status === 'matched';
    const issue = {not_found:'快照未见此对象',conflict:'快照冲突',empty:'快照为空',missing:'缺少快照',
      ambiguous:'同一对象出现多次',name_mismatch:'词面不一致',invalid:'对象信息不完整',unverified:'配置待核'};
    const timing = {before:'操作前快照',after:'操作后快照',same:'同时点快照'}[ev.relative_to_event] || '快照';
    const description = hit ? timing+' · '+negativeMatchName(ev.match_type) : (issue[ev.status] || '配置待核');
    return {tag:chip(description,hit?'vp-config-chip':''),
      detail:hit && div('vp-config-record',row(strong(timing),chip(negativeMatchName(ev.match_type)),sub(stateName(ev.state))),
        sub(time(ev.observed_at),' 美西 · 仅代表快照时的配置'),
        sub('第 ',num(ev.page_no),' 页 / 第 ',num(ev.row_no),' 行 · 批次 ',ev.batch_id))};
  }

  function timeline(slot, state, data, reload,held=false) {
    const days = [];
    const stop = Date.parse(ctx.end_date);
    for (let t = Date.parse(ctx.start_date); t <= stop && days.length < 366; t += 86400000) {
      const day = new Date(t).toISOString().slice(0, 10);
      days.push(tab(md(day), state.day === day, () => reload({day})));
    }
    const beforeOnly=state.action===placementBefore;
    const select = selector('操作类型', [['', '全部操作类型'], ...Object.entries(actionLabels),
      ...(state.ad.ad_type==='SP'?[[placementBefore,'广告位原值待核']]:[])],
      state.action || '', action => reload({action}));
    const scopeSelect = selector('操作层级', [['all', '组内与所属活动'], ['group', '仅组内']],
      state.shared === false ? 'group' : 'all', v => reload({shared:v==='all',fieldChoice:v==='all',fieldNote:null}));
    slot.append(div('vp-pad', row(strong(state.productScope?'操作字段明细':'操作时间轴'), sub(num(data.total),
      beforeOnly?' 条来源日志 · 时间倒序':' 条字段与操作记录 · 时间倒序'),
      space(), select, scopeSelect),
      state.wordDay ? sub(state.wordDay, ' · 仅本日，返回原词可选择其他日期') :
        state.productScope ? null :
        div('vp-day-strip', tab('全部日期', !state.day, () => reload({day: null})), ...days),
      beforeOnly ? sub('同一条日志中的广告位原值合并展示。新值未返回，无法确认是否调整。') :
      !trial()&&state.ad.ad_type === 'SP' && row(sub('分页会拆开同一操作的不同字段。查看整日统计可合并来源记录。'), space(),
        mark('go-review', link('按日复盘 →', () => frames.at(-2)?.mode === 'daypart' ? back() : reload({mode: 'daypart', action: null, reviewDay: state.wordDay || state.day}))))));
    if(state.productScope&&data.keyword_configuration?.reason==='snapshot_outside_period'){
      slot.append(mark('negative-outside',note('否定关键词快照在所选日期外。下方仅按当时的操作日志显示匹配方式。')));
    }
    if(held&&!data.items.length)return slot.append(empty('当前可核实的字段没有匹配项，不能据此判断当天未发生操作。'));
    if(beforeOnly)return slot.append(data.items.length?div('vp-time-list',data.items.map(placementEvidence)):
      empty('已取得的日志中没有仅返回原值的广告位字段。'));
    if (!data.items.length) return slot.append(empty('该范围没有返回匹配操作'));
    if(!trial()&&state.ad.ad_type==='SP' && state.day && state.shared!==false &&
        (!state.action||['DAYPART_BUDGET','BUDGET_CHANGE'].includes(state.action))){
      const plot=div('vp-one-day');
      slot.append(plot);
      fill(plot,signal=>get('ads/daypart',{...binding(state.ad),start_date:state.day,end_date:state.day,window:state.window},signal),all=>{
        if(all.campaign_id!==state.ad.campaign_id||all.profile_id!==state.ad.profile_id||all.ad_group_id!==state.ad.ad_group_id)
          throw Error('活动预算不属于此组');
        const view=budgetEvents(all.items?.[0]?.campaign?.budget_series,state.day);
        plot.replaceChildren(...(view?[view]:[]));
      });
    }
    if (data.items.some(x=>x.configuration_evidence)) {
      const source = data.keyword_configuration;
      slot.append(div('vp-config-guide', strong('否词核对　'),
        '匹配方式以当次操作日志为准。另列同一对象的配置快照，快照无法证明操作时的匹配方式。',
        source && sub('所选版本的关键词配置 · ',status(source.state), source.received_at ? ' · '+time(source.received_at)+' 美西' : '')));
    }
    const timeline = div('vp-time-list');
    for (const x of data.items) {
      const label = x.action_label || actionLabels[x.action_type] || x.action_type;
      const before = hasValue(x.before_value) ? x.before_value : '—';
      const after = hasValue(x.after_value) ? x.after_value : '—';
      const fieldLabel = ['DAYPART_BID','BID_CHANGE'].includes(x.action_type) ? '出价' :
        ['DAYPART_BUDGET','BUDGET_CHANGE'].includes(x.action_type) ? '预算' :
        x.action_type==='PLACEMENT_ADJUST' ? '调幅' : '值';
      const reason = x.context_note === 'sp_history_no_action' ? '领星未提供变更内容' :
        x.context_note === 'status_not_returned' ? '未返回调整后状态，无法确认启停' :
        x.field_changed === 'PORTFOLIO_ID' && x.after_value === '' ? '未返回调整后的广告组合' :
        x.context_note === 'create' ? '创建记录' :
        !hasValue(x.before_value) && hasValue(x.after_value) ? '原'+fieldLabel+'未返回' :
        !hasValue(x.after_value) && hasValue(x.before_value) ? '未返回调整后'+fieldLabel :
        hasValue(x.before_value) && hasValue(x.after_value) ? '未确认变动' : '前后值未成对';
      const neg = String(x.action_type).startsWith('NEGATIVE') || x.object_type==='NEGATIVE_KEYWORD' || x.object_type==='NEGATIVE_TARGET';
      const config = configurationView(x);
      const peer = relatedLog(x);
      const title = row(chip(label, neg ? 'vp-warn' : 'vp-green'),
        x.action_type==='PLACEMENT_ADJUST' && chip(eventField(x.field_changed)),
        !pairedChange(x) && !neg && chip(reason, 'vp-warn'),
        sub(x.level === 'campaign' ? '活动级' : '组内', ' · ', origins[x.execution_source] || x.execution_source,
          x.function_name ? ' · ' + x.function_name : ''),
        neg && chip('日志 · '+negativeMatchName(x.negative_match_type) + (x.negative_details?.match_source === 'operate_before' ? ' · 移除前记录' : ''), 'vp-warn'),
        config.tag,peer.tag,
        x.possible_duplicate && chip('疑似重复，已保留', 'vp-warn'));
      const entity = x.object_name || x.negative_details?.text ||
        (x.object_type==='NEGATIVE_KEYWORD' ? '否词原文未返回' : eventField(x.field_changed) || x.object_id || '变动');
      const desc = el('summary', '', title, div('vp-change', entity,
        neg && before==='—' && after==='—' ? null : row(before, ' → ', strong(after))));
      const original = el('details','vp-event-source',el('summary','','原始字段与批次'),
        rawLogContext(x.source_context),sub('批次 ', x.batch_id),sub('事件 ', x.event_id),
        el('pre','',JSON.stringify({before:x.before_value,after:x.after_value,negative:x.negative_details},null,2)));
      const details = el('details', '', desc, sub('对象 ', x.object_id, x.field_changed ? ' · 字段 '+x.field_changed : ''),
        config.detail, peer.detail, original);
      timeline.append(div('vp-event', div('', strong(time(x.occurred_at).slice(11)), sub(md(x.day))), details));
    }
    slot.append(timeline);
  }

  function negativeCalendar(slot,state,data,reload){
    const {iso,hash,pacificStamp}=window.PilotTermReport.figures;
    const first=Date.parse(data.start_date),length=1+(Date.parse(data.end_date)-first)/86400000;
    const invalid=()=>{throw Error('历史快照的时间、层级或回执不一致，请重新选择。');};
    const grades={ready:'完整回执',empty:'两项均空',partial:'部分回执',missing:'未取得',conflict:'待核验'};
    const taken=r=>r.state==='captured'||r.state==='empty';
    if(data.basis!=='daily_snapshot'||data.historical_match_inference!==false||!hash(data.evidence_id)||
        data.timezone!=='America/Los_Angeles'||data.currency!=='USD'||!pacificStamp(data.published_at)||
        Math.trunc(Date.parse(data.published_at)/1000)!==Math.trunc(Date.parse(state.proof.published)/1000)||
        data.search!==(state.search||'')||data.include_campaign!==(state.shared!==false)||
        !iso(data.detail_date)||state.negativeDay&&data.detail_date!==state.negativeDay||
        !Number.isInteger(length)||length<1||length>365||!Array.isArray(data.days)||data.days.length!==length||
        !Number.isSafeInteger(data.total)||data.total<0||data.page!==state.page||data.page_size!==size||
        !Array.isArray(data.items)||data.items.length!==Math.min(size,Math.max(0,data.total-(data.page-1)*size))||
        data.has_more!==(data.page*size<data.total))invalid();
    const visible=[];
    for(const [i,r] of data.days.entries()){
      if(!iso(r.day)||Date.parse(r.day)!==first+i*86400000||!state.proof.native.includes(r.day))invalid();
      const refs=[r.keyword,r.target];
      for(const e of refs){
        if(!e||!['captured','empty','missing','conflict'].includes(e.state))invalid();
        if(taken(e)?!pacificStamp(e.received_at)||e.received_at.slice(0,10)!==r.day||
          Date.parse(e.received_at)>Date.parse(data.published_at):e.received_at!==null)invalid();
      }
      const n=refs.filter(taken).length;
      const expected=n===2?(refs.every(v=>v.state==='empty')?'empty':'ready'):
        n?'partial':refs.some(v=>v.state==='conflict')?'conflict':'missing';
      if(r.status!==expected)invalid();
      if(n)visible.push(r.day);
    }
    const current=data.days.find(r=>r.day===data.detail_date);
    if(!current||data.status!==current.status||!state.negativeDay&&data.detail_date!==(visible.at(-1)||data.end_date)||
        !Array.isArray(data.evidence)||data.evidence.length!==2||data.evidence.some(e=>{
          const r=current[e.variant];
          return !r||r.state!==e.state||r.received_at!==e.received_at||
            (taken(e)?e.snapshot_date!==current.day||!hash(e.batch_id):e.snapshot_date!=null||e.batch_id!=null);
        }))invalid();
    state.negativeDay=current.day;
    const select=mark('negative-day',selector('快照采集日（美西）',data.days.slice().reverse().map(
      r=>[r.day,r.day+' · '+grades[r.status]]),current.day,d=>{
        if(slot.isConnected&&frames.at(-1)===state&&data.days.some(r=>r.day===d))
          reload({negativeDay:d});
      }));
    const go=(k,label,d)=>{
      const btn=mark(k,action(label,()=>{
        if(d&&slot.isConnected&&frames.at(-1)===state)reload({negativeDay:d});
      },'vp-soft'));
      btn.disabled=!d;
      return btn;
    };
    return row(sub('采集日 · 美西'),select,go('negative-prev','上一份',visible.filter(d=>d<current.day).at(-1)),
      go('negative-next','下一份',visible.find(d=>d>current.day)),sub(visible.length+' / '+length+' 天有回执'));
  }

  function negatives(slot, state, data, reload) {
    if(state.productScope){
      const {pacificStamp}=window.PilotTermReport.figures;
      const daily=state.negativeHistory===true,calendar=daily?negativeCalendar(slot,state,data,reload):null;
      const inRange=t=>pacificStamp(t)&&t.slice(0,10)>=data.start_date&&t.slice(0,10)<=data.end_date&&
        (!daily||t.slice(0,10)===data.detail_date);
      const refs=data.evidence;
      const labels={keyword:'否定关键词',target:'否定投放'};
      const grades={captured:'已取快照',empty:'空回执',missing:'缺快照',conflict:'快照待核'};
      const valid=data.basis===(daily?'daily_snapshot':'snapshot_at_release')&&data.historical_match_inference===false&&
        Array.isArray(refs)&&refs.length===2&&new Set(refs.map(r=>r.variant)).size===2&&
        refs.every(r=>Object.hasOwn(labels,r.variant)&&Object.hasOwn(grades,r.state)&&
          (r.state==='missing'?r.received_at===null&&r.batch_id===null:
            r.state==='conflict'||inRange(r.received_at)&&(!r.first_received_at||inRange(r.first_received_at))))&&
        Array.isArray(data.items)&&data.items.every(item=>inRange(item.observed_at)&&
          (item.level==='group'||state.shared!==false&&item.level==='campaign')&&
          refs.some(r=>r.state==='captured'&&r.batch_id&&r.batch_id===item.batch_id));
      if(!valid)throw Error('否词快照与所选日期或层级不符。');
      const available=refs.some(r=>r.state==='captured');
      const inspect=(k,label)=>mark('negative-'+k,action(label,()=>{
        if(!slot.isConnected||frames.at(-1)!==state)return;
        drawer({...state,mode:'timeline',action:k,day:null,...(daily?{period:data.detail_date}:{}),
          kind:null,search:'',page:1,evidence_id:undefined,scroll:0,
          shared:false,fromNegative:true,fieldChoice:undefined,fieldNote:null},true);
      },'vp-soft'));
      const statuses=refs.map(r=>{
        const text=r.reason==='snapshot_outside_period'?'快照在所选日期外':
          r.reason==='snapshot_time_unverified'?'采集时间待核':grades[r.state];
        return chip(labels[r.variant]+' · '+text,['missing','conflict'].includes(r.state)?'vp-warn':'');
      });
      const history=window.RuiyiFocus.release_kind==='focus'&&mark('negative-history',action(
        daily?'返回最新快照':'按日查快照',()=>{
          if(slot.isConnected&&frames.at(-1)===state)reload({negativeHistory:!daily,negativeDay:null,search:''});
        },daily?'vp-soft':'vp-teal'));
      slot.append(div('vp-pad',row(strong('否词与否定投放'),history,space(),
        (available||state.search)&&search('搜索否词',state.search,search=>reload({search})),
        selector('否定层级',[['all','含活动级'],['group','仅组内']],state.shared===false?'group':'all',
          v=>reload({shared:v==='all'}))),
        calendar,mark('negative-coverage',row(...statuses)),
        row(sub(daily?data.detail_date+' 的操作日志':'所选日期的操作日志',state.search?' · 不沿用快照搜索词':''),inspect('NEGATIVE_ADD','查看新增'),inspect('NEGATIVE_REMOVE','查看移除')),
        sub('快照只反映采集时点的配置，不能确定哪天新增或移除。')));
      if(!available){
        slot.append(empty(daily&&data.status==='empty'?'当日两项查询均为空，仅说明采集时点未返回记录。':
          '所选日期没有可展示的否定明细，无法据此判断是否设置过否词。'));
        return;
      }
      slot.append(table(['层级','否词或对象','匹配方式','状态','采集时间（美西）'],data.items.map(x=>[
        x.level==='campaign'?'活动':'组内',div('',x.text||x.object_id,sub(x.negative_type)),negativeMatchName(x.match_type),
        stateName(x.state),time(x.observed_at)]),'已取得的快照中没有匹配记录。'));
      return;
    }
    slot.append(div('vp-pad', row(strong('否词与否定投放'), space(),
      search('搜索否词', state.search, search => reload({search})),
      selector('否定层级', [['all', '含活动级'], ['group', '仅组内']],
        state.shared === false ? 'group' : 'all', x => reload({shared: x === 'all'}))),
      sub('快照显示采集时点状态。区间内新增或移除请查看广告操作。')),
      table(['层级', '否词或对象', '匹配方式', '状态', '采集时间'], data.items.map(x => [
        x.level === 'campaign' ? '活动' : '组内', div('', x.text || x.object_id, sub(x.negative_type)),
        negativeMatchName(x.match_type), stateName(x.state), time(x.observed_at)]), '未返回匹配的否定投放快照'));
  }

  const measures = (item, w) => {
    const m = item.metrics || item.observed_metrics;
    return m ? {...m, ...(m.provider_metrics || m.windows?.[String(w)] || {})} : null;
  };
  const observedMark = item => !item.metrics && item.observed_metrics ?
    chip(item.intraday?'盘中小计':item.intraday===false?'已观察小计':'部分数据','vp-warn') : null;

  function termPeriodNote(data,exact){
    const refs=(data.evidence||[]).filter(r=>r.reason==='intraday_as_of_release');
    const cards=(data.coverage||[]).filter(r=>r.intraday);
    if(!refs.length&&!cards.length&&!data.intraday_days)return '';
    const card=cards[0],day=data.end_date;
    const empty=card?.receipt_status==='empty';
    const expected=card?.required;
    if(data.status!=='partial'||data.intraday_days!==1||cards.length!==1||
       card.day!==day||day!==data.published_at?.slice(0,10)||card.status!=='partial'||
       ![1,2].includes(expected)||!refs.length||refs.length>expected||refs.length!==card.available||
       new Set(refs.map(r=>r.variant)).size!==refs.length||
       refs.some(r=>r.day!==day||!['keyword','target'].includes(r.variant)||!['captured','empty'].includes(r.state))||
       card.receipt_status!==(refs.length<expected?'partial':refs.every(r=>r.state==='empty')?'empty':'ready')||
       data.intraday_empty_days!==Number(empty)||
       !exact&&data.items.some(r=>r.metrics!=null||!r.observed_metrics||r.intraday!==(r.last_observed===day)))
      throw Error('搜索词盘中回执与所选日期不一致，请重新查询。');
    const gaps=data.coverage.filter(r=>r.available<r.required).length;
    const scope=empty?'盘中空回执':card.available<expected?'盘中已收 '+card.available+' / '+expected+' 类回执':
      !exact&&!data.total?'盘中无匹配':'盘中小计';
    return '美西 '+day+' · '+scope+'。'+(gaps?gaps+' 天回执未齐。':'')+
      '盘中数据仍会更新，未返回的原词和金额不计为零。';
  }

  function sameProduct(m, label) {
    return row(chip(label), sub('订单 ', num(m?.same_orders)), sub('销量 ', num(m?.same_units)),
      sub('销售额 ', money(m?.same_sales)));
  }

  function termPeerPanel(state, daily) {
    // Do not inherit a product, campaign or group restriction when looking up
    // the same raw query. Account, report family, source, window and dates stay fixed.
    const {ad, term, window: win, kind} = state;
    const panel = mark('word-groups', div('vp-word-groups'));
    const button = mark('word-cross', action('同词跨组', () => toggle(panel.hidden)));
    const args = {profile_id:ad.profile_id, ad_type:ad.ad_type, window:win,
      query:term.query, target_type:kind, page_size:10};
    panel.setAttribute('aria-label','同一原词跨广告组对比');
    panel.setAttribute('role','region');
    panel.hidden = true;
    button.setAttribute('aria-expanded','false');

    function fetchPage(page, evidenceId) {
      if (!panel.isConnected || !button.isConnected) return;
      fill(panel, signal => get('ads/terms', {...args, page, evidence_id:evidenceId}, signal), data => {
        const groups = new Set();
        const validItem = item => {
          if (item.query !== term.query || !item.term_id || !item.campaign_id || !item.ad_group_id) return false;
          const key = item.campaign_id + '/' + item.ad_group_id;
          if (groups.has(key)) return false;
          groups.add(key);
          return item.campaign_id !== ad.campaign_id || item.ad_group_id !== ad.ad_group_id ||
            item.term_id === term.term_id;
        };
        if (data.profile_id !== ad.profile_id || data.ad_type !== ad.ad_type || data.window !== win ||
            data.campaign_id != null || data.ad_group_id != null || !data.evidence_id ||
            data.page !== page || data.page_size !== args.page_size ||
            !Array.isArray(data.items) || !data.items.every(validItem) ||
            kind && (!data.evidence?.length || !data.evidence.every(r => r.variant === kind)) ||
            !Array.isArray(daily.evidence) || !Array.isArray(data.evidence) ||
            JSON.stringify(data.evidence) !== JSON.stringify(daily.evidence)) {
          throw new Error('原词或广告报表范围有变化，已停止展示跨组数据');
        }
        const type = kind === 'keyword' ? '关键词' : kind === 'target' ? '定向投放' : '全部投放';
        const windowLabel = ad.ad_type === 'SB' ? '报表默认归因' : win + ' 天归因';
        const info = row(strong('同词跨组'), sub(num(data.total), ' 个组 · ', type, ' · ', windowLabel));
        const grid = table(['活动 / 广告组', '点击 / 实际 CPC', '花费 / 广告销售', '同品销售 / 订单', 'ACOS / ROAS', '逐日'],
          data.items.map(item => {
            const m = measures(item, win);
            const here = item.campaign_id === ad.campaign_id && item.ad_group_id === ad.ad_group_id;
            const group = {profile_id:ad.profile_id, ad_type:ad.ad_type,
              campaign_id:item.campaign_id, ad_group_id:item.ad_group_id};
            const open = () => {
              // A peer can belong to a different campaign. Its name, budget and
              // settings must never be copied from the group currently open.
              state.returnPeer = {page, evidenceId:data.evidence_id, win};
              drawer({ad:group, groupPage:{items:[group]}, mode:'term-days', term:item, day:null,
                page:1, scroll:0, window:win, kind, fromPeer:true}, true);
            };
            return [div('vp-sub', '活动 ', item.campaign_id, sub('组 ', item.ad_group_id), observedMark(item)),
              div('', num(m?.clicks), sub(money(m?.cpc))), div('', money(m?.cost), sub(money(m?.sales))),
              div('', money(m?.same_sales), sub(num(m?.same_orders), ' 单')), moneyPair(m),
              here ? chip('当前组') : mark('word-peer', link('查看逐日',open))];
          }), '没有符合该原词的广告组记录');
        const meta = sub(range(), ' · 账号 ', ad.profile_id, ' · ', ad.ad_type, ' · 版本 #', ctx.release_id);
        const partial = data.status !== 'ready' ? note(status(data.status), ' · 仅列出已观察到的广告组，缺失值未补零。') : '';
        const controls = pager(data, next => fetchPage(next, data.evidence_id));
        const head = div('vp-pad', info, meta, div('vp-word-context',term.query),
          sub('按整段日期和原词精确匹配，含当前组。不按商品分摊。'), partial);
        panel.replaceChildren(head, grid, controls);
      });
    }

    function toggle(expanded, previous) {
      panel.hidden = !expanded;
      button.setAttribute('aria-expanded', String(expanded));
      button.textContent = expanded ? '收起跨组对比' : '同词跨组';
      if (expanded) fetchPage(previous?.page || 1, previous?.evidenceId);
      else {
        loading.get(panel)?.abort();
        loading.delete(panel);
        panel.removeAttribute('aria-busy');
        panel.replaceChildren();
      }
    }

    return {panel, button, restore() {
      const old = state.returnPeer;
      state.returnPeer = null;
      if (old && old.win === win) toggle(true, old);
    }};
  }

  function terms(slot, state, data, reload) {
    const type = selector('投放类型', [['','全部投放'], ['keyword','关键词'], ['target','商品定位']],
      state.kind || '', kind => reload({kind}));
    const searchBar=search('搜索客户搜索词',state.search,search=>reload({search}));
    const input=searchBar.querySelector('input');
    let comparison=null;
    if(trial()&&window.RuiyiFocus?.release_kind==='focus'&&data.ad_type==='SP'&&
      data.window_compare_at&&window.PilotGroupCompare?.create){
      const pin=ctx;
      const current=()=>ctx===pin&&slot.isConnected&&modal?.open&&frames.at(-1)===state&&
        data.evidence_id===state.evidence_id&&input.value===(state.search||'')&&type.value===(state.kind||'');
      const control={...data,group_id:data.ad_group_id,attribution:'openapi_window',
        targeted_as_of:data.window_compare_at,days:data.coverage.map(v=>({day:v.day,product_matched:true}))};
      async function compare(day,digest,signal,through,historyDigest){
        if(!current())throw Error('stale_group');
        const detail=day!==undefined;
        const request={...binding(state.ad),evidence_id:data.evidence_id,page:1,page_size:size,
          window:data.window,search:state.search,target_type:state.kind,
          start_date:data.start_date,end_date:data.end_date,compare_group:'1'};
        if(detail){
          if(!control.days.some(r=>r.day===day)||!/^[a-f0-9]{64}$/.test(digest||''))throw Error('invalid_source');
          if(through!==undefined){
            if(!control.days.some(r=>r.day===through))throw Error('invalid_range');
            request.source_start=day;request.source_end=through;
          }else request.source_day=day;
          if(historyDigest)request.history_digest=historyDigest;
          request.source_digest=digest;
        }
        const d=await get('ads/terms',request,signal);
        const result=!detail?d.comparison:through===undefined?d.source_detail:d.source_list;
        if(!current()||signal?.aborted||d.window_compare_at!==data.window_compare_at||d.evidence_id!==data.evidence_id||
           d.profile_id!==data.profile_id||d.campaign_id!==data.campaign_id||d.ad_group_id!==data.ad_group_id||
           d.published_at!==data.published_at||d.window!==data.window||d.ad_type!=='SP'||
           !/^[a-f0-9]{64}$/.test(result?.source_digest||'')||
           detail&&(result.source_digest!==digest||(through===undefined?result.day!==day:
             result.start_date!==day||result.end_date!==through))||
           historyDigest&&result.detail_digest!==historyDigest)throw Error('stale_evidence');
        return result;
      }
      comparison=window.PilotGroupCompare.create({data:control,windowDays:data.window,current,
        request:()=>compare(),sources:compare,
        references:(start,end,pin,signal)=>compare(start,pin,signal,end),
        history:(day,pin,detail,signal)=>compare(day,pin,signal,undefined,detail)});
      for(const evt of ['input','change','search'])input.addEventListener(evt,()=>comparison.setDraftPending?.(!current()));
    }
    const blank=data.status==='empty'||(data.intraday_empty_days&&data.start_date===data.end_date)
      ?'本次搜索词报表为空，未返回原词明细。':data.status==='partial'
        ?'已收到的回执中没有匹配的搜索词，暂不能判断完整区间。':'没有返回匹配的搜索词。可调整投放类型与检索内容。';
    slot.append(div('vp-pad', row(strong('客户搜索词'), sub(num(data.total), ' 条 · 整组范围'), space(),
      searchBar, type), comparison&&div('trp vp-window-compare',comparison)),
      table(['客户搜索原词', '投放数', '点击 / 花费', '订单 / 件数', '广告销售额', 'ACOS / ROAS', '操作'],
        data.items.map(item => {
          const m = measures(item);
          const open = () => drawer({...state, term: item, mode: 'term-days', day: null,
            page: 1, evidence_id: undefined, scroll: 0}, true);
          const selected = state.returnTerm === item.term_id;
          return [div('vp-term', action(item.query, open, selected ? 'vp-title vp-return-term' : 'vp-title'),
            sub(num(item.observed_days), ' 天有记录'),
            observedMark(item)), num(item.target_count), div('', num(m?.clicks), sub(money(m?.cost))),
            div('', num(m?.orders) + ' / ' + num(m?.units), sub('同品 ',num(m?.same_orders),' / ',num(m?.same_units))),
            div('', money(m?.sales), sub('同品 ',money(m?.same_sales))), moneyPair(m), mark('term-days', link('逐日表现 →', open))];
        }), blank));
  }

  function dailyTable(items, onDay) {
    return table(['日期', '曝光', '点击', '花费', 'CPC', '订单', '广告销售', 'ACOS', 'ROAS'], items.map(item => {
      const m = measures(item);
      return [div('', onDay ? mark('day', link(md(item.day), () => onDay(item.day))) : md(item.day),
        item.intraday && sub('盘中'), item.status !== 'ready' && sub(status(item.status))), num(m?.impressions), num(m?.clicks),
        money(m?.cost), money(m?.cpc), num(m?.orders), money(m?.sales), rate(m, 'acos'), rate(m, 'roas')];
    }));
  }

  const placementPanel=(...args)=>window.PilotSPPlacements.panel({
    div,row,space,sub,strong,note,chip,action,mark,el,selector,num,time,download,budgetPrice,table
  },...args);

  function group(slot, data) {
    const source = {spProductAdReports: 'SP 推广商品报表按整组汇总',
      hsaAdGroupReports: 'SB 广告组报表，含 SBV，采用报表默认归因',
      sdAdGroupReports: 'SD 广告组报表'}[data.source] || '广告组来源待核';
    slot.append(div('vp-pad', strong('广告组逐日表现'), sub(source)), dailyTable(data.items));
    if(trial()&&window.RuiyiFocus.release_kind==='focus'&&data.ad_type==='SP'&&Object.hasOwn(data,'placement_days')){
      const pin=ctx;
      return slot.append(placementPanel(data,data.placement_days,()=>pin===ctx&&slot.isConnected&&modal?.open));
    }
    if (data.placement_scope === 'unsupported' || data.ad_type === 'SD')
      return slot.append(div('vp-pad', sub('SD 暂无可核验的活动广告位报表。')));
    const sb = data.ad_type === 'SB';
    const columns = sb ? ['创意类型'] : ['竞价策略', '调幅'];
    slot.append(div('vp-pad', strong('所属活动的广告位'), sub('活动层报表，不分摊至广告组')),
      table(['日期', '广告位', ...columns, '花费', '广告销售', 'ACOS / ROAS'],
        (data.campaign_placements || []).map(x => {
          const m = measures(x);
          const dims = sb ? [x.creative_type] : [x.bidding_strategy,
            present(x.bid_adjustment_pct) ? x.bid_adjustment_pct + '%' : '—'];
          return [md(x.day), x.placement_code, ...dims, money(m?.cost), money(m?.sales), moneyPair(m)];
        }), '未返回该活动的广告位明细'));
  }


  function trend(all, state, choose) {
    const root = div('vp-chart');
    const chosen = state.day;
    const options = [['cost','花费'], ['clicks','点击'], ['cpc','CPC'], ['sales','广告销售'], ['orders','订单'], ['acos','ACOS'], ['roas','ROAS']];
    // This changes the chart viewport only. The request's dates and attribution window stay pinned.
    const draw = (key, count, start) => {
      const span = Math.min(count, all.length);
      const first = Math.max(0, Math.min(start ?? all.length - span, all.length - span));
      const items = all.slice(first, first + span);
      state.chart = {key, count: span, first};
      const zoom = row(sub('图表范围'));
      if (all.length > 7) {
        const options = [[all.length, '全部'], ...[30, 14, 7].filter(n => n < all.length).map(n => [n, n + ' 日'])];
        zoom.append(selector('图表范围', options, String(span), value => {
          const selected = all.findIndex(x => x.day === chosen);
          const anchor = selected < 0 ? first + span : selected + 1;
          draw(key, Number(value), anchor - Number(value));
        }));
        if (span < all.length) {
          const prev = action('向前', () => draw(key, span, first - span));
          const next = action('向后', () => draw(key, span, first + span));
          prev.disabled = first === 0;
          next.disabled = first + span === all.length;
          zoom.append(prev, next, sub(items[0].day, ' 至 ', items.at(-1).day));
        }
      }
      const name = options.find(x => x[0] === key)[1];
      const svg = (tag, attrs, text) => {
        const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
        for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
        if (text != null) node.textContent = String(text);
        return node;
      };
      const graph = svg('svg', {viewBox: '0 0 680 218', role: 'img', 'aria-label': name + '逐日走势'});
      const countMetric = key === 'clicks' || key === 'orders';
      const unit = {clicks:'次', orders:'单', acos:'%', roas:''}[key] ?? 'USD';
      const format = countMetric ? num : key === 'acos' || key === 'roas' ? v => fmt.format(v) + unit : money;
      const values = items.map(item => {
        const m = measures(item);
        const v = key === 'acos' || key === 'roas' ? m?.display?.[key] : m?.[key];
        return item.status === 'ready' && present(v) ? Number(v) : null;
      });
      const peak = Math.max(1, ...values.filter(v => v !== null));
      const max = countMetric ? 4 * Math.ceil(peak / 4) : peak;
      const min = Math.min(0, ...values.filter(v => v !== null));
      for (let i = 0; i <= 4; i++) {
        const y = 18 + i * 42;
        graph.append(svg('line', {x1:78, x2:653, y1:y, y2:y, stroke:'#dce5f0', 'stroke-dasharray':'3 4'}),
          svg('text', {x:69, y:y+4, 'text-anchor':'end'},
            (countMetric ? whole : fmt).format(max - (max - min) * i / 4)));
      }
      let prev = null;
      items.forEach((item, idx) => {
        const x = items.length > 1 ? 78 + idx * 575 / (items.length - 1) : 362;
        const y = 18 + 168 * (max - values[idx]) / (max - min);
        const last = items.length - 1;
        const step = Math.max(1, Math.ceil(last / 7));
        if (idx === last || idx % step === 0 && last - idx >= step) {
          graph.append(svg('text', {x, y:207, 'text-anchor':'middle'}, md(item.day)));
        }
        if (values[idx] === null) { prev = null; return; }
        if (prev) graph.append(svg('line', {x1:prev.x, y1:prev.y, x2:x, y2:y, stroke:'#0d9488', 'stroke-width':2.5}));
        const dot = svg('circle', {cx:x, cy:y, r:chosen === item.day ? 6 : 4, stroke:'#0d9488',
          'stroke-width':2, fill:chosen === item.day ? '#0d9488' : 'white'});
        dot.append(svg('title', {}, item.day + ' · ' + format(values[idx])));
        dot.setAttribute('tabindex','0');
        dot.setAttribute('role','button');
        dot.setAttribute('aria-label',item.day + ' ' + name + ' ' + format(values[idx]) + '，查看当日表现');
        dot.onclick = () => choose(item.day);
        dot.onkeydown = event => { if (['Enter',' '].includes(event.key)) { event.preventDefault(); choose(item.day); } };
        graph.append(dot);
        prev = {x, y};
      });
      root.replaceChildren(row(strong('每日表现'), sub(name, unit?' · '+unit:''), space(),
        div('vp-tabs vp-blue', options.map(([k, label]) => tab(label, key === k, () => draw(k, span, first))))),
        all.length > 7 ? zoom : sub(''),
        values.some(v => v !== null) ? div('vp-graph', graph) : empty('暂无完整可绘制的日记录'),
        sub('点击日期查看投放明细。无记录或回执不全时曲线断开。'));
    };
    const chart = state.chart || {key: 'cost', count: all.length};
    const picked = all.findIndex(item => item.day === chosen);
    const outside = picked >= 0 && (picked < chart.first || picked >= chart.first + chart.count);
    draw(chart.key, chart.count, outside ? picked - Math.floor(chart.count / 2) : chart.first);
    return root;
  }

  function termReview(state, data, choose) {
    const history = data.history;
    if (!history?.items?.length) return '';
    const n = data.items.findIndex(x => x.day === state.day);
    const bar = row(strong('逐日变化'),el('span','vp-word-context',state.term.query),space(),
      history.first_observed && chip('区间首次观察 ' + md(history.first_observed) +
        (history.first_observed_status === 'partial' ? ' · 部分回执' : '')),
      sub(num(history.comparable_days), ' 个日期可与前一日比较'));
    const zone = mark('daily-review', div('vp-pad vp-daily-review',bar));
    if (n < 0) {
      const sample = history.items.filter(d => d.comparable).at(-1) || history.items.filter(d => d.observed).at(-1);
      if (!sample) return '';
      zone.append(row(sub('首次观察只限当前筛选和回执范围。'),space(),
        mark('review-last',link('查看 '+md(sample.day)+' 日变化 →', () => choose(sample.day)))));
      return zone;
    }
    const today = data.items[n], change = history.items[n];
    if (!change || change.day !== today.day || change.status !== today.status ||
        (change.comparable && (change.previous_day !== data.items[n-1]?.day || today.status !== 'ready' ||
          data.items[n-1]?.status !== 'ready'))) throw new Error('日期对照不一致，已停止展示');
    const prior = change.previous_day && n ? data.items[n-1] : null;
    const now = measures(today), then = prior && measures(prior);
    const withOps = () => {
      if(state.productScope&&(!zone.isConnected||frames.at(-1)!==state))return;
      return drawer({...state, mode:state.productScope?'execution':!trial()&&state.ad.ad_type==='SP'?'daypart':'timeline',
        shared:!trial(), wordDay:today.day, day:today.day, action:null, kind:null,
        page:1, scroll:0, evidence_id:undefined, showDetail:false},true);
    };
    const nav = row(strong(today.day+' · 美西'),chip(status(today.status),
      today.status === 'ready' ? 'vp-green':'vp-warn'),space());
    if (n) nav.append(mark('word-prev',link('← 前一天',()=>choose(data.items[n-1].day))));
    if (n < data.items.length-1) nav.append(mark('word-next',link('后一天 →',()=>choose(data.items[n+1].day))));
    nav.append(mark('word-operations',action('查看同日操作',withOps)));
    zone.append(nav);
    const why = reason => {
      if (reason === 'provider_default_unverified_days') return '归因窗待核';
      if (reason === 'first_day') return '区间首日';
      if (reason === 'current_intraday') return '当日尚未结束';
      if (reason === 'previous_intraday') return '前日仅有盘中数据';
      if (reason === 'date_gap') return '日期不连续';
      if (!reason || reason === 'no_comparable_metrics') return '依据不足';
      const prefix = reason.startsWith('previous_') ? '前日' : '当日';
      const rest = reason.replace(/^(current|previous)_/,'');
      if (rest.startsWith('missing_')) return prefix+'未返回';
      if (/^(zero|negative)_/.test(rest)) {
        const label = {sales:'广告销售额',cost:'花费',clicks:'点击数'}[rest.split('_')[1]];
        return label ? prefix + label + (rest.startsWith('zero_') ? '为零' : '为负') : prefix+'分母非正';
      }
      return prefix+status(rest);
    };
    if (!change.comparable) zone.append(sub(why(change.reason)+'。缺少完整依据，变化列留空。'));
    zone.append(mark('word-same-day', sameProduct(now,today.status==='partial'?'当日同品小计':'当日同品成交')));
    const moneyFields = ['cost','sales','cpc'];
    const format = (m,k) => k === 'acos_pp' || k === 'roas' ? rate(m,k==='acos_pp'?'acos':k) :
      moneyFields.includes(k) ? money(m?.[k]) : num(m?.[k]);
    const delta = key => {
      const v = change.deltas[key];
      if (!present(v)) return sub('— · ',why(change.unavailable[key] || change.reason));
      const suffix = key==='acos_pp'?' 个百分点':'';
      const prefix = moneyFields.includes(key)?'$':'';
      const amount = Math.abs(Number(v));
      const count = !suffix && !prefix && key!=='roas';
      if (!count && amount > 0 && amount < 0.005) return strong((Number(v)>0 ? '增加不足 ' : '减少不足 ') + prefix + '0.005' + suffix);
      const unit = count ? whole.format(amount) : fmt.format(amount);
      if (amount===0) return sub('持平');
      return strong((Number(v)>0 ? '+' : '−') + prefix + unit + suffix);
    };
    const columns = [['impressions','曝光'],['clicks','点击'],['cost','花费'],['cpc','实际 CPC'],
      ['orders','订单'],['units','销量'],['sales','广告销售'],['acos_pp','ACOS'],['roas','ROAS']];
    const dayHeader = d => d ? md(d.day)+(d.intraday?' 盘中':'')+(d.status==='partial'?' 小计':'') : '前一日';
    zone.append(table(['指标', dayHeader(prior), dayHeader(today), '当日 − 前日'],
      columns.map(([k,name])=>[name,format(then,k),format(now,k),delta(k)])),
      sub('按原始金额计算变化，最后保留两位。首次观察限本次查询范围。操作日志属于整组及所属活动，不能证明对该词的因果影响。'));
    return zone;
  }

  function termDays(slot, state, data, reload) {
    const m = measures(state.term, state.window);
    const choose = day => reload({day, showDetail: !!day, scroll: slot.closest('.vp-body').scrollTop});
    const peers = state.fromPeer||trial() ? null : termPeerPanel(state,data);
    slot.append(div('vp-pad', row(strong('区间汇总'), observedMark(state.term),
      sub(num(state.term.observed_days), ' 天有记录 · ', num(state.term.target_count), ' 个投放'), space(),
      peers?.button),
      metricBoxes([['点击', num(m?.clicks)], ['花费', money(m?.cost)], ['订单', num(m?.orders)],
        ['广告销售', money(m?.sales)], ['ACOS', rate(m, 'acos')]]),
      mark('word-same',sameProduct(m,state.term.metrics?'其中同品成交':'其中同品小计')),
      sub('同品成交包含在广告归因结果内，缺失值用 — 表示。'),peers?.panel,
      trend(data.items, state, choose)),
      dailyTable(data.items, choose),
      termReview(state, data, choose),
      div('vp-pad vp-targets', row(strong((state.day || '全部日期') + ' · 投放明细'), space(),
        link('返回趋势图', () => slot.querySelector('.vp-chart')?.scrollIntoView?.({block: 'start'})),
        state.day && link('查看全部日期', () => choose(null)))),
      table(['日期', '投放', '匹配方式', '点击 / CPC', '花费', '订单 / 件数', '销售额'], data.targets.map(item => {
        const t = measures(item);
        return [md(item.day), div('vp-term', item.target_text || item.target_id,
          sub(item.target_type, ' · ', item.target_id)), matchName(item.match_type),
          div('', num(t?.clicks), sub(money(t?.cpc))), money(t?.cost),
          div('', num(t?.orders)+' / '+num(t?.units), sub('同品 ',num(t?.same_orders),' / ',num(t?.same_units))),
          div('', money(t?.sales), sub('同品 ',money(t?.same_sales)))];
      }), '所选日期没有返回投放明细'));
    peers?.restore();
  }

  function open(context) {
    close();
    const asin=String(context.asin||'').trim().toUpperCase();
    if(trial()&&(!allowed(asin,context.level)||context.boundParent&&!allowed(context.boundParent,'parent')||
      context.parent_asin&&context.parent_asin!=='ALL'&&!allowed(context.parent_asin,'parent')))return matrix();
    const hours=context.tab==='hours' && !asin && context.view==='sync';
    if (!hours && !isAsin(asin)) return matrix();
    ctx={...context,asin};
    focusOrigin=document.activeElement;
    main=document.querySelector('#tab-adsdata')?.closest('main')||document.querySelector('main');
    if(!main) return;
    savedScroll=main.scrollTop;
    rootState={search:context.matrixSearch};
    host=el('section','vp');
    host.id='vp-directory';
    host.setAttribute('aria-label',hours?'SP 小时复盘':'商品详情 · '+asin);
    host.tabIndex=-1;
    main.append(host);
    main.classList.add('vp-active');
    document.documentElement.classList.add('vp-open');
    main.scrollTop=0;
    if (typeof window.toggleMobileSidebar==='function') window.toggleMobileSidebar(false);
    host.focus({preventScroll:true});
    if(hours){
      const slot=div('vp-card');
      host.append(div('vp-card vp-header',strong('SP 小时复盘'),sub(range()),space(),action('返回对账中心',close)),slot);
      return hourDirectory(slot);
    }
    resolveAsin(asin,context.core?'core':['terms','core'].includes(context.tab)?context.tab:'campaigns');
  }
  window.addEventListener('pilot-core-saved', event=>{
    if(host && event.detail?.asin) rootState.saved?.(event.detail.asin);
  });
  window.addEventListener('pilot-v6-context', event=>{
    if(!host||!event.detail)return;
    const keys=['store_id','release_id','stage','category','parent_asin','start_date','end_date','role','canOperate'];
    if(ctx.store_id!==event.detail.store_id) return close();
    if(keys.some(k=>ctx[k]!==event.detail[k]))open({...ctx,...event.detail,core:false,matrixPin:null,matrixItem:null,campaignJump:null});
  });
  window.PilotV6Products = Object.freeze({open, close, skuInfo, skuHistory, productCpc});
})();
