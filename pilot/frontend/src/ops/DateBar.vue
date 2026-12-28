<script setup lang="ts">
import { computed, ref } from 'vue'
import { dates, shift, useOps, validRange, type Preset, type Entity } from './context'
import EntityPicker from './EntityPicker.vue'
import Icon from '../components/Icon.vue'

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
function open() {
  first.value = ops.range.start_date
  last.value = ops.range.end_date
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
    <div class="presets" role="group" aria-label="美西日期范围">
      <button v-for="item in options" :key="item.key" :aria-pressed="ops.preset===item.key"
              :aria-expanded="item.key==='custom' ? form?.open : undefined" @click="select(item.key)">{{ item.label }}</button>
    </div>
    <button class="range" @click="open" title="按美西业务日选择区间">
      {{ ops.range.start_date }} 至 {{ ops.range.end_date }} <Icon name="down" :size="13"/>
    </button>
    <EntityPicker kind="category" label="品类" :value="ops.categoryLabel" @pick="pick" />
    <span class="muted span">{{ count }} 天</span>
    <span v-if="rolling" class="badge warning">{{ unfinished ? '含今日盘中' : '含滚动归因日' }}</span>
    <span role="alert" v-if="notice" class="muted">{{ notice }}</span>
  </div>
  <dialog ref="form" aria-labelledby="custom-title" @click.self="form?.close()">
    <form class="stack" @submit.prevent="apply">
      <h2 id="custom-title">自定义统计区间</h2>
      <p class="muted">按美西业务日选择，最长 365 天。</p>
      <div class="days">
        <label class="field">开始日期<input type="date" v-model="first" required :min="ops.context.first_day" :max="ops.context.last_day" /></label>
        <label class="field">结束日期<input type="date" v-model="last" required :min="first || ops.context.first_day" :max="ops.context.last_day" /></label>
      </div>
      <p class="notice warning" v-if="!customValid" role="status">请核对日期顺序、可查范围及区间长度。</p>
      <div class="toolbar">
        <button type="button" @click="form?.close()">取消</button>
        <button class="btn primary" :disabled="!customValid">应用区间</button>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
.dates{display:flex;align-items:center;flex-wrap:wrap;gap:7px;flex-basis:100%;min-width:0;padding-top:8px;border-top:1px solid var(--line)}
.presets{display:flex;align-items:center;background:var(--canvas);border-radius:8px;padding:3px;overflow:auto}
.presets button,.range{font-size:12px;min-height:30px;white-space:nowrap}
.presets button{padding:4px clamp(7px,.62vw,12px);background:transparent;color:var(--secondary);border:0;border-radius:6px}
.presets button:hover{color:var(--accent);background:var(--tint)}
.presets button[aria-pressed=true]{background:var(--surface);color:var(--accent);font-weight:700;box-shadow:0 1px 3px rgb(15 23 42 / 13%)}
.range{font-weight:500;padding:6px 8px}
.span{margin-left:auto;white-space:nowrap}
.days{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.toolbar{justify-content:flex-end}
@media(max-width:1370px){.span{display:none}.dates{gap:6px}.presets button{padding-inline:7px}}
</style>
