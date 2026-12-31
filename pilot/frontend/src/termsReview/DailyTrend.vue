<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { changeText, dailyPlot, deltaText, money, shortDate, type DailyTrendProps } from './dailyTrendPlot'

const props = defineProps<DailyTrendProps>()
const uid = useId()
const width = ref(460)
const chart = ref<HTMLElement>()
const records = ref<HTMLElement>()
const selected = ref<number>()
const hovered = ref<number>()
const expanded = ref(false)
const series = ref(0)
const plot = computed(() => dailyPlot(props.days, props.avgCpc, width.value))
const shown = computed(() => (expanded.value ? plot.value.points : plot.value.paid).slice().reverse())
const day = computed(() => plot.value.points[hovered.value ?? selected.value ?? plot.value.initial])
const diff = computed(() => {
  const prices = plot.value.points.flatMap(p => p.cpc === null ? [] : [p.cpc])
  return prices.length < 2 ? '' : changeText(prices[0], prices[prices.length - 1], props.changePct)
})
const reading = computed(() => {
  const p = day.value
  return p && [p.day, '花费 ' + money(p.spend), '点击 ' + (p.clicks ?? '—'), 'CPC ' + money(p.cpc)].join('，')
})

let observer: ResizeObserver | undefined
onMounted(() => {
  observer = new ResizeObserver(([entry]) => {
    if (entry.contentRect.width) width.value = Math.max(255, Math.round(entry.contentRect.width))
  })
  if (chart.value) observer.observe(chart.value)
})
onBeforeUnmount(() => observer?.disconnect())
watch(() => props.days, () => {
  expanded.value = false
  hovered.value = selected.value = undefined
  if (records.value) records.value.scrollTop = 0
  series.value++
}, { flush: 'sync' })

function select(index: number) {
  hovered.value = undefined
  selected.value = index
}
function move(e: KeyboardEvent) {
  if (!day.value || e.altKey || e.ctrlKey || e.metaKey) return
  const last = props.days.length - 1
  const index = day.value.index
  switch (e.key) {
    case 'Home': select(0); break
    case 'End': select(last); break
    case 'ArrowLeft': case 'ArrowDown': select(Math.max(0, index - 1)); break
    case 'ArrowRight': case 'ArrowUp': select(Math.min(last, index + 1)); break
    default: return
  }
  e.preventDefault()
  e.stopPropagation()
}
function toggle() {
  expanded.value = !expanded.value
  if (records.value) records.value.scrollTop = 0
}
</script>

