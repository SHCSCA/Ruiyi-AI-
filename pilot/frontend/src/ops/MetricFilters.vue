<script setup lang="ts">
import { computed, ref } from 'vue'
import DrawerSurface from '../components/DrawerSurface.vue'
import Icon from '../components/Icon.vue'
import { useEditGuard } from '../products/useEditGuard'
import UnsavedPrompt from '../products/UnsavedPrompt.vue'

const props = defineProps<{modelValue:Record<string,string>; disabled?:boolean; product?:boolean}>()
const emit = defineEmits<{ 'update:modelValue':[value:Record<string,string>]; editing:[open:boolean];apply:[] }>()
const drawer=ref<InstanceType<typeof DrawerSurface>>()
const draft = ref<Record<string,string>>({})
const fields = [
  {id:'spend',label:'广告花费',unit:'美元'}, {id:'clicks',label:'点击量',unit:'次'},
  {id:'orders',label:props.product?'总订单':'广告订单',unit:'单'}, {id:'acos',label:'ACOS',unit:'%'}, {id:'roas',label:'ROAS',unit:''},
]
const error = computed(() => {
  for (const item of fields) {
    const a=draft.value['min_'+item.id],b=draft.value['max_'+item.id]
    if (a!=null && b!=null && String(a)!=='' && String(b)!=='' && Number(a)>Number(b)) return item.label+'的下限不能高于上限。'
  }
  return ''
})
const visible=ref(false)
const changed=computed(()=>visible.value&&Object.keys({...draft.value,...props.modelValue}).some(
  k=>String(draft.value[k]??'').trim()!==(props.modelValue[k]??'')
))
const {asking,guard,keep,discard}=useEditGuard(()=>changed.value)
function open() {
  draft.value={...props.modelValue}
  visible.value=true
  emit('editing',true)
}
function close(){guard(()=>drawer.value?.close())}
function closed(){
  if (visible.value)emit('editing',false)
  visible.value=false
}
function apply() {
  if (error.value||asking.value) return
  const changes:Record<string,string>={}
  for (const [key,value] of Object.entries(draft.value)) {
    if (String(value).trim()) changes[key]=String(value).trim()
  }
  emit('update:modelValue',changes)
  emit('editing',false)
  emit('apply')
  drawer.value?.close()
}
</script>

<template>
  <button type="button" :disabled="disabled" class="filter" @click="open">
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
      <path d="M3 5h18l-7 8v6l-4 2v-8z"/>
    </svg>
    数值区间筛选<span v-if="Object.keys(modelValue).length" class="badge info">{{ Object.keys(modelValue).length }}</span>
  </button>
  <DrawerSurface v-if="visible" ref="drawer" @closed="closed" @dismiss="close" title-id="filter-title">
    <form class="stack" @submit.prevent="apply">
      <div class="panel-head">
        <h2 id="filter-title">数值区间筛选</h2>
        <button class="btn ghost sm" type="button" aria-label="关闭" @click="close"><Icon name="x" /></button>
      </div>
      <label v-for="item in fields" :key="item.id" class="field">
        <span>{{ item.label }} <span class="muted">{{ item.unit }}</span></span>
        <span class="interval">
          <input v-for="side in ['min','max']" :key="side" v-model="draft[side+'_'+item.id]" type="number"
            :aria-label="item.label+(side==='min'?'最低':'最高')" min="0" :step="['clicks','orders'].includes(item.id)?1:'any'"
            :placeholder="(product && item.id==='orders'?'总订单':'') + (side==='min'?'最低值':'最高值')" />
        </span>
      </label>
      <slot />
      <p v-if="error" role="alert" class="notice warning">{{ error }}</p>
      <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
      <footer v-else class="toolbar">
        <button v-if="Object.values(draft).some(v=>String(v).trim())" type="button" class="btn ghost" @click="draft={}">清空区间</button>
        <button type="button" @click="close">取消</button>
        <button class="btn primary" :disabled="!!error">应用筛选</button>
      </footer>
    </form>
  </DrawerSurface>
</template>

<style scoped>
.filter{background:var(--info-tint);color:var(--info);border-color:color-mix(in srgb,var(--info) 23%,transparent)}
form{min-height:100%;gap:22px}.field{gap:8px}.interval{display:grid;grid-template-columns:1fr 1fr;gap:10px}
footer{margin-top:auto;padding:18px 0 6px;border-top:1px solid var(--line);justify-content:end}
footer button.ghost{margin-right:auto}
.unsaved{flex:none;margin-top:auto}
</style>
