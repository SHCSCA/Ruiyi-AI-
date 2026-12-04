(() => {
  const endpoint = "/api/v1/user/preferences/columns";
  const labels = {
    fba:"FBA 可售",inbound:"FBA 在途",dos:"可售天数",profit:"领星结算毛利润",
    spend:"广告花费",sales:"归因销售额",vol:"首选数量口径",volumeAlt:"另一数量口径",
    clicks:"广告点击",cpc:"CPC",cvr:"广告 CVR",parentAcos:"归因与统筹 ACOS",directAcos:"直接 ACOS",
    tacos:"TACOS",orderValue:"广告客单价",reserve:"预计退货预提"
  };
  const keys = Object.keys(labels);
  const defaults = keys.filter(key => !["clicks","cpc"].includes(key));
  const fieldset = document.getElementById("column-options");
  const note = document.getElementById("columns-note");
  const restore = document.getElementById("columns-defaults");
  const selectAll = document.getElementById("columns-all");
  const retry = document.getElementById("columns-retry");
  let state = null;
  let profitAvailable = false;
  const financial = new Set(["profit", "reserve"]);
  const inputs = new Map();

  for (const key of keys) {
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = key;
    label.append(box,document.createTextNode(labels[key]));
    fieldset.append(label);
    inputs.set(key,box);
    box.addEventListener("change",() => {
      if (!state) return;
      change(state, Array.from(inputs).filter(([,node]) => node.checked).map(([name]) => name));
    });
  }

  function normalize(value) {
    if (!Array.isArray(value) || value.some(key => !keys.includes(key))) return null;
    const selected = new Set(value);
    return keys.filter(key => selected.has(key));
  }

  function cacheKey(user,store) {
    return "ruiyi.matrix.columns.v1:" + JSON.stringify([user,store]);
  }

  function cached(key) {
    try { return normalize(JSON.parse(localStorage.getItem(key))); } catch { return null; }
  }

  function remember(key,columns) {
    try { localStorage.setItem(key,JSON.stringify(columns)); } catch {}
  }

  function apply() {
    const selected = new Set(state?.columns || defaults);
    for (const node of document.querySelectorAll("#families [data-column]")) {
      const key = node.dataset.column;
      node.hidden = !selected.has(key) || (!profitAvailable && financial.has(key));
    }
    for (const [key,box] of inputs) {
      box.checked = selected.has(key);
      box.parentElement.hidden = !profitAvailable && financial.has(key);
    }
  }

  function show(message, canRetry = false) {
    note.textContent = message;
    retry.hidden = !canRetry;
    retry.disabled = state?.saving === true;
  }

  function accept(current, body, response, {replace = true} = {}) {
    const columns = normalize(body?.data?.columns);
    if (!columns || body.data.store_id !== current.store) throw Error("列设置响应无效。");
    const version = response.headers.get("ETag");
    if (!version || !/^"\d+"$/.test(version)) throw Error("列设置版本有误。");
    current.version = version;
    current.defaults = normalize(body.data.default_columns) || defaults;
    remember(current.key,columns);
    if (replace) current.columns = columns;
  }

  async function load(current, preserveDraft = false) {
    try {
      const response = await fetch(current.url,{cache:"no-store"});
      if (!response.ok) throw Error();
      accept(current,await response.json(),response,{replace:!preserveDraft});
      if (state === current) show("列设置已与当前账号同步。");
    } catch {
      if (state === current) show("暂时无法同步，当前页可调整显示。");
    } finally {
      if (state === current) apply();
    }
  }

  async function useStore(store) {
    const user = await PilotSession.ready;
    const key = user && store ? cacheKey(user.user_id,store) : null;
    if (state?.store === store && state.key === key) return state.ready;
    const current = {store,key,columns:key ? (cached(key) || defaults) : defaults,
      defaults,version:null,saving:false,dirty:false,url:key ? endpoint + "?" + new URLSearchParams({store_id:store}) : ""};
    state = current;
    document.getElementById("column-settings").hidden = false;
    fieldset.disabled = restore.disabled = selectAll.disabled = !store || Boolean(key);
    apply();
    if (!store) {
      show("试点店铺发布后可设置。");
      return;
    }
    if (!key) {
      show("当前页面的列设置可临时调整。");
      return;
    }
    show("读取账号列设置…");
    current.ready = load(current).finally(() => {
      if (state === current) fieldset.disabled = restore.disabled = selectAll.disabled = false;
    });
    return current.ready;
  }

  function change(current, columns) {
    current.columns = columns;
    apply();
    if (!current.key) return;
    current.dirty = true;
    void save(current);
  }

  async function save(current) {
    if (current.saving) return;
    current.saving = true;
    if (state === current) show("正在保存列设置…");
    try {
      if (!current.version) await load(current,true);
      if (!current.version) throw Error("暂时无法保存，修改已显示在当前页。");
      while (state === current && current.dirty) {
        const submitted = current.columns;
        current.dirty = false;
        const response = await fetch(current.url,{method:"PUT",cache:"no-store",
          headers:{"Content-Type":"application/json","If-Match":current.version},body:JSON.stringify(submitted)});
        const body = await response.json();
        if (response.status === 412) {
          accept(current,body,response,{replace:false});
          throw Error("其他页面已更新列设置。再次保存会应用当前勾选。");
        }
        if (!response.ok) throw Error("暂时无法保存，修改已显示在当前页。");
        accept(current,body,response,{replace:!current.dirty});
      }
      if (state === current) {apply();show("列设置已保存。");}
    } catch (error) {
      current.dirty = true;
      current.saving = false;
      if (state === current) show(error instanceof TypeError ? "暂时无法保存，修改已显示在当前页。" : error.message,true);
    } finally {
      current.saving = false;
    }
  }

  restore.addEventListener("click",() => {if (state) change(state,state.defaults);});
  selectAll.addEventListener("click",() => {
    if (state) change(state,keys.filter(key => profitAvailable || !financial.has(key)));
  });
  retry.addEventListener("click",() => {if (state) void save(state);});
  function setProfitAvailable(available) {
    profitAvailable = available;
    apply();
  }

  window.MatrixColumns = Object.freeze({useStore,apply,setProfitAvailable});
})();
