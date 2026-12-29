<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { full, ids } from './matrixColumns'
import { useEditGuard } from './useEditGuard'
import UnsavedPrompt from './UnsavedPrompt.vue'
import Icon from '../components/Icon.vue'

const props = defineProps<{ picked:string[] }>()
const emit = defineEmits<{close:[];apply:[keys:string[]]}>()
const modal = ref<HTMLDialogElement>()
const choices = ref([...props.picked])
const dirty=computed(()=>ids.some(id=>choices.value.includes(id)!==props.picked.includes(id)))
const {asking,guard,keep,discard}=useEditGuard(()=>dirty.value)
onMounted(() => modal.value?.showModal())
function close(){ guard(()=>modal.value?.close()) }
function submit() {
  if (!choices.value.length||asking.value) return
  emit('apply', choices.value)
  modal.value?.close()
}
</script>
<template>
  <dialog ref="modal" aria-labelledby="heading-columns" @close="emit('close')" @cancel.prevent="close">
    <form class="stack" @submit.prevent="submit">
      <div class="section-head">
        <h2 id="heading-columns">自定义列</h2>
        <button type="button" class="btn ghost sm" @click="close" aria-label="关闭"><Icon name="x"/></button>
      </div>
      <p class="muted">在当前账号显示所选列，导出仍保留所有标准列。</p>
      <div class="fields">
        <label v-for="col in full" :key="col.id" :class="{later:col.id==='stock'}">
          <input type="checkbox" :value="col.id" v-model="choices" :disabled="col.id==='stock'"/>
          <span>{{col.title}} <small v-if="col.id==='stock'">库存暂未接入</small></span>
        </label>
      </div>
      <UnsavedPrompt v-if="asking" @keep="keep" @discard="discard"/>
      <div v-else class="section-head">
        <button v-if="choices.length!==ids.length" type="button" class="btn ghost" @click="choices=[...ids]">恢复默认</button>
        <div class="toolbar confirm">
          <button type="button" @click="close">取消</button>
          <button class="btn primary" :disabled="!choices.length">应用 {{ choices.length }} 组指标</button>
        </div>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
dialog{width:min(520px,95vw)}
form{gap:12px}
.fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}
label{display:flex;align-items:center;gap:5px;cursor:pointer;border:1px solid var(--line);border-radius:8px;padding:8px}
label:has(:checked){background:var(--tint);border-color:var(--aqua);color:var(--accent)}
.later{color:var(--muted);background:var(--subtle);cursor:not-allowed}
.later small{display:block;font-size:11px}
.confirm{margin-left:auto}
@media(max-width:540px){dialog{padding:14px}label{padding:5px 2px;font-size:12px}.fields{gap:4px}}
</style>
