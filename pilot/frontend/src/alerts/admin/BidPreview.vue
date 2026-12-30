<script setup lang="ts">
import { computed, ref } from 'vue'
const base=ref<number|''>('')
const limit=ref<number|''>('')
const percent=ref<number|''>('')
const cents=(n:number)=>Math.round(n*100)
const valid=(n:number,min:number,max:number)=>n>=min&&n<=max&&cents(n)/100===n
const amounts=computed(()=>{
  if(base.value===''||percent.value===''||!valid(base.value,.01,1e5)||!valid(percent.value,-100,1e4)
     ||(limit.value!==''&&!valid(limit.value,.01,1e6)))return
  const numerator=cents(base.value)*(10000+cents(percent.value))
  const adjusted=numerator/1e6
  const applied=limit.value===''?adjusted:Math.min(adjusted,limit.value)
  return {price:applied.toFixed(2),capped:applied<adjusted}
})
</script>
<template>
  <details>
    <summary>按比例调整竞价 · 仅预演</summary>
    <p class="muted">用自行输入的金额查看计算结果，不会保存为核验规则或改动投放。</p>
    <form class="toolbar" @submit.prevent>
      <label class="field">原竞价（美元）
        <input required type="number" v-model.number="base" min="0.01" max="100000" step="0.01"/>
      </label>
      <label class="field">调整比例（% · 降低填负数）
        <input required type="number" v-model.number="percent" min="-100" max="10000" step="0.01"/>
      </label>
      <label class="field">最高不超过（美元，可选）
        <input type="number" v-model.number="limit" min="0.01" max="1000000" step="0.01"/>
      </label>
      <button type="submit" class="btn sm">核对输入</button>
      <output v-if="amounts" class="badge info">调整后约 {{'$'+amounts.price}}{{amounts.capped?' · 已按上限计算':''}}</output>
    </form>
  </details>
</template>
<style scoped>
details{border-top:1px solid var(--line);padding-top:12px}
summary{cursor:pointer;color:var(--accent);font-weight:600}
p,form{margin-top:8px}form{align-items:flex-end}
</style>
