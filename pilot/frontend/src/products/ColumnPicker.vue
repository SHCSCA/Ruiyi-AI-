<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { full, ids } from './matrixColumns'
const props = defineProps<{ picked:string[] }>()
const emit = defineEmits<{close:[];apply:[keys:string[]]}>()
const modal = ref<HTMLDialogElement>()
const choices = ref([...props.picked])
onMounted(() => modal.value?.showModal())
function submit() {
  if (!choices.value.length) return
  emit('apply', choices.value)
  modal.value?.close()
}
</script>
<template>
  <dialog ref="modal" aria-labelledby="heading-columns" @close="emit('close')" @click.self="modal?.close()">
    <form class="stack" @submit.prevent="submit">
      <div class="section-head">
        <h2 id="heading-columns">自定义列</h2>
        <button type="button" class="btn ghost sm" @click="modal?.close()" aria-label="关闭">✕</button>
      </div>
      <p class="muted">选择要显示的指标。此设置只影响当前账号的表格，导出仍保留所有标准列。</p>
      <div class="fields">
        <label v-for="col in full" :key="col.id">
          <input type="checkbox" :value="col.id" v-model="choices"/> {{ col.title }}
        </label>
      </div>
      <div class="section-head">
        <button type="button" class="btn ghost" @click="choices=[...ids]">恢复全部</button>
        <div class="toolbar">
          <button type="button" @click="modal?.close()">取消</button>
          <button class="btn primary" :disabled="!choices.length">应用 {{ choices.length }} 组指标</button>
        </div>
      </div>
    </form>
  </dialog>
</template>
<style scoped>
dialog{width:min(520px,95vw)}
.fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}
label{display:flex;align-items:center;gap:5px;cursor:pointer;border:1px solid var(--line);border-radius:8px;padding:8px}
label:has(:checked){background:var(--tint);border-color:var(--aqua);color:var(--accent)}
</style>
