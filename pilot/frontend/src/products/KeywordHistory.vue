<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { Chart, CategoryScale, LinearScale, PointElement, LineElement, LineController, Tooltip } from 'chart.js'
import InfoTip from '../components/InfoTip.vue'
import SegmentedControl from '../components/SegmentedControl.vue'
import RankBadge from '../components/RankBadge.vue'
import { format } from './metrics'
import { movement, place, position, rankText, type Channel, type RankDay } from './keywordData'
import { queryTime,rankPoint,rankSeries } from './rankDisplay'
import { shift } from '../ops/context'

Chart.register(CategoryScale, LinearScale, PointElement, LineElement, LineController, Tooltip)
const props=defineProps<{history:RankDay[]; term:string; asin:string; through:string}>()
const ranges=[{label:'近 7 天',value:7},{label:'14 天',value:14},{label:'30 天',value:30}]
const channels:Channel[]=['organic','advertising']
const canvas=ref<HTMLCanvasElement>()
const tableId=useId()
const period=ref(7)
const pointer=ref<number>()
const all=computed(()=>new Map(props.history.map(row=>[row.day,row])))
const latest=computed<RankDay[]>(()=>Array.from({length:period.value},(_,i)=>{
  const day=shift(props.through,-i)
  return all.value.get(day)??{
    day,status:'not_queried',organic:null,advertising:null,query_at:null,
    organic_page:null,organic_page_rank:null,ad_page:null,ad_page_rank:null,
  }
}))
const queryTitles=computed(()=>latest.value.map(row=>row.day+' · '+(
  row.query_at?'查询于 '+queryTime(row.query_at):row.status==='not_queried'?'尚未查询':'暂无查询时间')))
const ascending=computed(()=>[...latest.value].reverse())
const hasRanking=computed(()=>latest.value.some(row=>rankPoint(row,'organic')||rankPoint(row,'advertising')))
const preview=computed(()=>ascending.value[pointer.value??period.value-1])
const prefersDark=window.matchMedia('(prefers-color-scheme: dark)')
const reduce=window.matchMedia('(prefers-reduced-motion: reduce)')
const table=ref<HTMLDivElement>()
let chart:Chart<'line',(number|null)[],string>|undefined

function changePeriod(value:number|string){
  const n=Number(value)
  if([7,14,30].includes(n))period.value=n
}
function change(row:RankDay,key:Channel) {
  const prior=all.value.get(shift(row.day,-1))
  const previous=prior&&rankPoint(prior,key)
  const now=rankPoint(row,key)
  return previous&&now ? previous-now : null
}
function description(row:RankDay,key:Channel){
  const data=position(row,key)
  const total=place(data.rank)
  const shown=rankText(data)
  return (key==='organic'?'自然 ':'广告 ')+shown+(total&&shown.startsWith('P')?'（第'+total+'名）':'')
}
function move(direction:number){
  pointer.value=Math.min(period.value-1,Math.max(0,(pointer.value??period.value-1)+direction))
}
function render(){
  if(!canvas.value)return
  const rows=ascending.value
  const dark=prefersDark.matches
  const colors=dark?['#5eead4','#fbbf24']:['#0d9488','#c26908']
  const ink=dark?'#a2b4ca':'#64748b'
  const grid=dark?'#2a3a52':'#e2e8f0'
  const data={
    labels:rows.map(row=>row.day.slice(5)),
    datasets:channels.map((key,i)=>({
      label:i?'广告排名':'自然排名',...rankSeries(rows,key),borderColor:colors[i],
      backgroundColor:colors[i],borderWidth:1.35,pointRadius:period.value>14?1.5:2.5,
      pointHoverRadius:4,pointHitRadius:7,tension:0,
    })),
  }
  const duration=reduce.matches?0:200
  if(chart){
    chart.data=data
    chart.options.animation=duration?{duration,easing:'easeOutCubic'}:false
    chart.update()
    return
  }
  chart=new Chart<'line',(number|null)[],string>(canvas.value,{
    type:'line',data,
    options:{
      maintainAspectRatio:false,responsive:true,animation:duration?{duration,easing:'easeOutCubic'}:false,
      interaction:{mode:'index',intersect:true},
      plugins:{legend:{display:false},tooltip:{callbacks:{
        title:items=>items.length?ascending.value[items[0].dataIndex].day:'',
        label:context=>description(ascending.value[context.dataIndex],channels[context.datasetIndex]),
      }}},
      onHover:(event,_,plot)=>{
        const index=event.x==null?undefined:plot.scales.x.getValueForPixel(event.x)
        pointer.value=index!=null&&index>=0&&index<period.value?index:undefined
      },
      scales:{
        y:{reverse:true,min:1,ticks:{precision:0,color:ink,maxTicksLimit:6},grid:{color:grid},border:{display:false}},
        x:{ticks:{color:ink,maxTicksLimit:5,maxRotation:0},grid:{display:false},border:{display:false}},
      },
    },
  })
}
function repaint(){
  chart?.destroy()
  chart=undefined
  render()
}
watch(ascending,()=>{
  pointer.value=undefined
  if(table.value)table.value.scrollTop=0
  render()
},{flush:'post'})
onMounted(()=>{
  render()
  reduce.addEventListener('change',repaint)
  prefersDark.addEventListener('change',repaint)
})
onBeforeUnmount(()=>{
  reduce.removeEventListener('change',repaint)
  prefersDark.removeEventListener('change',repaint)
  chart?.destroy()
})
const noAds='当日没有可单独归属此子体和该词的广告数据，未用广告组总额填充。'
</script>

