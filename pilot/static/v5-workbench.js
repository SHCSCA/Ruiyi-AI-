/* The V5 prototype owns the layout and controls. This adapter binds the pilot APIs. */
const PilotV5 = (() => {
  const $ = id => document.getElementById(id);
  const num = value => value == null || !Number.isFinite(Number(value)) ? null : Number(value);
  const esc = value => String(value ?? '—').replace(/[&<>"']/g, char => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[char]));
  const percent = value => fmtFixed(value, 1, '%');
  const quotient = (a, b) => a != null && b > 0 ? a / b : null;
  const api = '/api/v1';
  const termsPath = `${api}/ads/search-terms`;
  const categoryNames = {shower: '淋浴花洒类', faucet: '水龙头类', tub: '浴缸龙头类'};
  const categoryCodes = {'花洒': 'shower', '水龙头': 'faucet', '浴缸龙头': 'tub'};
  const stages = {NEW: '新品期', GROWTH: '成长期', MATURE: '成熟期', CLEARANCE: '清仓期'};
  const variantRoles = {DRIVER: '引流变体', HARVESTER: '收割变体', NEW_TEST: '新品测试', NORMAL: '常规变体'};
  const metricApi = key => key === 'adSales' ? 'ad_sales' : key;
  const ongoing = new Map();
  const {pilotStart, pilotToday} = document.documentElement.dataset;
  let store;
  let role;
  let matrix;
  let matrixWindow;
  let savedRules;
  let detail;
  let dailyRows = [];
  let dailySnapshot;
  let termItems = [];
  let termPage = 1;
  let termSignature;
  let campaignPage = 1;
  let campaignSignature;

  function url(path, params = {}) {
    const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value != null));
    return query.size ? `${path}?${query}` : path;
  }

  async function request(path, params, {signal, method = 'GET', body, headers = {}} = {}) {
    const response = await fetch(url(path, params), {
      signal, method, cache: 'no-store', headers: body ? {'Content-Type': 'application/json', ...headers} : headers,
      body: body ? JSON.stringify(body) : undefined
    });
    if (response.status === 401) {
      location.assign(`/login?next=${encodeURIComponent(location.pathname + location.search)}`);
      throw new Error('请重新登录');
    }
    const payload = await response.json();
    if (!response.ok) {
      const message = typeof payload.detail === 'string' ? payload.detail : payload.message;
      throw new Error(message || (response.status === 412 ? '数据版本已更新，请刷新后重试' : '接口请求暂未完成'));
    }
    return payload;
  }

  function readView(name, params, fetchView, display, onError) {
    const signature = JSON.stringify(params);
    const active = ongoing.get(name);
    if (active?.signature === signature && !active.controller.signal.aborted) return active.pending;
    active?.controller.abort();
    const controller = new AbortController();
    const attempt = {signature, controller};
    ongoing.set(name, attempt);
    attempt.pending = Promise.resolve().then(() => fetchView(controller.signal)).then(data => {
      if (ongoing.get(name) === attempt) display(data);
    }).catch(error => {
      if (!controller.signal.aborted && ongoing.get(name) === attempt) {
        onError?.(error);
        showToast(error.message || '读取数据失败');
      }
    }).finally(() => {
      if (ongoing.get(name) === attempt) ongoing.delete(name);
    });
    return attempt.pending;
  }

  function storeParams() {
    return {store_id: store.store_id};
  }

  function scopeParams() {
    return {...storeParams(), category: state.globalCategory, metric_mode: state.metricMode};
  }

  function selectedDates() {
    return {start_date: state.dateStart, end_date: state.dateEnd};
  }

  function hasCoverage() {
    return state.dateStart >= pilotStart && state.dateStart <= state.dateEnd && state.dateEnd <= pilotToday;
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

  function drawChart(cards, trend, coverage = {}) {
    const byMetric = new Map(cards.map(card => [card.metric, card]));
    const summary = Object.fromEntries(LX_METRICS.map(({key}) => {
      const card = byMetric.get(metricApi(key));
      return [key, num(card?.value ?? card?.observed_value)];
    }));
    const deltas = Object.fromEntries(LX_METRICS.map(({key}) => [key, signed(num(byMetric.get(metricApi(key))?.change_pct))]));
    renderLxMetricCards(summary, deltas, coverage);
    const labels = (trend.labels ?? []).map(label => /^\d{4}-\d{2}-\d{2}$/.test(label)
      ? `${Number(label.slice(5, 7))}/${Number(label.slice(8, 10))}` : label);
    const entries = LX_METRICS.map(({key}) => [key, trend.series?.[metricApi(key)] ?? {}]);
    if (typeof Chart === 'function') {
      renderTrendChart(summary, {labels, hasProvisionalTail: Boolean(trend.has_provisional_tail),
        provisionalStartIndex: trend.provisional_start_index,
        currentSeries: Object.fromEntries(entries.map(([key, series]) => [key, (series.current ?? labels.map(() => null)).map(num)])),
        prevSeries: Object.fromEntries(entries.map(([key, series]) => [key, (series.previous ?? labels.map(() => null)).map(num)]))});
    }
  }

  function coverageNotes(summary, cards) {
    const days = summary.window_days;
    const byMetric = new Map(cards.map(card => [card.metric, card]));
    const zeroBasis = {acos: '归因销售额为零', roas: '广告花费为零', tacos: '销售额为零'};
    const notes = {};
    for (const {key} of LX_METRICS) {
      const card = byMetric.get(metricApi(key));
      if (!summary.settlement_available && (key === 'reserve' || key === 'profit')) notes[key] = '本期暂缓';
      else if (!card) notes[key] = '等待数据';
      else if (card.observed_days < days) notes[key] = `已覆盖 ${card.observed_days}/${days} 天`;
      else if (card.value == null && zeroBasis[key]) notes[key] = zeroBasis[key];
    }
    return notes;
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
      ? `FBA 可售 ${fmtQuantity(e.fba_available)} 件 · 在途 ${fmtQuantity(e.fba_inbound)} 件 · DOS ${fmtQuantity(e.dos_days)} 天`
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
      ${hasAsin ? '<button data-diagnose class="px-2.5 py-1 rounded-lg bg-slate-900 text-white text-[11px] font-medium hover:bg-slate-800">✦ 双核诊断</button>' : ''}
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
      if (!hasAsin) return switchTab('adsdata', 'searchterms');
      state.search = item.child_asin;
      $('asinSearchInput').value = item.child_asin;
      state.expanded.add(item.parent_asin);
      switchTab('adsdata', 'matrix');
    });
    return row;
  }

  function renderActions(target, data, daily = false) {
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
    const groups = [...(data.categories ?? []), ...(data.unclassified ? [data.unclassified] : [])];
    const items = groups.filter(item => item.child_count &&
      (state.globalCategory === 'ALL' || item.category === state.globalCategory) &&
      ['sales', 'spend', 'tacos', 'settlement_gross_profit'].some(key => (item[key] ?? item.observed?.[key]) != null));
    const colors = {shower: 'bg-teal-600', faucet: 'bg-blue-600', tub: 'bg-indigo-500'};
    $('categoryContributionBody').innerHTML = items.map(item => {
      const sales = num(item.sales ?? item.observed?.sales);
      const spend = num(item.spend ?? item.observed?.spend);
      const tacos = num(item.tacos ?? item.observed?.tacos);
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

  function loadOverview() {
    if (!store || !hasCoverage()) return;
    const params = {...scopeParams(), ...selectedDates()};
    const metrics = (state.chartCompareMode === 'time' ? [state.primaryTimeMetric] : state.selectedMetrics).map(metricApi).join(',');
    return readView('overview', {...params, metrics, compare: state.chartCompareMode}, async signal => {
      const get = (path, query) => request(`${api}/overview/${path}`, query, {signal});
      const [summary, trend, category, actions] = await Promise.all([
        get('summary-cards', params), get('trend', {...params, compare_mode: state.chartCompareMode, metrics}),
        get('category-contribution', {...storeParams(), ...selectedDates()}), get('action-center', params)
      ]);
      return {summary, trend, category, actions};
    }, ({summary, trend, category, actions}) => {
      const financial = new Set(['reserve', 'profit']);
      const cards = summary.settlement_available ? summary.cards ?? [] : (summary.cards ?? []).filter(card => !financial.has(card.metric));
      if (!summary.settlement_available && trend.series) {
        trend.series = Object.fromEntries(Object.entries(trend.series).filter(([metric]) => !financial.has(metric)));
      }
      drawChart(cards, trend, coverageNotes(summary, cards));
      renderCategory(category);
      if (summary.last_sync_pst) text('headerLastSync', `同步：${summary.last_sync_pst.slice(11, 16)} 美西`);
      renderActions('actionCenterList', actions);
    }, () => {
      drawChart([], {});
      notice('actionCenterList', '经营数据暂未读到');
      notice('categoryContributionBody', '品类数据暂未读到');
    });
  }

  function matrixPeriod() {
    if (!hasCoverage() || (matrixWindow === state.dateStart + state.dateEnd && matrix?.status !== 'ready')) return '暂无数据';
    return `${state.dateStart} - ${state.dateEnd}`;
  }

  function advertised(row) {
    const ad = row.advertising ?? {};
    return {totalSales: num(ad.total_sales), spend: num(ad.spend), adSales: num(ad.ad_sales), orders: num(ad.ad_orders),
      units: num(ad.ad_units), clicks: num(ad.ad_clicks), ctr: null, cpc: num(ad.cpc), cvr: num(ad.cvr_pct),
      directAcos: num(ad.direct_acos_pct), parentAcos: num(ad.acos_pct), tacos: num(ad.tacos_pct),
      fbaAvail: num(row.fba_available), fbaInbound: num(row.fba_inbound), breakEvenAcos: null, retReserve: null,
      postAdProfit: matrix?.settlement_available ? num(row.settlement_gross_profit) : null, postAdMargin: null};
  }

  function parents(ignoreGlobalCategory) {
    if (!ignoreGlobalCategory && (!hasCoverage() || matrixWindow !== state.dateStart + state.dateEnd)) return [];
    return (matrix?.parents ?? []).map(parent => {
      const category = categoryCodes[parent.category] ?? parent.category;
      const stage = parent.children?.[0]?.lifecycle_stage;
      const children = (parent.children ?? []).map(child => ({...advertised(child), asin: child.child_asin,
        thumbnail: child.thumbnail_url,
        variant: child.inventory_detail?.listing_active === false ? '已停售' : '在售子体',
        role: variantRoles[child.variant_role] ?? '常规变体', color: '#94a3b8', dos: num(child.dos_days),
        dosLabel: child.dos_state === 'no_sales' ? '无销量' : '待覆盖'}));
      const targets = new Set(parent.children.map(child => num(child.effective_target_acos)).filter(value => value != null));
      return {...advertised(parent), id: parent.parent_asin, parentAsin: parent.parent_asin, category,
        thumbnail: parent.thumbnail_url, name: esc(categoryNames[category] ?? parent.category ?? parent.parent_asin),
        stage, stageLabel: stages[stage] ?? '—',
        targetAcos: targets.size === 1 ? Array.from(targets)[0] : null, children, minDos: num(parent.dos_days),
        alerts: [parent.dos_alert === 'critical' || parent.dos_alert === 'warning' ? 'LOW_STOCK' : null,
          parent.over_target_acos ? 'OVER_ACOS' : null, parent.below_profit_floor ? 'LOW_MARGIN' : null].filter(Boolean)};
    }).filter(parent => ignoreGlobalCategory || state.globalCategory === 'ALL' || parent.category === state.globalCategory);
  }

  function loadMatrix(force = false) {
    if (!hasCoverage()) return;
    const range = state.dateStart + state.dateEnd;
    const isMatrix = () => state.activeTab === 'adsdata' && state.adsSubTab === 'matrix';
    if (matrixWindow === range && !force) {
      if (isMatrix()) renderParentMatrix();
      return;
    }
    const params = {...storeParams(), ...selectedDates()};
    if (isMatrix()) emptyTable('parentMatrixBody', 15, '正在读取父子体数据');
    return readView('matrix', params, signal => request(`${api}/ads/parent-matrix`, params, {signal}), data => {
      matrix = data;
      matrixWindow = range;
      if (!state.expanded.size || state.expanded.has('P01')) state.expanded = new Set(matrix.parents?.[0] ? [matrix.parents[0].parent_asin] : []);
      const select = $('dailyParentFilter');
      select.replaceChildren(new Option('全部父体汇总', 'ALL'), ...parents(true).map(parent =>
        new Option(`${categoryNames[parent.category] ?? '父体'} (${parent.parentAsin})`, parent.parentAsin)));
      select.value = state.dailyParent;
      if (isMatrix()) {
        renderParentMatrix();
        if (matrix.status !== 'ready') emptyTable('parentMatrixBody', 15, '暂无数据');
      }
    }, () => {
      if (isMatrix()) emptyTable('parentMatrixBody', 15, '父子体数据暂不可用');
    });
  }

  function dailyParams() {
    return {...scopeParams(), parent_asin: state.dailyParent};
  }

  function dailyCard(card, title, baseline) {
    const format = value => ({sales: fmtMoney, spend: fmtMoney, cvr: percent, natural_order_share: percent,
      cpc: value => fmtFixed(value, 2, '', '$')})[card.metric]?.(num(value)) ?? fmtQuantity(value);
    return {title, val: format(card.value), sub: `${baseline} ${format(card.baseline)}`,
      badge: badgeDelta(num(card.change_pct), ['spend', 'cpc'].includes(card.metric))};
  }

  function loadDaily() {
    if (!store || !hasCoverage()) return;
    const scope = dailyParams();
    const granularity = state.dailyGranularity;
    const params = {...scope, ...selectedDates(), granularity, compare_base: state.dailyCompare,
      ...(granularity === 'day' ? {limit: state.days} : {})};
    return readView('daily', params, signal => Promise.all([
      request(`${api}/daily/period-logs`, params, {signal}),
      request(`${api}/daily/anomalies`, {...scope, report_date: params.end_date}, {signal})
    ]), ([ledger, alerts]) => {
      dailySnapshot = ledger.selected_period;
      const isDay = granularity === 'day';
      const baseline = params.compare_base === 'avg7' ? (isDay ? '较前7日均' : '较前7日均折算') :
        isDay ? '较前日' : `较前 ${dailySnapshot?.baseline_days ?? '—'} 天`;
      const dateLabel = dailySnapshot && (dailySnapshot.start_date === dailySnapshot.end_date
        ? dailySnapshot.end_date : `${dailySnapshot.start_date} 至 ${dailySnapshot.end_date}`);
      document.querySelector('#dailyCompareSwitch [data-base="t2"]').textContent = isDay ? '对比前日' : '对比前一等长区间';
      const titles = {sales: '总销售额', orders: '总订单', units: '总销量', spend: '广告花费',
        natural_order_share: '自然订单占比', cpc: '平均点击成本 (CPC)', cvr: '广告转化率 (CVR)'};
      renderDailyCards((dailySnapshot?.metrics ?? []).map(card => dailyCard(card, titles[card.metric] ?? card.metric, baseline)));
      text('dailyDateBadge', dateLabel ? `统计区间 ${dateLabel} 美西` : '暂无数据');
      text('dailyAnomalyTitle', `${params.end_date} 重点异动巡检`);
      text('dailyAnomalyCount', `检测到 ${alerts.items?.length ?? 0} 条异动`);
      renderActions('dailyAnomaliesList', alerts, true);
      text('dailyTableTitle', {day: '按日经营明细流水', week: '按周经营汇总趋势', month: '按月经营汇总趋势'}[granularity]);
      text('dailyPeriodColHead', {day: '日期 (美西)', week: '统计周期 (周)', month: '统计月份'}[granularity]);
      dailyRows = (ledger.items ?? []).map((row, index) => ({
        label: esc(row.start_date === row.end_date ? row.start_date : `${row.start_date} - ${row.end_date}`),
        subLabel: row.provisional ? '归因暂定' : '', isLatest: index === 0 && row.observed_days > 0,
        sales: num(row.sales), totalOrders: num(params.metric_mode === 'units' ? row.units : row.orders),
        orgShare: num(row.natural_order_share), spend: num(row.spend), clicks: num(row.ad_clicks), cpc: num(row.cpc),
        adOrders: num(row.ad_orders), cvr: num(row.cvr), acos: num(row.acos), roas: num(row.roas), tacos: num(row.tacos),
        profit: ledger.profit_basis?.display_enabled ? num(row.settlement_profit) : null
      }));
      renderDailyRows(dailyRows);
      if (!dailyRows.length) emptyTable('dailyLogBody', 13, '该区间暂无已发布的日报记录');
    }, () => {
      dailySnapshot = null;
      dailyRows = [];
      renderDailyCards([]);
      emptyTable('dailyLogBody', 13, '日报暂不可用');
      notice('dailyAnomaliesList', '异动数据暂不可用');
    });
  }

  async function copyBrief() {
    if (!hasCoverage()) return showToast('所选日期暂无数据');
    try {
      const data = await request(`${api}/daily/morning-brief`, {...dailyParams(), report_date: state.dateEnd});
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
    return {...storeParams(), ...selectedDates(), category: state.globalCategory, match_type: state.stMatch,
      rule_cat: state.stCat, search: state.stSearch.trim()};
  }

  function termRow(item) {
    const cat = item.rule_category in termLabels ? item.rule_category : 'NORMAL';
    const [label, cls] = termLabels[cat];
    const rate = quotient(num(item.ad_orders), num(item.clicks));
    return {
      id: item.term_id, term: esc(item.keyword), parent: esc(item.target_asin || item.campaign_id), match: esc(item.match_type),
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

  function loadTerms(page) {
    if (!store || !hasCoverage()) return;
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
    if (role === 'viewer') return showToast('标记搜索词需要运营权限');
    const term_ids = selectedTerms();
    if (!term_ids.length) return showToast('请先勾选至少一条搜索词');
    try {
      const data = await request(`${termsPath}/mark-status`, {}, {method: 'POST', body: {...storeParams(), term_ids, ops_status}});
      await loadTerms();
      showToast(`已更新 ${data.updated} 条搜索词标记`);
    } catch (error) { showToast(error.message); }
  }

  function exportTerms() {
    if (!hasCoverage()) return showToast('所选日期暂无数据');
    const params = termParams();
    if (params.start_date > params.end_date) return showToast('请选择已结束的美西业务日');
    location.assign(url(`${termsPath}/export`, {...params, view: 'marked'}));
  }

  function campaignRow(item) {
    const settings = item.settings ?? {};
    const status = ({ENABLED: '投放中', PAUSED: '已暂停', ARCHIVED: '已归档'})[String(settings.state).toUpperCase()] ?? settings.state ?? '待同步';
    return {
      name: esc(settings.name ?? item.campaign_id), type: esc(item.ad_type), status: esc(status),
      spend30: num(item.spend), sales30: num(item.ad_sales), spendYesterday: num(item.yesterday_spend),
      budget: num(item.yesterday_budget ?? settings.daily_budget), utilization: num(item.yesterday_budget_utilization_pct),
      acos: num(item.acos_pct), roas: num(item.roas)
    };
  }

  function loadCampaigns(page) {
    if (!store || !hasCoverage()) return;
    const range = selectedDates();
    const published = store.workbench_window ?? store;
    if (range.start_date < published.start_date) range.start_date = published.start_date;
    if (range.end_date > published.end_date) range.end_date = published.end_date;
    const params = {...storeParams(), ...range, ad_type: state.campType, metric_mode: state.metricMode,
      reference_date: range.end_date};
    const signature = JSON.stringify(params);
    campaignPage = page ?? (campaignSignature === signature ? campaignPage : 1);
    campaignSignature = signature;
    if (range.start_date > range.end_date || state.globalCategory !== 'ALL') {
      emptyTable('campaignTableBody', 9, state.globalCategory === 'ALL' ? '暂无数据' : '暂无按该品类归属的活动数据');
      pageBar('campaignTableBody', {}, loadCampaigns);
      return;
    }
    text('adsWindowBadge', `${range.start_date} - ${range.end_date}`);
    const query = {...params, page: campaignPage};
    return readView('campaigns', query, signal => request(`${api}/ads/campaigns`, query, {signal}), data => {
      renderCampaigns((data.items ?? []).map(campaignRow));
      if (!data.items?.length) emptyTable('campaignTableBody', 9, '该区间暂无已发布的活动数据');
      pageBar('campaignTableBody', data, loadCampaigns);
    }, () => emptyTable('campaignTableBody', 9, '广告活动暂不可用'));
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
    const rows = parents(false).filter(parent => state.stage === 'ALL' || parent.stage === state.stage)
      .filter(parent => state.alertFilter === 'ALL' || parent.alerts.includes(state.alertFilter))
      .flatMap(parent => parent.children.filter(child => [parent.parentAsin, child.asin, parent.name].some(value =>
        value.toLowerCase().includes(state.search.trim().toLowerCase()))).map(child =>
        [parent.parentAsin, child.asin, child.variant, matrix?.inventory_date, child.fbaAvail, child.fbaInbound,
          child.dos, child.spend, child.adSales, child.orders, child.units, child.directAcos, parent.parentAcos]));
    csv('FBA库存与广告父子体.csv', ['父ASIN', '子ASIN', '在售状态', '库存快照', 'FBA可售', 'FBA在途', 'DOS', '广告花费',
      '归因广告销售额', '广告订单', '广告销量', '子体直接ACOS%', '父体ACOS%'], rows);
  }

  function exportDaily() {
    if (!hasCoverage()) return showToast('所选日期暂无数据');
    if (state.dailyGranularity === 'day' && dailySnapshot?.export_revision && dailyRows.some(row => row.label === dailySnapshot.end_date)) {
      return location.assign(url(`${api}/daily/export`, {...dailyParams(), report_date: dailySnapshot.end_date,
        revision: dailySnapshot.export_revision}));
    }
    csv('经营汇总.csv', ['美西区间', '销售额', state.metricMode === 'units' ? '总销量' : '总订单', '自然订单占比%', '广告花费',
      '广告点击', 'CPC', '广告订单', 'CVR%', 'ACOS%', 'ROAS', 'TACOS%'], dailyRows.map(row =>
      [row.label, row.sales, row.totalOrders, row.orgShare, row.spend, row.clicks, row.cpc, row.adOrders, row.cvr, row.acos, row.roas, row.tacos]));
  }

  function showRanks(data) {
    const ranks = data.xiyou_top5_ranks ?? {};
    const displayRank = observation => observation?.rank == null ? '—' : fmtQuantity(observation.rank);
    renderDrawerKeywordRanks({topKeywords: (ranks.items ?? []).map(item => ({
      kw: esc(item.keyword), aba: num(item.aba?.aba_rank), searchVol: null, orgRank: displayRank(item.organic),
      spRank: displayRank(item.advertising), delta: num(item.organic?.rank_delta_7d)
    }))}, ranks.status === 'ready' ? '西柚 MCP · 已有关键词排名快照' : '等待已确认核心词和可用的西柚快照');
    if (!ranks.items?.length) emptyTable('drawerKeywordRankBody', 4, '暂无已配置核心词');
    $('btnRefreshRank').disabled = role === 'viewer' || !ranks.refresh_available;
  }

  function paintDetail(data) {
    const item = data.profile;
    const ads = data.advertising ?? {};
    const waterfall = data.profit_waterfall ?? {};
    text('drawerAsinTitle', item.child_asin);
    text('drawerAsinSub', `Parent: ${item.parent_asin} ｜ ${data.sales_start_date} - ${data.sales_end_date}`);
    const moneyRows = [['总销售额 (Total Sales)', ads.total_sales], ['广告总花费 (Ad Spend)', ads.spend],
      ['广告归因销售额', ads.ad_sales], ['采购与头程成本 (COGS)', data.settlement_available ? waterfall.purchase_cost : null],
      ['亚马逊佣金与 FBA 履约费', data.settlement_available ? waterfall.fba_delivery_fee : null],
      ['领星结算毛利润', data.settlement_available ? item.settlement_gross_profit : null]];
    $('waterfallList').innerHTML = moneyRows.map(([label, amount]) => `<div class="flex justify-between items-center text-slate-700"><span>${label}</span><span class="font-semibold">${fmtMoney(num(amount))}</span></div>`).join('');
    $('editTargetAcos').value = item.target_acos ?? '';
    $('editTargetAcos').placeholder = item.effective_target_acos ?? '';
    $('editReturnRate').value = item.return_reserve_rate ?? '';
    $('editRole').value = variantRoles[item.variant_role] ?? '常规变体';
    text('drawerInvInfo', `可售 ${fmtQuantity(item.fba_available)} ｜ 在途 ${fmtQuantity(item.fba_inbound)} ｜ DOS ${fmtQuantity(item.dos_days)} 天`);
    showRanks(data);
  }

  async function openDetail(parentId, childAsin) {
    if (!hasCoverage()) return showToast('所选日期暂无数据');
    const target = {parentId, childAsin, dates: selectedDates()};
    state.editingTarget = target;
    detail = null;
    text('drawerAsinTitle', childAsin);
    text('drawerAsinSub', '正在读取单品档案');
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
      detail = data;
      paintDetail(data);
    } catch (error) {
      if (state.editingTarget === target) text('drawerAsinSub', error.message);
    }
  }

  async function refreshRanks() {
    const target = state.editingTarget;
    if (!target || !detail || role === 'viewer') return;
    const button = $('btnRefreshRank');
    button.disabled = true;
    try {
      const data = await request(`${api}/asins/${target.childAsin}/refresh-ranks`, {...storeParams(), ...target.dates}, {method: 'POST'});
      if (state.editingTarget === target) {
        detail = {...detail, xiyou_top5_ranks: data.xiyou_top5_ranks};
        showRanks(detail);
        showToast(`已更新 ${data.refreshed_keywords ?? 0} 个词的排名 · 直调 ${data.live_calls ?? 0} 次`);
      }
    } catch (error) {
      if (state.editingTarget === target) button.disabled = !detail.xiyou_top5_ranks?.refresh_available;
      showToast(error.message);
    }
  }

  async function saveProfile() {
    const target = state.editingTarget;
    if (!target || !detail) return;
    if (role === 'viewer') return showToast('保存单品档案需要运营权限');
    const variant_role = Object.keys(variantRoles).find(key => variantRoles[key] === $('editRole').value);
    const body = {variant_role, target_acos: $('editTargetAcos').value || null, return_reserve_rate: $('editReturnRate').value || null};
    try {
      await request(`${api}/asins/${target.childAsin}/profile`, {...storeParams(), ...target.dates}, {method: 'PATCH', body});
      if (state.editingTarget === target) closeAsinDrawer();
      await loadMatrix(true);
      showToast('已保存单品档案');
    } catch (error) { showToast(error.message); }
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

  function paintRules(data) {
    savedRules = data;
    for (const [id, group, key, name] of ruleFields) {
      const value = data.rules?.[group]?.[key];
      $(id).value = value ?? '';
      $(id).disabled = role !== 'admin' || !data.editable || (!data.settlement_available &&
        (group === 'category_return_rates' || key === 'min_margin'));
      if (value != null) rules[name] = Number(value);
    }
  }

  async function loadRules() {
    const data = await request(`${api}/rules`, storeParams());
    paintRules(data);
  }

  async function saveRules() {
    if (role !== 'admin' || !savedRules?.editable) return showToast('保存规则需要管理员权限');
    const body = structuredClone(savedRules.rules);
    for (const [id, group, key] of ruleFields) {
      if (!$(id).disabled) body[group][key] = num($(id).value || null);
    }
    try {
      const data = await request(`${api}/rules`, storeParams(), {
        method: 'PUT', headers: {'If-Match': `"${savedRules.revision}"`}, body
      });
      paintRules(data);
      showToast('已保存运营规则');
    } catch (error) { showToast(error.message); }
  }

  let columnPreference;
  let columnWrite = Promise.resolve();
  const columnPath = `${api}/user/preferences/columns`;
  const editableColumns = new Set(MATRIX_COLS.filter(column => column.key !== 'beAcos').map(column => column.key));

  async function readColumns() {
    const {data} = await request(columnPath, storeParams());
    columnPreference = data;
    if (data.revision) {
      state.visibleCols = new Set(data.columns.filter(key => editableColumns.has(key)));
      renderCustomColChecklist();
      applyColVisibility();
    }
  }

  function saveColumns(columns) {
    const choice = [...columns].filter(key => editableColumns.has(key));
    columnWrite = columnWrite.then(async () => {
      if (!columnPreference) await readColumns();
      const otherFields = columnPreference.columns.filter(key => !editableColumns.has(key));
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

  function pacificTime(value) {
    if (!value) return '—';
    const date = new Date(value);
    if (!Number.isFinite(date.valueOf())) return '—';
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone: 'America/Los_Angeles', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
    }).format(date);
  }

  function paintSync(data) {
    const warehouse = data.warehouse ?? {};
    const xiyou = data.xiyou ?? {};
    const completed = data.lingxing?.tasks?.find(task => task.status === 'complete');
    text('sidebarLingxingStatus', data.lingxing?.connection?.status === 'ok' || completed ? '领星 OpenAPI 已接入' : '领星取数状态待核验');
    text('sidebarXiyouStatus', xiyou.status === 'ready' ? '西柚 MCP 已挂载' : '西柚缓存待就绪');
    text('headerLastSync', `同步：${pacificTime(completed?.finished_at)} 美西`);
    text('sidebarLastSync', `最近校准：${pacificTime(completed?.finished_at)} 美西`);
    text('syncScheduleText', '白名单本机按美西计划时间采集，测试服接收近 14 天归因回刷与每日快照。');
    text('syncSnapshotText', `已发布 ${fmtQuantity(warehouse.snapshot_days)} 天快照，最近业务日 ${warehouse.last_snapshot_date ?? '—'}。`);
    text('syncStoreText', `当前激活：${store.store_id} · 美国站单店试点`);
    text('syncXyTotal', fmtQuantity(xiyou.total_queries));
    text('syncXyLive', fmtQuantity(xiyou.live_calls));
    text('syncXyCache', fmtQuantity(xiyou.cache_hits));
    text('syncXyHitRate', percent(num(xiyou.cache_hit_rate_percent)));
    text('syncXyQuota', `${fmtQuantity(xiyou.remaining_daily_quota)} / ${fmtQuantity(xiyou.daily_quota)}`);
    const audit = data.audit?.latest;
    const accuracies = (audit?.checks ?? []).map(check => num(check.accuracy_pct));
    const complete = accuracies.length && accuracies.every(value => value != null);
    text('navAuditBadge', complete ? `${Number(Math.min(...accuracies).toFixed(1))}%` : '—');
    if (complete) $('navAuditBadge').title = `30 天对账最低准确率 · ${audit.end_date} 美西`;
    const tasks = data.lingxing?.tasks ?? [];
    const kindNames = {daily_backfill: '领星每日回刷', closed_day_probe: '已结束业务日采集', first_week: '首周真实报表核验'};
    const labels = {complete: '成功', partial: '部分完成', failed: '失败', running: '执行中', pending_configuration: '待配置'};
    $('syncLogBody').innerHTML = tasks.map(task => `<tr>
      <td class="py-3 px-4 font-semibold text-slate-800">${esc(kindNames[task.kind] ?? task.kind)}</td>
      <td class="py-3 px-3">领星报表与快照</td><td class="py-3 px-3">${esc(task.start_date)} - ${esc(task.end_date)}</td>
      <td class="py-3 px-3">${pacificTime(task.finished_at)}</td><td class="py-3 px-3">${fmtQuantity(task.completed_days)} 天</td>
      <td class="py-3 px-3">${esc(task.failure_stage ?? '—')}</td><td class="py-3 px-3 text-center"><span class="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 font-semibold">${esc(labels[task.status] ?? task.status)}</span></td></tr>`).join('');
    if (!tasks.length) emptyTable('syncLogBody', 7, '暂无同步任务回执');
  }

  function loadSync() {
    return readView('sync', {}, signal => request(`${api}/sync/status`, {}, {signal}), paintSync,
      () => emptyTable('syncLogBody', 7, '同步状态暂不可用'));
  }

  function offsetDate(day, days) {
    const date = new Date(`${day}T00:00:00Z`);
    date.setUTCDate(date.getUTCDate() + days);
    return date.toISOString().slice(0, 10);
  }

  async function backfill() {
    if (role !== 'admin') return showToast('触发回刷需要管理员权限');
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

  async function ask(question, chosen = {}) {
    const query = question.trim();
    if (!query || !store) return;
    chatBubble(query, 'bg-slate-800 text-white rounded-xl p-3 ml-8');
    const answer = chatBubble('正在读取已发布数据…', 'bg-white border border-slate-200 rounded-xl p-3 text-slate-700 leading-relaxed whitespace-pre-wrap');
    const scopedAsins = query.toUpperCase().match(/\b[A-Z0-9]{10}\b/g) ?? [];
    const families = matrix?.parents ?? [];
    const parent = families.find(family => scopedAsins.includes(family.parent_asin));
    const child = families.flatMap(family => family.children).find(item => scopedAsins.includes(item.child_asin));
    const range = selectedDates();
    if (!hasCoverage()) {
      answer.textContent = '所选日期暂无数据';
      return;
    }
    const context = {date_start: range.start_date, date_end: range.end_date,
      parent_asin: parent?.parent_asin, child_asin: child?.child_asin, ...chosen};
    try {
      const result = await request(`${api}/ai/mcp-chat`, {}, {method: 'POST', body: {...storeParams(), query, context}});
      const data = result.data;
      const traces = (data.traces ?? []).map(item => `${item.source === 'lingxing' ? '领星' : '西柚'} · ${item.tool} · ${item.status}`);
      answer.textContent = [data.answer_markdown, traces.length ? `取数依据\n${traces.join('\n')}` : ''].filter(Boolean).join('\n\n');
    } catch (error) { answer.textContent = error.message; }
  }

  function loadActive() {
    if (!store) return;
    const reportTabs = ['overview', 'daily', 'adsdata'];
    const outOfRange = !hasCoverage();
    const showEmpty = outOfRange && reportTabs.includes(state.activeTab);
    $('pilotEmptyRange').classList.toggle('hidden', !showEmpty);
    document.documentElement.toggleAttribute('data-pilot-empty-range', showEmpty);
    if (outOfRange) {
      for (const name of ['overview', 'daily', 'matrix', 'terms', 'campaigns']) ongoing.get(name)?.controller.abort();
      if (state.editingTarget) closeAsinDrawer();
      if (showEmpty) return;
    }
    if (state.activeTab === 'overview') return loadOverview();
    if (state.activeTab === 'daily') return loadDaily();
    if (state.activeTab === 'rules') return loadRules().catch(error => showToast(error.message));
    if (state.activeTab === 'sync') return loadSync();
    text('adsWindowBadge', `${state.dateStart} - ${state.dateEnd}`);
    if (state.adsSubTab === 'searchterms') return loadTerms();
    if (state.adsSubTab === 'campaigns') return loadCampaigns();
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
    text('syncStoreText', '等待读取试点店铺');
    text('actionCenterDescription', '按已发布的 FBA 库存、广告与搜索词数据巡检');
    text('categoryContributionDescription', '按父体品类汇总销售额、广告花费与 TACOS');
    text('campaignBudgetHeading', '区间末日预算消耗');
    text('pilotDataWindow', `演示数据 ${pilotStart} 至 ${pilotToday} 美西`);
    $('pilotDataWindow').classList.remove('hidden');
    for (const [value, name] of Object.entries(categoryNames)) {
      const option = Array.from($('globalCategoryFilter').options).find(item => item.value === value);
      option.textContent = name;
    }
    $('dailyParentFilter').replaceChildren(new Option('全部父体汇总', 'ALL'));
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
    $('storeSelector').options[0].textContent = '读取试点店铺…';
    $('editRole').add(new Option('常规变体', '常规变体'));
    $('mcpChatBody').firstElementChild.textContent = '可查询已发布的领星库存、广告与搜索词，以及西柚的 ABA 和关键词排名。';
  }

  function selectInitialView() {
    const query = new URLSearchParams(location.search);
    const views = {overview: ['overview'], daily: ['daily'], 'asin-matrix': ['adsdata', 'matrix'], searchterms: ['adsdata', 'searchterms'],
      'search-terms': ['adsdata', 'searchterms'], campaigns: ['adsdata', 'campaigns'], rules: ['rules'], sync: ['sync'], ask: ['overview']};
    const view = query.get('view');
    const active = Object.hasOwn(views, view) ? views[view] : views.overview;
    const category = query.get('category');
    if (Object.hasOwn(categoryNames, category)) {
      state.globalCategory = category;
      $('globalCategoryFilter').value = category;
    }
    state.search = query.get('search') ?? '';
    $('asinSearchInput').value = state.search;
    if (query.get('pending_only') === 'true') state.stCat = 'WASTE';
    const start = query.get('start_date');
    const end = query.get('end_date');
    if (/^\d{4}-\d{2}-\d{2}$/.test(start ?? '') && /^\d{4}-\d{2}-\d{2}$/.test(end ?? '') && start <= end) {
      state.datePreset = 'custom';
      state.dateStart = start;
      state.dateEnd = end;
      state.days = Math.round((new Date(end) - new Date(start)) / 86400000) + 1;
      document.querySelectorAll('#lxDatePresets button').forEach(button => button.classList.toggle('active', button.dataset.preset === 'custom'));
      updateDateDisplayUI();
    }
    switchTab(...active);
    if (query.get('view') === 'ask' || query.get('panel') === '1') toggleMcp(true);
    const childAsin = query.get('detail');
    if (/^[A-Z0-9]{10}$/.test(childAsin ?? '')) openDetail(null, childAsin);
  }

  function setupDates() {
    const monthStart = `${pilotToday.slice(0, 7)}-01`;
    const previousMonthEnd = offsetDate(monthStart, -1);
    const windows = {
      demo: [pilotStart, pilotToday],
      today: [pilotToday, pilotToday],
      yesterday: [offsetDate(pilotToday, -1), offsetDate(pilotToday, -1)],
      '7d': [offsetDate(pilotToday, -6), pilotToday],
      '30d': [offsetDate(pilotToday, -29), pilotToday],
      this_month: [monthStart, pilotToday],
      last_month: [`${previousMonthEnd.slice(0, 7)}-01`, previousMonthEnd],
      this_year: [`${pilotToday.slice(0, 4)}-01-01`, pilotToday]
    };
    for (const [key, [start, end]] of Object.entries(windows)) {
      DATE_PRESETS[key] = {...DATE_PRESETS[key], start, end, days: Math.round((new Date(end) - new Date(start)) / 86400000) + 1,
        scale: 1, realtime: false};
    }
    applyDatePreset('demo', false);
    document.querySelector('#lxDatePresets [data-preset="custom"]').classList.add('active');
  }

  async function start() {
    prepareShell();
    setupDates();
    try {
      const [scope, identity] = await Promise.all([request(`${api}/stores`), request(`${api}/auth/me`)]);
      store = scope.data.stores[0];
      if (!store) throw new Error('暂无已发布的试点店铺');
      role = identity.data.user?.role;
      const activeOption = $('storeSelector').options[0];
      activeOption.value = store.store_id;
      activeOption.textContent = `🇺🇸 ${store.store_id} · 美国站`;
      $('btnManualSync').disabled = role !== 'admin';
      for (const input of ['editTargetAcos', 'editReturnRate', 'editRole']) $(input).disabled = role === 'viewer';
      const ruleSave = document.querySelector('[onclick="saveRules()"]');
      if (ruleSave) ruleSave.disabled = role !== 'admin';
      const profileSave = document.querySelector('[onclick="saveAsinOverride()"]');
      if (profileSave) {
        profileSave.disabled = role === 'viewer';
        profileSave.textContent = '保存单品参数';
      }
      selectInitialView();
      await Promise.allSettled([loadMatrix(), loadRules(), loadSync(), readColumns(), loadActive()]);
      const first = matrix?.parents?.[0];
      const child = first?.children?.find(item => item.inventory_detail?.listing_active !== false);
      const examples = ['查询所选区间的店铺销售额、广告花费和 ACOS',
        first ? `核对父体 ${first.parent_asin} 的广告归因` : '查询店铺汇总',
        child ? `核对 ${child.child_asin} 的 FBA DOS 与自然订单` : '查询店铺广告归因销售额',
        child ? `查询 ${child.child_asin} 已绑定核心词的排名` : '查询店铺销售额'];
      document.querySelectorAll('.mcp-quick').forEach((button, index) => {
        button.dataset.q = examples[index];
        button.textContent = `${index + 1}. ${examples[index]}`;
      });
    } catch (error) { notice('actionCenterList', error.message); }
    finally { document.documentElement.setAttribute('data-pilot-ready', ''); }
  }

  return {start, hasCoverage, addThumbnail, loadActive, loadOverview, loadDaily, copyBrief, parents, matrixPeriod, saveColumns,
    loadTerms, enrichTerms, markTerms, exportTerms, loadCampaigns, exportMatrix, exportDaily,
    openDetail, refreshRanks, saveProfile, saveRules, backfill, ask};
})();

PilotV5.start();
