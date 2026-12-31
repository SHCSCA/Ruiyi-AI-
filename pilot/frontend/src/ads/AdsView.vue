<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import { usePageAlerts } from '../alerts/markers'
import AlertChip from '../alerts/AlertChip.vue'
import { can } from '../api'
import { useOps, type Entity } from '../ops/context'
import { isBrand } from '../ops/adLabels'
import EntityPicker from '../ops/EntityPicker.vue'
import StateFeedback from '../components/StateFeedback.vue'
import { adName, args, emptyFilters, label, productParams, setProduct, sortBy, usd,
         type Campaign, type CampaignGroup, type Detail } from './model'
import { useRows } from './query'
import { useRowCollapse } from './rowCollapse'
import Pager from './Pager.vue'
import FilterBar from './FilterBar.vue'
import AdMetrics from './AdMetrics.vue'
import CampaignLead from './CampaignLead.vue'
import CampaignProduct from './CampaignProduct.vue'
import SortHead from './SortHead.vue'
import InfoTip from '../components/InfoTip.vue'
const Drawer = defineAsyncComponent(()=>import('./CampaignDrawer.vue'))
const ops=useOps()
const filters=ref({...emptyFilters(),ad_type:ops.selection.ad_type||''})
const expanded=ref(new Set<string>())
const {closing,collapse,cancel}=useRowCollapse()
const editing=ref(false)
const detail=ref<Detail>()
const fromAlert=!!ops.selection.fromIncident
const groupChoice=ref('')
function inspectChoice(c:Campaign){
  const group = c.groups.find(g=>g.group_id===groupChoice.value && hasBreakdown(c,g))
  if(group)inspect(c,group,true)
}
const locate=ref(!!(ops.selection.campaign_id && (ops.selection.group_id||fromAlert)))
let located=false
const focused=ref('')
const product=computed(()=>ops.selection.child_asin || ops.selection.parent_asin)
const params=computed(()=>({
  ...args(filters.value,ops.range,ops.selection),
  ad_type:filters.value.ad_type || 'ALL',
  locate_campaign:locate.value?ops.selection.campaign_id:undefined,
  locate_group:locate.value?ops.selection.group_id:undefined,
}))
const {data,source,busy,issue,denied,current,load,save,downloading,error,exporting,go,selectAfterLocate,stopDownload} =
  useRows<Campaign>(computed(()=>'campaigns'),params)
const hasFilters = computed(()=>Boolean(product.value || filters.value.search || filters.value.ad_type ||
  filters.value.method || filters.value.status || filters.value.budget_tool || filters.value.quick || Object.keys(filters.value.metrics).length))
