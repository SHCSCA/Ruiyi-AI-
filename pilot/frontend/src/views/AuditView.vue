<script setup lang="ts">
import {vSlide} from '../motion'
import { computed, defineAsyncComponent, h, nextTick, onMounted, onUnmounted, ref, watch, type Component } from 'vue'
import { can } from '../api'
import StateFeedback from '../components/StateFeedback.vue'
import { useAlerts } from '../alerts/store'
import { useEditGuard } from '../products/useEditGuard'
import UnsavedPrompt from '../products/UnsavedPrompt.vue'

function lazy(loader: () => Promise<{ default: Component }>) {
  return defineAsyncComponent({
    loader: async () => (await loader()).default,
    delay: 120,
    loadingComponent: () => h(StateFeedback, { state: 'loading' }),
    errorComponent: () => h(StateFeedback, {
      state: 'error', title: '无法加载页签', message: '请重新载入当前页面。',
      onRetry: () => location.reload(),
    }),
  })
}
const alerts=useAlerts()
const definitions = [
  { key: 'receipts', title: '收件监控与接口覆盖', component: lazy(() => import('./ReceiptsTab.vue')) },
  { key: 'reviews', title: '版本回溯与复核台账', component: lazy(() => import('./ReviewsTab.vue')) },
  { key: 'evidence', title: '原件核对与导出对账', component: lazy(() => import('./EvidenceTab.vue')) },
  { key: 'capacity', title: '存储容量与任务调度', component: lazy(() => import('./CapacityTab.vue')) },
  { key: 'settings', title: '规则与模型配置', component: lazy(() => import('./SettingsTab.vue')) },
  { key: 'alert-rules', title: '预警规则与分时', component: lazy(() => import('../alerts/admin/AlertRules.vue')) },
  { key: 'alert-notifications', title: '通知通道与发送台账',
    component: lazy(() => import('../alerts/notifications/NotificationCenter.vue')) },
].filter(tab => tab.key !== 'settings' || can('model:config'))
const tabs=computed(()=>definitions.filter(tab=>!tab.key.startsWith('alert-')||alerts.admin))
const nav=ref<HTMLElement>()
const hash = ref(location.hash.slice(1))
const active = computed(() => tabs.value.find(tab => tab.key === hash.value) ?? tabs.value[0])
const editing=ref(false)
const busy=ref(false)
const {asking,keep,discard,guard}=useEditGuard(()=>editing.value,()=>busy.value)
const protectedTab=computed(()=>definitions.find(t=>t.key===hash.value&&t.key.startsWith('alert-')))
const editMode=computed(()=>!!protectedTab.value&&alerts.admin)
function updateForm(dirty:boolean,locked:boolean){editing.value=dirty;busy.value=locked}
watch(editMode,active=>{if(!active)updateForm(false,false)})
function keepTabVisible(){
  const bar=nav.value
  const link=bar?.querySelector<HTMLElement>('a[aria-current="page"]')
  if(!bar||!link||bar.scrollWidth<=bar.clientWidth)return
  const left=link.offsetLeft
  const right=left+link.offsetWidth
  if(left<bar.scrollLeft)bar.scrollLeft=left
  else if(right>bar.scrollLeft+bar.clientWidth)bar.scrollLeft=right-bar.clientWidth
}
watch(active,()=>void nextTick(keepTabVisible))

function navigate() {
  if (location.hash === '#main') return
  if(editMode.value&&(editing.value||busy.value)&&location.hash!=='#'+hash.value){
    const next=location.hash
    history.replaceState(history.state,'','#'+hash.value)
    guard(()=>{
      updateForm(false,false)
      history.replaceState(history.state,'',next||location.pathname)
      navigate()
    })
    return
  }
  hash.value = location.hash.slice(1)
  window.scrollTo({ top: 0 })
}
const layout=new ResizeObserver(keepTabVisible)
onMounted(()=>{
  if(nav.value)layout.observe(nav.value)
  window.addEventListener('hashchange',navigate)
})
onUnmounted(()=>{
  layout.disconnect()
  window.removeEventListener('hashchange',navigate)
})
</script>

<template>
  <section class="audit" aria-labelledby="audit-title">
    <h1 id="audit-title">数据审计与同步中心</h1>
    <nav ref="nav" v-slide class="slide-track slide-tabs" aria-label="审计中心页签">
      <a v-for="tab in tabs" :key="tab.key" :href="'#' + tab.key"
        :aria-current="active.key === tab.key ? 'page' : undefined">{{ tab.title }}</a>
    </nav>
    <StateFeedback v-if="protectedTab&&!alerts.admin"
        :state="!alerts.ready?'loading':alerts.failed?'error':'forbidden'"
        :title="protectedTab.title" @retry="alerts.reload"/>
    <section v-else :key="active.key" class="content" :aria-label="active.title">
      <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
      <component v-if="editMode" :is="active.component" @form="updateForm"/>
      <component v-else :is="active.component" />
    </section>
  </section>
</template>

<style scoped>
.audit { min-width:0 }
nav { margin:7px 0 20px }
.content { animation:surface-in 140ms var(--ease-out) }
</style>
