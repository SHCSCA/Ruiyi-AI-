(() => {
  const mount = document.querySelector("[data-pilot-scope]");
  const adsWindow = document.querySelector("[data-pilot-ads-window]");
  const key = "ruiyi.pilot.scope.v1";
  const presets = {
    published:"已发布区间", today:"今日", yesterday:"昨日", "7d":"近 7 天", "30d":"近 30 天",
    this_month:"本月", last_month:"上月", this_year:"今年", custom:"自定义"
  };
  const categories = {ALL:"全部卫浴品类",shower:"淋浴花洒类",faucet:"厨房水龙头类",tub:"浴缸龙头/阀芯类"};
  const modes = {orders:"Orders（按单）",units:"Units（按件）"};
  const initial = new URLSearchParams(location.search);
  const listeners = new Set();
  let config = {stores:[],periods:{}};
  let state = chooseInitial();
  let editingDates = false;
  let dateTrigger;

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
    mount.className = "pilot-scope";
    const choices = (values, kind) => Object.entries(values).map(([code,label]) =>
      `<button type="button" data-${kind}="${code}" aria-pressed="false">${label}</button>`).join("");
    mount.innerHTML = `<form class="v5-scope-form" aria-label="全局筛选">
      <div class="v5-scope-tools">
        <label class="v5-scope-field">店铺<select id="pilot-store" disabled><option>读取店铺</option></select></label>
        <label class="v5-scope-field">品类<select id="pilot-category"></select></label>
        <div class="v5-segments" role="group" aria-label="数量口径" data-scope-volume>${choices(modes,"scope-mode")}</div>
      </div>
      <div class="v5-scope-dates">
        <div class="v5-segments" role="group" aria-label="美西期间">${choices(presets,"scope-preset")}</div>
        <div class="v5-date-range">
          <button class="v5-button" data-scope-range type="button" aria-controls="pilot-custom-dates" aria-expanded="false">选择日期</button>
          <div class="v5-custom-dates" id="pilot-custom-dates" aria-label="自定义统计区间" hidden>
            <label>开始日期<input id="pilot-start" type="date"></label>
            <label>结束日期<input id="pilot-end" type="date"></label>
            <div>
              <button class="v5-button" data-scope-cancel type="button">取消</button>
              <button class="v5-button v5-date-apply" type="submit">应用区间</button>
            </div>
          </div>
        </div>
        <p class="v5-scope-description" role="status"></p>
      </div>
    </form>`;
    for (const part of ["store","category","start","end"]) nodes[part] = mount.querySelector("#pilot-" + part);
    nodes.modes = [...mount.querySelectorAll("[data-scope-mode]")];
    nodes.presets = [...mount.querySelectorAll("[data-scope-preset]")];
    nodes.custom = mount.querySelector(".v5-custom-dates");
    nodes.range = mount.querySelector("[data-scope-range]");
    nodes.cancel = mount.querySelector("[data-scope-cancel]");
    nodes.description = mount.querySelector(".v5-scope-description");
    const volumeSlot = document.querySelector("[data-pilot-volume]");
    if (volumeSlot) volumeSlot.append(mount.querySelector("[data-scope-volume]"));
    nodes.category.replaceChildren(...Object.entries(categories).map(([value,title]) => new Option(title,value)));
  }

  function paint() {
    if (!mount) return;
    for (const [node,field] of [[nodes.store,"store_id"],[nodes.category,"category"],
      [nodes.start,"start_date"],[nodes.end,"end_date"]]) {
      node.value = state[field];
    }
    for (const button of nodes.modes) button.setAttribute("aria-pressed",String(button.dataset.scopeMode === state.metric_mode));
    const range = windowFor();
    if (adsWindow) {
      const dates = windowFor({closed:true});
      adsWindow.textContent = !dates ? "等待发布统计区间" : dates.end_date > config.yesterday ? "所选美西业务日尚未结束" :
        `统计区间 · 美西 ${dates.start_date} 至 ${dates.end_date}`;
    }
    if (!state.start_date && range) nodes.start.value = range.start_date;
    if (!state.end_date && range) nodes.end.value = range.end_date;
    if (config.today) nodes.start.max = nodes.end.max = config.today;
    showCustom();
    const days = range && (Date.parse(range.end_date) - Date.parse(range.start_date)) / 86400000 + 1;
    nodes.range.textContent = range ? `${range.start_date} 至 ${range.end_date}` : "选择日期";
    const description = range ? `美西 · ${days} 天` : "等待发布试点日期范围";
    const waiting = includesToday() && mount.dataset.scopeSource === "operating" && range.start_date !== range.end_date
      ? "今日小时数据可单独查看" : "";
    nodes.description.textContent = [description,waiting,mount.dataset.scopeNote].filter(Boolean).join(" · ");
  }

  function showCustom() {
    nodes.custom.hidden = !editingDates;
    nodes.start.required = nodes.end.required = editingDates;
    nodes.range.setAttribute("aria-expanded",String(editingDates));
    const selected = editingDates ? "custom" : state.date_preset;
    for (const button of nodes.presets) button.setAttribute("aria-pressed",String(button.dataset.scopePreset === selected));
  }

  function editDates(open, trigger) {
    editingDates = open;
    if (open) {
      dateTrigger = trigger;
      const range = windowFor();
      nodes.start.value = range?.start_date || "";
      nodes.end.value = range?.end_date || "";
    }
    showCustom();
    if (open) nodes.start.focus();
    else if (trigger) dateTrigger?.focus();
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
    for (const button of nodes.modes) {
      button.addEventListener("click",() => commit({metric_mode:button.dataset.scopeMode}));
    }
    nodes.range.addEventListener("click",() => editDates(!editingDates,nodes.range));
    nodes.cancel.addEventListener("click",() => editDates(false,nodes.cancel));
    mount.addEventListener("keydown",event => {
      if (event.key === "Escape" && editingDates) editDates(false,event.target);
    });
    document.addEventListener("pointerdown",event => {
      if (editingDates && !nodes.custom.contains(event.target) && !nodes.range.contains(event.target) &&
          !event.target.closest('[data-scope-preset="custom"]')) editDates(false);
    });
    for (const button of nodes.presets) button.addEventListener("click",() => {
      const preset = button.dataset.scopePreset;
      if (preset === "custom") {
        editDates(!editingDates,button);
        return;
      }
      editingDates = false;
      commit({date_preset:preset});
    });
    mount.querySelector("form").addEventListener("submit",event => {
      event.preventDefault();
      const from = date(nodes.start.value), to = date(nodes.end.value);
      const span = (Date.parse(to) - Date.parse(from)) / 86400000 + 1;
      if (!from || !to || !Number.isFinite(span) || span < 1 || span > 365 || (config.today && to > config.today)) {
        nodes.description.textContent = "请选择顺序正确、最多 365 天且不晚于美西今日的日期。";
        return;
      }
      editDates(false,nodes.range);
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
