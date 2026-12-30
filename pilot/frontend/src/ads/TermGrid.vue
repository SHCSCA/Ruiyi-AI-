<script setup lang="ts">
import { computed, defineAsyncComponent, ref, watch } from 'vue'
import { can } from '../api'
import { usePageAlerts } from '../alerts/markers'
import AlertChip from '../alerts/AlertChip.vue'
import ProductIdentity from '../ops/ProductIdentity.vue'
import { useOps } from '../ops/context'
import { campaignName, groupName, number, pct, usd, type Filters, type Term } from './model'
import SortHead from './SortHead.vue'
import TermMonitor from './TermMonitor.vue'
import { useRowCollapse } from './rowCollapse'
const TermHistory=defineAsyncComponent(()=>import('./TermHistory.vue'))
const props=defineProps<{
  termFocus?:string;rows:Term[]; filters:Filters; release:number; locked:boolean; comparison:boolean; direct:boolean
}>()
const emit=defineEmits<{
  sort:[field:string];jump:[row:Term,day?:string];refresh:[result:{child_asin:string;status:string;revision:number},term:string]
}>()
const ops=useOps()
const product=computed(()=>ops.selection.child_asin||ops.selection.parent_asin)
const markerKey=(row:Term)=>({campaign_id:row.campaign_id,group_id:row.group_id,term:row.term})
const {marker}=usePageAlerts('terms',()=>props.rows.filter(r=>!r.masked_product).map(markerKey),
  ()=>!props.locked&&props.release===ops.range.release_id)
const history=ref<{key:string;mode:'daily'|'compare'}>()
const {closing,cancel,collapse}=useRowCollapse()
const identity=(row:Term)=>JSON.stringify([row.campaign_id,row.group_id,row.term])
function hide() {
  if(history.value)cancel(history.value.key)
  history.value=undefined
}
function close() {
  if(history.value)collapse(history.value.key,hide)
}
function toggle(row:Term,mode:'daily'|'compare'){
  if(props.locked)return
  const key=identity(row)
  if(history.value?.key===key && history.value.mode===mode && !closing.value.has(key)){close();return}
  if(history.value)cancel(history.value.key)
  history.value={key,mode}
}
function jump(row:Term,day?:string){
  if(!props.locked)emit('jump',row,day)
}
let focused=false
watch([()=>props.termFocus,()=>props.rows,()=>props.locked],([term,rows,locked])=>{
  if(locked||focused||!term||props.direct||props.comparison)return
  const row=rows.find(r=>r.campaign_id===ops.selection.campaign_id&&r.group_id===ops.selection.group_id&&r.term===term)
  if(!row||row.masked_product)return
  focused=true
  history.value={key:identity(row),mode:'daily'}
},{immediate:true})
watch(()=>props.comparison,hide)
watch(()=>props.rows,rows=>{
  if(history.value&&!rows.some(r=>identity(r)===history.value?.key))hide()
})
</script>
<template>
  <div class="table-wrap term-list">
    <table aria-label="客户搜索词">
      <thead>
        <tr>
          <th>客户搜索词 / 所属组</th><th>推广商品</th><th>匹配 / 投放词</th>
          <SortHead :filters="filters" :fields="{impressions:'曝光',ctr:'CTR'}" @sort="$emit('sort',$event)"/>
          <SortHead :filters="filters" :fields="{clicks:'点击',cpc:'CPC'}" @sort="$emit('sort',$event)"/>
          <SortHead :filters="filters" :fields="{spend:'花费'}" @sort="$emit('sort',$event)"/>
          <SortHead :filters="filters" :fields="{orders:'订单',cvr:'CVR'}" @sort="$emit('sort',$event)"/>
          <SortHead :filters="filters" :fields="{sales:'销售额'}" @sort="$emit('sort',$event)"/>
          <SortHead :filters="filters" :fields="{acos:'ACOS'}" @sort="$emit('sort',$event)"/>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <template v-for="t in rows" :key="identity(t)">
          <tr :class="{chosen:history?.key===identity(t)}">
            <td class="scope">
              <button class="expand" :aria-expanded="history?.key===identity(t)&&!closing.has(identity(t))" :disabled="locked"
                      @click="toggle(t,comparison&&!direct&&!t.masked_product?'compare':'daily')">
                <span class="arrow">›</span><span :title="t.term">{{t.term}}</span>
              </button>
              <AlertChip v-if="!t.masked_product" :item="marker(markerKey(t))" :locked="locked"/>
              <div class="sub" :title="groupName(t)+' · '+t.group_id">{{groupName(t)}}</div>
              <small class="sub muted" :title="campaignName(t)+' · '+t.campaign_id">{{campaignName(t)}}</small>
            </td>
            <td>
              <ProductIdentity v-if="t.child_asin || product || t.asins?.length"
                :asin="t.child_asin || t.asins?.[0] || product || ''" :size="32"
                :subtitle="t.shared?'整组混投':''"/>
              <span v-else class="muted">{{t.shared?'整组混投':'—'}}</span>
            </td>
            <td><span class="sub" :title="t.match_type||undefined">{{t.match_type||'—'}}</span><small class="sub muted" :title="t.target||undefined">{{t.target||'—'}}</small></td>
            <td class="num">{{number(t.impressions)}}<div class="muted">{{pct(t.ctr)}}</div></td>
            <td class="num">{{number(t.clicks)}}<div class="muted">{{usd(t.cpc)}}</div></td>
            <td class="num"><strong>{{usd(t.spend)}}</strong></td>
            <td class="num">{{number(t.orders)}}<div class="muted">{{pct(t.cvr)}}</div></td>
            <td class="num">{{usd(t.sales)}}</td>
            <td class="num" :class="{over:t.over_target}">{{pct(t.acos)}}</td>
            <td class="actions">
              <div>
                <TermMonitor v-if="!t.masked_product" :row="t" :release="release" :locked="locked" @refresh="(r,w)=>emit('refresh',r,w)"/>
                <button v-if="direct&&can('ads:read')" class="btn sm ghost" :disabled="locked" @click="jump(t)">进入来源组 ›</button>
                <button v-else class="btn sm ghost" :disabled="locked"
                    @click="toggle(t,comparison||t.masked_product?'daily':'compare')">{{comparison||t.masked_product?'逐日':'跨组'}}</button>
              </div>
            </td>
          </tr>
          <tr v-if="history && history.key===identity(t)" class="inline motion-row" :class="{closing:closing.has(history.key)}">
            <td colspan="10">
              <TermHistory :key="history.mode" :mode="history.mode" :row="t"
                :locked="locked" :direct="direct" @jump="jump" @close="close"/>
            </td>
          </tr>
        </template>
      </tbody>
    </table>
  </div>
