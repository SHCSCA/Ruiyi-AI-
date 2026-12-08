/* Authenticated actions used by the live product directory. */
const ProductOperations = (() => {
  const config = JSON.parse(document.getElementById('reviewData').textContent);
  const dates = {start_date:config.start, end_date:config.end};
  const end = config.closed && config.closed < config.end ? config.closed : config.end;
  const scope = new URLSearchParams({store_id:'GOTONOVO-US'});
  const rankScope = new URLSearchParams({...Object.fromEntries(scope), start_date:end, end_date:end});
  const reason = { listing_inactive:'该款已停售', keywords_pending:'请先添加并保存核心词',
    range_unavailable:'所选日尚无闭合报表', PENDING_CONFIGURATION:'西柚连接尚未配置',
    history_unavailable:'坑位历史暂不可读', profile_storage_pending:'单品档案存储尚未就绪' };
  async function request(path, method='GET', body) {
    const res = await fetch(path, {method, credentials:'same-origin', cache:'no-store',
      headers:body?{'Content-Type':'application/json'}:{}, body:body?JSON.stringify(body):undefined});
    if(res.status===401 || res.redirected) throw Error('登录已过期，请重新登录');
    if(res.status===403) throw Error('当前账号没有此操作权限');
    const result = await res.json();
    if(!res.ok) throw Error(typeof result.detail==='string'?result.detail:reason[result.status]||'操作未完成，请重试');
    return result;
  }
  function action(path, term, extra={}) {
    return request('/api/v1/products/'+path,'POST',{...dates,term,...extra});
  }
  const asinUrl = (id,operation,query) => '/api/v1/asins/'+encodeURIComponent(id)+'/'+operation+'?'+query;
  function save(id, words) {return request(asinUrl(id,'profile',scope),'PATCH',{rank_keywords:words});}
  async function ranks(id, refresh=false) {
    if(config.start>end) throw Error('请选一个已结束的美西业务日查询坑位');
    const response = await request(asinUrl(id,refresh?'refresh-ranks':'detail',rankScope),refresh?'POST':'GET');
    if(!['ready','OK','PARTIAL','NO_DATA','EMPTY'].includes(response.status)) throw Error(reason[response.status]||'西柚未返回可用结果，可重试');
    return response;
  }
  return {save,ranks,heat:id=>action('term-heat',id),review:(id,reviewed)=>action('term-review',id,{reviewed})};
})();
