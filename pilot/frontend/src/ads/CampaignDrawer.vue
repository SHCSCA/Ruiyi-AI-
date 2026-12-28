<script setup lang="ts">
import { computed, defineAsyncComponent, ref, onMounted, onBeforeUnmount, watch } from 'vue'
import EntityPicker from '../ops/EntityPicker.vue'
import { useOps, type Entity } from '../ops/context'
import Icon from '../components/Icon.vue'
import type { Detail, DrawerTab } from './model'
const Hourly = defineAsyncComponent(()=>import('./HourlyPanel.vue'))
const Placement = defineAsyncComponent(()=>import('./PlacementPanel.vue'))
const Timeline = defineAsyncComponent(()=>import('./TimelinePanel.vue'))
const props=defineProps<{detail:Detail}>()
const emit=defineEmits<{close:[]}>()
const ops=useOps()
const element=ref<HTMLDialogElement>()
const tab=ref<DrawerTab>(props.detail.tab || 'hourly-performance')
const group=ref({ id:props.detail.group_id, name:props.detail.group })
const tabs=[
  {key:'hourly-performance',title:'分时预算策略'},
  {key:'placements',title:'广告位表现与加价'},
  {key:'timeline',title:'操作时间轴'},
] as const
const scope=computed(()=>({parent_asin:props.detail.parent_asin,child_asin:props.detail.child_asin,
  campaign_id:props.detail.campaign_id}))
const params=computed(()=>({...ops.range,...scope.value,group_id:group.value.id}))
const path=computed(()=>'campaigns/'+encodeURIComponent(props.detail.campaign_id)+'/'+tab.value)
const initialDay=computed(()=>group.value.id===props.detail.group_id?props.detail.day:undefined)
const opening=ref(false)
const copied=ref('')
let timer:number
async function copy() {
  clearTimeout(timer)
  try {
    await navigator.clipboard.writeText(props.detail.campaign_id)
    copied.value='已复制'
  } catch { copied.value='请手动复制' }
  timer=window.setTimeout(()=>{copied.value=''},1500)
}
function change(item:Entity|null) {
  group.value=item?{id:item.id,name:item.label}:{id:props.detail.group_id,name:props.detail.group}
}
function close() {
  if (opening.value) return
  opening.value=true
  const panel=element.value
  if (panel && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
    const animation=panel.animate([{transform:'translateX(0)'},{transform:'translateX(100%)'}],{
      duration:140,easing:'ease-in',fill:'forwards',
    })
    animation.onfinish=()=>panel.close()
  } else panel?.close()
}
watch(ops.range,()=>emit('close'))
onMounted(()=>element.value?.showModal())
onBeforeUnmount(()=>clearTimeout(timer))
</script>

<template>
  <dialog ref="element" class="detail" @close="emit('close')" @cancel.prevent="close" @click.self="close" aria-labelledby="drawer-title">
    <div class="sheet">
      <header>
        <div class="panel-head">
          <div class="name">
            <h2 id="drawer-title" :title="detail.name">{{detail.name}}</h2>
            <button class="btn sm mono code" @click="copy" title="复制活动编号">{{ copied || detail.campaign_id+' ⧉' }}</button>
          </div>
          <button class="btn sm" @click="close" autofocus><Icon name="x" :size="14"/>关闭</button>
        </div>
        <div class="toolbar">
          <EntityPicker kind="group" label="广告组" :params="scope" :value="group.name" @pick="change"/>
          <span class="muted">美西 {{ops.range.start_date}} 至 {{ops.range.end_date}}</span>
        </div>
        <nav role="group" aria-label="广告活动详情">
          <button v-for="t in tabs" :key="t.key" :aria-pressed="tab===t.key" @click="tab=t.key">{{ t.title }}</button>
        </nav>
      </header>
      <main :key="tab+group.id">
        <Hourly v-if="tab==='hourly-performance'" :path="path" :query="params" :initial-day="initialDay"/>
        <Placement v-else-if="tab==='placements'" :path="path" :query="params" :window="detail.window"/>
        <Timeline v-else :path="path" :query="params"/>
      </main>
    </div>
  </dialog>
</template>
<style scoped>
dialog.detail{inset:0 0 0 auto;margin:0;width:min(970px,96vw);height:100dvh;max-height:100dvh;padding:0;border:none;border-radius:17px 0 0 17px;background:var(--canvas);overflow:hidden;animation:drawer-in 215ms var(--ease)}
.sheet{height:100%;display:flex;flex-direction:column}
header{flex:none;border-bottom:1px solid var(--line);padding:18px 22px 0;background:var(--surface)}
.panel-head{margin-bottom:10px}
.name{display:flex;flex:1;min-width:0;align-items:center;gap:10px}
h2{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.code{background:var(--canvas);border:none;color:var(--muted);font-size:11px}
nav{display:flex;align-items:center;margin-top:10px;gap:12px;overflow-x:auto}
nav button{font-weight:600;border:0;border-radius:0;padding:9px 5px 12px;position:relative;white-space:nowrap;color:var(--muted)}
nav button::after{content:'';position:absolute;bottom:0;inset-inline:0;background:var(--brand);height:3px;border-radius:5px;transform:scaleX(0);transition:transform var(--fast)}
nav button[aria-pressed=true]{color:var(--accent);background:transparent}
nav button[aria-pressed=true]::after{transform:scaleX(1)}
main{padding:16px 20px 32px;overflow:auto;overscroll-behavior:contain;flex:1;animation:surface-in var(--fast)}
@keyframes drawer-in{from{opacity:.5;transform:translateX(64px)}to{opacity:1;transform:none}}
</style>
