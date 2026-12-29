<script setup lang="ts">
import { useId, ref } from 'vue'
defineProps<{text:string}>()
const id=useId()
const box=ref<HTMLElement>()
const anchor=ref<HTMLButtonElement>()
function show(){
  const el=box.value, rect=anchor.value?.getBoundingClientRect()
  if(!el||!rect)return
  const width=Math.min(window.innerWidth-24,268)
  el.style.width=width+'px'
  el.style.left=Math.max(12,Math.min(window.innerWidth-width-12,rect.left+rect.width/2-width/2))+'px'
  const above=rect.bottom>window.innerHeight-168
  el.style.top=above?'auto':rect.bottom+8+'px'
  el.style.bottom=above?window.innerHeight-rect.top+8+'px':'auto'
  el.style.transformOrigin=above?'bottom center':'top center'
  if(!el.matches(':popover-open'))el.showPopover?.()
}
function hide(){box.value?.hidePopover?.()}
</script>
<template>
  <span class="info-tip" @pointerenter="show" @pointerleave="hide" @keydown.esc.stop="hide">
    <button type="button" ref="anchor" :aria-describedby="id" aria-label="查看说明" @focus="show" @click.stop="show" @blur="hide">?</button>
    <span :id="id" ref="box" role="tooltip" popover="auto" class="tip-card">{{ text }}</span>
  </span>
</template>
<style scoped>
.info-tip{display:inline-flex;vertical-align:middle;margin-inline:3px}
.info-tip button{padding:0;width:17px;height:17px;min-height:0;border-radius:50%;font:600 11px/1 system-ui;color:var(--muted);cursor:help}
.tip-card{position:fixed;inset:auto;margin:0;padding:10px 12px;border:1px solid var(--line);border-radius:9px;
  font:12px/1.65 system-ui;white-space:normal;color:var(--secondary);background:var(--surface);box-shadow:var(--pop);pointer-events:none}
</style>
