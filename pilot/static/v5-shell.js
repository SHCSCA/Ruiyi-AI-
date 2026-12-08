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
  const modelTestMessages={connected:'测试通过，模型已返回有效响应。',rules_only:'当前选择只读规则，无需连通测试。',
    missing_key:'服务端尚未配置密钥。',invalid_config:'服务端模型名或接入地址无效。',unauthorized:'供应方拒绝密钥，请检查配置。',
    forbidden:'密钥无权限调用此模型。',billing_required:'供应方余额或账单有问题。',model_not_found:'供应方找不到此模型。',
    rate_limited:'供应方限流，请稍后再测。',connection_failed:'测试服连接供应方失败。',invalid_response:'模型返回格式异常。',
    provider_error:'供应方请求失败。'};
  function modelTestText(result) {
    return [result.model, modelTestMessages[result.status] || '连通测试未完成。'].filter(Boolean).join(' · ');
  }
  return {labels,windows,preset,time,modelTestText};
})();