const locked=computed(()=>!current.value||editing.value||downloading.value)
const noTarget=ref(false)
const markerKey=(c:Campaign)=>({campaign_id:c.campaign_id,ad_type:c.ad_type||'SP'})
const {marker}=usePageAlerts('ads',()=>data.value?.items.map(markerKey)??[],()=>current.value)
function campaignKey(c:Campaign){return c.ad_type+'-'+c.campaign_id}
function groupKey(c:Campaign,g:CampaignGroup){return campaignKey(c)+'-'+g.group_id}
function expandable(c:Campaign) {
  return (c.ad_type==='SP'||c.ad_type==='SD') && !!c.groups?.length
}
function statusTip(day?:string|null){
  return day?'最新已核准配置 · '+day:'按最新已核准的配置展示'
}
function firstReport(c:Campaign){
  if(c.ad_type!=='SP'||c.has_activity===false)return
  return c.groups?.find(group=>group.has_activity!==false)
}
function hasBreakdown(c:Campaign,g:CampaignGroup){
  return c.ad_type==='SP' && c.has_activity!==false && g.has_activity!==false
}
function canOpenTimeline(c:Campaign){
  return can('ads:read') && (c.ad_type==='SP'||!!c.has_timeline)
}
function toggle(id:string) {
  if(closing.value.has(id))cancel(id)
  else if(expanded.value.has(id))collapse(id,()=>expanded.value.delete(id))
  else expanded.value.add(id)
}
function campaignTitle(c:Campaign) {
  const match=c.ad_type==='SP' && c.campaign_id===ops.selection.campaign_id
  return adName(c.name,c.campaign_id,'广告活动',match?ops.selection.campaign_name:undefined)
}
function groupTitle(g:CampaignGroup) {
  const match=g.campaign_id===ops.selection.campaign_id && g.group_id===ops.selection.group_id
  return adName(g.name,g.group_id,'广告组',match?ops.selection.group_name:undefined)
}
function pick(item:Entity|null) {
  locate.value=false
  if(item?.child_asin && isBrand(filters.value.ad_type))filters.value.ad_type=''
  ops.selection={...setProduct(item),ad_type:filters.value.ad_type||undefined}
}
function sort(field:string) { filters.value=sortBy(filters.value,field) }
function reset() {
  filters.value=emptyFilters()
  if (product.value || locate.value) pick(null)
}
function jump(c:Campaign,g:CampaignGroup) {
  if(locked.value||!hasBreakdown(c,g)||!can('terms:read'))return
  ops.navigate('terms',{...productParams(ops.selection),campaign_id:c.campaign_id,
    campaign_name:campaignTitle(c),group_id:g.group_id,group_name:groupTitle(g)})
}
function inspect(c:Campaign,g?:CampaignGroup,history=false) {
  if (locked.value || !can('ads:read')) return
  const byGroup=!!g && hasBreakdown(c,g)
  if(!byGroup && !canOpenTimeline(c))return
  detail.value={...productParams(ops.selection),campaign_id:c.campaign_id,
    ad_type:c.ad_type,has_timeline:c.has_timeline,portfolio_name:c.portfolio_name,
    group_id:byGroup?g?.group_id:undefined,group:byGroup&&g?groupTitle(g):undefined,
    name:campaignTitle(c),
    day:history?ops.selection.day:g?.last_day||c.last_day,
    tab:!byGroup||(history&&c.has_timeline!==false)?'timeline':undefined}
}
function setLock(value:boolean) {
  editing.value=value
  if (value) stopDownload()
}
function paginate(n:number,size:number) {
  if (locked.value) return
  if (locate.value) {
    // Navigation after locating a group must leave the locate mode; keep the requested page.
    const pin=data.value?.query_id
    locate.value=false
    selectAfterLocate(n,size,pin)
  } else go(n,size)
}
watch([()=>ops.range.start_date,()=>ops.range.end_date,()=>ops.range.category],()=>{ locate.value=false })
watch(filters,()=>{ locate.value=false })
watch(()=>filters.value.ad_type,value=>{
  if(value && value!=='SP')ops.selection={...productParams(ops.selection),ad_type:value}
  else ops.selection.ad_type=value||undefined
})
watch(source,()=>{ focused.value='';noTarget.value=false })
watch(data,async result=>{
  if (!result) return
  expanded.value=new Set(result.items.filter(expandable).map(campaignKey).filter(id=>expanded.value.has(id)))
  if (!locate.value) return
  const c=result.items.find(row=>row.ad_type===(ops.selection.ad_type||'SP')&&row.campaign_id===ops.selection.campaign_id)
  if(c&&fromAlert&&!ops.selection.group_id){
    focused.value=campaignKey(c)
    if(located)return
    located=true
    if(expandable(c))expanded.value.add(campaignKey(c))
    await nextTick()
    if(!current.value||!locate.value)return
    const el=document.getElementById('campaign-'+focused.value)
    el?.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'})
    el?.focus({preventScroll:true})
    if(!ops.selection.incidentId&&canOpenTimeline(c)&&(c.ad_type!=='SP'||ops.selection.budgetTimeline))inspect(c,undefined,true)
    return
  }
  const g=c?.groups.find(row=>row.group_id===ops.selection.group_id)
  if (!c || !g) { noTarget.value=true; return }
  focused.value=groupKey(c,g)
  if(located)return
  located=true
  expanded.value.add(campaignKey(c))
  await nextTick()
  if (!current.value || !locate.value) return
  const el=document.getElementById('group-'+focused.value)
  el?.scrollIntoView({block:'center',inline:'nearest',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'})
  el?.focus({preventScroll:true})
  if (!ops.selection.incidentId&&ops.selection.focus==='timeline'&&c.has_timeline!==false) inspect(c,g,true)
})
</script>

<template>
  <div class="stack">
    <div class="panel-head">
      <div>
        <h1>广告活动与分时</h1>
        <p>按所选日期统计表现，状态和预算取最新已核准配置
          <InfoTip text="多款商品共用广告组时，展示整组数据。品牌广告与品牌视频按整活动统计，只在父体或全部商品范围展示。"/>
        </p>
      </div>
      <div class="toolbar">
        <EntityPicker kind="product" label="产品" :value="product" @pick="pick"/>
        <span class="muted">›</span><strong>广告活动{{ data ? '（'+data.total+'）':'' }}</strong>
      </div>
    </div>
    <section class="panel stack">
      <FilterBar v-model="filters" :exportable="exporting" :downloading="downloading" :error="error"
          :scope-active="!!product || locate" :child-only="!!ops.selection.child_asin"
          @save="save('广告活动')" @editing="setLock" @reset="reset"/>
      <div v-if="locate&&fromAlert" class="notice toolbar" :class="{warning:noTarget}">
        {{noTarget?'当前范围内未找到对应记录。':!focused?'正在定位广告活动…':ops.selection.group_id?'已定位至对应广告组。':'已定位至对应广告活动。'}}
        <template v-for="c in data?.items" :key="campaignKey(c)">
          <template v-if="focused===campaignKey(c)&&c.ad_type==='SP'">
            <span v-if="!c.groups.some(g=>hasBreakdown(c,g))">所选日期暂无可核对的广告组。</span>
            <template v-else>
              <select v-model="groupChoice" class="crumb" :disabled="locked" aria-label="选择要查看的广告组">
                <option value="">请选择要查看的广告组</option>
                <option v-for="group in c.groups.filter(g=>hasBreakdown(c,g))" :key="group.group_id"
                        :value="group.group_id">{{groupTitle(group)}}</option>
              </select>
              <button class="btn sm" :disabled="locked||!groupChoice" @click="inspectChoice(c)">查看广告组 ›</button>
            </template>
          </template>
        </template>
        <button class="btn sm" @click="locate=false">取消定位</button>
      </div>
      <div v-else-if="locate" class="notice toolbar" :class="{warning:noTarget}">
        {{ noTarget?'所选日期或范围内找不到来源组。':focused?'已展开并定位来源广告组。':'正在定位来源广告组…' }}
        <strong v-if="focused && ops.selection.campaign_name && ops.selection.group_name" class="crumb">
          {{ops.selection.campaign_name}} › {{ops.selection.group_name}}
        </strong>
        <button class="btn sm" @click="locate=false">取消定位</button>
        <button v-if="focused && can('terms:read')" class="btn sm" @click="ops.navigate('terms',{...ops.selection,day:undefined,focus:undefined})">返回组内词表</button>
      </div>
      <p v-if="data?.note && !data.note.endsWith('推广商品报告汇总。')" class="notice warning">{{data.note}}</p>
      <StateFeedback v-if="busy && !data" state="loading"/>
      <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
      <StateFeedback v-else-if="!data?.items.length" state="empty" :message="hasFilters?'可调整商品、日期或筛选条件。':'所选范围暂无可查看的广告活动。'">
        <button v-if="hasFilters" class="btn" @click="reset">重置筛选</button>
      </StateFeedback>
      <template v-else>
        <div class="table-wrap campaigns" :class="{'is-refreshing':busy}" :aria-busy="busy">
          <table aria-label="广告活动和广告组">
            <thead><tr>
              <SortHead class="sticky left" :filters="filters" :fields="{name:'广告活动 / 展开广告组'}" @sort="sort"/>
              <th>推广商品 / 广告组合</th><th title="最新已核准状态">状态</th>
              <SortHead :filters="filters" :fields="{daily_budget:'日预算',base_budget:'分时基准'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{impressions:'曝光',clicks:'点击'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{spend:'花费'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{sales:'广告销售',orders:'订单'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{acos:'ACOS'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{roas:'ROAS'}" @sort="sort"/>
              <th class="end">操作</th>
            </tr></thead>
            <tbody>
              <template v-for="c in data.items" :key="campaignKey(c)">
                <tr :id="'campaign-'+campaignKey(c)" tabindex="-1" :data-campaign-id="c.campaign_id" :data-ad-type="c.ad_type" :data-status="c.status" :data-has-activity="c.has_activity"
                    :class="{located:focused===campaignKey(c),expanded:expanded.has(campaignKey(c))&&!closing.has(campaignKey(c))}">
                  <td class="sticky">
                    <CampaignLead :row="c" :title="campaignTitle(c)" :expandable="expandable(c)" :locked="!current"
                      :active="expanded.has(campaignKey(c))&&!closing.has(campaignKey(c))" @toggle="toggle(campaignKey(c))"/>
                    <AlertChip :item="marker(markerKey(c))" :locked="locked"/>
                  </td>
                  <td><CampaignProduct :campaign="c" :selected="ops.selection.child_asin"/></td>
                  <td :title="statusTip(c.observed_day)">
                    <span class="status badge" :class="{success:c.status==='ENABLED',warning:c.status==='PAUSED'}">{{ label(c.status) }}</span>
                    <time class="observed muted" v-if="c.observed_day" :datetime="c.observed_day">{{c.observed_day}}</time>
                  </td>
                  <td class="num budget" :title="statusTip(c.observed_day)">
                    <template v-if="c.template || c.budget_tool==='TIMING'">
                      <span class="badge info" :title="c.template || '实测预算与模板基准'">分时预算</span>
                      <div class="numbers">{{ usd(c.daily_budget) }} ↔ {{ usd(c.base_budget) }}</div>
                      <small class="muted">观测预算 / 模板基准</small>
                    </template>
                    <span v-else>{{usd(c.daily_budget)}}<small v-if="c.budget_tool" class="observed muted">{{label(c.budget_tool)}}</small></span>
                  </td>
                  <AdMetrics :row="c"/>
                  <td class="end">
                    <button v-if="locate&&fromAlert&&focused===campaignKey(c)&&c.ad_type==='SP'&&expandable(c)" class="btn sm ghost" @click="toggle(campaignKey(c))">{{expanded.has(campaignKey(c))?'收起广告组':'选择广告组'}}</button>
                    <button v-else-if="firstReport(c)" class="btn sm ghost" :disabled="locked" @click="inspect(c,firstReport(c))">分时 / 广告位</button>
                    <button v-if="canOpenTimeline(c)" class="btn sm ghost" data-timeline
                            :disabled="locked" @click="inspect(c)">操作时间轴 ›</button>
                    <template v-else-if="!firstReport(c)">
                      <span v-if="c.has_activity===false" class="muted" title="所选日期未收到表现数据">仅配置</span>
                      <span v-else class="muted" title="所选日期暂无可核实的操作记录">—</span>
                    </template>
                  </td>
                </tr>
                <template v-if="expandable(c)&&expanded.has(campaignKey(c))">
                  <tr v-for="(g,index) in c.groups" :key="g.group_id" class="child"
                      :class="{located:focused===groupKey(c,g),'motion-row':index<8,closing:index<8&&closing.has(campaignKey(c))}"
                      :data-group-id="g.group_id" :data-has-activity="g.has_activity" :style="{'--i':index}"
                      :id="'group-'+groupKey(c,g)" tabindex="-1">
                    <td class="sticky">
                      <component :is="hasBreakdown(c,g)?'button':'div'" class="tree group" :disabled="hasBreakdown(c,g)?locked:undefined"
                                 @click="hasBreakdown(c,g)&&inspect(c,g)">
                        <span aria-hidden="true">└</span><span class="text">
                          <strong :title="groupTitle(g)+' · '+g.group_id">{{groupTitle(g)}}</strong>
                        </span>
                      </component>
                    </td>
                    <td><CampaignProduct :campaign="c" :group="g" :selected="ops.selection.child_asin"/></td>
                    <td :title="statusTip(g.observed_day)">{{label(g.status)}}</td>
                    <td class="num">默认出价 {{usd(g.default_bid ?? g.bid)}}</td>
                    <AdMetrics :row="g"/>
                    <td class="end">
                      <button v-if="hasBreakdown(c,g)&&can('terms:read')" class="btn sm primary" :disabled="locked" @click="jump(c,g)">看组内搜索词 ›</button>
                      <button v-else-if="hasBreakdown(c,g)" class="btn sm" :disabled="locked" @click="inspect(c,g)">查看分时</button>
                      <span v-else-if="g.has_activity===false" class="muted" title="所选日期未收到表现数据">仅配置</span>
                      <span v-else class="muted">—</span>
                    </td>
                  </tr>
                </template>
              </template>
            </tbody>
          </table>
        </div>
        <Pager :result="data" :locked="locked" @go="paginate" />
      </template>
    </section>
    <Drawer v-if="detail" :detail="detail" @close="detail=undefined"/>
  </div>
</template>

<style scoped>
.panel-head{margin-bottom:0}
.crumb{overflow:hidden;white-space:nowrap;text-overflow:ellipsis;max-width:min(48ch,100%)}
.campaigns{max-height:max(420px,calc(100vh - 385px))}
.campaigns :deep(td),.campaigns th{padding:9px 8px;font-size:12px}
.sticky,.end{position:sticky;z-index:2}
.end button[data-timeline]{display:flex;margin-inline:auto}
.sticky{left:0;box-shadow:4px 0 7px -6px #0f172a44}
.end{right:0;box-shadow:-4px 0 7px -6px #0f172a44}
th.sticky,th.end{z-index:3}
th.left{text-align:left}
.tree.group{display:flex;align-items:center;width:clamp(212px,16vw,270px);justify-content:start;text-align:left;gap:10px;padding:4px;background:none;border:0}
.tree:enabled:hover{background:var(--tint);color:var(--accent)}
.tree .text{display:grid;min-width:0;text-align:left;gap:3px}
.text strong{white-space:normal;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.observed{display:block;font-size:11px;margin-top:3px}
.tree.group{padding-left:18px}
.numbers{font-weight:600;margin-top:3px}
.child :deep(td){background:var(--subtle)}
.child.closing{animation:curtain-out var(--t-instant) var(--ease-in) both;pointer-events:none}
.expanded :deep(td),.located :deep(td){background:var(--tint)}
.located .sticky{box-shadow:inset 3px 0 var(--brand)}
.located{scroll-margin-top:145px;outline:none}
@media(max-width:1660px){
  .campaigns :deep(.sortable:not(.left) button){display:flex;width:100%;justify-content:flex-end;min-height:19px}
  .campaigns :deep(.sortable .separator){display:none}
}
@media(max-width:1490px){
  .campaigns :deep(td),.campaigns th{padding:8px 5px}
  .end button{padding-inline:5px}
}
@media(max-width:1350px){
  .campaigns :deep(td),.campaigns th{padding-inline:4px}
  .tree.group{width:176px}
  .end button{padding-inline:3px}
}
@media(max-width:920px){.end{position:static}.tree.group{width:174px}}
@media(max-width:600px){.sticky{position:static}.tree.group{width:156px}}
</style>
