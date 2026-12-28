<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { enqueue } from './thumbQueue'

const props=defineProps<{asin:string; size:44|160; alt?:string}>()
const emit=defineEmits<{unavailable:[]}>()
const el=ref<HTMLImageElement>()
const src=ref<string>()
const ready=ref(false)
let visible=false
let stopped=false
let observer:IntersectionObserver|undefined
let release:(()=>void)|undefined
let timeout:number
function stop() {
  clearTimeout(timeout)
  release?.()
  release=undefined
}
function fail() {
  if (!src.value || ready.value) return
  stop()
  src.value=undefined
  stopped=true
  emit('unavailable')
}
function loaded() {
  if (!src.value) return
  ready.value=true
  stop()
}
function schedule() {
  if (!visible || ready.value || stopped || release || !props.asin) return
  release=enqueue(()=>{
    src.value='/api/v2/assets/asin-thumb/'+encodeURIComponent(props.asin)+'?size='+String(props.size)
    timeout=window.setTimeout(fail,45000)
  },props.size===160)
}
onMounted(()=>{
  if (!el.value) return
  observer=new IntersectionObserver(entries=>{
    const entry=entries[entries.length-1]
    visible=entry.isIntersecting && entry.intersectionRect.width>0 && entry.intersectionRect.height>0
    if (visible) schedule()
    else if (!ready.value) { src.value=undefined;stop() }
  },{threshold:[0,0.01]})
  observer.observe(el.value)
})
watch(()=>[props.asin,props.size],()=>{
  stop()
  src.value=undefined
  stopped=false
  ready.value=false
  schedule()
})
onBeforeUnmount(()=>{observer?.disconnect();stop()})
</script>
<template>
  <img ref="el" :src="src" :alt="alt || ''" loading="lazy" decoding="async" @load="loaded" @error="fail" :class="{ready}"/>
</template>
<style scoped>
img{opacity:0;transition:opacity var(--fast)}
img.ready{opacity:1}
</style>
