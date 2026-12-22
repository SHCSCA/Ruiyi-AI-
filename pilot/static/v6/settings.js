/* PG keeps store thresholds. The read-only question drawer does not use a model provider. */
(() => {
  'use strict';
  if (!document.documentElement.hasAttribute('data-v6-pg')) return;

  function prepare() {
    const panel = document.getElementById('tab-rules');
    if (!panel || panel.dataset.pgSettings) return;
    panel.dataset.pgSettings = 'true';
    const title = panel.querySelector('h2');
    const grid = panel.querySelector('.grid');
    const save = panel.querySelector('button[onclick="saveRules()"]');
    const category = panel.querySelector('#ruleCategoryTitle');

    // Preserve the legacy adapter's nodes and their stored value. No editing,
    // model-key control or connectivity test is exposed in PG mode.
    const model = panel.querySelector('#ruleAIProvider')?.closest('[data-pilot-only]');
    if (model) {
      model.hidden = true;
      model.inert = true;
      model.style.setProperty('display', 'none', 'important');
      model.setAttribute('aria-hidden', 'true');
    }

    if (title) {
      title.textContent = '店铺运营规则';
      const note = title.nextElementSibling;
      if (note) note.textContent = '规则按店铺保存，独立于当前查看的数据版本。经营问数只读，不会执行广告操作。';
    }
    function explain(id, heading, description) {
      const card = panel.querySelector('#' + id)?.closest('.rounded-xl');
      const label = card?.querySelector('h3');
      if (!label) return;
      label.textContent = heading;
      if (label.nextElementSibling) label.nextElementSibling.textContent = description;
    }
    explain('ruleClickWaste', '搜索词复核阈值', '保留点击、订单、ACOS 和 ABA 阈值。缺少排名数据时无法核对 ABA 保护条件。');
    explain('ruleDosWarn', '库存可售天数阈值', '可保存库存预警配置。当前版本未提供库存巡检结果。');
    explain('ruleTargetAcosMature', '目标 ACOS 与利润底线', '可配置成熟期目标 ACOS。利润底线待结算数据可用后再核对。');

    if (!grid || !category || !save) return;
    const loading = document.createElement('div');
    loading.className = 'text-xs text-slate-500';
    loading.setAttribute('role', 'status');
    loading.textContent = '等待读取当前店铺规则。';
    const retry = document.createElement('button');
    retry.type = 'button';
    retry.className = 'text-blue-600 font-semibold';
    retry.textContent = '重新读取';
    retry.addEventListener('click', () => window.PilotV5?.loadActive());
    loading.append(retry);
    grid.before(loading);

    // Do not show sample HTML values before paintRules has accepted a server response.
    function setReady(ready) {
      loading.hidden = ready;
      for (const node of [grid, save]) {
        node.hidden = !ready;
        if (ready) node.style.removeProperty('display');
        else node.style.setProperty('display', 'none', 'important');
      }
    }
    setReady(category.textContent.trim() === '当前店铺商品品类');
    new MutationObserver(() => setReady(true)).observe(category, {childList: true});
    window.addEventListener('pilot-v6-context', event => {
      if (event.detail?.view === 'rules') setReady(false);
    });
  }

  if (document.getElementById('tab-rules')) prepare();
  else document.addEventListener('DOMContentLoaded', prepare, {once: true});
})();
