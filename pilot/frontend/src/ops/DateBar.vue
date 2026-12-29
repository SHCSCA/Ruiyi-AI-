<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { dates, shift, useOps, validRange, type Preset, type Entity } from './context'
import EntityPicker from './EntityPicker.vue'
import Icon from '../components/Icon.vue'

import SegmentedControl from '../components/SegmentedControl.vue'
import InfoTip from '../components/InfoTip.vue'
import UnsavedPrompt from '../products/UnsavedPrompt.vue'
import {useEditGuard} from '../products/useEditGuard'
defineProps<{compact?:boolean}>()
const titleId=useId()
const ops = useOps()
const form = ref<HTMLDialogElement>()
const first = ref('')
const last = ref('')
const options: {key: Preset; label: string}[] = [
  { key:'today', label:'今日' }, { key:'yesterday', label:'昨日' }, { key:'7d', label:'近7天' },
  { key:'30d', label:'近30天' }, { key:'month', label:'本月' }, { key:'lastMonth', label:'上月' },
  { key:'year', label:'今年' }, { key:'365d', label:'近一年' }, { key:'custom', label:'自定义' },
]
const count = computed(() => dates(ops.range.start_date,ops.range.end_date))
const rolling = computed(() => ops.range.end_date >= shift(ops.context.today, -2))
const customValid = computed(() => validRange(first.value,last.value))
const unfinished = computed(() => ops.range.end_date > ops.context.closed_through)
const notice = ref('')
const editing=ref(false)
const {asking,guard,keep,discard}=useEditGuard(()=>editing.value &&
  (first.value!==ops.range.start_date || last.value!==ops.range.end_date))
function dismiss(){ guard(()=>form.value?.close()) }
function open() {
  first.value = ops.range.start_date
  last.value = ops.range.end_date
  editing.value=true
  form.value?.showModal()
}
function select(key: Preset) {
  if (key === 'custom') { open(); return }
  const { first_day, closed_through, today } = ops.context
  const month = today.slice(0,7) + '-01'
  let end = closed_through
  let start = end
  switch (key) {
    case 'today': end = start = today; break
    case 'yesterday': end = start = shift(today,-1); break
    case 'lastMonth': end = shift(month,-1); start = end.slice(0,7)+'-01'; break
    case 'month': start = month; if (end < start) end = today; break
    case 'year': start = today.slice(0,4)+'-01-01'; if (end < start) end = today; break
    case '7d': case '30d': case '365d': start = shift(end,1-parseInt(key,10)); break
  }
  if (start < first_day && end >= first_day) start = first_day
  if (dates(start,end) > 365) start = shift(end,-364)
  if (!validRange(start,end)) {
    notice.value = '该日期尚无可用数据，请选择其他日期。'
    return
  }
  ops.setRange(start,end,key)
  notice.value = ''
}
function apply() {
  if (!customValid.value) return
  ops.setRange(first.value,last.value)
  notice.value = ''
  form.value?.close()
}
function pick(item: Entity|null) {
  ops.setCategory(item?.id ?? null, item?.label)
}
</script>
<template>
  <div class="dates">
    <SegmentedControl class="presets" :class="{intraday:unfinished}" label="美西日期范围" :model-value="ops.preset"
      :options="options.map(p=>({value:p.key,label:p.label}))" @select="select" />
    <button class="range" @click="open" title="按美西业务日选择区间">
      {{ ops.range.start_date }} 至 {{ ops.range.end_date }} <Icon name="down" :size="13"/>
    </button>
    <EntityPicker v-if="!compact" kind="category" label="品类" :value="ops.categoryLabel" @pick="pick" />
    <span v-if="!compact" class="muted span">{{ count }} 天</span>
    <span v-if="rolling" :class="['badge',unfinished?'live':'muted']">{{ unfinished ? '含今日盘中' : '近期数据' }}
      <InfoTip text="今日数据仍在更新，最近几天的广告订单会随领星归因继续补入。"/>
    </span>
    <span role="alert" v-if="notice" class="muted">{{ notice }}</span>
  </div>
  <dialog ref="form" :aria-labelledby="titleId" @cancel.prevent="dismiss" @close="editing=false">
    <form class="stack" @submit.prevent="apply">
      <div class="panel-head"><h2 :id="titleId">自定义统计区间</h2>
        <button type="button" class="btn ghost sm" aria-label="关闭" @click="dismiss"><Icon name="x"/></button></div>
      <p class="muted">按美西业务日选择，最长 365 天。</p>
      <div class="days">
        <label class="field">开始日期<input type="date" v-model="first" required :min="ops.context.first_day" :max="ops.context.last_day" /></label>
        <label class="field">结束日期<input type="date" v-model="last" required :min="first || ops.context.first_day" :max="ops.context.last_day" /></label>
      </div>
      <p class="notice warning" v-if="!customValid" role="status">请核对日期顺序、可查范围及区间长度。</p>
      <div class="toolbar">
        <button type="button" @click="dismiss">取消</button>
        <button class="btn primary" :disabled="!customValid">应用区间</button>
      </div>
    </form>
    <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
  </dialog>
</template>
<style scoped>
.dates{display:flex;align-items:center;flex-wrap:wrap;gap:7px;flex-basis:100%;min-width:0;padding-top:8px;border-top:1px solid var(--line)}
.live,.intraday{color:var(--accent);box-shadow:0 0 0 1px var(--aqua)}
.range{font-weight:500;padding:6px 8px}
.span{margin-left:auto;white-space:nowrap}
.days{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.toolbar{justify-content:flex-end}
@media(max-width:1370px){.span{display:none}.dates{gap:6px}}
</style>
