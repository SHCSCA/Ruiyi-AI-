<script setup lang="ts">
import { computed, defineAsyncComponent, h, onMounted, onUnmounted, ref, type Component } from 'vue'
import { can } from '../api'
import StateFeedback from '../components/StateFeedback.vue'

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
const tabs = [
  { key: 'receipts', title: '收件监控与接口覆盖', component: lazy(() => import('./ReceiptsTab.vue')) },
  { key: 'reviews', title: '版本回溯与复核台账', component: lazy(() => import('./ReviewsTab.vue')) },
  { key: 'evidence', title: '原件核对与导出对账', component: lazy(() => import('./EvidenceTab.vue')) },
  { key: 'capacity', title: '存储容量与任务调度', component: lazy(() => import('./CapacityTab.vue')) },
  { key: 'settings', title: '规则与模型配置', component: lazy(() => import('./SettingsTab.vue')) },
].filter(tab => tab.key !== 'settings' || can('model:config'))
const hash = ref(location.hash.slice(1))
const active = computed(() => tabs.find(tab => tab.key === hash.value) ?? tabs[0])

function navigate() {
  if (location.hash === '#main') return
  hash.value = location.hash.slice(1)
  window.scrollTo({ top: 0 })
}
onMounted(() => window.addEventListener('hashchange', navigate))
onUnmounted(() => window.removeEventListener('hashchange', navigate))
</script>

<template>
  <section class="audit" aria-labelledby="audit-title">
    <h1 id="audit-title">数据审计与同步中心</h1>
    <nav aria-label="审计中心页签">
      <a v-for="tab in tabs" :key="tab.key" :href="'#' + tab.key"
        :aria-current="active.key === tab.key ? 'page' : undefined">{{ tab.title }}</a>
    </nav>
    <section :key="active.key" class="content" :aria-label="active.title">
      <component :is="active.component" />
    </section>
  </section>
</template>

<style scoped>
.audit { min-width:0 }
nav { display:flex; overflow:auto; margin:7px 0 20px; border-bottom:1px solid var(--control); gap:clamp(15px,2.2vw,38px) }
a {
  padding:12px 1px; position:relative; color:var(--muted); font-size:14px; font-weight:550;
  text-decoration:none; white-space:nowrap; transition:color var(--fast); outline-offset:-4px;
}
a::after {
  content:''; position:absolute; bottom:0; height:3px; left:0; right:0;
  background:var(--brand); border-radius:4px 4px 0 0; transform:scaleX(0);
  transition:transform 160ms var(--ease);
}
a:hover, a[aria-current] { color:var(--accent) }
a[aria-current]::after { transform:scaleX(1) }
.content { animation:surface-in 160ms var(--ease) }
</style>
