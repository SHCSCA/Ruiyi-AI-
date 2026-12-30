<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { days, dayIndex, action, effective, time, type Mode, type Selection,
  type Interval, type HistoryPoint } from './intervals'

const props=defineProps<{rows:Interval[];history:HistoryPoint[];mode:Mode;date:string;disabled:boolean}>()
const emit=defineEmits<{select:[range:Selection,logs:HistoryPoint[]];cancel:[]}>()
const grid=ref<HTMLTableElement>()
const focus=ref(0)
const from=ref(-1)
const to=ref(-1)
const week=(id:number)=>Math.floor(id/24)
const hour=(id:number)=>id%24
const columns=[0,6,12,18]
const visible=computed(()=>props.mode==='date'?[dayIndex(props.date)]:[0,1,2,3,4,5,6])
const cells=computed(()=>visible.value.map(d=>{
  const ranges=effective(props.rows,d,props.mode==='date'?props.date:'')
  return Array.from({length:24},(_,h)=>{
    const range=ranges.find(item=>item.start<(h+1)*60&&item.end>h*60)
    const text=range?action(range):'按原设置核对'
    const logs=props.history.filter(item=>item.week===d&&item.hour===h)
    const label=range?.action==='fixed'?'$'+range.value:range?.action==='percent'?range.value+'%':
       range?.action==='pause'?'停':range?.action==='enable'?'开':''
    return {id:d*24+h,logs,style:range?.action||'base',label:range&&range.start>=h*60?label:'',
      title:days[d]+' '+time(60*h)+'–'+time(60*h+60)+' · '+text+(logs.length?' · 查看历史操作':'')}
  })
}))
const range=computed<Selection|undefined>(()=>{
  if(from.value<0||to.value<0)return undefined
  const d1=week(from.value),d2=week(to.value)
  const mask=props.mode==='day'?127:((1<<(Math.abs(d1-d2)+1))-1)<<Math.min(d1,d2)
  const period={start:Math.min(hour(from.value),hour(to.value))*60,end:(Math.max(hour(from.value),hour(to.value))+1)*60}
  return props.mode==='date'?{...period,date:props.date,mask:0}:{...period,mask}
})
function selected(id:number){
  const r=range.value
  return !!r&&(!!r.date||Boolean(r.mask&(1<<week(id))))&&r.start<=hour(id)*60&&hour(id)*60<r.end
}
let pointer:number|undefined
let frame=0
function clear(){
  if(pointer!=null&&grid.value?.hasPointerCapture(pointer))grid.value.releasePointerCapture(pointer)
  pointer=undefined
  cancelAnimationFrame(frame)
  frame=0
  from.value=to.value=-1
}
function finish(){
  if(!range.value||props.disabled)return
  emit('select',range.value,cells.value.flat().filter(c=>selected(c.id)).flatMap(c=>c.logs))
}
function reset(){
  clear()
  focus.value=visible.value[0]*24
}
watch([()=>props.mode,()=>props.date],reset,{immediate:true})
onBeforeUnmount(clear)
defineExpose({clear})
function begin(e:PointerEvent,id:number){
  if(props.disabled||e.button!==0||pointer!=null)return
  emit('cancel')
  grid.value?.setPointerCapture(e.pointerId)
  pointer=e.pointerId
  from.value=to.value=focus.value=id
}
function point(e:PointerEvent){
  const cell=document.elementFromPoint(e.clientX,e.clientY)?.closest<HTMLElement>('[data-time-cell]')
  if(cell&&grid.value?.contains(cell))to.value=Number(cell.dataset.timeCell)
}
function move(e:PointerEvent){
  if(pointer!==e.pointerId||frame)return
  frame=requestAnimationFrame(()=>{frame=0;if(pointer===e.pointerId)point(e)})
}
function end(e:PointerEvent){
  if(pointer!==e.pointerId)return
  point(e)
  pointer=undefined
  focus.value=to.value
  finish()
}
function cancel(e:PointerEvent){
  if(pointer!==e.pointerId)return
  clear()
  emit('cancel')
}
function key(e:KeyboardEvent,id:number){
  if(props.disabled)return
  const deltas:Record<string,number>={ArrowUp:-24,ArrowDown:24,ArrowLeft:-1,ArrowRight:1}
  if(e.key==='Enter'||e.key===' '){
    e.preventDefault()
    if(!e.shiftKey||from.value===-1)from.value=id
    to.value=id
    finish()
  }else if(e.key in deltas){
    e.preventDefault()
    const dest=id+deltas[e.key]
    if(!visible.value.includes(week(dest))||(week(id)!==week(dest)&&hour(id)!==hour(dest)))return
    if(e.shiftKey){
      if(from.value===-1)from.value=id
      to.value=dest
      finish()
    }else{clear();emit('cancel')}
    focus.value=dest
    void nextTick(()=>grid.value?.querySelector<HTMLElement>('[data-time-cell="'+dest+'"]')?.focus())
  }else if(e.key==='Escape'&&from.value>=0){
    e.preventDefault()
    e.stopPropagation()
    clear()
    emit('cancel')
  }
}
</script>

<template>
  <div class="table-wrap">
    <table ref="grid" role="grid" aria-label="美西时间分时设置，方向键移动，按住 Shift 扩选，回车选择"
           @pointermove="move" @pointerup="end" @pointercancel="cancel" @lostpointercapture="cancel">
      <thead>
        <tr><th rowspan="2" class="day">星期/时</th>
          <th v-for="start in columns" :key="start" colspan="6">{{time(start*60)}} – {{time(start*60+360)}}</th>
        </tr>
        <tr><th v-for="hour in 24" :key="hour">{{hour-1}}</th></tr>
      </thead>
      <tbody>
        <tr v-for="(row,index) in cells" :key="visible[index]">
          <th scope="row" class="day">{{days[visible[index]]}}</th>
          <td v-for="cell in row" :key="cell.id" role="gridcell" :title="cell.title" :aria-label="cell.title"
              :data-time-cell="cell.id" :data-d="week(cell.id)" :data-h="hour(cell.id)"
              :tabindex="focus===cell.id?0:-1" :aria-selected="selected(cell.id)" :aria-disabled="disabled"
              :class="[cell.style,{observed:cell.logs.length}]" @pointerdown.prevent="begin($event,cell.id)"
              @keydown="key($event,cell.id)">{{cell.label}}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.table-wrap{background:var(--surface);flex:none;user-select:none}
table{table-layout:fixed;min-width:694px;border-collapse:collapse;font-size:11px}
td,th{height:28px;padding:0;text-align:center;position:static;border:1px solid var(--line);
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
th,.day{background:var(--subtle);color:var(--muted)}.day{width:56px;position:sticky;left:0;z-index:1}
td{cursor:crosshair;position:relative;touch-action:none;background:var(--surface);font-size:10px}
td.fixed,td.enable{background:var(--tint);color:var(--accent)}
td.pause{background:var(--danger-tint);color:var(--danger)}
td.percent{background:var(--info-tint);color:var(--info)}
td.observed::after{content:'';position:absolute;inset:2px;border:1px dashed var(--brand);border-radius:3px;pointer-events:none}
td:hover,td[aria-selected=true]{background:color-mix(in srgb,var(--brand) 25%,var(--surface));box-shadow:inset 0 0 0 1px var(--brand)}
td:focus-visible{outline-offset:-2px}td[aria-disabled=true]{cursor:default}
</style>
