<script setup lang="ts">
import { computed } from 'vue'
const props = defineProps<{result:{ total:number; page_size:number; page:number }; locked?:boolean}>()
const emit=defineEmits<{go:[page:number,size:number]}>()
const pages=computed(()=>Math.max(1,Math.ceil(props.result.total/props.result.page_size)))
</script>
<template>
  <nav class="pager" aria-label="翻页">
    <span class="muted">共 {{ result.total.toLocaleString('zh-CN') }} 条</span>
    <div class="toolbar">
      <button class="btn sm" v-for="n in [20,50]" :key="n" :disabled="locked || result.page_size===n"
              :aria-pressed="result.page_size===n" @click="emit('go',1,n)">{{n}} 条/页</button>
    </div>
    <button class="btn sm" :disabled="locked || result.page<=1" @click="emit('go',result.page-1,result.page_size)">上一页</button>
    <span>{{result.page}} / {{pages}}</span>
    <button class="btn sm" :disabled="locked || result.page>=pages" @click="emit('go',result.page+1,result.page_size)">下一页</button>
  </nav>
</template>
<style scoped>
.pager{display:flex;align-items:center;gap:9px;justify-content:end;flex-wrap:wrap;font-size:12px}
.pager .muted{margin-right:auto}
.pager .toolbar{margin-right:7px;gap:4px}
.pager button[aria-pressed="true"]{color:var(--accent);border-color:var(--aqua);background:var(--tint);opacity:1}
</style>
