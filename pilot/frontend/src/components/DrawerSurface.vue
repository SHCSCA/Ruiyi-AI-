<script setup lang="ts">
import {onBeforeUnmount,onMounted,ref} from 'vue'
import {reduced} from '../motion'

const props=defineProps<{titleId:string;wide?:boolean}>()
const emit=defineEmits<{dismiss:[];closed:[]}>()
const panel=ref<HTMLDialogElement>()
const exiting=ref(false)
const root=document.getElementById('app')!
const opener=document.activeElement
const wasInert=root.inert
let timer:number|undefined
let focusObserver:ResizeObserver|undefined
const pressed=ref(false)

// Wait for a layout notification before moving focus. This avoids forcing a layout in the click handler.
function afterLayout(target:HTMLElement){
  focusObserver?.disconnect()
  const observer=focusObserver=new ResizeObserver(()=>{
    observer.disconnect()
    if(target.isConnected && !target.closest('[inert]'))target.focus({preventScroll:true})
  })
  observer.observe(target)
}
function close(){
  if(exiting.value)return
  if(reduced.matches){emit('closed');return}
  exiting.value=true
  timer=window.setTimeout(()=>emit('closed'),150)
}
function escape(event:KeyboardEvent){
  if(event.key!=='Escape'||event.isComposing||event.defaultPrevented||document.querySelector(':modal'))return
  event.preventDefault()
  emit('dismiss')
}
function tab(event:KeyboardEvent) {
  if(event.key!=='Tab'||!panel.value||document.querySelector(':modal'))return
  const candidates=panel.value.querySelectorAll<HTMLElement>(
    'button:enabled,input:enabled:not([type=hidden]),select:enabled,textarea:enabled,a[href],[tabindex="0"]')
  const focusable=Array.from(candidates).filter(el=>!el.closest('[hidden],[inert],[popover]:not(:popover-open),dialog:not([open])'))
  const first=focusable[0],last=focusable.at(-1)
  if(first&&last&&document.activeElement===(event.shiftKey?first:last)){
    event.preventDefault()
    ;(event.shiftKey?last:first).focus()
  }
}
defineExpose({close})
onMounted(()=>{
  root.inert=true
  window.addEventListener('keydown',escape)
  const closeButton=panel.value?.querySelector<HTMLButtonElement>('button[aria-label=关闭]')
  if(closeButton)afterLayout(closeButton)
})
onBeforeUnmount(()=>{
  window.clearTimeout(timer)
  window.removeEventListener('keydown',escape)
  focusObserver?.disconnect()
  root.inert=wasInert
  if(opener instanceof HTMLElement && opener!==document.body && opener.isConnected)afterLayout(opener)
})
</script>
<template>
  <Teleport to="body">
    <div class="drawer-layer" :class="{wide:props.wide,exiting}">
      <div class="edge" aria-hidden="true"/>
      <div class="veil" aria-hidden="true" @pointerdown="pressed=true"
        @pointercancel="pressed=false" @click="pressed&&emit('dismiss');pressed=false"/>
      <dialog open aria-modal="true" ref="panel" :aria-labelledby="titleId" @keydown="tab"
        class="motion-drawer" :class="{detail:wide}" :data-exiting="exiting?'yes':undefined">
        <slot/>
      </dialog>
    </div>
  </Teleport>
</template>
<style scoped>
.drawer-layer{position:fixed;inset:0;z-index:120;isolation:isolate;--width:min(430px,calc(100vw - 16px))}
.wide{--width:min(970px,96vw)}
.veil{position:absolute;inset:0;background:rgb(2 6 23/.39);opacity:1;will-change:opacity;
  transition:opacity var(--t-fast) var(--ease-out)}
/* Keep the sampled region independent of both moving layers. */
.edge{position:absolute;inset:0 var(--width) 0 auto;width:10px;backdrop-filter:blur(1px);pointer-events:none}
.exiting .veil{opacity:0;transition:opacity 115ms var(--ease-in)}
@starting-style{.veil{opacity:0}}
dialog.motion-drawer{position:absolute;inset:0 0 0 auto;margin:0;width:var(--width);max-width:100vw;height:100%;
 max-height:100%;border-radius:16px 0 0 16px;contain:layout paint;will-change:transform;
 box-shadow:-6px 0 16px rgb(15 23 42/.13)}
dialog.detail{padding:0;border:none;background:var(--canvas);overflow:hidden}
</style>
