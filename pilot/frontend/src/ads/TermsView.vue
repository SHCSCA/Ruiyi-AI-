<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import StateFeedback from '../components/StateFeedback.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import { can } from '../api'
import { vSlide } from '../motion'
import EntityPicker from '../ops/EntityPicker.vue'
import { useOps } from '../ops/context'
import { args, campaignName, changed, emptyFilters, groupName, sortBy, targetSort,
  type Filters, type GroupRef, type Term, type Target } from './model'
import { useRows } from './query'
import { useTermScope } from './termScope'
import Pager from './Pager.vue'
import FilterBar from './FilterBar.vue'
import GroupObjects from './GroupObjects.vue'
import SortPicker from './SortPicker.vue'
import TermGrid from './TermGrid.vue'

const ops=useOps()
const tabs=[
  {value:'terms',label:'客户搜索词'}, {value:'targetings',label:'投放词与商品定向'}, {value:'negatives',label:'已生效否定词清册'},
] as const
const modes=[{value:'group',label:'按广告组明细'},{value:'compare',label:'跨组同名词对比'}] as const
type Tab=typeof tabs[number]['value']
const active=ref<Tab>('terms')
const shown=ref<Tab>('terms')
const filters=ref(emptyFilters())
const edit=ref(false)
const comparison=ref(false)
const {product,productQuery,keyword,waiting,chosen,campaign,campaignLabel,groupLabel,scope,explicit,
  selectProduct,selectCampaign,selectGroup,releaseKeyword,top}=useTermScope()
const {issue:topIssue,denied:topDenied,load:retryTop}=top
const isList=computed(()=>active.value==='terms')
const focused=ref(ops.selection.termFocus)
function clearFocus(){
  focused.value=undefined
  delete ops.selection.termFocus
}
const direct=computed(()=>!!keyword.value && isList.value)
const path=computed(()=>chosen.value?'groups/'+encodeURIComponent(chosen.value.group_id)+'/'+active.value:'')
const params=computed(()=>{
  const query=args(filters.value,ops.range,ops.selection)
  if (active.value==='negatives') return {...ops.range,...scope.value,search:query.search}
  if(isList.value&&focused.value&&explicit.value)
    return {...query,campaign_id:explicit.value.campaign_id,mode:'group',term:focused.value,search:''}
  const exact=direct.value ? {mode:'compare',term:chosen.value?.term||keyword.value,search:''} : {}
  return {...query,campaign_id:chosen.value?.campaign_id,...exact}
})
watch(keyword,word=>{
  if(word){
    active.value='terms'
    filters.value={...emptyFilters(),search:word}
    comparison.value=true
  }
},{immediate:true})
const {data,busy:fetching,issue,denied,current,load,go,exporting,save,error,downloading,stopDownload,resync,resyncing}=
  useRows<Term & Target>(path,params,20,waiting)
const busy=computed(()=>waiting.value||fetching.value||resyncing.value)
const locked=computed(()=>!current.value||busy.value||edit.value||downloading.value)
const empty = computed(()=>active.value==='negatives'?'当前范围没有可核实的生效否定项。':
  active.value==='targetings'?'当前范围没有可展示的投放对象。':'所选日期没有符合条件的客户搜索词。')
watch(data,result=>{if(result)shown.value=active.value},{flush:'sync'})
function reset() {
  clearFocus()
  releaseKeyword()
  filters.value=emptyFilters()
  comparison.value=false
}
function change(to:Tab) {
  if(to===active.value)return
  clearFocus()
  releaseKeyword(true)
  filters.value=emptyFilters()
  comparison.value=false
  active.value=to
}
function mode(value:string) {
  clearFocus()
  if(value==='group')releaseKeyword(true)
  comparison.value=value==='compare'
}
function update(next:Filters) {
  clearFocus()
  if(direct.value && next.search!==keyword.value){
    releaseKeyword(true)
    comparison.value=false
  }
  filters.value=next
}
function sort(field:string) {
  filters.value=sortBy(filters.value,field)
}
function jump(row?:GroupRef,day?:string) {
  const target=row||chosen.value
  if(!target || locked.value)return
  ops.navigate('ads',{...productQuery.value,campaign_id:target.campaign_id,group_id:target.group_id,
    campaign_name:campaignName(target),group_name:groupName(target),day,focus:day?'timeline':undefined})
}
function lock(value:boolean) {
  edit.value=value
  if(value)stopDownload()
}
function review() {
  if(ops.selection.fromReview)history.back()
  else ops.navigate('terms',{review:true,reviewFromBrowse:true,parent_asin:ops.selection.parent_asin})
}
function refresh(result:{child_asin:string;status:string;revision:number},word:string) {
  if(!current.value||!data.value||!isList.value)return
  if(['saved','unchanged'].includes(result.status)){
    const items=data.value.items.map(r=>r.child_asin===result.child_asin
      ? {...r,profile_revision:result.revision,monitored:r.monitored||r.term.trim().toLowerCase()===word.trim().toLowerCase()}
      : r)
    data.value={...data.value,items}
  }
  void resync()
}
</script>

