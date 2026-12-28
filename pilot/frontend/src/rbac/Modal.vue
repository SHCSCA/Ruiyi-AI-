<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, useId } from 'vue'
import Icon from '../components/Icon.vue'

const props=defineProps<{title:string;subtitle?:string;busy?:boolean;wide?:boolean}>()
const emit=defineEmits<{close:[]}>()
const panel=ref<HTMLDialogElement>()
const id=useId()
function close(){
  if(!props.busy)emit('close')
}
onMounted(()=>panel.value?.showModal())
onBeforeUnmount(()=>panel.value?.close())
</script>

<template>
  <dialog ref="panel" class="rb-modal" :class="{wide}" :aria-labelledby="id" :aria-busy="!!busy"
          @cancel.prevent="close">
    <header>
      <div>
        <h2 :id="id">{{title}}</h2>
        <p v-if="subtitle" class="rb-hint">{{subtitle}}</p>
      </div>
      <button class="btn ghost sm" type="button" aria-label="关闭" :disabled="busy" @click="close">
        <Icon name="x"/>
      </button>
    </header>
    <div class="rb-body stack"><slot /></div>
    <footer v-if="$slots.footer" class="rb-footer"><slot name="footer"/></footer>
  </dialog>
</template>

<style scoped>
dialog.rb-modal{width:min(500px,94vw);max-height:92dvh;overflow:hidden;padding:0}
dialog.wide{width:min(750px,94vw)}
dialog[open]{display:flex;flex-direction:column}
header{display:flex;gap:12px;justify-content:space-between;align-items:flex-start;border-bottom:1px solid var(--line)}
.rb-body{overflow:auto;overscroll-behavior:contain}
header,footer,.rb-body{padding:18px 22px}
header,footer{flex-shrink:0}
footer{border-top:1px solid var(--line);background:var(--subtle);padding-block:14px}
p{margin-top:4px}
</style>
