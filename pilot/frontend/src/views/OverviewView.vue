<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { can } from '../api'
import StateFeedback from '../components/StateFeedback.vue'
import ProductIdentity from '../ops/ProductIdentity.vue'
import { useOps, shift } from '../ops/context'
import TrendChart from '../products/TrendChart.vue'
import { useReport } from '../products/report'
import {
  alerts, categoryLabel, change, format, labels, numberOf, sign, tone,
  type Field, type Trend, type Alert,
} from '../products/metrics'

const ops = useOps()
const compareMode = ref<'time'|'metric'>('metric')
const closed = computed(() => ops.context.closed_through)
const include = computed(() => ops.range.end_date > closed.value)
const defaults:Field[] = ['sales','acos','spend']
const selected = ref<Field[]>([...defaults])
const cards: {field:Field;color:string}[] = [
  {field:'units',color:'#0284c7'},{field:'sales',color:'#287de1'},
  {field:'spend',color:'#65a30d'},{field:'ad_sales',color:'#0d9488'},
  {field:'acos',color:'#dc5278'},{field:'tacos',color:'#8b5cf6'},
  {field:'roas',color:'#d97706'},{field:'orders',color:'#0369a1'},
]
const lines = computed(() => (compareMode.value==='time' ? selected.value.slice(0,1) : selected.value)
  .map(key => cards.find(c => c.field===key)!))
const {data,issue,denied,busy,refresh,dirty} = useReport<Trend>('overview/trend', () => ({
  compare_mode:compareMode.value,include_today:include.value ? 1 : 0,
}), '经营总览')
const values = computed(() => cards.map(c => ({
  ...c, active:lines.value.some(line=>line.field===c.field),
  current:format(c.field,data.value?.summary[c.field]),
  previous:change(data.value?.summary[c.field],data.value?.previous?.[c.field]),
  yearly:change(data.value?.summary[c.field],data.value?.year_ago?.[c.field]),
})))
const maxSales = computed(() => Math.max(0,...(data.value?.categories??[]).map(
  c => numberOf(c.metrics.sales)??0)))
const alertKeys = Object.keys(alerts) as Alert[]
const label = computed(() => compareMode.value==='time'
  ? '选择 1 项指标，本期与等长上期对比。' : '点击指标卡叠加走势，可同时选择 3 项。')
function toggle(field:Field) {
  if (compareMode.value==='time') {
    selected.value = [field,...selected.value.filter(k=>k!==field)].slice(0,3)
  } else if (selected.value.includes(field)) {
    if (selected.value.length>1) selected.value = selected.value.filter(k=>k!==field)
  } else selected.value = [...selected.value.slice(-2),field]
}
function intraday(active:boolean) {
  if (active===include.value) return
  const through = active ? ops.context.today : closed.value
  const start = ops.range.start_date > through ? through : ops.range.start_date
  ops.setRange(start < shift(through,-364) ? shift(through,-364) : start,through)
}
function reset() {
  if (ops.range.category) ops.setCategory(null)
  ops.setRange([ops.context.first_day,shift(closed.value,-6)].sort()[1],closed.value,'7d')
}
watch(() => ops.range.release_id, () => { selected.value=[...defaults] })
</script>
<template>
  <section class="ops-report stack">
    <div class="panel stack">
      <div class="section-head">
        <div><h2>业绩走势</h2><span class="muted">{{ label }}</span></div>
        <div class="toolbar">
          <div class="segments">
            <button :aria-pressed="!include" @click="intraday(false)">仅看已结束日</button>
            <button :aria-pressed="include" :disabled="ops.context.today>ops.context.last_day"
                    @click="intraday(true)">含今日盘中</button>
          </div>
          <div class="segments">
            <button :aria-pressed="compareMode==='metric'" @click="compareMode='metric'">指标对比</button>
            <button :aria-pressed="compareMode==='time'" @click="compareMode='time'">时间对比</button>
          </div>
          <button class="btn sm" @click="selected=[...defaults]">恢复默认</button>
        </div>
      </div>
      <StateFeedback v-if="busy || dirty && !issue" state="loading" />
      <StateFeedback v-else-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="refresh" />
      <StateFeedback v-else-if="!data?.items.length" state="empty" message="当前范围没有可用的业绩数据。">
        <button @click="reset">重置筛选</button>
      </StateFeedback>
      <template v-else>
        <div class="cards">
          <button v-for="card in values" :key="card.field" class="tile" :aria-pressed="card.active"
                  :style="{ '--series': card.color }" @click="toggle(card.field)">
            <span class="name">{{ labels[card.field] }}<i v-if="card.active">✓</i></span>
            <strong>{{ card.current }}</strong>
            <span class="compare">
              <span>环比 <em :class="tone(card.field, card.previous)">{{ sign(card.previous) }}</em></span>
              <span>同比 <em :class="tone(card.field, card.yearly)">{{ sign(card.yearly) }}</em></span>
            </span>
          </button>
        </div>
        <div class="legend muted">
          <span v-for="line in lines" :key="line.field">
            <i :style="{borderColor:line.color}"/>{{ labels[line.field] }}
          </span>
          <span v-if="compareMode==='time'"><i class="previous"/>上期同长度</span>
          <span v-if="data.items.some(p=>p.rolling)"><i class="pending"/>滚动归因</span>
          <small>点击日期点查看运营日报</small>
        </div>
        <TrendChart :points="data.items" :lines="lines" :compare="compareMode==='time'"
                    :today="ops.context.today" @day="day=>ops.navigate('daily',{day})"/>
      </template>
    </div>
    <div v-if="data?.items.length && !dirty && !busy" class="bottom">
      <section class="panel stack">
        <div class="section-head"><h2>重点待办</h2><span class="muted">按当前范围筛选</span></div>
        <div class="toolbar">
          <button v-for="key in alertKeys" :key="key" class="pill" :disabled="!can('matrix:read')"
                  @click="ops.navigate('matrix',{alert:key})">
            {{ alerts[key] }} <b>{{ data.alerts[key] ?? '--' }}</b>
          </button>
        </div>
        <div v-for="row in data.highlights" :key="(row.child_asin||row.parent_asin)+row.alert" class="item">
          <ProductIdentity :asin="row.child_asin||row.parent_asin" :title="row.title" :finish="row.finish" :size="32"/>
          <span class="badge warning">{{ alerts[row.alert] ?? '关注花费' }}</span>
          <strong>{{ format('spend',row.metrics.spend) }}</strong>
          <button v-if="can('matrix:read')" class="btn sm ghost" @click="ops.navigate('matrix',{
            parent_asin:row.parent_asin,child_asin:row.child_asin??undefined})">查看 ›</button>
        </div>
        <p v-if="!data.highlights?.length" class="muted">当前范围没有可列出的商品待办。</p>
      </section>
      <section class="panel stack">
        <div class="section-head"><h2>品类贡献</h2><span class="muted">销售额 · TACOS</span></div>
        <div v-for="row in data.categories" :key="row.category" class="bar">
          <span>{{ categoryLabel(row.category) }}</span>
          <div class="track"><i v-if="numberOf(row.metrics.sales)!==null && maxSales>0"
             :style="{width:Math.max(0,Number(row.metrics.sales)*100/maxSales)+'%'}"/></div>
          <strong>{{ format('sales',row.metrics.sales) }}</strong><span>{{ format('tacos',row.metrics.tacos) }}</span>
        </div>
        <p class="muted" v-if="!data.categories?.length">当前范围没有可核对的品类数据。</p>
      </section>
    </div>
  </section>
