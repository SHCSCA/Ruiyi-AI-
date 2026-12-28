<script setup lang="ts">
import { computed } from 'vue'
const props=defineProps<{page:number;size:number;total:number}>()
defineEmits<{page:[value:number]}>()
const pages=computed(()=>Math.max(1,Math.ceil(props.total/props.size)))
</script>
<template>
  <div v-if="total" class="toolbar rb-pager">
    <span>共 {{total}} 条</span>
    <template v-if="pages>1">
      <button class="btn sm" type="button" :disabled="page<=1" @click="$emit('page',page-1)">上一页</button>
      <span>{{page}} / {{pages}}</span>
      <button class="btn sm" type="button" :disabled="page>=pages" @click="$emit('page',page+1)">下一页</button>
    </template>
  </div>
</template>
<style scoped>
.rb-pager{justify-content:flex-end;color:var(--muted);font-size:12px}
</style>
