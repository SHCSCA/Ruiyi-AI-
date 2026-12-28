/* Display only verified missing periods or held archive states. No inferred values. */
(() => {
  'use strict';
  const label = {products:'推广商品归属',campaign:'活动',group:'广告组',keywords:'关键词',targets:'商品定向'};
  function archive(node, reply) {
    const records = reply.archived_exceptions;
    if (!records?.length) return;
    const notes = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = '历史日报待核/字段不全 · '+records.length+' 份';
    notes.append(summary);
    for (const item of records) {
      if (!['sp','brand'].includes(item.feed) || item.usable_for_totals !== false ||
          !['held_conflict','held_incomplete'].includes(item.status) ||
          !reply.days.some(row=>row.day===item.day)) return;
      const row = document.createElement('p');
      const reason = item.status==='held_conflict'?'活动和广告组汇总冲突':'必要字段未返回';
      row.textContent = item.day+' · '+(item.feed==='brand'?'品牌推广':'SP')+' · '+reason+'。历史原件不计入金额。';
      notes.append(row);
    }
    notes.className = 'ch-notice';
    node.prepend(notes);
  }
  function missing(data) {
    if (!data.snapshot_gaps?.length) return '';
    const fmt = iso=>iso.slice(11,16)+(iso.slice(11,13)==='01'?' '+iso.slice(-6):'');
    const lines = data.snapshot_gaps.map(({start,end,layers,hours})=>{
      if (!Array.isArray(layers)||!layers.length||!layers.every(k=>Object.hasOwn(label,k))||
          !Number.isSafeInteger(hours)||hours<=0||!data.slots.some(s=>s.start===start)||
          Date.parse(end)-Date.parse(start)!==hours*3600000||Date.parse(end)>Date.parse(data.published_at)) return '';
      const names=layers.includes('products')?'推广商品归属未核实':layers.map(k=>label[k]).join('、')+'快照缺失';
      return fmt(start)+' 至 '+fmt(end)+'（'+hours+' 小时）'+names;
    }).filter(Boolean);
    return lines.length?'美西时间，截止时刻不含在内。'+lines.join('，')+'。':'';
  }
  window.PilotEvidenceNotes=Object.freeze({archive,missing});
})();
