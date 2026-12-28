<script setup lang="ts">
import { computed } from 'vue'
const props = defineProps<{page:number; pageSize:number; total:number; disabled:boolean}>()
defineEmits<{ page:[value:number]; resize:[size:number] }>()
const last = computed(() => Math.max(1,Math.ceil(props.total / props.pageSize)))
</script>
<template>
  <div class="pager">
    <span>共 {{ total }} 项</span>
    <div class="segments" role="group" aria-label="每页显示数量">
      <button v-for="n in [20,50]" :key="n" :disabled="disabled" :aria-pressed="pageSize===n"
              @click="$emit('resize',n)">{{ n }} 项</button>
    </div>
    <button class="btn sm" :disabled="disabled || page<=1" @click="$emit('page', page-1)">上一页</button>
    <span>{{ page }} / {{ last }}</span>
    <button class="btn sm" :disabled="disabled || page>=last" @click="$emit('page', page+1)">下一页</button>
  </div>
</template>
<style scoped>
.pager{display:flex;align-items:center;justify-content:flex-end;gap:12px;flex-wrap:wrap;font-size:12px;color:var(--muted)}
</style>
