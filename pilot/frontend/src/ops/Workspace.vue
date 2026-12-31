<script setup lang="ts">
import { defineAsyncComponent, h, onMounted, onUnmounted, ref, watch, type Component } from 'vue'
import { ApiError } from '../api'
import StateFeedback from '../components/StateFeedback.vue'
import { allowed, useOps, previous, returnToIncident, cancelContext, validRange, shift, type View } from './context'
import { usePublicationPolling } from './publication'
import { useAlerts } from '../alerts/store'
import { incidentOverlay } from '../alerts/overlay'
const AlertDrawer=defineAsyncComponent(()=>import('../alerts/AlertDrawer.vue'))
const alerts=useAlerts()
const ops = useOps()
usePublicationPolling()
watch(()=>[ops.key,alerts.read,ops.selection.incidentId] as const,([,,id])=>{
  const target=alerts.read&&ops.ready ? id||'' : ''
  if(incidentOverlay.id!==target){
    incidentOverlay.members=''
    incidentOverlay.id=target
  }
},{immediate:true})
const error = ref('')
const denied = ref(false)
const busy = ref(true)
function page(loader: () => Promise<{default:Component}>) {
  return defineAsyncComponent({
    loader: async () => (await loader()).default,
    loadingComponent: () => h(StateFeedback, { state: 'loading' }),
    errorComponent: () => h(StateFeedback, { state: 'error', message: '页面加载失败，请重新打开。', onRetry: () => location.reload() }),
    delay: 140,
  })
}
const Review = page(() => import('../termsReview/ReviewView.vue'))
const pages: Record<View, Component> = {
  overview: page(() => import('../views/OverviewView.vue')),
  daily: page(() => import('../views/DailyView.vue')),
  matrix: page(() => import('../views/MatrixView.vue')),
  ads: page(() => import('../ads/AdsView.vue')),
  alerts: page(() => import('../alerts/AlertsView.vue')),
  terms: page(() => import('../ads/TermsView.vue')),
}
async function start() {
  busy.value = true
  error.value = ''
  denied.value = false
  try { await ops.refresh() }
  catch (e) {
    denied.value = e instanceof ApiError && e.status === 403
    error.value = e instanceof Error ? e.message : '请重试。'
  } finally { busy.value = false }
}
onMounted(() => {
  window.addEventListener('popstate', previous)
  void start()
})
onUnmounted(() => {
  window.removeEventListener('popstate', previous)
  cancelContext()
})
</script>
<template>
  <StateFeedback v-if="busy" state="loading" />
  <StateFeedback v-else-if="error" :state="denied?'forbidden':'error'" :message="error" @retry="start" />
  <StateFeedback v-else-if="ops.view==='alerts'&&!alerts.ready" state="loading" />
  <StateFeedback v-else-if="ops.view==='alerts'&&alerts.failed" state="error" message="预警暂时无法读取，其他功能可以继续使用。" @retry="alerts.reload"/>
  <StateFeedback v-else-if="!allowed(ops.view)" state="forbidden" title="403 · 无权查看这项业务" />
  <StateFeedback v-else-if="ops.view!=='alerts' && !ops.reviewing && ops.awaitingToday" state="empty"
    title="美西刚过零点，今日首轮数据同步中" message="同步完成后，今日数据会自动显示。">
    <button type="button" class="btn" data-view-yesterday
      @click="ops.setRange(ops.context.last_day,ops.context.last_day)">
      {{ ops.context.last_day===shift(ops.context.today,-1) ? '查看昨日' : '查看最近一天' }}
    </button>
    <button v-if="ops.view==='terms'" type="button" class="btn" @click="ops.navigate('terms',{review:true})">
      待审查词单
    </button>
  </StateFeedback>
  <StateFeedback v-else-if="ops.view!=='alerts' && !ops.reviewing && !validRange(ops.range.start_date,ops.range.end_date,ops.preset)" state="empty"
    title="所选区间的数据尚未齐备"
    :message="'可查范围为 '+ops.context.first_day+' 至 '+ops.context.last_day+'，请选择范围内的日期。'"/>
  <section v-else class="ops-body" :key="ops.key">
    <div v-if="alerts.read&&ops.selection.fromIncident" class="toolbar notice return">
      <button class="btn sm" @click="returnToIncident">← 返回预警详情</button>
      <span>正在查看与这条提醒相关的记录</span>
      <button class="btn ghost sm" @click="ops.selection.fromIncident=undefined">留在当前页</button>
    </div>
    <component :is="ops.reviewing ? Review : pages[ops.view]" />
  </section>
  <AlertDrawer v-if="ops.ready&&alerts.read&&!incidentOverlay.preferences&&incidentOverlay.id" :id="incidentOverlay.id" />
</template>
<style scoped>
.return{margin-bottom:14px}
.ops-body{animation:surface-in 150ms var(--ease);min-width:0}
</style>
