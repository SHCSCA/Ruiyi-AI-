<script setup lang="ts">
import { number,pct,usd,type Metric } from './model'
defineProps<{row:Metric}>()
</script>
<template>
  <template v-if="row.has_activity===false">
    <td v-for="n in 5" :key="n" class="num muted" title="所选日期仅有配置信息，未收到表现数据">—</td>
  </template>
  <template v-else>
    <td class="num">{{ number(row.impressions) }}<div class="muted">{{ number(row.clicks) }} 点击</div></td>
    <td class="num"><strong>{{ usd(row.spend) }}</strong></td>
    <td class="num">{{ usd(row.sales) }}<div class="muted">{{ number(row.orders) }} 单</div></td>
    <td class="num" :class="{over:row.over_target}">{{ pct(row.acos) }}</td>
    <td class="num">{{ number(row.roas,2) }}</td>
  </template>
</template>
<style scoped>strong{color:var(--info)}.over{color:var(--danger);font-weight:700}</style>
