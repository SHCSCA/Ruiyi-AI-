/* Pacific dates are supplied by the server. Both workbench pages share these windows. */
const V5Shell = (() => {
  const labels = {today:'今日', yesterday:'昨日','7d':'近7天','30d':'近30天',this_month:'本月',last_month:'上月', this_year:'今年',annual:'近一年',custom:'自定义'};
  function offset(day, count) {
    const date = new Date(day+'T00:00:00Z');
    date.setUTCDate(date.getUTCDate()+count);
    return date.toISOString().slice(0,10);
  }
  function windows(first,today,closed) {
    const month=today.slice(0,7)+'-01', prev=offset(month,-1), yesterday=offset(today,-1);
    const last=closed || yesterday;
    return {today:[today,today], yesterday:[yesterday,yesterday], '7d':[offset(last,-6),last],
      '30d':[offset(last,-29),last], this_month:[month,today],last_month:[prev.slice(0,7)+'-01',prev],
      this_year:[today.slice(0,4)+'-01-01',today],annual:[first,today]};
  }
  function preset(windows, start, end, preferred) {
    const matches=key=>windows[key]?.[0]===start && windows[key][1]===end;
    return preferred==='custom' || matches(preferred) ? preferred : Object.keys(windows).find(matches) || 'custom';
  }
  function time(stamp) {
    if (!stamp) return '—';
    return new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(stamp)).replace(',','');
  }
  return {labels,windows,preset,time};
})();
