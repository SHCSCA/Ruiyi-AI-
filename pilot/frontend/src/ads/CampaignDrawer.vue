<script setup lang="ts">
import { computed, defineAsyncComponent, ref, onBeforeUnmount } from 'vue'
import DrawerSurface from '../components/DrawerSurface.vue'
import EntityPicker from '../ops/EntityPicker.vue'
import DateBar from '../ops/DateBar.vue'
import { useOps, type Entity } from '../ops/context'
import Icon from '../components/Icon.vue'
import PublicationStatus from '../components/PublicationStatus.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import { toast } from '../motion'
import { channelLabel, entityAdName } from '../ops/adLabels'
import type { Detail, DrawerTab } from './model'
const Hourly = defineAsyncComponent(()=>import('./HourlyPanel.vue'))
const Placement = defineAsyncComponent(()=>import('./PlacementPanel.vue'))
const Timeline = defineAsyncComponent(()=>import('./TimelinePanel.vue'))
const props=defineProps<{detail:Detail}>()
const emit=defineEmits<{close:[]}>()
const ops=useOps()
const element=ref<InstanceType<typeof DrawerSurface>>()
const grouped=props.detail.ad_type==='SP' && !!props.detail.group_id
const tab=ref<DrawerTab>(grouped?props.detail.tab || 'hourly-performance':'timeline')
const initial={id:props.detail.group_id,name:props.detail.group}
const group=ref(initial)
const tabs=([
  {value:'hourly-performance',label:'分时预算策略'},
  {value:'placements',label:'广告位表现与加价'},
  {value:'timeline',label:'操作时间轴'},
] as const).filter(entry=>entry.value==='timeline'?props.detail.has_timeline!==false:grouped)
function chooseTab(key:string|number) {
  if (key==='hourly-performance' || key==='placements' || key==='timeline') tab.value=key
}
const scope=computed(()=>({parent_asin:props.detail.parent_asin,child_asin:props.detail.child_asin,
  campaign_id:props.detail.campaign_id}))
const params=computed(()=>({...ops.range,...scope.value,group_id:group.value.id,
  ad_type:grouped?undefined:props.detail.ad_type}))
const path=computed(()=>'campaigns/'+encodeURIComponent(props.detail.campaign_id)+'/'+tab.value)
const initialDay=computed(()=>group.value.id===props.detail.group_id?props.detail.day:undefined)
const copied=ref(false)
let timer:number
async function copy() {
  clearTimeout(timer)
  try {
    await navigator.clipboard.writeText(props.detail.campaign_id)
    copied.value=true
    toast('已复制活动编号')
  } catch { copied.value=false;toast('复制受限，请手动复制活动编号') }
  timer=window.setTimeout(()=>{copied.value=false},1500)
}
function change(item:Entity|null) {
  group.value=item?{id:item.id,name:entityAdName(item,'group')}:initial
}
function close() {
  element.value?.close()
}
onBeforeUnmount(()=>clearTimeout(timer))
</script>

<template>
  <DrawerSurface ref="element" title-id="drawer-title" wide @dismiss="close" @closed="emit('close')">
    <div class="sheet">
      <header>
        <div class="panel-head">
          <div class="name">
            <h2 id="drawer-title" :title="detail.name+' · '+detail.campaign_id">{{detail.name}}</h2>
            <button class="btn sm code" @click="copy" :title="'复制活动编号 '+detail.campaign_id" :class="{copied}">
              <span v-if="copied" class="tick">✓ 已复制</span>
              <span v-else>复制编号</span>
            </button>
          </div>
          <button class="btn sm ghost" aria-label="关闭" @click="close"><Icon name="x"/></button>
        </div>
        <div class="toolbar">
          <EntityPicker v-if="grouped" kind="group" label="广告组" :params="scope"
                        :value="group.name" :selected-id="group.id" @pick="change"/>
          <template v-else>
            <span class="badge info">{{channelLabel(detail.ad_type)}}</span>
            <span class="portfolio" v-if="detail.portfolio_name && !/^\d+$/.test(detail.portfolio_name.trim())">{{detail.portfolio_name}}</span>
          </template>
          <PublicationStatus class="publication-clock"/>
        </div>
        <DateBar compact/>
        <SegmentedControl v-if="tabs.length>1" variant="tabs" label="广告活动详情" :options="tabs"
            :model-value="tab" @update:model-value="chooseTab"/>
      </header>
      <main :key="tab">
        <Hourly v-if="tab==='hourly-performance'" :path="path" :query="params" :initial-day="initialDay"/>
        <Placement v-else-if="tab==='placements'" :path="path" :query="params" :window="detail.window"/>
        <Timeline v-else :path="path" :query="params" :activity-only="!grouped"/>
      </main>
    </div>
  </DrawerSurface>
</template>
<style scoped>
.sheet{height:100%;display:flex;flex-direction:column}
header{flex:none;border-bottom:1px solid var(--line);padding:18px 22px 0;background:var(--surface);max-height:48dvh;overflow:auto}
.toolbar{margin-bottom:9px}.toolbar+ :deep(.dates){margin-bottom:8px}
.panel-head{margin-bottom:10px}
.portfolio{white-space:normal;overflow-wrap:anywhere;color:var(--secondary)}
.publication-clock{margin-inline-start:auto}
.name{display:flex;flex:1;min-width:0;align-items:center;gap:10px}
h2{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.code{background:var(--canvas);border:none;color:var(--muted);font-size:11px;flex:0 0 72px}
.code.copied{background:var(--success-tint);color:var(--success)}
.tick{animation:ad-tick var(--t-fast) var(--ease-spring)}
@keyframes ad-tick{from{transform:scale(.8)}to{transform:scale(1)}}
main{padding:16px 20px 32px;overflow:auto;overscroll-behavior:contain;flex:1;animation:ad-tab 140ms var(--ease-out)}
@keyframes ad-tab{from{opacity:0;transform:translateY(4px)}}
@media(max-width:700px){header{padding:14px 12px 0}main{padding:10px}.sheet{min-width:0}}
</style>
