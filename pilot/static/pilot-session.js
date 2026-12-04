(() => {
  const originalFetch = window.fetch.bind(window);
  let redirecting = false;
  function returnToLogin() {
    if (redirecting) return;
    redirecting = true;
    const next = location.pathname + location.search;
    location.replace("/login?" + new URLSearchParams({next}));
  }
  window.fetch = async (...args) => {
    const response = await originalFetch(...args);
    if (response.status === 401 && response.url.startsWith(location.origin + "/api/")) returnToLogin();
    return response;
  };

  const style = document.createElement("style");
  style.textContent = `
    html[data-pilot-role="viewer"] [data-pilot-role-min],
    html[data-pilot-role="operator"] [data-pilot-role-min="admin"]{display:none!important}
    .pilot-session{display:flex;align-items:center;gap:8px;color:#e0eee8;font-size:.84rem;flex-wrap:wrap}
    .pilot-session button{min-height:29px;padding:3px 8px;color:#edf7f1;background:transparent;
      border:1px solid #a3bfb6;border-radius:5px;font:inherit;cursor:pointer}
    .pilot-session button:disabled{opacity:.65}
  `;
  document.head.append(style);
  const roles = {viewer:"只读",operator:"运营",admin:"管理员"};

  function render(user) {
    document.documentElement.dataset.pilotRole = user.role;
    const nav = document.querySelector("[data-pilot-session]") ||
      document.querySelector('nav[aria-label="试点导航"], header nav, header');
    if (!nav) return;
    const slot = document.createElement("span");
    slot.className = "pilot-session";
    const account = document.createElement("span");
    account.textContent = `${user.user_id} · ${roles[user.role]}`;
    const logout = document.createElement("button");
    logout.type = "button";
    logout.textContent = "退出";
    logout.addEventListener("click",async () => {
      logout.disabled = true;
      try {
        const response = await fetch("/api/v1/auth/logout",{method:"POST",cache:"no-store"});
        if (!response.ok) throw Error();
        returnToLogin();
      } catch {
        logout.textContent = "重试退出";
        logout.disabled = false;
      }
    });
    slot.append(account,logout);
    nav.append(slot);
  }

  const ready = fetch("/api/v1/auth/me",{cache:"no-store"}).then(async response => {
    if (!response.ok) return null;
    const {data} = await response.json();
    if (data.enabled && data.user) render(data.user);
    return data.user;
  }).catch(() => null);
  window.PilotSession = Object.freeze({ready});
})();
