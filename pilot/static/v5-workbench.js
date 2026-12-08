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
  const categoryNames = {shower: '淋浴花洒类', faucet: '面盆水龙头类', tub: '浴缸龙头类', unclassified: '待分类'};
  const canOperate = () => role === 'admin' || role === 'operator';
  const categoryCodes = {'花洒': 'shower', '水龙头': 'faucet', '浴缸龙头': 'tub'};
  const stages = {NEW: '新品期', GROWTH: '成长期', MATURE: '成熟期', CLEARANCE: '清仓期'};
  const variantRoles = {DRIVER: '引流变体', HARVESTER: '收割变体', NEW_TEST: '新品测试', NORMAL: '常规变体'};
  const metricApi = key => ({adSales:'ad_sales',volume:'orders'})[key] ?? key;
  const ongoing = new Map();
  const {pilotStart, pilotToday, pilotClosed} = document.documentElement.dataset;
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
      const reasons = {listing_inactive:'停售子体不支持刷新排名',keywords_pending:'请先绑定核心词',range_unavailable:'所选日期暂无闭合数据',profile_storage_pending:'档案存储尚未配置'};
      throw new Error(message || reasons[payload.status] || (response.status === 412 ? '数据版本已更新，请刷新后重试' : '接口请求暂未完成'));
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
    return {...storeParams(), category: state.globalCategory, metric_mode: 'orders'};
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

  function drawChart(cards, trend, coverage = {}) {
    const byMetric = new Map(cards.map(card => [card.metric, card]));
    const summary = Object.fromEntries(LX_METRICS.map(({key}) => {
      const card = byMetric.get(metricApi(key));
      const fullParent = trend.sales_scope === 'lingxing_parents' && ['sales','units','volume'].includes(key);
      return [key, num(fullParent ? card?.value : card?.value ?? card?.observed_value)];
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
      if (!hasAsin) {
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

  function paintSalesBasis(id, data) {
    const host = $(id);
    host.replaceChildren();
    if (data.sales_scope !== 'lingxing_parents') return;
    const detail = document.createElement('details');
    const summary = document.createElement('summary');
    summary.className = 'cursor-pointer text-slate-600';
    summary.textContent = `销售、订单和件数按领星完整父体汇总 · 广告、库存、搜索词、TACOS 及自然单占比按所选 ${data.child_count} 个试点子体计算`;
    detail.append(summary);
    const totals = data.parent_comparison ?? [];
    for (const row of totals) {
      const a = row.listing, b = row.pilot;
      const line = document.createElement('div');
      line.className = 'pt-1.5 pl-3 tabular-nums';
      line.textContent = `${row.parent_asin}　领星 ${formatSales(a.total_sales)} · ${fmtQuantity(a.total_orders)} 单 / ${fmtQuantity(a.total_units)} 件　｜　试点 ${formatSales(b.total_sales)} · ${fmtQuantity(b.total_orders)} 单 / ${fmtQuantity(b.total_units)} 件`;
      detail.append(line);
      if (a.total_sales != null && b.total_sales != null && a.total_orders != null && b.total_orders != null && a.total_units != null && b.total_units != null) {
        const sales = Number(a.total_sales) - Number(b.total_sales);
        const orders = a.total_orders - b.total_orders, units = a.total_units - b.total_units;
        if (Math.abs(sales) > 0.0001 || orders || units) {
          const sign = v => v > 0 ? '+' : '';
          summary.textContent += ` · ${row.parent_asin} 差额 ${sign(sales)}${formatSales(sales)}、${sign(orders)}${orders} 单、${sign(units)}${units} 件`;
          if (row.listing_only.length) line.textContent += `　父体内试点外子体 ${row.listing_only.join('、')}`;
          if (row.pilot_only.length) line.textContent += `　试点内已换父体 ${row.pilot_only.join('、')}`;
        }
      }
    }
    if (data.listing_as_of) detail.title = `领星 Listing 采集于 ${data.listing_as_of}，销售按所选美西业务日统计`;
    else summary.textContent += ' · 完整 Listing 暂无可核验证据';
    host.append(detail);
  }

  let overviewSnapshot;
  let overviewKey, overviewAt = 0;
  const overviewPanels = new Set();
  function loadOverview(refresh = false) {
    if (!store || !hasCoverage()) return;
    prepareChart();
    const params = {...scopeParams(), ...selectedDates(), paired: true};
    const key = JSON.stringify(params);
    const paint = summary => {
      drawChart(summary.cards ?? [], summary, coverageNotes(summary, summary.cards ?? []));
      paintSalesBasis('overviewSalesBasis', summary);
      if(summary.today_observation || summary.realtime_pending){
        const live=summary.today_observation, note=document.createElement('p');
        note.className='py-1 text-xs text-amber-800';
        note.textContent=live?`美西 ${live.report_date} 当日暂估 · 截至 ${V5Shell.time(live.collected_at)} 美西 · 销售额 ${formatSales(live.sales.total_sales)} · ${fmtQuantity(live.sales.total_orders)} 单 / ${fmtQuantity(live.sales.total_units)} 件${summary.window_days>1?' · 区间汇总仅含已结束日':''}`:'今日尚无领星销售快照';
        $('overviewSalesBasis').append(note);
      }
    };
    if (overviewKey === key && overviewSnapshot && !refresh) return paint(overviewSnapshot);
    overviewPanels.clear();
    if (overviewKey !== key) {
      overviewSnapshot = null;
      $('lxMetricCardsGrid').replaceChildren();
      $('overviewSalesBasis').replaceChildren();
      if (trendChartInstance) { trendChartInstance.destroy(); trendChartInstance = null; }
      $('chartActiveLegend').replaceChildren();
    }
    overviewKey = key;
    notice('actionCenterList', '正在读取经营待办…');
    notice('categoryContributionBody', '正在读取品类贡献…');
    const get = (path, query, signal) => request(`${api}/overview/${path}`, query, {signal});
    const primary = readView('overview', params, signal => get('summary-cards', params, signal), summary => {
      overviewSnapshot = summary;
      overviewAt = Date.now();
      paint(summary);
    }, () => { overviewSnapshot = null; drawChart([], {}); $('overviewSalesBasis').replaceChildren(); });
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
      units: num(ad.ad_units), clicks: num(ad.ad_clicks), ctr: null, cpc: num(ad.cpc), cvr: num(ad.cvr_pct),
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
        variant: child.inventory_detail?.listing_active === false ? '已停售' : '在售子体',
        role: variantRoles[child.variant_role] ?? '常规变体', color: '#94a3b8', dos: num(child.dos_days),
        dosLabel: child.dos_state === 'no_sales' ? '无销量' : matrix.inventory_snapshot_missing ? '无历史快照'
          : child.fba_available == null ? '缺可售库存'
          : child.inventory_detail?.missing_sales_dates?.length ? '缺近30天销量' : '暂无 DOS'}));
      const targets = new Set(parent.children.map(child => num(child.effective_target_acos)).filter(value => value != null));
      return {...advertised(parent), id: parent.parent_asin, parentAsin: parent.parent_asin, category,
        thumbnail: parent.thumbnail_url, name: esc(categoryNames[category] ?? parent.category ?? parent.parent_asin),
        stockMissing: matrix.inventory_snapshot_missing, stage, stageLabel: stages[stage] ?? '—',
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
      document.documentElement.toggleAttribute('data-settlement-off', !data.settlement_available);
      matrixWindow = range;
      if (!state.expanded.size || state.expanded.has('P01')) state.expanded = new Set(matrix.parents?.[0] ? [matrix.parents[0].parent_asin] : []);
      const select = $('dailyParentFilter');
      select.replaceChildren(new Option('全部父体汇总', 'ALL'), ...parents(true).map(parent =>
        new Option(`${categoryNames[parent.category] ?? '父体'} (${parent.parentAsin})`, parent.parentAsin)));
      select.value = state.dailyParent;
      populateProducts('termProduct');
      populateProducts('campaignProduct');
      if (isMatrix()) {
        renderParentMatrix();
        if (matrix.status !== 'ready') emptyTable('parentMatrixBody', 15, '暂无数据');
      }
    }, () => {
      if (isMatrix()) emptyTable('parentMatrixBody', 15, '父子体数据暂不可用');
    });
  }

  function openProducts(asin='',tab='terms',core=false) {
    const dest = new URL('/workbench/products',location.origin);
    dest.search = new URLSearchParams({...selectedDates(),category:state.globalCategory||'ALL',preset:state.datePreset,...(core?{core:'1'}:{})});
    if(asin) dest.hash='product/'+encodeURIComponent(asin)+'/'+tab;
    location.assign(dest);
  }

  function rowLinks(tr, parent, child) {
    const actions = tr.querySelector('.matrix-row-actions') ?? tr.lastElementChild;
    actions.setAttribute('aria-label', `${child ?? parent} 的操作`);
    for (const [view, label] of [['searchterms', '搜索词'], ['campaigns', '广告']]) {
      const link = document.createElement('button');
      link.type = 'button';
      link.textContent = label;
      link.onclick = event => {
        event.stopPropagation();
        openProducts(child || parent, view === 'campaigns' ? 'campaigns' : 'terms');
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
    const visible = parents(true).filter(p => p.parentAsin.includes(query));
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
    text('categoryFeedback', visible.length ? `已选择 ${categorySelection.size} 个父体` : '没有匹配的父 ASIN');
  }

  async function applyCategories() {
    if (!canOperate() || !categorySelection.size) return;
    const button = $('categoryApply');
    button.disabled = true;
    const ids = [...categorySelection];
    const category = $('categoryChoice').value || null;
    try {
      await request(`${api}/ads/parent-categories`, storeParams(), {method:'PATCH', body:{parent_asins:ids,category}});
      matrixWindow = null;
      await loadMatrix(true);
      if (matrix?.status === 'ready') setCategoryScope([...new Set(parents(true).map(p=>p.category))]);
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

  function dailyCard(card, title, baseline) {
    const format = value => ({sales: formatSales, spend: fmtMoney, cvr: percent, natural_order_share: percent,
      cpc: value => fmtFixed(value, 2, '', '$')})[card.metric]?.(num(value)) ?? fmtQuantity(value);
    return {title, val: format(card.value), sub: `${baseline} ${format(card.baseline)}`,
      badge: badgeDelta(num(card.change_pct), ['spend', 'cpc'].includes(card.metric))};
  }

  function loadDaily() {
    if (!store || !hasCoverage()) return;
    const scope = dailyParams();
    const granularity = state.dailyGranularity;
    const params = {...scope, ...selectedDates(), paired: true, granularity, compare_base: state.dailyCompare,
      limit: granularity === 'day' ? state.days : granularity === 'week' ? Math.min(54,Math.ceil(state.days / 7)+1) : Math.min(13,Math.ceil(state.days / 28)+1)};
    return readView('daily', params, signal => Promise.all([
      request(`${api}/daily/period-logs`, params, {signal}),
      request(`${api}/daily/anomalies`, {...scope, report_date: params.end_date}, {signal})
    ]), ([ledger, alerts]) => {
      dailySnapshot = ledger.selected_period;
      paintSalesBasis('dailySalesBasis', ledger);
      const filter = $('dailyParentFilter');
      filter.replaceChildren(new Option('全部父体汇总','ALL'), ...(ledger.parents ?? []).map(p => new Option(`${categoryNames[p.category] ?? '父体'} (${p.parent_asin})`, p.parent_asin)));
      filter.value = state.dailyParent;
      $('dailyDetailExport').hidden = !(granularity === 'day' && dailySnapshot?.export_revision);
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
      text('dailyAnomalyCount', `检测到 ${alerts.items?.length ?? 0} 条异动`);
      renderActions('dailyAnomaliesList', alerts, true);
      text('dailyTableTitle', {day: '按日经营明细流水', week: '按周经营汇总趋势', month: '按月经营汇总趋势'}[granularity]);
      text('dailyPeriodColHead', {day: '日期 (美西)', week: '统计周期 (周)', month: '统计月份'}[granularity]);
      dailyRows = (ledger.items ?? []).map((row, index) => ({
        label: esc(row.start_date === row.end_date ? row.start_date : `${row.start_date} - ${row.end_date}`),
        subLabel: row.provisional ? '归因暂定' : '', isLatest: index === 0 && row.observed_days > 0,
        sales: num(row.sales), totalOrders: num(row.orders), units: num(row.units),
        orgShare: num(row.natural_order_share), spend: num(row.spend), clicks: num(row.ad_clicks), cpc: num(row.cpc),
        adOrders: num(row.ad_orders), adUnits: num(row.ad_units), cvr: num(row.cvr), acos: num(row.acos), roas: num(row.roas), tacos: num(row.tacos),
        profit: ledger.profit_basis?.display_enabled ? num(row.settlement_profit) : null
      }));
      renderDailyRows(dailyRows);
      if (!dailyRows.length) emptyTable('dailyLogBody', 13, '该区间暂无已发布的日报记录');
    }, () => {
      dailySnapshot = null;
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
      const data = await request(`${termsPath}/mark-status`, {}, {method: 'POST', body: {...storeParams(), ...selectedDates(), term_ids, ops_status}});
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
      fmtMoney(num(item.spend)), fmtMoney(num(item.ad_sales)), percent(num(item.acos_pct)), fmtFixed(num(item.roas),2,' 倍'),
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
    if (details && state.dailyGranularity === 'day' && dailySnapshot?.export_revision && dailyRows.some(row => row.label === dailySnapshot.end_date)) {
      return location.assign(url(`${api}/daily/export`, {...dailyParams(), report_date: dailySnapshot.end_date,
        revision: dailySnapshot.export_revision}));
    }
    const granularity=state.dailyGranularity;
    location.assign(url(`${api}/daily/period-logs`,{...dailyParams(),...selectedDates(),paired:true,
      granularity,limit:granularity==='day' ? state.days : granularity==='week' ? 54 : 13,export:'csv'}));
  }

  function profileControls(data) {
    const writable = Boolean(data?.profile_editable && canOperate());
    for (const id of ['editRole','editTargetAcos','editReturnRate']) $(id).disabled = !writable;
    const save = document.querySelector('[onclick="saveAsinOverride()"]');
    save.disabled = !writable;
    const reason = !canOperate() ? '当前账号只读，保存变体角色需要运营或管理员权限。'
      : !data?.profile_editable ? '单品档案暂不可写。' : '';
    text('profileFeedback', reason);
    save.title = reason;
  }

  function rankReason(ranks) {
    if (!canOperate()) return '当前账号只读，刷新坑位需要运营或管理员权限。';
    if (ranks.listing_inactive) return '该变体已停售。';
    if (!ranks.items?.length) return '该变体尚未绑定核心词。';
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
    text('rankFeedback', reason);
  }

  function paintDetail(data) {
    const item = data.profile;
    const ads = data.advertising ?? {};
    const waterfall = data.profit_waterfall ?? {};
    text('drawerAsinTitle', item.child_asin);
    text('drawerAsinSub', `Parent: ${item.parent_asin} ｜ ${data.sales_start_date} - ${data.sales_end_date}`);
    const moneyRows = [['总销售额 (Total Sales)', ads.total_sales], ['广告总花费 (Ad Spend)', ads.spend],
      ['广告归因销售额', ads.ad_sales]];
    if (data.settlement_available) moneyRows.push(['采购成本',waterfall.purchase_cost], ['头程成本',waterfall.first_mile_cost],
      ['亚马逊佣金',waterfall.platform_fee], ['FBA 履约费',waterfall.fba_delivery_fee], ['领星结算毛利润',item.settlement_gross_profit]);
    $('waterfallList').innerHTML = moneyRows.map(([label, amount]) => `<div class="flex justify-between items-center text-slate-700"><span>${label}</span><span class="font-semibold">${fmtMoney(num(amount))}</span></div>`).join('');
    if (!data.settlement_available) {
      const note = document.createElement('p');
      note.className = 'pt-2 text-[11px] text-slate-500';
      note.textContent = '本期未接结算 · 后续可接领星 MSKU 利润报表';
      $('waterfallList').append(note);
    }
    let manage=$('manageCoreKeywords');
    if(!manage){
      manage=document.createElement('button');manage.id='manageCoreKeywords';manage.className='text-xs font-semibold text-teal-700 hover:underline';manage.textContent='维护此款核心词';
      $('editRole').closest('section, .bg-slate-50, .bg-white')?.append(manage);
      if(!manage.isConnected) $('waterfallList').after(manage);
    }
    manage.onclick=()=>openProducts(item.child_asin,'terms',true);
    profileControls(data);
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
      detail = data;
      paintDetail(data);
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

  async function saveProfile() {
    const target = state.editingTarget;
    if (!target || !detail) return;
    if (!canOperate()) return showToast('保存单品档案需要运营或管理员权限');
    const button = document.querySelector('[onclick="saveAsinOverride()"]');
    if (button.disabled) return;
    button.disabled = true;
    text('profileFeedback', '正在保存…');
    const variant_role = Object.keys(variantRoles).find(key => variantRoles[key] === $('editRole').value);
    const body = {variant_role, target_acos: $('editTargetAcos').value || null, return_reserve_rate: $('editReturnRate').value || null};
    try {
      await request(`${api}/asins/${target.childAsin}/profile`, {...storeParams(), ...target.dates}, {method: 'PATCH', body});
      const updated = await request(`${api}/asins/${target.childAsin}/detail`, {...storeParams(), ...target.dates});
      if (updated.profile?.variant_role !== variant_role) throw new Error('角色回读与提交结果不一致，请重新打开单品档案');
      if (state.editingTarget === target) {
        detail = updated;
        paintDetail(updated);
        text('profileFeedback', '已保存 · ' + variantRoles[updated.profile.variant_role]);
      }
      await loadMatrix(true);
      showToast('单品参数已保存');
    } catch (error) {
      if (target === state.editingTarget) text('profileFeedback', '保存失败 · ' + error.message);
      showToast(error.message);
    } finally {
      if (target === state.editingTarget) button.disabled = !detail?.profile_editable || !canOperate();
    }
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
    const names = {deepseek: 'DeepSeek', openai: 'OpenAI', rules: '只读规则'};
    const active=runtime.active_model || names[runtime.model_provider];
    text('activeModelBadge', '当前模型：'+active);
    text('mcpProviderHeader', '当前模型：'+active);
    text('mcpProviderHint', runtime.provider_note);
  }

  async function loadModelStatus() {
    const version = ++modelStatusRequest;
    try {
      const result = await request(`${api}/ai/mcp-chat/capabilities`, store ? storeParams() : {});
      if (version === modelStatusRequest) paintModelStatus(result.data);
    } catch {
      if (version !== modelStatusRequest) return;
      text('mcpProviderHeader', '模型状态暂不可读');
      text('activeModelBadge', '模型状态暂不可读');
      text('mcpProviderHint', '可重新打开问数查看状态');
    }
  }

  function setCategoryScope(codes) {
    const available = codes.filter(code => Object.hasOwn(categoryNames, code));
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
    ++modelStatusRequest;
    paintModelStatus(runtime);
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
    const data = await request(`${api}/rules`, storeParams());
    paintRules(data);
  }

  async function saveRules() {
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
    V5Shell.syncClock(data.server_time);
    text('headerLastSync', `上次采集 ${V5Shell.time(data.annual?.latest_sync || completed?.finished_at)} 美西`);
    text('sidebarLastSync', `上次数据采集 ${V5Shell.time(data.annual?.latest_sync || completed?.finished_at)} 美西`);
    text('syncScheduleText', '领星数据通过白名单中转采集。年度已结报表和当日销售快照分别发布，自动回刷待验证。');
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
    if (data.annual) {
      const a = data.annual;
      text('syncScheduleText', `年度已结 ${a.start_date} 至 ${a.end_date}，共 ${a.loaded_days} 天。发布 ${V5Shell.time(a.published_at)} 美西，当日观察 ${V5Shell.time(a.observation_at)} 美西。`);
      text('syncSnapshotText', `库存快照 ${a.last_snapshot_date}。年度销售对账：${a.checks.map(c => c.name+' '+c.matched+'/'+c.compared).join(' · ')}，差异 ${a.discrepancies} 项。`);
      $('navAuditBadge').title = '年度领星原始回执 · '+a.start_date+' 至 '+a.end_date;
    }
    const tasks = data.lingxing?.tasks ?? [];
    const kindNames = {annual_index:'年度数仓原子发布',daily_backfill: '领星每日回刷', closed_day_probe: '已结束业务日采集', first_week: '首周真实报表核验'};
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
    const modelVersion = ++modelStatusRequest;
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
    const context = {date_start: range.start_date, date_end: range.end_date, category: state.globalCategory || 'ALL',
      parent_asin: parent?.parent_asin, child_asin: child?.child_asin, ...chosen};
    try {
      const shortcut=/^[1-4]$/.test(query) ? document.querySelectorAll('.mcp-quick')[Number(query)-1]?.dataset.q : null;
      if(shortcut) {
        const asin=shortcut.match(/\b[A-Z0-9]{10}\b/)?.[0];
        if(asin && shortcut.includes('父体')) context.parent_asin=asin;
        else if(asin) context.child_asin=asin;
      }
      const result = await request(`${api}/ai/mcp-chat`, {}, {method: 'POST', body: {...storeParams(), query:shortcut || query, context}});
      const data = result.data;
      if (modelVersion === modelStatusRequest) paintModelStatus(data);
      const traces = (data.traces ?? []).map(item => `${item.source === 'lingxing' ? '领星' : '西柚'} · ${item.tool} · ${item.status}`);
      answer.textContent = [data.answer_markdown, data.used_model ? (data.routing?.startsWith("model_") ? "本次意图分析：" : "本次使用：") + data.used_model : "", data.provider_note, traces.length ? `取数依据\n${traces.join('\n')}` : ''].filter(Boolean).join('\n\n');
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
    if (!savedRules) loadRules().then(() => { if (matrix && state.adsSubTab === 'matrix') renderParentMatrix(); }).catch(error => showToast(error.message));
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
    const input=document.querySelector('#mcpInput, #mcpQueryInput, input[placeholder*="自然语言"]');
    if(input) input.placeholder='问销售、广告、库存或关键词';
    text('categoryContributionDescription', '销售额按领星完整父体汇总，广告花费与 TACOS 按试点子体计算');
    text('campaignBudgetHeading', '区间末日预算消耗');
    text('pilotDataWindow', `美西今天 ${pilotToday} · 已结数据截至 ${pilotClosed || '待同步'}`);
    $('pilotDataWindow').classList.remove('hidden');
    setCategoryScope([]);
    document.documentElement.setAttribute('data-settlement-off','');
    setupProductFilters();
    V5Shell.syncClock(document.documentElement.dataset.serverTime);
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
    if (Array.from($('globalCategoryFilter').options).some(option => option.value === category)) {
      state.globalCategory = category;
      $('globalCategoryFilter').value = category;
    }
    state.search = query.get('search') ?? '';
    $('asinSearchInput').value = state.search;
    if (query.get('pending_only') === 'true') {
      populateProducts('termProduct','pilot');
      $('termPending').checked = true;
    }
    const start = query.get('start_date');
    const end = query.get('end_date');
    if (/^\d{4}-\d{2}-\d{2}$/.test(start ?? '') && /^\d{4}-\d{2}-\d{2}$/.test(end ?? '') && start <= end) {
      state.datePreset = V5Shell.preset(V5Shell.windows(pilotStart,pilotToday,pilotClosed),start,end,query.get('preset'));
      state.dateStart = start;
      state.dateEnd = end;
      state.days = Math.round((new Date(end) - new Date(start)) / 86400000) + 1;
      document.querySelectorAll('#lxDatePresets button').forEach(button => button.classList.toggle('active', button.dataset.preset === state.datePreset));
      updateDateDisplayUI();
    }
    if (['searchterms','search-terms','campaigns'].includes(view)) {
      const product = query.get('child_asin') || query.get('parent_asin') || '';
      openProducts(product,view==='campaigns'?'campaigns':'terms'); return;
    }
    switchTab(...active);
    if (query.get('view') === 'ask' || query.get('panel') === '1') toggleMcp(true);
    const childAsin = query.get('detail');
    if (/^[A-Z0-9]{10}$/.test(childAsin ?? '')) openDetail(null, childAsin);
  }

  function setupDates() {
    const windows = V5Shell.windows(pilotStart, pilotToday, pilotClosed);
    for (const [key, [start, end]] of Object.entries(windows)) {
      DATE_PRESETS[key] = {...DATE_PRESETS[key], start, end, days: Math.round((new Date(end) - new Date(start)) / 86400000) + 1,
        scale: 1, realtime: false};
    }
    applyDatePreset('30d', false);
  }

  async function start() {
    prepareShell();
    setupDates();
    document.documentElement.setAttribute('data-pilot-shell-ready', '');
    try {
      const [scope, identity] = await Promise.all([request(`${api}/stores`), request(`${api}/auth/me`)]);
      store = scope.data.stores[0];
      if (!store) throw new Error('暂无已发布的试点店铺');
      setCategoryScope(store.categories || []);
      role = identity.data.user?.role;
      text('pilotIdentity', `${identity.data.user?.user_id ?? '未登录'} · ${{viewer:'只读',operator:'运营',admin:'管理员'}[role] ?? '本地预览'}`);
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
      updateModelKey=V5Shell.modelKeyControls($('ruleModelKey'),runtime=>{
        modelStatusRequest++;
        paintModelStatus(runtime);paintRuleModelNote(runtime);
        $('modelKeyInput').placeholder='已配置 · 输入新密钥可替换';
      });
      $('ruleModelTest').onclick=testModel;
      selectInitialView();
      loadModelStatus();
      document.documentElement.setAttribute('data-pilot-ready', '');
      if (state.activeTab !== 'sync') loadSync();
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
    } catch (error) {
      const note=$('pilotBootStatus');
      note.textContent=error.message+' ';
      const retry=document.createElement('button'); retry.className='underline'; retry.textContent='重新加载';
      retry.onclick=()=>location.reload(); note.append(retry);
    }
  }

  return {start, openProducts, hasCoverage, addThumbnail, rowLinks, loadActive, loadOverview, loadDaily, copyBrief, parents, matrixPeriod, saveColumns,
    loadTerms, enrichTerms, markTerms, exportTerms, loadCampaigns, exportMatrix, exportDaily,
    openDetail, refreshRanks, saveProfile, saveRules, backfill, ask, loadModelStatus};
})();

PilotV5.start();
