<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  CategoryScale, Chart, Filler, LinearScale, LineController, LineElement,
  PointElement, Tooltip, type ChartDataset, type ChartOptions, type Plugin, type ScriptableLineSegmentContext,
} from 'chart.js'
import { format, labels, type Field, type Point } from './metrics'

import {plot} from './plot'

Chart.register(CategoryScale, LinearScale, LineController, LineElement, PointElement, Tooltip, Filler)

const props = defineProps<{
  points: Point[]
  lines: { field:Field; color:string }[]
  compare: boolean
  today: string
}>()
const emit = defineEmits<{ day: [day:string] }>()
const canvas = ref<HTMLCanvasElement>()
let chart: Chart<'line',(number|null)[],string> | undefined
const active = ref(0)
const preview = computed(() => props.points[active.value])
const dark = matchMedia('(prefers-color-scheme: dark)')
const motion = matchMedia('(prefers-reduced-motion: reduce)')
const days = ['日','一','二','三','四','五','六']
const week: Plugin<'line'> = {
  id:'pacificCalendar',
  afterDraw(c) {
    const x = c.scales.x
    if (!x) return
    const ctx = c.ctx
    ctx.save()
    ctx.font = '11px "Segoe UI","Microsoft Yahei",sans-serif'
    ctx.textBaseline = 'middle'
    ctx.textAlign = 'center'
    const bottom = x.bottom + 12
    for (const tick of x.ticks) {
      const row = props.points[tick.value]
      if (!row) continue
      const day = new Date(row.day+'T00:00:00Z').getUTCDay()
      const px = x.getPixelForValue(tick.value)
      if (day===0 || day===6) {
        ctx.beginPath()
        ctx.roundRect(px-10,bottom-9,20,18,5)
        ctx.fillStyle = dark.matches ? '#582a11' : '#fff7ed'
        ctx.fill()
        ctx.strokeStyle = dark.matches ? '#92400e' : '#fed7aa'
        ctx.stroke()
        ctx.fillStyle = dark.matches ? '#fdba74' : '#c2410c'
      } else ctx.fillStyle = dark.matches ? '#a2b4ca' : '#64748b'
      ctx.fillText(days[day],px,bottom)
    }
    ctx.restore()
  },
}
function draw() {
  const context = canvas.value?.getContext('2d')
  if (!context || !props.lines.length) return
  const series = props.points
  const muted = dark.matches ? '#a2b4ca' : '#64748b'
  const scales: NonNullable<ChartOptions<'line'>['scales']> = {
    x: {
      type:'category', grid:{display:false}, border:{display:false}, offset:true,
      ticks:{color:muted,maxRotation:0,autoSkip:true,maxTicksLimit:12,font:{size:11}},
    },
  }
  const datasets: ChartDataset<'line',(number|null)[]>[] = []
  props.lines.forEach(({field,color}, i) => {
    const axis = 'y'+i
    scales[axis] = {
      type:'linear', position:i===0?'left':'right', beginAtZero:true,
      border:{display:false}, grid:{drawOnChartArea:i===0,color:dark.matches?'#304056':'#eef2f7'},
      ticks:{color,maxTicksLimit:5,font:{size:11},callback: (v:number|string) => format(field,v)},
    }
    const fill = context.createLinearGradient(0,0,0,268)
    fill.addColorStop(0,color+'2e')
    fill.addColorStop(1,color+'00')
    const current = series.map(p=>plot(field,p.metrics).value)
    const prior = series.map(p=>plot(field,p.previous).value)
    const common = {yAxisID:axis, borderColor:color, pointHoverRadius:5, pointHitRadius:10,
      pointHoverBackgroundColor:color, pointHoverBorderColor:'#fff', pointHoverBorderWidth:2,
      cubicInterpolationMode:'monotone' as const, spanGaps:false, tension:.35}
    datasets.push({ ...common, label:labels[field] + (props.compare ? ' · 本期' : ''),
      pointRadius:current.filter(n=>n!==null).length===1 ? 4 : 0,
      data:current, borderWidth:1.35, backgroundColor:fill, fill:true,
      segment: { borderDash: (c:ScriptableLineSegmentContext) => series[c.p1DataIndex]?.rolling ? [3,3] : [] },
    })
    if (props.compare) datasets.push({ ...common, data:prior, label:labels[field]+' · 上期',
      pointRadius:prior.filter(n=>n!==null).length===1 ? 4 : 0,
      borderWidth:1.2, borderColor:color+'b3', borderDash:[8,5], backgroundColor:'transparent',fill:false,
    })
  })
  const options: ChartOptions<'line'> = {
    responsive:true, maintainAspectRatio:false, normalized:true,
    layout:{padding:{bottom:24,top:8,left:4,right:4}},
    animation: motion.matches ? false : { duration:240,easing:'easeOutQuad' },
    interaction:{mode:'index',intersect:false,axis:'x'},
    onClick:(_, hits) => {
      const hit = hits[0]
      if (hit && series[hit.index]) emit('day',series[hit.index].day)
    },
    plugins:{
      legend:{display:false},
      tooltip:{
        backgroundColor:'#0f172aed',padding:12,boxPadding:5,cornerRadius:8,displayColors:true,
        callbacks:{
          title(items) {
            const p = series[items[0]?.dataIndex]
            if (!p) return ''
            const day = p.day === props.today ? ' · 盘中' : p.rolling ? ' · 订单仍会更新' : ''
            return p.day + day + (props.compare ? '  /  ' + (p.previous_day || '—') : '')
          },
          label(item) {
            const field = props.lines[props.compare ? 0 : item.datasetIndex].field
            const p = series[item.dataIndex]
            const metrics = props.compare && item.datasetIndex>0 ? p.previous : p.metrics
            return item.dataset.label+'   '+plot(field,metrics).label
          },
        },
      },
    },
    scales,
  }
  const data = { labels:series.map(p=>p.day.slice(5)+(p.day===props.today?' 盘中':'')), datasets }
  if (chart) {
    chart.data = data
    chart.options = options
    chart.update(motion.matches ? 'none' : undefined)
  } else {
    chart = new Chart<'line',(number|null)[],string>(context,
      {type:'line',data,options,plugins:[week]})
  }
}
function move(step:number) {
  active.value = Math.max(0,Math.min(active.value+step,props.points.length-1))
}
// Chart.js measures tick fonts on update. Let the browser lay out the new cards first.
const layout=new ResizeObserver(()=>{
  layout.disconnect()
  draw()
})
function schedule(){
  const box=canvas.value?.parentElement
  if(box){ layout.disconnect(); layout.observe(box) }
}
watch(() => [props.points,props.compare,props.lines,props.today], () => { active.value=0; schedule() }, {flush:'post'})
onMounted(() => { schedule(); dark.addEventListener('change', schedule); motion.addEventListener('change', schedule) })
onBeforeUnmount(() => {
  layout.disconnect()
  dark.removeEventListener('change', schedule)
  motion.removeEventListener('change', schedule)
  chart?.destroy()
})
</script>
<template>
  <div class="chart-area">
    <canvas ref="canvas" tabindex="0" aria-label="业绩走势，用方向键查看日期，回车查看运营日报"
            @keydown.left.prevent="move(-1)" @keydown.right.prevent="move(1)"
            @keydown.enter.prevent="preview && emit('day',preview.day)"/>
    <div class="keyboard-tip" aria-live="polite" v-if="preview">
      {{ preview.day }}{{ preview.day===today?' · 盘中':'' }}
      <span v-for="line in lines" :key="line.field">
        {{ labels[line.field] }} {{ plot(line.field,preview.metrics).label }}
        <small v-if="compare">上期 {{ plot(line.field,preview.previous).label }}</small>
      </span>
    </div>
  </div>
</template>
<style scoped>
.chart-area{height:clamp(268px,32vh,360px);position:relative;min-width:0}
canvas{cursor:pointer}
.keyboard-tip{display:none;position:absolute;bottom:54px;left:6%;max-width:88%;gap:16px;flex-wrap:wrap;
  background:var(--surface);padding:8px 14px;border-radius:8px;border:1px solid var(--line);box-shadow:var(--shadow)}
canvas:focus-visible + .keyboard-tip{display:flex}
</style>
