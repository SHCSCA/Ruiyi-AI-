<script setup lang="ts">
import { BarController, BarElement, CategoryScale, Chart, LinearScale, Tooltip } from 'chart.js'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { reduced } from '../motion'
import { number, original, usd, type Amount } from './model'
Chart.register(BarController, BarElement, CategoryScale, LinearScale, Tooltip)
const props=defineProps<{label:string; points:{hour:number;value:Amount;caption?:string}[]; money:boolean; color:string}>()
const canvas=ref<HTMLCanvasElement>()
let chart:Chart<'bar',(number|null)[],string>|undefined
function render() {
  if (!canvas.value) return
  const labels=props.points.map(row=>String(row.hour).padStart(2,'0'))
  const values=props.points.map(row=>original(row.value)?Number(row.value):null)
  if (chart) {
    chart.data.labels=labels
    chart.data.datasets[0].data=values
    chart.data.datasets[0].label=props.label
    chart.data.datasets[0].backgroundColor=props.color+'cf'
    chart.data.datasets[0].hoverBackgroundColor=props.color
    chart.update(reduced.matches?'none':undefined)
    return
  }
  const style=getComputedStyle(canvas.value)
  const tick=style.getPropertyValue('--muted').trim()
  chart=new Chart<'bar',(number|null)[],string>(canvas.value,{
    type:'bar',data:{labels,datasets:[{
      label:props.label,data:values,backgroundColor:props.color+'cf',hoverBackgroundColor:props.color,
      borderRadius:4,maxBarThickness:20,
    }]},
    options:{
      responsive:true,maintainAspectRatio:false,
      animation:reduced.matches?false:{duration:240,easing:'easeOutQuart'},
      interaction:{mode:'index',intersect:false},
      plugins:{legend:{display:false},tooltip:{padding:10,cornerRadius:8,callbacks:{
        title:items=>items[0]?.label+' 时',
        label:ctx=>props.label+'  '+(props.money?usd(ctx.parsed.y):number(ctx.parsed.y)),
        afterLabel:ctx=>props.points[ctx.dataIndex]?.caption||'',
      }}},
      scales:{
        x:{grid:{display:false},ticks:{maxRotation:0,autoSkip:true,color:tick,font:{size:10}}},
        y:{beginAtZero:true,border:{display:false},grid:{color:style.getPropertyValue('--line').trim()},
           ticks:{color:tick,font:{size:10},maxTicksLimit:5,callback:value=>(props.money?'$':'')+value}},
      },
    },
  })
}
function motionChanged(){
  chart?.stop()
  chart?.destroy()
  chart=undefined
  render()
}
onMounted(()=>{render();reduced.addEventListener('change',motionChanged)})
watch(()=>[props.points,props.label],render)
onBeforeUnmount(()=>{reduced.removeEventListener('change',motionChanged);chart?.destroy()})
</script>

<template>
  <div class="bars">
    <canvas ref="canvas" :aria-label="label" role="img">
      {{ points.map(p=>p.hour+'时 '+(money?usd(p.value):number(p.value))).join('，') }}
    </canvas>
    <span v-if="!points.some(p=>original(p.value))">暂无可用观测</span>
  </div>
</template>
<style scoped>
.bars{height:clamp(135px,17vh,180px);position:relative;min-width:0}
.bars span{pointer-events:none;position:absolute;left:50%;top:40%;transform:translateX(-50%);padding:4px 12px;background:var(--surface);border-radius:8px;color:var(--muted)}
</style>