</template>
<style scoped>
.cards{display:grid;grid-template-columns:repeat(8,minmax(0,1fr));gap:8px;container-type:inline-size}
.tile{position:relative;display:grid;grid-template-columns:minmax(0,1fr);align-content:start;justify-items:stretch;
  text-align:left;gap:5px;padding:11px 9px 11px 12px;min-width:0;border-radius:10px;color:var(--text);
  background:var(--subtle);border-color:var(--line);font-weight:500;overflow:hidden;
  transition:transform 160ms var(--ease),border-color 160ms var(--ease),box-shadow 160ms var(--ease)}
.tile::before{content:'';position:absolute;inset:0 auto 0 0;width:3px;background:var(--series);
  transform:scaleY(0);transition:transform 150ms var(--ease)}
.tile[aria-pressed=true]{border-color:color-mix(in srgb,var(--series) 48%,var(--line));background:var(--surface);
  transform:translateY(-2px);box-shadow:0 5px 14px #0f172a0d}
.tile[aria-pressed=true]::before{transform:scaleY(1)}
.tile:enabled:hover{border-color:var(--series)}
.tile:enabled:active{transform:translateY(0)}
.tile .name{display:flex;align-items:center;justify-content:space-between;color:var(--secondary);font-size:12px}
.tile strong{font-size:clamp(15px,1.35vw,21px);letter-spacing:-.3px;overflow-wrap:anywhere}
.tile i,.tile em{font-style:normal;font-weight:600}
.tile[aria-pressed=true] strong,.tile i{color:color-mix(in srgb,var(--series) 85%,var(--text))}
.compare,.legend,.legend span{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.compare{color:var(--muted);font-size:11px;line-height:1.35}
.compare span{white-space:nowrap}
.legend{gap:13px}
.legend i{width:19px;border-top:2px solid currentColor}
.legend i.previous{border-top-style:dashed}
.legend i.pending{border-top-style:dotted}
.legend small{margin-left:auto}
.bottom{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,1fr);gap:14px}
.bottom b{color:var(--accent)}
.item,.bar{display:grid;align-items:center;gap:9px}
.item{grid-template-columns:minmax(100px,1fr) auto auto auto;padding-top:9px;border-top:1px solid var(--line)}
.bar{grid-template-columns:5em 1fr 6.5em 4.5em}
.bar strong,.bar span:last-child{text-align:right}
.track{height:8px;border-radius:8px;background:var(--canvas);overflow:hidden}
.track i{display:block;height:100%;background:linear-gradient(90deg,#0d9488,#2dd4bf);border-radius:inherit}
@media(max-width:1400px){.cards{grid-template-columns:repeat(4,minmax(0,1fr))}}
@media(max-width:1130px){.bottom{grid-template-columns:1fr}}
@media(max-width:800px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}.item{grid-template-columns:1fr auto auto}}
</style>
