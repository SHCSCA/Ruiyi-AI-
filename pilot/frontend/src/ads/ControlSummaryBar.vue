<script setup lang="ts">
import type { ControlSummary } from './model'
defineProps<{summary:ControlSummary}>()
</script>
<template>
  <section class="ctrl-banner" aria-label="预算和操作核验汇总">
    <div class="ctrl-stat">
      <small>当前有效日预算</small>
      <strong>{{summary.current_budget||'待核实'}}</strong>
      <span>{{summary.current_controller||'来源待核实'}}</span>
    </div>
    <div class="ctrl-stat">
      <small>控制权与覆盖核验</small>
      <strong :class="{warning:summary.conflict_count>0}">{{summary.conflict_count?summary.conflict_count+' 次覆盖冲突':'未见冲突'}}</strong>
      <span>{{summary.conflict_summary}}</span>
    </div>
    <div class="ctrl-stat">
      <small>效果复盘可归因性</small>
      <strong>仅供过程观察</strong>
      <span>{{summary.attribution_summary}}</span>
    </div>
  </section>
</template>
<style scoped>
.ctrl-banner{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
.ctrl-stat{padding:10px 12px;background:var(--subtle);border:1px solid var(--line);
  border-radius:9px;overflow-wrap:anywhere;line-height:1.5}
small,span,strong{display:block}
small{color:var(--muted);font-size:11.5px}
strong{font-size:14px;margin:3px 0 2px}
span{color:var(--secondary);font-size:12px}
.warning{color:var(--warning)}
@media(max-width:640px){
  .ctrl-banner{grid-template-columns:1fr;gap:6px}
  .ctrl-stat{display:grid;grid-template-columns:auto 1fr;gap:3px 8px;align-items:center;padding:7px 10px}
  strong{margin:0;text-align:right;font-size:13px}
  span{grid-column:1/-1}
}
</style>
