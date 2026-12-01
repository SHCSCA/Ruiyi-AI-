(() => {
  const $ = id => document.getElementById(id);
  const title = {volume:"总订单",sales:"销售额",spend:"广告花费",ad_sales:"归因销售额",
    acos:"ACOS",reserve:"预计退货预提",profit:"领星结算毛利润",tacos:"TACOS"};
  const percent = new Set(["acos","tacos"]);
  const attribution = new Set(["spend","ad_sales","acos","tacos"]);
  const categoryName = {shower:"花洒",faucet:"水龙头",tub:"浴缸龙头"};
  const states = {pending_configuration:"等待配置试点摘要。",awaiting_data:"等待发布试点范围与核验报告。",
    awaiting_evidence:"等待发布总览逐日证据。",evidence_scope_mismatch:"逐日证据与当前试点范围不同。",
    awaiting_realtime:"今日实时证据待接入。",store_unavailable:"该店铺暂无总览。",data_unavailable:"逐日证据暂不可读。"};
  const prefs = new URLSearchParams(location.search);
  const names = Object.keys(title);
  const initial = (prefs.get("metrics") || "sales,spend,acos").split(",").filter(name => names.includes(name)).slice(0,4);
  const checks = [];
  let request;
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

  for (const [id,key] of [["date-preset","date_preset"],["volume-mode","metric_mode"],["trend-mode","compare_mode"]]) {
    if (Array.from($(id).options).some(option => option.value === prefs.get(key))) $(id).value = prefs.get(key);
  }
  $("metric-start").value = prefs.get("metrics_start_date") || "";
  $("metric-end").value = prefs.get("metrics_end_date") || "";
  for (const name of names) {
    const label = add($("metric-picks"), "label");
    const input = add(label, "input");
    input.type = "checkbox";
    input.value = name;
    input.checked = initial.includes(name);
    const caption = add(label, "span", title[name]);
    checks.push({input,caption});
  }

  function syncControls() {
    const custom = $("date-preset").value === "custom";
    for (const key of ["metric-start","metric-end"]) {
      $(key + "-wrap").hidden = !custom;
      $(key).required = custom;
    }
    const one = $("trend-mode").value === "time";
    if (one && checks.filter(item => item.input.checked).length > 1) {
      for (const item of checks.filter(item => item.input.checked).slice(1)) item.input.checked = false;
    }
    const active = checks.filter(item => item.input.checked).length;
    for (const item of checks) {
      item.input.disabled = !one && active >= 4 && !item.input.checked;
      if (item.input.value === "volume") item.caption.textContent = $("volume-mode").value === "units" ? "总销量件数" : "总订单";
    }
  }

  function measurement(key, value, currency) {
    if (value === null) return "—";
    if (percent.has(key)) return `${value}%`;
    if (key === "volume") return number.format(value);
    return `${currency} ${number.format(Number(value))}`;
  }

  function renderCards(data) {
    const host = $("cards");
    host.replaceChildren();
    for (const card of data.cards) {
      const key = card.metric;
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
    if (!$("metric-start").value) $("metric-start").value = data.start_date;
    if (!$("metric-end").value) $("metric-end").value = data.end_date;
    const settlement = {Disbursed:"已发放",DisbursedAndPreSettled:"含预结算"}[data.settlement_status];
    const source = data.last_sync_pst ? ` · 业务来源最近采集 ${data.last_sync_pst.slice(0,16).replace("T"," ")}` : "";
    const basis = settlement ? ` · 结算利润按结算日（${settlement}）` : "";
    $("metrics-context").textContent = `美西 ${data.start_date} 至 ${data.end_date} · 前期 ${data.previous_start_date} 至 ${data.previous_end_date}${source}${basis}`;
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
    for (const name of ["品类","销售额","占试点销售额","广告花费","TACOS","预计退货预提","领星结算毛利润","领星结算毛利率"]) {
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
      for (const [key,value] of [["spend",row.spend],["tacos",row.tacos],["reserve",row.reserve],
        ["profit",row.settlement_gross_profit],["acos",row.settlement_margin_pct]]) {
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
    const format = value => compact.format(value) + (percent.has(key) ? "%" : "");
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
      add(figure,"figcaption",label + (percent.has(key) ? "（%）" : key === "volume" ? "" : `（${data.currency}）`));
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

  async function load() {
    syncControls();
    if (!$("metric-filters").checkValidity()) return;
    request?.abort();
    request = new AbortController();
    const {signal} = request;
    const preset = $("date-preset").value;
    const chosen = checks.filter(item => item.input.checked).map(item => item.input.value);
    const mode = $("trend-mode").value;
    const params = new URLSearchParams({category:$("category").value,metric_mode:$("volume-mode").value});
    if (prefs.has("store_id")) params.set("store_id",prefs.get("store_id"));
    if (preset) params.set("date_preset",preset);
    if (preset === "custom") {
      params.set("start_date",$("metric-start").value);
      params.set("end_date",$("metric-end").value);
    } else if (!preset && prefs.has("start_date") && prefs.has("end_date")) {
      params.set("start_date",prefs.get("start_date"));
      params.set("end_date",prefs.get("end_date"));
    }
    const share = new URL(location.href);
    for (const [key,value] of [["date_preset",preset],["metric_mode",$("volume-mode").value],
      ["metrics_start_date",preset === "custom" ? $("metric-start").value : ""],
      ["metrics_end_date",preset === "custom" ? $("metric-end").value : ""],
      ["category",$("category").value],["compare_mode",mode],["metrics",chosen.join(",")]]) {
      if (value) share.searchParams.set(key,value);
      else share.searchParams.delete(key);
    }
    history.replaceState(null,"",share);
    $("metrics-status").hidden = false;
    $("metrics-status").textContent = "读取经营指标";
    $("metric-refresh").disabled = true;
    try {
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

  $("date-preset").addEventListener("change", syncControls);
  $("metric-filters").addEventListener("submit", event => {event.preventDefault(); load();});
  $("filters").addEventListener("submit", load);
  $("category").addEventListener("change", load);
  $("trend-mode").addEventListener("change", load);
  $("metric-picks").addEventListener("change", event => {
    if ($("trend-mode").value === "time" && event.target.checked) {
      for (const item of checks) item.input.checked = item.input === event.target;
    }
    load();
  });
  syncControls();
  load();
})();
