/* Filter chips and child-level ACOS verdicts for the PostgreSQL matrix. */
(() => {
  'use strict';
  function chipsForSelection({$,state,flat,matrixFilters,matrixLabels,pcButton,filterMatrix}) {
    const targetLabel=flat?'子体 ACOS 超目标':'含 ACOS 超目标子体';
    $('mxQuick').querySelector('[value=target]').textContent=targetLabel;
    $('mxQuick').value=state.alertFilter==='OVER_ACOS'?'target':matrixFilters.has_spend ?
      matrixFilters.ad_orders_max==='0'?'empty':'spend':'all';
    const chips=$('mxChips');
    chips.replaceChildren();
    const chip=(label,drop)=>chips.append(pcButton(label+' ×',()=>{drop();filterMatrix();},'mx-chip'));
    if (state.search.trim()) chip(state.search.trim(),()=>{state.search=$('asinSearchInput').value='';});
    if (state.alertFilter!=='ALL') chip(({OVER_ACOS:targetLabel,LOW_STOCK:'低库存',LOW_MARGIN:'低利润'})[state.alertFilter] || '预警条件',()=>{state.alertFilter='ALL';});
    for(const [k,v] of Object.entries(matrixFilters)) chip(matrixLabels[k]+(v===true?'':v),()=>{delete matrixFilters[k];});
    if(state.alertFilter==='OVER_ACOS'){
      const note=document.createElement('span');
      note.className='mx-target-basis';
      note.textContent=(flat?'仅显示超标子体。':'整组展示，展开查看超标子体。')+
        '按所选版本的 ACOS 与当前子体目标比较。未设目标、缺少比率或广告销售额为零时不判定。';
      chips.append(note);
    }
    chips.hidden=chips.childElementCount===0;
  }
  function acos(parent,child,actual,alertFilter,esc) {
    if(alertFilter!=='OVER_ACOS')return actual;
    // A family alert can include siblings with no comparable ratio or target.
    if(!child){
      const count=parent.children.filter(c=>c.over_target_acos===true).length;
      return count?actual+`<small class="mx-target-hit">${count} 款超目标</small>`:actual;
    }
    const hit=child.over_target_acos===true;
    const source=({override:'单品设置',mature:'成熟期规则'})[child.target_acos_source];
    const goal=child.effective_target_acos;
    const target=goal==null?'未设目标':'目标 '+esc(goal)+'%';
    const hint=source?'当前目标来源 · '+source:'当前子体目标';
    const label=hit?'超标 · ':child.over_target_acos==null&&goal!=null?'未判定 · ':'';
    return actual+`<small class="${hit?'mx-target-hit':'mx-target'}" title="${esc(hint)}">${label}${target}</small>`;
  }
  function traffic(item,esc) {
    const t=item.advertising?.traffic;
    const count=v=>v!=null&&/^-?\d+$/.test(String(v))?BigInt(v).toLocaleString('en-US'):'—';
    const rate=v=>v!=null&&/^-?\d+(?:\.\d+)?$/.test(String(v))?Number(v).toFixed(2)+'%':'—';
    const pair=(a,b)=>a+' / '+b;
    const status=[t?.source_note,t?.before_creation_days&&'创建前 '+t.before_creation_days+' 天',
      t?.missing_days&&'数据缺失 '+t.missing_days+' 天'].filter(Boolean);
    const warning=message=>message?'<small class="mx-warning">'+esc(message)+'</small>':'';
    const notes=[...new Set(Object.values(t?.warnings||{}))];
    return {
      traffic:pair(count(t?.sessions_total),count(t?.page_views_total))+warning(status.join(' · ')),
      conversion:pair(rate(t?.cvr),rate(t?.volume_cvr))+warning(notes.join(' · ')),
      natural:pair(count(t?.natural_orders),rate(t?.natural_share)),
      ...(t?{dos:pair(count(item.fba_available),esc(t.available_days??'—'))}:{})
    };
  }
  window.PilotMatrixTargets=Object.freeze({chipsForSelection,acos,traffic});
})();
