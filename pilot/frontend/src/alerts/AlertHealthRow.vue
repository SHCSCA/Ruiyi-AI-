<script setup lang="ts">
import { ref } from 'vue'
import { can } from '../api'
import Icon from '../components/Icon.vue'
import ThumbImage from '../ops/ThumbImage.vue'
import type { HealthTarget } from './model'

defineProps<{target:HealthTarget}>()
const missing=ref(false)
</script>

<template>
  <li data-health-target :data-health-shared="target.asin?undefined:''">
    <span data-health-thumb class="thumb">
      <Icon v-if="!target.asin" name="workspace" :size="16"/>
      <ThumbImage v-else-if="can('matrix:read')&&!missing" :asin="target.asin" :size="44" @unavailable="missing=true"/>
      <span v-else class="missing">暂无图</span>
    </span>
    <span class="name" data-health-name :title="target.name">{{target.name}}</span>
    <span class="meta">
      <span v-show="target.asin" data-health-asin class="mono">{{target.asin}}</span>
      <span data-health-detail class="detail" :title="target.detail">{{target.detail}}</span>
    </span>
  </li>
</template>

<style scoped>
li{display:grid;align-items:center;grid-template-columns:28px minmax(0,1fr) auto;gap:2px 10px;
  font-size:12px;line-height:1.45;color:var(--secondary);min-width:0}
.thumb{width:28px;height:28px;display:grid;place-items:center;color:var(--muted);background:var(--subtle);
  box-shadow:inset 0 0 0 1px var(--line);border-radius:6px;overflow:hidden}
.thumb img{width:28px;height:28px;object-fit:contain}
.missing{white-space:nowrap;font-size:10px;letter-spacing:-1px}
.name,.detail{display:block;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.name{font-weight:550}
.meta{display:flex;gap:9px;align-items:center;color:var(--muted);min-width:0}
.mono{flex:none;background:var(--subtle);color:var(--secondary);padding:1px 5px;border-radius:4px;letter-spacing:.15px}
.detail{max-width:22cqi}
@container (max-width:490px) {
  li{grid-template-columns:28px minmax(0,1fr)}
  .thumb{grid-row:span 2}
  .detail{max-width:none}
}
</style>
