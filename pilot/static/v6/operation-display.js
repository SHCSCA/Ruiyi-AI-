/* Display verified OpenAPI pairs only. The source ledger remains complete for
   field inspection, source filters and the existing two-column audit export. */
(() => {
  'use strict';
  function proofs(n) {
    if (!Object.hasOwn(n, 'bid_folds')) return n.bid_comparisons;
    if (!Number.isSafeInteger(n.release_id) || !Array.isArray(n.bid_folds) ||
        n.display_event_count !== n.unique_events - n.bid_folds.length ||
        n.items.some(e => e.release_id !== undefined && e.release_id !== n.release_id) ||
        !n.bid_folds.every(pair => pair.release_id === n.release_id && pair.is_dedup_folded === true &&
          pair.raw_log_count === 2 && pair.label === '含 2 条领星原始日志')) {
      throw new Error('invalid_bid_display');
    }
    return n.bid_folds;
  }

  function before(pair, web, history, normalize) {
    const convert = x => x === null ? null : normalize(x);
    const a = convert(web.before), b = convert(history.before);
    const price = normalize(web.after);
    if (a === price || b === price) return false;
    if (pair.before_state === 'different') return pair.is_dedup_folded === true && a !== b;
    if (a !== b) return false;
    return pair.before_state === (a === null ? 'missing' : 'matched');
  }

  function collapse(n, rows, pairs) {
    if (!n.bid_folds || !pairs?.length) return rows;
    // Called after the source, date, object and free-text filters and before
    // pagination. A partial pair must never bring a hidden row back into view.
    const web = new Map(pairs.map(p => [p.w.event_id, p]));
    const history = new Set(pairs.map(p => p.h.event_id));
    return rows.filter(row => !history.has(row.event.event_id)).map(row => {
      const fold = web.get(row.event.event_id);
      return fold ? {...row, fold} : row;
    });
  }

  function annotate(node, fold, sub) {
    if (!fold) return node;
    node.setAttribute('data-is-dedup-folded','true');
    node.setAttribute('data-raw-log-count','2');
    const summary = node.querySelector('.exe-action');
    summary.append(sub('含 2 条领星原始日志'));
    const peer = fold.h;
    node.querySelector('.exe-details').append(
      sub('历史记录 · 美西 ',peer.occurred_at.replace('T',' '),' · 第 ',String(peer.page),' 页第 ',String(peer.row),' 行'),
      sub('历史原值（USD） ',peer.before??'前值未返回',' → ',peer.after,' · 标识 ',peer.event_id),
      sub(fold.different?'两条前值不一致，分别保留。':'两条原件均保留，实际执行次数待核。'));
    return node;
  }

  function wallProof(part, day, sub) {
    if (part.dst_ambiguous !== true || part.part !== 'campaigns' || part.status !== 'unverified') return null;
    const rows = part.unsequenced;
    if (!Array.isArray(rows) || !rows.length || rows.length > 6 ||
        !rows.every(r => r.day === day && r.dst_ambiguous === true && r.occurred_at === null &&
          typeof r.local_time === 'string' && r.local_time.startsWith(day+' ') && /^01:[0-5]\d:[0-5]\d(?:\.\d{1,6})?$/.test(r.local_time.slice(11)) &&
          Number.isSafeInteger(r.page) && r.page > 0 && Number.isSafeInteger(r.row) && r.row > 0)) return null;
    return sub('美西时钟回拨，缺少时区偏移。以下按原件位置列示，不确定先后。', ...rows.map(r =>
      sub(r.local_time,' · 第 ',String(r.page),' 页第 ',String(r.row),' 行')));
  }

  window.PilotOperationDisplay = Object.freeze({proofs, before, collapse, annotate, wallProof});
})();
