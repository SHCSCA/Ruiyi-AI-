<script setup lang="ts" generic="T extends string | number">
import {vSlide} from '../motion'
const props=defineProps<{
  modelValue:T
  options:readonly {value:T;label:string;disabled?:boolean;title?:string}[]
  variant?:'tabs'|'pill'
  label?:string
}>()
const emit=defineEmits<{'update:modelValue':[value:T];select:[value:T]}>()
function pick(value:T) {
  emit('select',value)
  if(value!==props.modelValue)emit('update:modelValue',value)
}
</script>
<template>
  <div v-slide role="group" :aria-label="label" class="slide-track" :class="variant==='tabs'?'slide-tabs':'slide-pill'">
    <button v-for="item in options" type="button" :key="item.value" :aria-pressed="modelValue===item.value"
      :title="item.title" :disabled="item.disabled" @click="pick(item.value)">{{item.label}}</button>
  </div>
</template>
