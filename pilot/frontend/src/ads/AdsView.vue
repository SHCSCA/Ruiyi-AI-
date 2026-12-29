<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import { can } from '../api'
import { useOps, type Entity } from '../ops/context'
import ProductIdentity from '../ops/ProductIdentity.vue'
import EntityPicker from '../ops/EntityPicker.vue'
import StateFeedback from '../components/StateFeedback.vue'
import { adName, args, emptyFilters, label, productParams, setProduct, sortBy, usd,
         type Campaign, type CampaignGroup, type Detail } from './model'
import { useRows } from './query'
import { useRowCollapse } from './rowCollapse'
import Pager from './Pager.vue'
import FilterBar from './FilterBar.vue'
import AdMetrics from './AdMetrics.vue'
import SortHead from './SortHead.vue'
import InfoTip from '../components/InfoTip.vue'
const Drawer = defineAsyncComponent(()=>import('./CampaignDrawer.vue'))
const ops=useOps()
const filters=ref(emptyFilters())
const expanded=ref(new Set<string>())
const {closing,collapse,cancel}=useRowCollapse()
const editing=ref(false)
const detail=ref<Detail>()
const locate=ref(!!(ops.selection.campaign_id && ops.selection.group_id))
const focused=ref('')
const product=computed(()=>ops.selection.child_asin || ops.selection.parent_asin)
const params=computed(()=>({
  ...args(filters.value,ops.range,ops.selection),
  locate_campaign:locate.value?ops.selection.campaign_id:undefined,
  locate_group:locate.value?ops.selection.group_id:undefined,
}))
const {data,source,busy,issue,denied,current,load,save,downloading,error,exporting,go,selectAfterLocate,stopDownload} =
  useRows<Campaign>(computed(()=>'campaigns'),params)
const hasFilters = computed(()=>Boolean(product.value || filters.value.search || filters.value.ad_type ||
  filters.value.method || filters.value.status || filters.value.budget_tool || filters.value.quick || Object.keys(filters.value.metrics).length))
