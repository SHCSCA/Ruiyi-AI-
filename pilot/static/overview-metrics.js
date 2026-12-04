(() => {
  const $ = id => document.getElementById(id);
  const title = {volume:"总订单",sales:"销售额",spend:"广告花费",ad_sales:"归因销售额",
    acos:"ACOS",roas:"ROAS",reserve:"预计退货预提",profit:"领星结算毛利润",tacos:"TACOS"};
  const percent = new Set(["acos","tacos"]);
  const attribution = new Set(["spend","ad_sales","acos","roas","tacos"]);
  const categoryName = {shower:"花洒",faucet:"水龙头",tub:"浴缸龙头"};
  const states = {pending_configuration:"等待配置试点摘要。",awaiting_data:"等待发布试点范围与核验报告。",
    awaiting_evidence:"等待发布总览逐日证据。",evidence_scope_mismatch:"逐日证据与当前试点范围不同。",
    awaiting_realtime:"今日实时证据待接入。",store_unavailable:"该店铺暂无总览。",data_unavailable:"逐日证据暂不可读。"};
  const prefs = new URLSearchParams(location.search);
  const names = Object.keys(title);
  const financial = new Set(["reserve","profit"]);
  const initial = (prefs.get("metrics") || "sales,spend,acos").split(",")
    .filter(name => names.includes(name) && !financial.has(name)).slice(0,4);
  let profitAvailable = false;
  const checks = [];
  let request;
  let todayRetry;
  const chartInfo = new WeakMap();
  const resize = typeof ResizeObserver === "function" ? new ResizeObserver(entries => {
    for (const entry of entries) draw(entry.target, chartInfo.get(entry.target));
  }) : null;
  const number = new Intl.NumberFormat("zh-CN", {maximumFractionDigits:4});
  const compact = new Intl.NumberFormat("zh-CN", {maximumFractionDigits:1,notation:"compact"});

  function add(parent, tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    parent.appendChild(node);
    return node;
  }

  if (["metric","time"].includes(prefs.get("compare_mode"))) $("trend-mode").value = prefs.get("compare_mode");
  for (const name of names) {
    const label = add($("metric-picks"), "label");
    label.hidden = financial.has(name);
    const input = add(label, "input");
    input.type = "checkbox";
    input.value = name;
    input.checked = initial.includes(name);
    const caption = add(label, "span", title[name]);
    checks.push({input,caption});
  }

  function syncControls() {
    const one = $("trend-mode").value === "time";
    if (one && checks.filter(item => item.input.checked).length > 1) {
      for (const item of checks.filter(item => item.input.checked).slice(1)) item.input.checked = false;
    }
    const active = checks.filter(item => item.input.checked).length;
    for (const item of checks) {
      item.input.disabled = !one && active >= 4 && !item.input.checked;
      if (item.input.value === "volume") item.caption.textContent = PilotScope.get().metric_mode === "units" ? "总销量件数" : "总订单";
    }
  }

  function measurement(key, value, currency) {
    if (value === null) return "—";
    if (percent.has(key)) return `${value}%`;
    if (key === "roas") return `${value} 倍`;
    if (key === "volume") return number.format(value);
    return `${currency} ${number.format(Number(value))}`;
  }

  function renderCards(data) {
    const host = $("cards");
    host.replaceChildren();
    profitAvailable = data.settlement_available === true;
    for (const {input} of checks) {
      if (financial.has(input.value)) {
        input.parentElement.hidden = !profitAvailable;
        if (!profitAvailable) input.checked = false;
      }
    }
    for (const card of data.cards) {
      const key = card.metric;
      if (!profitAvailable && financial.has(key)) continue;
      const tile = add(host, "article", undefined, "metric-card");
      const name = key === "volume" && data.metric_mode === "units" ? "总销量件数" : title[key];
      add(tile, "h3", name);
      add(tile, "strong", measurement(key, card.value, data.currency), "metric-value");
      const delta = percent.has(key) ? card.change_points : card.change_pct;
      const note = card.value === null ? `${card.covered_days}/${data.window_days} 天可计算` :
        delta === null ? (card.previous === null ? "前期资料待补" : "前期为零") :
        `较前期 ${Number(delta) > 0 ? "+" : ""}${delta}${percent.has(key) ? " 个百分点" : "%"}`;
      add(tile, "p", note, "meta");
    }
    host.hidden = false;
    const settlement = {Disbursed:"已发放",DisbursedAndPreSettled:"含预结算"}[data.settlement_status];
    const source = data.last_sync_pst ? ` · 业务来源最近采集 ${data.last_sync_pst.slice(0,16).replace("T"," ")}` : "";
    const basis = profitAvailable && settlement ? ` · 结算利润按结算日（${settlement}）` : "";
    const today = data.realtime_pending ? " · 今日实时数据待接入" : "";
    const allocation = data.brand_allocation_pending_days ?
      ` · ${data.brand_allocation_pending_days} 天的 SB/SBV 广告指标部分待核验` : "";
    $("metrics-context").textContent = `美西 ${data.start_date} 至 ${data.end_date} · 前期 ${data.previous_start_date} 至 ${data.previous_end_date}${source}${basis}${today}${allocation}`;
    $("metrics-context").hidden = false;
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
    const segments = [`试点销售额 ${total}`];
    if (data.unclassified) {
      const outside = measurement("sales",data.unclassified.sales,data.currency);
      segments.push(`${data.unclassified.child_count} 个子体待归类 · 销售额 ${outside}`);
    }
    const dates = [...new Set(data.categories.flatMap(row => row.provisional_dates))].sort();
    if (dates.length) segments.push(`广告归因待稳定 ${dates.join("、")}`);
    summary.textContent = segments.join(" · ");
    const table = add(host,"table");
    const head = add(add(table,"thead"),"tr");
    const columns = ["品类","销售额","占试点销售额","广告花费","TACOS"];
    if (profitAvailable) columns.push("预计退货预提","领星结算毛利润","领星结算毛利率");
    for (const name of columns) {
      add(head,"th",name).scope = "col";
    }
    const body = add(table,"tbody");
    for (const row of data.categories) {
      const record = add(body,"tr");
      const titleCell = add(record,"th");
      titleCell.scope = "row";
      if (row.child_count) {
        const link = add(titleCell,"a",categoryName[row.category]);
        const params = new URLSearchParams({category:row.category,store_id:data.store_id,
          start_date:data.sales_start_date,end_date:data.sales_end_date});
        link.href = `/asin-matrix?${params}`;
        link.setAttribute("aria-label",`查看${categoryName[row.category]}当前父子体`);
        if (row.covered_days.sales !== data.window_days) add(titleCell,"small",`销售覆盖 ${row.covered_days.sales}/${data.window_days} 天`);
      } else {
        add(titleCell,"span",categoryName[row.category]);
        add(titleCell,"small","未纳入试点");
      }
      add(record,"td",measurement("sales",row.sales,data.currency));
      const share = add(add(record,"td"),"div",undefined,"share");
      add(share,"span",measurement("acos",row.sales_share_pct,data.currency));
      const percentage = Number(row.sales_share_pct);
      if (row.sales_share_pct !== null && percentage >= 0 && percentage <= 100) {
        const bar = add(share,"meter");
        bar.min = 0;
        bar.max = 100;
        bar.value = percentage;
        bar.setAttribute("aria-hidden","true");
      }
      const values = [["spend",row.spend],["tacos",row.tacos]];
      if (profitAvailable) values.push(["reserve",row.reserve],["profit",row.settlement_gross_profit],["acos",row.settlement_margin_pct]);
      for (const [key,value] of values) {
        add(record,"td",measurement(key,value,data.currency));
      }
    }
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
    const {key,labels,lines,provisional} = spec;
    const values = lines.flatMap(line => line.points).filter(value => value !== null).map(Number);
    if (!values.length) return;
    const min = Math.min(0,...values), max = Math.max(0,...values);
    const format = value => compact.format(value) + (percent.has(key) ? "%" : key === "roas" ? " 倍" : "");
    const left = Math.max(40,context.measureText(format(max)).width + 9,context.measureText(format(min)).width + 9);
    const top = 8, bottom = height - 22, right = width - 9;
    const x = index => labels.length === 1 ? (left + right) / 2 : left + index * (right-left) / (labels.length-1);
    const extent = max-min || 1;
    const y = value => bottom - (value-min) * (bottom-top) / extent;
    if (provisional !== null) {
      context.fillStyle = "#fff2d8";
      const edge = provisional > 0 ? (x(provisional-1)+x(provisional))/2 : left;
      context.fillRect(edge,top,right-edge,bottom-top);
    }
    context.textBaseline = "middle";
    for (const tick of new Set([max,(min+max)/2,min])) {
      const yy = y(tick);
      context.strokeStyle = "#dbe5e1";
      context.beginPath();
      context.moveTo(left,yy);
      context.lineTo(right,yy);
      context.stroke();
      context.fillStyle = "#526b65";
      context.textAlign = "right";
      context.fillText(format(tick),left-4,yy);
    }
    context.fillStyle = "#526b65";
    context.textAlign = "left";
    context.fillText(labels[0].slice(5),left,height-8);
    if (labels.length > 1) {
      context.textAlign = "right";
      context.fillText(labels[labels.length-1].slice(5),right,height-8);
    }
    for (const line of lines) {
      context.strokeStyle = context.fillStyle = line.color;
      context.lineWidth = 1.9;
      context.setLineDash(line.dash);
      context.beginPath();
      let connected = false;
      line.points.forEach((value,index) => {
        if (value === null) {connected = false; return;}
        if (connected) context.lineTo(x(index),y(Number(value)));
        else context.moveTo(x(index),y(Number(value)));
        connected = true;
      });
      context.stroke();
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
    add(detail, "summary", "查看每日数据");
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
    for (const [key,series] of Object.entries(data.series)) {
      const figure = add(host,"figure",undefined,"metric-plot");
      const label = key === "volume" && data.metric_mode === "units" ? "总销量件数" : title[key];
      const unit = percent.has(key) ? "%" : key === "roas" ? "倍" : data.currency;
      add(figure,"figcaption",key === "volume" ? label : `${label}（${unit}）`);
      const lines = [{points:series.current,color:"#16675f",dash:[]}];
      if (data.compare_mode === "time") lines.push({points:series.previous,color:"#a45d30",dash:[5,3]});
      const provisional = attribution.has(key) ? data.provisional_start_index : null;
      if (lines.some(line => line.points.some(value => value !== null))) {
        const canvas = add(figure,"canvas");
        canvas.setAttribute("aria-hidden","true");
        const spec = {labels:data.labels,key,lines,provisional};
        chartInfo.set(canvas,spec);
        resize?.observe(canvas);
        requestAnimationFrame(() => draw(canvas,spec));
        if (data.compare_mode === "time") add(figure,"p","实线 本期 · 虚线 前期","metric-key");
        if (provisional !== null) add(figure,"p","浅色区间内的广告归因待稳定。","metric-key");
      } else {
        add(figure,"p","该指标在所选区间暂无可绘制数据。","metric-key");
      }
      dataTable(figure,data,key,series);
    }
  }

  async function get(path, params, signal) {
    const response = await fetch(`/api/v1/overview/${path}?${params}`, {cache:"no-store",signal});
    if (!response.ok) throw Error();
    return response.json();
  }

  const salesHourFields = {total_sales:"销售额",total_orders:"订单数",total_units:"销量件数"};
  const spHourFields = {spend:"SP 样本花费",ad_sales:"SP 样本归因销售额",ad_orders:"SP 样本广告订单",
    ad_units:"SP 样本广告件数",clicks:"SP 样本点击"};
  const hourMoney = new Set(["total_sales","spend","ad_sales"]);

  function todayValue(field, value, currency) {
    if (value === null) return "—";
    return hourMoney.has(field) ? `${currency} ${number.format(Number(value))}` : number.format(value);
  }

  function renderToday(data) {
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
    const moment = data.collected_at.slice(11,16);
    $("metrics-context").textContent = `美西 ${data.report_date} · 今日暂定数据 · ${moment} 采集 · 子体来源 ${data.ready_children}/${data.child_count}`;
    $("metrics-context").hidden = false;
    const note = $("today-sp-note");
    note.hidden = !data.is_partial_ad_scope;
    const sample = `广告样本覆盖 ${data.sp.campaigns} 个已核验 SP 活动。SB、SBV、SD 按已结束业务日查看。`;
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
    const chosen = checks.filter(item => item.input.checked).map(item => item.input.value);
    const mode = $("trend-mode").value;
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
    try {
      if (today) {
        for (const id of ["cards","trend-panel","metrics-context","contribution-panel"]) $(id).hidden = true;
        const hourly = new URLSearchParams({category:scope.category});
        if (scope.store_id) hourly.set("store_id",scope.store_id);
        await loadToday(hourly,signal);
        return;
      }
      const trend = new URLSearchParams(params);
      trend.set("compare_mode",mode);
      trend.set("metrics",chosen.join(","));
      const contribution = new URLSearchParams(params);
      contribution.delete("category");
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
      $("metrics-status").hidden = true;
      $("trend-panel").hidden = false;
      $("trend-status").hidden = Boolean(series);
      $("trend-status").textContent = "请选择至少一项趋势指标。";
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
  $("trend-mode").addEventListener("change", load);
  $("metric-picks").addEventListener("change", event => {
    if ($("trend-mode").value === "time" && event.target.checked) {
      for (const item of checks) item.input.checked = item.input === event.target;
    }
    load();
  });
  PilotScope.onChange(load);
})();
