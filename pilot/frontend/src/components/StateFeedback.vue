<script setup lang="ts">
import Icon from './Icon.vue'
defineProps<{
  state: 'loading' | 'empty' | 'forbidden' | 'error'
  title?: string
  message?: string
}>()
defineEmits<{ retry: [] }>()
const labels = {
  empty: '暂无记录',
  forbidden: '无权查看此内容',
  error: '暂时无法读取数据',
  loading: '正在加载',
}
</script>

<template>
  <div v-if="state === 'loading'" class="skeleton" role="status" :aria-label="title || labels[state]">
    <div v-for="row in 4" :key="row"></div>
  </div>
  <div v-else class="feedback panel" :role="state === 'empty' ? 'status' : 'alert'">
    <Icon :name="state === 'empty' ? 'folder' : state === 'forbidden' ? 'lock' : 'error'" :size="28" />
    <h3>{{ title || labels[state] }}</h3>
    <p v-if="message">{{ message }}</p>
    <button v-if="state === 'error'" class="btn" type="button" @click="$emit('retry')">
      <Icon name="refresh" />重新加载
    </button>
    <slot />
  </div>
</template>

<style scoped>
.skeleton { display:grid; gap:18px; padding:25px; background:var(--surface); border-radius:12px }
.skeleton div { border-radius:6px; height:14px; background:var(--line); position:relative;overflow:hidden }
.skeleton div:first-child { width:23%; height:19px }
.skeleton div:last-child { width:63% }
.feedback { display:grid; justify-items:center; text-align:center; padding:44px 20px; gap:12px; color:var(--muted) }
.feedback h3 { color:var(--text) }
.skeleton div::after{content:'';position:absolute;inset:0;background:linear-gradient(110deg,transparent 15%,color-mix(in srgb,var(--surface) 65%,transparent),transparent 85%);animation:pulse 1.55s var(--ease-out) infinite}
@keyframes pulse { from{transform:translateX(-100%)} to{transform:translateX(100%)} }
</style>
