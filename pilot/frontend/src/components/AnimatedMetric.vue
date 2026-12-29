<script setup lang="ts">
import {onBeforeUnmount,ref,watch} from 'vue'
import {format,numberOf,type Value,type Field} from '../products/metrics'
import {reduced} from '../motion'
const props=defineProps<{field:Field;value:Value}>()
const current=ref(numberOf(props.value))
let frame=0
function finish(){
  cancelAnimationFrame(frame)
  current.value=numberOf(props.value)
}
watch(()=>props.value,value=>{
  cancelAnimationFrame(frame)
  const from=current.value, to=numberOf(value)
  if(reduced.matches||from===null||to===null||from===to){finish();return}
  const start=performance.now()
  const count=props.field==='units'||props.field==='orders'
  const tick=(now:number)=>{
    const t=Math.max(0,(now-start)/180)
    if(t>=1){finish();return}
    const n=to+(from-to)*(1-t)**3
    current.value=count?Math.round(n):n
    frame=requestAnimationFrame(tick)
  }
  frame=requestAnimationFrame(tick)
})
reduced.addEventListener('change',finish)
onBeforeUnmount(()=>{cancelAnimationFrame(frame);reduced.removeEventListener('change',finish)})
</script>
<template>
  <strong :aria-label="format(field,value)">{{format(field,current)}}</strong>
</template>
