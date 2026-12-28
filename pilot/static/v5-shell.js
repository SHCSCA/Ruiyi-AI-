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
    const pg = typeof document !== 'undefined' && document.documentElement?.hasAttribute?.('data-v6-pg');
    return {today:[today,today], yesterday:[yesterday,yesterday], '7d':[offset(last,-6),last],
      '30d':[offset(last,-29),last], this_month:[month,today],last_month:[prev.slice(0,7)+'-01',prev],
      this_year:[today.slice(0,4)+'-01-01',today],annual:pg?[offset(last,-364),last]:[first,today]};
  }
  function preset(windows, start, end, preferred) {
    const matches=key=>windows[key]?.[0]===start && windows[key][1]===end;
    return preferred==='custom' || matches(preferred) ? preferred : Object.keys(windows).find(matches) || 'custom';
  }
  const zone = 'America/Los_Angeles';
  const captureFormat = new Intl.DateTimeFormat('en-US', {timeZone:zone, month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hourCycle:'h23'});
  const clockFormat = new Intl.DateTimeFormat('sv-SE', {timeZone:zone, year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'});
  function pacificDay(stamp) {
    const epoch=Date.parse(stamp);
    return Number.isFinite(epoch) && /(?:Z|[+-]\d{2}:\d{2})$/.test(stamp)
      ? clockFormat.format(epoch).slice(0,10) : null;
  }
  function time(stamp) {
    const value = Date.parse(stamp);
    return Number.isFinite(value) ? captureFormat.format(value).replace(',', '') : '—';
  }
  let clockTimer;
  function syncClock(stamp, {onDay, onResume} = {}) {
    const target = document.getElementById('sidebarPacificClock'), epoch = Date.parse(stamp);
    if (!target || !Number.isFinite(epoch)) return;
    const received = performance.now();
    let previousDay, previousTick = Date.now();
    clearTimeout(clockTimer);
    function tick() {
      const now = epoch + performance.now() - received;
      const label = clockFormat.format(now), day = label.slice(0,10);
      const wall = Date.now();
      // Some browsers pause the monotonic clock during sleep. Local wall time
      // can request a new server sample, but never determines a business date.
      const resumed = wall - previousTick > 90000;
      const rolled = previousDay && day !== previousDay;
      previousTick = wall;
      previousDay = day;
      target.textContent = '美西时间 ' + label;
      clockTimer = setTimeout(tick, 1000 - now % 1000);
      if (rolled) onDay?.(day);
      if (resumed) onResume?.();
    }
    tick();
  }
  const modelTestMessages={connected:'测试通过，模型已返回有效响应。',rules_only:'当前选择只读规则，无需连通测试。',
    missing_key:'服务端尚未配置密钥。',invalid_config:'服务端模型名或接入地址无效。',unauthorized:'供应方拒绝密钥，请检查配置。',
    forbidden:'密钥无权限调用此模型。',billing_required:'供应方余额或账单有问题。',model_not_found:'供应方找不到此模型。',
    rate_limited:'供应方限流，请稍后再测。',connection_failed:'测试服连接供应方失败。',invalid_response:'模型返回格式异常。',
    provider_error:'供应方请求失败。'};
  function modelTestText(result) {
    return [result.model, modelTestMessages[result.status] || '连通测试未完成。'].filter(Boolean).join(' · ');
  }
  function modelKeyControls(host, onSaved) {
    host.innerHTML='<label class="block" for="modelKeyInput">模型 API Key</label><div class="flex gap-2"><input id="modelKeyInput" type="password" autocomplete="new-password" maxlength="512" spellcheck="false" placeholder="粘贴 API Key"><button type="button">保存密钥</button></div><p role="status" aria-live="polite"></p>';
    const input=host.querySelector('input'), button=host.querySelector('button'), output=host.querySelector('[role=status]');
    let active, inFlight=false;
    async function save() {
      if(inFlight || !active || !input.value.trim()) return;
      const target=active, key=input.value.trim();
      input.value='';input.disabled=button.disabled=inFlight=true;
      output.textContent='正在保存密钥…';
      try {
        const params=new URLSearchParams({store_id:target.store});
        const response=await fetch('/api/v1/rules/model-key?'+params,{method:'PUT',cache:'no-store',
          headers:{'Content-Type':'application/json'},body:JSON.stringify({provider:target.provider,key})});
        const data=await response.json();
        if(!response.ok || data.status!=='saved') throw Error(typeof data.detail==='string'?data.detail:'保存密钥失败');
        output.textContent='密钥已保存。可点击「测试连通性」。';
        onSaved(data);
      } catch(error){output.textContent=error.message;}
      finally {input.disabled=inFlight=false;button.disabled=true;}
    }
    button.disabled=true;
    input.addEventListener('input',()=>{button.disabled=inFlight || !input.value.trim();});
    input.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();save();}});
    button.addEventListener('click',save);
    return (data, isAdmin)=>{
      const provider=data.ai_runtime.model_provider;
      host.hidden=!isAdmin || !data.model_key_storage_ready || !['deepseek','openai'].includes(provider);
      active=host.hidden ? null : {provider,store:data.store_id};
      host.querySelector('label').textContent=(provider==='deepseek'?'DeepSeek':'OpenAI')+' API Key';
      input.placeholder=data.ai_runtime.provider_key_configured?'已配置 · 输入新密钥可替换':'粘贴 API Key';
    };
  }
  return {labels,windows,preset,time,syncClock,pacificDay,modelTestText,modelKeyControls};
})();
