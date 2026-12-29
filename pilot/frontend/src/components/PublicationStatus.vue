<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue'
import { can } from '../api'
import { serverNow, useOps } from '../ops/context'
import { ageLabel, publicationTitle, refreshingToday, refreshToday } from '../ops/publication'
import Icon from './Icon.vue'

const ops=useOps()
const title=computed(()=>publicationTitle(ops.context.published_at))
const text=ref('')
let tick:number|undefined
function clock(){
  clearTimeout(tick)
  const label=ageLabel(ops.context.published_at,serverNow())
  text.value=label.text
  // Update the label at its publication-minute boundary, independently of the network.
  tick=window.setTimeout(clock,label.next)
}
watch([()=>ops.context.published_at,()=>ops.context.server_time],clock,{immediate:true})
onScopeDispose(()=>clearTimeout(tick))
</script>
<template>
  <div class="publication">
    <time class="fresh" tabindex="0" :datetime="ops.context.published_at" :title="title"
          :aria-label="text+'，'+title" :data-published-at="ops.context.published_at"
          :data-release-id="ops.context.release_id">{{text}}</time>
    <button v-if="can('overview:read')" type="button" class="btn sm ghost refresh-today" data-refresh-today
        :aria-busy="refreshingToday" :disabled="refreshingToday" @click="refreshToday">
      <Icon name="refresh" :size="14"/>{{refreshingToday?'刷新中…':'刷新今日'}}
    </button>
  </div>
</template>
<style scoped>
.publication,.fresh{display:inline-flex;align-items:center;gap:5px;min-width:0}
.publication{flex-wrap:wrap;gap:3px}
.fresh{padding:3px 9px;font-size:12px;font-weight:500;white-space:nowrap;
  color:var(--accent);background:var(--tint);border-radius:6px;cursor:help}
.fresh::before{content:'';width:6px;height:6px;background:var(--brand);border-radius:50%}
.refresh-today{min-width:86px;padding-inline:7px;white-space:nowrap}
.refresh-today[aria-busy=true]{opacity:.85;cursor:progress}
@media(prefers-reduced-motion:no-preference){
  .refresh-today[aria-busy=true] :deep(svg){animation:refresh-spin .8s linear infinite}
}
@keyframes refresh-spin{to{transform:rotate(360deg)}}
</style>
