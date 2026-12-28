<script setup lang="ts">
import { computed, ref } from 'vue'
import MetricFilters from '../ops/MetricFilters.vue'
import { can } from '../api'
import { display, emptyFilters, type Filters } from './model'

const props=defineProps<{modelValue:Filters; terms?:boolean; exportable:boolean; downloading:boolean; error:string; basic?:boolean}>()
const emit=defineEmits<{
  'update:modelValue':[filters:Filters]; editing:[value:boolean]; save:[]; reset:[]
}>()
const editing=ref(false)
const search=computed({get:()=>props.modelValue.search,set:v=>update({search:v})})
function update(change:Partial<Filters>) {
  emit('update:modelValue',{...props.modelValue,...change})
}
function lock(value:boolean) {
  editing.value=value
  emit('editing',value)
}
const controls = [
  {key:'status',label:'投放状态',choices:['ENABLED','PAUSED','ARCHIVED']},
  {key:'ad_type',label:'广告类型',choices:['SP','SB','SBV','SD']},
  {key:'method',label:'投放方式',choices:['AUTO','MANUAL_KW','MANUAL_ASIN']},
  {key:'budget_tool',label:'预算工具',choices:['TIMING','BID','RULE']},
] as const
const sortFields:Record<string,string>={spend:'花费',orders:'订单',sales:'销售额',clicks:'点击',acos:'ACOS',roas:'ROAS',name:'名称'}
function reset() {
  emit('update:modelValue',emptyFilters())
  emit('reset')
}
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
        <label class="sort">排序
          <select :value="modelValue.sort" @change="update({sort:($event.target as HTMLSelectElement).value})">
            <option v-for="(title,key) in sortFields" :key="key" :value="key">{{ title }}</option>
          </select>
          <button :title="modelValue.order==='desc'?'切换为升序':'切换为降序'" @click="update({order:modelValue.order==='asc'?'desc':'asc'})">
            {{ modelValue.order==='desc'?'↓ 降序':'↑ 升序' }}
          </button>
        </label>
        <MetricFilters :model-value="modelValue.metrics" @update:model-value="update({metrics:$event})" @editing="lock"/>
      </template>
      <button class="btn ghost" @click="reset">重置筛选</button>
      <button v-if="!basic && can('export:csv')" class="btn primary" :disabled="!exportable || editing" @click="emit('save')">
        {{ downloading?'正在导出…':'导出 CSV' }}
      </button>
    </div>
    <div v-if="!basic" class="toolbar">
      <label v-for="entry in controls" :key="entry.key">
        <select :aria-label="entry.label" :value="modelValue[entry.key]" @change="update({[entry.key]:($event.target as HTMLSelectElement).value})">
          <option value="">全部{{ entry.label }}</option>
          <option v-for="key in entry.choices" :key="key" :value="key">{{ display[key] }}</option>
        </select>
      </label>
      <div class="toolbar windows">
        <small class="muted">订单归因</small>
        <button v-for="n in [1,7,14,30]" :key="n" class="btn sm" :aria-pressed="modelValue.window===n" @click="update({window:n})">{{ n }} 天</button>
      </div>
    </div>
    <div v-if="!basic" class="toolbar quick">
      <button v-for="(name,key) in {'':'全部',over_target:'超目标 ACOS',waste:'有花费零订单',paused_timing:'已暂停仍绑分时'}" :key="key"
              :aria-pressed="modelValue.quick===key" @click="update({quick:key})">{{ name }}</button>
    </div>
    <span v-if="error" role="alert" class="notice warning">{{error}}</span>
  </div>
</template>
<style scoped>
.filters{display:grid;gap:11px}
.toolbar{gap:8px}
.search,.sort{display:flex;gap:6px;align-items:center;color:var(--muted);font-size:12px}
.search{position:relative;flex:1;min-width:min(245px,100%);max-width:530px}
.search svg{position:absolute;left:10px}
.search input[type=search]{width:100%;padding-left:33px}
select,button{font-size:12px}
.sort{margin-left:auto;gap:5px}
.sort button{padding-inline:8px}
.windows{gap:3px;margin-left:auto}
.windows small{margin-right:4px}
.quick button{border-radius:99px;padding:4px 11px;min-height:28px}
button[aria-pressed=true]{border-color:var(--aqua);background:var(--tint);color:var(--accent)}
</style>