<template>
  <div class="stack">
    <div class="panel-head">
      <div><h1>广告组搜索词与投放</h1><p>商品推广 (SP) 按广告组展示。多款商品共同投放时保留整组数据。</p></div>
      <div class="toolbar">
        <button v-if="can('ads:read') && (chosen||data) && !direct" class="btn primary" :disabled="locked" @click="jump()">
          进入来源活动 / 广告组 ›
        </button>
        <div v-slide class="slide-track slide-pill" role="group" aria-label="搜索词查看方式">
          <button type="button" id="mode-review" aria-pressed="false" :disabled="downloading" @click="review">待审查词单</button>
          <button type="button" id="mode-browse" aria-pressed="true">按广告组浏览</button>
        </div>
      </div>
    </div>
    <section class="panel stack">
      <nav class="trail" aria-label="逐级选择产品与投放范围">
        <EntityPicker kind="product" label="① 产品" :value="product" @pick="selectProduct($event);reset()"/>
        <span>›</span>
        <EntityPicker kind="campaign" label="② 广告活动" :value="campaignLabel" :selected-id="campaign" :params="productQuery"
                      @pick="selectCampaign($event);reset()"/>
        <span>›</span>
        <EntityPicker kind="group" label="③ 广告组" :params="scope" :disabled="!campaign||waiting"
                      :value="groupLabel" :selected-id="chosen?.group_id" @pick="selectGroup($event);reset()"/>
        <button v-if="product||ops.selection.campaign_id" class="btn ghost sm" @click="selectProduct(null);reset()">重置层级</button>
      </nav>
      <div v-if="focused" class="auto toolbar" role="status">
        正在核对本组搜索词「{{focused}}」
        <button class="btn sm" @click="clearFocus">查看组内全部搜索词</button>
      </div>
      <div v-else-if="direct" class="auto" role="status">正在对比「{{keyword}}」在各广告组的表现</div>
      <div v-else-if="!explicit && groupLabel" class="auto" role="status">已自动载入当前花费最高的广告组，可随时切换</div>
      <div class="tab-line">
        <SegmentedControl variant="tabs" label="组内报告" :model-value="active" :options="tabs" @update:model-value="change"/>
        <span v-if="data && shown===active" class="badge">{{data.total}} 条</span>
      </div>
      <template v-if="chosen || data || direct || waiting">
        <div v-if="isList" class="toolbar">
          <SegmentedControl label="搜索词对比方式" :model-value="comparison?'compare':'group'" :options="modes"
                            @update:model-value="mode"/>
          <span class="muted">{{comparison&&!direct?'点击词，查看同名词在各组的表现。':'点击词，展开该组每日表现。'}}</span>
        </div>
        <FilterBar v-if="isList" :model-value="filters" terms :exportable="exporting" :downloading="downloading"
          :error="error" @save="save('客户搜索词')" @update:model-value="update" @editing="lock" @reset="reset"/>
        <div class="toolbar" v-else>
          <input v-model="filters.search" aria-label="搜索投放对象" type="search" placeholder="搜索关键词或 ASIN" maxlength="1500">
          <SortPicker v-if="active==='targetings'" v-model="filters" :fields="targetSort"/>
          <Transition name="motion-optional">
            <button v-if="changed(filters)" class="btn ghost" @click="reset">重置筛选</button>
          </Transition>
        </div>
      </template>
      <div :key="shown" class="report stack" :class="{'is-refreshing':busy&&!!data}" :aria-busy="busy">
        <p v-if="data?.note" class="muted">{{data.note}}</p>
        <StateFeedback v-if="busy&&!data" state="loading"/>
        <StateFeedback v-else-if="topIssue" :state="topDenied?'forbidden':'error'" :message="topIssue" @retry="retryTop"/>
        <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="load"/>
        <StateFeedback v-else-if="!chosen && !busy" state="empty"
          :message="direct?'当前商品在所选日期没有这个搜索词的广告记录。':'当前范围没有可查看的广告组，请调整日期或商品。'">
          <button v-if="direct" class="btn" @click="reset">查看其他搜索词</button>
          <button v-else-if="can('ads:read')" class="btn primary" @click="ops.navigate('ads',productQuery)">查看广告活动 ›</button>
        </StateFeedback>
        <StateFeedback v-else-if="!data?.items.length" state="empty" :message="empty">
          <button v-if="can('ads:read') && isList" class="btn primary" :disabled="locked"
                  @click="jump(undefined,ops.range.end_date)">查看期末来源组操作 ›</button>
        </StateFeedback>
        <template v-else>
          <TermGrid v-if="shown==='terms'" :rows="data.items" :term-focus="focused" :filters="filters" :release="data.release_id"
            :locked="locked" :comparison="comparison" :direct="direct" @sort="sort" @jump="jump" @refresh="refresh"/>
          <GroupObjects v-else :mode="shown" :rows="data.items" :filters="filters" @sort="sort"/>
          <Pager :result="data" :locked="locked" @go="go"/>
        </template>
      </div>
    </section>
  </div>
</template>
<style scoped>
.panel-head{margin-bottom:0}
.trail,.tab-line{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.trail>span{font-size:19px;color:var(--muted)}
.tab-line .slide-track{flex:1}
.auto{font-size:12px;line-height:1.5;color:var(--accent);background:var(--tint);padding:6px 10px;border-radius:8px;overflow-wrap:anywhere}
.report{min-width:0;animation:surface-in 140ms var(--ease-out)}
@media(max-width:650px){
  .tab-line .badge,.trail>span{display:none}
  .trail .picker{width:100%}
  .trail :deep(.trigger){max-width:100%}
  .toolbar input{max-width:100%}
}
</style>
