<script setup lang="ts">
import {watch,ref,nextTick} from 'vue'
import {message,toastId} from '../motion'
import Icon from './Icon.vue'
const host=ref<HTMLElement>()
watch(toastId,async()=>{
  await nextTick()
  const el=host.value
  if(el && typeof el.showPopover==='function' && !el.matches(':popover-open'))el.showPopover()
})
</script>
<template>
  <Teleport to="body">
  <div ref="host" class="toast-space" popover="manual" role="status" aria-live="polite">
    <Transition name="floating" @after-leave="!message && host?.hidePopover?.()">
      <button v-if="message" type="button" class="floating-toast" @click="message=''">
        {{message}} <Icon name="x" :size="14"/>
      </button>
    </Transition>
  </div>
  </Teleport>
</template>
