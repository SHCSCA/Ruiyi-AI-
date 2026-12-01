(() => {
  const mount = document.querySelector("[data-pilot-scope]");
  const key = "ruiyi.pilot.scope.v1";
  const presets = {
    published:"已发布区间", today:"今日", yesterday:"昨日", "7d":"近 7 天", "30d":"近 30 天",
    this_month:"本月", last_month:"上月", this_year:"今年", custom:"自定义"
  };
  const categories = {ALL:"全部品类",shower:"花洒",faucet:"水龙头",tub:"浴缸龙头"};
  const modes = {orders:"订单数",units:"销量件数"};
  const initial = new URLSearchParams(location.search);
  const listeners = new Set();
  let config = {stores:[],periods:{}};
  let state = chooseInitial();

  function date(value) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value || "")) return "";
    const stamp = new Date(value + "T00:00:00Z");
    return Number.isFinite(stamp.getTime()) && stamp.toISOString().slice(0,10) === value ? value : "";
  }

  function store(value) {
    return /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(value || "") ? value : "";
  }

  function chooseInitial() {
    let saved = {};
    try { saved = JSON.parse(sessionStorage.getItem(key)) || {}; } catch {}
    const from = date(initial.get("metrics_start_date") || initial.get("start_date"));
    const to = date(initial.get("metrics_end_date") || initial.get("end_date"));
    const explicit = initial.get("date_preset");
    const preset = Object.hasOwn(presets,explicit) ? explicit :
      from && to ? "custom" : saved.date_preset;
    const selection = {
      store_id:store(initial.get("store_id")) || store(saved.store_id),
      category:initial.get("category") || saved.category,
      metric_mode:initial.get("metric_mode") || saved.metric_mode,
      date_preset:Object.hasOwn(presets,preset) ? preset : "published",
      start_date:from || date(saved.start_date),
      end_date:to || date(saved.end_date)
    };
    if (!Object.hasOwn(categories,selection.category)) selection.category = "ALL";
    if (!Object.hasOwn(modes,selection.metric_mode)) selection.metric_mode = "orders";
    if (selection.date_preset === "custom" && (!selection.start_date || !selection.end_date)) selection.date_preset = "published";
    return selection;
  }

  function windowFor({closed = false, source = mount?.dataset.scopeSource} = {}) {
    const preset = state.date_preset;
    const selected = config.stores.find(item => item.store_id === state.store_id);
    const published = {workbench:selected?.workbench_window,operating:selected?.operating_window}[source] || selected;
    const range = preset === "custom" ? state :
      preset === "published" ? published : config.periods[preset];
    if (!range) return null;
    const {start_date,end_date} = range;
    const last = closed && config.yesterday && end_date > config.yesterday && start_date <= config.yesterday
      ? config.yesterday : end_date;
    return {start_date,end_date:last};
  }

  function includesToday() {
    const range = windowFor();
    return !!range && !!config.today && range.end_date >= config.today;
  }

  function writeLocal(params) {
    const url = new URL(location.href);
    for (const [field,value] of Object.entries(params)) {
      if (value) url.searchParams.set(field,value);
      else url.searchParams.delete(field);
    }
    history.replaceState(null,"",url);
  }

  function save() {
    try { sessionStorage.setItem(key,JSON.stringify(state)); } catch {}
  }

  function publish() {
    for (const run of listeners) run({...state});
  }

  const nodes = {};
  if (mount) {
    const style = document.createElement("style");
    style.textContent = `
      .pilot-scope{background:#fcfefa;color:#19372f;border:1px solid #cfded4;border-radius:9px;
        padding:11px 14px;margin:0 0 16px;max-width:100%}
      .pilot-scope form{display:flex;flex-wrap:wrap;align-items:end;gap:7px 12px;margin:0}
      .pilot-scope label{margin:0;min-width:110px;font-size:.85rem;font-weight:650;display:block}
      .pilot-scope select,.pilot-scope input,.pilot-scope button{display:block;margin:3px 0 0;min-height:32px;
        padding:4px 8px;max-width:100%;border-radius:5px;background:white;color:#19372f;border:1px solid #acc3b6;font:inherit}
      .pilot-scope button{cursor:pointer;font-size:.83rem}
      .pilot-scope p{font-size:.83rem;margin:7px 0 0;color:#4d6559;overflow-wrap:anywhere}
      .pilot-scope [hidden]{display:none!important}
      @media(max-width:570px){.pilot-scope label{flex:1 1 120px;min-width:0}.pilot-scope select,.pilot-scope input{width:100%}}
    `;
    document.head.append(style);
    mount.className = "pilot-scope";
    mount.innerHTML = `<form aria-label="全局筛选">
      <label>试点店铺<select id="pilot-store" disabled><option>读取店铺</option></select></label>
      <label>品类<select id="pilot-category"></select></label>
      <label>数量口径<select id="pilot-mode"></select></label>
      <label>美西期间<select id="pilot-preset"></select></label>
      <label hidden>开始日<input id="pilot-start" type="date"></label>
      <label hidden>结束日<input id="pilot-end" type="date"></label>
      <button type="submit" hidden>应用日期</button>
    </form><p role="status"></p>`;
    for (const part of ["store","category","mode","preset","start","end"]) nodes[part] = mount.querySelector("#pilot-" + part);
    for (const [node,options] of [[nodes.category,categories],[nodes.mode,modes],[nodes.preset,presets]]) {
      node.replaceChildren(...Object.entries(options).map(([value,title]) => new Option(title,value)));
    }
  }

  function paint() {
    if (!mount) return;
    for (const [node,field] of [[nodes.store,"store_id"],[nodes.category,"category"],[nodes.mode,"metric_mode"],
      [nodes.preset,"date_preset"],[nodes.start,"start_date"],[nodes.end,"end_date"]]) {
      node.value = state[field];
    }
    const range = windowFor();
    if (!state.start_date && range) nodes.start.value = range.start_date;
    if (!state.end_date && range) nodes.end.value = range.end_date;
    if (config.today) nodes.start.max = nodes.end.max = config.today;
    showCustom();
    const description = range ? `美西 ${range.start_date} 至 ${range.end_date}` : "等待发布试点日期范围";
    const waiting = includesToday() && mount.dataset.scopeSource === "operating" && range.start_date !== range.end_date
      ? "今日小时数据可单独查看" : "";
    mount.querySelector("p").textContent = [description,waiting,mount.dataset.scopeNote].filter(Boolean).join(" · ");
  }

  function showCustom() {
    const custom = nodes.preset.value === "custom";
    for (const node of [nodes.start,nodes.end]) {
      node.closest("label").hidden = !custom;
      node.required = custom;
    }
    mount.querySelector("button").hidden = !custom;
  }

  function commit(fields) {
    state = {...state,...fields};
    save();
    writeLocal({store_id:state.store_id,category:state.category,metric_mode:state.metric_mode,
      date_preset:state.date_preset,start_date:state.date_preset === "custom" ? state.start_date : "",
      end_date:state.date_preset === "custom" ? state.end_date : "",metrics_start_date:"",metrics_end_date:""});
    paint();
    publish();
  }

  if (mount) {
    nodes.store.addEventListener("change",() => commit({store_id:nodes.store.value}));
    nodes.category.addEventListener("change",() => commit({category:nodes.category.value}));
    nodes.mode.addEventListener("change",() => commit({metric_mode:nodes.mode.value}));
    nodes.preset.addEventListener("change",() => {
      if (nodes.preset.value === "custom") { showCustom(); return; }
      commit({date_preset:nodes.preset.value});
    });
    mount.querySelector("form").addEventListener("submit",event => {
      event.preventDefault();
      const from = date(nodes.start.value), to = date(nodes.end.value);
      const span = (Date.parse(to) - Date.parse(from)) / 86400000 + 1;
      if (!from || !to || !Number.isFinite(span) || span < 1 || span > 365 || (config.today && to > config.today)) {
        mount.querySelector("p").textContent = "请选择顺序正确、最多 365 天且不晚于美西今日的日期。";
        return;
      }
      commit({date_preset:"custom",start_date:from,end_date:to});
    });
  }

  const ready = fetch("/api/v1/stores",{cache:"no-store"}).then(async response => {
    if (response.ok) {
      const {data} = await response.json();
      if (Array.isArray(data?.stores) && data.periods) config = data;
    }
  }).catch(() => {}).then(() => {
    const active = config.stores.find(item => item.store_id.toUpperCase() === state.store_id.toUpperCase());
    if (active) state.store_id = active.store_id;
    else if (!store(initial.get("store_id"))) state.store_id = config.stores[0]?.store_id || "";
    if (mount) {
      const options = config.stores.map(item => new Option(item.store_id,item.store_id));
      if (!options.length) options.push(new Option("等待店铺发布",""));
      if (!active && state.store_id && !options.some(item => item.value === state.store_id)) {
        options.push(new Option(state.store_id,state.store_id));
      }
      nodes.store.replaceChildren(...options);
      nodes.store.disabled = options.length <= 1;
      paint();
    }
    save();
  });

  window.PilotScope = {
    get:() => ({...state}), window:windowFor, writeLocal,
    fallbackWindow:() => config.periods["30d"],
    isClosed:day => !config.yesterday || day <= config.yesterday,
    onChange(run) {listeners.add(run);ready.then(() => run({...state}));}
  };
})();
