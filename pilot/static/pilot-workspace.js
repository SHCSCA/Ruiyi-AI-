(() => {
  const view = document.body.dataset.pilotView;
  const originalHeader = document.querySelector("body > header");
  const main = document.querySelector("body > main");
  if (!view || !originalHeader || !main) return;
  if (view === "ask" && new URLSearchParams(location.search).get("panel") === "1") {
    document.body.classList.add("v5-ask-embed");
    return;
  }

  const links = {
    overview: ["/overview", "运营总览", "M3 5h7v7H3zm11 0h7v7h-7zM3 15h7v6H3zm11 0h7v6h-7z"],
    daily: ["/daily", "运营日报", "M5 5h14v16H5zM8 3v4m8-4v4M5 10h14"],
    ads: ["/asin-matrix", "广告与数据", "M4 21h4V9H4zm6 0h4V4h-4zm6 0h4V13h-4z"],
    rules: ["/rules", "业务口径与规则设定", "M6 3v18m6-18v18m6-18v18M3 8h6m0 8h6m0-5h6"],
    sync: ["/sync", "数仓同步与对账中心", "M4 7c0-3 16-3 16 0v10c0 3-16 3-16 0zm0 5c0 3 16 3 16 0m-16 5c0 3 16 3 16 0"],
  };
  const adsTabs = {
    matrix: ["/asin-matrix", "父子体归因与库存矩阵"],
    terms: ["/search-terms", "搜索词清洗观察池"],
    campaigns: ["/campaigns", "广告活动明细"],
  };
  const active = Object.hasOwn(adsTabs,view) ? "ads" : view;
  const icon = path => `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor"><path d="${path}" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  const navLink = (key) => {
    const [path, label, glyph] = links[key];
    return `<a class="v5-nav-link" href="${path}"${active === key ? ' aria-current="page"' : ""}>${icon(glyph)}${label}</a>`;
  };

  const frame = document.createElement("div");
  frame.className = "v5-frame";
  frame.innerHTML = `
    <button class="v5-scrim" type="button" aria-label="关闭导航" tabindex="-1" hidden></button>
    <aside id="v5-sidebar" class="v5-sidebar">
      <a class="v5-brand" href="/overview"><span aria-hidden="true">锐</span><span><strong>锐一 AI 广告工作台</strong><small>领星 + 西柚 V5</small></span></a>
      <nav aria-label="试点导航">
        <p>核心经营视图</p>${navLink("overview")}${navLink("daily")}${navLink("ads")}
        <p>口径与数据底座</p>${navLink("rules")}${navLink("sync")}
      </nav>
      <div class="v5-source-list"><span>领星 OpenAPI</span><span>西柚 MCP</span><small>美国站 · 美西业务日</small></div>
    </aside>
    <div class="v5-main">
      <header class="v5-topbar">
        <button class="v5-menu v5-button" type="button" aria-controls="v5-sidebar" aria-expanded="false" aria-label="打开导航">${icon("M4 6h16M4 12h16M4 18h16")}</button>
        <div class="v5-global"></div>
        <div class="v5-tools"><span data-pilot-volume></span><a class="v5-ask" href="/ask"><span aria-hidden="true">✦</span> AI 双核问数</a><span data-pilot-session></span></div>
      </header>
    </div>`;
  document.body.insertBefore(frame,originalHeader);
  const topbar = frame.querySelector(".v5-global");
  const heading = originalHeader.querySelector("h1") || document.createElement("h1");
  if (!heading.textContent) heading.textContent = document.title.split("·")[0].trim();
  const scope = main.querySelector("[data-pilot-scope]");
  if (scope) {
    heading.classList.add("v5-sr-only");
    topbar.append(heading,scope);
  } else {
    topbar.append(heading);
  }
  if (Object.hasOwn(adsTabs,view)) {
    const bars = document.createElement("div");
    bars.className = "v5-ads-bar";
    const tabs = document.createElement("nav");
    tabs.className = "v5-ad-tabs";
    tabs.setAttribute("aria-label","广告与数据");
    for (const [key,[url,label]] of Object.entries(adsTabs)) {
      const link = document.createElement("a");
      link.href = url;
      link.textContent = label;
      if (key === view) link.setAttribute("aria-current","page");
      tabs.append(link);
    }
    const dates = document.createElement("span");
    dates.dataset.pilotAdsWindow = "";
    bars.append(tabs,dates);
    main.prepend(bars);
  }
  frame.querySelector(".v5-main").append(main);
  originalHeader.remove();
  document.body.classList.add("v5-workspace");

  const menu = frame.querySelector(".v5-menu");
  const sidebar = frame.querySelector(".v5-sidebar");
  const scrim = frame.querySelector(".v5-scrim");
  function toggle(open) {
    menu.setAttribute("aria-expanded",String(open));
    sidebar.classList.toggle("is-open",open);
    scrim.hidden = !open;
    if (open) sidebar.querySelector("a").focus();
    else menu.focus();
  }
  menu.addEventListener("click",() => toggle(menu.getAttribute("aria-expanded") !== "true"));
  scrim.addEventListener("click",() => toggle(false));
  document.addEventListener("keydown",event => {
    if (event.key === "Escape" && sidebar.classList.contains("is-open")) toggle(false);
  });

  if (view === "ask") return;
  let drawer, askFrame;
  document.addEventListener("click",event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    const link = event.target.closest('a[href="/ask"],a[href^="/ask?"]');
    if (!link) return;
    event.preventDefault();
    const url = new URL(link.href);
    if (!url.searchParams.has("date_start") && link.classList.contains("v5-ask")) {
      const scope = window.PilotScope;
      const interval = scope?.window({closed:true});
      if (interval && scope.isClosed(interval.end_date)) {
        url.searchParams.set("date_start",interval.start_date);
        url.searchParams.set("date_end",interval.end_date);
      }
    }
    url.searchParams.set("panel","1");
    if (!drawer) {
      drawer = document.createElement("dialog");
      drawer.className = "v5-ask-drawer";
      drawer.setAttribute("aria-labelledby","v5-ask-title");
      drawer.innerHTML = `<div class="v5-ask-drawer-head">
        <div><strong id="v5-ask-title">✦ AI 双核问数</strong><small>领星 + 西柚</small></div>
        <button class="v5-button" type="button" autofocus aria-label="关闭双核问数">×</button>
        </div><iframe title="领星与西柚问数"></iframe>`;
      askFrame = drawer.querySelector("iframe");
      drawer.querySelector("button").addEventListener("click",() => drawer.close());
      drawer.addEventListener("click",event => {
        if (event.target === drawer && event.clientX < drawer.getBoundingClientRect().left) drawer.close();
      });
      document.body.append(drawer);
    }
    if (askFrame.src !== url.href) askFrame.src = url.href;
    if (!drawer.open) drawer.showModal();
  });
  window.addEventListener("message",event => {
    if (drawer?.open && event.origin === location.origin && event.source === askFrame.contentWindow &&
      event.data === "ruiyi-ask-close") drawer.close();
  });
})();
