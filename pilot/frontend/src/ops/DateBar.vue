<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { useOps, validRange, holdPublication, type Entity } from './context'
import { dates, shift, type Preset } from './calendar'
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
const unfinished = computed(() => ops.range.end_date === ops.context.today && ops.context.today<=ops.context.last_day)
const editing=ref(false)
const initialStart = computed(()=>ops.awaitingToday ? ops.context.last_day : ops.range.start_date)
const initialEnd = computed(()=>ops.awaitingToday ? ops.context.last_day : ops.range.end_date)
holdPublication(()=>editing.value)
const {asking,guard,keep,discard}=useEditGuard(()=>editing.value &&
  (first.value!==initialStart.value || last.value!==initialEnd.value))
function dismiss(){ guard(()=>form.value?.close()) }
function open() {
  first.value = initialStart.value
  last.value = initialEnd.value
  editing.value=true
  form.value?.showModal()
}
function select(key: Preset) {
  if (key === 'custom') { open(); return }
  ops.setPreset(key)
}
function apply() {
  if (!customValid.value) return
  ops.setRange(first.value,last.value)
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
    <EntityPicker v-if="!compact" kind="category" label="品类" :disabled="ops.awaitingToday"
      :value="ops.categoryLabel" @pick="pick" />
    <span v-if="!compact" class="muted span">{{ count }} 天</span>
    <span v-if="rolling && ops.range.end_date<=ops.context.last_day" :class="['badge',unfinished?'live':'muted']">{{ unfinished ? '盘中' : '近期数据' }}
      <InfoTip text="美西今日的数据仍在更新。近 14 个已结日每天复核，广告订单可能随领星归因继续补入。"/>
    </span>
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