</template>
<style scoped>
.term-list{max-height:max(410px,calc(100dvh - 420px))}
.term-list td,.term-list th{font-size:12px;padding:9px}
.term-list tr:not(.inline)>:first-child{position:sticky;left:0;z-index:1;box-shadow:3px 0 8px -5px #0002}
.term-list th:first-child{z-index:2!important}
.expand{padding:2px 0;min-height:24px;gap:8px;width:clamp(176px,17vw,280px);border:none;background:none;text-align:left;justify-content:start;color:var(--accent)}
.expand span+span,.sub{display:block;max-width:225px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.scope .sub{max-width:clamp(176px,17vw,280px);padding-left:14px}
.arrow{font-size:18px;transition:transform var(--t-fast) var(--ease-out)}
.expand[aria-expanded=true] .arrow{transform:rotate(90deg)}
strong{color:var(--info)}
.chosen td,.inline td{background:var(--tint)}
.inline td{padding:12px}
.inline.closing{animation:curtain-out var(--t-instant) var(--ease-in) both;pointer-events:none}
.over{font-weight:700;color:var(--danger)}
.actions div{display:flex;align-items:center;gap:4px}
@media(min-width:1400px){
  .term-list{container-type:inline-size}
  .term-list :is(th,td){padding-inline:6px}
  .expand,.scope .sub{width:clamp(180px,17cqi,240px);max-width:100%}
  .term-list td:nth-child(3) .sub{max-width:11cqi}
  .term-list .inline :deep(.history){width:calc(100cqi - 24px);max-width:100%}
  .actions div{justify-content:center;white-space:nowrap}
  .actions :deep(.btn.sm){padding-inline:5px}
}
@media(max-width:620px){
  .term-list tr:not(.inline)>td:first-child{position:static}
  .term-list tr:not(.inline)>th:first-child{left:auto}
  .inline td{padding:6px}
}
</style>
