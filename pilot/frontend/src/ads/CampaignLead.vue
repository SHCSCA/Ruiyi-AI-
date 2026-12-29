<script setup lang="ts">
import { channelLabel, isBrand } from '../ops/adLabels'
import { label, type Campaign } from './model'

defineProps<{row:Campaign;title:string;expandable:boolean;active:boolean;locked:boolean}>()
defineEmits<{toggle:[]}>()
</script>
<template>
  <component :is="expandable?'button':'div'" class="tree" :aria-expanded="expandable?active:undefined"
             :disabled="expandable?locked:undefined" @click="expandable&&!locked&&$emit('toggle')">
    <span class="fold" v-if="expandable" aria-hidden="true">›</span>
    <span v-else class="mark" aria-hidden="true"></span>
    <span class="text">
      <strong class="campaign-name" :title="title+' · '+row.campaign_id">{{title}}</strong>
      <small>
        <span class="channel" :class="{brand:isBrand(row.ad_type)}">{{channelLabel(row.ad_type)}}</span>
        <span v-if="isBrand(row.ad_type)">销售归因 14 天</span>
        <span v-else-if="row.method">{{label(row.method)}}</span>
        <span v-if="expandable">{{row.groups.length}} 组</span>
      </small>
    </span>
  </component>
</template>
<style scoped>
.tree{display:flex;align-items:center;width:clamp(212px,16vw,270px);gap:8px;justify-content:start;
  font-size:13px;color:var(--secondary);padding:4px;text-align:left;background:none;border:none}
button.tree:enabled:hover{background:var(--tint);color:var(--accent)}
.fold,.mark{flex:0 0 8px;color:var(--accent);font-size:23px;font-weight:400;transition:transform var(--fast)}
.mark{width:7px;height:7px;border-radius:50%;background:var(--aqua)}
.tree[aria-expanded=true] .fold{transform:rotate(90deg)}
.text{display:grid;gap:4px;min-width:0;line-height:1.45}
.campaign-name{white-space:normal;overflow-wrap:anywhere;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
small{display:flex;color:var(--muted);font-size:11px;align-items:center;gap:3px 5px;flex-wrap:wrap}
small span{white-space:nowrap}
small span+span::before{content:'·';margin-right:5px}
.channel{color:var(--accent);font-weight:600}
.channel.brand{color:var(--info)}
@media(max-width:1490px){.tree{width:204px}}
@media(max-width:1350px){.tree{width:176px}}
@media(max-width:920px){.tree{width:174px}}
@media(max-width:600px){.tree{width:156px}}
</style>
