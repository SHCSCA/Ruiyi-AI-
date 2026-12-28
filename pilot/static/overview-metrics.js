(() => {
  const $ = id => document.getElementById(id);
  const pgMode = document.documentElement.dataset.v6Pg !== undefined;
  const sourceName = key => ({lingxing:'领星直返',ratio_of_sums:'合计后相除',zero_denominator:'分母为零',
    not_returned:'无回执'})[key] || '来源待核实';
  const releaseLabel = data => `${data.stage === "preview" ? "预览" : "已发布"} · 版本 ${data.release_id}`;
  async function published(scope, signal) {
    const response = await fetch("/api/v1/stores", {cache:"no-store",signal});
    if (!response.ok) throw Error();
    const {data} = await response.json();
    const store = data.stores.find(s => s.store_id === scope.store_id);
    const release = store?.release_id ?? data.release_id;
    if (!store || !Number.isSafeInteger(release) || release < 1) throw Error();
    return String(release);
  }
  const title = {volume:"总订单",sales:"销售额",spend:"广告花费",ad_sales:"归因销售额",
    acos:"ACOS",roas:"ROAS",reserve:"预计退货预提",profit:"领星结算毛利润",tacos:"TACOS"};
  const percent = new Set(["acos","tacos"]);
  const colors = {volume:"#6366f1",sales:"#22c55e",spend:"#3b82f6",ad_sales:"#8b5cf6",acos:"#f43f5e",
    roas:"#0d9488",reserve:"#f97316",profit:"#14b8a6",tacos:"#f59e0b"};
  if (pgMode) {
    title.units = "总件数";
    colors.units = "#ca8a04";
  }
  const attribution = new Set(["spend","ad_sales","acos","roas","tacos"]);
  const categoryName = {shower:"花洒",faucet:"水龙头",tub:"浴缸龙头"};
  const categoryColor = {shower:"#0d9488",faucet:"#2563eb",tub:"#6366f1"};
  const states = {pending_configuration:"等待配置试点摘要。",awaiting_data:"等待发布试点范围与核验报告。",
    awaiting_evidence:"等待发布总览逐日证据。",evidence_scope_mismatch:"逐日证据与当前试点范围不同。",
    awaiting_realtime:"今日暂未取得销售快照。",store_unavailable:"该店铺暂无总览。",data_unavailable:"逐日证据暂不可读。"};
  const prefs = new URLSearchParams(location.search);
  if (pgMode) Object.assign(states, {scope_empty:"没有匹配的商品。",range_unavailable:"所选日期不在发布版本的覆盖范围内。",
    awaiting_realtime:"今日还没有盘中回执。",release_unavailable:"当前店铺暂无可用版本。"});
  const names = Object.keys(title);
  const financial = new Set(["reserve","profit"]);
  const defaultMetrics = ["sales","spend","acos"];
  const initial = (prefs.get("metrics") || defaultMetrics.join(",")).split(",")
    .filter(name => names.includes(name) && !financial.has(name)).slice(0,4);
  let mode = prefs.get("compare_mode") === "time" ? "time" : "metric";
  let selected = new Set(mode === "metric" ? initial : defaultMetrics);
  let timeMetric = mode === "time" ? initial[0] || "sales" : "sales";
  let profitAvailable = false;
  let request;
  let displayedQuery;
  let todayRetry;
  const chartInfo = new WeakMap();
  const resize = typeof ResizeObserver === "function" ? new ResizeObserver(entries => {
    for (const entry of entries) draw(entry.target, chartInfo.get(entry.target));
  }) : null;
  const currencyNumber = new Intl.NumberFormat("en-US",{minimumFractionDigits:2, maximumFractionDigits:2});
    const number = new Intl.NumberFormat("zh-CN", {maximumFractionDigits:4});
  const compact = new Intl.NumberFormat("zh-CN", {maximumFractionDigits:1,notation:"compact"});

  function add(parent, tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    parent.appendChild(node);
    return node;
  }

  function syncControls() {
    for (const button of $("trend-mode").querySelectorAll("button")) {
      button.setAttribute("aria-pressed",String(button.dataset.mode === mode));
    }
    $("trend-hint").textContent = mode === "time" ? "点击指标卡片，比较本期与上期" : "点击指标卡片，可同时对比最多 4 项";
  }

  function chooseMetric(key) {
    if (mode === "time") timeMetric = key;
    else if (selected.has(key)) selected.delete(key);
    else if (selected.size < 4) selected.add(key);
    load();
  }

  function measurement(key, value, currency) {
    if (value == null || String(value).trim() === "" || !Number.isFinite(Number(value))) return "—";
    if (percent.has(key)) return `${value}%`;
    if (key === "roas") return String(value);
    if (key === "volume" || key === "units") return number.format(value);
    if (currency === "USD") return Number(value) < 0 ? `-$${currencyNumber.format(-Number(value))}` : `$${currencyNumber.format(Number(value))}`;
    return `${currency} ${currencyNumber.format(Number(value))}`;
  }

  function metricLabel(key, data) {
    return key === "volume" && data.metric_mode === "units" ? "总销量件数" : title[key];
  }

  function sourceDetail(key, data) {
    const evidence = data.ratio_evidence?.[key];
    if (!evidence) return "";
    if (evidence.direct_zero_denominator) return `${title[key]}　领星直返 ${evidence.raw} · 分母为零，保留原值`;
    const cost = amount => measurement("sales", amount, data.currency);
    const raw = evidence.source === "lingxing" ? ` · 原值 ${evidence.raw ?? "—"}` : "";
    return `${title[key]}　${cost(evidence.numerator)} ÷ ${cost(evidence.denominator)}${percent.has(key) ? " × 100%" : ""}　·　${sourceName(evidence.source)}${raw}`;
  }

  function renderEvidence(data) {
    if (!pgMode) return;
    const area = $("metrics-context");
    const details = add(area, "details");
    const summary = add(details, "summary", "指标口径与来源");
    summary.style.cursor = "pointer";
    for (const k of ["acos", "tacos", "roas"]) add(details,"p",sourceDetail(k,data));
    add(details,"p",`领星产品表现 · ${releaseLabel(data)} · 源端更新时间 ${data.source_updated_at ?? "—"}`);
    for (const r of [...(data.receipts ?? [])].reverse()) {
      add(details,"div",`${r.day} · 采集 ${r.captured_at?.slice(0,19).replace("T"," ") || "—"} 美西 · ${r.is_intraday ? "盘中" : "历史"}`);
    }
  }

  function renderCards(data) {
    const host = $("cards");
    const focused = host.contains(document.activeElement) ? document.activeElement.dataset.metric : null;
    host.replaceChildren();
    profitAvailable = data.settlement_available === true;
    for (const card of data.cards) {
      const key = card.metric === "orders" ? "volume" : card.metric;
      if (!names.includes(key) || (!profitAvailable && financial.has(key))) continue;
      const tile = add(host,"button",undefined,"metric-card");
      tile.type = "button";
      tile.dataset.metric = key;
      if (pgMode) tile.title = sourceDetail(key,data) || "点击切换趋势曲线";
      tile.style.setProperty("--metric-color",colors[key]);
      const active = mode === "time" ? key === timeMetric : selected.has(key);
      tile.setAttribute("aria-pressed",String(active));
      tile.disabled = mode === "metric" && !active && selected.size >= 4;
      tile.addEventListener("click",() => chooseMetric(key));
      add(tile,"span",metricLabel(key,data),"metric-name");
      const covered = data.window_days > 0 && card.observed_days === data.window_days;
      add(tile, "strong", measurement(key, covered ? card.value : null, data.currency), "metric-value");
      const delta = percent.has(key) ? card.change_points : card.change_pct;
      const note = !covered ? `已覆盖 ${card.observed_days ?? "—"}/${data.window_days ?? "—"} 天` :
        card.value == null ? "无可计算值" :
        pgMode && data.sources?.[key] === "lingxing" ? "领星直返" :
        pgMode && data.is_intraday ? "含盘中记录" :
        delta === null ? (card.previous === null ? "前期资料待补" : "前期为零") :
        `较前期 ${Number(delta) > 0 ? "+" : ""}${delta}${percent.has(key) ? " 个百分点" : "%"}`;
      add(tile,"span",note,"meta");
    }
    host.hidden = false;
    if (focused) [...host.children].find(tile => tile.dataset.metric === focused)?.focus();
    const settlement = {Disbursed:"已发放",DisbursedAndPreSettled:"含预结算"}[data.settlement_status];
    const source = ` · 报表同步 ${data.last_sync_pst?.slice(0,19).replace("T"," ") || "—"} 美西`;
    const basis = profitAvailable && settlement ? ` · 结算利润按结算日（${settlement}）` : "";
    const today = data.realtime_pending ? " · 今日未计入汇总" : "";
    // This standalone page requests unpaired cards and trend data. Both use the frozen pilot.
    const sales = data.cards.find(card => card.metric === "sales");
    const divisor = measurement("sales", sales?.observed_days === data.window_days ? sales?.value : null, data.currency);
    const scope = pgMode ? `${releaseLabel(data)} · ${data.child_count ?? "—"} 个 ASIN · 销售与广告同范围 · TACOS 分母 ${divisor}` :
      `销售与广告均按 ${data.child_count ?? "—"} 个试点子体汇总 · TACOS 分母为试点销售额 ${divisor}`;
    const allocation = data.brand_allocation_pending_days ?
      ` · ${data.brand_allocation_pending_days} 天的 SB/SBV 广告指标部分待核验` : "";
    $("metrics-context").textContent = `${scope} · 美西 ${data.start_date} 至 ${data.end_date} · 前期 ${data.previous_start_date} 至 ${data.previous_end_date}${source}${basis}${today}${allocation}`;
    $("metrics-context").hidden = false;
    renderEvidence(data);
  }

  function renderContribution(data) {
    const panel = $("contribution-panel");
    const summary = $("contribution-context");
    const host = $("contribution-table");
    panel.hidden = false;
    host.replaceChildren();
    host.hidden = data?.status !== "ready";
    if (host.hidden) {
      summary.textContent = states[data?.status] || "品类经营贡献暂不可读。";
      return;
    }
    const total = measurement("sales",data.total_sales,data.currency);
    const segments = [pgMode ? `当前范围销售额 ${total}` : `全部品类试点销售额 ${total}`];
    if (data.unclassified) {
      const outside = measurement("sales",data.unclassified.sales,data.currency);
      segments.push(`${data.unclassified.child_count} 个子体待归类 · 销售额 ${outside}`);
    }
    const dates = [...new Set(data.categories.flatMap(row => row.provisional_dates || []))].sort();
    if (dates.length) segments.push(`广告归因待稳定 ${dates.join("、")}`);
    summary.textContent = segments.join(" · ");
    for (const row of data.categories) {
      const record = add(host,"article",undefined,"v5-category");
      const heading = add(record,"div",undefined,"v5-category-line");
      const name = add(heading,"h3");
      if (row.child_count) {
        const link = add(name,"a",categoryName[row.category]);
        const params = new URLSearchParams({category:row.category,store_id:data.store_id,
          start_date:pgMode ? data.start_date : data.sales_start_date,end_date:pgMode ? data.end_date : data.sales_end_date});
        if (pgMode) params.set("release_id",data.release_id);
        link.href = `/asin-matrix?${params}`;
        link.setAttribute("aria-label",`查看${categoryName[row.category]}当前父子体`);
        const covered = row.covered_days?.sales ?? row.observed_days?.sales;
        if (covered !== data.window_days) add(heading,"small",`销售覆盖 ${covered ?? "—"}/${data.window_days} 天`);
      } else {
        name.textContent = categoryName[row.category];
        add(heading,"small",pgMode ? "暂未匹配" : "未纳入试点");
      }
      const percentage = Number(row.sales_share_pct);
      if (row.sales_share_pct !== null && percentage >= 0 && percentage <= 100) {
        const bar = add(record,"div",undefined,"v5-category-share");
        bar.setAttribute("aria-hidden","true");
        const fill = add(bar,"span");
        fill.style.width = `${percentage}%`;
        fill.style.background = categoryColor[row.category];
      }
      const metrics = add(record,"div",undefined,"v5-category-line");
      const value = (key,amount) => measurement(key,amount,data.currency);
      const share = row.sales_share_pct === null ? "" : `（占 ${value("acos",row.sales_share_pct)}）`;
      add(metrics,"span",`销售额 ${value("sales",row.sales)}${share}`);
      add(metrics,"span",`花费 ${value("spend",row.spend)} · TACOS ${value("tacos",row.tacos)}`);
      if (profitAvailable) {
        add(record,"small",`预提 ${value("reserve",row.reserve)} · 结算毛利润 ${value("profit",row.settlement_gross_profit)} · 毛利率 ${value("acos",row.settlement_margin_pct)}`);
      }
    }
  }

  function axisFor(key) {
    return percent.has(key) ? "rate" : key === "roas" ? "ratio" : "amount";
  }

  function draw(canvas, spec) {
    if (!spec) return;
    const context = canvas.getContext("2d");
    const width = canvas.clientWidth, height = canvas.clientHeight;
    if (!context || !width || !height) return;
    const density = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * density);
    canvas.height = Math.round(height * density);
    context.setTransform(density,0,0,density,0,0);
    context.font = '11px system-ui, sans-serif';
    const {labels,lines,provisional} = spec;
    const axes = [];
    let left = 10, right = width - 10;
    const top = 12, bottom = height - 25;
    for (const [name,suffix] of [["amount",""],["rate","%"],["ratio","×"]]) {
      const values = lines.filter(line => axisFor(line.key) === name)
        .flatMap(line => line.points.filter(value => value !== null).map(Number));
      if (!values.length) continue;
      const min = Math.min(0,...values);
      const max = Math.max(0,...values) || (min === 0 ? 1 : 0);
      const labels = Array.from({length:5},(_,i) => compact.format(max-(max-min)*i/4) + suffix);
      const space = Math.ceil(Math.max(...labels.map(label => context.measureText(label).width))) + 10;
      const y = value => bottom - (value-min) * (bottom-top) / (max-min);
      if (name === "amount") {
        left = space;
        axes.push({name,y,labels,position:left-6,align:"right"});
      } else {
        right -= space;
        axes.push({name,y,labels,position:right+6,align:"left"});
      }
    }
    if (right <= left || !axes.length) return;
    spec.bounds = {left,right};
    const x = index => labels.length === 1 ? (left + right) / 2 : left + index * (right-left) / (labels.length-1);
    if (provisional !== null) {
      context.fillStyle = "#fffbeb";
      const start = provisional > 0 ? (x(provisional-1)+x(provisional))/2 : left;
      context.fillRect(start,top,right-start,bottom-top);
    }
    context.textBaseline = "middle";
    for (let index = 0; index < 5; index++) {
      const yy = top + (bottom-top)*index/4;
      context.strokeStyle = "#e2e8f0";
      context.lineWidth = 1;
      context.beginPath();
      context.moveTo(left,yy);
      context.lineTo(right,yy);
      context.stroke();
      for (const axis of axes) {
        context.fillStyle = "#64748b";
        context.textAlign = axis.align;
        context.fillText(axis.labels[index],axis.position,yy);
      }
    }
    context.fillStyle = "#64748b";
    const last = labels.length - 1;
    const tickCount = Math.min(last,Math.max(1,Math.floor((right-left)/65)));
    for (let tick = 0; tick <= tickCount; tick++) {
      const index = tickCount ? Math.round(tick*last/tickCount) : 0;
      context.textAlign = !last ? "center" : index === 0 ? "left" : index === last ? "right" : "center";
      context.fillText(labels[index].slice(5),x(index),height-10);
    }
    for (const line of lines) {
      const axis = axes.find(axis => axis.name === axisFor(line.key));
      if (!axis) continue;
      const {y} = axis;
      context.strokeStyle = context.fillStyle = line.color;
      context.lineWidth = 2;
      context.lineJoin = "round";
      line.points.forEach((value,index) => {
        if (value === null || line.points[index-1] == null) return;
        const isProvisional = provisional !== null && index >= provisional && attribution.has(line.key);
        context.setLineDash(line.previous || isProvisional ? [5,3] : []);
        context.beginPath();
        context.moveTo(x(index-1),y(Number(line.points[index-1])));
        context.lineTo(x(index),y(Number(value)));
        context.stroke();
      });
      context.setLineDash([]);
      line.points.forEach((value,index) => {
        if (value === null || (labels.length > 40 && (line.points[index-1] != null || line.points[index+1] != null))) return;
        context.beginPath();
        context.arc(x(index),y(Number(value)),1.7,0,2*Math.PI);
        context.fill();
      });
    }
  }

  function dataTable(figure, data, key, series) {
    const comparison = data.compare_mode === "time";
    const detail = add(figure, "details");
    add(detail, "summary", metricLabel(key,data) + " · 每日数据");
    detail.addEventListener("toggle", () => {
      if (!detail.open || detail.querySelector("table")) return;
      const table = add(add(detail,"div",undefined,"metric-table"),"table");
      const head = add(add(table,"thead"),"tr");
      const headers = comparison ? ["本期日期","本期值","前期日期","前期值"] : ["美西日期","本期值"];
      for (const name of headers) add(head,"th",name).scope = "col";
      const body = add(table,"tbody");
      const provisional = new Set(data.provisional_dates);
      data.labels.forEach((day,index) => {
        const row = add(body,"tr");
        add(row,"th",day + (provisional.has(day) && attribution.has(key) ? "（暂定）" : "")).scope = "row";
        add(row,"td",measurement(key,series.current[index],data.currency));
        if (comparison) {
          add(row,"td",data.previous_labels[index]);
          add(row,"td",measurement(key,series.previous[index],data.currency));
        }
      });
    });
  }

  function renderSeries(data) {
    const host = $("plots");
    for (const canvas of host.querySelectorAll("canvas")) resize?.unobserve(canvas);
    host.replaceChildren();
    const comparison = data.compare_mode === "time";
    const entries = Object.entries(data.series);
    const active = new Set(entries.map(([key]) => key));
    const lines = entries.flatMap(([key,series]) => {
      const current = {key,points:series.current,color:colors[key],previous:false};
      if (!comparison) return [current];
      return [current,{key,points:series.previous,color:"#94a3b8",previous:true}];
    });
    const provisional = [...active].some(key => attribution.has(key)) ? data.provisional_start_index : null;
    const figure = add(host,"figure",undefined,"v5-trend");
    const legend = add(figure,"figcaption",undefined,"v5-trend-legend");
    for (const line of lines) {
      const item = add(legend,"span",undefined,line.previous ? "is-previous" : "");
      add(item,"i").style.setProperty("--metric-color",line.color);
      const period = line.previous ? " · 前期" : comparison ? " · 本期" : "";
      add(item,"span",metricLabel(line.key,data) + period);
    }
    if (provisional !== null) add(legend,"span",pgMode ? "含盘中记录" : "近 3 天广告归因暂定","provisional");
    if (lines.some(line => line.points.some(value => value !== null))) {
      const area = add(figure,"div",undefined,"v5-chart-area");
      const canvas = add(area,"canvas");
      canvas.setAttribute("aria-hidden","true");
      const hover = add(area,"div",undefined,"v5-chart-hover");
      hover.hidden = true;
      hover.setAttribute("aria-hidden","true");
      const spec = {labels:data.labels,lines,provisional};
      chartInfo.set(canvas,spec);
      resize?.observe(canvas);
      requestAnimationFrame(() => draw(canvas,spec));
      canvas.addEventListener("pointermove",event => {
        if (!spec.bounds) return;
        const {left,right} = spec.bounds;
        const ratio = Math.min(1,Math.max(0,(event.offsetX-left)/(right-left)));
        const index = Math.round(ratio*(data.labels.length-1));
        if (hover.dataset.index !== String(index) || hover.hidden) {
          hover.dataset.index = index;
          hover.replaceChildren();
          add(hover,"strong",data.labels[index]);
          for (const line of lines) {
            const label = metricLabel(line.key,data) + (line.previous ? `（前期 ${data.previous_labels[index]}）` : "");
            add(hover,"span",`${label} ${measurement(line.key,line.points[index],data.currency)}`);
          }
          if (pgMode) {
            const receipt = data.receipts?.[index];
            add(hover,"small",`领星产品表现 · ${releaseLabel(data)}`);
            add(hover,"small",`采集 ${receipt?.captured_at?.slice(0,19).replace("T"," ") || "—"} 美西`);
          }
        }
        hover.hidden = false;
        const place = event.offsetX + 12 + hover.offsetWidth <= canvas.clientWidth ?
          event.offsetX + 12 : event.offsetX - 12 - hover.offsetWidth;
        hover.style.left = `${Math.max(0,place)}px`;
      });
      canvas.addEventListener("pointerleave",() => {hover.hidden = true;});
    } else {
      add(figure,"p","所选区间暂无趋势数据。","meta");
    }
    for (const [key,series] of entries) dataTable(figure,data,key,series);
  }

  async function get(path, params, signal) {
    const response = await fetch(`/api/v1/overview/${path}?${params}`, {cache:"no-store",signal});
    if (!response.ok) throw Error();
    const data = await response.json();
    if (pgMode && data.status === "ready" && (String(data.release_id) !== params.get("release_id") ||
        data.store_id !== params.get("store_id") || data.sales_scope !== "lingxing_asin" ||
        data.ad_scope !== data.sales_scope)) throw Error();
    return data;
  }

  const salesHourFields = {total_sales:"销售额",total_orders:"订单数",total_units:"销量件数"};
  const spHourFields = {spend:"SP 样本花费",ad_sales:"SP 样本归因销售额",ad_orders:"SP 样本广告订单",
    ad_units:"SP 样本广告件数",clicks:"SP 样本点击"};
  const hourMoney = new Set(["total_sales","spend","ad_sales"]);

  function todayValue(field, value, currency) {
    if (value == null || String(value).trim() === "" || !Number.isFinite(Number(value))) return "—";
    return hourMoney.has(field) ? `${currency} ${currencyNumber.format(Number(value))}` : number.format(value);
  }

  function renderToday(data) {
    if (pgMode) {
      const host = $("today-cards");
      host.replaceChildren();
      for (const item of data.cards) {
        const key = item.metric === "orders" ? "volume" : item.metric;
        if (!names.includes(key) || financial.has(key)) continue;
        const card = add(host,"article",undefined,"metric-card");
        card.title = sourceDetail(key,data);
        add(card,"h3",metricLabel(key,data));
        add(card,"strong",measurement(key,item.observed_days === 1 ? item.value : null,data.currency),"metric-value");
        if (item.source === "lingxing") add(card,"small","领星直返");
      }
      $("today-panel").hidden = false;
      $("today-table").hidden = true;
      $("today-sp-note").hidden = true;
      $("metrics-context").textContent = `美西 ${data.report_date} · 盘中暂定 · ${data.collected_at?.slice(11,19) || "—"} 采集 · ${data.child_count ?? "—"} 个 ASIN · ${releaseLabel(data)}`;
      $("metrics-context").hidden = false;
      renderEvidence(data);
      return;
    }
    const showAds = data.sp.has_scope_rows;
    const adFields = showAds ? spHourFields : {};
    const host = $("today-cards");
    host.replaceChildren();
    for (const [field,label] of Object.entries({...salesHourFields,...adFields})) {
      const card = add(host,"article",undefined,"metric-card");
      add(card,"h3",label);
      add(card,"strong",todayValue(field,data.sales[field] ?? data.sp.totals[field] ?? null,data.currency),"metric-value");
    }
    $("today-panel").hidden = false;
    const moment = data.collected_at?.slice(11,19) || "—";
    $("metrics-context").textContent = `美西 ${data.report_date} · 今日暂定数据 · ${moment} 采集 · 子体来源 ${data.ready_children}/${data.child_count}`;
    $("metrics-context").hidden = false;
    const note = $("today-sp-note");
    note.hidden = !data.is_partial_ad_scope;
    const sample = `已配置 ${data.sp.campaigns} 个 SP 活动样本。广告样本与全部试点销售不可直接比较。`;
    const pending = data.sp.status === "observed" ? "当前品类暂无可归属的 SP 小时明细。" : "SP 小时数据暂未同步。";
    note.textContent = data.sp.campaigns ? sample + (showAds ? "" : pending) : "今日广告样本待配置。";
    const tableHost = $("today-table");
    tableHost.replaceChildren();
    tableHost.hidden = !data.hours.length;
    if (!data.hours.length) return;
    const table = add(tableHost,"table");
    const headings = add(add(table,"thead"),"tr");
    for (const label of ["美西小时",...Object.values(salesHourFields),...Object.values(adFields)]) {
      add(headings,"th",label).scope = "col";
    }
    const body = add(table,"tbody");
    for (const item of data.hours) {
      const row = add(body,"tr");
      add(row,"th",`${String(item.hour).padStart(2,"0")}:00`).scope = "row";
      for (const [values,fields] of [[item.sales,salesHourFields],[item.sp,adFields]]) {
        for (const field of Object.keys(fields)) add(row,"td",todayValue(field,values[field],data.currency));
      }
    }
  }

  async function loadToday(params, signal, attempt = 0) {
    const data = await get("today",params,signal);
    if (signal.aborted) return;
    if (data.status === "ready") {
      renderToday(data);
      $("metrics-status").hidden = true;
      if (!(data.expires_in_seconds > 0)) return;
      todayRetry = setTimeout(() => {
        if (signal.aborted) return;
        $("today-panel").hidden = true;
        $("metrics-context").hidden = true;
        $("metrics-status").hidden = false;
        $("metrics-status").textContent = "今日缓存已到期，可查询更新。";
        if (document.visibilityState === "visible") loadToday(params,signal).catch(() => {
          if (!signal.aborted) $("metrics-status").textContent = "今日数据暂不可读，可稍后查询。";
        });
      }, Math.max(1000,data.expires_in_seconds*1000+1000));
    } else if (data.status === "refreshing" && attempt < 18) {
      $("metrics-status").textContent = "等待白名单本机采集今日小时数据。";
      todayRetry = setTimeout(() => loadToday(params,signal,attempt+1).catch(() => {
        if (!signal.aborted) $("metrics-status").textContent = "今日数据暂不可读，可稍后查询。";
      }),7000);
    } else {
      $("metrics-status").textContent = states[data.status] ||
        (data.status === "scope_empty" ? "所选品类没有试点子 ASIN。" : "今日数据暂不可读，可稍后查询。");
    }
  }

  async function load() {
    syncControls();
    if (!$("metric-filters").checkValidity()) return;
    request?.abort();
    clearTimeout(todayRetry);
    request = new AbortController();
    const {signal} = request;
    const scope = PilotScope.get();
    const preset = scope.date_preset;
    const today = preset === "today" || (preset === "custom" && scope.start_date === scope.end_date &&
      !PilotScope.isClosed(scope.start_date));
    const chosen = (mode === "time" ? [timeMetric] : [...selected]).filter(key => profitAvailable || !financial.has(key));
    if (mode === "time" && !chosen.length) chosen.push("sales");
    $("trend-mode").hidden = $("metric-reset").hidden = today;
    const params = new URLSearchParams({category:scope.category,metric_mode:scope.metric_mode});
    if (scope.store_id) params.set("store_id",scope.store_id);
    if (preset !== "published") params.set("date_preset",preset);
    if (preset === "custom") {
      params.set("start_date",scope.start_date);
      params.set("end_date",scope.end_date);
    }
    PilotScope.writeLocal({compare_mode:mode,metrics:chosen.join(",")});
    $("metrics-status").hidden = false;
    $("metrics-status").textContent = "读取经营指标";
    $("metric-refresh").disabled = true;
    $("today-panel").hidden = true;
    const displayKey = [params.toString(),mode,chosen.join(",")].join("|");
    if (displayKey !== displayedQuery) {
      for (const id of ["cards","trend-panel","metrics-context","contribution-panel"]) $(id).hidden = true;
    }
    try {
      if (pgMode) {
        params.set("release_id", await published(scope, signal));
        params.set("paired","true");
        if (signal.aborted) return;
      }
      if (today) {
        for (const id of ["cards","trend-panel","metrics-context","contribution-panel"]) $(id).hidden = true;
        const hourly = new URLSearchParams({category:scope.category});
        if (scope.store_id) hourly.set("store_id",scope.store_id);
        if (pgMode) {
          hourly.set("release_id",params.get("release_id"));
          hourly.set("paired","true");
        }
        await loadToday(hourly,signal);
        return;
      }
      const trend = new URLSearchParams(params);
      trend.set("compare_mode",mode);
      trend.set("metrics",chosen.join(","));
      const contribution = new URLSearchParams(params);
      if (!pgMode) contribution.delete("category");
      contribution.delete("metric_mode");
      const [summary,series,categories] = await Promise.all([get("summary-cards",params,signal),
        chosen.length ? get("trend",trend,signal) : Promise.resolve(null),
        get("category-contribution",contribution,signal).catch(() => null)]);
      if (signal.aborted) return;
      if (summary.status !== "ready") {
        for (const id of ["cards","trend-panel","metrics-context","contribution-panel"]) $(id).hidden = true;
        $("metrics-status").textContent = states[summary.status] || "经营指标暂不可读。";
        return;
      }
      renderCards(summary);
      renderContribution(categories);
      displayedQuery = displayKey;
      $("metrics-status").hidden = true;
      $("trend-panel").hidden = false;
      $("trend-status").hidden = series?.status === "ready";
      $("trend-status").textContent = chosen.length ? "所选区间暂无趋势数据。" : "请选择至少一项趋势指标。";
      if (series?.status === "ready") renderSeries(series);
      else {
        for (const canvas of $("plots").querySelectorAll("canvas")) resize?.unobserve(canvas);
        $("plots").replaceChildren();
      }
    } catch {
      if (!signal.aborted) $("metrics-status").textContent = $("cards").hidden ?
        "经营指标读取失败，请检查日期后重试。" : "刷新失败，保留上次读取的结果。";
    } finally {
      if (!signal.aborted) $("metric-refresh").disabled = false;
    }
  }

  $("metric-filters").addEventListener("submit", event => {event.preventDefault(); load();});
  $("filters").addEventListener("submit", load);
  for (const button of $("trend-mode").querySelectorAll("button")) button.addEventListener("click",() => {
    mode = button.dataset.mode;
    load();
  });
  $("metric-reset").addEventListener("click",() => {
    mode = "metric";
    selected = new Set(defaultMetrics);
    timeMetric = "sales";
    load();
  });
  PilotScope.onChange(load);
})();
