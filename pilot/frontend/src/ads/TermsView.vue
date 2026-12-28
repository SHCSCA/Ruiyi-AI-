<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import { can } from '../api'
import EntityPicker from '../ops/EntityPicker.vue'
import ProductIdentity from '../ops/ProductIdentity.vue'
import { useOps, type Entity } from '../ops/context'
import { args, emptyFilters, number, pct, usd, productParams, setProduct, type Term, type Target } from './model'
import { useRows } from './query'
import Pager from './Pager.vue'
import FilterBar from './FilterBar.vue'
import GroupObjects from './GroupObjects.vue'
const TermHistory=defineAsyncComponent(()=>import('./TermHistory.vue'))
const ops=useOps()
const tabs=[
  {id:'terms',title:'客户搜索词'}, {id:'targetings',title:'投放词与商品定向'}, {id:'negatives',title:'已生效否定词清册'},
] as const
type Tab=typeof tabs[number]['id']
const active=ref<Tab>('terms')
const filters=ref(emptyFilters())
const edit=ref(false)
const product=computed(()=>ops.selection.child_asin || ops.selection.parent_asin)
const productQuery=computed(()=>productParams(ops.selection))
const campaign=computed(()=>ops.selection.campaign_id)
const group=computed(()=>ops.selection.group_id)
const ready=computed(()=>Boolean(group.value && campaign.value))
const scope=computed(()=>({...productQuery.value,campaign_id:campaign.value}))
const path=computed(()=>ready.value ? 'groups/'+encodeURIComponent(group.value!)+'/'+active.value : '')
const params=computed(()=>{
  const query=args(filters.value,ops.range,ops.selection)
  if (active.value==='negatives') return {...ops.range,...scope.value,search:query.search}
  return {...query,campaign_id:campaign.value}
})
const { data,busy,issue,denied,current,load,go,source,exporting,save,error,downloading,stopDownload } =
  useRows<Term & Target>(path,params)
const history=ref<{term:string;mode:'daily'|'compare'}>()
const allModes=ref(false)
const empty = computed(()=> active.value==='negatives'?'当前范围没有可核实的生效否定项。':
  active.value==='targetings'?'当前范围没有可展示的投放对象。':'该广告组在所选日期没有可展示的客户搜索词。')
const isList=computed(()=>active.value==='terms')
function reset() {
  filters.value=emptyFilters()
  allModes.value=false
  history.value=undefined
}
function chooseProduct(item:Entity|null) {
  ops.selection=setProduct(item)
  reset()
}
function chooseCampaign(item:Entity|null) {
  ops.selection={...productQuery.value,campaign_id:item?.id,campaign_name:item?.label||item?.name||undefined}
  reset()
}
function chooseGroup(item:Entity|null) {
  ops.selection={...scope.value,campaign_name:ops.selection.campaign_name,
      group_id:item?.id,group_name:item?.label||item?.name||undefined}
  reset()
}
function change(to:Tab) {
  if (to===active.value) return
  const window=filters.value.window
  reset()
  filters.value.window=window
  active.value=to
}
function toggle(row:Term,mode:'daily'|'compare') {
  history.value=history.value?.term===row.term && history.value?.mode===mode ? undefined : {term:row.term,mode}
}
function jump(row?:Term,day?:string) {
  ops.navigate('ads',{...productQuery.value,campaign_id:row?.campaign_id||campaign.value,group_id:row?.group_id||group.value,
    campaign_name:row?.campaign_name||ops.selection.campaign_name,group_name:row?.group_name||ops.selection.group_name,
    day,focus:day?'timeline':undefined})
}
function lock(value:boolean) {
  edit.value=value
  if (value) stopDownload()
}
watch(source,()=>{history.value=undefined})
</script>