<template>
  <section class="keyword-history" :aria-label="term+' 每日排名与广告表现'">
    <div class="toolbar heading">
      <h3>排名走势</h3>
      <SegmentedControl :model-value="period" :options="ranges" @update:model-value="changePeriod"/>
      <span class="muted">美西已结日 · 截至 {{through}}</span>
      <InfoTip text="纵轴显示西柚总排名，越靠上越好。没有总排名的日期保留断点，升降只与前一天比较。"/>
    </div>
    <div class="history-body">
      <div class="graph">
        <div class="toolbar legend">
          <span><i class="organic"></i>自然排名</span>
          <span><i class="advertising"></i>广告排名</span>
        </div>
        <div class="plot">
          <canvas ref="canvas" tabindex="0" role="img" :aria-describedby="tableId" :aria-label="term+' 排名，左右方向键按日预览'"
                  @keydown.left.prevent="move(-1)" @keydown.right.prevent="move(1)" @mouseleave="pointer=undefined"/>
          <span v-if="!hasRanking" class="muted placeholder">这段时间还没有可绘制的总排名</span>
        </div>
        <div class="toolbar reading" aria-live="polite" :data-preview-day="preview.day">
          <b>{{preview.day.slice(5)}}</b>
          <span v-for="key in channels" :key="key">{{description(preview,key)}}</span>
        </div>
      </div>
      <div class="records">
        <div class="toolbar">
          <h3>每日排名明细</h3>
          <InfoTip :text="noAds"/>
        </div>
        <div ref="table" :id="tableId" class="table-wrap" tabindex="0" aria-label="每日排名和广告指标">
          <table>
            <thead><tr><th>美西日期</th><th>自然位</th><th>广告位</th><th class="num">广告花费</th>
              <th class="num">点击</th><th class="num">订单</th></tr></thead>
            <tbody>
              <tr v-for="(row,i) in latest" :key="row.day" :data-rank-day="row.day" :data-rank-status="row.status"
                  :class="{current:pointer!=null&&row.day===preview.day}"
                  @mouseenter="pointer=period-1-i" @mouseleave="pointer=undefined">
                <td data-short="美西日期" :title="queryTitles[i]">
                  <time :datetime="row.day">{{row.day.slice(5)}}</time>
                </td>
                <td v-for="channel in channels" :key="channel" :data-channel="channel"
                    :data-total-rank="rankPoint(row,channel)" :data-short="channel==='organic'?'自然位':'广告位'">
                  <RankBadge v-bind="position(row,channel)"/>
                  <small v-if="change(row,channel)!=null" :class="{
                    gain:(change(row,channel)??0)>0,loss:(change(row,channel)??0)<0,
                  }">{{ movement(change(row,channel)) }}</small>
                </td>
                <td class="num" data-short="广告花费" :title="row.spend==null?noAds:undefined">{{format('spend',row.spend)}}</td>
                <td class="num" data-short="点击" :title="row.clicks==null?noAds:undefined">{{format('clicks',row.clicks)}}</td>
                <td class="num" data-short="订单" :title="row.orders==null?noAds:undefined">{{format('ad_orders',row.orders)}}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.keyword-history{min-width:0;white-space:normal;text-align:left;container-type:inline-size;animation:surface-in var(--t-fast) var(--ease-out)}
.heading{gap:8px 12px;margin-bottom:13px}
.history-body{display:grid;grid-template-columns:minmax(0,1fr) minmax(460px,1.08fr);gap:18px}
.graph,.records{min-width:0}
.legend span{display:inline-flex;align-items:center;gap:5px;color:var(--secondary);font-size:12px}
.legend i{height:7px;width:7px;border-radius:50%;background:var(--brand)}
.legend .advertising{background:#c26908}
@media(prefers-color-scheme:dark){.legend .advertising{background:#fbbf24}}
.plot{height:203px;position:relative;min-width:0;padding-top:6px}
.placeholder{position:absolute;inset:20% 0;display:grid;place-items:center;padding:8px;pointer-events:none;background:var(--subtle)}
.reading{font-size:12px;min-height:34px;gap:5px 9px;line-height:1.35}
.records .toolbar{margin-bottom:8px}
.table-wrap{max-height:232px;background:var(--surface)}
.records table{table-layout:fixed}
.records th:first-child{width:15%}
.records th:nth-child(2),.records th:nth-child(3){width:22%}
.records th:nth-child(4){width:17%}
.records .table-wrap table :is(th,td){white-space:normal;overflow-wrap:anywhere;padding:6px;font-size:12px}
.records td .rank-badge{max-width:100%}
td small{margin-left:4px;color:var(--muted);font-size:11px}
td .gain{color:var(--success)}td .loss{color:var(--danger)}
.current td{background:var(--tint)}
@container(max-width:785px){
  .history-body{grid-template-columns:minmax(0,1fr);gap:12px}
  .plot{height:145px}
  .table-wrap{max-height:240px}
}
@container(max-width:520px){
  .records table,.records tbody{display:block}
  .records thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
  .records tr{display:grid;grid-template-columns:minmax(0,.8fr) repeat(2,minmax(0,1fr));
    border-bottom:1px solid var(--line)}
  .records .table-wrap table td{min-width:0;text-align:left;padding:5px 3px 5px 6px;border:none}
  .records td::before{content:attr(data-short);display:block;color:var(--muted);font-size:11px;margin-bottom:2px}
  .plot{height:129px}
  .reading{gap:4px 8px}
  .records .table-wrap{max-height:246px}
}
</style>