const locked=computed(()=>!current.value||editing.value||downloading.value)
const noTarget=ref(false)
function toggle(id:string) {
  if(closing.value.has(id))cancel(id)
  else if(expanded.value.has(id))collapse(id,()=>expanded.value.delete(id))
  else expanded.value.add(id)
}
function campaignTitle(c:Campaign) {
  return adName(c.name,c.campaign_id,'广告活动',c.campaign_id===ops.selection.campaign_id?ops.selection.campaign_name:undefined)
}
function groupTitle(g:CampaignGroup) {
  const match=g.campaign_id===ops.selection.campaign_id && g.group_id===ops.selection.group_id
  return adName(g.name,g.group_id,'广告组',match?ops.selection.group_name:undefined)
}
function pick(item:Entity|null) {
  locate.value=false
  ops.selection=setProduct(item)
}
function sort(field:string) { filters.value=sortBy(filters.value,field) }
function reset() {
  filters.value=emptyFilters()
  if (product.value || locate.value) pick(null)
}
function jump(c:Campaign,g:CampaignGroup) {
  if(locked.value)return
  ops.navigate('terms',{...productParams(ops.selection),campaign_id:c.campaign_id,
    campaign_name:campaignTitle(c),group_id:g.group_id,group_name:groupTitle(g)})
}
function inspect(c:Campaign,g?:CampaignGroup,history=false) {
  if (!g || locked.value) return
  detail.value={...productParams(ops.selection),campaign_id:c.campaign_id,group_id:g.group_id,
    name:campaignTitle(c),group:groupTitle(g),window:filters.value.window,
    day:history?ops.selection.day:g.last_day||c.last_day,tab:history?'timeline':undefined}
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
watch(ops.range,()=>{ locate.value=false })
watch(filters,()=>{ locate.value=false })
watch(source,()=>{ focused.value='';noTarget.value=false })
watch(data,async result=>{
  if (!result) return
  expanded.value=new Set(result.items.map(c=>c.campaign_id).filter(id=>expanded.value.has(id)))
  if (!locate.value) return
  const c=result.items.find(row=>row.campaign_id===ops.selection.campaign_id)
  const g=c?.groups.find(row=>row.group_id===ops.selection.group_id)
  if (!c || !g) { noTarget.value=true; return }
  expanded.value.add(c.campaign_id)
  focused.value=g.group_id
  await nextTick()
  if (!current.value || !locate.value) return
  const el=document.getElementById('group-'+g.group_id)
  el?.scrollIntoView({block:'center',inline:'nearest',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'})
  el?.focus({preventScroll:true})
  if (ops.selection.focus==='timeline') inspect(c,g,true)
})
</script>

<template>
  <div class="stack">
    <div class="panel-head">
      <div>
        <h1>广告活动与分时</h1>
        <p>按活动查看广告组与分时表现 <InfoTip text="多款商品共用同一广告组时，显示该组整体数据，避免重复分摊。"/></p>
      </div>
      <div class="toolbar">
        <EntityPicker kind="product" label="产品" :value="product" @pick="pick"/>
        <span class="muted">›</span><strong>广告活动{{ data ? '（'+data.total+'）':'' }}</strong>
      </div>
    </div>
    <section class="panel stack">
      <FilterBar v-model="filters" :exportable="exporting" :downloading="downloading" :error="error"
          :scope-active="!!product || locate"
          @save="save('广告活动')" @editing="setLock" @reset="reset"/>
      <div v-if="locate" class="notice toolbar" :class="{warning:noTarget}">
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
              <th>推广商品</th><th>状态</th>
              <SortHead :filters="filters" :fields="{daily_budget:'日预算',base_budget:'分时基准'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{impressions:'曝光',clicks:'点击'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{spend:'花费'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{sales:'广告销售',orders:'订单'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{acos:'ACOS'}" @sort="sort"/>
              <SortHead :filters="filters" :fields="{roas:'ROAS'}" @sort="sort"/>
              <th class="end">操作</th>
            </tr></thead>
            <tbody>
              <template v-for="c in data.items" :key="c.campaign_id">
                <tr :class="{expanded:expanded.has(c.campaign_id)&&!closing.has(c.campaign_id)}">
                  <td class="sticky">
                    <button class="tree" :aria-expanded="expanded.has(c.campaign_id)&&!closing.has(c.campaign_id)" :disabled="!c.groups.length||!current"
                            @click="toggle(c.campaign_id)">
                      <span class="fold">›</span>
                      <span class="text"><strong :title="campaignTitle(c)+' · '+c.campaign_id">{{ campaignTitle(c) }}</strong>
                        <small>{{label(c.ad_type)}} · {{label(c.method)}} · {{ c.groups.length }} 组</small>
                      </span>
                    </button>
                  </td>
                  <td>
                    <ProductIdentity v-if="c.asins?.length" :asin="c.asins[0]" :size="32"
                      :subtitle="c.asins.length>1?'共 '+c.asins.length+' 款':''"/>
                    <span v-else class="muted">—</span>
                  </td>
                  <td><span class="badge" :class="{success:c.status==='ENABLED',warning:c.status==='PAUSED'}">{{ label(c.status) }}</span></td>
                  <td class="num">
                    <template v-if="c.template || c.budget_tool==='TIMING'">
                      <span class="badge info" :title="c.template || '实测预算与模板基准'">分时预算</span>
                      <div class="numbers">{{ usd(c.daily_budget) }} ↔ {{ usd(c.base_budget) }}</div>
                      <small class="muted">观测预算 / 模板基准</small>
                    </template>
                    <span v-else>{{ c.budget_tool ? label(c.budget_tool):'日预算' }} · {{ usd(c.daily_budget) }}</span>
                  </td>
                  <AdMetrics :row="c"/>
                  <td class="end"><button class="btn sm ghost" :disabled="!c.groups.length||locked" @click="inspect(c,c.groups[0])">分时 / 广告位</button></td>
                </tr>
                <template v-if="expanded.has(c.campaign_id)">
                  <tr v-for="(g,index) in c.groups" :key="g.group_id" class="child"
                      :class="{located:focused===g.group_id,'motion-row':index<8,closing:index<8&&closing.has(c.campaign_id)}" :style="{'--i':index}"
                      :id="'group-'+g.group_id" tabindex="-1">
                    <td class="sticky">
                      <button class="tree group" :disabled="locked" @click="inspect(c,g)">
                        <span aria-hidden="true">└</span><span class="text">
                          <strong :title="groupTitle(g)+' · '+g.group_id">{{groupTitle(g)}}</strong>
                        </span>
                      </button>
                    </td>
                    <td><span class="badge">{{g.asins?.length ? (g.asins.length>1?'整组 ':'推广 ')+g.asins.length+' 款':'—'}}</span></td>
                    <td>{{label(g.status)}}</td>
                    <td class="num">默认出价 {{usd(g.default_bid ?? g.bid)}}</td>
                    <AdMetrics :row="g"/>
                    <td class="end">
                      <button v-if="can('terms:read')" class="btn sm primary" :disabled="locked" @click="jump(c,g)">看组内搜索词 ›</button>
                      <button v-else class="btn sm" :disabled="locked" @click="inspect(c,g)">查看分时</button>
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
.campaigns :deep(td),.campaigns th{padding:9px 10px;font-size:12px}
.sticky,.end{position:sticky;z-index:2}
.sticky{left:0;box-shadow:4px 0 7px -6px #0f172a44}
.end{right:0;box-shadow:-4px 0 7px -6px #0f172a44}
th.sticky,th.end{z-index:3}
th.left{text-align:left}
.tree{width:clamp(226px,16vw,280px);justify-content:start;text-align:left;gap:10px;padding:4px;background:none;border:0}
.tree:enabled:hover{background:var(--tint);color:var(--accent)}
.tree .text{display:grid;min-width:0;text-align:left;gap:3px}
.text strong{white-space:normal;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.text small{font-size:11px;color:var(--muted)}
.fold{color:var(--accent);font-size:23px;font-weight:400;transition:transform var(--t-fast) var(--ease-out)}
.tree[aria-expanded=true] .fold{transform:rotate(90deg)}
.group{padding-left:18px}
.numbers{font-weight:600;margin-top:3px}
.child :deep(td){background:var(--subtle)}
.child.closing{animation:curtain-out var(--t-instant) var(--ease-in) both;pointer-events:none}
.expanded :deep(td),.located :deep(td){background:var(--tint)}
.located .sticky{box-shadow:inset 3px 0 var(--brand)}
.located{scroll-margin-top:145px;outline:none}
@media(max-width:920px){.end{position:static}.tree{width:172px}}
@media(max-width:600px){.sticky{position:static}.tree{width:152px}}
</style>
