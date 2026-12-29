<script setup lang="ts">
import { onMounted, ref } from 'vue'
const emit=defineEmits<{keep:[];discard:[]}>()
const keep=ref<HTMLButtonElement>()
onMounted(()=>keep.value?.focus())
</script>

<template>
  <div class="notice warning toolbar unsaved" role="alert">
    <span>还有修改未保存</span>
    <button ref="keep" type="button" class="btn primary" @click="emit('keep')">继续编辑</button>
    <button type="button" class="btn ghost drop" @click="emit('discard')">放弃修改</button>
  </div>
</template>

<style scoped>
.unsaved{column-gap:20px;row-gap:9px;flex:1;justify-content:flex-end;animation:surface-in var(--t-fast) var(--ease-out)}
.unsaved span{margin-right:auto}
.drop,.drop:enabled:hover{color:var(--danger)}
.drop:enabled:hover{background:var(--danger-tint);border-color:transparent}
@media(max-width:540px){.unsaved span{width:100%}}
</style>
