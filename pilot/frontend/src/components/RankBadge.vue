<script setup lang="ts">
import { computed } from 'vue'
import { place, rankText, rankTitle, type Position } from '../products/keywordData'

const props=defineProps<Position>()
const first=computed(()=>place(props.page)===1&&!!place(props.pageRank))
const text=computed(()=>rankText(props))
const empty=computed(()=>!place(props.rank)&&!(place(props.page)&&place(props.pageRank)))
</script>

<template>
  <span class="rank-badge" :class="{first,empty,pending:empty&&status==='unobserved',failed:empty&&status==='failed'}"
        :title="rankTitle(props)" :aria-label="rankTitle(props)">{{ text }}</span>
</template>

<style scoped>
.rank-badge{display:inline-flex;align-items:center;padding:2px 8px;border-radius:99px;line-height:1.5;
  font-size:12px;color:var(--secondary);background:var(--canvas);font-weight:650;white-space:nowrap;
  font-variant-numeric:tabular-nums;vertical-align:middle}
.first{background:color-mix(in srgb,var(--aqua) 44%,var(--surface));color:var(--accent);
  box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--brand) 25%,transparent)}
.empty{font-weight:400;background:none;color:var(--muted);padding-inline:1px;white-space:normal;overflow-wrap:anywhere}
.empty.pending{color:var(--warning)}
.empty.failed{color:var(--danger)}
</style>
