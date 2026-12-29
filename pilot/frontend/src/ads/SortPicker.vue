<script setup lang="ts">
import type { Filters } from './model'
defineProps<{fields:Record<string,string>}>()
const filters=defineModel<Filters>({required:true})
</script>
<template>
  <div class="sort">
    <label>排序
      <select :value="filters.sort" aria-label="排序指标" @change="filters={...filters,sort:($event.target as HTMLSelectElement).value}">
        <option v-for="(label,key) in fields" :key="key" :value="key">{{label}}</option>
      </select>
    </label>
    <button type="button" :title="filters.order==='desc'?'切换为升序':'切换为降序'"
            @click="filters={...filters,order:filters.order==='asc'?'desc':'asc'}">{{filters.order==='desc'?'↓ 降序':'↑ 升序'}}</button>
  </div>
</template>
<style scoped>
.sort,label{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);min-width:0}
.sort{margin-left:auto;flex-wrap:wrap}
button{font-size:12px;padding-inline:8px}
select{max-width:11em}
</style>
