<script setup lang="ts">
import type { Filters } from './model'
const props=defineProps<{filters:Filters;fields:Record<string,string>}>()
defineEmits<{sort:[field:string]}>()
function direction():'ascending'|'descending'|undefined{
  if(!Object.hasOwn(props.fields,props.filters.sort))return undefined
  return props.filters.order==='asc'?'ascending':'descending'
}
</script>
<template>
  <th class="num sortable" scope="col" :aria-sort="direction()">
    <template v-for="(title,field,i) in fields" :key="field">
      <span v-if="i" class="separator" aria-hidden="true">/</span>
      <button type="button" :class="{on:filters.sort===field}" :aria-label="'按'+title+'排序'"
              :title="filters.sort===field && filters.order==='desc'?'切换为升序':'切换为降序'"
              @click="$emit('sort',field)">
        {{title}}<span class="sort-icon" aria-hidden="true">{{filters.sort===field?(filters.order==='asc'?'↑':'↓'):'↕'}}</span>
      </button>
    </template>
  </th>
</template>
<style scoped>
.sortable{padding-block:5px}
.sortable button{font-size:inherit;font-weight:inherit;min-height:26px;gap:2px;padding:1px 0;
  color:inherit;background:transparent;border:0}
.sortable :is(button:hover,button.on){color:var(--accent);background:transparent}
.sort-icon{display:inline-block;width:11px;font-size:13px;opacity:.5;transition:opacity var(--t-fast) var(--ease-out)}
.on .sort-icon,button:hover .sort-icon{opacity:1}
.separator{margin-inline:4px;font-weight:400}
</style>
