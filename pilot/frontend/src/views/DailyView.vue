<script setup lang="ts">
import { computed, ref } from 'vue'
import { can } from '../api'
import SegmentedControl from '../components/SegmentedControl.vue'
import InfoTip from '../components/InfoTip.vue'
import StateFeedback from '../components/StateFeedback.vue'
import { shift, useOps } from '../ops/context'
import ReportPager from '../products/ReportPager.vue'
import { useReport } from '../products/report'
import {
  allFields, labels, format, missing, sign, tone, valueFor, type Field, type Period, type Report,
} from '../products/metrics'

const ops = useOps()
const grains = {day:'按日汇总',week:'按周汇总',month:'按月汇总'}
const choices=(Object.keys(grains) as (keyof typeof grains)[]).map(value=>({value,label:grains[value]}))
const grain = ref<keyof typeof grains>('day')
const basis = ref<'t2'|'avg7'>('t2')
const comparisons=computed(()=>[
  {value:'t2',label:grain.value==='day'?'对比前日':'对比等长前期'},
  {value:'avg7',label:'对比近7日均值'}
] as const)
const {data,busy,dirty,disabled,denied,issue,refresh,stale,exportIssue,
  download,exporting,page,pageSize} = useReport<Report<Period>>('daily/summary', () => ({
  granularity:grain.value,compare_base:basis.value,
}), '运营日报')
const leading:Field[] = ['sales','orders','units','spend','ad_sales','acos','tacos','roas']
const columns = [...leading,...allFields.filter(k=>!leading.includes(k))]
const compared = computed(() => basis.value==='avg7' ? '近 7 日均值' :
  grain.value==='day' ? '前一日' : '等长前期')
const period = (r: Period) => r.start_date===r.end_date ? r.start_date : r.start_date+' 至 '+r.end_date
function phase(row: Period) {
  if (row.end_date===ops.context.today) return '盘中'
  if (row.end_date>ops.context.closed_through) return '待结日'
  if (row.end_date>=shift(ops.context.today,-2)) return '近期更新'
  return '已结束'
}
function expand(row: Period) {
  ops.setRange(row.start_date,row.end_date)
  grain.value = 'day'
}
function clear() {
  if (ops.range.category) ops.setCategory(null)
  ops.setPreset('7d')
  grain.value = 'day'
  basis.value = 't2'
}
</script>

<template>
  <section class="ops-report stack" :class="{'is-refreshing':!!data&&(busy||dirty)}">
    <header class="section-head">
      <h2>运营日报</h2>
      <div class="toolbar">
        <SegmentedControl label="统计周期" v-model="grain" :options="choices"/>
        <SegmentedControl label="对比基准" v-model="basis" :options="comparisons"/>
        <button v-if="can('export:csv')" class="btn primary" :disabled="disabled || !data?.items.length"
                @click="download">{{ exporting?'正在导出…':'导出 CSV' }}</button>
      </div>
    </header>
    <div v-if="exportIssue" class="toolbar notice warning recheck" role="alert">
      {{ exportIssue }} <button v-if="stale" class="btn sm" @click="refresh">刷新</button>
    </div>
    <StateFeedback v-if="issue" :state="denied?'forbidden':'error'" :message="issue" @retry="refresh" />
    <StateFeedback v-else-if="!data" state="loading" />
    <StateFeedback v-else-if="!data.items.length" state="empty" message="此范围还没有可展示的日报。">
      <button @click="clear">重置筛选</button>
    </StateFeedback>
    <template v-else>
      <div class="tiles">
        <div v-for="field in leading" :key="field" class="stat">
          {{ labels[field] }}<strong :title="missing(data.summary,field)">{{ format(field,valueFor(field,data.summary)) }}</strong>
        </div>
      </div>
      <div class="panel stack" :aria-busy="busy">
        <div class="section-head">
          <div><h3>美西经营明细</h3>
            <p class="muted">与{{ compared }}相比，百分比指标显示百分点差，其余显示涨跌幅。悬停查看对比值。{{ grain!=='day' && basis==='avg7' ? '金额与数量按七日均值折合本期天数。' : '' }}</p>
          </div>
          <span class="badge">{{ grain==='day'?'最近结束日 '+ops.context.closed_through:'点选统计周期查看每日明细' }}</span>
        </div>
        
        <div class="table-wrap" tabindex="0" aria-label="经营指标，向右滚动查看全部">
          <table>
            <thead>
              <tr>
                <th>统计周期</th>
                <th v-for="key in columns" :key="key" class="num">{{ labels[key] }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in data.items" :key="row.start_date">
                <td>
                  <button v-if="grain!=='day'" :disabled="disabled" class="btn sm ghost" @click="expand(row)">
                    {{ period(row) }} ›
                  </button>
                  <strong v-else>{{ row.start_date }}</strong>
                  <span class="phase" :class="{pending:phase(row)!=='已结束'}">{{ phase(row) }}</span>
                </td>
                <td v-for="key in columns" :key="key" class="num"
                    :title="missing(row.metrics,key)+' · '+compared+' '+format(key,valueFor(key,row.baseline))+'（'+row.compare_start+' 至 '+row.compare_end+'）'">
                  <strong :class="{spend:key==='spend'}">{{ format(key,valueFor(key,row.metrics)) }}</strong>
                  <small :class="tone(key,row.delta?.[key])">{{ sign(row.delta?.[key]) }}</small>
                </td>
              </tr>
            </tbody>
            <tfoot>
              <tr>
                <td>所选区间汇总</td>
                <td v-for="key in columns" :key="key" class="num" :title="missing(data.summary,key)">
                  {{ format(key,valueFor(key,data.summary)) }}
                </td>
              </tr>
            </tfoot>
          </table>
        </div>
        <div class="section-head">
          <span class="muted">统计说明<InfoTip text="汇总比率用区间合计数计算。百分比指标直接相减，其他指标在比较基数大于零时计算涨跌幅。最近几天的广告订单可能继续补入。"/></span>
          <ReportPager :total="data.total" :page="data.page" :page-size="data.page_size" :disabled="disabled"
                       @page="page" @resize="n=>pageSize=n" />
        </div>
      </div>
    </template>
  </section>
</template>
<style scoped>
.tiles{display:grid;grid-template-columns:repeat(8,minmax(0,1fr));gap:9px}
.stat{padding:12px 13px}
.stat strong{font-size:clamp(14px,1.13vw,18px);overflow-wrap:anywhere}
h3{margin-bottom:3px}
.panel.stack{gap:9px}
.table-wrap{max-height:min(64vh,900px)}
th:first-child,td:first-child{position:sticky;left:0;z-index:1;box-shadow:1px 0 var(--line)}
th:first-child{z-index:3}
td.num{min-width:92px}
td strong{font-size:13px;font-weight:550;color:var(--text)}
td strong.spend{color:var(--info)}
td small,.phase{display:block;font-size:11px;margin-top:3px;color:var(--muted)}
.phase.pending{color:var(--warning)}
td button{padding:0;min-height:0}
tfoot td{position:sticky;bottom:0;background:var(--subtle);font-weight:700;border-top:1px solid var(--line);border-bottom:0}
tfoot td:first-child{z-index:2}
@media(max-width:1400px){.tiles{grid-template-columns:repeat(4,minmax(0,1fr))}}
@media(max-width:800px){.tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