<template>
  <div class="stack">
    <div class="panel-head">
      <div><h1>广告组搜索词与投放</h1><p>按广告组查看原始表现。多款商品共同投放时保留整组数据。</p></div>
      <button v-if="can('ads:read') && ready" class="btn primary" @click="jump()">进入来源活动 / 广告组 ›</button>
    </div>
    <section class="panel stack">
      <nav class="trail" aria-label="逐级选择产品与投放范围">
        <EntityPicker kind="product" label="① 产品" :value="product" @pick="chooseProduct"/>
        <span>›</span>
        <EntityPicker kind="campaign" label="② 广告活动" :value="ops.selection.campaign_name||campaign"
           :params="productQuery" @pick="chooseCampaign"/>
        <span>›</span>
        <EntityPicker kind="group" label="③ 广告组" :params="scope" :disabled="!campaign"
           :value="ops.selection.group_name||group" @pick="chooseGroup"/>
        <span>›</span><strong>④ {{ tabs.find(t=>t.id===active)?.title }}</strong>
        <button v-if="product||campaign" class="btn ghost sm" @click="chooseProduct(null)">重置层级</button>
      </nav>
      <div class="bar" role="group" aria-label="组内报告">
        <button v-for="tab in tabs" :key="tab.id" :aria-pressed="active===tab.id" @click="change(tab.id)">
          {{ tab.title }}
          <span class="badge" v-if="data && active===tab.id">{{ data.total }}</span>
        </button>
      </div>
      <StateFeedback v-if="!ready" state="empty" title="选择广告组后查看"
         :message="campaign?'请选择上方的广告组。':'请从上方选择广告活动和广告组，或从广告活动列表展开进入。'">
        <button v-if="can('ads:read')" class="btn primary" @click="ops.navigate('ads',productQuery)">查看广告活动 ›</button>
      </StateFeedback>
      <template v-else>
        <div v-if="isList" class="toolbar">
          <button class="btn sm" :aria-pressed="!allModes" @click="allModes=false;history=undefined">按广告组明细</button>
          <button class="btn sm" :aria-pressed="allModes" @click="allModes=true;history=undefined">跨组同名词对比</button>
          <span class="muted">{{ allModes?'点击词，查看授权范围内同名词的各组表现。':'点击词，展开该组每日表现。' }}</span>
        </div>
        <FilterBar v-if="isList" v-model="filters" terms :exportable="exporting" :downloading="downloading"
           :error="error" @save="save('客户搜索词')" @editing="lock" @reset="reset"/>
        <div class="toolbar" v-else>
          <input v-model="filters.search" aria-label="搜索投放对象" type="search" placeholder="搜索关键词或 ASIN" maxlength="1500">
          <template v-if="active==='targetings'">
            <span class="muted">归因窗</span>
            <button v-for="days in [1,7,14,30]" class="btn sm" :key="days" :aria-pressed="filters.window===days"
              @click="filters.window=days">{{days}} 天</button>
          </template>
          <button class="btn ghost" @click="reset">重置筛选</button>
        </div>
        <div v-if="data?.note" class="notice warning">{{data.note}}</div>
        <StateFeedback v-if="busy" state="loading" />
        <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load" />
        <StateFeedback v-else-if="!data?.items.length" state="empty" :message="empty">
          <div class="toolbar">
            <button class="btn" @click="reset">重置筛选</button>
            <button v-if="can('ads:read') && isList" class="btn primary" @click="jump(undefined,ops.range.end_date)">查看期末来源组操作 ›</button>
          </div>
        </StateFeedback>
        <template v-else>
          <div v-if="isList" class="table-wrap term-list">
            <table aria-label="客户搜索词">
              <thead>
                <tr><th>客户搜索词 / 所属组</th><th>推广商品</th><th>匹配 / 投放词</th>
                  <th class="num">曝光 / CTR</th><th class="num">点击 / CPC</th><th class="num">花费</th>
                  <th class="num">{{ filters.window }} 天订单 / CVR</th><th class="num">销售额</th><th class="num">ACOS</th>
                  <th>对照</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="(t,index) in data.items" :key="t.term+'-'+index">
                  <tr :class="{chosen:history?.term===t.term}">
                    <td>
                      <button class="expand" :aria-expanded="history?.term===t.term" @click="toggle(t,allModes?'compare':'daily')">
                        <span class="arrow">›</span><span>{{t.term}}</span>
                      </button>
                      <div class="sub muted">{{t.group_name || ops.selection.group_name || t.group_id}}</div>
                    </td>
                    <td>
                      <ProductIdentity v-if="product || t.asins?.length" :asin="product || t.asins?.[0] || ''" :size="32"
                        :subtitle="t.shared?'整组混投':''"/>
                      <span v-else class="muted">{{ t.shared?'整组混投':'--' }}</span>
                    </td>
                    <td><span class="sub">{{ t.match_type || '--' }}</span><small class="sub muted">{{ t.target || '--' }}</small></td>
                    <td class="num">{{number(t.impressions)}}<div class="muted">{{pct(t.ctr)}}</div></td>
                    <td class="num">{{number(t.clicks)}}<div class="muted">{{usd(t.cpc)}}</div></td>
                    <td class="num"><strong>{{usd(t.spend)}}</strong></td>
                    <td class="num">{{number(t.orders)}}<div class="muted">{{pct(t.cvr)}}</div></td>
                    <td class="num">{{usd(t.sales)}}</td><td class="num" :class="{over:t.over_target}">{{pct(t.acos)}}</td>
                    <td>
                      <button class="btn sm ghost" @click="toggle(t,allModes?'daily':'compare')">{{allModes?'逐日':'跨组'}}</button>
                    </td>
                  </tr>
                  <tr v-if="history && history.term===t.term" class="inline">
                    <td colspan="10">
                      <TermHistory :key="t.term+history.mode" :mode="history.mode" :row="t" :window="filters.window"
                        @jump="jump" @close="history=undefined"/>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <GroupObjects v-else :mode="active==='negatives'?'negatives':'targetings'" :rows="data.items"/>
          <Pager :result="data" :locked="!current || edit || downloading" @go="go"/>
        </template>
      </template>
    </section>
  </div>
