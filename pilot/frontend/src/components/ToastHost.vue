<script setup lang="ts">
import {watch,ref,nextTick} from 'vue'
import {message,toastId} from '../motion'
import { notice, operation, undo } from '../alerts/actions'
import { useAlerts } from '../alerts/store'
import Icon from './Icon.vue'
const host=ref<HTMLElement>()
const alerts=useAlerts()
watch(()=>alerts.handle,canHandle=>{if(!canHandle)notice()})
watch([toastId,()=>operation.text],async()=>{
  if(!message.value&&!operation.text)return
  await nextTick()
  const el=host.value
  if(el && typeof el.showPopover==='function' && !el.matches(':popover-open'))el.showPopover()
})
</script>
<template>
  <Teleport to="body">
  <div ref="host" class="toast-space" popover="manual" role="status" aria-live="polite">
    <Transition name="floating" @after-leave="!operation.text && !message && host?.hidePopover?.()">
      <div v-if="operation.text" class="floating-toast toolbar">
        {{operation.text}}
        <button class="btn sm reverse" v-if="operation.undo&&alerts.handle" :disabled="operation.pending" @click="undo">撤销</button>
        <button class="btn sm reverse" aria-label="关闭提示" @click="notice()"><Icon name="x" :size="14"/></button>
      </div>
      <button v-else-if="message" type="button" class="floating-toast" @click="message=''">
        {{message}} <Icon name="x" :size="14"/>
      </button>
    </Transition>
  </div>
  </Teleport>
</template>
<style scoped>
.reverse{background:transparent;color:inherit;border-color:currentColor;padding-inline:7px}
.reverse:enabled:hover{background:var(--surface);color:var(--text)}
</style>