<template>
  <section class="daily-trend" data-daily-trend :aria-labelledby="uid+'-title'">
    <div class="heading">
      <h3 :id="uid+'-title'">每日花费 · 点击 · CPC 变化</h3>
      <span class="price-change" data-cpc-summary>均价 {{money(avgCpc)}}<template v-if="diff"> · {{diff}}</template></span>
    </div>
    <div class="daily-box">
      <div v-if="day" class="summary">
        <div class="legend" aria-hidden="true">
          <span><i class="cost"></i>花费</span>
          <span><i class="price"></i>CPC</span>
          <span v-if="plot.averageY!==null"><i class="mean"></i>均价</span>
        </div>
        <div class="hover-readout" data-day-tip :data-day="day.day">
          <b>{{shortDate(day.day)}}</b>
          <span>花费 <b>{{money(day.spend)}}</b></span>
          <span>点击 <b>{{day.clicks ?? '—'}}</b></span>
          <span>CPC <b>{{money(day.cpc)}}</b></span>
        </div>
      </div>
      <div ref="chart" class="chart">
        <svg v-if="day" data-daily-chart role="slider" tabindex="0" aria-label="按左右方向键查看每日花费、点击和 CPC"
             :aria-valuenow="day.index+1" aria-valuemin="1" :aria-valuemax="days.length"
             :aria-valuetext="reading" :aria-controls="uid+'-records'"
             :viewBox="'0 0 '+plot.width+' '+plot.height" preserveAspectRatio="xMidYMid meet"
             @keydown="move" @pointerleave="hovered=undefined">
          <defs>
            <linearGradient v-for="kind in ['spend','recent','glow']" :id="uid+'-'+kind" :key="kind"
                            x1="0" y1="0" x2="0" y2="1" :class="kind">
              <stop offset="0%" stop-color="currentColor" :stop-opacity="kind==='glow'?.12:.56"/>
              <stop offset="100%" stop-color="currentColor" :stop-opacity="kind==='glow'?0:.16"/>
            </linearGradient>
          </defs>
          <g v-if="plot.recentX!==null">
            <rect :x="plot.recentX" :y="plot.top" :width="plot.right-plot.recentX" :height="plot.plotHeight"
                  rx="5" fill="var(--warning-tint)" opacity=".62"/>
            <line :x1="plot.recentX" :x2="plot.recentX" :y1="plot.top" :y2="plot.bottom"
                  stroke="var(--warning)" stroke-opacity=".38" stroke-dasharray="3 3"/>
            <text :x="plot.right" y="13" text-anchor="end" fill="var(--warning)">近 7 天归因期</text>
          </g>
          <g v-for="tick in plot.grid" :key="tick.y">
            <line class="gridline" :x1="plot.left" :x2="plot.right" :y1="tick.y" :y2="tick.y"
                  stroke="var(--line)" stroke-dasharray="3 3"/>
            <text :x="plot.left-6" :y="tick.y+3.5" text-anchor="end">{{tick.left}}</text>
            <text :x="plot.right+6" :y="tick.y+3.5" fill="var(--info)">{{tick.right}}</text>
          </g>
          <line v-if="plot.averageY!==null" class="average" :x1="plot.left" :x2="plot.right"
                :y1="plot.averageY" :y2="plot.averageY" stroke="var(--muted)" stroke-opacity=".72"
                stroke-dasharray="4 4"/>
          <g :key="series" class="series">
            <template v-for="p in plot.paid" :key="p.day">
              <rect v-if="p.bar!==null" class="bar" :data-spend-day="p.day"
                    :x="p.x-plot.barWidth/2" :y="p.bar" :width="plot.barWidth" :height="plot.bottom-p.bar"
                    :rx="Math.min(3.5,plot.barWidth/2)" :opacity="p===day?1:.87"
                    :fill="'url(#'+uid+(p.in_attribution_window?'-recent':'-spend')+')'"/>
            </template>
            <g v-for="path in plot.curves" :key="path.line">
              <path :d="path.area" :fill="'url(#'+uid+'-glow)'"/>
              <path class="cpc-line" :d="path.line" stroke="var(--info)" stroke-width="1.8"
                    stroke-linecap="round" fill="none"/>
            </g>
            <template v-for="p in plot.points" :key="p.day">
              <circle v-if="p.y!==null" :cx="p.x" :cy="p.y" :r="p===day?4:Math.min(3.25,plot.step*.32)"
                      fill="var(--surface)" stroke="var(--info)" stroke-width="1.8" :data-cpc-day="p.day"/>
            </template>
          </g>
          <line class="focus-day" :x1="day.x" :x2="day.x" :y1="plot.top" :y2="plot.bottom"
                stroke="var(--accent)" stroke-dasharray="2 3" stroke-opacity=".54"/>
          <g :transform="'translate(0,'+(plot.height-5)+')'">
            <text :x="plot.left">{{shortDate(days[0].day)}}</text>
            <text v-if="days.length>2" :x="(plot.left+plot.right)/2"
                  text-anchor="middle">{{shortDate(days[Math.floor(days.length/2)].day)}}</text>
            <text v-if="days.length>1" :x="plot.right" text-anchor="end">{{shortDate(days[days.length-1].day)}}</text>
          </g>
          <rect v-for="p in plot.points" :key="p.day" :data-trend-hit="p.day"
                :x="p.x-plot.step/2" :width="plot.step" :height="plot.bottom+5" fill="transparent"
                @pointerenter="hovered=p.index" @click="select(p.index)"/>
        </svg>
        <p v-else class="muted">暂无逐日数据</p>
      </div>
      <div v-if="days.length" :id="uid+'-records'" ref="records" class="records"
           @pointerleave="hovered=undefined">
        <table class="daily-tbl" aria-label="每日花费、点击和点击均价">
          <thead><tr><th>美西日期</th><th>花费</th><th>点击</th><th>CPC</th><th>较均价</th></tr></thead>
          <tbody>
            <tr v-for="p in shown" :key="p.day" :data-trend-day="p.day" :class="{active:p===day}"
                @pointerenter="hovered=p.index" @click="select(p.index)">
              <td><time :datetime="p.day">{{shortDate(p.day)}}</time><span v-if="p.in_attribution_window" class="tag">归因期</span></td>
              <td><b v-if="p.spend">{{money(p.spend)}}</b><span v-else>{{money(p.spend)}}</span></td>
              <td>{{p.clicks ?? '—'}}</td>
              <td>{{money(p.cpc)}}</td>
              <td :class="{up:p.cpc!==null&&avgCpc!==null&&p.cpc-avgCpc>=.005,
                           down:p.cpc!==null&&avgCpc!==null&&avgCpc-p.cpc>=.005}">{{deltaText(p.cpc,avgCpc)}}</td>
            </tr>
          </tbody>
        </table>
        <p v-if="!shown.length" class="muted">没有记录到花费，展开全部日期可查看明细。</p>
      </div>
      <div v-if="days.length" class="options">
        <span>{{expanded?'已展开全部 '+days.length+' 天':'仅显示有花费的 '+plot.paid.length+' 天'}}</span>
        <button v-if="plot.paid.length<days.length" type="button" class="btn sm ghost"
                data-daily-toggle :aria-expanded="expanded" :aria-controls="uid+'-records'" @click="toggle">
          {{expanded?'仅看有花费日':'展开全部 '+days.length+' 天'}}
          <span class="caret" aria-hidden="true">▾</span>
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.daily-trend{min-width:0;flex:none;color:var(--secondary);font-variant-numeric:tabular-nums;container-type:inline-size}
.heading,.summary,.options{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:7px}
.heading{margin-bottom:10px}
h3{font-weight:650;font-size:13px;color:var(--secondary)}
.price-change{padding:2px 7px;color:var(--secondary);background:var(--subtle);border-radius:6px;font-size:11.5px;overflow-wrap:anywhere}
.daily-box{border:1px solid var(--line);border-radius:12px;background:var(--surface);padding:13px 15px 10px;
  display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
.legend,.legend span,.hover-readout{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.legend,.options{font-size:11.5px;color:var(--muted)}
.legend span{gap:5px}
.legend i{display:block;width:12px;height:2px;border-radius:2px}
.legend .cost{width:9px;height:9px;background:linear-gradient(var(--brand),var(--aqua))}
.legend .price{background:var(--info)}
.legend .mean{height:0;border-top:1px dashed var(--muted)}
.hover-readout{padding:3px 9px;gap:8px;line-height:18px;font-size:12px;border-radius:12px;
  background:var(--subtle);border:1px solid var(--line);overflow-wrap:anywhere}
b{font-weight:650;color:var(--text)}
.chart{min-width:0}
svg{display:block;width:100%;height:auto;fill:var(--muted);font-size:10.5px;cursor:crosshair;touch-action:pan-y}
.spend{color:var(--brand)}
.recent{color:#d97706}
.glow{color:var(--info)}
.records{min-width:0;max-height:245px;overflow:auto;scrollbar-width:thin}
.daily-tbl{table-layout:fixed;font-size:12px}
th,td{text-align:right;padding:7px 5px;white-space:normal;overflow-wrap:anywhere}
th{font-weight:550;background:var(--surface);font-size:11.5px}
th:first-child,td:first-child{text-align:left;width:27%}
th:nth-child(3){width:12%}
td:last-child:not(.up,.down){color:var(--muted)}
td.up{color:var(--danger)}
td.down{color:var(--success)}
tr.active td{background:var(--tint)}
.tag{display:inline-block;vertical-align:middle;margin-left:5px;padding:0 5px;color:var(--warning);
  background:var(--warning-tint);border-radius:8px;font-size:10.5px}
.muted{text-align:center;margin:10px 0}
@container (max-width:425px){
  .daily-box{padding:10px 9px;gap:8px}
  .hover-readout{width:100%;justify-content:space-between;font-size:11.5px;gap:3px}
  .summary{gap:6px}
  th,td{padding:6px 2px;font-size:11.5px}
  th:first-child,td:first-child{width:25%}
  .tag{margin-left:3px;padding:0 3px;font-size:10px}
  .options{gap:4px}
  .options button{padding:4px}
}
@media (prefers-color-scheme:dark){
  .recent{color:var(--warning)}
  .spend{color:var(--accent)}
}
@media (prefers-reduced-motion:no-preference){
  .series{animation:trend-in var(--t-data) var(--ease-out)}
  .bar{transition:opacity var(--fast)}
  circle{transition:r var(--t-instant) var(--ease-out)}
  @keyframes trend-in{from{opacity:.2;transform:translateY(3px)}to{opacity:1;transform:translateY(0)}}
}
</style>