</template>
<style scoped>
.panel-head{margin-bottom:0}
.trail,.bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.trail>span{font-size:19px;color:var(--muted)}
.trail>strong{font-size:12px;color:var(--accent)}
.bar{border-bottom:1px solid var(--line);gap:10px}
.bar button{position:relative;border:none;padding:8px 6px 13px;border-radius:0;background:transparent;color:var(--muted)}
.bar button::after{content:'';position:absolute;bottom:-1px;inset-inline:0;height:3px;background:var(--brand);border-radius:4px;transform:scaleX(0);transition:transform var(--fast)}
.bar button[aria-pressed=true]{color:var(--accent)}
.bar button[aria-pressed=true]::after{transform:scaleX(1)}
.toolbar button[aria-pressed=true]{border-color:var(--aqua);background:var(--tint);color:var(--accent)}
.term-list{max-height:max(410px,calc(100vh - 420px))}
.term-list td,.term-list th{font-size:12px;padding:9px}
.term-list tr:not(.inline)>:first-child{position:sticky;left:0;z-index:1;box-shadow:3px 0 8px -5px #0002}
.term-list th:first-child{z-index:2!important}
.expand{padding:2px 0;min-height:24px;gap:8px;width:clamp(200px,17vw,280px);border:none;background:none;text-align:left;justify-content:start;color:var(--accent)}
.expand span+span,.sub{display:block;max-width:235px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.arrow{font-size:18px;transition:transform var(--fast)}
.expand[aria-expanded=true] .arrow{transform:rotate(90deg)}
strong{color:var(--info)}
.chosen td,.inline td{background:var(--tint)}
.inline td{padding:14px}
.over{font-weight:700;color:var(--danger)}
</style>
