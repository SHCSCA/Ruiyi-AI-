<script setup lang="ts">
import { defineAsyncComponent, h, onMounted, onUnmounted, ref, type Component } from 'vue'
import { ApiError } from '../api'
import StateFeedback from '../components/StateFeedback.vue'
import { allowed, useOps, previous, cancelContext, validRange, type View } from './context'
import { usePublicationPolling } from './publication'
const ops = useOps()
usePublicationPolling()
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
const pages: Record<View, Component> = {
  overview: page(() => import('../views/OverviewView.vue')),
  daily: page(() => import('../views/DailyView.vue')),
  matrix: page(() => import('../views/MatrixView.vue')),
  ads: page(() => import('../ads/AdsView.vue')),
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
  <StateFeedback v-else-if="!allowed(ops.view)" state="forbidden" title="403 · 无权查看这项业务" />
  <StateFeedback v-else-if="!validRange(ops.range.start_date,ops.range.end_date,ops.preset)" state="empty"
    title="所选区间的数据尚未齐备" :message="ops.range.end_date>ops.context.last_day
      ? '美西换日后正在等待新数据，发布后将自动显示。也可以先查看昨日。'
      : '可查范围为 '+ops.context.first_day+' 至 '+ops.context.last_day+'，请选择范围内的日期。'"/>
  <section v-else class="ops-body" :key="ops.key">
    <component :is="pages[ops.view]" />
  </section>
</template>
<style scoped>
.ops-body{animation:surface-in 150ms var(--ease);min-width:0}
</style>
