<script setup lang="ts">
import { computed, ref } from 'vue'
import MetricFilters from '../ops/MetricFilters.vue'
import { can } from '../api'
import { useOps } from '../ops/context'
import { attribution, campaignSort, changed, display, sortFields, type Filters } from './model'
import SegmentedControl from '../components/SegmentedControl.vue'
import SortPicker from './SortPicker.vue'

const props=defineProps<{modelValue:Filters; terms?:boolean; exportable:boolean; downloading:boolean; error:string; basic?:boolean; scopeActive?:boolean}>()
const emit=defineEmits<{
  'update:modelValue':[filters:Filters]; editing:[value:boolean]; save:[]; reset:[]
}>()
const editing=ref(false)
const ops=useOps()
const filters=computed({get:()=>props.modelValue,set:value=>emit('update:modelValue',value)})
const search=computed({get:()=>props.modelValue.search,set:v=>update({search:v})})
function update(change:Partial<Filters>) {
  emit('update:modelValue',{...props.modelValue,...change})
}
function lock(value:boolean) {
  editing.value=value
  emit('editing',value)
}
const controls = computed(()=>[
  {key:'status',label:'投放状态',choices:['ENABLED','PAUSED','ARCHIVED']},
  {key:'ad_type',label:'广告类型',choices:ops.context.ad_types??[]},
  {key:'method',label:'投放方式',choices:['AUTO','MANUAL_KW','MANUAL_ASIN']},
  {key:'budget_tool',label:'预算工具',choices:['TIMING','BID','RULE']},
].filter(entry=>entry.key!=='ad_type'||entry.choices.length>1) as
  {key:'status'|'method'|'budget_tool'|'ad_type';label:string;choices:string[]}[])
const quick=[
  {value:'',label:'全部'}, {value:'over_target',label:'超目标 ACOS'},
  {value:'waste',label:'有花费零订单'}, {value:'paused_timing',label:'已暂停仍绑分时'},
]
</script>
<template>
  <div class="filters">
    <div class="toolbar">
      <label class="search">
        <svg viewBox="0 0 24 24" width="16" height="16" stroke="currentColor" stroke-width="2" fill="none" aria-hidden="true">
          <circle cx="10" cy="10" r="7"/><path d="M15 15l6 6"/>
        </svg>
        <input type="search" :aria-label="terms?'搜索词筛选':'搜索活动'" maxlength="1500" v-model="search"
         :placeholder="terms?'输入关键词，多个用逗号分隔':'活动名、编号或 ASIN，多个用逗号分隔'" />
      </label>
      <template v-if="!basic">
        <SortPicker v-model="filters" :fields="terms?sortFields:campaignSort"/>
        <MetricFilters :model-value="modelValue.metrics" @update:model-value="update({metrics:$event})" @editing="lock"/>
      </template>
      <Transition name="motion-optional"><button v-if="changed(modelValue)||scopeActive" class="btn ghost" @click="emit('reset')">重置筛选</button></Transition>
      <button v-if="!basic && can('export:csv')" class="btn primary" :disabled="!exportable || editing" @click="emit('save')">
        {{ downloading?'正在导出…':'导出 CSV' }}
      </button>
    </div>
    <div v-if="!basic" class="toolbar">
      <label v-for="entry in controls" :key="entry.key">
        <select :aria-label="entry.label" :value="modelValue[entry.key]" @change="update({[entry.key]:($event.target as HTMLSelectElement).value})">
          <option value="">全部{{ entry.label }}</option>
          <option v-for="key in entry.choices" :key="key" :value="key">{{ display[key] || key }}</option>
        </select>
      </label>
      <div class="toolbar windows">
        <small class="muted">订单归因</small>
        <SegmentedControl label="订单归因" :model-value="modelValue.window" :options="attribution"
                          @update:model-value="update({window:Number($event)})"/>
      </div>
    </div>
    <div v-if="!basic" class="toolbar quick">
      <SegmentedControl label="快速筛选" :model-value="modelValue.quick" :options="quick"
                        @update:model-value="update({quick:String($event)})"/>
    </div>
    <span v-if="error" role="alert" class="notice warning">{{error}}</span>
  </div>
</template>
<style scoped>
.filters{display:grid;grid-template-columns:minmax(0,1fr);min-width:0;gap:11px}
.toolbar{gap:8px}
.search{display:flex;gap:6px;align-items:center;color:var(--muted);font-size:12px}
.search{position:relative;flex:1;min-width:min(245px,100%);max-width:530px}
.search svg{position:absolute;left:10px}
.search input[type=search]{width:100%;padding-left:33px}
select,button{font-size:12px}
.windows{gap:3px;margin-left:auto}
.windows small{margin-right:4px}
@media(max-width:730px){.windows{margin-left:0}.quick{max-width:100%}}
</style>
