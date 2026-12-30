<script setup lang="ts">
import {computed,ref} from 'vue'
import {shift} from '../ops/calendar'
import {useAlerts} from './store'
import type {TrendPoint} from './model'

const props=defineProps<{points:TrendPoint[];focus:string}>()
const alerts=useAlerts()
const days=computed(()=>{
  const end=alerts.summary?.today||props.focus
  const source=new Map(props.points.map(point=>[point.day,point]))
  return Array.from({length:30},(_,n):TrendPoint=>{
    const day=shift(end,n-29)
    return source.get(day)??{day,kind:'missing',text:'暂时缺少当天的完整记录',result:'暂不判断'}
  })
})
const hitDays=computed(()=>days.value.filter(d=>d.kind!=='normal'&&d.kind!=='missing'))
const selected=ref(props.focus)
const current=computed(()=>days.value.find(d=>d.day===selected.value)??days.value[29])
const colors={P0:'danger',P1:'warning',OPP:'success',normal:'',missing:'',revoked:'info'}
const labels={P0:'紧急',P1:'一般提醒',OPP:'起量好词',normal:'正常',missing:'待同步',revoked:'已自动撤销'}
function move(e:KeyboardEvent,offset:number){
  const btn=e.currentTarget as HTMLButtonElement
  const other=offset>0?btn.nextElementSibling:btn.previousElementSibling
  if(other instanceof HTMLButtonElement)other.focus()
}
</script>
<template>
  <section class="trend" aria-label="近 30 天异常走势">
    <div class="heading">
      <h4>近 30 天异常走势</h4>
      <small class="muted">悬停或点击查看当天详情</small>
    </div>
    <div class="bars">
      <button v-for="point in days" :key="point.day" type="button"
              :aria-label="point.day+' '+labels[point.kind]" :aria-pressed="point.day===current.day"
              :tabindex="point.day===current.day?0:-1"
              @mouseenter="selected=point.day" @focus="selected=point.day" @click="selected=point.day"
              @keydown.left.prevent="move($event,-1)" @keydown.right.prevent="move($event,1)">
        <span :class="point.kind"/>
      </button>
    </div>
    <div class="axis">
      <span>{{days[0].day.slice(5)}}</span>
      <span>{{days[14].day.slice(5)}}</span>
      <span>今日（{{days[29].day.slice(5)}}）</span>
    </div>
    <div class="explain" aria-live="polite">
      <div class="heading">
        <b>{{current.day}}</b>
        <span class="badge" :class="colors[current.kind]">{{labels[current.kind]}}</span>
      </div>
      <strong>{{current.text}}</strong>
      <p v-if="current.result!==current.text">{{current.result}}</p>
    </div>
    <div v-if="hitDays.length" class="shortcuts">
      <small class="muted">异常日期快选</small>
      <button v-for="hit in hitDays" :key="hit.day" type="button" class="btn sm ghost"
              :aria-pressed="current.day===hit.day" @click="selected=hit.day">
        {{hit.day.slice(5)}}
      </button>
    </div>
  </section>
</template>

<style scoped>
.trend{padding:13px;border:1px solid var(--line);border-radius:11px}
.heading,.axis,.shortcuts{display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap}
.bars{display:grid;grid-template-columns:repeat(30,minmax(0,1fr));column-gap:3px;margin:11px 0 6px;
 padding-bottom:3px;border-bottom:1px solid var(--line)}
.bars button,.bars button:hover:enabled{height:43px;min-width:0;border:0;background:none;padding:0;align-items:end;border-radius:3px}
.bars button span{width:100%;height:8px;display:block;border-radius:3px 3px 1px 1px;background:var(--control);
 transform-origin:bottom;transition:transform var(--t-instant) var(--ease-out),opacity var(--fast)}
.bars button:hover span{transform:scaleY(1.1);opacity:.9}
.bars button[aria-pressed=true] span{outline:2px solid var(--text);outline-offset:1px}
.bars span.P0{height:35px;background:var(--danger)}
.bars span.P1{height:22px;background:#e5910c}
.bars span.OPP{height:27px;background:var(--success)}
.bars span.revoked{height:18px;background:var(--info)}
.bars span.missing{background:repeating-linear-gradient(-45deg,var(--canvas) 0 2px,var(--control) 2px 4px)}
.axis{font-size:11px;color:var(--muted);gap:0}
.explain{margin-top:8px;padding:10px 12px;border:1px solid var(--line);border-radius:9px;background:var(--subtle);
 font-size:12px;min-height:100px;max-height:150px;overflow:auto}
.explain strong{display:block;margin:5px 0 2px}
.explain p{color:var(--secondary)}
.shortcuts{justify-content:start;gap:4px;margin-top:9px}
.shortcuts button{padding:3px 6px}
.shortcuts button[aria-pressed=true]{background:var(--tint)}
@media(max-width:400px){.bars{column-gap:2px}}
</style>
